"""Tag reads of an asset follow the asset read rule, as its notes do (follow-up of #1502).

Asset tags live in the shared tag store (``entity_tag_associations``, entity type
``asset``). Reading them needs ``tags`` Read-only and, for an asset, the right to
read that asset (``asset_access.ensure_asset_readable``: ``assets`` Read/Write, or
a link to a Data Product the user can access):

- ``GET /api/entities/asset/{id}/tags`` answers 403 ``asset_read_denied``, as the
  asset's notes do;
- ``GET /api/tags/{tag_id}/entities`` leaves out the assets the user can't read and
  keeps every other entity;
- the assistant's ``list_entity_tags`` tool answers as for a missing entity.

The persona: a custom role with ``tags`` and ``data-products`` Read-only and no
``assets`` (no default role but Admin has ``tags``). A refused request rolls back
the test's transaction, so it is each test's last call.
"""
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.app import app
from src.common.features import FeatureAccessLevel
from src.controller.assets_manager import AssetsManager
from src.controller.tags_manager import TagsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.models.settings import AppRoleCreate
from src.models.tags import TagCreate
from src.tools.base import ToolCaller, ToolContext
from src.tools.read_access import NOT_READABLE
from src.tools.registry import create_default_registry

TAG_READER = 'Tag reader (asset tags)'
TAG_READER_PERMISSIONS = {
    'tags': FeatureAccessLevel.READ_ONLY,
    'data-products': FeatureAccessLevel.READ_ONLY,
}
ASSET_EDITOR = 'Tag reader, assets Read/Write (asset tags)'
ASSET_EDITOR_PERMISSIONS = {**TAG_READER_PERMISSIONS, 'assets': FeatureAccessLevel.READ_WRITE}
ROLES = {TAG_READER: TAG_READER_PERMISSIONS, ASSET_EDITOR: ASSET_EDITOR_PERMISSIONS}


def _asset(db, name):
    asset_type = AssetTypeDb(name=f'Type {uuid.uuid4().hex[:8]}', category='data')
    db.add(asset_type)
    db.flush()
    row = AssetDb(name=name, asset_type_id=asset_type.id, platform='databricks')
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def world(db_session):
    """Two assets and a data product, all tagged with the same tag."""
    hidden = _asset(db_session, 'hidden')
    readable = _asset(db_session, 'readable')
    tags = TagsManager()
    tag = tags.create_tag(
        db_session, tag_in=TagCreate(name=f'pii{uuid.uuid4().hex[:6]}'), user_email='seed@x',
    )
    product_id = str(uuid.uuid4())
    for entity_type, entity_id in (
        ('asset', str(hidden.id)), ('asset', str(readable.id)), ('data_product', product_id),
    ):
        tags.add_tag_to_entity(
            db_session, entity_id=entity_id, entity_type=entity_type, tag_id=tag.id,
            assigned_value=None, user_email='seed@x',
        )
    db_session.commit()
    return SimpleNamespace(
        hidden=str(hidden.id), readable=str(readable.id), product=product_id, tag=tag,
    )


@pytest.fixture
def act_as(client, mock_test_user):
    """Apply a role to the test user, as the role switcher does."""
    settings_manager = app.state.settings_manager

    def _act_as(role_name: str):
        role = settings_manager.get_app_role_by_name(role_name)
        if role is None and role_name in ROLES:
            role = settings_manager.create_app_role(AppRoleCreate(
                name=role_name, feature_permissions=ROLES[role_name],
            ))
        assert role is not None, role_name
        settings_manager.set_applied_role_override_for_user(
            mock_test_user.email, str(role.id), caller_is_admin=True,
        )
        return role

    yield _act_as
    settings_manager.set_applied_role_override_for_user(mock_test_user.email, None)


@pytest.fixture
def readable_asset(monkeypatch, world):
    """The asset read rule (#347) answers yes for ``world.readable`` only."""
    readable = uuid.UUID(world.readable)
    monkeypatch.setattr(
        AssetsManager, 'is_asset_accessible',
        lambda self, db, *, asset_id, data_products_manager, is_admin: asset_id == readable,
    )
    monkeypatch.setattr(
        AssetsManager, 'resolve_accessible_asset_ids',
        lambda self, db, *, data_products_manager, is_admin: None if is_admin else [readable],
    )


def _code(response):
    detail = response.json().get('detail')
    return detail.get('code') if isinstance(detail, dict) else None


def _tag_names(response):
    assert response.status_code == 200, response.text
    return [t['tag_name'] for t in response.json()]


def _tagged(client, world, **params):
    response = client.get(f'/api/tags/{world.tag.id}/entities', params=params)
    assert response.status_code == 200, response.text
    return {(e['entity_type'], e['entity_id']) for e in response.json()}


# --- GET /api/entities/{entity_type}/{entity_id}/tags ---------------------------------

@pytest.mark.parametrize('role', ['Admin', ASSET_EDITOR])
def test_a_reader_of_every_asset_gets_the_tags_of_any_asset(
        client, world, act_as, readable_asset, role):
    act_as(role)

    for asset_id in (world.hidden, world.readable):
        response = client.get(f'/api/entities/asset/{asset_id}/tags')
        assert _tag_names(response) == [world.tag.name]


def test_a_reader_of_the_asset_gets_its_tags(client, world, act_as, readable_asset):
    act_as(TAG_READER)

    response = client.get(f'/api/entities/asset/{world.readable}/tags')

    assert _tag_names(response) == [world.tag.name]


def test_other_entity_types_keep_the_tags_rule(client, world, act_as, readable_asset):
    act_as(TAG_READER)

    response = client.get(f'/api/entities/data_product/{world.product}/tags')

    assert _tag_names(response) == [world.tag.name]


def test_the_tags_of_an_asset_the_user_cant_read_are_403(
        client, world, act_as, readable_asset):
    act_as(TAG_READER)

    response = client.get(f'/api/entities/asset/{world.hidden}/tags')

    assert response.status_code == 403, response.text
    assert _code(response) == 'asset_read_denied'
    assert world.tag.name not in response.text


def test_the_asset_type_in_another_casing_gets_the_asset_rule(
        client, world, act_as, readable_asset):
    act_as(TAG_READER)

    response = client.get(f'/api/entities/Asset/{world.hidden}/tags')

    assert response.status_code == 403, response.text
    assert _code(response) == 'asset_read_denied'


def test_an_id_that_is_no_asset_id_is_403_for_a_user_who_cant_read_every_asset(
        client, world, act_as, readable_asset):
    """As on the notes routes: only a reader of every asset learns there's no such asset."""
    act_as(TAG_READER)

    response = client.get('/api/entities/asset/not-a-uuid/tags')

    assert response.status_code == 403, response.text
    assert _code(response) == 'asset_read_denied'


# --- GET /api/tags/{tag_id}/entities ----------------------------------------------------

@pytest.mark.parametrize('role', ['Admin', ASSET_EDITOR])
def test_a_reader_of_every_asset_sees_every_tagged_entity(
        client, world, act_as, readable_asset, role):
    act_as(role)

    assert _tagged(client, world) == {
        ('asset', world.hidden), ('asset', world.readable), ('data_product', world.product),
    }


def test_the_entities_of_a_tag_leave_out_the_assets_the_user_cant_read(
        client, world, act_as, readable_asset):
    act_as(TAG_READER)

    assert _tagged(client, world) == {
        ('asset', world.readable), ('data_product', world.product),
    }
    assert _tagged(client, world, entity_type='asset') == {('asset', world.readable)}


@pytest.mark.parametrize('role', ['Admin', TAG_READER])
def test_without_an_assets_manager_the_list_still_answers(
        client, world, act_as, readable_asset, role):
    """A reader of every asset gets the whole list; others get no asset (fail closed)."""
    act_as(role)
    # Plain assignment: the client fixture puts app.state back on teardown.
    del app.state.assets_manager

    expected = {('data_product', world.product)}
    if role == 'Admin':
        expected |= {('asset', world.hidden), ('asset', world.readable)}
    assert _tagged(client, world) == expected


def test_without_any_readable_asset_only_the_other_entities_are_left(
        client, world, act_as, monkeypatch):
    monkeypatch.setattr(
        AssetsManager, 'resolve_accessible_asset_ids',
        lambda self, db, *, data_products_manager, is_admin: [],
    )
    act_as(TAG_READER)

    assert _tagged(client, world) == {('data_product', world.product)}


# --- The assistant's list_entity_tags tool ----------------------------------------------

class _Search:
    """The search manager's asset read rule (``SearchManager.readable_asset_ids``)."""

    def __init__(self, ids):
        self._ids = ids

    def readable_asset_ids(self, db, **kwargs):
        return set(self._ids)


def _list_entity_tags(db, caller, readable_ids, entity_type, entity_id):
    ctx = ToolContext(db=db, settings=MagicMock(), caller=caller,
                      search_manager=_Search(readable_ids))
    return asyncio.run(create_default_registry().execute(
        'list_entity_tags', ctx, {'entity_type': entity_type, 'entity_id': entity_id}))


TOOL_READER = ToolCaller(email='carl@example.com', auth_path='test', groups=['users'],
                         permissions=TAG_READER_PERMISSIONS)
TOOL_ASSET_EDITOR = ToolCaller(email='ed@example.com', auth_path='test', groups=['users'],
                               permissions=ASSET_EDITOR_PERMISSIONS)
TOOL_ADMIN = ToolCaller(email='ann@example.com', auth_path='test', groups=['users'],
                        full_access=True)


def test_the_tool_refuses_the_tags_of_an_asset_the_caller_cant_read(db_session, world):
    res = _list_entity_tags(db_session, TOOL_READER, {world.readable}, 'asset', world.hidden)

    assert res.success is True
    assert res.data['tags'] == [] and res.data['total_count'] == 0
    assert res.denied_reason == NOT_READABLE


def test_the_tool_gets_the_tags_of_an_asset_the_caller_reads(db_session, world):
    res = _list_entity_tags(db_session, TOOL_READER, {world.readable}, 'asset', world.readable)

    assert [t['tag_name'] for t in res.data['tags']] == [world.tag.name]
    assert res.denied_reason is None


@pytest.mark.parametrize('caller', [TOOL_ADMIN, TOOL_ASSET_EDITOR], ids=['admin', 'assets RW'])
def test_the_tool_gets_the_tags_of_every_asset_for_a_reader_of_every_asset(
        db_session, world, caller):
    for asset_id in (world.hidden, world.readable):
        res = _list_entity_tags(db_session, caller, set(), 'asset', asset_id)
        assert [t['tag_name'] for t in res.data['tags']] == [world.tag.name], asset_id


def test_the_tool_keeps_other_entity_types_as_they_are(db_session, world):
    domain_id = str(uuid.uuid4())
    TagsManager().add_tag_to_entity(
        db_session, entity_id=domain_id, entity_type='data_domain', tag_id=world.tag.id,
        assigned_value=None, user_email='seed@x',
    )
    db_session.commit()

    # Not under a read rule here, even for a caller who reads no asset.
    res = _list_entity_tags(db_session, TOOL_READER, set(), 'data_domain', domain_id)

    assert [t['tag_name'] for t in res.data['tags']] == [world.tag.name]
    assert res.denied_reason is None


def test_the_tool_does_not_refuse_a_readable_asset_by_its_id_in_another_form(db_session, world):
    """The read rule compares canonical ids: a readable asset isn't refused for its id's form.

    (The lookup itself is by the id as sent, as on the REST route, so it finds no tags.)
    """
    res = _list_entity_tags(
        db_session, TOOL_READER, {world.readable}, 'asset', world.readable.upper(),
    )

    assert res.success is True and res.denied_reason is None


def test_the_tool_refuses_an_unreadable_asset_by_its_id_in_another_form(db_session, world):
    res = _list_entity_tags(
        db_session, TOOL_READER, {world.readable}, 'asset', world.hidden.upper(),
    )

    assert res.data['tags'] == [] and res.denied_reason == NOT_READABLE
