"""API models of the Signed Data Product Manifest (PRD #997)."""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class ManifestRecord(BaseModel):
    """A stored manifest; ``envelope`` is the complete signed document."""

    model_config = ConfigDict(from_attributes=True)

    manifest_hash: str
    product_id: str
    version_family_id: str
    version: Optional[str] = None
    sequence: int
    previous_manifest_hash: Optional[str] = None
    content_hash: str
    seal_reason: str
    sealed_at: datetime
    sealed_by: Optional[str] = None
    key_id: str
    envelope: Dict[str, Any]


class AttestationRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attestation_hash: str
    manifest_hash: str
    product_id: str
    attestation_type: str
    sequence: int
    previous_attestation_hash: Optional[str] = None
    attested_at: datetime
    attested_by: Optional[str] = None
    key_id: str
    envelope: Dict[str, Any]


class ManifestChainEntry(BaseModel):
    """A manifest of the family chain. For a version the caller can't read (``redacted``)
    only the chain columns are sent: the other members are None."""

    model_config = ConfigDict(from_attributes=True)

    manifest_hash: str
    product_id: str
    version: Optional[str] = None
    sequence: int
    previous_manifest_hash: Optional[str] = None
    redacted: bool = False
    version_family_id: Optional[str] = None
    content_hash: Optional[str] = None
    seal_reason: Optional[str] = None
    sealed_at: Optional[datetime] = None
    sealed_by: Optional[str] = None
    key_id: Optional[str] = None
    envelope: Optional[Dict[str, Any]] = None


class ManifestChain(BaseModel):
    product_id: str
    version_family_id: str
    manifests: List[ManifestChainEntry]
    attestations: List[AttestationRecord]
    # Signed head checkpoint (ADR Decision 9); None for an empty chain or when no key could sign
    checkpoint: Optional[Dict[str, Any]] = None
    checkpoint_error: Optional[str] = None


class SealResult(BaseModel):
    manifest: ManifestRecord
    # False when the latest manifest of the product already had this content
    created: bool


class KeyList(BaseModel):
    """The signed key list (ADR Decision 7)."""

    keylist_version: str
    keys: List[Dict[str, Any]]
    issued_at: str
    # None when no key could sign the list; ``signature_error`` then holds the code
    signature: Optional[Dict[str, str]] = None
    signature_error: Optional[str] = None


class RevokeKeyRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


class ContentDrift(BaseModel):
    modified: Optional[bool] = None
    sections: List[str] = []
    contracts: List[str] = []
    reason: Optional[str] = None


class AssetDrift(BaseModel):
    changed: Optional[bool] = None
    assets: List[Dict[str, str]] = []


class VerifyResult(BaseModel):
    manifest_hash: str
    product_id: str
    verified: bool
    signature_valid: bool
    trust_anchor: str
    key_status: str
    manifest_hash_valid: bool
    content_hash_valid: bool
    # The row's hash, sequence, predecessor, key and content hash equal its envelope's
    columns_match_envelope: bool
    chain_valid: bool
    chain_complete: str
    is_head: bool
    live: bool
    # Live checks (``live=true``): None when not run
    content_drift: Optional[ContentDrift] = None
    data_drift: Optional[AssetDrift] = None
    schema_drift: Optional[AssetDrift] = None
    unavailable_assets: List[Dict[str, str]] = []
