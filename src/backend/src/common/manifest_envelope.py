"""Manifest envelopes: assembly, hashing, signing and offline-style checks.

Pure functions over dicts, no database. Follows the ADR (Decisions 3, 4, 7 and 9,
``docs/decisions/manifest-canonicalization-hashing-signing.md``):

- ``manifest_hash`` is the multihash of the canonical envelope without ``manifest_hash``
  and ``signature``; the signature is Ed25519 over ``"ontos-manifest-v1:" + hash``,
  base64url without padding.
- Attestations, the signed key list and chain checkpoints follow the same pattern with
  their own signing prefix (domain separation).
"""
import base64
from typing import Any, Dict, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from src.common.manifest_builder import ManifestBuilder
from src.common.manifest_canonicalization import canonicalize
from src.common.manifest_hashing import encode_multihash
from src.common.manifest_signing import ALGORITHM, SigningKey

MANIFEST_VERSION = 'ontos.manifest/v1'
ATTESTATION_VERSION = 'ontos.attestation/v1'
CHECKPOINT_VERSION = 'ontos.checkpoint/v1'
KEYLIST_VERSION = 'ontos.keylist/v1'

PREFIX_MANIFEST = 'ontos-manifest-v1:'
PREFIX_ATTESTATION = 'ontos-attestation-v1:'
PREFIX_KEYLIST = 'ontos-keylist-v1:'
PREFIX_CHECKPOINT = 'ontos-checkpoint-v1:'

SEAL_REASONS = ('publish', 'certify', 'manual', 'backfill')
ATTESTATION_TYPES = ('published', 'unpublished', 'certified', 'decertified')


def b64url(data: bytes) -> str:
    """base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def hash_object(obj: Any) -> str:
    """H(x): the sha2-256 multihash (base16) of the canonical JSON of ``x``."""
    return encode_multihash(canonicalize(obj), 'sha2-256')


def _without(doc: Dict[str, Any], *keys: str) -> Dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in keys}


def document_hash(doc: Dict[str, Any], hash_field: Optional[str] = None) -> str:
    """H of a document without its ``signature`` (and its own hash member)."""
    return hash_object(_without(doc, 'signature', *( (hash_field,) if hash_field else () )))


def sign_hash(prefix: str, doc_hash: str, key: SigningKey) -> Dict[str, str]:
    """The ``signature`` member for ``doc_hash`` under a domain-separation prefix."""
    return {
        'alg': ALGORITHM,
        'key_id': key.key_id,
        'value': b64url(key.sign((prefix + doc_hash).encode('utf-8'))),
    }


def signature_valid(
    prefix: str, doc_hash: str, signature: Dict[str, Any], public_key_bytes: bytes
) -> bool:
    """True when ``signature`` is Ed25519 over ``prefix + doc_hash`` for the public key."""
    try:
        public_key = ed25519.Ed25519PublicKey.from_public_bytes(public_key_bytes)
        public_key.verify(
            b64url_decode(str(signature.get('value', ''))), (prefix + doc_hash).encode('utf-8'))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# ------------------------------------------------------------------ manifests

def build_manifest_envelope(
    *, subject: Dict[str, Any], content: Dict[str, Any], digests: Dict[str, Any],
    sequence: int, previous_manifest_hash: Optional[str], publisher: Dict[str, Any],
    sealed_at: str, sealed_by: Optional[str], seal_reason: str,
) -> Dict[str, Any]:
    """The unsigned envelope (Decision 4); ``seal_manifest`` adds hash and signature."""
    return {
        'manifest_version': MANIFEST_VERSION,
        'subject': subject,
        'content': content,
        'digests': digests,
        'content_hash': hash_object(content),
        'chain': {'sequence': sequence, 'previous_manifest_hash': previous_manifest_hash},
        'publisher': publisher,
        'sealed_at': sealed_at,
        'sealed_by': sealed_by,
        'seal_reason': seal_reason,
    }


def seal_manifest(envelope: Dict[str, Any], key: SigningKey) -> Dict[str, Any]:
    """The envelope with its ``manifest_hash`` and signature."""
    manifest_hash = document_hash(envelope, 'manifest_hash')
    return {**envelope, 'manifest_hash': manifest_hash,
            'signature': sign_hash(PREFIX_MANIFEST, manifest_hash, key)}


def recompute_digests(content: Dict[str, Any]) -> Dict[str, Any]:
    """The section digests of a stored ``content``, as the builder computed them."""
    definition = content.get('definition', {})
    section = ManifestBuilder.compute_section_digest
    return {
        'definition': section(definition),
        'odps': section(definition.get('odps', {})),
        'odcs': {cid: section(spec) for cid, spec in definition.get('odcs', {}).items()},
        'semantic_links': section(definition.get('semantic_links', [])),
        'owners': section(definition.get('owners', {})),
        'tags': section(definition.get('tags', [])),
        'assets': section(content.get('evidence', {}).get('assets', [])),
    }


def check_manifest(
    envelope: Dict[str, Any], public_key_bytes: Optional[bytes]
) -> Dict[str, Any]:
    """Independent flags for a stored envelope (Decision 9, the non-live ones).

    ``signature_valid`` is None when no public key is known for ``signature.key_id``.
    """
    content = envelope.get('content', {})
    signature = envelope.get('signature') or {}
    manifest_hash_valid = document_hash(envelope, 'manifest_hash') == envelope.get(
        'manifest_hash')
    content_hash_valid = (
        hash_object(content) == envelope.get('content_hash')
        and recompute_digests(content) == envelope.get('digests')
    )
    return {
        'manifest_hash_valid': manifest_hash_valid,
        'content_hash_valid': content_hash_valid,
        'signature_valid': (
            None if public_key_bytes is None else signature_valid(
                PREFIX_MANIFEST, str(envelope.get('manifest_hash')), signature,
                public_key_bytes)),
    }


# --------------------------------------------------------------- attestations

def seal_attestation(
    *, attestation_type: str, subject: Dict[str, Any], manifest_hash: str, sequence: int,
    previous_attestation_hash: Optional[str], publisher: Dict[str, Any], attested_at: str,
    attested_by: Optional[str], key: SigningKey,
) -> Dict[str, Any]:
    envelope = {
        'attestation_version': ATTESTATION_VERSION,
        'attestation_type': attestation_type,
        'subject': subject,
        'manifest_hash': manifest_hash,
        'chain': {'sequence': sequence, 'previous_attestation_hash': previous_attestation_hash},
        'publisher': publisher,
        'attested_at': attested_at,
        'attested_by': attested_by,
    }
    attestation_hash = document_hash(envelope, 'attestation_hash')
    return {**envelope, 'attestation_hash': attestation_hash,
            'signature': sign_hash(PREFIX_ATTESTATION, attestation_hash, key)}


def check_attestation(
    envelope: Dict[str, Any], public_key_bytes: Optional[bytes]
) -> Dict[str, Any]:
    return {
        'attestation_hash_valid': document_hash(envelope, 'attestation_hash') == envelope.get(
            'attestation_hash'),
        'signature_valid': (
            None if public_key_bytes is None else signature_valid(
                PREFIX_ATTESTATION, str(envelope.get('attestation_hash')),
                envelope.get('signature') or {}, public_key_bytes)),
    }


# ---------------------------------------------------- key list and checkpoint

def sign_document(doc: Dict[str, Any], prefix: str, key: SigningKey) -> Dict[str, Any]:
    """``doc`` with a ``signature`` over ``prefix + H(doc)`` (key list, checkpoint)."""
    return {**doc, 'signature': sign_hash(prefix, document_hash(doc), key)}
