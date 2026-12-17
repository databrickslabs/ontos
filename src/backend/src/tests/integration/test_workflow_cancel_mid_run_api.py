"""An admin's cancel through the API during a run stops it and stays cancelled (#2088).

The cancel arrives while the first step runs (a patched step handler posts it, as a
second request would): the step finishes, the second step never runs, and the
execution reads ``cancelled`` instead of ``succeeded``.
"""
import uuid
from unittest.mock import patch

from src.common.workflow_executor import StepResult, WorkflowExecutor

_NOTIFY = {'recipients': 'ana@example.com', 'template': 'done'}


def _workflow(client):
    response = client.post('/api/workflows', json={
        'name': f'Cancel mid run {uuid.uuid4().hex[:8]}',
        'trigger': {'type': 'manual', 'entity_types': ['data_product']},
        'is_active': True,
        'steps': [
            {'step_id': 'slow', 'name': 'Slow', 'step_type': 'notification',
             'config': _NOTIFY, 'on_pass': 'later'},
            {'step_id': 'later', 'name': 'Later', 'step_type': 'notification',
             'config': _NOTIFY},
        ],
    })
    assert response.status_code == 200, response.text
    return response.json()['id']


def _run_with_cancel_during(client, cancel_in):
    workflow_id = _workflow(client)
    ran = []
    cancels = []

    def fake_step(executor, step, context):
        ran.append(step.step_id)
        if step.step_id == cancel_in:
            cancels.append(client.post(f'/api/workflows/executions/{context.execution_id}/cancel'))
        return StepResult(passed=True, message=step.step_id)

    with patch.object(WorkflowExecutor, '_execute_step', autospec=True, side_effect=fake_step):
        response = client.post(
            f'/api/workflows/{workflow_id}/execute',
            params={'entity_type': 'data_product', 'entity_id': str(uuid.uuid4())},
        )
    assert response.status_code == 200, response.text
    return response.json(), ran, cancels


def test_a_cancel_during_the_first_step_stops_the_run(client):
    execution, ran, cancels = _run_with_cancel_during(client, 'slow')

    assert [c.status_code for c in cancels] == [200]
    assert ran == ['slow']
    stored = client.get(f"/api/workflows/executions/{execution['id']}").json()
    assert stored['status'] == 'cancelled'
    assert stored['error_message'] == 'Cancelled by test@example.com'
    assert stored['finished_at'] is not None
    assert (stored['success_count'], stored['failure_count']) == (1, 0)


def test_a_cancel_during_the_last_step_is_not_overwritten(client):
    execution, ran, cancels = _run_with_cancel_during(client, 'later')

    assert [c.status_code for c in cancels] == [200]
    assert ran == ['slow', 'later']
    stored = client.get(f"/api/workflows/executions/{execution['id']}").json()
    assert stored['status'] == 'cancelled'
    assert (stored['success_count'], stored['failure_count']) == (2, 0)


def test_a_run_nobody_cancels_succeeds(client):
    execution, ran, cancels = _run_with_cancel_during(client, 'none')

    assert cancels == []
    assert ran == ['slow', 'later']
    stored = client.get(f"/api/workflows/executions/{execution['id']}").json()
    assert (stored['status'], stored['success_count']) == ('succeeded', 2)
