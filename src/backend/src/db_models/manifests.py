"""Signed Data Product Manifest storage (PRD #997, ADR manifest-canonicalization-hashing-signing).

Four append-only tables. The repository (``manifests_repository``) only inserts and
reads; the unique constraints below stop duplicates and chain forks. None of them
holds a foreign key to the product, so the evidence outlives a deleted product.
"""
from sqlalchemy import (
    JSON, TIMESTAMP, Column, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.sql import func

from src.common.database import Base


class DataProductManifestDb(Base):
    """A sealed manifest: the signed envelope plus the columns the chain is read by."""

    __tablename__ = "data_product_manifests"
    __table_args__ = (
        UniqueConstraint("manifest_hash", name="uq_manifest_hash"),
        UniqueConstraint("version_family_id", "sequence", name="uq_manifest_family_sequence"),
        UniqueConstraint(
            "version_family_id", "previous_manifest_hash", name="uq_manifest_family_previous"
        ),
        Index("ix_data_product_manifests_product", "product_id"),
    )

    id = Column(String, primary_key=True)
    manifest_hash = Column(String(128), nullable=False)
    product_id = Column(String, nullable=False)
    version_family_id = Column(String, nullable=False)
    version = Column(String, nullable=True)
    sequence = Column(Integer, nullable=False)
    previous_manifest_hash = Column(String(128), nullable=True)
    content_hash = Column(String(128), nullable=False)
    definition_digest = Column(String(128), nullable=False)
    seal_reason = Column(String(32), nullable=False)
    sealed_at = Column(TIMESTAMP(timezone=True), nullable=False)
    sealed_by = Column(String, nullable=True)
    key_id = Column(String(64), nullable=False)
    # The complete signed envelope, exactly as hashed and signed
    envelope = Column(JSON, nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)


class DataProductManifestAttestationDb(Base):
    """A signed lifecycle fact (published, unpublished, certified, decertified)."""

    __tablename__ = "data_product_manifest_attestations"
    __table_args__ = (
        UniqueConstraint("attestation_hash", name="uq_attestation_hash"),
        UniqueConstraint("product_id", "sequence", name="uq_attestation_product_sequence"),
        UniqueConstraint(
            "product_id", "previous_attestation_hash", name="uq_attestation_product_previous"
        ),
        Index("ix_manifest_attestations_manifest", "manifest_hash"),
    )

    id = Column(String, primary_key=True)
    attestation_hash = Column(String(128), nullable=False)
    manifest_hash = Column(String(128), nullable=False)
    product_id = Column(String, nullable=False)
    attestation_type = Column(String(32), nullable=False)
    sequence = Column(Integer, nullable=False)
    previous_attestation_hash = Column(String(128), nullable=True)
    attested_at = Column(TIMESTAMP(timezone=True), nullable=False)
    attested_by = Column(String, nullable=True)
    key_id = Column(String(64), nullable=False)
    envelope = Column(JSON, nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)


class ManifestSigningKeyDb(Base):
    """A public key event. A status change is a new row, never an update: the status of
    a key is its latest row."""

    __tablename__ = "manifest_signing_keys"
    __table_args__ = (
        UniqueConstraint("key_id", "status", name="uq_manifest_key_status"),
        Index("ix_manifest_signing_keys_key", "key_id"),
    )

    id = Column(String, primary_key=True)
    key_id = Column(String(64), nullable=False)
    # base64url (no padding) of the raw 32-byte Ed25519 public key
    public_key = Column(String, nullable=False)
    # 'active', 'retired' or 'revoked'
    status = Column(String(16), nullable=False)
    reason = Column(Text, nullable=True)
    changed_by = Column(String, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)


class DataProductSealFailureDb(Base):
    """A seal that failed on a lifecycle path (fail-open hooks), so a missing seal isn't silent.

    Unlike the evidence tables it takes one update, ``cleared_at``."""

    __tablename__ = "data_product_seal_failures"
    __table_args__ = (Index("ix_seal_failures_product", "product_id", "created_at"),)

    id = Column(String, primary_key=True)
    product_id = Column(String, nullable=False)
    version = Column(String, nullable=True)
    action = Column(String(32), nullable=False)
    error_code = Column(String(128), nullable=False)
    message = Column(Text, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    # Set by the next successful seal of the product. The only column anything updates:
    # this is an operational log, not signed evidence.
    cleared_at = Column(TIMESTAMP(timezone=True), nullable=True)
