"""Knowledge hardening uses the real policy/executor and HTTP approval transaction.

Source metadata, roles, workflow, execution, notifications and publication
revisions are real database records. Databricks identity/authority and Jobs
transports are doubled; application policy and authorization remain real.
"""

import copy
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.knowledge_publications import KnowledgePublicationDb
from src.db_models.notifications import NotificationDb
from src.db_models.process_workflows import WorkflowExecutionDb
from src.db_models.settings import AppRoleDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.db_models.workflow_installations import WorkflowInstallationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.knowledge_service_fixtures import install_service_support

BASE = "/api/knowledge-publications/publications"
ACCOUNT = "998020d2-ef6f-4f43-abd7-781f4c3da4cb"
DOMAIN = "domains/system-general-domain-" + ACCOUNT
REVIEWER = "publication-reviewer@example.org"


@pytest.fixture
def context(client, db_session, mock_test_user, mock_workspace_client, monkeypatch):
    mock_test_user.username = mock_test_user.email
    owner = copy.deepcopy(mock_test_user)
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
    db_session.add(
        WorkflowInstallationDb(workflow_id="knowledge_page_sync", name="Knowledge sync", job_id=123)
    )
    asset_type = AssetTypeDb(name="Workflow validation " + str(uuid4()), status="active")
    db_session.add(asset_type)
    db_session.flush()
    asset = AssetDb(
        name="Governed workflow source",
        description="Reviewed source description",
        asset_type_id=asset_type.id,
        status="active",
        created_by=owner.email,
    )
    role = AppRoleDb(
        id=str(uuid4()),
        name="Knowledge reviewers " + str(uuid4()),
        assigned_groups="[]",
        assigned_users=json.dumps([REVIEWER]),
        feature_permissions="{}",
        approval_privileges=json.dumps({"KNOWLEDGE_PUBLICATIONS": True}),
        home_sections="[]",
        is_admin=False,
    )
    db_session.add_all([asset, role])
    db_session.commit()

    def act_as(email):
        mock_test_user.email = email
        mock_test_user.username = email
        mock_test_user.user = email
        mock_test_user.groups = list(owner.groups) if email == owner.email else []

    with monkeypatch.context() as scoped:
        support = install_service_support(
            db_session, client, mock_workspace_client, mock_test_user, scoped, ACCOUNT, DOMAIN
        )
        # Exercise the actual saved installation instead of a different job ID.
        from src.repositories.workflow_installations_repository import workflow_installation_repo

        scoped.setattr(
            workflow_installation_repo,
            "get_by_workflow_id",
            lambda **kwargs: SimpleNamespace(job_id="123"),
        )
        db_session.commit()
        ctx = SimpleNamespace(
            client=client,
            db=db_session,
            user=mock_test_user,
            owner=owner,
            asset=asset,
            role=role,
            jobs=support.jobs,
            act_as=act_as,
            service=support,
            service_role=support.service_role,
            remote=support.remote,
            transport=mock_workspace_client,
            obo=support.obo,
            asset_id=asset.id,
        )
        yield ctx
        act_as(owner.email)


def install_workflow(ctx):
    response = ctx.client.post(
        "/api/workflows",
        json={
            "name": "Knowledge publication review " + str(uuid4()),
            "is_active": True,
            "trigger": {"type": "before_create", "entity_types": ["knowledge_publication"]},
            "scope": {"type": "all"},
            "steps": [
                {
                    "step_id": "review",
                    "name": "Review exact plan",
                    "step_type": "approval",
                    "config": {"approvers": ctx.role.id, "require_all": True},
                    "on_pass": "approved",
                    "on_fail": "rejected",
                },
                {"step_id": "approved", "name": "Approved", "step_type": "pass"},
                {"step_id": "rejected", "name": "Rejected", "step_type": "fail"},
            ],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def draft(ctx, title=None):
    response = ctx.client.post(
        BASE,
        json={
            "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
            "sources": [{"entity_type": "asset", "entity_id": str(ctx.asset.id)}],
            "fields": {
                "display_name": {"value": title or "Knowledge review " + str(uuid4())},
                "description": {"source": f"asset:{ctx.asset.id}.description"},
            },
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def confirm(ctx, record):
    response = ctx.client.post(
        f"{BASE}/{record['id']}/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "awaiting_approval"
    (execution_id,) = response.json()["workflow_execution_ids"]
    execution = ctx.db.get(WorkflowExecutionDb, execution_id)
    assert execution.status == "paused"
    context = json.loads(execution.trigger_context)
    assert context["entity_type"] == "knowledge_publication"
    assert context["entity_id"] == record["id"]
    assert context["entity_data"]["plan"]["plan_hash"] == record["plan"]["plan_hash"]
    ctx.db.commit()
    return execution_id


def decide(ctx, execution_id, approved=True, actor=REVIEWER):
    ctx.act_as(actor)
    response = ctx.client.post(
        "/api/workflows/handle-approval",
        json={
            "execution_id": execution_id,
            "approved": approved,
            "reason": "Reviewed immutable publication plan",
        },
    )
    ctx.act_as(ctx.owner.email)
    return response


def queue(ctx, record, plan_hash=None):
    return ctx.client.post(
        f"{BASE}/{record['id']}/queue", json={"plan_hash": plan_hash or record["plan"]["plan_hash"]}
    )


def test_real_workflow_pauses_then_second_role_actor_approves_exact_plan(context):
    ctx = context
    workflow = install_workflow(ctx)
    record = draft(ctx)
    execution_id = confirm(ctx, record)
    assert ctx.db.get(WorkflowExecutionDb, execution_id).workflow_id == workflow["id"]
    notes = (
        ctx.db.query(NotificationDb)
        .filter_by(action_type="workflow_approval", recipient_role_id=ctx.role.id)
        .all()
    )
    assert any(json.loads(n.action_payload)["execution_id"] == execution_id for n in notes)
    ctx.act_as(REVIEWER)
    response = ctx.client.get("/api/notifications")
    assert response.status_code == 200, response.text
    assert any(
        (n.get("action_payload") or {}).get("execution_id") == execution_id for n in response.json()
    )
    ctx.act_as(ctx.owner.email)
    approval = decide(ctx, execution_id)
    assert approval.status_code == 200, approval.text
    assert approval.json()["status"] == "succeeded"
    result = queue(ctx, record)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "queued"
    assert result.json()["plan"]["plan_hash"] == record["plan"]["plan_hash"]
    ctx.jobs.run_job.assert_called_once_with(
        123, workflow_id="knowledge_page_sync", job_parameters={"publication_id": record["id"]}
    )


@pytest.mark.parametrize(
    "failure",
    ["pending", "rejected", "stale_hash", "source_changed", "wrong_entity", "policy_changed"],
)
def test_real_policy_refuses_pending_rejected_stale_or_wrong_entity(context, failure):
    ctx = context
    workflow = install_workflow(ctx)
    record = draft(ctx)
    execution_id = confirm(ctx, record)
    if failure not in ("pending", "rejected"):
        response = decide(ctx, execution_id)
        assert response.status_code == 200, response.text
    elif failure == "rejected":
        response = decide(ctx, execution_id, False)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "failed"
    target = record
    if failure == "source_changed":
        ctx.asset.description = "New source version after approval"
        ctx.db.commit()
    elif failure == "policy_changed":
        response = ctx.client.put(
            f"/api/workflows/{workflow['id']}", json={"description": "Changed gate definition"}
        )
        assert response.status_code == 200, response.text
    elif failure == "wrong_entity":
        target = draft(ctx, "Another independently reviewed publication")
        confirm(ctx, target)
        # Simulate replay of a genuine successful approval from another identity.
        # The actual policy must refuse it despite a valid current confirmation.
        row = ctx.db.get(KnowledgePublicationDb, target["id"])
        repo.revision(ctx.db, row).workflow_execution_ids = [execution_id]
        ctx.db.commit()
    result = queue(ctx, target, "f" * 64 if failure == "stale_hash" else None)
    assert result.status_code == 409, result.text
    expected_code = {
        "pending": "publication_policy_required",
        "rejected": "publication_policy_required",
        "wrong_entity": "publication_policy_required",
        "source_changed": "publication_stale",
        "stale_hash": "confirmation_required",
        "policy_changed": "policy_changed",
    }[failure]
    assert result.json()["detail"]["code"] == expected_code, result.text
    ctx.jobs.run_job.assert_not_called()
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, target["id"])
    assert row.status == "awaiting_approval"
    assert repo.revision(ctx.db, row).run_id is None


def test_unnotified_actor_cannot_approve_publication(context):
    ctx = context
    install_workflow(ctx)
    record = draft(ctx)
    execution_id = confirm(ctx, record)
    response = decide(ctx, execution_id, actor="unrelated-reviewer@example.org")
    assert response.status_code == 403, response.text
    ctx.db.expire_all()
    assert ctx.db.get(WorkflowExecutionDb, execution_id).status == "paused"
    ctx.jobs.run_job.assert_not_called()


def test_unconfigured_workflow_remains_optional(context):
    ctx = context
    record = draft(ctx)
    response = ctx.client.post(
        f"{BASE}/{record['id']}/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "confirmed"
    assert response.json()["workflow_execution_ids"] == []
    queued = queue(ctx, record)
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "queued"
    ctx.jobs.run_job.assert_called_once()


def test_workflow_role_picker_filters_publication_approval_privilege(context):
    ctx = context
    unrelated = AppRoleDb(
        id=str(uuid4()),
        name="Non-publication reviewer " + str(uuid4()),
        assigned_users="[]",
        assigned_groups="[]",
        feature_permissions="{}",
        approval_privileges=json.dumps({"PRODUCTS": True}),
        home_sections="[]",
        is_admin=False,
    )
    ctx.db.add(unrelated)
    ctx.db.commit()
    result = ctx.client.get(
        "/api/workflows/roles", params={"approval_entity": "KNOWLEDGE_PUBLICATIONS"}
    )
    assert result.status_code == 200, result.text
    app_ids = {r["id"] for r in result.json() if r["source"] == "app"}
    assert ctx.role.id in app_ids
    assert unrelated.id not in app_ids
    unfiltered = ctx.client.get("/api/workflows/roles")
    assert unfiltered.status_code == 200, unfiltered.text
    assert {ctx.role.id, unrelated.id} <= {r["id"] for r in unfiltered.json()}
    roles = ctx.client.get("/api/settings/roles")
    assert roles.status_code == 200, roles.text
    matching = next(r for r in roles.json() if r["id"] == ctx.role.id)
    assert matching["approval_privileges"]["KNOWLEDGE_PUBLICATIONS"] is True
