"""Exact source-derived native links under explicit publisher-service authority."""

import json
from copy import deepcopy
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from src.common.knowledge_execution import execute_queued
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.data_domains import DataDomain
from src.db_models.settings import AppRoleDb
from src.tests.knowledge_service_fixtures import (
    ACCOUNT,
    BASE,
    ROLE,
    WORKSPACE_ID,
    change_policy,
    config_for,
    create_confirm,
    execute,
    queue,
)
from src.tests.knowledge_service_fixtures import service_context as service_context


def notebook_config(ctx):
    asset = ctx.db.get(AssetDb, UUID(ctx.asset_id))
    asset.asset_type = ctx.db.query(AssetTypeDb).filter_by(name="Notebook").one()
    asset.platform = "databricks"
    asset.location = "12345"
    asset.properties = {"asset_scope_id": WORKSPACE_ID}
    ctx.db.commit()
    config = config_for(ctx)
    config["links"] = [
        {
            "category": "SOURCE",
            "target_type": "notebook",
            "target": "12345",
            "asset_scope_id": WORKSPACE_ID,
        }
    ]
    return config


def test_real_source_link_preview_confirmation_and_job_create(service_context):
    ctx = service_context
    config = notebook_config(ctx)
    ctx.sp.get_workspace_id.side_effect = AssertionError("Config/cache is not workspace proof")
    links = []
    original = ctx.transport.sdk_do

    def sdk_do(method, path, **kwargs):
        if method == "POST" and path.endswith("/asset-link-categories/SOURCE/asset-links"):
            link = {
                **deepcopy(kwargs["body"]),
                "name": path.removeprefix("/api/2.0/knowledge/")
                + "/998020d2-ef6f-4f43-abd7-781f4c3da4cb",
            }
            links.append(link)
            return deepcopy(link)
        return original(method, path, **kwargs)

    ctx.sp.api_client.do.side_effect = sdk_do
    record = create_confirm(ctx, config)
    assert record["plan"]["target_identities"] == [
        {
            "category": "SOURCE",
            "asset_type": "ASSET_TYPE_WORKSPACE_NOTEBOOK",
            "asset_scope_id": WORKSPACE_ID,
            "asset_id": "12345",
        }
    ]
    queue(ctx, record)
    result = execute(ctx, record)
    assert result["status"] == "succeeded", result
    assert len(links) == 1
    assert links[0]["asset_id"] == "12345"
    ctx.sp.users.list.assert_not_called()
    ctx.sp.users.get.assert_not_called()
    ctx.sp.get_workspace_id.assert_not_called()
    ctx.sp.workspace.get_status.assert_not_called()


@pytest.mark.parametrize("change", ["target", "workspace"])
def test_unrelated_native_target_cannot_use_source_or_config_authority(service_context, change):
    ctx = service_context
    config = notebook_config(ctx)
    # Positive control: the exact source identity passes the actual HTTP boundary.
    assert ctx.client.post(BASE + "/preview", json=config).status_code == 200
    config["links"][0]["target" if change == "target" else "asset_scope_id"] = "99999"
    refused = ctx.client.post(BASE + "/preview", json=config)
    assert refused.status_code == 403, refused.text
    assert ctx.transport.writes == []
    ctx.jobs.run_job.assert_not_called()


def test_native_source_identity_change_after_confirmation_stops_dispatch(service_context):
    ctx = service_context
    record = create_confirm(ctx, notebook_config(ctx))
    asset = ctx.db.get(AssetDb, UUID(ctx.asset_id))
    asset.location = "99999"
    ctx.db.commit()
    refused = ctx.client.post(
        f"{BASE}/publications/{record['id']}/queue",
        json={"plan_hash": record["plan"]["plan_hash"]},
    )
    assert refused.status_code in (403, 409), refused.text
    ctx.jobs.run_job.assert_not_called()
    assert ctx.transport.writes == []


def test_domain_move_blocks_link_checkpoint_retry_before_any_new_link(service_context):
    ctx = service_context
    config = notebook_config(ctx)
    config["links"].append(
        {
            "category": "RELATED_ASSETS",
            "target_type": "external_url",
            "target": "https://example.org/governance",
            "asset_scope_id": ACCOUNT,
        }
    )
    original = ctx.transport.sdk_do
    calls = []

    def sdk_do(method, path, **kwargs):
        if path.endswith("/asset-links"):
            assert method == "POST"
            calls.append(deepcopy(kwargs["body"]))
            if len(calls) == 2:
                raise RuntimeError("Synthetic link transport failure")
            return {
                **deepcopy(kwargs["body"]),
                "name": path.removeprefix("/api/2.0/knowledge/")
                + "/998020d2-ef6f-4f43-abd7-781f4c3da4cb",
            }
        return original(method, path, **kwargs)

    ctx.sp.api_client.do.side_effect = sdk_do
    record = create_confirm(ctx, config)
    queue(ctx, record)
    partial = execute(ctx, record)
    assert partial["status"] == "partial", partial
    assert len(calls) == 2 and len(partial["checkpoint"]["links"]) == 1
    next(iter(ctx.transport.pages.values()))["domain"] = "domains/unapproved"
    refused = execute(ctx, record)
    assert refused["status"] == "partial", refused
    assert refused["error_code"] == "managed_page_scope_changed"
    assert len(calls) == 2
    assert [item[0] for item in ctx.transport.writes] == ["POST"]


def test_linked_managed_page_domain_move_blocks_job_before_creating_page(service_context):
    ctx = service_context
    target = create_confirm(ctx)
    queue(ctx, target)
    assert execute(ctx, target)["status"] == "succeeded"
    name = next(iter(ctx.transport.pages))
    config = config_for(ctx)
    config["links"] = [
        {
            "category": "RELATED_ASSETS",
            "target_type": "page",
            "target": name.split("/", 1)[1],
            "asset_scope_id": ACCOUNT,
        }
    ]
    record = create_confirm(ctx, config)
    queue(ctx, record)
    ctx.transport.pages[name]["domain"] = "domains/unapproved"
    preview = ctx.client.post(BASE + "/preview", json=config)
    assert preview.status_code == 403, preview.text
    result = execute(ctx, record)
    assert result["status"] == "failed", result
    assert result["error_code"] == "managed_page_scope_changed"
    assert [item[0] for item in ctx.transport.writes] == ["POST"]


def test_managed_target_read_opt_out_refuses_preview_before_fetch_or_create(service_context):
    ctx = service_context
    target = create_confirm(ctx)
    queue(ctx, target)
    assert execute(ctx, target)["status"] == "succeeded"
    name = next(iter(ctx.transport.pages))
    config = config_for(ctx)
    config["links"] = [
        {
            "category": "RELATED_ASSETS",
            "target_type": "page",
            "target": name.split("/", 1)[1],
            "asset_scope_id": ACCOUNT,
        }
    ]
    assert ctx.client.post(BASE + "/preview", json=config).status_code == 200
    change_policy(ctx, knowledge_service_reads=False)
    before = len(ctx.transport.reads)
    for route in ("/preview", "/publications"):
        refused = ctx.client.post(BASE + route, json=config)
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"]["code"] == "managed_page_read_disabled"
    assert len(ctx.transport.reads) == before
    assert [item[0] for item in ctx.transport.writes] == ["POST"]


def test_managed_target_source_revoked_during_get_blocks_new_page(service_context):
    ctx = service_context
    target = create_confirm(ctx)
    queue(ctx, target)
    assert execute(ctx, target)["status"] == "succeeded"
    name = next(iter(ctx.transport.pages))
    source = DataDomain(
        name="Independent publication scope",
        description="Current authorized domain source",
        created_by=ctx.user.email,
    )
    ctx.db.add(source)
    ctx.db.commit()
    config = config_for(ctx)
    config["sources"] = [{"entity_type": "data_domain", "entity_id": source.id}]
    config["fields"]["description"] = {"source": f"data_domain:{source.id}.description"}
    config["links"] = [
        {
            "category": "RELATED_ASSETS",
            "target_type": "page",
            "target": name.split("/", 1)[1],
            "asset_scope_id": ACCOUNT,
        }
    ]
    record = create_confirm(ctx, config)
    queue(ctx, record)
    original = ctx.transport.sdk_do
    triggered = []
    with Session(bind=ctx.db.get_bind(), join_transaction_mode="create_savepoint") as job_db:

        def sdk_do(method, path, **kwargs):
            value = original(method, path, **kwargs)
            if method == "GET" and path.endswith(name) and not triggered:
                triggered.append(True)
                role = job_db.query(AppRoleDb).filter_by(name=ROLE).one()
                permissions = json.loads(role.feature_permissions)
                permissions.pop("assets")
                role.feature_permissions = json.dumps(permissions)
                job_db.commit()
            return value

        ctx.sp.api_client.do.side_effect = sdk_do
        result = execute_queued(job_db, record["id"], ctx.sp)
    assert triggered
    assert result["status"] == "failed", result
    assert [item[0] for item in ctx.transport.writes] == ["POST"]
