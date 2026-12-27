"""The manifest store and its APIs (S2 of #997): seal, chain, keys, read and verify.

Through the routes on the test database, with the app's managers and a fixed signing
key in place of the key provider.
"""
import uuid
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi import Request
from databricks.sdk.errors import NotFound
from sqlalchemy.exc import IntegrityError

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.common import manifest_envelope as env
from src.common.dependencies import DBSessionDep
from src.common.manager_dependencies import (
    get_data_contracts_manager,
    get_data_products_manager,
)
from src.common.manifest_signing import KeyProviderError, SigningKey, SigningKeyProvider
from src.controller.manifests_manager import ManifestsManager
from src.db_models.audit_log import AuditLogDb
from src.db_models.data_products import DataProductDb
from src.models.users import UserInfo
from src.repositories.manifests_repository import manifests_repo
from src.routes.manifests_routes import get_manifests_manager

pytestmark = pytest.mark.usefixtures("seeded_product_types")


class _Provider(SigningKeyProvider):
    """A key provider whose key a test can swap (rotation) or break."""

    def __init__(self):
        self.key = ed25519.Ed25519PrivateKey.generate()
        self.broken = False

    def rotate(self):
        self.key = ed25519.Ed25519PrivateKey.generate()

    def get_private_key(self):
        if self.broken:
            raise KeyProviderError('provider down', provider='test')
        return self.key


@pytest.fixture
def provider():
    return _Provider()


class _Catalog:
    """A Unity Catalog whose one table a test can commit to, alter or drop."""

    def __init__(self):
        self.table_id = 'table-1'
        self.version = '3'
        self.columns = [('id', 'bigint', False), ('total', 'decimal(10,2)', True)]
        self.missing = False
        self.tables = self

    def get(self, full_name, **_):
        if self.missing:
            raise NotFound('gone')
        return SimpleNamespace(
            table_id=self.table_id, table_type=SimpleNamespace(value='MANAGED'),
            properties={'delta.lastUpdateVersion': self.version,
                        'delta.lastCommitTimestamp': '1765800000000'},
            delta_runtime_properties_kvpairs=None, view_definition=None,
            columns=[SimpleNamespace(name=n, type_text=t, nullable=nl, position=i)
                     for i, (n, t, nl) in enumerate(self.columns)])


@pytest.fixture
def catalog():
    return _Catalog()


@pytest.fixture
def enabled(provider, catalog):
    """Signing on, with ``provider`` as the key provider and ``catalog`` as Unity Catalog."""
    settings = SimpleNamespace(
        MANIFEST_SIGNING_ENABLED=True, DATABRICKS_APP_NAME='ontos-test',
        DATABRICKS_WORKSPACE_ID='ws-1', MANIFEST_KEY_PROVIDER=None, ENV='TEST')

    def _manager(request: Request, db: DBSessionDep):
        return ManifestsManager(
            db, settings, get_data_products_manager(request),
            get_data_contracts_manager(request), key_provider=provider,
            workspace_client_factory=lambda: catalog)

    app.dependency_overrides[get_manifests_manager] = _manager
    yield settings
    app.dependency_overrides.pop(get_manifests_manager, None)


@pytest.fixture
def disabled():
    settings = SimpleNamespace(
        MANIFEST_SIGNING_ENABLED=False, DATABRICKS_APP_NAME='ontos-test',
        DATABRICKS_WORKSPACE_ID=None, MANIFEST_KEY_PROVIDER=None, ENV='TEST')

    def _manager(request: Request, db: DBSessionDep):
        return ManifestsManager(
            db, settings, get_data_products_manager(request),
            get_data_contracts_manager(request))

    app.dependency_overrides[get_manifests_manager] = _manager
    yield
    app.dependency_overrides.pop(get_manifests_manager, None)


def _product(client, name='Orders', purpose='Order analytics', version='1.0.0'):
    payload = {
        'id': str(uuid.uuid4()), 'name': name, 'version': version,
        'productType': 'sourceAligned', 'status': 'draft', 'owner': 'test@example.com',
        'description': {'purpose': purpose},
        'outputPorts': [{'name': 'orders', 'version': '1.0.0', 'type': 'table',
                         'assetType': 'table', 'assetIdentifier': 'main.sales.orders'}],
    }
    response = client.post('/api/data-products', json=payload)
    assert response.status_code in (200, 201), response.text
    return response.json()['id']


def _seal(client, product_id):
    return client.post(f'/api/data-products/{product_id}/manifests')


def _edit(client, product_id, **changes):
    body = client.get(f'/api/data-products/{product_id}').json()
    body.update(changes)
    response = client.put(f'/api/data-products/{product_id}', json=body)
    assert response.status_code == 200, response.text


def test_no_manifest_route_runs_on_the_event_loop():
    """Secrets and Unity Catalog calls are synchronous: every handler must be a plain def."""
    import inspect
    from src.routes.manifests_routes import router

    handlers = [route.endpoint for route in router.routes]

    assert handlers
    assert not [h.__name__ for h in handlers if inspect.iscoroutinefunction(h)]


# ----------------------------------------------------------------- disabled

def test_every_manifest_route_answers_409_while_signing_is_disabled(client, disabled):
    product_id = _product(client)

    for method, path in (
        ('post', f'/api/data-products/{product_id}/manifests'),
        ('get', f'/api/data-products/{product_id}/manifests'),
        ('get', '/api/manifests/keys'),
        ('get', '/api/manifests/fabc'),
        ('get', '/api/manifests/fabc/attestations'),
        ('get', '/api/manifests/fabc/verify'),
    ):
        response = getattr(client, method)(path)
        assert response.status_code == 409, (path, response.text)
        assert 'MANIFEST_SIGNING_ENABLED' in response.text


# --------------------------------------------------------------------- seal

def test_the_first_seal_starts_the_chain_and_is_signed(client, enabled, provider):
    product_id = _product(client)

    response = _seal(client, product_id)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body['created'] is True
    manifest = body['manifest']
    assert manifest['sequence'] == 0
    assert manifest['previous_manifest_hash'] is None
    assert manifest['seal_reason'] == 'manual'
    envelope = manifest['envelope']
    public_key = SigningKey.from_private_key(provider.key).public_key_bytes
    assert env.check_manifest(envelope, public_key) == {
        'manifest_hash_valid': True, 'content_hash_valid': True, 'signature_valid': True}
    assert envelope['subject']['product_id'] == product_id
    assert envelope['publisher']['instance'] == 'ontos-test'


def test_sealing_unchanged_content_returns_the_existing_manifest(client, enabled):
    product_id = _product(client)
    first = _seal(client, product_id).json()['manifest']

    again = _seal(client, product_id)

    assert again.status_code == 200
    assert again.json()['created'] is False
    assert again.json()['manifest']['manifest_hash'] == first['manifest_hash']
    chain = client.get(f'/api/data-products/{product_id}/manifests').json()
    assert len(chain['manifests']) == 1


def test_a_changed_description_appends_to_the_chain(client, enabled):
    product_id = _product(client)
    first = _seal(client, product_id).json()['manifest']
    _edit(client, product_id, description={'purpose': 'Revenue analytics'})

    second = _seal(client, product_id)

    assert second.status_code == 201
    manifest = second.json()['manifest']
    assert manifest['sequence'] == 1
    assert manifest['previous_manifest_hash'] == first['manifest_hash']
    assert manifest['content_hash'] != first['content_hash']


def test_a_status_change_does_not_change_the_content(client, enabled, db_session):
    product_id = _product(client)
    first = _seal(client, product_id).json()['manifest']
    db_session.query(DataProductDb).filter(DataProductDb.id == product_id).update(
        {'status': 'sandbox'})
    db_session.commit()

    again = _seal(client, product_id)

    assert again.json()['created'] is False
    assert again.json()['manifest']['content_hash'] == first['content_hash']


def test_sealing_an_unknown_product_is_404(client, enabled):
    assert _seal(client, str(uuid.uuid4())).status_code == 404


def test_the_seal_carries_the_compliance_template_values(client, enabled, db_session):
    from src.controller.compliance_templates_manager import compliance_templates_manager
    from src.models.compliance_templates import (
        ComplianceFieldCreate,
        ComplianceTemplateCreate,
        ComplianceValueWrite,
    )
    for old in compliance_templates_manager.list_templates(db_session, entity_type='data_product'):
        compliance_templates_manager.delete_template(db_session, template_id=old.id)
    template = compliance_templates_manager.create_template(
        db_session, payload=ComplianceTemplateCreate(
            name='Governance', entity_type='data_product',
            fields=[ComplianceFieldCreate(key='tier', label='Tier', reference_id='tier')]),
        user_email='admin@example.com')
    template = compliance_templates_manager.set_active(
        db_session, template_id=template.id, active=True)
    product_id = _product(client)

    def _set_tier(value):
        compliance_templates_manager.replace_values(
            db_session, entity_type='data_product', entity_id=product_id,
            writes=[ComplianceValueWrite(field_id=template.fields[0].id, value=value)],
            user_email='admin@example.com')

    _set_tier('gold-tier-value')
    manifest = _seal(client, product_id).json()['manifest']
    assert 'gold-tier-value' in str(manifest['envelope']['content']['definition']['odps'])

    _set_tier('silver-tier-value')
    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()
    assert verdict['content_drift']['modified'] is True
    assert 'odps' in verdict['content_drift']['sections']


def test_a_float_in_the_product_fails_the_seal_with_422_and_its_path(client, enabled):
    product_id = _product(client)
    _edit(client, product_id, customProperties=[{'property': 'ratio', 'value': 0.5}])

    response = _seal(client, product_id)

    assert response.status_code == 422, response.text
    assert 'float_not_allowed' in response.text
    assert client.get(f'/api/data-products/{product_id}/manifests').json()['manifests'] == []


def test_a_key_provider_failure_is_a_503_and_stores_nothing(client, enabled, provider):
    product_id = _product(client)
    provider.broken = True

    response = _seal(client, product_id)

    assert response.status_code == 503, response.text
    assert response.json()['detail']['code'] == 'key_provider_error'
    provider.broken = False
    assert client.get(f'/api/data-products/{product_id}/manifests').json()['manifests'] == []


def test_a_seal_is_audited(client, enabled, db_session):
    product_id = _product(client)
    _seal(client, product_id)

    actions = [row.action for row in db_session.query(AuditLogDb).all()]

    assert 'SEAL_MANIFEST' in actions


# -------------------------------------------------------------------- chain

def test_the_chain_comes_with_a_signed_checkpoint_of_its_head(client, enabled, provider):
    product_id = _product(client)
    _seal(client, product_id)
    _edit(client, product_id, description={'purpose': 'Revenue analytics'})
    head = _seal(client, product_id).json()['manifest']

    chain = client.get(f'/api/data-products/{product_id}/manifests').json()

    assert [m['sequence'] for m in chain['manifests']] == [0, 1]
    checkpoint = chain['checkpoint']
    assert checkpoint['head_manifest_hash'] == head['manifest_hash']
    assert checkpoint['sequence'] == 1
    doc = {k: v for k, v in checkpoint.items() if k != 'signature'}
    assert env.signature_valid(
        env.PREFIX_CHECKPOINT, env.document_hash(doc), checkpoint['signature'],
        SigningKey.from_private_key(provider.key).public_key_bytes)


def test_the_chain_is_readable_without_the_key_provider(client, enabled, provider):
    product_id = _product(client)
    _seal(client, product_id)
    provider.broken = True

    response = client.get(f'/api/data-products/{product_id}/manifests')

    assert response.status_code == 200
    assert response.json()['checkpoint'] is None
    assert response.json()['checkpoint_error'] == 'key_provider_error'
    assert len(response.json()['manifests']) == 1


def test_the_chain_of_a_product_without_manifests_is_empty(client, enabled):
    chain = client.get(f'/api/data-products/{_product(client)}/manifests').json()

    assert chain['manifests'] == [] and chain['checkpoint'] is None


def test_the_chain_of_an_unknown_product_is_404(client, enabled):
    assert client.get(f'/api/data-products/{uuid.uuid4()}/manifests').status_code == 404


# ------------------------------------------------------- append-only store

def test_the_store_refuses_a_fork_and_a_duplicate(client, enabled, db_session):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    envelope = manifest['envelope']

    duplicate = {**envelope}
    with pytest.raises(IntegrityError):
        manifests_repo.add_manifest(db_session, envelope=duplicate)

    forked = {**envelope, 'manifest_hash': 'f1220' + 'ab' * 32}
    with pytest.raises(IntegrityError):
        manifests_repo.add_manifest(db_session, envelope=forked)


def test_the_repository_has_no_update_or_delete():
    """Every public method is listed: a new one must be added here, by name, as a read or
    an insert. The one UPDATE is ``clear_seal_failures``, on the failure log only."""
    names = {n for n in dir(manifests_repo) if not n.startswith('_')}
    inserts = {'add_manifest', 'add_attestation', 'add_key_event', 'add_seal_failure'}
    reads = {
        'get_manifest', 'get_family_head', 'get_latest_for_product', 'list_family_chain',
        'get_attestation_head', 'list_attestations_for_manifest',
        'list_attestations_for_product', 'list_key_events', 'get_last_seal_failure',
        'count_manifests',
    }

    assert names == inserts | reads | {'clear_seal_failures'}


def test_manifests_outlive_their_product(client, enabled, db_session):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    db_session.query(DataProductDb).filter(DataProductDb.id == product_id).delete()
    db_session.commit()

    assert manifests_repo.get_manifest(db_session, manifest['manifest_hash']) is not None


# --------------------------------------------------------------- read paths

def test_a_manifest_and_its_attestations_are_read_by_hash(client, enabled, db_session):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']

    fetched = client.get(f"/api/manifests/{manifest['manifest_hash']}")
    attestations = client.get(f"/api/manifests/{manifest['manifest_hash']}/attestations")

    assert fetched.status_code == 200
    assert fetched.json()['envelope'] == manifest['envelope']
    assert attestations.status_code == 200 and attestations.json() == []


def test_an_unknown_manifest_is_404(client, enabled):
    for path in ('', '/attestations', '/verify'):
        assert client.get(f'/api/manifests/f1220deadbeef{path}').status_code == 404


def test_attestations_chain_per_product_and_reference_the_manifest(
        client, enabled, provider, db_session):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    manager = ManifestsManager(
        db_session, enabled, app.state.data_products_manager,
        app.state.data_contracts_manager, key_provider=provider)

    first = manager.attest(product_id, 'published', manifest['manifest_hash'], 'owner')
    second = manager.attest(product_id, 'unpublished', manifest['manifest_hash'], 'owner')

    assert (first.sequence, second.sequence) == (0, 1)
    assert second.previous_attestation_hash == first.attestation_hash
    listed = client.get(f"/api/manifests/{manifest['manifest_hash']}/attestations").json()
    assert [a['attestation_type'] for a in listed] == ['published', 'unpublished']
    chain = client.get(f'/api/data-products/{product_id}/manifests').json()
    assert chain['checkpoint']['attestation_heads'][product_id]['sequence'] == 1


# --------------------------------------------------------------------- keys

def test_the_key_list_is_signed_and_names_the_active_key(client, enabled, provider):
    keys = client.get('/api/manifests/keys')

    assert keys.status_code == 200, keys.text
    body = keys.json()
    signing = SigningKey.from_private_key(provider.key)
    assert [(k['key_id'], k['status']) for k in body['keys']] == [(signing.key_id, 'active')]
    doc = {k: v for k, v in body.items() if k != 'signature'}
    assert env.signature_valid(
        env.PREFIX_KEYLIST, env.document_hash(doc), body['signature'],
        signing.public_key_bytes)
    assert body['keys'][0]['public_key'] == env.b64url(signing.public_key_bytes)


def test_rotation_retires_the_old_key_and_old_manifests_still_verify(client, enabled, provider):
    product_id = _product(client)
    old = _seal(client, product_id).json()['manifest']
    old_key = SigningKey.from_private_key(provider.key).key_id
    provider.rotate()
    _edit(client, product_id, description={'purpose': 'Revenue analytics'})
    new = _seal(client, product_id).json()['manifest']

    keys = {k['key_id']: k for k in client.get('/api/manifests/keys').json()['keys']}

    assert keys[old_key]['status'] == 'retired' and keys[old_key]['retired_at']
    assert new['key_id'] != old_key
    assert sum(1 for k in keys.values() if k['status'] == 'active') == 1
    verdict = client.get(f"/api/manifests/{old['manifest_hash']}/verify").json()
    assert verdict['verified'] is True and verdict['key_status'] == 'retired'


def test_revoking_a_key_is_admin_only_and_makes_its_manifests_fail(client, enabled, provider):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    key_id = manifest['key_id']

    revoked = client.post(
        f'/api/manifests/keys/{key_id}/revoke', json={'reason': 'laptop stolen'})

    assert revoked.status_code == 200, revoked.text
    assert revoked.json()['status'] == 'revoked'
    assert revoked.json()['reason'] == 'laptop stolen'
    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify").json()
    assert verdict['key_status'] == 'revoked' and verdict['verified'] is False
    assert verdict['signature_valid'] is True
    again = client.post(f'/api/manifests/keys/{key_id}/revoke', json={'reason': 'again'})
    assert again.status_code == 409
    assert client.post(
        '/api/manifests/keys/ed25519:unknown/revoke', json={'reason': 'x'}).status_code == 404


def test_the_key_list_still_shows_a_revocation_when_no_key_can_sign(client, enabled, provider):
    key_id = _seal(client, _product(client)).json()['manifest']['key_id']
    client.post(f'/api/manifests/keys/{key_id}/revoke', json={'reason': 'compromised'})

    response = client.get('/api/manifests/keys')

    assert response.status_code == 200, response.text
    body = response.json()
    assert [(k['key_id'], k['status']) for k in body['keys']] == [(key_id, 'revoked')]
    assert body['signature'] is None and body['signature_error'] == 'signing_key_revoked'
    # A new key signs it again
    provider.rotate()
    signed = client.get('/api/manifests/keys').json()
    assert signed['signature'] and 'signature_error' not in signed
    assert {k['status'] for k in signed['keys']} == {'revoked', 'active'}


def test_sealing_stops_when_the_active_key_is_revoked(client, enabled, provider):
    product_id = _product(client)
    key_id = _seal(client, product_id).json()['manifest']['key_id']
    client.post(f'/api/manifests/keys/{key_id}/revoke', json={'reason': 'compromised'})
    _edit(client, product_id, description={'purpose': 'Revenue analytics'})

    response = _seal(client, product_id)

    assert response.status_code == 503, response.text
    provider.rotate()
    assert _seal(client, product_id).status_code == 201


def test_unchanged_content_is_sealed_again_after_its_key_is_revoked(client, enabled, provider):
    product_id = _product(client)
    old = _seal(client, product_id).json()['manifest']
    client.post(f"/api/manifests/keys/{old['key_id']}/revoke", json={'reason': 'compromised'})
    provider.rotate()

    again = _seal(client, product_id)

    assert again.status_code == 201, again.text
    new = again.json()['manifest']
    assert new['key_id'] != old['key_id'] and new['content_hash'] == old['content_hash']
    assert new['previous_manifest_hash'] == old['manifest_hash']
    verdict = client.get(f"/api/manifests/{new['manifest_hash']}/verify").json()
    assert verdict['verified'] is True and verdict['key_status'] == 'active'


def test_a_retired_key_restored_in_the_provider_is_not_reactivated(client, enabled, provider):
    product_id = _product(client)
    old_key = provider.key
    _seal(client, product_id)
    provider.rotate()
    _edit(client, product_id, description={'purpose': 'Revenue analytics'})
    _seal(client, product_id)
    provider.key = old_key
    _edit(client, product_id, description={'purpose': 'Churn analytics'})

    refused = _seal(client, product_id)

    assert refused.status_code == 503, refused.text
    assert refused.json()['detail']['code'] == 'signing_key_retired'
    keys = client.get('/api/manifests/keys').json()
    assert keys['signature'] is None and keys['signature_error'] == 'signing_key_retired'
    assert sorted(k['status'] for k in keys['keys']) == ['active', 'retired']


def test_the_key_list_is_served_when_the_workspace_client_fails(client, enabled, db_session):
    settings = SimpleNamespace(**{**vars(enabled), 'MANIFEST_KEY_PROVIDER': 'databricks_secrets'})

    def _no_client():
        raise RuntimeError('workspace unreachable')

    manager = ManifestsManager(
        db_session, settings, app.state.data_products_manager,
        app.state.data_contracts_manager, workspace_client_factory=_no_client)

    keys = manager.get_key_list()

    assert keys['signature'] is None and keys['signature_error'] == 'key_provider_error'


def test_a_concurrent_revoke_of_the_same_key_is_a_409(client, enabled, provider, db_session):
    from src.controller.manifests_manager import ManifestError
    key_id = _seal(client, _product(client)).json()['manifest']['key_id']
    manager = ManifestsManager(
        db_session, enabled, app.state.data_products_manager,
        app.state.data_contracts_manager, key_provider=provider)
    stale = manager._key_states()
    # The other request revokes it between this one's read and its write
    client.post(f'/api/manifests/keys/{key_id}/revoke', json={'reason': 'first'})
    manager._key_states = lambda: stale

    with pytest.raises(ManifestError) as raised:
        manager.revoke_key(key_id, 'second', 'admin')

    assert raised.value.code == 'key_already_revoked'


def test_an_attestation_names_a_manifest_of_its_own_product(
        client, enabled, provider, db_session):
    from src.controller.manifests_manager import ManifestError
    manifest = _seal(client, _product(client)).json()['manifest']
    other = _product(client, name='Invoices')
    manager = ManifestsManager(
        db_session, enabled, app.state.data_products_manager,
        app.state.data_contracts_manager, key_provider=provider)

    with pytest.raises(ManifestError) as raised:
        manager.attest(other, 'published', manifest['manifest_hash'], 'owner')

    assert raised.value.code == 'manifest_not_found'
    assert manifests_repo.get_attestation_head(db_session, other) is None


# ------------------------------------------------------------------- verify

def test_a_fresh_manifest_verifies(client, enabled):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()

    assert verdict['verified'] is True
    assert verdict['signature_valid'] and verdict['manifest_hash_valid']
    assert verdict['content_hash_valid'] and verdict['chain_valid'] and verdict['is_head']
    assert verdict['trust_anchor'] == 'instance'
    assert verdict['content_drift']['modified'] is False
    assert verdict['data_drift']['changed'] is False
    assert verdict['schema_drift']['changed'] is False


def test_a_definition_edited_after_the_seal_is_reported_as_modified(client, enabled):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    _edit(client, product_id, description={'purpose': 'Revenue analytics'})

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()

    assert verdict['content_drift']['modified'] is True
    assert 'odps' in verdict['content_drift']['sections']
    # The stored evidence is still sound: drift is reported beside it
    assert verdict['verified'] is True


def test_a_tampered_stored_envelope_fails_verification(client, enabled, db_session):
    from src.db_models.manifests import DataProductManifestDb
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    row = db_session.query(DataProductManifestDb).filter_by(
        manifest_hash=manifest['manifest_hash']).one()
    tampered = {**row.envelope, 'content': {**row.envelope['content'], 'evidence': {
        'assets': [], 'quality': {'completeness': '1.00'}}}}
    row.envelope = tampered
    db_session.commit()

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify").json()

    assert verdict['content_hash_valid'] is False and verdict['verified'] is False


def test_a_domain_change_is_reported_as_its_own_section(client, enabled, db_session):
    from src.db_models.data_domains import DataDomain
    from src.repositories.entity_domain_association_repository import entity_domain_repo
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    domain = DataDomain(
        id=str(uuid.uuid4()), name=f'Sales {uuid.uuid4().hex[:6]}', created_by='admin')
    db_session.add(domain)
    db_session.flush()
    entity_domain_repo.set_domains_for_entity(
        db_session, entity_type='data_product', entity_id=product_id, domain_ids=[domain.id])
    db_session.commit()

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()

    assert verdict['content_drift']['modified'] is True
    assert 'domains' in verdict['content_drift']['sections']


def test_a_product_that_can_no_longer_be_sealed_is_reported_not_failed(
        client, enabled, monkeypatch):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    path = f"/api/manifests/{manifest['manifest_hash']}/verify?live=true"
    _edit(client, product_id, customProperties=[{'property': 'ratio', 'value': 0.5}])

    floated = client.get(path)

    assert floated.status_code == 200, floated.text
    assert floated.json()['content_drift'] == {
        'modified': None, 'sections': [], 'contracts': [], 'reason': 'float_not_allowed'}
    assert floated.json()['verified'] is True

    def _broken(*args, **kwargs):
        raise RuntimeError('dataset hierarchy unavailable')

    monkeypatch.setattr(app.state.data_products_manager, 'build_odps_export', _broken)
    failed = client.get(path)

    assert failed.status_code == 200, failed.text
    assert failed.json()['content_drift']['reason'] == 'export_failed'


def test_an_older_manifest_is_valid_but_not_the_head(client, enabled):
    product_id = _product(client)
    first = _seal(client, product_id).json()['manifest']
    _edit(client, product_id, description={'purpose': 'Revenue analytics'})
    _seal(client, product_id)

    verdict = client.get(f"/api/manifests/{first['manifest_hash']}/verify").json()

    assert verdict['chain_valid'] and verdict['verified'] and verdict['is_head'] is False


def _three_seals(client, product_id):
    hashes = []
    for purpose in ('Order analytics v0', 'Order analytics v1', 'Order analytics v2'):
        _edit(client, product_id, description={'purpose': purpose})
        hashes.append(_seal(client, product_id).json()['manifest']['manifest_hash'])
    return hashes


def test_a_removed_manifest_breaks_the_chain_even_when_the_columns_are_relinked(
        client, enabled, db_session):
    from src.db_models.manifests import DataProductManifestDb
    product_id = _product(client)
    first, middle, last = _three_seals(client, product_id)
    rows = db_session.query(DataProductManifestDb)
    rows.filter_by(manifest_hash=middle).delete()
    rows.filter_by(manifest_hash=last).update(
        {'sequence': 1, 'previous_manifest_hash': first})
    db_session.commit()

    verdict = client.get(f'/api/manifests/{last}/verify').json()

    # The row columns now form a valid chain; the signed envelope says sequence 2
    assert verdict['signature_valid'] and verdict['manifest_hash_valid']
    assert verdict['columns_match_envelope'] is False
    assert verdict['chain_valid'] is False
    assert verdict['chain_complete'] == 'incomplete'
    assert verdict['verified'] is False
    # The first manifest is still sound, but the family chain isn't complete any more
    head = client.get(f'/api/manifests/{first}/verify').json()
    assert head['chain_valid'] and head['verified']
    assert head['chain_complete'] == 'incomplete'


def test_an_intact_chain_is_complete(client, enabled):
    product_id = _product(client)
    first, _, last = _three_seals(client, product_id)

    for manifest_hash in (first, last):
        verdict = client.get(f'/api/manifests/{manifest_hash}/verify').json()
        assert verdict['columns_match_envelope'] and verdict['chain_valid']
        assert verdict['chain_complete'] == 'complete'


def test_the_checkpoint_signs_the_head_envelope_not_its_columns(client, enabled, db_session):
    from src.db_models.manifests import DataProductManifestDb
    product_id = _product(client)
    *_, last = _three_seals(client, product_id)
    db_session.query(DataProductManifestDb).filter_by(manifest_hash=last).update(
        {'sequence': 7})
    db_session.commit()

    checkpoint = client.get(f'/api/data-products/{product_id}/manifests').json()['checkpoint']

    assert (checkpoint['sequence'], checkpoint['head_manifest_hash']) == (2, last)


# -------------------------------------------------------------- permissions

@pytest.fixture
def as_group(client):
    def _switch(email, group):
        async def _override():
            return UserInfo(username=email, email=email, user=email, ip='127.0.0.1',
                            groups=[group])

        app.dependency_overrides[get_user_details_from_sdk] = _override

    yield _switch
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


def test_a_read_only_user_reads_but_does_not_seal_or_revoke(
        client, enabled, db_session, as_group):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    db_session.query(DataProductDb).filter(DataProductDb.id == product_id).update(
        {'status': 'active'})
    db_session.commit()
    as_group('consumer@example.com', 'data-consumers')

    assert client.get(f'/api/data-products/{product_id}/manifests').status_code == 200
    assert client.get(f"/api/manifests/{manifest['manifest_hash']}").status_code == 200
    assert client.get(f"/api/manifests/{manifest['manifest_hash']}/verify").status_code == 200
    assert client.get('/api/manifests/keys').status_code == 200
    assert _seal(client, product_id).status_code == 403
    assert client.post(
        f"/api/manifests/keys/{manifest['key_id']}/revoke", json={'reason': 'x'}
    ).status_code == 403


def test_a_producer_who_does_not_own_the_product_does_not_seal_it(
        client, enabled, db_session, as_group):
    product_id = _product(client)
    as_group('producer@example.com', 'data-producers')

    # An unpublished draft of another team: the 404 of reading it, and nothing sealed
    hidden = _seal(client, product_id)
    assert (hidden.status_code, hidden.json()) == (404, {'detail': 'Data product not found'})
    assert 'envelope' not in hidden.text
    # Published, so readable, but not theirs
    db_session.query(DataProductDb).filter(DataProductDb.id == product_id).update(
        {'status': 'active'})
    db_session.commit()
    refused = _seal(client, product_id)
    assert refused.status_code == 403, refused.text
    assert refused.json()['detail']['code'] == 'not_product_owner'
    assert manifests_repo.get_latest_for_product(db_session, product_id) is None


def test_a_manifest_of_an_unpublished_product_is_hidden_from_a_consumer(
        client, enabled, as_group):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    as_group('consumer@example.com', 'data-consumers')

    assert client.get(f'/api/data-products/{product_id}/manifests').status_code == 404
    for path in ('', '/attestations', '/verify'):
        assert client.get(f"/api/manifests/{manifest['manifest_hash']}{path}").status_code == 404


def test_a_consumer_reads_the_chain_without_a_draft_version_of_the_family(
        client, enabled, db_session, as_group):
    v1 = _product(client)
    v2 = _product(client, purpose='Secret draft plans', version='2.0.0')
    family = db_session.query(DataProductDb).filter(DataProductDb.id == v1).one()
    db_session.query(DataProductDb).filter(DataProductDb.id == v2).update(
        {'version_family_id': family.version_family_id})
    db_session.query(DataProductDb).filter(DataProductDb.id == v1).update({'status': 'active'})
    db_session.commit()
    sealed_v1 = _seal(client, v1).json()['manifest']
    sealed_v2 = _seal(client, v2).json()['manifest']
    assert sealed_v2['previous_manifest_hash'] == sealed_v1['manifest_hash']
    as_group('consumer@example.com', 'data-consumers')

    assert client.get(f'/api/data-products/{v2}/manifests').status_code == 404
    response = client.get(f'/api/data-products/{v1}/manifests')

    assert response.status_code == 200, response.text
    assert 'Secret draft plans' not in response.text
    published, draft = response.json()['manifests']
    assert published['envelope'] == sealed_v1['envelope'] and published['redacted'] is False
    assert draft == {
        'manifest_hash': sealed_v2['manifest_hash'], 'product_id': v2, 'version': '2.0.0',
        'sequence': 1, 'previous_manifest_hash': sealed_v1['manifest_hash'],
        'redacted': True, 'version_family_id': None, 'content_hash': None,
        'seal_reason': None, 'sealed_at': None, 'sealed_by': None, 'key_id': None,
        'envelope': None}


def test_a_manifest_of_a_deleted_product_is_for_admins_only(
        client, enabled, db_session, as_group):
    product_id = _product(client)
    manifest = _seal(client, product_id).json()['manifest']
    db_session.query(DataProductDb).filter(DataProductDb.id == product_id).delete()
    db_session.commit()

    assert client.get(f"/api/manifests/{manifest['manifest_hash']}").status_code == 200
    as_group('consumer@example.com', 'data-consumers')
    assert client.get(f"/api/manifests/{manifest['manifest_hash']}").status_code == 404


def test_a_producer_does_not_revoke_keys(client, enabled, as_group):
    as_group('producer@example.com', 'data-producers')

    response = client.post('/api/manifests/keys/ed25519:abc/revoke', json={'reason': 'x'})

    assert response.status_code == 403


# ----------------------------------------------------- Unity Catalog digests

def _assets(manifest):
    return manifest['envelope']['content']['evidence']['assets']


def test_the_seal_pins_the_output_port_table(client, enabled, catalog):
    manifest = _seal(client, _product(client)).json()['manifest']

    [asset] = _assets(manifest)

    assert asset['asset_identifier'] == 'main.sales.orders' and asset['port'] == 'orders'
    assert asset['table_id'] == 'table-1' and asset['delta_last_update_version'] == 3
    assert asset['verifiable'] is True and asset['schema_digest'].startswith('f1220')


def test_a_table_that_cannot_be_read_is_sealed_as_unavailable(client, enabled, catalog):
    catalog.missing = True

    manifest = _seal(client, _product(client)).json()['manifest']

    [asset] = _assets(manifest)
    assert (asset['status'], asset['reason'], asset['verifiable']) == (
        'unavailable', 'not_found', False)


def test_a_new_delta_commit_is_data_drift_and_the_seal_still_verifies(
        client, enabled, catalog):
    manifest = _seal(client, _product(client)).json()['manifest']
    catalog.version = '4'

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()

    assert verdict['verified'] is True
    assert verdict['data_drift'] == {'changed': True, 'assets': [{
        'port': 'orders', 'asset_identifier': 'main.sales.orders', 'reason': 'data_changed'}]}
    assert verdict['schema_drift']['changed'] is False


def test_an_altered_column_is_schema_drift(client, enabled, catalog):
    manifest = _seal(client, _product(client)).json()['manifest']
    catalog.version = '5'
    catalog.columns = [('id', 'bigint', False), ('total', 'double', True)]

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()

    assert verdict['schema_drift']['assets'][0]['reason'] == 'schema_changed'


def test_a_dropped_and_recreated_table_is_reported(client, enabled, catalog):
    manifest = _seal(client, _product(client)).json()['manifest']
    catalog.table_id = 'table-2'

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()

    assert verdict['data_drift']['assets'][0]['reason'] == 'table_recreated'


def test_a_table_gone_after_the_seal_is_unavailable_not_drift(client, enabled, catalog):
    manifest = _seal(client, _product(client)).json()['manifest']
    catalog.missing = True

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify?live=true").json()

    assert verdict['unavailable_assets'] == [{
        'port': 'orders', 'asset_identifier': 'main.sales.orders', 'reason': 'not_found'}]
    assert verdict['data_drift']['changed'] is None


def test_the_drift_checks_only_run_when_live(client, enabled, catalog):
    manifest = _seal(client, _product(client)).json()['manifest']
    catalog.version = '9'

    verdict = client.get(f"/api/manifests/{manifest['manifest_hash']}/verify").json()

    assert verdict['data_drift'] is None and verdict['schema_drift'] is None


def test_a_new_commit_changes_the_next_seal(client, enabled, catalog):
    product_id = _product(client)
    first = _seal(client, product_id).json()['manifest']
    catalog.version = '4'

    second = _seal(client, product_id)

    assert second.status_code == 201
    assert second.json()['manifest']['content_hash'] != first['content_hash']
