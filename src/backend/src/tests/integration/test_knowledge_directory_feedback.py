"""Service confirmation verifies authenticated self, without directory authority."""

# ruff: noqa: F811 - imported pytest fixture registration
import pytest
from databricks.sdk.errors import BadRequest, PermissionDenied

from src.db_models.knowledge_publications import (
    KnowledgePublicationDb,
    KnowledgePublicationEventDb,
)
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.knowledge_service_fixtures import BASE, SUBJECT_ID, config_for
from src.tests.knowledge_service_fixtures import service_context as context  # noqa: F401

SECRET = "secret-directory-token"
DIRECTORY_ID = "confidential-scim-subject-id"
RAW_QUERY = 'userName eq "private@example.invalid"'


def create_draft(ctx):
    config = config_for(ctx)
    config["delivery_modes"] = ["indirect"]
    response = ctx.client.post(BASE + "/publications", json=config)
    assert response.status_code == 201, response.text
    return response.json()


def confirm_response(ctx, record):
    return ctx.client.post(
        BASE + "/publications/" + record["id"] + "/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )


def assert_no_directory_access(ctx):
    ctx.sp.users.list.assert_not_called()
    ctx.sp.users.get.assert_not_called()
    ctx.sp.current_user.me.assert_not_called()


def assert_not_confirmed_or_dispatched(ctx, record):
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    assert row.status == revision.status == "draft"
    assert revision.confirmed_at is None
    assert revision.confirmed_by is None
    assert revision.confirmed_hash is None
    assert "actor_subject" not in (revision.checkpoint or {})
    assert "publisher_service" not in (revision.checkpoint or {})
    assert not revision.workflow_execution_ids
    assert (
        ctx.db.query(KnowledgePublicationEventDb)
        .filter_by(publication_id=row.id, action="confirmed")
        .count()
        == 0
    )
    ctx.jobs.run_job.assert_not_called()
    assert_no_directory_access(ctx)


def test_service_confirmation_does_not_require_sp_directory_access(context):
    ctx = context
    ctx.sp.users.get.side_effect = PermissionDenied(
        f"{SECRET} {DIRECTORY_ID} {RAW_QUERY} {ctx.user.email}",
        error_code="PERMISSION_DENIED",
    )
    record = create_draft(ctx)
    response = confirm_response(ctx, record)
    assert response.status_code == 200, response.text
    confirmed = response.json()
    assert confirmed["status"] == "confirmed"
    assert confirmed["checkpoint"]["actor_subject"]["id"] == SUBJECT_ID
    assert confirmed["checkpoint"]["publisher_service"]["mode"] == "publisher_service"
    assert "groups" not in confirmed["checkpoint"]["actor_subject"]
    assert ctx.obo.current_user.me.called
    assert_no_directory_access(ctx)
    ctx.jobs.run_job.assert_not_called()


@pytest.mark.parametrize("failure", ["inactive", "bad_request", "permission_denied"])
def test_failed_authenticated_self_is_safe_and_cannot_confirm_or_queue(context, failure):
    ctx = context
    record = create_draft(ctx)
    ctx.db.connection().begin_nested()
    self_api = ctx.obo.current_user.me
    if failure == "inactive":
        self_api.return_value.active = False
    else:
        error_type = BadRequest if failure == "bad_request" else PermissionDenied
        self_api.side_effect = error_type(
            f"{SECRET} {DIRECTORY_ID} {RAW_QUERY} {ctx.user.email}",
            error_code="PERMISSION_DENIED",
        )
    response = confirm_response(ctx, record)
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == {
        "code": "authenticated_requester_unavailable",
        "message": "Current publisher-service policy or identity does not authorize this operation",
    }
    for value in (SECRET, DIRECTORY_ID, RAW_QUERY, ctx.user.email, "PERMISSION_DENIED"):
        assert value not in response.text
    assert "directory" not in response.text.lower()
    assert_not_confirmed_or_dispatched(ctx, record)
    queued = ctx.client.post(
        BASE + "/publications/" + record["id"] + "/queue",
        json={"plan_hash": record["plan"]["plan_hash"]},
    )
    assert queued.status_code == 403, queued.text
    assert queued.json() == response.json()
    assert_not_confirmed_or_dispatched(ctx, record)
    # Restoring authenticated self permits explicit confirmation of the same draft.
    self_api.side_effect = None
    self_api.return_value.active = True
    allowed = confirm_response(ctx, record)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["checkpoint"]["actor_subject"]["id"] == SUBJECT_ID
    assert_no_directory_access(ctx)
    ctx.jobs.run_job.assert_not_called()
