"""Revalidate real service authority after final Page observation, before PATCH."""

import json
from copy import deepcopy
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from src.common.knowledge_execution import execute_queued
from src.common.knowledge_remote import KnowledgeUpdateOutcomeUnknown
from src.controller.settings_manager import SettingsManager
from src.db_models.assets import AssetDb
from src.db_models.knowledge_publications import (
    KnowledgePublicationDb,
    KnowledgePublicationEventDb,
    KnowledgePublicationRevisionDb,
)
from src.db_models.settings import AppRoleDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.knowledge_service_fixtures import (
    BASE,
    DOMAIN,
    ROLE,
    change_policy,
    confirm,
    create_confirm,
    execute,
    queue,
)
from src.tests.knowledge_service_fixtures import service_context as service_context


def reviewed_update(ctx, *, preserve_domain=False):
    original = create_confirm(ctx)
    queue(ctx, original)
    assert execute(ctx, original)["status"] == "succeeded"
    config = deepcopy(original["config"])
    config["fields"]["description"] = {"value": "Reviewed next version"}
    if preserve_domain:
        config["fields"]["domain"] = {"mode": "preserve"}
    response = ctx.client.put(f"{BASE}/publications/{original['id']}", json=config)
    assert response.status_code == 200, response.text
    reviewed = confirm(ctx, response.json(), updating=True)
    queue(ctx, reviewed)
    return reviewed


@pytest.mark.parametrize(
    "change", ["binding", "direct_role", "policy", "source_version", "receipt", "writer", "account"]
)
def test_revocation_during_final_get_records_known_abort_without_patch(service_context, change):
    ctx = service_context
    reviewed = reviewed_update(ctx)
    triggered = []
    with Session(bind=ctx.db.get_bind(), join_transaction_mode="create_savepoint") as job_db:
        original = ctx.transport.sdk_do

        def sdk_do(method, path, **kwargs):
            value = original(method, path, **kwargs)
            if method == "GET" and path.startswith("/api/2.0/knowledge/pages/") and not triggered:
                triggered.append(True)
                if change in ("binding", "policy"):
                    row = (
                        job_db.query(WorkflowConfigurationDb)
                        .filter_by(workflow_id="knowledge_page_sync")
                        .one()
                    )
                    config = json.loads(row.configuration)
                    config[
                        "knowledge_sync_managers" if change == "binding" else "knowledge_enabled"
                    ] = [] if change == "binding" else False
                    row.configuration = json.dumps(config)
                elif change == "direct_role":
                    job_db.query(AppRoleDb).filter_by(name=ROLE).one().assigned_users = "[]"
                elif change == "source_version":
                    job_db.get(
                        AssetDb, UUID(ctx.asset_id)
                    ).description = "Changed during remote observation"
                elif change == "receipt":
                    row = job_db.get(KnowledgePublicationDb, reviewed["id"])
                    revision = repo.revision(job_db, row)
                    progress = deepcopy(revision.checkpoint)
                    progress["actor_subject"]["id"] = "999"
                    revision.checkpoint = progress
                elif change == "writer":
                    ctx.transport.writer["id"] = "999"
                else:
                    ctx.transport.metadata["account_id"] = "different-account"
                job_db.commit()  # Model a revocation committed before the final guard.
            return value

        ctx.sp.api_client.do.side_effect = sdk_do
        result = execute_queued(job_db, reviewed["id"], ctx.sp)
    assert triggered
    assert result["status"] == "failed", result
    assert result["error_code"] == "update_revalidation_failed"
    assert result["checkpoint"]["update"]["outcome"] == "not_written"
    assert result["checkpoint"]["update"]["aborted"]["reason"] == "revalidation_failed"
    assert [item[0] for item in ctx.transport.writes] == ["POST"]
    assert (
        next(iter(ctx.transport.pages.values()))["description"] == "Reviewed governed source text"
    )


@pytest.mark.parametrize("change", ["revision", "cancelled"])
def test_superseding_state_blocks_patch_without_clobbering_new_state(service_context, change):
    ctx = service_context
    reviewed = reviewed_update(ctx)
    triggered = []
    with Session(bind=ctx.db.get_bind(), join_transaction_mode="create_savepoint") as job_db:
        original = ctx.transport.sdk_do

        def sdk_do(method, path, **kwargs):
            value = original(method, path, **kwargs)
            if method == "GET" and path.startswith("/api/2.0/knowledge/pages/") and not triggered:
                triggered.append(True)
                row = job_db.get(KnowledgePublicationDb, reviewed["id"])
                revision = repo.revision(job_db, row)
                if change == "revision":
                    row.current_revision += 1
                    row.status = "draft"
                    job_db.add(
                        KnowledgePublicationRevisionDb(
                            publication_id=row.id,
                            revision=row.current_revision,
                            status="draft",
                            config=deepcopy(revision.config),
                            plan=deepcopy(revision.plan),
                            plan_hash=revision.plan_hash,
                        )
                    )
                else:
                    row.status = revision.status = "cancelled"
                job_db.commit()
            return value

        ctx.sp.api_client.do.side_effect = sdk_do
        with pytest.raises(KnowledgeUpdateOutcomeUnknown):
            # The original revision cannot persist abort over a superseding
            # state. Its intent stays unresolved; it must never replay a PATCH.
            execute_queued(job_db, reviewed["id"], ctx.sp)
        job_db.expire_all()
        row = job_db.get(KnowledgePublicationDb, reviewed["id"])
        assert row.status == ("draft" if change == "revision" else "cancelled")
    assert triggered
    assert [item[0] for item in ctx.transport.writes] == ["POST"]


def test_role_switcher_cannot_restore_a_revoked_direct_role(service_context, monkeypatch):
    ctx = service_context
    record = create_confirm(ctx)
    queue(ctx, record)
    ctx.db.query(AppRoleDb).filter_by(name=ROLE).one().assigned_users = "[]"
    role = AppRoleDb(
        name="Unassigned role-switcher authority",
        assigned_groups="[]",
        assigned_users="[]",
        feature_permissions=json.dumps({"knowledge-publisher": "Admin", "assets": "Admin"}),
        is_admin=True,
    )
    ctx.db.add(role)
    ctx.db.commit()
    monkeypatch.setattr(
        SettingsManager, "get_applied_role_override_for_user", lambda self, email: role.id
    )
    result = execute(ctx, record)
    assert result["status"] == "failed"
    assert result["error_code"] == "actor_permission_denied"
    assert ctx.transport.writes == [] and ctx.transport.reads == []


def test_managed_page_read_revoked_during_fetch_never_returns_body(service_context):
    ctx = service_context
    record = create_confirm(ctx)
    queue(ctx, record)
    assert execute(ctx, record)["status"] == "succeeded"
    url = f"{BASE}/publications/{record['id']}/reconcile"
    assert ctx.client.post(url).status_code == 200
    original = ctx.transport.sdk_do
    triggered = []

    def sdk_do(method, path, **kwargs):
        value = original(method, path, **kwargs)
        if method == "GET" and path.startswith("/api/2.0/knowledge/pages/"):
            triggered.append(True)
            ctx.db.query(AppRoleDb).filter_by(name=ROLE).one().assigned_users = "[]"
            ctx.db.commit()
        return value

    ctx.sp.api_client.do.side_effect = sdk_do
    refused = ctx.client.post(url)
    assert triggered and refused.status_code == 403, refused.text
    assert "Reviewed governed source text" not in refused.text
    assert len(ctx.transport.writes) == 1


def test_direct_readonly_publisher_can_read_but_cannot_revise(service_context):
    ctx = service_context
    record = create_confirm(ctx)
    queue(ctx, record)
    assert execute(ctx, record)["status"] == "succeeded"
    role = ctx.db.query(AppRoleDb).filter_by(name=ROLE).one()
    permissions = json.loads(role.feature_permissions)
    permissions["knowledge-publisher"] = "Read-only"
    role.feature_permissions = json.dumps(permissions)
    ctx.db.commit()
    read = ctx.client.post(f"{BASE}/publications/{record['id']}/reconcile")
    assert read.status_code == 200, read.text
    revised = ctx.client.put(f"{BASE}/publications/{record['id']}", json=record["config"])
    assert revised.status_code == 403, revised.text
    assert len(ctx.transport.writes) == 1


def test_source_picker_discards_group_grants_in_service_mode(service_context):
    ctx = service_context
    url = BASE + "/sources?query=Governed%20service%20source"
    visible = ctx.client.get(url)
    assert visible.status_code == 200, visible.text
    assert any(item["ref"]["entity_id"] == ctx.asset_id for item in visible.json())
    role = ctx.db.query(AppRoleDb).filter_by(name=ROLE).one()
    permissions = json.loads(role.feature_permissions)
    permissions.pop("assets")
    role.feature_permissions = json.dumps(permissions)
    ctx.db.commit()
    hidden = ctx.client.get(url)
    assert hidden.status_code == 200, hidden.text
    assert hidden.json() == []
    assert ctx.user.groups == ["test_admins"]


@pytest.mark.parametrize(
    "domain",
    [
        "missing",
        None,
        "invalid",
        "domains/unapproved",
        "domains/00000000-0000-4000-8000-000000000002",
    ],
)
@pytest.mark.parametrize("action", ["reconcile", "adopt"])
def test_managed_read_rejects_remote_domain_move(service_context, domain, action):
    ctx = service_context
    change_policy(
        ctx,
        knowledge_allowed_domains=[DOMAIN, "domains/00000000-0000-4000-8000-000000000002"],
        knowledge_service_adoption=True,
    )
    record = create_confirm(ctx)
    queue(ctx, record)
    assert execute(ctx, record)["status"] == "succeeded"
    read_url = f"{BASE}/publications/{record['id']}/reconcile"
    assert ctx.client.post(read_url).status_code == 200
    audit = ctx.db.query(KnowledgePublicationEventDb).filter_by(
        publication_id=record["id"], action="managed_page_read"
    )
    before = audit.count()
    assert before == 1
    remote = next(iter(ctx.transport.pages.values()))
    if domain == "missing":
        remote.pop("domain")
    else:
        remote["domain"] = domain
    result = ctx.client.post(
        f"{BASE}/publications/{record['id']}/reconcile"
        if action == "reconcile"
        else f"{BASE}/publications/{record['id']}/resolve",
        **(
            {}
            if action == "reconcile"
            else {
                "json": {
                    "field": "description",
                    "action": "adopt",
                    "target_source": {"entity_type": "asset", "entity_id": ctx.asset_id},
                    "target_field": "description",
                }
            }
        ),
    )
    assert result.status_code == 403, result.text
    assert "Reviewed governed source text" not in result.text
    assert audit.count() == before
    assert len(ctx.transport.writes) == 1


@pytest.mark.parametrize("preserve_domain", [False, True])
def test_description_update_cannot_write_a_page_moved_outside_its_domain(
    service_context, preserve_domain
):
    ctx = service_context
    reviewed = reviewed_update(ctx, preserve_domain=preserve_domain)
    assert reviewed["plan"]["remote_update"]["patch"]["description"] == "Reviewed next version"
    assert ("domain" not in reviewed["plan"]["update_mask"]) == preserve_domain
    next(iter(ctx.transport.pages.values()))["domain"] = "domains/unapproved"
    result = execute(ctx, reviewed)
    assert result["status"] != "succeeded", result
    assert result["error_code"] == "update_revalidation_failed"
    assert result["checkpoint"]["update"]["outcome"] == "not_written"
    assert result["checkpoint"]["update"]["aborted"]["reason"] == "revalidation_failed"
    assert [item[0] for item in ctx.transport.writes] == ["POST"]


def test_domain_move_after_adoption_review_blocks_actual_source_write(service_context):
    ctx = service_context
    change_policy(ctx, knowledge_service_adoption=True)
    record = create_confirm(ctx)
    queue(ctx, record)
    assert execute(ctx, record)["status"] == "succeeded"
    remote = next(iter(ctx.transport.pages.values()))
    remote["description"] = "Reviewed external source definition"
    proposed = ctx.client.post(
        f"{BASE}/publications/{record['id']}/resolve",
        json={
            "field": "description",
            "action": "adopt",
            "target_source": {"entity_type": "asset", "entity_id": ctx.asset_id},
            "target_field": "description",
        },
    )
    assert proposed.status_code == 200, proposed.text
    reviewed = confirm(ctx, proposed.json())
    remote["domain"] = "domains/unapproved"
    refused = ctx.client.post(
        f"{BASE}/publications/{record['id']}/apply-adoption",
        json={"plan_hash": reviewed["plan"]["plan_hash"]},
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "managed_page_scope_changed"
    ctx.db.expire_all()
    assert ctx.db.get(AssetDb, UUID(ctx.asset_id)).description == "Reviewed governed source text"
    assert [item[0] for item in ctx.transport.writes] == ["POST"]
