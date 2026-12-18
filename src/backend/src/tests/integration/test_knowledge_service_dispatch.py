"""Real HTTP/service authority across the durable queue-to-Jobs dispatch boundary.

Only the shared fixture's external transports are doubled. The timing hook calls
real manager.queue and Session.commit before applying actual database changes;
no authorization, plan composition, policy or dispatch guard is replaced.
SQLite's fixture transaction is local acceptance, not live PostgreSQL/Jobs proof.
"""

import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from src.controller.knowledge_publications_manager import KnowledgePublicationsManager
from src.db_models.assets import AssetDb
from src.db_models.knowledge_publications import KnowledgePublicationDb, KnowledgePublicationEventDb
from src.db_models.settings import AppRoleDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.repositories.workflow_installations_repository import workflow_installation_repo
from src.tests.knowledge_service_fixtures import BASE, ROLE, config_for, create_confirm
from src.tests.knowledge_service_fixtures import service_context as service_context


def after_real_queue_commit(ctx, monkeypatch, publication_ids, revoke):
    """Arm only from real queue results, fire only after that request's real commit."""
    wanted = set(publication_ids)
    phase = SimpleNamespace(owner=None, queued={}, fired=False, committed_ids=[])
    real_queue = KnowledgePublicationsManager.queue
    real_commit = Session.commit

    def queue(self, *args, **kwargs):
        result = real_queue(self, *args, **kwargs)
        if result["id"] in wanted:
            assert result["status"] == "queued"
            phase.owner = self.db
            phase.queued[result["id"]] = deepcopy(result)
        return result

    def commit(db):
        real_commit(db)
        if db is not phase.owner or phase.fired or set(phase.queued) != wanted:
            return
        # These assertions establish the exact production boundary: the queue
        # results really committed, no run has been assigned and RPC is pending.
        ctx.jobs.run_job.assert_not_called()
        for publication_id in sorted(wanted):
            db.expire_all()
            row = db.get(KnowledgePublicationDb, publication_id)
            revision = repo.revision(db, row)
            assert row.status == revision.status == "queued"
            assert revision.run_id is None
            assert revision.confirmed_hash == phase.queued[publication_id]["plan"]["plan_hash"]
            assert revision.confirmed_by == ctx.user.email and revision.confirmed_at is not None
            phase.committed_ids.append(publication_id)
        phase.fired = True
        revoke(db)
        real_commit(db)

    monkeypatch.setattr(KnowledgePublicationsManager, "queue", queue)
    monkeypatch.setattr(Session, "commit", commit)
    return phase


def revoke_authority(ctx, db, kind):
    if kind in {"binding", "policy"}:
        row = db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one()
        config = json.loads(row.configuration)
        if kind == "binding":
            config["knowledge_sync_managers"] = [
                {
                    "subject_id": "999",
                    "user_name": "different@directory.example",
                    "email": "different@primary.example",
                }
            ]
        else:
            config["knowledge_service_reads"] = False
        row.configuration = json.dumps(config)
    elif kind == "direct_role":
        db.query(AppRoleDb).filter_by(name=ROLE).one().assigned_users = "[]"
    else:
        assert kind == "source"
        db.get(AssetDb, UUID(ctx.asset_id)).properties = {
            "publication_content_classification": "restricted"
        }


def assert_no_directory_or_page_io(ctx):
    ctx.sp.users.list.assert_not_called()
    ctx.sp.users.get.assert_not_called()
    ctx.sp.current_user.me.assert_not_called()
    assert ctx.transport.reads == [] and ctx.transport.writes == []


def assert_refused_undispatched(ctx, record):
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    assert row.status == revision.status == "failed"
    assert row.remote_name is None and revision.run_id is None and revision.attempt == 0
    assert revision.error_code == "dispatch_reconfirmation_required"
    assert revision.confirmed_hash is revision.confirmed_by is revision.confirmed_at is None
    assert revision.policy_fingerprint is None
    assert revision.workflow_execution_ids == []
    event = (
        ctx.db.query(KnowledgePublicationEventDb)
        .filter_by(
            publication_id=row.id,
            revision=revision.revision,
            action="dispatch_authorization_refused",
        )
        .one()
    )
    assert event.details["job_started"] is False
    assert event.details["plan_hash"] == record["plan"]["plan_hash"]
    assert_no_directory_or_page_io(ctx)


@pytest.mark.parametrize("kind", ["binding", "direct_role", "source", "policy"])
def test_http_queue_rechecks_revocation_committed_after_queue_before_jobs(
    service_context, monkeypatch, kind
):
    ctx = service_context
    record = create_confirm(ctx)
    assert (
        record["status"] == "confirmed"
        and record["checkpoint"]["publisher_service"]["mode"] == "publisher_service"
    )
    phase = after_real_queue_commit(
        ctx, monkeypatch, [record["id"]], lambda db: revoke_authority(ctx, db, kind)
    )
    response = ctx.client.post(
        f"{BASE}/publications/{record['id']}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert phase.fired and phase.committed_ids == [record["id"]]
    assert response.status_code in {403, 404, 409, 422}, response.text
    ctx.jobs.run_job.assert_not_called()
    assert_refused_undispatched(ctx, record)
    assert ctx.user.groups == [
        "test_admins"
    ]  # Group claims cannot restore direct service authority.


def test_unchanged_authority_after_queue_commit_dispatches_positive_control(
    service_context, monkeypatch
):
    ctx = service_context
    record = create_confirm(ctx)
    phase = after_real_queue_commit(ctx, monkeypatch, [record["id"]], lambda db: None)
    ctx.jobs.run_job.return_value = 7301
    response = ctx.client.post(
        f"{BASE}/publications/{record['id']}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert phase.fired and response.status_code == 200, response.text
    assert response.json()["id"] == record["id"] and response.json()["run_id"] == "7301"
    ctx.jobs.run_job.assert_called_once_with(
        42, workflow_id="knowledge_page_sync", job_parameters={"publication_id": record["id"]}
    )
    ctx.db.expire_all()
    revision = repo.revision(ctx.db, ctx.db.get(KnowledgePublicationDb, record["id"]))
    assert revision.run_id == "7301" and revision.confirmed_hash == record["plan"]["plan_hash"]
    assert_no_directory_or_page_io(ctx)


def test_queued_without_run_redispatches_same_publication_after_real_http_commit(
    service_context, monkeypatch
):
    ctx = service_context
    record = create_confirm(ctx)
    # A missing installation leaves committed queued intent, with no uncertain
    # Jobs call. Restore only that transport fixture before retrying the HTTP path.
    with monkeypatch.context() as missing:
        missing.setattr(workflow_installation_repo, "get_by_workflow_id", lambda **kwargs: None)
        first = ctx.client.post(
            f"{BASE}/publications/{record['id']}/queue",
            json={"plan_hash": record["plan"]["plan_hash"]},
        )
    assert first.status_code == 409, first.text
    ctx.jobs.run_job.assert_not_called()
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    before = repo.revision(ctx.db, row)
    assert row.status == before.status == "queued" and before.run_id is None
    request_id, revision_id = before.request_id, before.id
    ctx.jobs.run_job.return_value = 7302
    second = ctx.client.post(
        f"{BASE}/publications/{record['id']}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert second.status_code == 200, second.text
    assert second.json()["id"] == record["id"] and second.json()["run_id"] == "7302"
    ctx.jobs.run_job.assert_called_once_with(
        42, workflow_id="knowledge_page_sync", job_parameters={"publication_id": record["id"]}
    )
    ctx.db.expire_all()
    after = repo.revision(ctx.db, ctx.db.get(KnowledgePublicationDb, record["id"]))
    assert (after.id, after.request_id, after.run_id) == (revision_id, request_id, "7302")
    assert after.confirmed_hash == record["plan"]["plan_hash"]
    assert_no_directory_or_page_io(ctx)


def confirmed_with_independent_source(ctx, number):
    source = ctx.db.get(AssetDb, UUID(ctx.asset_id))
    asset = AssetDb(
        name=f"Independent dispatch source {number}",
        description="Reviewed independent source",
        asset_type_id=source.asset_type_id,
        status="active",
        created_by=ctx.user.email,
    )
    ctx.db.add(asset)
    ctx.db.commit()
    config = config_for(ctx)
    config["sources"] = [{"entity_type": "asset", "entity_id": str(asset.id)}]
    config["fields"]["description"] = {"source": f"asset:{asset.id}.description"}
    return create_confirm(ctx, config)


def test_mixed_batch_post_commit_refusal_dispatches_only_verified_ids_once(
    service_context, monkeypatch
):
    ctx = service_context
    refused = create_confirm(ctx)
    accepted = [confirmed_with_independent_source(ctx, number) for number in (1, 2)]
    records = [refused, *accepted]
    phase = after_real_queue_commit(
        ctx,
        monkeypatch,
        [record["id"] for record in records],
        lambda db: revoke_authority(ctx, db, "source"),
    )
    ctx.jobs.run_job.return_value = 7303
    response = ctx.client.post(
        BASE + "/batch/queue",
        json={
            "items": [
                {"publication_id": record["id"], "plan_hash": record["plan"]["plan_hash"]}
                for record in records
            ],
        },
    )
    assert phase.fired and set(phase.committed_ids) == {record["id"] for record in records}
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["run_id"] == "7303"
    ctx.jobs.run_job.assert_called_once()
    call = ctx.jobs.run_job.call_args
    assert call.args == (42,) and call.kwargs["workflow_id"] == "knowledge_page_sync"
    assert json.loads(call.kwargs["job_parameters"]["publication_ids"]) == [
        record["id"] for record in accepted
    ]
    items = {item["publication_id"]: item for item in payload["items"]}
    assert set(items) == {record["id"] for record in records}
    assert "error" in items[refused["id"]] and "record" not in items[refused["id"]]
    assert_refused_undispatched(ctx, refused)
    for record in accepted:
        item = items[record["id"]]
        assert "error" not in item
        assert item["record"]["id"] == record["id"] and item["record"]["run_id"] == "7303"
        ctx.db.expire_all()
        row = ctx.db.get(KnowledgePublicationDb, record["id"])
        revision = repo.revision(ctx.db, row)
        assert row.status == revision.status == "queued"
        assert revision.run_id == item["record"]["run_id"] and revision.run_id is not None
        assert revision.confirmed_hash == record["plan"]["plan_hash"]
    assert_no_directory_or_page_io(ctx)
