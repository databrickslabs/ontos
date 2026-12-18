from unittest.mock import Mock

import pytest

from src.controller.knowledge_publications_manager import (
    KnowledgePublicationsManager,
    PublicationError,
)
from src.models.knowledge_publications import (
    Destination,
    FieldRule,
    PublicationConfig,
    PublicationConfirm,
    SourceRef,
    SourceSnapshot,
)


@pytest.fixture
def inputs():
    ref = SourceRef(entity_type="asset", entity_id="59fb2569-33fd-4707-97aa-ce0486e809e8")
    config = PublicationConfig(
        destination=Destination(account_id="account", domain="domains/general"),
        sources=[ref],
        fields={"display_name": FieldRule(source=ref.key + ".name")},
    )
    sources = [
        SourceSnapshot(
            ref=ref,
            name="Governance validation",
            version="1",
            attributes={"name": "Governance validation"},
        )
    ]
    return config, sources


@pytest.fixture
def service(db_session):
    policy = Mock()
    policy.fingerprint.return_value = "policy-v1"
    policy.request.return_value = []
    return KnowledgePublicationsManager(db_session, "author@example.org", policy=policy)


def confirmation(record):
    return PublicationConfirm(
        plan_hash=record["plan"]["plan_hash"], acknowledge_audience=True, reviewed_llm=True
    )


def test_default_confirmation_and_queue_never_requires_workflow(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    assert draft["status"] == "draft"
    confirmed = service.confirm(draft["id"], confirmation(draft), sources)
    assert confirmed["status"] == "confirmed"
    queued = service.queue(draft["id"], draft["plan"]["plan_hash"], sources)
    assert queued["status"] == "queued"
    assert service.queue(draft["id"], draft["plan"]["plan_hash"], sources) == queued


def test_queue_refuses_unconfirmed_revision(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    with pytest.raises(PublicationError, match="Confirm"):
        service.queue(draft["id"], draft["plan"]["plan_hash"], sources)


def test_another_actor_cannot_read_private_unpublished_plan(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    other = KnowledgePublicationsManager(service.db, "other@example.org", policy=service.policy)
    with pytest.raises(PublicationError) as exc:
        other.get(draft["id"])
    assert exc.value.status == 404


def test_changed_source_refuses_confirmation(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    sources[0].version = "2"
    with pytest.raises(PublicationError, match="Sources changed"):
        service.confirm(draft["id"], confirmation(draft), sources)


def test_changed_source_refuses_queued_work(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    service.confirm(draft["id"], confirmation(draft), sources)
    sources[0].version = "2"
    with pytest.raises(PublicationError, match="Sources changed"):
        service.queue(draft["id"], draft["plan"]["plan_hash"], sources)


def test_changed_confirmation_hash_refused(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    payload = confirmation(draft).model_copy(update={"plan_hash": "a" * 64})
    with pytest.raises(PublicationError, match="Preview changed"):
        service.confirm(draft["id"], payload, sources)


def test_configured_workflow_is_distinct_from_confirmation(service, inputs):
    config, sources = inputs
    service.policy.request.return_value = ["execution-1"]
    draft = service.create(config, sources)
    confirmed = service.confirm(draft["id"], confirmation(draft), sources)
    assert confirmed["status"] == "awaiting_approval"
    service.policy.ensure_approved.side_effect = ValueError("waiting for approval")
    with pytest.raises(ValueError, match="waiting for approval"):
        service.queue(draft["id"], draft["plan"]["plan_hash"], sources)
    assert service.read(service.get(draft["id"]))["status"] == "awaiting_approval"
    service.policy.ensure_approved.side_effect = None
    assert service.queue(draft["id"], draft["plan"]["plan_hash"], sources)["status"] == "queued"


def test_policy_change_invalidates_confirmation(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    service.confirm(draft["id"], confirmation(draft), sources)
    service.policy.fingerprint.return_value = "policy-v2"
    with pytest.raises(PublicationError, match="policy changed"):
        service.queue(draft["id"], draft["plan"]["plan_hash"], sources)


@pytest.mark.parametrize("action", ["keep_external", "restore"])
def test_resolution_recomposes_fresh_immutable_revision(service, inputs, action):
    config, sources = inputs
    draft = service.create(config, sources)
    changed = service.resolve(
        draft["id"], "display_name", action, {"display_name": "Reviewed external"}, sources
    )
    assert changed["revision"] == 2
    assert changed["status"] == "draft"
    assert changed["plan"]["page"]["display_name"] == (
        "Governance validation" if action == "restore" else "Reviewed external"
    )
    assert service.confirm(draft["id"], confirmation(changed), sources)["status"] == "confirmed"


def test_resolution_does_not_mutate_source_entities(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    service.resolve(
        draft["id"], "display_name", "keep_external", {"display_name": "Override"}, sources
    )
    assert sources[0].attributes["name"] == "Governance validation"


def test_republish_revision_preserves_remote_identity_and_requires_new_confirmation(
    service, inputs, monkeypatch
):
    config, sources = inputs
    from src.repositories.knowledge_publications_repository import (
        knowledge_publications_repo as repo,
    )

    config.fields["description"] = FieldRule(value="Original reviewed description")
    draft = service.create(config, sources)
    row = service.get(draft["id"])
    service.confirm(row.id, confirmation(draft), sources)
    revision = repo.revision(service.db, row)
    row.remote_name = "pages/5ca3b216-1b1e-42be-94a4-7f8ed77a2073"
    row.status = revision.status = "succeeded"
    row.baseline = draft["plan"]["page"]
    service.db.flush()
    monkeypatch.setattr(
        "src.controller.knowledge_publications_manager.reviewed_updates_enabled", lambda db: True
    )
    config.fields["description"] = FieldRule(value="Reviewed revision")
    revised = service.revise(row.id, config, sources)
    assert revised["id"] == draft["id"]
    assert revised["remote_name"] == row.remote_name
    assert revised["revision"] == 2
    assert revised["status"] == "draft"
    with pytest.raises(PublicationError, match="Confirm"):
        service.queue(row.id, draft["plan"]["plan_hash"], sources)


def test_republish_cannot_move_existing_page_to_another_account(service, inputs):
    config, sources = inputs
    draft = service.create(config, sources)
    config.destination.account_id = "other-account"
    with pytest.raises(PublicationError, match="another account"):
        service.revise(draft["id"], config, sources)
