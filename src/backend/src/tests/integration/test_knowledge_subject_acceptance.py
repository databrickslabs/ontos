"""Actual confirmation/source/job boundaries; only Databricks transport uses doubles."""

# ruff: noqa: F811 - imported pytest fixture registration
from copy import deepcopy

import pytest
from databricks.sdk.errors import PermissionDenied
from sqlalchemy.orm import Session

from src.common import knowledge_execution as execution
from src.db_models.knowledge_publications import KnowledgePublicationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.integration.test_knowledge_publications_acceptance import BASE, confirm, create
from src.tests.integration.test_knowledge_publications_acceptance import context as context
from src.tests.knowledge_service_fixtures import change_policy


def queue(ctx, record):
    response = ctx.client.post(
        BASE + "/publications/" + record["id"] + "/queue",
        json={"plan_hash": record["plan"]["plan_hash"]},
    )
    return response


def execute(ctx, publication_id):
    # Give the job its own transaction lifecycle without rolling back the API
    # fixture's outer transaction when an authorization refusal occurs.
    with Session(bind=ctx.db.get_bind(), join_transaction_mode="create_savepoint") as job_db:
        return execution.execute_queued(job_db, publication_id, ctx.transport)


def test_real_confirmation_binds_obo_self_and_job_never_queries_directory(context):
    ctx = context
    # A distinct UPN remains authoritative alongside the verified primary email.
    ctx.user.username = "steward@directory.example"
    ctx.obo.current_user.me.return_value.user_name = ctx.user.username
    change_policy(
        ctx,
        knowledge_sync_managers=[
            {"subject_id": "123", "user_name": ctx.user.username, "email": ctx.user.email}
        ],
    )
    record = confirm(ctx, create(ctx, ["indirect"]))
    marker = record["checkpoint"]["actor_subject"]
    assert marker["user_name"] == ctx.user.username
    assert marker["actor"] == ctx.user.email
    assert not {"groups", "active", "token"} & marker.keys()
    assert queue(ctx, record).status_code == 200
    ctx.transport.users.list.reset_mock()
    result = execute(ctx, record["id"])
    assert result["status"] == "exported", result
    ctx.transport.users.list.assert_not_called()
    ctx.transport.users.get.assert_not_called()
    ctx.obo.current_user.me.assert_called_with()


@pytest.mark.parametrize("change", ["missing", "revision", "hash", "policy", "actor"])
def test_stale_server_binding_refuses_dispatch_without_new_job(context, change):
    ctx = context
    record = confirm(ctx, create(ctx, ["indirect"]))
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    progress = deepcopy(revision.checkpoint)
    if change == "missing":
        progress.pop("actor_subject")
    else:
        progress["actor_subject"][
            {
                "revision": "revision",
                "hash": "plan_hash",
                "policy": "policy_fingerprint",
                "actor": "actor",
            }[change]
        ] = 88 if change == "revision" else "changed"
    revision.checkpoint = progress
    ctx.db.commit()
    response = queue(ctx, record)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "actor_reconfirmation_required"
    ctx.jobs.run_job.assert_not_called()


@pytest.mark.parametrize("change", ["id", "name", "primary", "direct_role"])
def test_job_reloads_current_explicit_service_authority(context, change):
    ctx = context
    record = confirm(ctx, create(ctx, ["indirect"]))
    assert queue(ctx, record).status_code == 200
    if change == "direct_role":
        ctx.service_role.assigned_users = "[]"
        ctx.db.commit()
    else:
        binding = {"subject_id": "123", "user_name": ctx.user.username, "email": ctx.user.email}
        binding[{"id": "subject_id", "name": "user_name", "primary": "email"}[change]] = (
            "999" if change == "id" else "changed@example.org"
        )
        change_policy(ctx, knowledge_sync_managers=[binding])
    result = execute(ctx, record["id"])
    assert result["status"] == "failed", result
    assert result["error_code"] == (
        "actor_permission_denied" if change == "direct_role" else "publisher_service_policy_changed"
    )
    assert "manifest" not in result["checkpoint"]
    assert result["remote_name"] is None
    ctx.transport.users.list.assert_not_called()
    ctx.transport.users.get.assert_not_called()


@pytest.mark.parametrize("change", ["inactive", "groups", "forbidden"])
def test_service_job_does_not_claim_directory_status_or_group_authority(context, change):
    ctx = context
    record = confirm(ctx, create(ctx, ["indirect"]))
    assert queue(ctx, record).status_code == 200
    principal = ctx.transport.users.get.return_value
    if change == "inactive":
        principal.active = False
    elif change == "groups":
        principal.groups = []
    else:
        ctx.transport.users.get.side_effect = PermissionDenied("denied")
    result = execute(ctx, record["id"])
    assert result["status"] == "exported", result
    assert "manifest" in result["checkpoint"]
    ctx.transport.users.list.assert_not_called()
    ctx.transport.users.get.assert_not_called()


def test_revision_requires_fresh_server_capture(context):
    ctx = context
    original = confirm(ctx, create(ctx, ["indirect"]))
    revised = ctx.client.put(BASE + "/publications/" + original["id"], json=original["config"])
    assert revised.status_code == 200, revised.text
    assert "actor_subject" not in (revised.json()["checkpoint"] or {})
    confirmed = confirm(ctx, revised.json())
    marker = confirmed["checkpoint"]["actor_subject"]
    assert marker["revision"] == 2
    assert marker["revision_id"] != original["checkpoint"]["actor_subject"]["revision_id"]


def test_legacy_queued_job_requires_reconfirmation_without_directory_fallback(context):
    ctx = context
    record = confirm(ctx, create(ctx, ["indirect"]))
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    revision.checkpoint = {}
    row.status = revision.status = "queued"
    ctx.db.commit()
    ctx.transport.users.list.reset_mock()
    ctx.transport.users.get.reset_mock()
    result = execute(ctx, row.id)
    assert result["status"] == "failed", result
    assert result["error_code"] == "actor_reconfirmation_required"
    assert "manifest" not in result["checkpoint"]
    ctx.transport.users.list.assert_not_called()
    ctx.transport.users.get.assert_not_called()


def test_browser_cannot_supply_subject_marker(context):
    ctx = context
    record = create(ctx, ["indirect"])
    response = ctx.client.post(
        BASE + "/publications/" + record["id"] + "/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
            "actor_subject": {"id": "browser-chosen-user"},
        },
    )
    assert response.status_code == 422, response.text
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    assert revision.confirmed_at is None
    assert "actor_subject" not in (revision.checkpoint or {})
