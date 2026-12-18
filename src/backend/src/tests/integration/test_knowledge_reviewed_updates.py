"""Owned-baseline-only Page update review through actual HTTP and persistence."""

import copy
import json

import pytest

from src.common.knowledge_updates import (
    bind_reviewed_update,
    merge_owned_baseline,
    owned_baseline,
    update_review_evidence,
)
from src.db_models.knowledge_publications import KnowledgePublicationDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.integration.test_knowledge_workflow_acceptance import BASE, draft
from src.tests.integration.test_knowledge_workflow_acceptance import context as context
from src.tests.knowledge_service_fixtures import execute as service_execute
from src.tests.knowledge_service_fixtures import queue as service_queue


@pytest.fixture
def published(context):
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
    service_queue(ctx, confirmed.json())
    result = service_execute(ctx.service, confirmed.json())
    assert result["status"] == "succeeded", result
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    # A legacy full response may include unowned fields; review must filter them.
    row.baseline = {
        **row.baseline,
        "body": "PRIVATE UNMANAGED REMOTE TEXT",
        "unmanaged_secret": "SECRET",
    }
    ctx.db.commit()
    ctx.jobs.run_job.reset_mock()
    ctx.record = record
    ctx.row = row
    return ctx


def settings(ctx, enabled):
    row = ctx.db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one()
    config = json.loads(row.configuration)
    config["knowledge_allow_nonatomic_updates"] = enabled
    row.configuration = json.dumps(config)
    ctx.db.commit()


def changed_config(ctx, **rules):
    config = copy.deepcopy(ctx.record["config"])
    config["fields"]["description"] = {"value": "Reviewed replacement"}
    config["fields"].update(rules)
    return config


def preview(ctx, config):
    response = ctx.client.post(
        "/api/knowledge-publications/preview", params={"publication_id": ctx.row.id}, json=config
    )
    assert response.status_code == 200, response.text
    return response.json()


def revise(ctx, config):
    response = ctx.client.put(f"{BASE}/{ctx.row.id}", json=config)
    assert response.status_code == 200, response.text
    return response.json()


def confirm(ctx, record, ack=False):
    return ctx.client.post(
        f"{BASE}/{record['id']}/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
            "acknowledge_nonatomic_update": ack,
        },
    )


def test_actual_owned_baseline_diff_review_confirmation_and_queue(published):
    ctx = published
    settings(ctx, True)
    config = changed_config(ctx)
    plan = preview(ctx, config)
    update = plan["remote_update"]
    assert update["concurrency"] == "reviewed_nonatomic"
    assert update["baseline"]["description"] == "Reviewed source description"
    assert update["patch"]["description"] == "Reviewed replacement"
    assert {
        "field": "description",
        "before": "Reviewed source description",
        "after": "Reviewed replacement",
        "changed": True,
    } in update["diff"]
    assert "PRIVATE" not in json.dumps(plan)
    assert "SECRET" not in json.dumps(plan)
    saved = revise(ctx, config)
    assert saved["plan"] == plan
    refused = confirm(ctx, saved)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "nonatomic_acknowledgment_required"
    accepted = confirm(ctx, saved, True)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "confirmed"
    assert accepted.json()["checkpoint"]["update_review"] == update_review_evidence(
        ctx.owner.email, plan
    )
    queued = ctx.client.post(f"{BASE}/{ctx.row.id}/queue", json={"plan_hash": plan["plan_hash"]})
    assert queued.status_code == 200, queued.text
    assert queued.json()["run_id"] == "42"
    ctx.jobs.run_job.assert_called_once()


def test_default_false_and_destructive_and_obo_capabilities(published):
    ctx = published
    response = ctx.client.get("/api/knowledge-publications/capabilities")
    assert response.status_code == 200, response.text
    caps = response.json()
    assert caps["update_policy"] == {
        "enabled": False,
        "kind": "reviewed_nonatomic",
        "atomic": False,
        "requires_human_confirmation": True,
    }
    for operation in ("unpublish", "unlink", "delete", "adopt"):
        assert caps["operations"][operation]["available"] is False
    assert caps["user_remote_read"]["available"] is False
    saved = revise(ctx, changed_config(ctx))
    denied = confirm(ctx, saved, True)
    assert denied.status_code == 409, denied.text
    assert denied.json()["detail"]["code"] == "nonatomic_update_disabled"
    ctx.jobs.run_job.assert_not_called()


@pytest.mark.parametrize(
    "refusal", ["setting_revoked", "baseline_changed", "policy_changed", "review_tampered"]
)
def test_current_setting_baseline_and_policy_are_rechecked(published, refusal):
    ctx = published
    settings(ctx, True)
    record = revise(ctx, changed_config(ctx))
    assert confirm(ctx, record, True).status_code == 200
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, ctx.row.id)
    if refusal == "setting_revoked":
        settings(ctx, False)
    elif refusal == "baseline_changed":
        row.baseline = {**row.baseline, "description": "Different stored observation"}
        ctx.db.commit()
    elif refusal == "review_tampered":
        revision = repo.revision(ctx.db, row)
        revision.checkpoint = {**revision.checkpoint, "update_review": {}}
        ctx.db.commit()
    else:
        response = ctx.client.post(
            "/api/workflows",
            json={
                "name": "Review Page update",
                "is_active": True,
                "trigger": {"type": "before_update", "entity_types": ["knowledge_publication"]},
                "steps": [
                    {
                        "step_id": "approval",
                        "name": "Approve",
                        "step_type": "approval",
                        "config": {"approvers": ctx.role.id},
                    }
                ],
            },
        )
        assert response.status_code == 200, response.text
    result = ctx.client.post(
        f"{BASE}/{row.id}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert result.status_code == 409, result.text
    ctx.jobs.run_job.assert_not_called()


def test_unowned_field_is_blocked_without_disclosing_legacy_full_baseline(published):
    ctx = published
    config = changed_config(ctx, body={"value": "New body"})
    plan = preview(ctx, config)
    assert any(
        i["code"] == "update_field_not_owned" and i["field"] == "body" and i["blocking"]
        for i in plan["issues"]
    )
    assert "body" not in plan["remote_update"]["baseline"]
    assert "PRIVATE" not in json.dumps(plan)
    # Rebinding an invalid plan must remain deterministic too.
    assert bind_reviewed_update(ctx.db, ctx.row, plan) == plan


def test_same_config_succeeded_create_is_still_a_reviewed_update(published):
    ctx = published
    plan = preview(ctx, ctx.record["config"])
    assert plan["remote_update"]
    assert all(not d["changed"] for d in plan["remote_update"]["diff"])
    assert plan["plan_hash"] != ctx.record["plan"]["plan_hash"]


def test_original_create_partial_retry_skips_binding_but_changed_intent_blocks(published):
    ctx = published
    current = repo.revision(ctx.db, ctx.row)
    ctx.row.status = current.status = "partial"
    ctx.db.commit()
    original = copy.deepcopy(ctx.record["plan"])
    assert bind_reviewed_update(ctx.db, ctx.row, original) == original
    changed = copy.deepcopy(original)
    changed["config_hash"] = "different"
    result = bind_reviewed_update(ctx.db, ctx.row, changed)
    assert any(
        i["code"] == "owned_baseline_unavailable" and i["blocking"] for i in result["issues"]
    )
    assert "PRIVATE" not in json.dumps(result)


def test_owned_baseline_merge_preserves_prior_fields_and_filters_remote_response(published):
    ctx = published
    before = owned_baseline(ctx.db, ctx.row)
    assert "body" not in before
    after = merge_owned_baseline(
        before, {"description": "New", "body": "UNMANAGED", "unknown": "SECRET"}, ["description"]
    )
    assert after["display_name"] == before["display_name"]
    assert after["description"] == "New"
    assert "body" not in after and "unknown" not in after


def test_unpublish_cannot_be_smuggled_through_native_state_update(published):
    ctx = published
    revision = repo.revision(ctx.db, ctx.row)
    revision.plan = {**revision.plan, "update_mask": revision.plan["update_mask"] + ["state"]}
    ctx.row.baseline = {**ctx.row.baseline, "state": "PUBLISHED"}
    ctx.db.commit()
    result = preview(ctx, changed_config(ctx, state={"value": "DRAFT"}))
    assert any(i["code"] == "unpublish_not_authorized" and i["blocking"] for i in result["issues"])
    settings(ctx, True)
    saved = revise(ctx, changed_config(ctx, state={"value": "DRAFT"}))
    assert confirm(ctx, saved, True).status_code == 422
    ctx.jobs.run_job.assert_not_called()


def test_nullable_owned_baseline_is_preserved_but_absent_is_blocked(published):
    ctx = published
    ctx.row.baseline = {**ctx.row.baseline, "description": None}
    ctx.db.commit()
    result = preview(ctx, changed_config(ctx))
    assert "description" in result["remote_update"]["baseline"]
    assert result["remote_update"]["baseline"]["description"] is None
    assert not any(i["blocking"] for i in result["issues"])
    ctx.row.baseline = {k: v for k, v in ctx.row.baseline.items() if k != "description"}
    ctx.db.commit()
    absent = preview(ctx, changed_config(ctx))
    assert any(i["code"] == "owned_field_baseline_missing" for i in absent["issues"])


def test_optional_update_workflow_uses_real_update_action(published):
    from src.tests.integration.test_knowledge_workflow_acceptance import decide

    ctx = published
    settings(ctx, True)
    response = ctx.client.post(
        "/api/workflows",
        json={
            "name": "Optional reviewed update",
            "is_active": True,
            "trigger": {"type": "before_update", "entity_types": ["knowledge_publication"]},
            "steps": [
                {
                    "step_id": "review",
                    "name": "Review",
                    "step_type": "approval",
                    "config": {"approvers": ctx.role.id, "require_all": True},
                    "on_pass": "pass",
                },
                {"step_id": "pass", "name": "Approved", "step_type": "pass"},
            ],
        },
    )
    assert response.status_code == 200, response.text
    record = revise(ctx, changed_config(ctx))
    accepted = confirm(ctx, record, True)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "awaiting_approval"
    (execution_id,) = accepted.json()["workflow_execution_ids"]
    approved = decide(ctx, execution_id)
    assert approved.status_code == 200, approved.text
    queued = ctx.client.post(
        f"{BASE}/{ctx.row.id}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert queued.status_code == 200, queued.text


def test_preserve_title_and_draft_to_published_are_normal_reviewed_updates(published):
    ctx = published
    revision = repo.revision(ctx.db, ctx.row)
    revision.plan = {**revision.plan, "update_mask": revision.plan["update_mask"] + ["state"]}
    ctx.row.baseline = {**ctx.row.baseline, "state": "DRAFT"}
    ctx.db.commit()
    plan = preview(
        ctx, changed_config(ctx, display_name={"mode": "preserve"}, state={"value": "PUBLISHED"})
    )
    assert "display_name" not in plan["remote_update"]["update_mask"]
    assert plan["remote_update"]["patch"]["state"] == "PUBLISHED"
    assert not any(i["blocking"] for i in plan["issues"])


def test_manager_fallback_binds_revise_and_current_plan_identically(context):
    from src.controller.knowledge_publications_manager import KnowledgePublicationsManager
    from src.models.knowledge_publications import FieldRule, PublicationConfig, SourceSnapshot

    ctx = context
    config = PublicationConfig.model_validate(
        {
            "destination": {"account_id": "account", "domain": "domains/example"},
            "sources": [{"entity_type": "asset", "entity_id": str(ctx.asset.id)}],
            "fields": {"display_name": {"value": "Example"}, "description": {"value": "Before"}},
        }
    )
    sources = [SourceSnapshot(ref=config.sources[0], name="Source", version="1")]
    service = KnowledgePublicationsManager(ctx.db, ctx.owner.email)
    record = service.create(config, sources)
    row = service.get(record["id"])
    revision = repo.revision(ctx.db, row)
    row.remote_name = "pages/fallback"
    row.status = revision.status = "succeeded"
    row.baseline = copy.deepcopy(record["plan"]["page"])
    ctx.db.flush()
    config.fields["description"] = FieldRule(value="After")
    revised = service.revise(row.id, config, sources)
    assert revised["plan"]["remote_update"]["patch"]["description"] == "After"
    assert service._current_plan(row, sources).plan_hash == revised["plan"]["plan_hash"]
