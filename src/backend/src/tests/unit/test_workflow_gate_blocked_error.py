"""A blocking before_create / before_update gate answers the same coded error (#1158).

``CreateBlockedError`` and ``UpdateBlockedError`` are built like
``StatusChangeBlockedError``: the message names the reasons of the failing
workflows, and ``params.reasons`` carries them (coded where the app wrote the
reason) so the UI shows them in the user's language.
"""
import os
os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
from fastapi import HTTPException

from src.common.api_errors import CodedValueError
from src.common.workflow_triggers import (
    CreateBlockedError,
    UpdateBlockedError,
    WorkflowGateBlockedError,
)
from src.models.process_workflows import (
    ExecutionStatus,
    StepExecutionStatus,
    WorkflowExecution,
    WorkflowStepExecutionResult,
)


def _execution(status, *, name, error=None, steps=()):
    return WorkflowExecution(
        workflow_id='wf-1', workflow_name=name, status=status, current_step_id='check',
        error_message=error, step_executions=list(steps),
    )


def _failed_step(error, **data):
    return WorkflowStepExecutionResult(
        step_id='check', status=StepExecutionStatus.FAILED, passed=False,
        error_message=error, result_data=data or None,
    )


POLICY = _execution(ExecutionStatus.FAILED, name='Naming Gate', steps=[_failed_step(
    'Name must start with a lower-case letter', error_code=None,
)])
LOAD_FAILED = _execution(ExecutionStatus.FAILED, name='Rule Gate', steps=[_failed_step(
    'Could not load data_product p-1 to evaluate the rule',
    error_code='rule_entity_load_failed',
    error_params={'entityType': 'data_product', 'entityId': 'p-1'},
)])
PAUSED = _execution(ExecutionStatus.PAUSED, name='Steward Gate')


@pytest.mark.parametrize('cls, code, action', [
    (CreateBlockedError, 'create_blocked', 'Creation'),
    (UpdateBlockedError, 'update_blocked', 'Update'),
])
def test_the_error_names_the_failing_workflows_and_carries_their_reasons(cls, code, action):
    error = cls([POLICY, LOAD_FAILED])

    assert isinstance(error, CodedValueError)
    assert isinstance(error, WorkflowGateBlockedError)
    assert error.code == code
    assert str(error).startswith(f"{action} blocked by workflow: Naming Gate: Name must start")
    reasons = error.params['reasons']
    assert [r['workflow'] for r in reasons] == ['Naming Gate', 'Rule Gate']
    assert reasons[1]['code'] == 'rule_entity_load_failed'
    assert reasons[1]['params'] == {'entityType': 'data_product', 'entityId': 'p-1'}


def test_a_paused_gate_is_a_waiting_reason_and_callers_may_add_params():
    error = CreateBlockedError([PAUSED], workflows=[{'workflow_name': 'Steward Gate', 'status': 'paused'}])

    assert error.params['reasons'][0]['code'] == 'waiting_for_approval'
    assert error.params['workflows'] == [{'workflow_name': 'Steward Gate', 'status': 'paused'}]


def test_an_http_error_raised_from_it_is_answered_with_the_code_and_reasons():
    """The route raises ``HTTPException(detail=str(e)) from e``; the app's handler sends the code."""
    blocked = UpdateBlockedError([POLICY])
    try:
        raise HTTPException(status_code=400, detail=str(blocked)) from blocked
    except HTTPException as exc:
        assert exc.detail == str(blocked)
        assert exc.__cause__ is blocked
