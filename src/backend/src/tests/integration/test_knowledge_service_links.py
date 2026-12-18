"""Exact source-derived native links under explicit publisher-service authority."""

from copy import deepcopy
from uuid import UUID

import pytest

from src.db_models.assets import AssetDb, AssetTypeDb
from src.tests.knowledge_service_fixtures import (
    BASE,
    WORKSPACE_ID,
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
