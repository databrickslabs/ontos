"""A tag change on an asset's shared-store tags marks the asset changed (updated_at), so a
stale ``expected_updated_at`` is a conflict after it (#1502 review).

The tags live in another table than the asset: only ``AssetsManager.update_asset`` used to
advance ``updated_at``. The tags panel (TagsManager with commit), the CSV import (commit=False)
and the workflow steps (commit=False) left it, and a PUT read before their change replaced
the newer tags with a 200. A write that changes nothing keeps ``updated_at``.
"""
import uuid
from datetime import datetime, timezone

import pytest

from src.common.errors import ConflictError
from src.controller.asset_bulk_manager import AssetBulkManager
from src.controller.assets_manager import AssetsManager
from src.controller.tags_manager import TagsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.tags import TagDb, TagNamespaceDb
from src.models.assets import AssetCreate, AssetUpdate, same_instant
from src.models.tags import AssignedTagCreate

# Long before any write of the test: a write that advances updated_at can't land on it
_READ_AT = datetime(2000, 1, 1, tzinfo=timezone.utc)
_USER = 'alice@example.com'


@pytest.fixture
def asset_type(db_session):
    row = AssetTypeDb(name=f'Type {uuid.uuid4().hex[:8]}', category='data')
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def default_namespace(db_session):
    row = TagNamespaceDb(name='default', description='Default system namespace')
    db_session.add(row)
    db_session.flush()
    return row


def _tag(db, namespace, name):
    row = TagDb(name=name, namespace_id=namespace.id, status='active')
    db.add(row)
    db.flush()
    return row


def _asset_read_at(db, asset_type, tags=None):
    """An asset whose stored updated_at is ``_READ_AT``: what a client read before the change."""
    read = AssetsManager().create_asset(
        db, asset_in=AssetCreate(name=f'a-{uuid.uuid4().hex[:6]}', asset_type_id=asset_type.id, tags=tags),
        current_user_id=_USER,
    )
    db.query(AssetDb).filter(AssetDb.id == read.id).update({AssetDb.updated_at: _READ_AT}, synchronize_session=False)
    db.flush()
    db.expire_all()
    return read.id


def _stale_put(db, asset_id):
    """The PUT of a client that read the asset at ``_READ_AT``."""
    return AssetsManager().update_asset(
        db, asset_id=asset_id, asset_in=AssetUpdate(tags=[], expected_updated_at=_READ_AT),
        current_user_id=_USER,
    )


def _updated_at(db, asset_id):
    db.expire_all()
    return db.get(AssetDb, asset_id).updated_at


def test_a_panel_tag_assignment_makes_a_stale_put_a_conflict(db_session, asset_type, default_namespace):
    pii = _tag(db_session, default_namespace, 'pii')
    asset_id = _asset_read_at(db_session, asset_type)

    TagsManager().add_tag_to_entity(
        db_session, entity_id=str(asset_id), entity_type='asset', tag_id=pii.id,
        assigned_value=None, user_email=_USER,
    )

    with pytest.raises(ConflictError):
        _stale_put(db_session, asset_id)


def test_a_deferred_tag_removal_makes_a_stale_put_a_conflict(db_session, asset_type, default_namespace):
    pii = _tag(db_session, default_namespace, 'pii')
    asset_id = _asset_read_at(db_session, asset_type, tags=[{'tag_fqn': 'pii'}])

    assert TagsManager().remove_tag_from_entity(
        db_session, entity_id=str(asset_id), entity_type='asset', tag_id=pii.id,
        user_email=_USER, commit=False,
    )

    with pytest.raises(ConflictError):
        _stale_put(db_session, asset_id)


def test_a_deferred_tag_set_makes_a_stale_put_a_conflict(db_session, asset_type, default_namespace):
    _tag(db_session, default_namespace, 'pii')
    asset_id = _asset_read_at(db_session, asset_type)

    TagsManager().set_tags_for_entity(
        db_session, entity_id=str(asset_id), entity_type='asset',
        tags=[AssignedTagCreate(tag_fqn='pii')], user_email=_USER, commit=False,
    )

    with pytest.raises(ConflictError):
        _stale_put(db_session, asset_id)


def test_a_tag_only_csv_import_makes_a_stale_put_a_conflict(db_session, asset_type, default_namespace):
    _tag(db_session, default_namespace, 'pii')
    _tag(db_session, default_namespace, 'gold')
    asset_id = _asset_read_at(db_session, asset_type, tags=[{'tag_fqn': 'pii'}])
    bulk = AssetBulkManager()
    exported, _, _ = bulk.export_assets(db_session, fmt='csv', asset_ids=[asset_id])
    assert b'pii' in exported

    result = bulk.execute_import(
        db_session, file_bytes=exported.replace(b'pii', b'gold'), filename='assets.csv', current_user_id=_USER,
    )
    assert result.errors == 0, result.error_messages

    with pytest.raises(ConflictError):
        _stale_put(db_session, asset_id)


def test_deleting_a_tag_marks_the_assets_that_carried_it_changed(db_session, asset_type, default_namespace):
    pii = _tag(db_session, default_namespace, 'pii')
    asset_id = _asset_read_at(db_session, asset_type, tags=[{'tag_fqn': 'pii'}])

    assert TagsManager().delete_tag(db_session, tag_id=pii.id, user_email=_USER)

    with pytest.raises(ConflictError):
        _stale_put(db_session, asset_id)


def test_a_write_that_changes_nothing_keeps_updated_at(db_session, asset_type, default_namespace):
    pii = _tag(db_session, default_namespace, 'pii')
    asset_id = _asset_read_at(db_session, asset_type, tags=[{'tag_fqn': 'pii'}])
    tags = TagsManager()

    tags.add_tag_to_entity(db_session, entity_id=str(asset_id), entity_type='asset', tag_id=pii.id,
                           assigned_value=None, user_email=_USER)
    tags.set_tags_for_entity(db_session, entity_id=str(asset_id), entity_type='asset',
                             tags=[AssignedTagCreate(tag_fqn='pii')], user_email=_USER, commit=False)
    assert not tags.remove_tag_from_entity(db_session, entity_id=str(asset_id), entity_type='asset',
                                           tag_id=_tag(db_session, default_namespace, 'other').id,
                                           user_email=_USER)

    assert same_instant(_updated_at(db_session, asset_id), _READ_AT)
    # And the client's PUT still goes through
    assert _stale_put(db_session, asset_id).tags == []


def test_a_tag_change_on_another_entity_type_touches_no_asset(db_session, asset_type, default_namespace):
    pii = _tag(db_session, default_namespace, 'pii')
    asset_id = _asset_read_at(db_session, asset_type)

    # The asset's id under another entity type is not the asset
    TagsManager().add_tag_to_entity(db_session, entity_id=str(asset_id), entity_type='data_product',
                                    tag_id=pii.id, assigned_value=None, user_email=_USER)

    assert same_instant(_updated_at(db_session, asset_id), _READ_AT)


def test_a_tag_change_touches_assets_in_chunks(db_session, asset_type, monkeypatch):
    """A tag or namespace delete can touch many assets: one UPDATE per 500 ids, as the
    search refresh chunks them, so the statement stays under the bind-parameter limit."""
    from sqlalchemy import event

    asset_id = _asset_read_at(db_session, asset_type)
    ids = [str(uuid.uuid4()) for _ in range(1100)] + [str(asset_id)]
    updates = []

    def count(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith('UPDATE ASSETS'):
            updates.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, 'before_cursor_execute', count)
    try:
        TagsManager._touch_assets(db_session, 'asset', ids)
    finally:
        event.remove(engine, 'before_cursor_execute', count)

    assert len(updates) == 3
    assert not same_instant(_updated_at(db_session, asset_id), _READ_AT)


def test_an_asset_tag_written_under_an_upper_case_id_is_stored_under_the_read_id(
        db_session, asset_type, default_namespace):
    """The app reads an asset's tags by ``str(asset.id)``: a route or tool caller that
    sends the id in upper case writes, replaces and removes the same row."""
    pii = _tag(db_session, default_namespace, 'pii')
    asset_id = _asset_read_at(db_session, asset_type)
    upper = str(asset_id).upper()
    tags = TagsManager()

    tags.add_tag_to_entity(db_session, entity_id=upper, entity_type='asset', tag_id=pii.id,
                           assigned_value=None, user_email=_USER)
    assert [t.tag_name for t in tags.list_assigned_tags(db_session, entity_id=str(asset_id), entity_type='asset')] == ['pii']
    tags.set_tags_for_entity(db_session, entity_id=upper, entity_type='asset',
                             tags=[AssignedTagCreate(tag_fqn='pii')], user_email=_USER)
    assert len(tags.list_assigned_tags(db_session, entity_id=str(asset_id), entity_type='asset')) == 1
    assert tags.remove_tag_from_entity(db_session, entity_id=upper, entity_type='asset', tag_id=pii.id,
                                       user_email=_USER)
    assert tags.list_assigned_tags(db_session, entity_id=str(asset_id), entity_type='asset') == []
