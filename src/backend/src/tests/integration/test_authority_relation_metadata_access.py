"""Notes, links, documents and attachments of an Authority Relation follow the
``authority-resolution`` feature (#1773), as an asset follows ``assets``.

Reading needs READ_ONLY on the feature, changing needs READ_WRITE. A user with
only ``data-domains`` gets 403 on the relation's routes, and a row of a relation
they can't read answers as an unknown row (404). Attaching a shared row still
needs ``data-domains`` READ.

A refused request rolls back the test's transaction, so each test makes at most
one refused call, as its last call.
"""
import pytest

from src.app import app
from src.common.features import FeatureAccessLevel
from src.controller.metadata_manager import MetadataManager
from src.models.metadata import RichTextCreate
from src.models.settings import AppRoleCreate

AR_READ = 'Authority reader (#1773)'
AR_WRITE = 'Authority writer (#1773)'
DOMAINS_ONLY = 'Data domains only (#1773)'
AR_READ_DOMAINS = 'Authority reader with domains (#1773)'
RELATION = 'ar-relation-1'
ROLES = {
    AR_READ: {'authority-resolution': FeatureAccessLevel.READ_ONLY},
    AR_WRITE: {'authority-resolution': FeatureAccessLevel.READ_WRITE},
    # data-products: the product's merged read is gated by its own feature (feature-map gate).
    DOMAINS_ONLY: {'data-domains': FeatureAccessLevel.READ_WRITE, 'data-products': FeatureAccessLevel.READ_ONLY},
    # The role reads the product's merged metadata (its feature is data-products, since the
    # feature-map gate) and the relation's notes (authority-resolution): it sees relation notes.
    AR_READ_DOMAINS: {
        'authority-resolution': FeatureAccessLevel.READ_ONLY,
        'data-domains': FeatureAccessLevel.READ_ONLY,
        'data-products': FeatureAccessLevel.READ_ONLY,
    },
}


@pytest.fixture
def act_as(client, mock_test_user):
    """Apply a role to the test user, as the role switcher does."""
    settings_manager = app.state.settings_manager

    def _act_as(role_name: str):
        role = settings_manager.get_app_role_by_name(role_name)
        if role is None:
            role = settings_manager.create_app_role(AppRoleCreate(
                name=role_name, feature_permissions=ROLES.get(role_name, {}),
            ))
        settings_manager.set_applied_role_override_for_user(
            mock_test_user.email, str(role.id), caller_is_admin=True,
        )
        return role

    yield _act_as
    settings_manager.set_applied_role_override_for_user(mock_test_user.email, None)


def _seed_note(db, entity_type: str, entity_id: str) -> str:
    note = MetadataManager().create_rich_text(db, data=RichTextCreate(
        entity_type=entity_type, entity_id=entity_id, title='Note', content_markdown='Body',
    ), user_email='seed@example.com')
    return str(note.id)


def _relation_notes(client):
    return client.get(
        '/api/entities/authority_relation/rich-texts', params={'entity_id': RELATION},
    )


def _code_of(response) -> str:
    return str(response.json().get('detail'))


def test_authority_reader_reads_relation_notes(client, db_session, act_as):
    note_id = _seed_note(db_session, 'authority_relation', RELATION)
    act_as(AR_READ)

    response = _relation_notes(client)

    assert response.status_code == 200, response.text
    assert note_id in {row['id'] for row in response.json()}


def test_authority_writer_creates_relation_note(client, act_as):
    act_as(AR_WRITE)

    response = client.post(
        '/api/entities/authority_relation/rich-texts', params={'entity_id': RELATION},
        json={'entity_type': 'authority_relation', 'entity_id': RELATION,
              'title': 'N', 'content_markdown': 'B'},
    )

    assert response.status_code == 201, response.text


def test_authority_reader_cannot_create_relation_note(client, act_as):
    act_as(AR_READ)

    response = client.post(
        '/api/entities/authority_relation/rich-texts', params={'entity_id': RELATION},
        json={'entity_type': 'authority_relation', 'entity_id': RELATION,
              'title': 'N', 'content_markdown': 'B'},
    )

    assert response.status_code == 403
    assert 'authority-resolution' in _code_of(response)


def test_data_domains_writer_without_authority_access_is_refused(client, db_session, act_as):
    _seed_note(db_session, 'authority_relation', RELATION)
    act_as(DOMAINS_ONLY)

    response = _relation_notes(client)

    assert response.status_code == 403
    assert 'authority-resolution' in _code_of(response)


def test_row_of_unreadable_relation_is_404_by_id(client, db_session, act_as):
    note_id = _seed_note(db_session, 'authority_relation', RELATION)
    act_as(DOMAINS_ONLY)

    response = client.put(f'/api/rich-texts/{note_id}', json={'title': 'N2'})

    assert response.status_code == 404


def test_reader_gets_403_writing_a_relation_note_by_id(client, db_session, act_as):
    note_id = _seed_note(db_session, 'authority_relation', RELATION)
    act_as(AR_READ)

    response = client.put(f'/api/rich-texts/{note_id}', json={'title': 'N2'})

    assert response.status_code == 403


def test_merged_metadata_leaves_out_a_relation_note_for_users_without_authority_access(
        client, db_session, act_as):
    """A relation's note attached to a product is hidden from data-domains-only readers.

    Both readers also get data-products: reading a product's merged metadata needs its own feature
    (the feature-map gate), and the assertion is about the relation filter, not the product gate.
    """
    note_id = _seed_note(db_session, 'authority_relation', RELATION)
    act_as('Admin')
    attach = client.post(
        '/api/entities/data_product/attachments', params={'entity_id': 'product-1'},
        json={'asset_type': 'rich_text', 'asset_id': note_id},
    )
    assert attach.status_code == 201, attach.text

    act_as(AR_READ_DOMAINS)
    seen_by_reader = client.get(
        '/api/entities/data_product/metadata/merged', params={'entity_id': 'product-1'},
    ).json()
    act_as(DOMAINS_ONLY)
    response = client.get(
        '/api/entities/data_product/metadata/merged', params={'entity_id': 'product-1'},
    )

    assert response.status_code == 200, response.text
    assert note_id in {row['id'] for row in seen_by_reader['rich_texts']}
    assert note_id not in {row['id'] for row in response.json()['rich_texts']}


def test_merged_metadata_with_contracts_also_needs_data_domains(client, db_session, act_as):
    """The merged route returns inheritable contract metadata too, which data-domains covers."""
    act_as(AR_READ)
    refused = client.get(
        '/api/entities/authority_relation/metadata/merged',
        params={'entity_id': RELATION, 'contract_ids': 'contract-1'},
    )
    assert refused.status_code == 403, refused.text
    assert 'data-domains' in _code_of(refused)
    act_as(AR_READ_DOMAINS)
    allowed = client.get(
        '/api/entities/authority_relation/metadata/merged',
        params={'entity_id': RELATION, 'contract_ids': 'contract-1'},
    )
    assert allowed.status_code == 200, allowed.text
