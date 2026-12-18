"""Real service-mode HTTP, source/policy managers and durable job acceptance.

Databricks OBO self, SP Me, HTTPS metadata/Page transport and installed Jobs are
the only doubles. This is local transport acceptance, not live platform proof.
"""

import json
from copy import deepcopy
from uuid import UUID, uuid4

import pytest

from src.db_models.assets import AssetDb
from src.db_models.knowledge_publications import KnowledgePublicationDb
from src.db_models.settings import AppRoleDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.knowledge_service_fixtures import (
    BASE,
    ROLE,
    SUBJECT_ID,
    WORKSPACE_ID,
    WRITER_ID,
    change_policy,
    config_for,
    confirm,
    create_confirm,
    execute,
    queue,
)
from src.tests.knowledge_service_fixtures import service_context as service_context


def assert_no_directory(ctx):
    ctx.sp.users.list.assert_not_called()
    ctx.sp.users.get.assert_not_called()
    ctx.sp.current_user.me.assert_not_called()


def test_http_preview_confirm_queue_execute_and_managed_reconciliation(service_context):
    ctx = service_context
    preview = ctx.client.post(BASE + "/preview", json=config_for(ctx))
    assert preview.status_code == 200, preview.text
    assert preview.json()["authorization"]["mode"] == "publisher_service"
    assert not any(issue["blocking"] for issue in preview.json()["issues"])
    record = create_confirm(ctx)
    checkpoint = record["checkpoint"]
    assert checkpoint["actor_subject"]["id"] == SUBJECT_ID
    saved_row = ctx.db.get(KnowledgePublicationDb, record["id"])
    saved_revision = repo.revision(ctx.db, saved_row)
    assert checkpoint["actor_subject"]["revision_id"] == saved_revision.id
    assert saved_revision.policy_fingerprint == checkpoint["actor_subject"]["policy_fingerprint"]
    assert checkpoint["actor_subject"]["plan_hash"] == record["plan"]["plan_hash"]
    receipt = checkpoint["publisher_service"]
    assert receipt["policy_hash"] == record["plan"]["authorization"]["policy_hash"]
    assert receipt["writer"]["principal_id"] == WRITER_ID
    assert receipt["writer"]["workspace_id"] == WORKSPACE_ID
    assert "synthetic-user-session" not in json.dumps(record)
    queued = queue(ctx, record)
    assert queued["run_id"] == "42"
    assert ctx.jobs.run_job.call_count == 1
    result = execute(ctx, record)
    assert result["status"] == "succeeded", result
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    page = revision.checkpoint["page"]
    assert page["request_id"] == revision.request_id
    assert page["page"]["name"] == row.remote_name
    assert revision.checkpoint["writer"] == receipt["writer"]
    assert ctx.transport.request_ids[revision.request_id] == row.remote_name
    before = len(ctx.transport.reads)
    reconciled = ctx.client.post(f"{BASE}/publications/{record['id']}/reconcile")
    assert reconciled.status_code == 200, reconciled.text
    assert len(ctx.transport.reads) == before + 1
    assert len(ctx.transport.writes) == 1
    assert ctx.transport.public_requests and ctx.transport.attestations
    assert ctx.obo.current_user.me.call_count >= 2
    assert_no_directory(ctx)


def test_unknown_page_cannot_be_read_without_original_create_ledger(service_context):
    ctx = service_context
    record = create_confirm(ctx)
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    row.remote_name = "pages/" + str(uuid4())
    ctx.db.commit()
    response = ctx.client.post(f"{BASE}/publications/{record['id']}/reconcile")
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "managed_page_required"
    assert ctx.transport.reads == [] and ctx.transport.writes == []
    assert_no_directory(ctx)


def test_group_admin_cannot_replace_a_current_direct_source_grant(service_context):
    ctx = service_context
    record = create_confirm(ctx)
    role = ctx.db.query(AppRoleDb).filter_by(name=ROLE).one()
    role.feature_permissions = json.dumps(
        {"knowledge-publisher": "Read/Write", "assets": "Read-only"}
    )
    ctx.db.commit()
    response = ctx.client.post(BASE + "/preview", json=record["config"])
    assert response.status_code in (403, 404), response.text
    assert ctx.user.groups == ["test_admins"]
    assert not ctx.transport.writes
    assert_no_directory(ctx)


@pytest.mark.parametrize("revocation", ["binding", "direct_role", "policy", "source"])
def test_queued_job_revalidates_current_service_authority_before_write(service_context, revocation):
    ctx = service_context
    record = create_confirm(ctx)
    queue(ctx, record)
    if revocation == "binding":
        change_policy(
            ctx,
            knowledge_sync_managers=[
                {
                    "subject_id": "999",
                    "user_name": "different@example.org",
                    "email": "different@example.org",
                }
            ],
        )
    elif revocation == "direct_role":
        role = ctx.db.query(AppRoleDb).filter_by(name=ROLE).one()
        role.assigned_users = "[]"
        ctx.db.commit()
    elif revocation == "policy":
        change_policy(ctx, knowledge_service_reads=False)
    else:
        asset = ctx.db.get(AssetDb, UUID(ctx.asset_id))
        asset.properties = {"publication_content_classification": "restricted"}
        ctx.db.commit()
    result = execute(ctx, record)
    assert result["status"] == "failed", result
    expected = {
        "binding": "publisher_service_policy_changed",
        "direct_role": "actor_permission_denied",
        "policy": "publisher_service_policy_changed",
        "source": "publication_execution_failed",
    }
    assert result["error_code"] == expected[revocation], result
    assert ctx.transport.writes == [] and ctx.transport.reads == []
    assert ctx.user.groups == ["test_admins"]
    assert ctx.db.get(AssetDb, UUID(ctx.asset_id)) is not None
    assert_no_directory(ctx)


def test_confirmation_rejects_mismatched_authenticated_obo_self(service_context):
    ctx = service_context
    response = ctx.client.post(BASE + "/publications", json=config_for(ctx))
    assert response.status_code == 201, response.text
    record = response.json()
    ctx.obo.current_user.me.return_value.id = "999"
    refused = ctx.client.post(
        f"{BASE}/publications/{record['id']}/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    assert refused.status_code in (403, 409), refused.text
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    assert repo.revision(ctx.db, row).confirmed_at is None
    assert ctx.transport.writes == []
    assert_no_directory(ctx)


def test_live_writer_account_mismatch_blocks_confirmation(service_context):
    ctx = service_context
    response = ctx.client.post(BASE + "/publications", json=config_for(ctx))
    assert response.status_code == 201, response.text
    record = response.json()
    ctx.transport.metadata["account_id"] = str(uuid4())
    refused = ctx.client.post(
        f"{BASE}/publications/{record['id']}/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "publisher_service_identity_unavailable"
    assert not ctx.transport.writes
    assert_no_directory(ctx)


def test_reviewed_managed_update_uses_real_final_get_and_single_patch(service_context):
    ctx = service_context
    original = create_confirm(ctx)
    queue(ctx, original)
    delivered = execute(ctx, original)
    assert delivered["status"] == "succeeded", delivered
    config = deepcopy(original["config"])
    config["fields"]["description"] = {"value": "Explicitly reviewed service update"}
    revised = ctx.client.put(f"{BASE}/publications/{original['id']}", json=config)
    assert revised.status_code == 200, revised.text
    update = revised.json()
    assert (
        update["plan"]["remote_update"]["baseline"]["description"]
        == "Reviewed governed source text"
    )
    reviewed = confirm(ctx, update, updating=True)
    queue(ctx, reviewed)
    result = execute(ctx, reviewed)
    assert result["status"] == "succeeded", result
    assert [write[0] for write in ctx.transport.writes] == ["POST", "PATCH"]
    name = next(iter(ctx.transport.pages))
    patch_index = ctx.transport.page_calls.index(("PATCH", name))
    assert ctx.transport.page_calls[patch_index - 1] == ("GET", name)
    assert ctx.transport.page_calls[patch_index + 1 :] == [("GET", name), ("GET", name)]
    assert ctx.transport.pages[name]["description"] == "Explicitly reviewed service update"
    assert len(ctx.transport.reads) >= 2
    assert_no_directory(ctx)
