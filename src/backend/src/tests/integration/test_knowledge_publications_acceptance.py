"""Independent HTTP acceptance with real source, policy, and persistence paths.

Only Databricks transport uses the integration suite's workspace double.
"""

import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from src.app import app
from src.common import knowledge_execution as execution
from src.common import knowledge_settings
from src.common.features import FeatureAccessLevel
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.knowledge_publications import KnowledgePublicationDb
from src.db_models.settings import AppRoleDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.routes import knowledge_publications_routes as routes

BASE = "/api/knowledge-publications"
ACCOUNT = "998020d2-ef6f-4f43-abd7-781f4c3da4cb"
DOMAIN = "domains/system-general-domain-998020d2-ef6f-4f43-abd7-781f4c3da4cb"


@pytest.fixture
def context(client, db_session, mock_workspace_client, mock_test_user, test_settings, monkeypatch):
    mock_test_user.username = mock_test_user.email
    db_session.add(
        WorkflowConfigurationDb(
            workflow_id="knowledge_page_sync",
            configuration=json.dumps(
                {
                    "knowledge_enabled": True,
                    "knowledge_account_id": ACCOUNT,
                    "knowledge_allowed_domains": [DOMAIN],
                    "knowledge_allow_nonatomic_updates": False,
                }
            ),
        )
    )
    asset_type = AssetTypeDb(name="Publication acceptance " + str(uuid4()), status="active")
    db_session.add(asset_type)
    db_session.flush()
    asset = AssetDb(
        name="Governance publication acceptance",
        description="Original governed text",
        asset_type_id=asset_type.id,
        status="active",
        created_by=mock_test_user.email,
    )
    db_session.add(asset)
    db_session.commit()
    mock_workspace_client.users.list.return_value = [SimpleNamespace(id="123")]
    mock_workspace_client.users.get.return_value = SimpleNamespace(
        active=True,
        id="123",
        user_name=mock_test_user.email,
        emails=[SimpleNamespace(value=mock_test_user.email, primary=True)],
        display_name="Publication reviewer",
        groups=[SimpleNamespace(display=group) for group in mock_test_user.groups],
    )
    mock_workspace_client.current_user.me.return_value = SimpleNamespace(id="job-principal")
    with monkeypatch.context() as scoped:
        scoped.setattr(execution, "get_settings", lambda: test_settings)
        scoped.setattr(knowledge_settings, "get_settings", lambda: test_settings)
        jobs = Mock()
        jobs.run_job.return_value = 42
        scoped.setattr(app.state, "jobs_manager", jobs)
        from src.repositories.workflow_installations_repository import workflow_installation_repo

        scoped.setattr(
            workflow_installation_repo,
            "get_by_workflow_id",
            lambda **kwargs: SimpleNamespace(job_id="123"),
        )
        yield SimpleNamespace(
            client=client,
            db=db_session,
            asset_id=asset.id,
            transport=mock_workspace_client,
            user=mock_test_user,
            jobs=jobs,
        )


def create(ctx, modes=None):
    source = {"entity_type": "asset", "entity_id": str(ctx.asset_id)}
    config = {
        "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
        "sources": [source],
        "fields": {
            "display_name": {"value": "Reviewed knowledge " + str(uuid4())},
            "description": {"source": "asset:" + str(ctx.asset_id) + ".description"},
        },
        "delivery_modes": modes or ["direct"],
    }
    response = ctx.client.post(BASE + "/publications", json=config)
    assert response.status_code == 201, response.text
    return response.json()


def confirm(ctx, record):
    response = ctx.client.post(
        BASE + "/publications/" + record["id"] + "/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "confirmed"
    return response.json()


def deliver(ctx, modes):
    record = confirm(ctx, create(ctx, modes))
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    row.status = repo.revision(ctx.db, row).status = "queued"
    ctx.db.commit()
    return record, execution.execute_queued(ctx.db, row.id, ctx.transport)


def test_manifest_http_validates_real_sources_policy_and_durable_export(context):
    ctx = context
    record, delivered = deliver(ctx, ["indirect"])
    assert delivered["status"] == "exported", delivered
    response = ctx.client.get(
        BASE + "/publications/" + record["id"] + "/manifest",
        params={"plan_hash": record["plan"]["plan_hash"]},
    )
    assert response.status_code == 200, response.text
    artifact = response.json()
    assert artifact["media_type"] == "application/json"
    payload = json.loads(artifact["content"])
    assert payload["remote_applied"] is False
    assert payload["page"]["description"] == "Original governed text"
    retry = ctx.client.get(
        BASE + "/publications/" + record["id"] + "/manifest",
        params={"plan_hash": record["plan"]["plan_hash"]},
    )
    assert retry.json() == artifact


def test_manual_http_acknowledges_real_task_without_claiming_remote_write(context):
    ctx = context
    record, delivered = deliver(ctx, ["manual"])
    assert delivered["status"] == "awaiting_ack", delivered
    task = delivered["checkpoint"]["modes"]["manual"]
    response = ctx.client.post(
        BASE + "/publications/" + record["id"] + "/acknowledge",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "notification_id": task["notification_id"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "acknowledged"
    assert response.json()["checkpoint"]["modes"]["manual"]["remote_applied"] is False
    assert (
        response.json()["checkpoint"]["modes"]["manual"]["observation"]
        == "operator_attestation_only"
    )


@pytest.mark.parametrize("mismatch", ["plan", "task"])
def test_manual_http_refuses_mismatched_evidence_with_actionable_response(context, mismatch):
    ctx = context
    record, delivered = deliver(ctx, ["manual"])
    assert delivered["status"] == "awaiting_ack", delivered
    task = delivered["checkpoint"]["modes"]["manual"]
    response = ctx.client.post(
        BASE + "/publications/" + record["id"] + "/acknowledge",
        json={
            "plan_hash": "a" * 64 if mismatch == "plan" else record["plan"]["plan_hash"],
            "notification_id": "different-task" if mismatch == "task" else task["notification_id"],
        },
    )
    assert response.status_code == 409, response.text
    assert "code" in response.json()["detail"]
    persisted = ctx.client.get(BASE + "/publications/" + record["id"])
    assert persisted.status_code == 200
    assert persisted.json()["status"] == "awaiting_ack"


def test_batch_http_dispatches_one_job_and_preserves_mixed_results(context):
    ctx = context
    eligible = confirm(ctx, create(ctx))
    unconfirmed = create(ctx)
    response = ctx.client.post(
        BASE + "/batch/queue",
        json={
            "items": [
                {"publication_id": eligible["id"], "plan_hash": eligible["plan"]["plan_hash"]},
                {
                    "publication_id": unconfirmed["id"],
                    "plan_hash": unconfirmed["plan"]["plan_hash"],
                },
            ]
        },
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert items[0]["record"]["status"] == "queued"
    assert "error" in items[1] and "record" not in items[1]
    assert json.loads(ctx.jobs.run_job.call_args.kwargs["job_parameters"]["publication_ids"]) == [
        eligible["id"]
    ]
    assert ctx.jobs.run_job.call_count == 1
    retry = ctx.client.post(
        BASE + "/batch/queue",
        json={
            "items": [
                {"publication_id": eligible["id"], "plan_hash": eligible["plan"]["plan_hash"]},
            ]
        },
    )
    assert retry.status_code == 200
    assert ctx.jobs.run_job.call_count == 1


def test_apply_adoption_http_updates_actual_asset_through_manager(context, monkeypatch):
    ctx = context
    record = create(ctx)
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    row.remote_name = "pages/" + str(uuid4())
    ctx.db.commit()
    remote = Mock()
    remote.get_page.return_value = {"description": "Reviewed external definition"}
    monkeypatch.setattr(routes, "remote_client", lambda request: remote)
    resolved = ctx.client.post(
        BASE + "/publications/" + row.id + "/resolve",
        json={
            "field": "description",
            "action": "adopt",
            "target_source": {"entity_type": "asset", "entity_id": str(ctx.asset_id)},
            "target_field": "description",
        },
    )
    assert resolved.status_code == 200, resolved.text
    adoption = confirm(ctx, resolved.json())
    response = ctx.client.post(
        BASE + "/publications/" + row.id + "/apply-adoption",
        json={
            "plan_hash": adoption["plan"]["plan_hash"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "succeeded"
    ctx.db.expire_all()
    assert ctx.db.get(AssetDb, ctx.asset_id).description == "Reviewed external definition"
    remote.update_page.assert_not_called()
    ctx.jobs.run_job.assert_not_called()


def test_revoked_source_disappears_from_detail_history_and_reconciliation(context, monkeypatch):
    ctx = context
    record = create(ctx)
    assert ctx.client.get(BASE + "/publications/" + record["id"]).status_code == 200
    assert record["id"] in [r["id"] for r in ctx.client.get(BASE + "/publications").json()]
    # Explicitly revoke source eligibility after a saved draft; publisher access remains.
    asset = ctx.db.get(AssetDb, ctx.asset_id)
    asset.properties = {"publication_content_classification": "restricted"}
    ctx.db.commit()
    detail = ctx.client.get(BASE + "/publications/" + record["id"])
    assert detail.status_code in (403, 404, 422), detail.text
    assert record["id"] not in [r["id"] for r in ctx.client.get(BASE + "/publications").json()]
    remote = Mock()
    monkeypatch.setattr(routes, "remote_client", lambda request: remote)
    response = ctx.client.post(BASE + "/publications/" + record["id"] + "/reconcile")
    assert response.status_code in (403, 404, 422), response.text
    remote.get_page.assert_not_called()


def test_read_only_role_cannot_create_confirm_or_dispatch(context):
    ctx = context
    record = create(ctx)
    # Use the real DB-backed role resolver; remove the elevated group rather
    # than replacing PermissionChecker with a canned refusal.
    ctx.db.add(
        AppRoleDb(
            name="Knowledge acceptance reader",
            assigned_groups='["publication_readers"]',
            feature_permissions=json.dumps(
                {"knowledge-publisher": FeatureAccessLevel.READ_ONLY.value}
            ),
        )
    )
    ctx.db.commit()
    original_groups = ctx.user.groups
    ctx.user.groups = ["publication_readers"]
    try:
        # Positive control distinguishes a valid read-only grant from no role.
        assert ctx.client.get(BASE + "/capabilities").status_code == 200
        assert ctx.client.post(BASE + "/publications", json=record["config"]).status_code == 403
        response = ctx.client.post(
            BASE + "/publications/" + record["id"] + "/confirm",
            json={
                "plan_hash": record["plan"]["plan_hash"],
                "acknowledge_audience": True,
                "reviewed_llm": True,
            },
        )
        assert response.status_code == 403
        assert (
            ctx.client.post(
                BASE + "/batch/queue",
                json={
                    "items": [
                        {
                            "publication_id": record["id"],
                            "plan_hash": record["plan"]["plan_hash"],
                        }
                    ]
                },
            ).status_code
            == 403
        )
        ctx.jobs.run_job.assert_not_called()
    finally:
        ctx.user.groups = original_groups
