"""A manual run answered with 202 carries on in the background (#1716).

``wait=false`` on execute, retry and resume records the run and answers
``202 Accepted`` with the execution as it is then (``running``); its steps run
after the answer. A deliberately slow step shows that the answer doesn't wait
for it, and a background run that crashes doesn't leave its record running.
"""
import json
import time
import uuid
from datetime import datetime

import pytest

from src.common.workflow_executor import WorkflowExecutor
from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowStepDb
from src.routes import workflows_routes


class _SameSession:
    """The test session, for a background run; closing it is a no-op (the test owns it)."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass

    def rollback(self):
        # the test's transaction also holds the fixtures (roles, the workflow): keep it
        pass


@pytest.fixture
def background_sessions(db_session, monkeypatch):
    """The runs use the test session, and run inline (the test waits for them)."""
    monkeypatch.setattr(
        workflows_routes, 'get_session_factory',
        lambda: (lambda: _SameSession(db_session)),
    )
    monkeypatch.setattr(workflows_routes, '_manual_run_factory', None)
    monkeypatch.setattr(
        workflows_routes, '_submit_manual_run',
        lambda fn, *args: fn(*args),
    )


@pytest.fixture
def queued_runs(background_sessions, monkeypatch):
    """The runs wait in a list until the test starts them, after the answer (#1899 review)."""
    queue = []
    monkeypatch.setattr(
        workflows_routes, '_submit_manual_run', lambda fn, *args: queue.append((fn, args)),
    )

    def run_all():
        while queue:
            fn, args = queue.pop(0)
            fn(*args)

    return run_all


def _workflow(db_session, step_id='slow'):
    now = datetime.utcnow()
    wf_id = str(uuid.uuid4())
    db_session.add(ProcessWorkflowDb(
        id=wf_id, name=f'manual-{wf_id[:8]}', description='manual run',
        trigger_config=json.dumps({'type': 'manual', 'entity_types': ['data_contract']}),
        scope_config=json.dumps({'type': 'all'}), is_active=True, is_default=False,
        version=1, created_at=now, updated_at=now,
    ))
    db_session.add(WorkflowStepDb(
        id=str(uuid.uuid4()), workflow_id=wf_id, step_id=step_id, name='Slow step',
        step_type='pass', config=json.dumps({}), order=0, created_at=now, updated_at=now,
    ))
    db_session.commit()
    return wf_id


def _slow_step(monkeypatch, delay=1.0):
    ran = []
    real = WorkflowExecutor._execute_step

    def slow(self, step, context):
        ran.append(step.step_id)
        time.sleep(delay)
        return real(self, step, context)

    monkeypatch.setattr(WorkflowExecutor, '_execute_step', slow)
    return ran


def _execute(client, wf_id, *, wait=None):
    params = {'entity_type': 'data_contract', 'entity_id': 'c-1', 'entity_name': 'Slow'}
    if wait is not None:
        params['wait'] = 'true' if wait else 'false'
    return client.post(f'/api/workflows/{wf_id}/execute', params=params)


def test_a_background_run_answers_202_before_its_slow_step_finishes(
    client, db_session, monkeypatch, queued_runs,
):
    wf_id = _workflow(db_session)
    ran = _slow_step(monkeypatch)

    resp = _execute(client, wf_id, wait=False)

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body['status'] == 'running'
    assert resp.headers['location'] == f"/api/workflows/executions/{body['id']}"
    # Answered with no step run yet; the run carries on after the answer
    assert ran == []
    polled = client.get(f"/api/workflows/executions/{body['id']}")
    assert polled.json()['status'] == 'running'
    queued_runs()
    assert ran == ['slow']

    final = client.get(f"/api/workflows/executions/{body['id']}")
    assert final.status_code == 200, final.text
    assert final.json()['status'] == 'succeeded'


def test_the_default_still_answers_the_finished_run(client, db_session, monkeypatch, background_sessions):
    wf_id = _workflow(db_session)
    _slow_step(monkeypatch, delay=0)

    resp = _execute(client, wf_id)

    assert resp.status_code == 200, resp.text
    assert resp.json()['status'] == 'succeeded'


def test_a_background_run_that_crashes_is_not_left_running(
    client, db_session, monkeypatch, background_sessions,
):
    wf_id = _workflow(db_session)

    def boom(self, *args, **kwargs):
        raise RuntimeError('database went away')

    monkeypatch.setattr(WorkflowExecutor, 'execute_workflow', boom)

    resp = _execute(client, wf_id, wait=False)
    assert resp.status_code == 202, resp.text
    execution_id = resp.json()['id']

    final = client.get(f'/api/workflows/executions/{execution_id}')
    assert final.json()['status'] == 'failed'
    assert 'server log' in final.json()['error_message']


def test_a_retry_answers_202_and_re_runs_in_the_background(
    client, db_session, monkeypatch, background_sessions,
):
    from src.db_models.process_workflows import WorkflowExecutionDb

    wf_id = _workflow(db_session)
    ran = _slow_step(monkeypatch, delay=0)
    failed = WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=wf_id, status='failed', error_message='earlier failure',
        trigger_context=json.dumps({
            'entity_type': 'data_contract', 'entity_id': 'c-1', 'entity_name': 'Slow',
            'trigger_type': 'manual', 'user_email': 'retry@example.com',
        }),
        triggered_by='retry@example.com',
    )
    db_session.add(failed)
    db_session.commit()

    resp = client.post(f'/api/workflows/executions/{failed.id}/retry', params={'wait': 'false'})

    assert resp.status_code == 202, resp.text
    assert resp.json()['status'] == 'running'
    assert resp.json()['execution_id'] == failed.id
    assert ran == ['slow']
    final = client.get(f'/api/workflows/executions/{failed.id}')
    assert final.json()['status'] == 'succeeded'


def test_a_background_resume_of_a_run_that_is_not_paused_is_refused(
    client, db_session, monkeypatch, background_sessions,
):
    from src.db_models.process_workflows import WorkflowExecutionDb

    wf_id = _workflow(db_session)
    failed = WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=wf_id, status='failed', error_message='earlier failure',
        trigger_context=json.dumps({'entity_type': 'data_contract', 'entity_id': 'c-1', 'trigger_type': 'manual'}),
        triggered_by='resume@example.com',
    )
    db_session.add(failed)
    db_session.commit()
    started = []
    monkeypatch.setattr(workflows_routes, '_resume_in_background', lambda *a, **k: started.append(a))

    resp = client.post(
        f'/api/workflows/executions/{failed.id}/resume', params={'wait': 'false'},
        json={'approved': True},
    )

    assert resp.status_code == 404, resp.text
    assert started == []


def _paused_execution(db_session, wf_id):
    from src.db_models.process_workflows import WorkflowExecutionDb

    paused = WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=wf_id, status='paused', current_step_id='slow',
        trigger_context=json.dumps({'entity_type': 'data_contract', 'entity_id': 'c-1', 'trigger_type': 'manual'}),
        triggered_by='resume@example.com',
    )
    db_session.add(paused)
    db_session.commit()
    return paused.id


def test_a_background_resume_that_does_nothing_is_logged(
    client, db_session, monkeypatch, background_sessions, caplog,
):
    """#1899 review: a resume answered 202 that resumes nothing says so in the log."""
    wf_id = _workflow(db_session)
    execution_id = _paused_execution(db_session, wf_id)
    monkeypatch.setattr(WorkflowExecutor, 'resume_workflow', lambda self, **k: None)

    with caplog.at_level('WARNING'):
        resp = client.post(
            f'/api/workflows/executions/{execution_id}/resume', params={'wait': 'false'},
            json={'approved': True},
        )

    assert resp.status_code == 202, resp.text
    assert any('did nothing' in r.getMessage() and execution_id in r.getMessage() for r in caplog.records)
    # Its state is left as it was
    assert client.get(f'/api/workflows/executions/{execution_id}').json()['status'] == 'paused'


def test_closing_the_notices_after_a_resume_does_not_fail_the_run(
    client, db_session, monkeypatch, background_sessions,
):
    """#1899 review: the resume committed; a failure closing the notices keeps the run."""
    from src.db_models.process_workflows import WorkflowExecutionDb

    wf_id = _workflow(db_session)
    execution_id = _paused_execution(db_session, wf_id)

    def resumed(self, *, execution_id, **_k):
        row = db_session.get(WorkflowExecutionDb, execution_id)
        row.status = 'running'
        db_session.commit()
        return row

    def notices_fail(*_a, **_k):
        raise RuntimeError('notifications table locked')

    monkeypatch.setattr(WorkflowExecutor, 'resume_workflow', resumed)
    monkeypatch.setattr(workflows_routes, '_mark_step_notifications_handled', notices_fail)

    resp = client.post(
        f'/api/workflows/executions/{execution_id}/resume', params={'wait': 'false'},
        json={'approved': True},
    )

    assert resp.status_code == 202, resp.text
    assert client.get(f'/api/workflows/executions/{execution_id}').json()['status'] == 'running'


def test_a_background_retry_of_a_deleted_workflow_says_so(
    db_session, monkeypatch, background_sessions,
):
    """#1899 review: the workflow deleted between the 202 answer and the run."""
    from src.db_models.process_workflows import WorkflowExecutionDb

    wf_id = _workflow(db_session)
    reset = WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=wf_id, status='running',
        trigger_context=json.dumps({'entity_type': 'data_contract', 'entity_id': 'c-1', 'trigger_type': 'manual'}),
        triggered_by='retry@example.com',
    )
    db_session.add(reset)
    db_session.commit()
    monkeypatch.setattr(workflows_routes.process_workflow_repo, 'get', lambda *_a, **_k: None)

    workflows_routes._run_retry_in_background(
        wf_id, reset.id, {}, 'data_contract', 'c-1', None, 'retry@example.com', None,
    )

    db_session.refresh(reset)
    assert reset.status == 'failed'
    assert 'deleted' in reset.error_message


def test_the_run_starts_only_after_its_audit_record(
    client, db_session, monkeypatch, background_sessions,
):
    """#1899 review: a request failing before the answer hasn't started the run."""
    wf_id = _workflow(db_session)
    started = []
    monkeypatch.setattr(workflows_routes, '_submit_manual_run', lambda fn, *a: started.append(fn))

    from src.app import app
    from src.common.manager_dependencies import get_audit_manager

    class _FailingAudit:
        def log_action(self, *a, **k):
            raise RuntimeError('audit store unavailable')

    app.dependency_overrides[get_audit_manager] = lambda: _FailingAudit()
    try:
        try:
            resp = _execute(client, wf_id, wait=False)
            assert resp.status_code == 500, resp.text
        except RuntimeError:
            pass  # a client that re-raises server errors
    finally:
        app.dependency_overrides.pop(get_audit_manager, None)
    assert started == []


def test_a_run_cancelled_before_it_starts_never_runs(
    client, db_session, monkeypatch, queued_runs,
):
    """#2085: the cancel answered 200 while the run waited; the worker must not revive it."""
    wf_id = _workflow(db_session)
    ran = _slow_step(monkeypatch, delay=0)

    resp = _execute(client, wf_id, wait=False)
    assert resp.status_code == 202, resp.text
    execution_id = resp.json()['id']

    cancelled = client.post(f'/api/workflows/executions/{execution_id}/cancel')
    assert cancelled.status_code == 200, cancelled.text
    queued_runs()

    assert ran == []
    final = client.get(f'/api/workflows/executions/{execution_id}')
    assert final.json()['status'] == 'cancelled'
    assert client.get(f'/api/workflows/executions/{execution_id}').json()['step_executions'] == []


def test_a_retry_cancelled_before_it_starts_never_runs(
    client, db_session, monkeypatch, queued_runs,
):
    from src.db_models.process_workflows import WorkflowExecutionDb

    wf_id = _workflow(db_session)
    ran = _slow_step(monkeypatch, delay=0)
    failed = WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=wf_id, status='failed', error_message='earlier failure',
        trigger_context=json.dumps({
            'entity_type': 'data_contract', 'entity_id': 'c-1', 'entity_name': 'Slow',
            'trigger_type': 'manual', 'user_email': 'retry@example.com',
        }),
        triggered_by='retry@example.com',
    )
    db_session.add(failed)
    db_session.commit()

    resp = client.post(f'/api/workflows/executions/{failed.id}/retry', params={'wait': 'false'})
    assert resp.status_code == 202, resp.text
    assert client.post(f'/api/workflows/executions/{failed.id}/cancel').status_code == 200
    queued_runs()

    assert ran == []
    assert client.get(f'/api/workflows/executions/{failed.id}').json()['status'] == 'cancelled'
