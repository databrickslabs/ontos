"""HTTP directory-denial feedback; real capture, policy and persistence boundaries."""

# ruff: noqa: F811 - imported pytest fixture registration
import pytest
from databricks.sdk.errors import BadRequest, PermissionDenied

from src.db_models.knowledge_publications import (
    KnowledgePublicationDb,
    KnowledgePublicationEventDb,
)
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.integration.test_knowledge_publications_acceptance import BASE, create
from src.tests.integration.test_knowledge_publications_acceptance import context as context

SECRET = "secret-directory-token"
DIRECTORY_ID = "confidential-scim-subject-id"
RAW_QUERY = 'userName eq "private@example.invalid"'


def confirm_response(ctx, record):
    return ctx.client.post(
        BASE + "/publications/" + record["id"] + "/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )


def assert_not_confirmed_or_dispatched(ctx, record):
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    assert row.status == revision.status == "draft"
    assert revision.confirmed_at is None
    assert revision.confirmed_by is None
    assert revision.confirmed_hash is None
    assert "actor_subject" not in (revision.checkpoint or {})
    assert not revision.workflow_execution_ids
    assert (
        ctx.db.query(KnowledgePublicationEventDb)
        .filter_by(publication_id=row.id, action="confirmed")
        .count()
        == 0
    )
    ctx.jobs.run_job.assert_not_called()


def test_scim_get_denial_is_actionable_safe_and_cannot_confirm_or_queue(context):
    ctx = context
    record = create(ctx, ["indirect"])
    # Give failed HTTP requests their own savepoint rather than rolling back
    # the integration fixture's shared outer transaction and the existing draft.
    ctx.db.connection().begin_nested()
    ctx.transport.users.list.reset_mock()
    ctx.transport.users.get.reset_mock()
    ctx.transport.users.get.side_effect = PermissionDenied(
        f"{SECRET} {DIRECTORY_ID} {RAW_QUERY} {ctx.user.email}",
        error_code="PERMISSION_DENIED",
    )
    denied = confirm_response(ctx, record)
    assert denied.status_code == 409, denied.text
    assert denied.json()["detail"] == {
        "code": "actor_directory_access_unavailable",
        "message": "The app identity cannot read the SCIM directory subject required to "
        "confirm this publication. Ask an administrator to review the app identity's directory access.",
    }
    assert "sign-in" not in denied.text and "refresh" not in denied.text
    for value in (SECRET, DIRECTORY_ID, RAW_QUERY, ctx.user.email, "PERMISSION_DENIED"):
        assert value not in denied.text
    ctx.transport.users.list.assert_called_once_with(
        filter=f'userName eq "{ctx.user.username}"',
        attributes="id",
        count=2,
    )
    ctx.transport.users.get.assert_called_once_with("123")
    assert_not_confirmed_or_dispatched(ctx, record)
    queued = ctx.client.post(
        BASE + "/publications/" + record["id"] + "/queue",
        json={"plan_hash": record["plan"]["plan_hash"]},
    )
    assert queued.status_code == 409, queued.text
    assert_not_confirmed_or_dispatched(ctx, record)
    # Positive control: the SAME real capture/HTTP path works when GET is allowed.
    ctx.transport.users.get.side_effect = None
    allowed = confirm_response(ctx, record)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["status"] == "confirmed"
    assert allowed.json()["checkpoint"]["actor_subject"]["id"] == "123"
    ctx.jobs.run_job.assert_not_called()


@pytest.mark.parametrize("failure", ["inactive", "bad_request"])
def test_other_identity_errors_keep_existing_generic_response(context, failure):
    ctx = context
    record = create(ctx, ["indirect"])
    # Give failed HTTP requests their own savepoint rather than rolling back
    # the integration fixture's shared outer transaction and the existing draft.
    ctx.db.connection().begin_nested()
    if failure == "inactive":
        ctx.transport.users.get.return_value.active = False
    else:
        # Vendor text/code alone must never trigger the PermissionDenied mapping.
        ctx.transport.users.get.side_effect = BadRequest(SECRET, error_code="PERMISSION_DENIED")
    response = confirm_response(ctx, record)
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "actor_identity_unavailable",
        "message": "Current directory identity could not be verified; refresh sign-in and confirm again",
    }
    assert SECRET not in response.text
    assert_not_confirmed_or_dispatched(ctx, record)
