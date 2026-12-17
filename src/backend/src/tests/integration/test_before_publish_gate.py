"""The blocking ``before_publish`` gate (#996).

A gate passes when the entity's current version has a succeeded run of it.
Otherwise it starts one (or reuses the one still waiting) and blocks the
publication with its reasons. Every path that takes an entity from unpublished
to published runs the gates before it writes.
"""
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.workflow_executor import WorkflowExecutor
from src.common.workflow_triggers import (
    PublishBlockedError, PublishGateEvaluationError, run_publish_gates,
)
from src.controller.workflows_manager import WorkflowsManager
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb
from src.db_models.process_workflows import WorkflowExecutionDb
from src.models.process_workflows import (
    EntityType, ExecutionStatus, ProcessWorkflowCreate, ScopeType, StepType, TriggerType,
    WorkflowScope, WorkflowStepCreate, WorkflowTrigger,
)

PUBLISHER = "publisher@example.com"
APPROVER = "cro@example.com"


def _drop_publish_gates(db):
    from src.db_models.process_workflows import ProcessWorkflowDb

    for row in db.query(ProcessWorkflowDb).all():
        if '"before_publish"' in (row.trigger_config or ''):
            db.delete(row)
    db.commit()


@pytest.fixture(autouse=True)
def no_leftover_gates(db_session):
    """The tests commit their gates: none may stay active for another test."""
    _drop_publish_gates(db_session)
    yield
    db_session.rollback()
    _drop_publish_gates(db_session)


def _gate(db, *, steps=None, entity_types=None, scope=None, on_error=None, name=None):
    trigger = {"type": TriggerType.BEFORE_PUBLISH,
               "entity_types": entity_types or [EntityType.DATA_PRODUCT]}
    if on_error:
        trigger["on_error"] = on_error
    workflow = WorkflowsManager(db).create_workflow(ProcessWorkflowCreate(
        name=name or f"Pre-publish {uuid.uuid4().hex[:6]}",
        trigger=WorkflowTrigger(**trigger),
        scope=scope or WorkflowScope(type=ScopeType.ALL),
        steps=steps or [WorkflowStepCreate(
            step_id="sign_off", name="CRO sign-off", step_type=StepType.APPROVAL,
            config={"approvers": APPROVER},
        )],
    ))
    db.commit()
    return workflow


def _product(db, *, version="1.0.0", status="active", project_id=None):
    row = DataProductDb(
        id=str(uuid.uuid4()), name=f"risk-{uuid.uuid4().hex[:6]}", version=version,
        status=status, api_version="v1.0.0", kind="DataProduct", publication_scope="none",
        project_id=project_id,
    )
    db.add(row)
    db.commit()
    return row


def _contract(db, *, status="active"):
    row = DataContractDb(
        id=str(uuid.uuid4()), name=f"c-{uuid.uuid4().hex[:6]}", version="1.0.0",
        status=status, publication_scope="none",
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def products(db_session):
    from src.controller.data_products_manager import DataProductsManager

    manager = DataProductsManager(db=db_session, ws_client=MagicMock(),
                                  notifications_manager=MagicMock(), tags_manager=MagicMock())
    # No output ports in these products: nothing to check there
    manager._validate_output_port_contracts = lambda *a, **k: None
    return manager


def _runs(db, workflow_id):
    return (db.query(WorkflowExecutionDb).filter(WorkflowExecutionDb.workflow_id == workflow_id)
            .order_by(WorkflowExecutionDb.started_at).all())


def _decide(db, execution_id, approved):
    WorkflowExecutor(db).resume_workflow(execution_id, approved, user_email=APPROVER)
    db.commit()


def _publish(products, db, product):
    return products.set_publication_scope(product.id, "organization", PUBLISHER, db=db)


def test_publishing_waits_for_the_gate_approval_then_passes(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)

    with pytest.raises(PublishBlockedError) as blocked:
        _publish(products, db_session, product)

    assert blocked.value.code == "publish_blocked"
    (reason,) = blocked.value.params["reasons"]
    assert reason["workflow"] == gate.name and reason["code"] == "waiting_for_approval"
    db_session.refresh(product)
    assert product.publication_scope == "none" and product.published_at is None
    (run,) = _runs(db_session, gate.id)
    assert run.status == ExecutionStatus.PAUSED.value
    context = json.loads(run.trigger_context)
    assert context["trigger_type"] == "before_publish" and context["entity_version"] == "1.0.0"

    # Trying again while the approval is open reuses that run
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    assert len(_runs(db_session, gate.id)) == 1

    _decide(db_session, run.id, True)
    published = _publish(products, db_session, product)

    assert published.publication_scope == "organization"
    assert published.published_by == PUBLISHER
    assert len(_runs(db_session, gate.id)) == 1


def test_an_approval_covers_one_version_only(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    _decide(db_session, _runs(db_session, gate.id)[0].id, True)
    _publish(products, db_session, product)
    products.set_publication_scope(product.id, "none", PUBLISHER, db=db_session)

    # Unpublished, then a new version: it needs its own approval
    product.version = "2.0.0"
    db_session.commit()
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)

    runs = _runs(db_session, gate.id)
    assert [json.loads(r.trigger_context)["entity_version"] for r in runs] == ["1.0.0", "2.0.0"]
    assert runs[1].status == ExecutionStatus.PAUSED.value


def test_a_rejected_approval_blocks_and_the_next_try_asks_again(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    _decide(db_session, _runs(db_session, gate.id)[0].id, False)

    with pytest.raises(PublishBlockedError) as blocked:
        _publish(products, db_session, product)

    runs = _runs(db_session, gate.id)
    assert [r.status for r in runs] == [ExecutionStatus.FAILED.value, ExecutionStatus.PAUSED.value]
    assert blocked.value.params["reasons"][0]["code"] == "waiting_for_approval"


def test_a_gate_without_approval_passes_or_blocks_at_once(db_session, products):
    passing = _gate(db_session, steps=[WorkflowStepCreate(
        step_id="ok", name="Always passes", step_type=StepType.PASS)])
    product = _product(db_session)
    assert _publish(products, db_session, product).publication_scope == "organization"
    (run,) = _runs(db_session, passing.id)
    assert run.status == ExecutionStatus.SUCCEEDED.value

    _gate(db_session, name="PHI check", steps=[WorkflowStepCreate(
        step_id="no", name="PHI not de-identified", step_type=StepType.FAIL,
        config={"message": "PHI is not de-identified"})])
    other = _product(db_session)
    with pytest.raises(PublishBlockedError) as blocked:
        _publish(products, db_session, other)
    assert "PHI check" in str(blocked.value)
    db_session.refresh(other)
    assert other.publication_scope == "none"


def test_no_gate_no_change(db_session, products):
    product = _product(db_session)
    assert _publish(products, db_session, product).publication_scope == "organization"


def test_a_scope_change_of_a_published_entity_runs_no_gate(db_session, products):
    product = _product(db_session)
    _publish(products, db_session, product)
    gate = _gate(db_session)

    changed = products.set_publication_scope(product.id, "domain", PUBLISHER, db=db_session)

    assert changed.publication_scope == "domain"
    assert _runs(db_session, gate.id) == []


def test_an_inactive_gate_or_another_entity_type_does_not_apply(db_session, products):
    contract_gate = _gate(db_session, entity_types=[EntityType.DATA_CONTRACT])
    inactive = _gate(db_session)
    WorkflowsManager(db_session).toggle_active(inactive.id, False)
    db_session.commit()

    product = _product(db_session)
    assert _publish(products, db_session, product).publication_scope == "organization"
    assert _runs(db_session, contract_gate.id) == [] and _runs(db_session, inactive.id) == []


def test_a_domain_gate_applies_to_the_products_of_its_domains_only(db_session, products):
    from src.db_models.domain_associations import EntityDomainAssociationDb

    domain_id = str(uuid.uuid4())
    gate = _gate(db_session, scope=WorkflowScope(type=ScopeType.DOMAIN, ids=[domain_id]))
    outside = _product(db_session)
    assert _publish(products, db_session, outside).publication_scope == "organization"

    inside = _product(db_session)
    db_session.add(EntityDomainAssociationDb(
        id=uuid.uuid4(), entity_type="data_product", entity_id=inside.id,
        domain_id=domain_id, is_primary=False,
    ))
    db_session.commit()
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, inside)
    assert len(_runs(db_session, gate.id)) == 1


def test_a_domain_gate_applies_to_the_products_of_its_child_domains(db_session, products):
    # A domain scope covers its subtree, as for every other workflow (#1118)
    from src.db_models.data_domains import DataDomain
    from src.db_models.domain_associations import EntityDomainAssociationDb

    parent = DataDomain(id=str(uuid.uuid4()), name=f"parent-{uuid.uuid4().hex[:6]}", created_by="u")
    child = DataDomain(
        id=str(uuid.uuid4()), name=f"child-{uuid.uuid4().hex[:6]}", parent_id=parent.id, created_by="u",
    )
    db_session.add_all([parent, child])
    db_session.flush()
    gate = _gate(db_session, scope=WorkflowScope(type=ScopeType.DOMAIN, ids=[parent.id]))

    inside = _product(db_session)
    db_session.add(EntityDomainAssociationDb(
        id=uuid.uuid4(), entity_type="data_product", entity_id=inside.id,
        domain_id=child.id, is_primary=True,
    ))
    db_session.commit()
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, inside)
    assert len(_runs(db_session, gate.id)) == 1


def test_a_project_gate_applies_to_the_products_of_its_projects_only(db_session, products):
    gate = _gate(db_session, scope=WorkflowScope(type=ScopeType.PROJECT, ids=["proj-1"]))
    assert _publish(products, db_session, _product(db_session, project_id="proj-2"))
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, _product(db_session, project_id="proj-1"))
    assert len(_runs(db_session, gate.id)) == 1


@pytest.mark.parametrize("on_error, refused", [("fail_closed", True), ("fail_open", False)])
def test_a_gate_that_raises_follows_its_on_error(db_session, products, monkeypatch, on_error, refused):
    _gate(db_session, on_error=on_error, name="Broken gate")

    def boom(self, **kwargs):
        raise RuntimeError("gate engine down")

    monkeypatch.setattr(WorkflowExecutor, "execute_workflow", boom)
    product = _product(db_session)
    if refused:
        with pytest.raises(PublishGateEvaluationError) as error:
            _publish(products, db_session, product)
        assert error.value.code == "publish_gate_error"
        assert error.value.params == {"workflows": ["Broken gate"]}
    else:
        assert _publish(products, db_session, product).publication_scope == "organization"


def test_publish_product_runs_the_gates_before_the_product_goes_active(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session, status="approved")

    with pytest.raises(PublishBlockedError):
        products.publish_product(product.id, PUBLISHER)

    db_session.refresh(product)
    assert product.status == "approved" and product.publication_scope == "none"
    _decide(db_session, _runs(db_session, gate.id)[0].id, True)
    assert products.publish_product(product.id, PUBLISHER).status == "active"
    db_session.refresh(product)
    assert product.publication_scope == "organization"


def test_contract_publication_runs_the_contract_gates(db_session):
    from src.controller.data_contracts_manager import DataContractsManager

    gate = _gate(db_session, entity_types=[EntityType.DATA_CONTRACT])
    contract = _contract(db_session)
    manager = DataContractsManager.__new__(DataContractsManager)

    with pytest.raises(PublishBlockedError):
        manager.set_publication_scope(db_session, contract.id, "organization", PUBLISHER)
    db_session.refresh(contract)
    assert contract.publication_scope == "none"

    _decide(db_session, _runs(db_session, gate.id)[0].id, True)
    published = manager.set_publication_scope(db_session, contract.id, "organization", PUBLISHER)
    assert published.publication_scope == "organization"


def test_a_workflow_publish_step_waits_for_the_gates(db_session):
    """A Publication Request Review approved by its reviewer still waits for the gates."""
    gate = _gate(db_session)
    product = _product(db_session)
    from src.common.workflow_executor import EntityActionStepHandler

    handler = EntityActionStepHandler(db_session, {"action": "publish"})
    context = SimpleNamespace(user_email=PUBLISHER, entity_name=product.name)

    refusal = handler._publish_gates_refusal("data_product", product.id, product, context)

    assert refusal is not None and refusal.passed is False
    assert refusal.data["error_code"] == "publish_blocked"
    assert refusal.data["error_params"]["reasons"][0]["code"] == "waiting_for_approval"
    _decide(db_session, _runs(db_session, gate.id)[0].id, True)
    assert handler._publish_gates_refusal("data_product", product.id, product, context) is None


def test_run_publish_gates_without_gates_returns(db_session):
    product = _product(db_session)
    run_publish_gates(db_session, entity_type=EntityType.DATA_PRODUCT, entity_id=product.id,
                      entity_version=product.version)


# --- Review follow-ups ------------------------------------------------------------

def test_a_stale_running_run_is_not_reused(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (run,) = _runs(db_session, gate.id)
    run.status = ExecutionStatus.RUNNING.value  # e.g. the process stopped mid-run
    run.started_at = run.started_at - timedelta(hours=1)
    db_session.commit()

    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)

    stale, new = _runs(db_session, gate.id)
    assert (stale.id, stale.status) == (run.id, ExecutionStatus.FAILED.value)
    assert new.status == ExecutionStatus.PAUSED.value


def test_a_running_run_in_progress_is_reused_not_started_again(db_session, products):
    """A run younger than the stale limit is another publication's, still running."""
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (run,) = _runs(db_session, gate.id)
    run.status = ExecutionStatus.RUNNING.value
    db_session.commit()

    with pytest.raises(PublishBlockedError) as blocked:
        _publish(products, db_session, product)

    assert [r.id for r in _runs(db_session, gate.id)] == [run.id]
    (reason,) = blocked.value.params["reasons"]
    assert reason["code"] == "execution_status" and reason["params"] == {"status": "running"}


def test_a_succeeded_run_wins_over_a_newer_failed_or_paused_one(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    _decide(db_session, _runs(db_session, gate.id)[0].id, True)
    # Same version: a newer paused run (read for reuse) and a failed one (not read)
    # don't hide the approval
    (approved,) = _runs(db_session, gate.id)
    db_session.add(WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=gate.id, trigger_context=approved.trigger_context,
        status=ExecutionStatus.PAUSED.value, started_at=approved.started_at + timedelta(minutes=5),
    ))
    db_session.add(WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=gate.id, trigger_context=approved.trigger_context,
        status=ExecutionStatus.FAILED.value, started_at=approved.started_at,
    ))
    db_session.commit()

    assert _publish(products, db_session, product).publication_scope == "organization"


def test_the_fail_closed_fallback_counts_only_gates_whose_scope_covers_the_entity(
    db_session, products, monkeypatch,
):
    _gate(db_session, on_error="fail_closed", name="Other project gate",
          scope=WorkflowScope(type=ScopeType.PROJECT, ids=["proj-other"]))
    _gate(db_session, on_error="fail_closed", name="This project gate",
          scope=WorkflowScope(type=ScopeType.PROJECT, ids=["proj-1"]))

    def listing_fails(self, **kwargs):
        raise RuntimeError("workflows table unreadable")

    monkeypatch.setattr(WorkflowsManager, "get_workflows_for_trigger", listing_fails)
    with pytest.raises(PublishGateEvaluationError) as error:
        _publish(products, db_session, _product(db_session, project_id="proj-1"))
    assert error.value.params == {"workflows": ["This project gate"]}

    # Outside both projects no fail_closed gate counts: the publication proceeds
    assert _publish(products, db_session, _product(db_session, project_id="proj-2"))


def test_a_value_error_while_listing_the_gates_follows_fail_open(db_session, products, monkeypatch):
    _gate(db_session)  # fail_open

    def bad_config(self, **kwargs):
        raise ValueError("bad trigger config")

    monkeypatch.setattr(WorkflowsManager, "get_workflows_for_trigger", bad_config)
    assert _publish(products, db_session, _product(db_session)).publication_scope == "organization"


def test_a_gate_may_not_publish(db_session):
    from src.models.process_workflows import ProcessWorkflowCreate as Create

    manager = WorkflowsManager(db_session)
    workflow = Create(
        name="Self-publishing gate",
        trigger=WorkflowTrigger(type=TriggerType.BEFORE_PUBLISH, entity_types=[EntityType.DATA_PRODUCT]),
        steps=[WorkflowStepCreate(step_id="pub", name="Publish", step_type=StepType.ENTITY_ACTION,
                                  config={"action": "publish"})],
    )
    result = manager.validate_workflow(workflow)
    assert not result.valid
    assert "publish_gate_step_not_allowed" in [i.code for i in result.issues]

    # One stored before the rule fails its step instead of waiting for itself
    from src.common.workflow_executor import EntityActionStepHandler

    handler = EntityActionStepHandler(db_session, {"action": "publish"})
    context = SimpleNamespace(
        user_email=PUBLISHER, entity_name="p",
        trigger_context=SimpleNamespace(trigger_type=TriggerType.BEFORE_PUBLISH),
    )
    product = _product(db_session)
    refusal = handler._publish_gates_refusal("data_product", product.id, product, context)
    assert refusal.passed is False and refusal.data["error_code"] == "publish_gate_step_not_allowed"


def test_publish_product_with_no_publish_move_starts_no_gate_run(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session, status="draft")  # draft has no publish move

    with pytest.raises(ValueError) as error:
        products.publish_product(product.id, PUBLISHER)

    assert not isinstance(error.value, PublishBlockedError)
    assert _runs(db_session, gate.id) == []


# --- One open run per gate, entity and version; edits invalidate earlier runs ------

def _approvals(db, execution_id):
    from src.common.workflow_approvals import execution_approvals

    return [n for n in execution_approvals(db, execution_id)
            if json.loads(n.action_payload or '{}').get('execution_id') == execution_id]


def _edit_gate(db, gate, **changes):
    from src.models.process_workflows import ProcessWorkflowUpdate

    WorkflowsManager(db).update_workflow(gate.id, ProcessWorkflowUpdate(**changes))
    db.commit()


def test_a_second_publication_that_conflicts_reuses_the_open_run(
    db_session, products, monkeypatch,
):
    """As when two publications run at the same time: both find no run to reuse, the
    second one's insert hits ``uq_wf_exec_open_gate_run`` and it reuses the first run."""
    import src.common.workflow_triggers as triggers

    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (first,) = _runs(db_session, gate.id)
    monkeypatch.setattr(triggers, "_reusable_publish_gate_run", lambda *a, **k: None)

    with pytest.raises(PublishBlockedError) as blocked:
        _publish(products, db_session, product)

    assert [r.id for r in _runs(db_session, gate.id)] == [first.id]
    assert len(_approvals(db_session, first.id)) == 1
    (reason,) = blocked.value.params["reasons"]
    assert reason["code"] == "waiting_for_approval"
    assert first.gate_key == json.dumps(["data_product", product.id, "1.0.0"])


def test_the_index_allows_one_open_run_per_gate_entity_and_version(db_session):
    from sqlalchemy.exc import IntegrityError

    gate = _gate(db_session)
    key = json.dumps(["data_product", str(uuid.uuid4()), "1.0.0"])

    def run(status, gate_key=key):
        db_session.add(WorkflowExecutionDb(
            id=str(uuid.uuid4()), workflow_id=gate.id, status=status, gate_key=gate_key,
        ))
        db_session.flush()

    run(ExecutionStatus.SUCCEEDED.value)
    run(ExecutionStatus.FAILED.value)
    run(ExecutionStatus.PAUSED.value)
    run(ExecutionStatus.PAUSED.value, json.dumps(["data_product", str(uuid.uuid4()), "1.0.0"]))
    run(ExecutionStatus.PAUSED.value, None)
    run(ExecutionStatus.PAUSED.value, None)
    with pytest.raises(IntegrityError):
        run(ExecutionStatus.RUNNING.value)
    db_session.rollback()


def test_editing_the_gate_invalidates_an_earlier_approval(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (approved,) = _runs(db_session, gate.id)
    _decide(db_session, approved.id, True)
    # Who approves changes: the earlier approval no longer lets the version through
    _edit_gate(db_session, gate, steps=[WorkflowStepCreate(
        step_id="sign_off", name="CRO sign-off", step_type=StepType.APPROVAL,
        config={"approvers": "risk@example.com"},
    )])

    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)

    old, new = _runs(db_session, gate.id)
    assert (old.id, old.status) == (approved.id, ExecutionStatus.SUCCEEDED.value)
    assert new.status == ExecutionStatus.PAUSED.value
    assert json.loads(new.trigger_context)["gate_digest"] != json.loads(
        old.trigger_context)["gate_digest"]
    db_session.refresh(product)
    assert product.publication_scope == "none"


def test_an_edit_that_keeps_the_steps_keeps_the_approval(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (approved,) = _runs(db_session, gate.id)
    _decide(db_session, approved.id, True)
    _edit_gate(db_session, gate, name=f"{gate.name} (renamed)", description="Reworded")

    assert _publish(products, db_session, product).publication_scope == "organization"
    assert [r.id for r in _runs(db_session, gate.id)] == [approved.id]


def test_a_run_stored_without_a_digest_counts_no_more(db_session, products):
    """Runs from before gate digests (this PR's earlier builds) aren't reused."""
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (approved,) = _runs(db_session, gate.id)
    _decide(db_session, approved.id, True)
    context = json.loads(approved.trigger_context)
    context.pop("gate_digest")
    approved.trigger_context = json.dumps(context)
    db_session.commit()

    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    assert len(_runs(db_session, gate.id)) == 2


def test_a_waiting_run_of_an_earlier_definition_is_closed(db_session, products):
    gate = _gate(db_session)
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (waiting,) = _runs(db_session, gate.id)
    _edit_gate(db_session, gate, steps=[WorkflowStepCreate(
        step_id="sign_off", name="CRO sign-off", step_type=StepType.APPROVAL,
        config={"approvers": "risk@example.com"},
    )])

    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)

    db_session.expire_all()
    old, new = _runs(db_session, gate.id)
    assert (old.id, old.status) == (waiting.id, ExecutionStatus.CANCELLED.value)
    assert old.finished_at is not None
    (closed,) = _approvals(db_session, old.id)
    payload = json.loads(closed.action_payload)
    assert payload["handled"] is True and payload["decision"] == "superseded"
    assert new.status == ExecutionStatus.PAUSED.value
    (open_request,) = _approvals(db_session, new.id)
    assert open_request.recipient == "risk@example.com"


def test_a_conflict_with_a_run_that_has_finished_uses_its_outcome(
    db_session, products, monkeypatch,
):
    """The concurrent publication's run failed at once: this one is blocked by it, not let
    through as a gate error (a fail_open gate would skip it)."""
    import src.common.workflow_triggers as triggers
    from src.repositories.process_workflows_repository import OpenGateRunExistsError

    gate = _gate(db_session, steps=[WorkflowStepCreate(
        step_id="no", name="Blocked", step_type=StepType.FAIL, config={"message": "Not yet"},
    )])
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (failed,) = _runs(db_session, gate.id)
    assert failed.status == ExecutionStatus.FAILED.value

    def conflict(*args, **kwargs):
        raise OpenGateRunExistsError(gate.id, failed.gate_key)

    monkeypatch.setattr(WorkflowExecutor, "execute_workflow", conflict)
    with pytest.raises(PublishBlockedError) as blocked:
        _publish(products, db_session, product)

    assert [r.id for r in _runs(db_session, gate.id)] == [failed.id]
    assert blocked.value.params["reasons"][0]["workflow"] == gate.name


def test_a_gate_run_is_not_retried(client, db_session, products):
    gate = _gate(db_session, steps=[WorkflowStepCreate(
        step_id="no", name="Blocked", step_type=StepType.FAIL, config={"message": "Not yet"},
    )])
    product = _product(db_session)
    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)
    (failed,) = _runs(db_session, gate.id)

    response = client.post(f"/api/workflows/executions/{failed.id}/retry")

    assert response.status_code == 409, response.text
    # Refused before the reset (a refusal rolls the test's rows back, so it isn't read here)
    assert response.json()["detail"]["code"] == "publish_gate_run_retry"


# --- R6: the gate runs are isolated from the caller's transaction ------------------------


def _pass_gate(db, **kwargs):
    return _gate(db, steps=[WorkflowStepCreate(
        step_id="ok", name="Always passes", step_type=StepType.PASS)], **kwargs)


@pytest.mark.parametrize("blocking", [False, True])
def test_the_gates_do_not_commit_the_callers_pending_writes(db_session, blocking):
    """The gate runs commit in their own session: the caller's staged change stays its own
    (a refused publication can still roll it back)."""
    from src.common.workflow_triggers import publish_gate_inputs

    gate = _gate(db_session) if blocking else _pass_gate(db_session)
    product = _product(db_session)
    staged = DataContractDb(id=str(uuid.uuid4()), name="staged-by-the-caller", version="1.0.0",
                            status="draft", publication_scope="none")
    db_session.add(staged)

    if blocking:
        with pytest.raises(PublishBlockedError):
            run_publish_gates(db_session, entity_type=EntityType.DATA_PRODUCT,
                              user_email=PUBLISHER, **publish_gate_inputs(product))
    else:
        run_publish_gates(db_session, entity_type=EntityType.DATA_PRODUCT,
                          user_email=PUBLISHER, **publish_gate_inputs(product))

    assert staged in db_session.new  # never flushed, never committed by the gates
    (run,) = _runs(db_session, gate.id)  # the gate's own run is stored
    expected = ExecutionStatus.PAUSED if blocking else ExecutionStatus.SUCCEEDED
    assert run.status == expected.value


def test_an_unrelated_integrity_error_is_not_a_gate_run_conflict(db_session):
    """Only ``uq_wf_exec_open_gate_run`` means "another publication's run is open": a
    constraint error of another pending row surfaces as itself."""
    from sqlalchemy.exc import IntegrityError
    from src.models.process_workflows import TriggerContext, WorkflowExecution
    from src.repositories.process_workflows_repository import (
        OpenGateRunExistsError, workflow_execution_repo,
    )

    gate = _gate(db_session)
    product = _product(db_session)
    db_session.add(DataProductDb(  # the same primary key: fails when flushed
        id=product.id, name="duplicate", version="1.0.0", status="active",
        api_version="v1.0.0", kind="DataProduct", publication_scope="none",
    ))
    execution = WorkflowExecution(
        id="pending", workflow_id=gate.id, status=ExecutionStatus.RUNNING,
        triggered_by=PUBLISHER,
        trigger_context=TriggerContext(
            entity_type="data_product", entity_id=product.id, entity_version="1.0.0",
            trigger_type=TriggerType.BEFORE_PUBLISH, user_email=PUBLISHER,
        ),
    )

    with pytest.raises(IntegrityError) as raised:
        workflow_execution_repo.create(db_session, execution)

    assert not isinstance(raised.value, OpenGateRunExistsError)
    db_session.rollback()


def test_is_open_gate_run_conflict_tells_the_gate_index_from_other_errors():
    from types import SimpleNamespace as NS
    from sqlalchemy.exc import IntegrityError
    from src.repositories.process_workflows_repository import is_open_gate_run_conflict

    def error(message, constraint=None):
        orig = Exception(message)
        if constraint is not None:
            orig.diag = NS(constraint_name=constraint)
        return IntegrityError("INSERT", {}, orig)

    assert is_open_gate_run_conflict(error(
        "UNIQUE constraint failed: workflow_executions.workflow_id, workflow_executions.gate_key"))
    assert is_open_gate_run_conflict(error("duplicate key", constraint="uq_wf_exec_open_gate_run"))
    assert not is_open_gate_run_conflict(error("duplicate key", constraint="data_products_pkey"))
    assert not is_open_gate_run_conflict(error("UNIQUE constraint failed: data_products.id"))
    assert not is_open_gate_run_conflict(error("FOREIGN KEY constraint failed"))


def test_a_conflict_never_reuses_a_run_of_an_earlier_gate_definition(
    db_session, products, monkeypatch,
):
    """The conflict path applies the current-digest rule of the normal path: a succeeded
    run of the gate's earlier definition doesn't let the version through."""
    from src.repositories.process_workflows_repository import OpenGateRunExistsError

    gate = _pass_gate(db_session, on_error="fail_closed")
    product = _product(db_session)
    _publish(products, db_session, product)
    (earlier,) = _runs(db_session, gate.id)
    assert earlier.status == ExecutionStatus.SUCCEEDED.value
    products.set_publication_scope(product.id, "none", PUBLISHER, db=db_session)
    _edit_gate(db_session, gate, steps=[WorkflowStepCreate(
        step_id="ok2", name="Still passes, edited", step_type=StepType.PASS)])

    def conflict(*args, **kwargs):
        raise OpenGateRunExistsError(gate.id, earlier.gate_key)

    monkeypatch.setattr(WorkflowExecutor, "execute_workflow", conflict)
    with pytest.raises(PublishGateEvaluationError):
        _publish(products, db_session, product)

    db_session.refresh(product)
    assert product.publication_scope == "none"


def test_a_young_open_run_of_an_earlier_definition_blocks_even_a_fail_open_gate(
    db_session, products,
):
    """The gate was edited while a run of its earlier definition is still running: no run of
    the current definition can start yet. That run decides nothing, and the publication is
    blocked, not let through as a fail_open gate error."""
    gate = _pass_gate(db_session, on_error="fail_open")
    product = _product(db_session)
    key = json.dumps(["data_product", product.id, "1.0.0"])
    earlier = WorkflowExecutionDb(
        workflow_id=gate.id, status=ExecutionStatus.RUNNING.value, gate_key=key,
        triggered_by=PUBLISHER,
        trigger_context=json.dumps({
            "trigger_type": "before_publish", "entity_type": "data_product",
            "entity_id": product.id, "entity_version": "1.0.0", "gate_digest": "earlier",
        }),
    )
    db_session.add(earlier)
    db_session.commit()

    with pytest.raises(PublishBlockedError):
        _publish(products, db_session, product)

    db_session.refresh(product)
    assert product.publication_scope == "none"
    assert [r.id for r in _runs(db_session, gate.id)] == [earlier.id]


def test_a_failed_commit_of_the_gate_runs_keeps_the_publication_blocked(db_session, monkeypatch):
    """The gates blocked: a commit error of their runs afterwards must not turn that into a
    gate error, which a fail_open gate would let through."""
    import src.common.workflow_triggers as triggers
    from src.common.workflow_triggers import publish_gate_inputs
    from src.models.process_workflows import WorkflowExecution

    product = _product(db_session)
    blocked = WorkflowExecution(workflow_id="gate", workflow_name="Sign-off",
                                status=ExecutionStatus.PAUSED, triggered_by=PUBLISHER)

    class Registry:
        def before_publish(self, *args, **kwargs):
            return False, [blocked]

    gate_db = MagicMock()
    gate_db.commit.side_effect = RuntimeError("commit failed")
    monkeypatch.setattr(triggers, "_gate_run_session", lambda db: gate_db)
    monkeypatch.setattr(triggers, "get_trigger_registry", lambda db: Registry())

    with pytest.raises(PublishBlockedError):
        run_publish_gates(db_session, entity_type=EntityType.DATA_PRODUCT,
                          user_email=PUBLISHER, **publish_gate_inputs(product))
    gate_db.rollback.assert_called()
    gate_db.close.assert_called_once()
