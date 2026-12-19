"""An admin's cancel during a run stops it and stays cancelled (#2088).

The executor re-reads the execution's status before each step and writes the
pause and final states only while it is still ``running``: a step already
running finishes, nothing after it runs, and the record keeps ``cancelled``
(with the counters of the steps that ran) instead of ending ``succeeded``.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

from unittest.mock import patch

from src.common.workflow_executor import StepResult, WorkflowExecutor
from src.db_models.process_workflows import WorkflowExecutionDb
from src.models.process_workflows import StepType, TriggerContext, TriggerType, WorkflowStepCreate
from src.repositories.process_workflows_repository import workflow_execution_repo
from src.tests.unit.test_workflow_approval_last_step import (
    _approval,
    _decide,
    _paused,
    _workflow,
)


def _notify(step_id, on_pass=None, order=0):
    return WorkflowStepCreate(
        step_id=step_id, step_type=StepType.NOTIFICATION, on_pass=on_pass, order=order,
    )


def _run(db, workflow):
    return WorkflowExecutor(db).execute_workflow(
        workflow=workflow,
        entity={'id': 'p-1', 'name': 'sales_prod'},
        entity_type='data_product',
        entity_id='p-1',
        entity_name='sales_prod',
        user_email='pat@example.com',
        trigger_context=TriggerContext(
            entity_type='data_product', entity_id='p-1', entity_name='sales_prod',
            trigger_type=TriggerType.MANUAL, user_email='pat@example.com',
        ),
    )


class _CancelDuring:
    """Patches ``_execute_step``: the step ``cancel_in`` runs, then an admin's cancel
    lands (as the cancel route does); records the steps that started."""

    def __init__(self, db, cancel_in):
        self.db = db
        self.cancel_in = cancel_in
        self.ran = []
        self._real = WorkflowExecutor._execute_step

    def __enter__(self):
        def fake(executor, step, context):
            self.ran.append(step.step_id)
            if step.step_type == StepType.APPROVAL:
                result = self._real(executor, step, context)
            else:
                result = StepResult(passed=True, message=step.step_id)
            if step.step_id == self.cancel_in:
                cancelled = workflow_execution_repo.cancel(
                    self.db, context.execution_id, cancelled_by='admin@example.com',
                )
                assert cancelled is not None
            return result

        self._patch = patch.object(
            WorkflowExecutor, '_execute_step', autospec=True, side_effect=fake,
        )
        self._patch.start()
        return self

    def __exit__(self, *exc):
        self._patch.stop()


def _stored(db, execution_id):
    db.expire_all()
    return db.get(WorkflowExecutionDb, execution_id)


def _three_steps(db):
    return _workflow(db, [_notify('a', 'b'), _notify('b', 'c', 1), _notify('c', None, 2)])


class TestExecuteWorkflow:
    def test_cancel_during_the_first_step_stops_the_later_steps(self, db_session):
        with _CancelDuring(db_session, 'a') as run:
            execution = _run(db_session, _three_steps(db_session))

        assert run.ran == ['a']
        stored = _stored(db_session, execution.id)
        assert stored.status == 'cancelled'
        assert stored.error_message == 'Cancelled by admin@example.com'
        assert stored.finished_at is not None
        assert (stored.success_count, stored.failure_count) == (1, 0)
        assert execution.status.value == 'cancelled'

    def test_cancel_during_the_last_step_is_not_overwritten_by_the_final_write(self, db_session):
        with _CancelDuring(db_session, 'c') as run:
            execution = _run(db_session, _three_steps(db_session))

        assert run.ran == ['a', 'b', 'c']
        stored = _stored(db_session, execution.id)
        assert stored.status == 'cancelled'
        assert stored.error_message == 'Cancelled by admin@example.com'
        assert (stored.success_count, stored.failure_count) == (3, 0)

    def test_cancel_during_a_pausing_step_leaves_no_pause(self, db_session):
        workflow = _workflow(db_session, [_approval()])
        with _CancelDuring(db_session, 'approve') as run:
            execution = _run(db_session, workflow)

        assert run.ran == ['approve']
        stored = _stored(db_session, execution.id)
        assert stored.status == 'cancelled'
        assert stored.current_step_id is None

    def test_without_a_cancel_the_run_is_unchanged(self, db_session):
        with _CancelDuring(db_session, 'none') as run:
            execution = _run(db_session, _three_steps(db_session))

        assert run.ran == ['a', 'b', 'c']
        stored = _stored(db_session, execution.id)
        assert stored.status == 'succeeded'
        assert (stored.success_count, stored.failure_count) == (3, 0)
        assert stored.finished_at is not None

    def test_without_a_cancel_a_pause_is_written(self, db_session):
        execution = _paused(db_session, _workflow(db_session, [_approval()]))

        stored = _stored(db_session, execution.id)
        assert (stored.status, stored.current_step_id) == ('paused', 'approve')


class TestResumeWorkflow:
    def _after_approval(self, db):
        return _workflow(db, [_approval(on_pass='a'), _notify('a', 'b', 1), _notify('b', None, 2)])

    def test_cancel_during_a_step_after_the_decision_stops_the_later_steps(self, db_session):
        execution = _paused(db_session, self._after_approval(db_session))

        with _CancelDuring(db_session, 'a') as run:
            _decide(db_session, execution, approved=True)

        assert run.ran == ['a']
        stored = _stored(db_session, execution.id)
        assert stored.status == 'cancelled'
        assert stored.error_message == 'Cancelled by admin@example.com'
        assert (stored.success_count, stored.failure_count) == (2, 0)

    def test_cancel_during_the_last_step_is_not_overwritten_by_the_final_write(self, db_session):
        execution = _paused(db_session, self._after_approval(db_session))

        with _CancelDuring(db_session, 'b') as run:
            _decide(db_session, execution, approved=True)

        assert run.ran == ['a', 'b']
        assert _stored(db_session, execution.id).status == 'cancelled'

    def test_a_cancelled_resume_does_not_apply_the_outcome_to_the_entity(self, db_session):
        execution = _paused(db_session, self._after_approval(db_session))

        with _CancelDuring(db_session, 'b'), patch.object(
            WorkflowExecutor, '_handle_workflow_completion',
        ) as completion:
            _decide(db_session, execution, approved=True)

        completion.assert_not_called()

    def test_cancel_during_a_second_approval_leaves_no_pause(self, db_session):
        second = _approval(order=1)
        second.step_id = 'approve2'
        workflow = _workflow(db_session, [_approval(on_pass='approve2'), second])
        execution = _paused(db_session, workflow)

        with _CancelDuring(db_session, 'approve2') as run:
            _decide(db_session, execution, approved=True)

        assert run.ran == ['approve2']
        stored = _stored(db_session, execution.id)
        assert stored.status == 'cancelled'
        assert stored.current_step_id == 'approve'

    def test_without_a_cancel_the_resume_is_unchanged(self, db_session):
        execution = _paused(db_session, self._after_approval(db_session))

        with _CancelDuring(db_session, 'none') as run:
            resumed = _decide(db_session, execution, approved=True)

        assert run.ran == ['a', 'b']
        stored = _stored(db_session, execution.id)
        assert (stored.status, stored.success_count, stored.failure_count) == ('succeeded', 3, 0)
        assert resumed.status.value == 'succeeded'
