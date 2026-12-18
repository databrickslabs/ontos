"""Exercise the publisher's actual HTTP and persistence contract, separate from Concepts."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from src.app import app
from src.models.knowledge_publications import SourceRef, SourceSnapshot
from src.routes import knowledge_publications_routes as routes

BASE = "/api/knowledge-publications"


@pytest.fixture
def source(monkeypatch, mock_test_user, mock_workspace_client):
    mock_test_user.username = mock_test_user.email
    mock_workspace_client.users.list.return_value = [SimpleNamespace(id="subject-id")]
    mock_workspace_client.users.get.return_value = SimpleNamespace(
        id="subject-id", user_name=mock_test_user.email, active=True,
        emails=[SimpleNamespace(value=mock_test_user.email, primary=True)],
        groups=[SimpleNamespace(display=group) for group in mock_test_user.groups],
    )
    ref = SourceRef(entity_type="asset", entity_id="59fb2569-33fd-4707-97aa-ce0486e809e8")
    snapshot = SourceSnapshot(
        ref=ref,
        name="Governance validation",
        version="one",
        attributes={"name": "Governance validation"},
    )

    async def load(*args):
        return snapshot

    monkeypatch.setattr(routes, "load_source", load)
    return snapshot


@pytest.fixture
def config(source):
    return {
        "destination": {"account_id": "account", "domain": "domains/general"},
        "sources": [source.ref.model_dump()],
        "fields": {
            "display_name": {"source": source.ref.key + ".name"},
            "domain": {"value": "domains/general"},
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
    source.version = "changed"
    response = confirm(client, row)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "publication_stale"


def test_http_cannot_preview_or_send_denied_source_to_llm(client, config, monkeypatch):
    async def denied(*args):
        raise HTTPException(404, "Source not found")

    suggest = Mock()
    monkeypatch.setattr(routes, "load_source", denied)
    monkeypatch.setattr(routes, "suggest_configuration", suggest)
    for path in ("/preview", "/suggest", "/publications"):
        assert client.post(BASE + path, json=config).status_code == 404
    suggest.assert_not_called()


def test_queue_needs_confirmation_and_durable_same_id_retry(client, config, source, monkeypatch):
    with monkeypatch.context() as scoped:
        scoped.setattr(
            routes,
            "get_settings",
            lambda: SimpleNamespace(
                KNOWLEDGE_PUBLISHING_ENABLED=True,
                KNOWLEDGE_ALLOW_NONATOMIC_UPDATES=False,
                KNOWLEDGE_ACCOUNT_ID="account",
                KNOWLEDGE_ALLOWED_DOMAINS=["domains/general"],
            ),
        )
        jobs = Mock()
        jobs.run_job.return_value = 42
        scoped.setattr(app.state, "jobs_manager", jobs, raising=False)
        from src.repositories.workflow_installations_repository import workflow_installation_repo

        scoped.setattr(
            workflow_installation_repo,
            "get_by_workflow_id",
            lambda **kwargs: SimpleNamespace(job_id="123"),
        )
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


def test_capabilities_disclose_unverified_modes(client):
    response = client.get(BASE + "/capabilities")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["workflow"]["optional"] is True
    assert body["delivery_modes"]["indirect"]["available"] is False
    assert body["delivery_modes"]["manual"]["available"] is False
    assert "MANAGE/DISCOVER" in body["audience_warning"]
