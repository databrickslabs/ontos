"""Reviewed Page update execution, with mocked remote transport."""

# ruff: noqa: F811 - pytest discovers the imported execution context fixture.

from datetime import datetime, timezone

import pytest

from src.common.knowledge_composer import compose
from src.tests.unit.test_knowledge_execution import (
    ACTOR,
    PAGE,
    Event,
    Revision,
    context,  # noqa: F401 - pytest fixture registration
    run,
)


def prepare_reviewed_update(c):
    from src.common.knowledge_updates import bind_reviewed_update, update_review_evidence

    c.row.remote_name = PAGE
    c.row.baseline = dict(c.rev.plan["page"], unowned_server_value="preserve externally")
    c.rev.status = "succeeded"
    c.db.flush()
    config = c.config.model_copy(deep=True)
    config.fields["description"] = config.fields["description"].model_copy(
        update={"value": "New reviewed description"}
    )
    c.row.current_revision = 2
    c.row.status = "queued"
    revision = Revision(
        publication_id=c.row.id,
        revision=2,
        status="queued",
        config=config.model_dump(mode="json"),
        plan={},
        plan_hash="pending",
        confirmed_by=ACTOR,
        confirmed_at=datetime.now(timezone.utc),  # noqa: UP017 - mirror Python 3.10 job clock
        policy_fingerprint="current",
    )
    c.db.add(revision)
    c.db.flush()
    plan = bind_reviewed_update(c.db, c.row, compose(config, c.snapshots))
    assert not any(issue["blocking"] for issue in plan["issues"])
    revision.plan = plan
    revision.plan_hash = revision.confirmed_hash = plan["plan_hash"]
    revision.checkpoint = {"update_review": update_review_evidence(ACTOR, plan)}
    c.rev = revision
    c.settings.KNOWLEDGE_ALLOW_NONATOMIC_UPDATES = True
    c.db.commit()
    return plan["remote_update"]


def successful_update(c, update):
    def apply(name, patch, mask, baseline, *, allow_nonatomic, checkpoint, before_write):
        before_write()
        assert allow_nonatomic is True
        assert baseline == dict(update["baseline"], name=PAGE)
        checkpoint(
            {
                "operation": "update_page_intent",
                "name": name,
                "patch": patch,
                "update_mask": mask,
                "baseline": baseline,
            }
        )
        page = dict(c.rev.plan["page"], name=name)
        checkpoint({"operation": "update_page_ack", "name": name, "page": page})
        checkpoint({"operation": "update_page_observed", "name": name, "page": page})
        return page

    c.remote.update_page.side_effect = apply


def test_reviewed_update_persists_exact_intent_and_owned_baseline(context):
    c = context
    update = prepare_reviewed_update(c)
    successful_update(c, update)
    result = run(c)
    assert result["status"] == "succeeded"
    assert c.rev.checkpoint["update"]["outcome"] == "observed"
    assert c.row.baseline["description"] == "New reviewed description"
    assert "unowned_server_value" not in c.row.baseline
    c.remote.create_page.assert_not_called()
    assert c.remote.update_page.call_count == 1


@pytest.mark.parametrize("refusal", ["policy_disabled", "missing_ack", "wrong_ack"])
def test_update_review_and_policy_guards_precede_patch(context, refusal):
    c = context
    prepare_reviewed_update(c)
    if refusal == "policy_disabled":
        c.settings.KNOWLEDGE_ALLOW_NONATOMIC_UPDATES = False
    elif refusal == "missing_ack":
        c.rev.checkpoint = {}
    else:
        c.rev.checkpoint = {"update_review": {"actor": "someone-else"}}
    c.db.commit()
    assert run(c)["status"] == "failed"
    c.remote.update_page.assert_not_called()


def test_final_drift_abort_remains_known_not_written_and_never_replays(context):
    from src.common.knowledge_remote import KnowledgeDriftError

    c = context
    prepare_reviewed_update(c)

    def abort(name, patch, mask, baseline, **kwargs):
        kwargs["before_write"]()
        checkpoint = kwargs["checkpoint"]
        checkpoint(
            {
                "operation": "update_page_intent",
                "name": name,
                "patch": patch,
                "update_mask": mask,
                "baseline": baseline,
            }
        )
        checkpoint({"operation": "update_page_aborted", "remote_name": name, "reason": "drift"})
        raise KnowledgeDriftError("drift")

    c.remote.update_page.side_effect = abort
    assert run(c)["status"] == "failed"
    assert c.rev.checkpoint["update"]["outcome"] == "not_written"
    assert run(c)["status"] == "failed"
    assert c.rev.error_code == "update_review_required"
    assert c.remote.update_page.call_count == 1
    assert c.db.query(Event).filter_by(action="execution_failed").count() == 2


def test_update_unknown_intent_never_replays_patch(context):
    from src.common.knowledge_remote import KnowledgeUpdateOutcomeUnknown

    c = context
    prepare_reviewed_update(c)

    def unknown(name, patch, mask, baseline, **kwargs):
        kwargs["before_write"]()
        kwargs["checkpoint"](
            {
                "operation": "update_page_intent",
                "name": name,
                "patch": patch,
                "update_mask": mask,
                "baseline": baseline,
            }
        )
        raise KnowledgeUpdateOutcomeUnknown("transport")

    c.remote.update_page.side_effect = unknown
    assert run(c)["status"] == "partial"
    assert run(c)["error_code"] == "update_outcome_unknown"
    assert c.remote.update_page.call_count == 1


def test_update_acknowledged_readback_retry_uses_get_only(context):
    from src.common.knowledge_remote import KnowledgeObservationError

    c = context
    prepare_reviewed_update(c)

    def acknowledged(name, patch, mask, baseline, **kwargs):
        kwargs["before_write"]()
        checkpoint = kwargs["checkpoint"]
        checkpoint(
            {
                "operation": "update_page_intent",
                "name": name,
                "patch": patch,
                "update_mask": mask,
                "baseline": baseline,
            }
        )
        checkpoint(
            {
                "operation": "update_page_ack",
                "name": name,
                "page": dict(c.rev.plan["page"], name=name),
            }
        )
        raise KnowledgeObservationError("readback")

    c.remote.update_page.side_effect = acknowledged
    assert run(c)["status"] == "partial"
    c.remote.get_page.return_value = dict(c.rev.plan["page"], name=PAGE)
    assert run(c)["status"] == "succeeded"
    assert c.remote.update_page.call_count == 1
    c.remote.get_page.assert_called_once_with(PAGE)
