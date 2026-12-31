"""A tag write on an asset stores the entity type ``asset``, whatever the casing sent.

The tag reads of an asset look for the type ``asset``. A write sent as ``Asset`` or
``ASSET`` is stored, read back, touched and refreshed as ``asset`` (``TagsManager``
``_entity_type`` and ``is_asset_entity_type``); rows already stored under another
casing are not rewritten.

The persona is a custom role with ``tags`` and ``assets`` Read/Write (no default role
but Admin has ``tags``), applied through the role switcher.
"""

import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest

from src.app import app
from src.common.features import FeatureAccessLevel
from src.controller.tags_manager import TagsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.tags import EntityTagAssociationDb
from src.models.settings import AppRoleCreate
from src.models.tags import TagCreate

RW = FeatureAccessLevel.READ_WRITE
LONG_AGO = datetime(2000, 1, 1)
EDITOR = "Tag writer, assets Read/Write (type normalization)"
EDITOR_PERMISSIONS = {"tags": RW, "assets": RW, "data-products": FeatureAccessLevel.READ_ONLY}


@pytest.fixture
def world(db_session):
    """An asset and a tag."""
    asset_type = AssetTypeDb(name=f"Type {uuid.uuid4().hex[:8]}", category="data")
    db_session.add(asset_type)
    db_session.flush()
    asset = AssetDb(
        name=f"asset {uuid.uuid4().hex[:6]}", asset_type_id=asset_type.id, platform="databricks"
    )
    db_session.add(asset)
    db_session.flush()
    tag = TagsManager().create_tag(
        db_session,
        tag_in=TagCreate(name=f"pii{uuid.uuid4().hex[:6]}"),
        user_email="seed@x",
    )
    db_session.commit()
    return SimpleNamespace(asset_id=str(asset.id), tag=tag)


@pytest.fixture
def editor(client, mock_test_user):
    """Apply the role to the test user, as the role switcher does."""
    settings_manager = app.state.settings_manager
    role = settings_manager.get_app_role_by_name(EDITOR)
    if role is None:
        role = settings_manager.create_app_role(
            AppRoleCreate(name=EDITOR, feature_permissions=EDITOR_PERMISSIONS)
        )
    settings_manager.set_applied_role_override_for_user(
        mock_test_user.email, str(role.id), caller_is_admin=True
    )
    yield client
    settings_manager.set_applied_role_override_for_user(mock_test_user.email, None)


def _stored_types(db, world):
    return {
        row.entity_type
        for row in db.query(EntityTagAssociationDb).filter_by(entity_id=world.asset_id).all()
    }


def _age_the_asset(db, world):
    """Set ``updated_at`` far back, so a touch is seen whatever the clock of the transaction."""
    db.query(AssetDb).filter(AssetDb.id == uuid.UUID(world.asset_id)).update(
        {AssetDb.updated_at: LONG_AGO}, synchronize_session=False
    )
    db.flush()


def _updated_at(db, world):
    db.expire_all()
    return db.query(AssetDb.updated_at).filter(AssetDb.id == uuid.UUID(world.asset_id)).scalar()


def _read_tag_ids(client, world):
    response = client.get(f"/api/entities/asset/{world.asset_id}/tags")
    assert response.status_code == 200, response.text
    return {t["tag_id"] for t in response.json()}


@pytest.mark.parametrize("entity_type", ["asset", "Asset", "ASSET"])
def test_tags_add_stores_the_asset_type_and_touches_the_asset(
    editor, db_session, world, entity_type
):
    _age_the_asset(db_session, world)

    response = editor.post(
        f"/api/entities/{entity_type}/{world.asset_id}/tags:add",
        params={"tag_id": str(world.tag.id)},
    )

    assert response.status_code == 200, response.text
    assert _stored_types(db_session, world) == {"asset"}
    assert _read_tag_ids(editor, world) == {str(world.tag.id)}
    assert _updated_at(db_session, world) > LONG_AGO


@pytest.mark.parametrize("entity_type", ["Asset", "ASSET"])
def test_tags_set_stores_the_asset_type_and_touches_the_asset(
    editor, db_session, world, entity_type
):
    _age_the_asset(db_session, world)

    response = editor.post(
        f"/api/entities/{entity_type}/{world.asset_id}/tags:set",
        json=[{"tag_id": str(world.tag.id)}],
    )

    assert response.status_code == 200, response.text
    assert _stored_types(db_session, world) == {"asset"}
    assert _read_tag_ids(editor, world) == {str(world.tag.id)}
    assert _updated_at(db_session, world) > LONG_AGO


@pytest.mark.parametrize("entity_type", ["Asset", "ASSET"])
def test_tags_remove_removes_the_asset_row_and_touches_the_asset(
    editor, db_session, world, entity_type
):
    tag_id = str(world.tag.id)
    added = editor.post(
        f"/api/entities/asset/{world.asset_id}/tags:add", params={"tag_id": tag_id}
    )
    assert added.status_code == 200, added.text
    _age_the_asset(db_session, world)

    response = editor.delete(
        f"/api/entities/{entity_type}/{world.asset_id}/tags:remove", params={"tag_id": tag_id}
    )

    assert response.status_code in (200, 204), response.text
    assert _stored_types(db_session, world) == set()
    assert _read_tag_ids(editor, world) == set()
    assert _updated_at(db_session, world) > LONG_AGO


def test_the_entity_type_of_an_asset_is_normalized():
    for sent in ("asset", "Asset", "ASSET", " Asset ", "\tasset\n"):
        assert TagsManager._entity_type(sent) == "asset"


def test_the_other_entity_types_are_kept_as_given():
    for sent in ("data_domain", "Data_Domain", "data_product", "assets"):
        assert TagsManager._entity_type(sent) == sent


# --- Reads: an asset type in any casing reads the rows the writes store ------------------


@pytest.mark.parametrize("read_type", ["asset", "Asset", "ASSET"])
def test_a_tag_written_with_asset_reads_back_in_any_casing(editor, world, read_type):
    tag_id = str(world.tag.id)
    added = editor.post(
        f"/api/entities/Asset/{world.asset_id}/tags:add", params={"tag_id": tag_id}
    )
    assert added.status_code == 200, added.text

    response = editor.get(f"/api/entities/{read_type}/{world.asset_id}/tags")

    assert response.status_code == 200, response.text
    assert {t["tag_id"] for t in response.json()} == {tag_id}


def test_the_entities_of_a_tag_filtered_by_asset_in_any_casing(editor, world):
    tag_id = str(world.tag.id)
    added = editor.post(
        f"/api/entities/Asset/{world.asset_id}/tags:add", params={"tag_id": tag_id}
    )
    assert added.status_code == 200, added.text

    response = editor.get(f"/api/tags/{tag_id}/entities", params={"entity_type": "Asset"})

    assert response.status_code == 200, response.text
    assert [e["entity_id"] for e in response.json()] == [world.asset_id]


def test_the_manager_reads_an_asset_by_any_casing_of_type_and_id(db_session, world):
    # The assistant's list_entity_tags tool reads through list_assigned_tags
    manager = TagsManager()
    manager.add_tag_to_entity(
        db_session, entity_id=world.asset_id, entity_type="asset", tag_id=world.tag.id,
        assigned_value=None, user_email="seed@x",
    )

    single = manager.list_assigned_tags(
        db_session, entity_id=world.asset_id.upper(), entity_type="ASSET"
    )
    many = manager.list_assigned_tags_for_entities(
        db_session, entity_ids=[world.asset_id], entity_type=" Asset "
    )

    assert [t.tag_id for t in single] == [world.tag.id]
    assert [t.tag_id for t in many[world.asset_id]] == [world.tag.id]


def test_a_non_asset_type_keeps_its_exact_match(db_session, world):
    manager = TagsManager()
    entity_id = f"domain-{uuid.uuid4().hex[:6]}"
    manager.add_tag_to_entity(
        db_session, entity_id=entity_id, entity_type="data_domain", tag_id=world.tag.id,
        assigned_value=None, user_email="seed@x",
    )

    exact = manager.list_assigned_tags(db_session, entity_id=entity_id, entity_type="data_domain")
    other = manager.list_assigned_tags(db_session, entity_id=entity_id, entity_type="Data_Domain")

    assert [t.tag_id for t in exact] == [world.tag.id]
    assert other == []
    by_tag = manager.get_entities_for_tag(
        db_session, tag_id=world.tag.id, entity_type="Data_Domain"
    )
    assert by_tag == []
