"""Optional gates bind every current workflow to the complete immutable plan."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common import knowledge_policy as module
from src.common.knowledge_policy import PublicationPolicy, PublicationPolicyError
from src.models.process_workflows import ProcessWorkflow


@pytest.fixture
def gate(monkeypatch):
    policy = PublicationPolicy(MagicMock())
    monkeypatch.setattr(module.process_workflow_repo, 'list_all', MagicMock(return_value=[]))
    return policy


def install(gate, monkeypatch, action='create'):
    trigger = 'before_create' if action == 'create' else 'before_update'
    row = SimpleNamespace(id='wf', trigger_config=json.dumps({
        'type': trigger, 'entity_types': ['knowledge_publication'],
    }), scope_config=None)
    module.process_workflow_repo.list_all.return_value = [row]
    workflow = ProcessWorkflow.model_construct(
        id='wf', name='Review', is_active=True, version=1, trigger={'type': trigger}, steps=[],
    )
    gate.manager.get_workflow = MagicMock(return_value=workflow)
    return row, workflow


def evidence(gate, monkeypatch, action='create'):
    plan = {'requester': 'owner@example.test', 'plan_hash': 'composer', 'page': {'body': 'v1'}}
    records = []

    def execute(workflow, entity, **kwargs):
        record = SimpleNamespace(
            id='run', workflow_id=workflow.id, status='succeeded', failure_count=0,
            triggered_by=kwargs['triggered_by'],
            trigger_context=kwargs['trigger_context'].model_dump_json(),
        )
        records.append(record)
        return record

    gate.executor.execute_workflow = MagicMock(side_effect=execute)
    ids = gate.request(action, 'pub', 'domains/remote', plan, plan['requester'])
    monkeypatch.setattr(module.workflow_execution_repo, 'get', MagicMock(
        side_effect=lambda db, eid: records[0] if eid == 'run' else None,
    ))
    return plan, ids, records[0]


def test_no_policy_is_optional(gate):
    assert gate.request('create', 'p', 'domains/d', {}, 'actor') == []
    gate.ensure_approved('create', 'p', 'domains/d', {}, [])
    assert gate.fingerprint('create', 'domains/d') == gate.fingerprint('create', 'domains/d')


@pytest.mark.parametrize('action', ['create', 'update', 'adopt'])
def test_exact_plan_and_distinct_action(gate, monkeypatch, action):
    install(gate, monkeypatch, action)
    plan, ids, record = evidence(gate, monkeypatch, action)
    gate.ensure_approved(action, 'pub', 'domains/remote', plan, ids)
    context = json.loads(record.trigger_context)
    assert context['entity_data']['action'] == action
    assert context['entity_data']['plan'] == plan
    assert context['entity_data']['plan_hash'] != plan['plan_hash']


@pytest.mark.parametrize('field,value', [
    ('page', {'body': 'changed'}), ('requester', 'other'),
    ('remote_baseline', 'v2'), ('source_versions', {'a': 'v2'}),
])
def test_changed_plan_denied_with_same_composer_hash(gate, monkeypatch, field, value):
    install(gate, monkeypatch)
    plan, ids, _ = evidence(gate, monkeypatch)
    changed = copy.deepcopy(plan)
    changed[field] = value
    with pytest.raises(PublicationPolicyError):
        gate.ensure_approved('create', 'pub', 'domains/remote', changed, ids)


@pytest.mark.parametrize('change', [
    'version', 'entity', 'domain', 'pending', 'rejected', 'actor', 'unknown', 'duplicate', 'removed',
])
def test_stale_or_unrelated_evidence_denied(gate, monkeypatch, change):
    _, workflow = install(gate, monkeypatch)
    plan, ids, record = evidence(gate, monkeypatch)
    pub, domain = 'pub', 'domains/remote'
    if change == 'version':
        workflow.version += 1
    elif change == 'entity':
        pub = 'other'
    elif change == 'domain':
        domain = 'domains/other'
    elif change == 'pending':
        record.status = 'paused'
    elif change == 'rejected':
        record.failure_count = 1
    elif change == 'actor':
        record.triggered_by = 'other'
    elif change == 'unknown':
        ids = ['arbitrary']
    elif change == 'duplicate':
        ids *= 2
    elif change == 'removed':
        module.process_workflow_repo.list_all.return_value = []
    with pytest.raises(PublicationPolicyError):
        gate.ensure_approved('create', pub, domain, plan, ids)


def test_actor_binding_precedes_execution(gate, monkeypatch):
    install(gate, monkeypatch)
    gate.executor = MagicMock()
    with pytest.raises(PublicationPolicyError):
        gate.request('create', 'p', 'domains/d', {'requester': 'owner'}, 'other')
    gate.executor.execute_workflow.assert_not_called()


@pytest.mark.parametrize('bad', ['{bad', '[]', '{}'])
def test_malformed_policy_fails_closed(gate, monkeypatch, bad):
    row, _ = install(gate, monkeypatch)
    row.trigger_config = bad
    with pytest.raises(PublicationPolicyError):
        gate.fingerprint('create', 'domains/d')


def test_policy_database_failure_fails_closed(gate):
    module.process_workflow_repo.list_all.side_effect = RuntimeError('unavailable')
    with pytest.raises(PublicationPolicyError):
        gate.request('create', 'p', 'domains/d', {}, 'owner')


def test_every_workflow_required(gate, monkeypatch):
    row, wf = install(gate, monkeypatch)
    second = copy.copy(row)
    second.id = 'second'
    module.process_workflow_repo.list_all.return_value = [row, second]
    gate.manager.get_workflow.side_effect = lambda wid: wf if wid == 'wf' else wf.model_copy(update={'id': wid})
    with pytest.raises(PublicationPolicyError):
        gate.ensure_approved('create', 'p', 'domains/d', {'requester': 'owner'}, ['run'])


def test_domain_mapping_and_failed_ancestry(gate, monkeypatch):
    row, _ = install(gate, monkeypatch)
    row.scope_config = json.dumps({'type': 'domain', 'ids': ['parent']})
    gate._domains = MagicMock(return_value={'child', 'parent'})
    assert len(gate._policies('create', 'domains/remote')) == 1
    gate._domains.return_value = {'other'}
    assert gate._policies('create', 'domains/remote') == []
    gate._domains.side_effect = RuntimeError('unavailable')
    with pytest.raises(PublicationPolicyError):
        gate.fingerprint('create', 'domains/remote')


def test_real_repository_executor_round_trip(db_session):
    from datetime import datetime
    from uuid import uuid4
    from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowStepDb

    wid, now = str(uuid4()), datetime.now()
    db_session.add(ProcessWorkflowDb(
        id=wid, name='publication ' + wid, is_active=True, is_default=False,
        workflow_type='process', version=1, trigger_config=json.dumps({
            'type': 'before_create', 'entity_types': ['knowledge_publication'],
        }), created_at=now, updated_at=now,
    ))
    db_session.flush()
    db_session.add(WorkflowStepDb(
        id=str(uuid4()), workflow_id=wid, step_id='ok', name='Pass', step_type='pass',
        config='{}', order=0, created_at=now, updated_at=now,
    ))
    db_session.commit()
    gate = PublicationPolicy(db_session)
    plan = {'requester': 'owner@example.test', 'page': {'body': 'confirmed'}}
    ids = gate.request('create', 'pub', 'domains/remote', plan, plan['requester'])
    assert len(ids) == 1
    gate.ensure_approved('create', 'pub', 'domains/remote', plan, ids)
    plan['page']['body'] = 'changed'
    with pytest.raises(PublicationPolicyError):
        gate.ensure_approved('create', 'pub', 'domains/remote', plan, ids)
