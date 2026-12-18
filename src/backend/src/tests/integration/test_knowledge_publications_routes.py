"""Exercise the publisher's actual HTTP and persistence contract, separate from Concepts."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.db_models.assets import AssetDb
from src.models.knowledge_publications import SourceRef
from src.routes import knowledge_publications_routes as routes
from src.tests.integration.test_knowledge_publications_acceptance import ACCOUNT, DOMAIN
from src.tests.integration.test_knowledge_publications_acceptance import context as context
from src.tests.knowledge_service_fixtures import change_policy

BASE = "/api/knowledge-publications"


@pytest.fixture
def source(context):
    return SimpleNamespace(
        ctx=context, ref=SourceRef(entity_type="asset", entity_id=str(context.asset_id))
    )


@pytest.fixture
def config(source):
    return {
        "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
        "sources": [source.ref.model_dump()],
        "fields": {
            "display_name": {"source": source.ref.key + ".name"},
            "domain": {"value": DOMAIN},
        },
    }


def draft(client, config):
    response = client.post(BASE + "/publications", json=config)
    assert response.status_code == 201, response.text
    return response.json()


def confirm(client, row):
    return client.post(
        BASE + "/publications/" + row["id"] + "/confirm",
        json={
            "plan_hash": row["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )


def test_actual_publisher_routes_reachable_without_concepts(client, config, source):
    preview = client.post(BASE + "/preview", json=config)
    assert preview.status_code == 200, preview.text
    row = draft(client, config)
    assert row["plan"] == preview.json()
    assert confirm(client, row).json()["status"] == "confirmed"
    response = client.get(BASE + "/publications/" + row["id"])
    assert response.status_code == 200
    assert response.json()["config"]["sources"] == [source.ref.model_dump()]
    assert row["id"] in [item["id"] for item in client.get(BASE + "/publications").json()]


def test_http_confirmation_rejects_stale_source(client, config, source):
    row = draft(client, config)
    asset = source.ctx.db.get(AssetDb, source.ctx.asset_id)
    asset.description = "Changed source metadata"
    source.ctx.db.commit()
    response = confirm(client, row)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "publication_stale"


def test_http_cannot_preview_or_send_denied_source_to_llm(client, config, source, monkeypatch):
    asset = source.ctx.db.get(AssetDb, source.ctx.asset_id)
    asset.properties = {"publication_content_classification": "restricted"}
    source.ctx.db.commit()
    suggest = Mock()
    monkeypatch.setattr(routes, "suggest_configuration", suggest)
    for path in ("/preview", "/suggest", "/publications"):
        assert client.post(BASE + path, json=config).status_code == 422
    suggest.assert_not_called()


def test_queue_needs_confirmation_and_durable_same_id_retry(client, config, source):
    jobs = source.ctx.jobs
    row = draft(client, config)
    path = BASE + "/publications/" + row["id"] + "/queue"
    payload = {"plan_hash": row["plan"]["plan_hash"]}
    assert client.post(path, json=payload).status_code == 409
    assert confirm(client, row).status_code == 200
    queued = client.post(path, json=payload)
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "queued"
    retry = client.post(path, json=payload)
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == row["id"]
    assert jobs.run_job.call_count == 1


def test_disabling_service_mode_blocks_dispatch_without_new_job(client, config, source):
    row = draft(client, config)
    assert confirm(client, row).status_code == 200
    change_policy(source.ctx, knowledge_authorization_mode="disabled")
    response = client.post(
        BASE + "/publications/" + row["id"] + "/queue", json={"plan_hash": row["plan"]["plan_hash"]}
    )
    assert response.status_code == 409, response.text
    source.ctx.jobs.run_job.assert_not_called()


def test_capabilities_disclose_unverified_modes(client):
    response = client.get(BASE + "/capabilities")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["authorization"]["mode"] == "disabled"
    assert body["authorization"]["enabled"] is False
    assert body["workflow"]["optional"] is True
    assert body["delivery_modes"]["indirect"]["available"] is False
    assert body["delivery_modes"]["manual"]["available"] is False
    assert "MANAGE/DISCOVER" in body["audience_warning"]
