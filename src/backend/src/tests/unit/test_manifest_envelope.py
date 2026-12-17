"""Manifest envelopes: hashing, signing, domain separation and tamper detection (ADR 3, 4, 9)."""
import copy

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from src.common import manifest_envelope as env
from src.common.manifest_builder import (
    ManifestBuilder,
    ManifestDefinition,
    ManifestEvidence,
)
from src.common.manifest_signing import SigningKey


@pytest.fixture
def key():
    return SigningKey.from_private_key(ed25519.Ed25519PrivateKey.generate())


def _sealed(key, sequence=0, previous=None, description='first'):
    definition = ManifestDefinition(
        product_id='p1', version_family_id='f1', version='1.0.0', name='Orders',
        odps={'name': 'Orders', 'description': {'purpose': description}})
    content, digests = ManifestBuilder.build_manifest_content(
        definition, ManifestEvidence(assets=[], quality={'completeness': '0.95'}))
    unsigned = env.build_manifest_envelope(
        subject={'product_id': 'p1', 'version_family_id': 'f1', 'version': '1.0.0'},
        content=content, digests=digests.to_dict(), sequence=sequence,
        previous_manifest_hash=previous,
        publisher={'instance': 'ontos', 'workspace_id': None, 'key_id': key.key_id},
        sealed_at='2026-12-17T10:00:00Z', sealed_by='steward@example.com',
        seal_reason='manual')
    return env.seal_manifest(unsigned, key)


def test_a_sealed_manifest_passes_every_check(key):
    envelope = _sealed(key)

    assert envelope['manifest_hash'].startswith('f1220')
    assert env.check_manifest(envelope, key.public_key_bytes) == {
        'manifest_hash_valid': True, 'content_hash_valid': True, 'signature_valid': True}


def test_the_same_content_gives_the_same_hash(key):
    assert _sealed(key)['content_hash'] == _sealed(key)['content_hash']
    assert _sealed(key)['content_hash'] != _sealed(key, description='second')['content_hash']


def test_a_changed_envelope_member_breaks_the_manifest_hash(key):
    envelope = _sealed(key)
    envelope['sealed_by'] = 'someone.else@example.com'

    checks = env.check_manifest(envelope, key.public_key_bytes)

    assert checks['manifest_hash_valid'] is False


def test_changed_content_breaks_the_content_hash(key):
    envelope = _sealed(key)
    envelope['content']['definition']['odps']['description']['purpose'] = 'edited'

    checks = env.check_manifest(envelope, key.public_key_bytes)

    assert checks['content_hash_valid'] is False


def test_content_and_hash_rewritten_together_still_fail_the_signature(key):
    envelope = _sealed(key)
    forged = copy.deepcopy(envelope)
    forged['content']['definition']['name'] = 'Forged'
    forged['content_hash'] = env.hash_object(forged['content'])
    forged['digests'] = env.recompute_digests(forged['content'])
    forged['manifest_hash'] = env.document_hash(forged, 'manifest_hash')

    checks = env.check_manifest(forged, key.public_key_bytes)

    assert checks['manifest_hash_valid'] and checks['content_hash_valid']
    assert checks['signature_valid'] is False


def test_another_key_does_not_verify(key):
    other = SigningKey.from_private_key(ed25519.Ed25519PrivateKey.generate())

    assert env.check_manifest(_sealed(key), other.public_key_bytes)['signature_valid'] is False


def test_an_unknown_key_leaves_the_signature_unchecked(key):
    assert env.check_manifest(_sealed(key), None)['signature_valid'] is None


def test_a_manifest_signature_is_not_an_attestation_signature(key):
    manifest = _sealed(key)

    assert env.signature_valid(
        env.PREFIX_ATTESTATION, manifest['manifest_hash'], manifest['signature'],
        key.public_key_bytes) is False
    assert env.signature_valid(
        env.PREFIX_MANIFEST, manifest['manifest_hash'], manifest['signature'],
        key.public_key_bytes) is True


def test_an_attestation_is_signed_and_checked(key):
    manifest = _sealed(key)
    attestation = env.seal_attestation(
        attestation_type='published', subject=manifest['subject'],
        manifest_hash=manifest['manifest_hash'], sequence=0, previous_attestation_hash=None,
        publisher=manifest['publisher'], attested_at='2026-12-17T10:01:00Z',
        attested_by='owner@example.com', key=key)

    assert env.check_attestation(attestation, key.public_key_bytes) == {
        'attestation_hash_valid': True, 'signature_valid': True}
    attestation['attestation_type'] = 'decertified'
    assert env.check_attestation(attestation, key.public_key_bytes)[
        'attestation_hash_valid'] is False
    # A manifest signature can't stand for an attestation
    swapped = {**attestation, 'signature': manifest['signature']}
    assert env.check_attestation(swapped, key.public_key_bytes)['signature_valid'] is False


def test_a_signed_document_changes_with_its_prefix(key):
    doc = {'checkpoint_version': env.CHECKPOINT_VERSION, 'sequence': 3}

    as_checkpoint = env.sign_document(doc, env.PREFIX_CHECKPOINT, key)
    as_keylist = env.sign_document(doc, env.PREFIX_KEYLIST, key)

    assert as_checkpoint['signature']['value'] != as_keylist['signature']['value']
    assert env.signature_valid(
        env.PREFIX_CHECKPOINT, env.document_hash(doc), as_checkpoint['signature'],
        key.public_key_bytes)


def test_a_float_in_the_content_is_refused_by_the_builder(key):
    definition = ManifestDefinition(
        product_id='p1', version_family_id='f1', version='1', odps={'x': 0.5})

    with pytest.raises(Exception) as caught:
        ManifestBuilder.build_manifest_content(definition, ManifestEvidence())

    assert 'float_not_allowed' in str(caught.value)
