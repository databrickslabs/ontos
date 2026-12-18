"""Recover failed-before-claim dispatch through real HTTP/source/policy persistence.

Only Jobs transport is doubled. Publication plans, source authorization,
confirmation, policy lookup, revisions and failure events use the application.
"""

import json
from uuid import uuid4

import pytest

from src.common.features import FeatureAccessLevel
from src.db_models.knowledge_publications import KnowledgePublicationDb, KnowledgePublicationEventDb
from src.db_models.settings import AppRoleDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.integration.test_knowledge_workflow_acceptance import (
    BASE,
    draft,
    install_workflow,
)
from src.tests.integration.test_knowledge_workflow_acceptance import context as context


@pytest.fixture
def wedged(context):
    ctx = context
    record = draft(ctx)
    confirmed = ctx.client.post(
        f"{BASE}/{record['id']}/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    ctx.jobs.run_job.return_value = 249
    queued = ctx.client.post(
        f"{BASE}/{record['id']}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert queued.status_code == 200, queued.text
    assert queued.json()["run_id"] == "249"
    assert set(queued.json()["checkpoint"]) == {"actor_subject", "publisher_service"}
    ctx.jobs.run_job.reset_mock()
    ctx.jobs.run_job.return_value = 250
    ctx.jobs.get_job_status.side_effect = lambda run_id: {
        "run_id": run_id,
        "job_id": 123,
        "life_cycle_state": "TERMINATED" if run_id == 249 else "RUNNING",
        "result_state": "FAILED" if run_id == 249 else None,
    }
    ctx.record = record
    return ctx


def retry(ctx, **payload):
    return ctx.client.post(
        f"{BASE}/{ctx.record['id']}/retry",
        json={"plan_hash": ctx.record["plan"]["plan_hash"], **payload},
    )


def assert_untouched(ctx):
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, ctx.record["id"])
    revision = repo.revision(ctx.db, row)
    assert row.status == revision.status == "queued"
    assert revision.run_id == "249"
    assert set(revision.checkpoint) == {"actor_subject", "publisher_service"}
    assert revision.error_code is None
    assert (
        ctx.db.query(KnowledgePublicationEventDb)
        .filter_by(publication_id=row.id, action="dispatch_failed_before_claim")
        .count()
        == 0
    )
    ctx.jobs.run_job.assert_not_called()


def test_retry_same_publication_and_hash_redispatches_once(wedged):
    ctx = wedged
    response = retry(ctx)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["id"] == ctx.record["id"]
    assert result["plan"]["plan_hash"] == ctx.record["plan"]["plan_hash"]
    assert result["status"] == "queued"
    assert result["run_id"] == "250"
    ctx.jobs.get_job_status.assert_called_once_with(249)
    ctx.jobs.run_job.assert_called_once_with(
        123, workflow_id="knowledge_page_sync", job_parameters={"publication_id": ctx.record["id"]}
    )
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, result["id"])
    assert row.current_revision == ctx.record["revision"]
    (event,) = (
        ctx.db.query(KnowledgePublicationEventDb)
        .filter_by(publication_id=row.id, action="dispatch_failed_before_claim")
        .all()
    )
    assert event.details["run_id"] == "249"
    assert event.details["plan_hash"] == result["plan"]["plan_hash"]
    again = retry(ctx)
    assert again.status_code == 409, again.text
    assert ctx.jobs.get_job_status.call_args.args == (250,)
    assert ctx.jobs.run_job.call_count == 1


@pytest.mark.parametrize(
    "life,result",
    [
        ("TERMINATED", "FAILED"),
        ("TERMINATED", "TIMEDOUT"),
        ("TERMINATED", "CANCELED"),
        ("INTERNAL_ERROR", "FAILED"),
        ("INTERNAL_ERROR", "TIMEDOUT"),
        ("INTERNAL_ERROR", "CANCELED"),
    ],
)
def test_retry_accepts_only_verified_terminal_failures(wedged, life, result):
    ctx = wedged
    ctx.jobs.get_job_status.side_effect = None
    ctx.jobs.get_job_status.return_value = {
        "run_id": 249,
        "job_id": 123,
        "life_cycle_state": life,
        "result_state": result,
    }
    assert retry(ctx).status_code == 200
    ctx.jobs.run_job.assert_called_once()


@pytest.mark.parametrize(
    "state",
    [
        None,
        {},
        {"run_id": 249, "job_id": 123, "life_cycle_state": "RUNNING", "result_state": "FAILED"},
        {"run_id": 249, "job_id": 123, "life_cycle_state": "TERMINATING", "result_state": "FAILED"},
        {"run_id": 249, "job_id": 123, "life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
        {"run_id": 249, "job_id": 123, "life_cycle_state": "TERMINATED", "result_state": None},
        {"run_id": 249, "job_id": 999, "life_cycle_state": "TERMINATED", "result_state": "FAILED"},
        {"run_id": 999, "job_id": 123, "life_cycle_state": "TERMINATED", "result_state": "FAILED"},
    ],
)
def test_retry_unknown_active_success_or_wrong_job_never_mutates(wedged, state):
    ctx = wedged
    ctx.jobs.get_job_status.side_effect = None
    ctx.jobs.get_job_status.return_value = state
    assert retry(ctx).status_code == 409
    ctx.jobs.get_job_status.assert_called_once_with(249)
    assert_untouched(ctx)


@pytest.mark.parametrize(
    "failure",
    [
        "stale_hash",
        "source_changed",
        "policy_changed",
        "revoked_source",
        "no_write",
        "wrong_owner",
        "browser_run_id",
    ],
)
def test_retry_keeps_original_run_on_current_guard_refusal(wedged, failure):
    ctx = wedged
    payload = {}
    if failure == "stale_hash":
        payload["plan_hash"] = "f" * 64
    elif failure == "source_changed":
        ctx.asset.description = "Changed after confirmation"
        ctx.db.commit()
    elif failure == "policy_changed":
        install_workflow(ctx)
    elif failure in ("revoked_source", "no_write"):
        role = AppRoleDb(
            id=str(uuid4()),
            name="Publication retry restriction " + str(uuid4()),
            assigned_groups="[]",
            assigned_users=json.dumps([ctx.owner.email]),
            home_sections="[]",
            approval_privileges="{}",
            feature_permissions=json.dumps(
                {
                    "knowledge-publisher": (
                        FeatureAccessLevel.READ_ONLY
                        if failure == "no_write"
                        else FeatureAccessLevel.READ_WRITE
                    ).value
                }
            ),
            is_admin=False,
        )
        ctx.db.add(role)
        ctx.db.commit()
        ctx.service_role.assigned_users = "[]"
        ctx.db.commit()
        ctx.user.groups = []
    elif failure == "wrong_owner":
        # An independently authenticated, bound direct publisher still cannot
        # retry another owner's record. A mismatched email/Me would only test
        # the earlier authenticated-requester guard.
        other = "another-owner@example.org"
        ctx.user.email = ctx.user.username = other
        principal = ctx.obo.current_user.me.return_value
        principal.id = "999"
        principal.user_name = other
        principal.emails[0].value = other
        policy = (
            ctx.db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one()
        )
        config = json.loads(policy.configuration)
        config["knowledge_sync_managers"].append(
            {"subject_id": "999", "user_name": other, "email": other}
        )
        policy.configuration = json.dumps(config)
        ctx.service_role.assigned_users = json.dumps([ctx.owner.email, other])
        ctx.db.commit()
    elif failure == "browser_run_id":
        payload["run_id"] = "249"
    response = retry(ctx, **payload)
    expected = {
        "stale_hash": 409,
        "source_changed": 409,
        "policy_changed": 409,
        "revoked_source": 403,
        "no_write": 403,
        "wrong_owner": 404,
        "browser_run_id": 422,
    }
    assert response.status_code == expected[failure], response.text
    assert_untouched(ctx)


def test_retry_status_lookup_failure_does_not_mutate(wedged):
    ctx = wedged
    ctx.jobs.get_job_status.side_effect = RuntimeError("transport unavailable")
    assert retry(ctx).status_code == 409
    assert_untouched(ctx)


@pytest.mark.parametrize("state", ["failed", "partial"])
def test_existing_queue_recovers_failed_and_partial_without_retry_endpoint(wedged, state):
    ctx = wedged
    row = ctx.db.get(KnowledgePublicationDb, ctx.record["id"])
    row.status = repo.revision(ctx.db, row).status = state
    ctx.db.commit()
    response = ctx.client.post(
        f"{BASE}/{row.id}/queue", json={"plan_hash": ctx.record["plan"]["plan_hash"]}
    )
    assert response.status_code == 200, response.text
    assert response.json()["run_id"] == "250"
    ctx.jobs.get_job_status.assert_not_called()
    ctx.jobs.run_job.assert_called_once()


def test_verified_legacy_preclaim_failure_releases_only_for_explicit_confirmation(wedged):
    ctx = wedged
    row = ctx.db.get(KnowledgePublicationDb, ctx.record["id"])
    revision = repo.revision(ctx.db, row)
    revision.checkpoint = {}
    ctx.db.commit()
    released = retry(ctx)
    assert released.status_code == 200, released.text
    record = released.json()
    assert record["status"] == "failed"
    assert record["run_id"] is None
    assert record["error_code"] == "actor_reconfirmation_required"
    ctx.jobs.run_job.assert_not_called()
    ctx.db.refresh(revision)
    assert revision.confirmed_hash is revision.confirmed_by is revision.confirmed_at is None
    assert revision.policy_fingerprint is None
    assert revision.workflow_execution_ids == []
    assert retry(ctx).status_code == 409
    blocked = ctx.client.post(f"{BASE}/{row.id}/queue", json={"plan_hash": revision.plan_hash})
    assert blocked.status_code == 409
    fresh = ctx.client.post(
        f"{BASE}/{row.id}/confirm",
        json={
            "plan_hash": revision.plan_hash,
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["checkpoint"]["actor_subject"]["revision_id"] == revision.id
    assert fresh.json()["error_code"] is None
    queued = ctx.client.post(f"{BASE}/{row.id}/queue", json={"plan_hash": revision.plan_hash})
    assert queued.status_code == 200, queued.text
    assert queued.json()["id"] == row.id
    assert queued.json()["run_id"] == "250"
    ctx.jobs.run_job.assert_called_once()


@pytest.mark.parametrize("progress", ["attempt", "checkpoint", "active_run"])
def test_legacy_release_never_ignores_execution_progress_or_live_run(wedged, progress):
    ctx = wedged
    row = ctx.db.get(KnowledgePublicationDb, ctx.record["id"])
    revision = repo.revision(ctx.db, row)
    revision.checkpoint = {"writer": {"principal_id": "known"}} if progress == "checkpoint" else {}
    if progress == "attempt":
        revision.attempt = 1
    if progress == "active_run":
        ctx.jobs.get_job_status.side_effect = None
        ctx.jobs.get_job_status.return_value = {
            "run_id": 249,
            "job_id": 123,
            "life_cycle_state": "RUNNING",
            "result_state": None,
        }
    ctx.db.commit()
    previous = dict(revision.checkpoint)
    response = retry(ctx)
    assert response.status_code == 409, response.text
    ctx.db.refresh(row)
    ctx.db.refresh(revision)
    assert row.status == revision.status == "queued"
    assert revision.run_id == "249"
    assert revision.confirmed_hash == ctx.record["plan"]["plan_hash"]
    assert revision.checkpoint == previous
    assert (
        ctx.db.query(KnowledgePublicationEventDb)
        .filter_by(publication_id=row.id, action="dispatch_failed_before_claim")
        .count()
        == 0
    )
    ctx.jobs.run_job.assert_not_called()
