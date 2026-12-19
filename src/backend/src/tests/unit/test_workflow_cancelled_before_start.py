"""A recorded run that was cancelled (or ended) before it started never runs its steps (#2085).

``execute_workflow(execution_id=...)`` reuses a recorded execution (background runs,
retries). It used to set it back to ``running`` whatever its status, so a run cancelled
while it waited for a worker ran every step after the cancel had answered.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid

import pytest

from src.common.workflow_executor import WorkflowExecutor
from src.controller.workflows_manager import WorkflowsManager
from src.models.process_workflows import (
    EntityType,
    ProcessWorkflowCreate,
    StepType,
    TriggerType,
    WorkflowStepCreate,
    WorkflowTrigger,
)
from src.repositories.process_workflows_repository import (
    process_workflow_repo,
    workflow_execution_repo,
)


@pytest.fixture
def workflow(db_session):
    created = process_workflow_repo.create(db_session, ProcessWorkflowCreate(
        name=f'wf-{uuid.uuid4().hex[:6]}',
        trigger=WorkflowTrigger(
            type=TriggerType.MANUAL, entity_types=[EntityType.DATA_CONTRACT],
        ),
        steps=[WorkflowStepCreate(step_id='go', step_type=StepType.PASS, order=0)],
    ))
    return WorkflowsManager(db_session).get_workflow(created.id)


@pytest.fixture
def ran(monkeypatch):
    steps = []
    real = WorkflowExecutor._execute_step

    def spy(self, step, context):
        steps.append(step.step_id)
        return real(self, step, context)

    monkeypatch.setattr(WorkflowExecutor, '_execute_step', spy)
    return steps


def _record(db, workflow, status):
    execution = WorkflowExecutor(db).start_execution_record(
        workflow, trigger_context=None, triggered_by='pat@example.com',
    )
    stored = workflow_execution_repo.get(db, execution.id)
    stored.status = status
    db.commit()
    return execution.id


def _run(db, workflow, execution_id):
    return WorkflowExecutor(db).execute_workflow(
        workflow, {'id': 'c-1'}, entity_type='data_contract', entity_id='c-1',
        user_email='pat@example.com', execution_id=execution_id,
    )


def test_a_cancelled_record_runs_no_step_and_stays_cancelled(db_session, workflow, ran):
    execution_id = _record(db_session, workflow, 'cancelled')

    result = _run(db_session, workflow, execution_id)

    assert ran == []
    assert result.status.value == 'cancelled'
    db_session.expire_all()
    assert workflow_execution_repo.get(db_session, execution_id).status == 'cancelled'


@pytest.mark.parametrize('status', ['succeeded', 'paused'])
def test_other_records_that_are_not_waiting_to_start_are_left_alone(
    db_session, workflow, ran, status,
):
    execution_id = _record(db_session, workflow, status)

    result = _run(db_session, workflow, execution_id)

    assert ran == []
    assert result.status.value == status


@pytest.mark.parametrize('status', ['pending', 'running'])
def test_a_record_waiting_to_start_runs(db_session, workflow, ran, status):
    execution_id = _record(db_session, workflow, status)

    result = _run(db_session, workflow, execution_id)

    assert ran == ['go']
    assert result.status.value == 'succeeded'


def test_a_failed_record_reset_for_retry_runs(db_session, workflow, ran):
    execution_id = _record(db_session, workflow, 'failed')
    assert workflow_execution_repo.reset_for_retry(db_session, execution_id) is not None

    result = _run(db_session, workflow, execution_id)

    assert ran == ['go']
    assert result.status.value == 'succeeded'
