"""File model for Access Policy releases (Indirect delivery writes Ontos YAML)."""

from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from src.db_models.access_policies import AccessPolicyReleaseDb

from .base import FileModel, FileModelRegistry, register_file_model

# The key of a ``delivery_results`` entry that holds what an Indirect delivery wrote to Git.
GIT_SNAPSHOT_KEY = "git_snapshot"


def release_snapshot(row: AccessPolicyReleaseDb, changes: Dict[str, Any],
                     updated_at: Any) -> SimpleNamespace:
    """The release as one delivery ships it: the row with the ``changes`` that delivery sends.

    Indirect delivery and Sync All serialize this, so both write the same file.
    """
    return SimpleNamespace(
        id=row.id, name=f"{row.target}-release-{row.sequence}", target=row.target, sequence=row.sequence,
        release_kind=row.release_kind, approved_by=row.approved_by, notes=row.notes,
        source_policies=row.source_policies, plan=row.plan, changes=changes,
        created_at=row.created_at, updated_at=updated_at,
    )


def git_snapshot_entry(snapshot: SimpleNamespace) -> Dict[str, Any]:
    """What a delivery stores so Sync All can write its Git file again, unchanged.

    Only ``changes`` and ``updated_at`` differ from the row: the other fields
    don't change once a release is delivered, except by a re-delivery, which
    stores its own snapshot.
    """
    updated_at = snapshot.updated_at
    return {"changes": snapshot.changes,
            "updated_at": updated_at.isoformat() if isinstance(updated_at, datetime) else updated_at}


def _git_delivered(entry: Dict[str, Any]) -> bool:
    return any(r.get("mode") == "indirect" and r.get("success") for r in entry.get("results") or [])


def _snapshot_from_results(row: AccessPolicyReleaseDb) -> Optional[SimpleNamespace]:
    """The release as its last Indirect delivery wrote it to Git, or None (never written to Git)."""
    for entry in reversed(row.delivery_results or []):
        if not isinstance(entry, dict) or not _git_delivered(entry):
            continue
        stored = entry.get(GIT_SNAPSHOT_KEY)
        if isinstance(stored, dict):
            return release_snapshot(row, stored.get("changes") or {}, stored.get("updated_at"))
        # Delivered before the snapshot was stored: the closest record is the row itself
        return release_snapshot(row, row.changes or {}, row.updated_at)
    return None


def releases_in_git(db: Any) -> List[SimpleNamespace]:
    """The Sync All fetcher (#258): every release an Indirect delivery wrote to Git, as it wrote it.

    Releases are immutable deployment records, so Sync All writes each file again
    byte for byte (nothing changes on a second run, nor on the first after a
    delivery) and never creates a file for a release that wasn't delivered to
    Git: a draft, an unapproved release or one shipped only Direct / Manual must
    not reach the CI that applies the repository. A discarded or superseded
    release keeps the file its delivery wrote.
    """
    rows = (db.query(AccessPolicyReleaseDb)
            .filter(AccessPolicyReleaseDb.delivery_results.isnot(None))
            .order_by(AccessPolicyReleaseDb.target, AccessPolicyReleaseDb.sequence).all())
    return [s for s in (_snapshot_from_results(r) for r in rows) if s is not None]


@register_file_model
class AccessPolicyReleaseFileModel(FileModel[AccessPolicyReleaseDb]):
    """One YAML file per release: the full desired state, the diff and a SQL runbook.

    External CI applies ``spec.changes`` (or reconciles to ``spec.grants``) and an
    admin then marks the release as applied in Ontos, which updates the Grant Ledger.
    """

    ENTITY_TYPE = "AccessPolicyRelease"
    SUBDIRECTORY = "access-policies/releases"
    ONE_FILE_PER_RECORD = True

    # ``entity`` is the release row or the delivery snapshot (same attributes, ``changes`` = what ships).
    @classmethod
    def get_filename(cls, entity: AccessPolicyReleaseDb) -> str:
        return f"{entity.target}-release-{entity.sequence:05d}.yaml"

    @classmethod
    def _get_metadata(cls, entity: AccessPolicyReleaseDb) -> Dict[str, Any]:
        metadata = super()._get_metadata(entity)
        metadata['name'] = f"{entity.target}-release-{entity.sequence}"
        return metadata

    @classmethod
    def to_yaml_dict(cls, entity: AccessPolicyReleaseDb) -> Dict[str, Any]:
        changes = entity.changes or {}
        result: Dict[str, Any] = {
            'target': entity.target,
            'sequence': entity.sequence,
            'releaseKind': entity.release_kind,
            'approvedBy': entity.approved_by,
            'sourcePolicies': entity.source_policies or [],
            'changes': {
                'grant': changes.get('add') or [],
                'revoke': changes.get('remove') or [],
                'updateExpiry': changes.get('update') or [],
                # Pre-existing platform grants Ontos stops tracking; never revoke these.
                'untrack': changes.get('untrack') or [],
            },
            'sql': changes.get('sql') or [],
            'grants': (entity.plan or {}).get('grants') or [],
        }
        if entity.notes:
            result['notes'] = entity.notes
        return result


# The fetcher registry comes with Git Sync All (#258); before it, there's nothing to register.
if hasattr(FileModelRegistry, "register_fetcher"):
    FileModelRegistry.register_fetcher(AccessPolicyReleaseFileModel.ENTITY_TYPE, releases_in_git)
