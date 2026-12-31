"""The asset bulk export and asset tag writes follow the asset rules (#2252, #2253).

- ``GET /api/assets/bulk/export`` exports only the assets the caller may read
  (``asset_access.readable_asset_id_set``, the rule of the asset list): every asset
  with ``assets`` Read/Write, otherwise those linked to a data product the caller
  can access. ``ids`` and the other filters can't widen it.
- A tag write on an asset (``tags:set``, ``tags:add``, ``tags:remove`` and the
  assistant's ``assign_tag_to_entity`` / ``remove_tag_from_entity``) needs ``assets``
  Read/Write for any casing of the entity type (``is_asset_entity_type``), as the
  tag reads do since #2251.

The personas are custom roles applied through the role switcher: no default role
but Admin has ``assets`` or ``tags``. A refused request rolls back the test's
transaction, so it is each test's last call.
"""

import asyncio
import csv
import io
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
from src.tools.base import TOOL_NOT_PERMITTED_CODE, ToolCaller, ToolContext
from src.tools.registry import create_default_registry

RO = FeatureAccessLevel.READ_ONLY
RW = FeatureAccessLevel.READ_WRITE

ASSET_READER = "Asset reader (export, #2252)"
ASSET_EDITOR = "Asset editor (export, #2252)"
TAG_WRITER = "Tag writer, assets Read-only (#2252)"
TAG_ASSET_EDITOR = "Tag writer, assets Read/Write (#2252)"
ROLES = {
    ASSET_READER: {"assets": RO, "data-products": RO},
    ASSET_EDITOR: {"assets": RW, "data-products": RO},
    TAG_WRITER: {"tags": RW, "assets": RO, "data-products": RO},
    TAG_ASSET_EDITOR: {"tags": RW, "assets": RW, "data-products": RO},
}


def _asset(db, name, asset_type):
    row = AssetDb(name=name, asset_type_id=asset_type.id, platform="databricks")
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def world(db_session):
    """Two assets of one type (one readable, one hidden) and a tag."""
    asset_type = AssetTypeDb(name=f"Type {uuid.uuid4().hex[:8]}", category="data")
    db_session.add(asset_type)
    db_session.flush()
    hidden = _asset(db_session, f"hidden {uuid.uuid4().hex[:6]}", asset_type)
    readable = _asset(db_session, f"readable {uuid.uuid4().hex[:6]}", asset_type)
    tag = TagsManager().create_tag(
        db_session,
        tag_in=TagCreate(name=f"pii{uuid.uuid4().hex[:6]}"),
        user_email="seed@x",
    )
    db_session.commit()
    return SimpleNamespace(
        hidden=str(hidden.id),
        readable=str(readable.id),
        type_id=str(asset_type.id),
        tag=tag,
    )


@pytest.fixture
def act_as(client, mock_test_user):
    """Apply a role to the test user, as the role switcher does."""
    settings_manager = app.state.settings_manager

    def _act_as(role_name: str):
        role = settings_manager.get_app_role_by_name(role_name)
        if role is None and role_name in ROLES:
            role = settings_manager.create_app_role(
                AppRoleCreate(
                    name=role_name,
                    feature_permissions=ROLES[role_name],
                )
            )
        assert role is not None, role_name
        settings_manager.set_applied_role_override_for_user(
            mock_test_user.email,
            str(role.id),
            caller_is_admin=True,
        )
        return role

    yield _act_as
    settings_manager.set_applied_role_override_for_user(mock_test_user.email, None)


@pytest.fixture
def readable_asset(monkeypatch, world):
    """The asset read rule (#347) answers yes for ``world.readable`` only."""
    readable = uuid.UUID(world.readable)
    monkeypatch.setattr(
        AssetsManager,
        "resolve_accessible_asset_ids",
        lambda self, db, *, data_products_manager, is_admin: None if is_admin else [readable],
    )
    monkeypatch.setattr(
        AssetsManager,
        "is_asset_accessible",
        lambda self, db, *, asset_id, data_products_manager, is_admin: asset_id == readable,
    )


def _exported_ids(client, **params):
    response = client.get("/api/assets/bulk/export", params={"format": "csv", **params})
    assert response.status_code == 200, response.text
    return {row["id"] for row in csv.DictReader(io.StringIO(response.text))}


# --- GET /api/assets/bulk/export -------------------------------------------------------


def test_the_export_leaves_out_the_assets_the_caller_cant_read(
    client, world, act_as, readable_asset
):
    act_as(ASSET_READER)

    exported = _exported_ids(client)

    assert world.readable in exported
    assert world.hidden not in exported


def test_the_export_matches_the_asset_list(client, world, act_as, readable_asset):
    act_as(ASSET_READER)

    listed = client.get("/api/assets", params={"limit": 1000})
    assert listed.status_code == 200, listed.text

    assert _exported_ids(client) == {a["id"] for a in listed.json()["items"]}


def test_asking_for_a_hidden_asset_by_id_doesnt_export_it(client, world, act_as, readable_asset):
    act_as(ASSET_READER)

    assert _exported_ids(client, ids=f"{world.hidden},{world.readable}") == {world.readable}


def test_a_filter_keeps_the_read_rule(client, world, act_as, readable_asset):
    act_as(ASSET_READER)

    assert _exported_ids(client, asset_type_id=world.type_id) == {world.readable}


@pytest.mark.parametrize("role", ["Admin", ASSET_EDITOR])
def test_a_reader_of_every_asset_exports_every_asset(client, world, act_as, readable_asset, role):
    act_as(role)

    exported = _exported_ids(client)

    assert {world.hidden, world.readable} <= exported


# --- Tag writes on an asset (REST) -------------------------------------------------------


def _write(client, world, entity_type, route):
    base = f"/api/entities/{entity_type}/{world.readable}"
    tag_id = str(world.tag.id)
    if route == "set":
        return client.post(f"{base}/tags:set", json=[{"tag_id": tag_id}])
    if route == "add":
        return client.post(f"{base}/tags:add", params={"tag_id": tag_id})
    return client.delete(f"{base}/tags:remove", params={"tag_id": tag_id})


@pytest.mark.parametrize("route", ["set", "add", "remove"])
@pytest.mark.parametrize("entity_type", ["asset", "Asset", "ASSET"])
def test_a_tag_write_on_an_asset_needs_assets_read_write_in_any_casing(
    client, world, act_as, entity_type, route
):
    act_as(TAG_WRITER)

    response = _write(client, world, entity_type, route)

    assert response.status_code == 403, response.text
    assert "'assets'" in response.text


@pytest.mark.parametrize("entity_type", ["asset", "Asset"])
def test_assets_read_write_may_write_the_tags_of_an_asset(client, world, act_as, entity_type):
    act_as(TAG_ASSET_EDITOR)

    response = _write(client, world, entity_type, "add")

    assert response.status_code == 200, response.text


def test_tag_writes_on_other_entity_types_dont_need_assets(client, world, act_as):
    act_as(TAG_WRITER)

    response = client.post(
        f"/api/entities/data_domain/{uuid.uuid4()}/tags:add",
        params={"tag_id": str(world.tag.id)},
    )

    assert response.status_code == 200, response.text


# --- The assistant's tag write tools -------------------------------------------------------


class _Search:
    """The search manager's asset read rule (``SearchManager.readable_asset_ids``)."""

    def __init__(self, ids):
        self._ids = ids

    def readable_asset_ids(self, db, **kwargs):
        return set(self._ids)


TOOL_TAG_WRITER = ToolCaller(
    email="tina@example.com", auth_path="test", groups=["users"], permissions=ROLES[TAG_WRITER]
)
TOOL_TAG_ASSET_EDITOR = ToolCaller(
    email="ed@example.com", auth_path="test", groups=["users"], permissions=ROLES[TAG_ASSET_EDITOR]
)


def _tool(db, caller, tool_name, entity_type, world):
    ctx = ToolContext(
        db=db, settings=MagicMock(), caller=caller, search_manager=_Search({world.readable})
    )
    return asyncio.run(
        create_default_registry().execute(
            tool_name,
            ctx,
            {
                "entity_type": entity_type,
                "entity_id": world.readable,
                "tag_id": str(world.tag.id),
            },
        )
    )


@pytest.mark.parametrize("tool_name", ["assign_tag_to_entity", "remove_tag_from_entity"])
@pytest.mark.parametrize("entity_type", ["asset", "Asset", "ASSET"])
def test_the_tag_write_tools_need_assets_read_write_in_any_casing(
    db_session, world, tool_name, entity_type
):
    res = _tool(db_session, TOOL_TAG_WRITER, tool_name, entity_type, world)

    assert res.success is False
    assert res.error_code == TOOL_NOT_PERMITTED_CODE
    assert res.data["feature_id"] == "assets"


def test_the_tag_write_tool_lets_assets_read_write_tag_an_asset(db_session, world):
    res = _tool(db_session, TOOL_TAG_ASSET_EDITOR, "assign_tag_to_entity", "Asset", world)

    assert res.success is True, res.error
