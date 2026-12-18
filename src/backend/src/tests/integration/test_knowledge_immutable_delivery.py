"""Delivered revision artifacts retain immutable review while enforcing live guards.

Only the Page transport is doubled: requests, source authorization, policy,
confirmation subjects, execution checkpoints and artifacts use the real paths.
"""

from copy import deepcopy

import pytest
from sqlalchemy.orm import Session

from src.common import knowledge_execution as execution
from src.db_models.assets import AssetDb
from src.db_models.knowledge_publications import KnowledgePublicationDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.integration.test_knowledge_publications_acceptance import BASE, confirm, create
from src.tests.integration.test_knowledge_publications_acceptance import context as context


class PageTransport:
    def __init__(self):
        self.page = None
        self.creates = 0
        self.updates = 0

    def create_page(self, page, request_id, *, checkpoint):
        self.creates += 1
        self.page = {**deepcopy(page), "name": "pages/immutable-delivery", "unmanaged": "PRIVATE"}
        checkpoint(
            {"operation": "create_page", "name": self.page["name"], "page": deepcopy(self.page)}
        )
        return deepcopy(self.page)

    def get_page(self, name):
        assert name == self.page["name"]
        return deepcopy(self.page)

    def update_page(self, name, patch, mask, baseline, *, allow_nonatomic, checkpoint):
        assert allow_nonatomic is True
        assert all(key in self.page and self.page[key] == baseline[key] for key in mask)
        self.updates += 1
        checkpoint(
            {
                "operation": "update_page_intent",
                "name": name,
                "patch": deepcopy(patch),
                "update_mask": list(mask),
                "baseline": deepcopy(baseline),
            }
        )
        self.page.update(deepcopy(patch))
        checkpoint({"operation": "update_page_ack", "name": name, "page": deepcopy(self.page)})
        checkpoint({"operation": "update_page_observed", "name": name, "page": deepcopy(self.page)})
        return deepcopy(self.page)


def execute(ctx, record):
    with Session(bind=ctx.db.get_bind(), join_transaction_mode="create_savepoint") as job_db:
        result = execution.execute_queued(job_db, record["id"], ctx.transport)
    assert result["status"] in ("succeeded", "awaiting_ack"), result
    return result


def queue(ctx, record):
    response = ctx.client.post(
        f"{BASE}/publications/{record['id']}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert response.status_code == 200, response.text
    return response.json()


def get_manifest(ctx, record):
    return ctx.client.get(
        f"{BASE}/publications/{record['id']}/manifest",
        params={"plan_hash": record["plan"]["plan_hash"]},
    )


def acknowledge(ctx, record, delivered):
    return ctx.client.post(
        f"{BASE}/publications/{record['id']}/acknowledge",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "notification_id": delivered["checkpoint"]["modes"]["manual"]["notification_id"],
        },
    )


@pytest.fixture(params=["create", "update"])
def delivered(context, monkeypatch, request):
    ctx = context
    remote = PageTransport()
    monkeypatch.setattr(execution, "KnowledgeRemote", lambda client: remote)
    if request.param == "create":
        record = confirm(ctx, create(ctx, ["direct", "indirect", "manual"]))
    else:
        seed = confirm(ctx, create(ctx, ["direct"]))
        queue(ctx, seed)
        execute(ctx, seed)
        ctx.db.expire_all()
        settings = (
            ctx.db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one()
        )
        import json

        saved = json.loads(settings.configuration)
        saved["knowledge_allow_nonatomic_updates"] = True
        settings.configuration = json.dumps(saved)
        ctx.db.commit()
        config = deepcopy(seed["config"])
        config["delivery_modes"] = ["direct", "indirect", "manual"]
        config["fields"]["description"] = {"value": "Reviewed updated delivery"}
        revised = ctx.client.put(f"{BASE}/publications/{seed['id']}", json=config)
        assert revised.status_code == 200, revised.text
        record = revised.json()
        confirmation = ctx.client.post(
            f"{BASE}/publications/{record['id']}/confirm",
            json={
                "plan_hash": record["plan"]["plan_hash"],
                "acknowledge_audience": True,
                "reviewed_llm": True,
                "acknowledge_nonatomic_update": True,
            },
        )
        assert confirmation.status_code == 200, confirmation.text
        record = confirmation.json()
    immutable = deepcopy(record["plan"])
    queue(ctx, record)
    result = execute(ctx, record)
    assert result["status"] == "awaiting_ack", result
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    assert row.baseline["description"] == record["plan"]["page"]["description"]
    assert repo.revision(ctx.db, row).plan == immutable
    return ctx, record, result, remote, request.param


def test_actual_delivered_create_and_update_keep_manifest_and_ack_readable(delivered):
    ctx, record, result, remote, kind = delivered
    artifact = get_manifest(ctx, record)
    assert artifact.status_code == 200, artifact.text
    assert artifact.json()["sha256"] == result["checkpoint"]["manifest"]["sha256"]
    assert "PRIVATE" not in artifact.json()["content"]
    approved = acknowledge(ctx, record, result)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "acknowledged"
    # Receipt and manifest remain bound after acknowledgement changes row state.
    again = get_manifest(ctx, record)
    assert again.status_code == 200, again.text
    assert again.json() == artifact.json()
    retry = acknowledge(ctx, record, result)
    assert retry.status_code == 200, retry.text
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    assert repo.revision(ctx.db, row).plan == record["plan"]
    assert remote.creates == 1
    assert remote.updates == (1 if kind == "update" else 0)


@pytest.mark.parametrize("change", ["source", "authorization", "policy", "target_identity"])
def test_completed_revision_artifacts_still_require_fresh_authority_and_sources(delivered, change):
    ctx, record, result, remote, kind = delivered
    if change == "source":
        asset = ctx.db.get(AssetDb, ctx.asset_id)
        asset.description = "Fresh source edit after delivery"
        ctx.db.commit()
    elif change == "authorization":
        principal = ctx.transport.users.get.return_value
        principal.groups = []
    elif change == "policy":
        trigger = "before_update" if kind == "update" else "before_create"
        response = ctx.client.post(
            "/api/workflows",
            json={
                "name": "New artifact policy",
                "is_active": True,
                "trigger": {"type": trigger, "entity_types": ["knowledge_publication"]},
                "steps": [{"step_id": "ok", "name": "Pass", "step_type": "pass"}],
            },
        )
        assert response.status_code == 200, response.text
    else:
        ctx.db.expire_all()
        row = ctx.db.get(KnowledgePublicationDb, record["id"])
        row.remote_name = "pages/different-resource"
        ctx.db.commit()
    artifact = get_manifest(ctx, record)
    assert artifact.status_code in (403, 409), artifact.text
    refused = acknowledge(ctx, record, result)
    assert refused.status_code in (403, 409), refused.text
    ctx.db.expire_all()
    row = ctx.db.get(KnowledgePublicationDb, record["id"])
    revision = repo.revision(ctx.db, row)
    assert revision.plan == record["plan"]
    assert revision.checkpoint["modes"]["manual"]["status"] == "awaiting_ack"
    assert remote.creates == 1
    assert remote.updates == (1 if kind == "update" else 0)


def test_planning_a_new_revision_after_delivery_still_binds_a_new_update(delivered):
    ctx, record, result, remote, kind = delivered
    config = deepcopy(record["config"])
    response = ctx.client.post(
        f"{BASE}/preview", params={"publication_id": record["id"]}, json=config
    )
    assert response.status_code == 200, response.text
    planned = response.json()
    assert "remote_update" in planned
    assert planned["plan_hash"] != record["plan"]["plan_hash"]
    if kind == "update":
        assert planned["remote_update"]["baseline"]["description"] == "Reviewed updated delivery"
        assert (
            record["plan"]["remote_update"]["baseline"]["description"] == "Original governed text"
        )
