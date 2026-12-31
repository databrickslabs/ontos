"""Append-only access to the signed manifest tables.

Deliberately not a ``CRUDBase``: there is no update and no delete. Writes are ``add_*``
(an insert flushed inside a savepoint, so a unique-constraint loss doesn't undo the
caller's other work) and everything else reads. Chain forks and duplicates are stopped
by the unique constraints of ``db_models.manifests``.
"""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.db_models.manifests import (
    DataProductManifestAttestationDb,
    DataProductManifestDb,
    DataProductSealFailureDb,
    ManifestSigningKeyDb,
)


def _flush_new(db: Session, row: Any) -> Any:
    """Insert ``row`` in a savepoint; an IntegrityError propagates with the session usable."""
    with db.begin_nested():
        db.add(row)
        db.flush()
    return row


class ManifestsRepository:
    # ----------------------------------------------------------- manifests

    def add_manifest(self, db: Session, *, envelope: Dict[str, Any]) -> DataProductManifestDb:
        subject = envelope['subject']
        chain = envelope['chain']
        return _flush_new(db, DataProductManifestDb(
            id=str(uuid.uuid4()),
            manifest_hash=envelope['manifest_hash'],
            product_id=subject['product_id'],
            version_family_id=subject['version_family_id'],
            version=subject.get('version'),
            sequence=chain['sequence'],
            previous_manifest_hash=chain['previous_manifest_hash'],
            content_hash=envelope['content_hash'],
            definition_digest=envelope['digests']['definition'],
            seal_reason=envelope['seal_reason'],
            sealed_at=datetime.fromisoformat(envelope['sealed_at'].replace('Z', '+00:00')),
            sealed_by=envelope.get('sealed_by'),
            key_id=envelope['signature']['key_id'],
            envelope=envelope,
        ))

    def get_manifest(self, db: Session, manifest_hash: str) -> Optional[DataProductManifestDb]:
        return db.query(DataProductManifestDb).filter(
            DataProductManifestDb.manifest_hash == manifest_hash).first()

    def get_family_head(
        self, db: Session, version_family_id: str
    ) -> Optional[DataProductManifestDb]:
        return db.query(DataProductManifestDb).filter(
            DataProductManifestDb.version_family_id == version_family_id
        ).order_by(DataProductManifestDb.sequence.desc()).first()

    def get_latest_for_product(
        self, db: Session, product_id: str
    ) -> Optional[DataProductManifestDb]:
        return db.query(DataProductManifestDb).filter(
            DataProductManifestDb.product_id == product_id
        ).order_by(DataProductManifestDb.sequence.desc()).first()

    def list_family_chain(
        self, db: Session, version_family_id: str
    ) -> List[DataProductManifestDb]:
        return db.query(DataProductManifestDb).filter(
            DataProductManifestDb.version_family_id == version_family_id
        ).order_by(DataProductManifestDb.sequence.asc()).all()

    # -------------------------------------------------------- attestations

    def add_attestation(
        self, db: Session, *, envelope: Dict[str, Any]
    ) -> DataProductManifestAttestationDb:
        chain = envelope['chain']
        return _flush_new(db, DataProductManifestAttestationDb(
            id=str(uuid.uuid4()),
            attestation_hash=envelope['attestation_hash'],
            manifest_hash=envelope['manifest_hash'],
            product_id=envelope['subject']['product_id'],
            attestation_type=envelope['attestation_type'],
            sequence=chain['sequence'],
            previous_attestation_hash=chain['previous_attestation_hash'],
            attested_at=datetime.fromisoformat(envelope['attested_at'].replace('Z', '+00:00')),
            attested_by=envelope.get('attested_by'),
            key_id=envelope['signature']['key_id'],
            envelope=envelope,
        ))

    def get_attestation_head(
        self, db: Session, product_id: str
    ) -> Optional[DataProductManifestAttestationDb]:
        return db.query(DataProductManifestAttestationDb).filter(
            DataProductManifestAttestationDb.product_id == product_id
        ).order_by(DataProductManifestAttestationDb.sequence.desc()).first()

    def list_attestations_for_manifest(
        self, db: Session, manifest_hash: str
    ) -> List[DataProductManifestAttestationDb]:
        return db.query(DataProductManifestAttestationDb).filter(
            DataProductManifestAttestationDb.manifest_hash == manifest_hash
        ).order_by(DataProductManifestAttestationDb.sequence.asc()).all()

    def list_attestations_for_product(
        self, db: Session, product_id: str
    ) -> List[DataProductManifestAttestationDb]:
        return db.query(DataProductManifestAttestationDb).filter(
            DataProductManifestAttestationDb.product_id == product_id
        ).order_by(DataProductManifestAttestationDb.sequence.asc()).all()

    # ---------------------------------------------------------------- keys

    def add_key_event(
        self, db: Session, *, key_id: str, public_key: str, status: str,
        reason: Optional[str] = None, changed_by: Optional[str] = None,
    ) -> ManifestSigningKeyDb:
        return _flush_new(db, ManifestSigningKeyDb(
            id=str(uuid.uuid4()), key_id=key_id, public_key=public_key, status=status,
            reason=reason, changed_by=changed_by, created_at=datetime.now(timezone.utc),
        ))

    def list_key_events(self, db: Session) -> List[ManifestSigningKeyDb]:
        return db.query(ManifestSigningKeyDb).order_by(
            ManifestSigningKeyDb.created_at.asc()).all()

    # ------------------------------------------------------------ failures

    def add_seal_failure(
        self, db: Session, *, product_id: str, version: Optional[str], action: str,
        error_code: str, message: Optional[str],
    ) -> DataProductSealFailureDb:
        return _flush_new(db, DataProductSealFailureDb(
            id=str(uuid.uuid4()), product_id=product_id, version=version, action=action,
            error_code=error_code, message=message, created_at=datetime.now(timezone.utc),
        ))

    def get_last_seal_failure(
        self, db: Session, product_id: str
    ) -> Optional[DataProductSealFailureDb]:
        """The latest failure not yet cleared by a successful seal."""
        return db.query(DataProductSealFailureDb).filter(
            DataProductSealFailureDb.product_id == product_id,
            DataProductSealFailureDb.cleared_at.is_(None),
        ).order_by(DataProductSealFailureDb.created_at.desc()).first()

    def clear_seal_failures(self, db: Session, product_id: str) -> int:
        """Mark the open failures of a product cleared (its next successful seal)."""
        return db.query(DataProductSealFailureDb).filter(
            DataProductSealFailureDb.product_id == product_id,
            DataProductSealFailureDb.cleared_at.is_(None),
        ).update({DataProductSealFailureDb.cleared_at: datetime.now(timezone.utc)},
                 synchronize_session=False)

    def count_manifests(self, db: Session) -> int:
        return db.query(func.count(DataProductManifestDb.id)).scalar() or 0


manifests_repo = ManifestsRepository()
