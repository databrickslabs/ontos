"""The data contract write tools run the workflows and audit of the REST routes.

``POST /api/data-contracts``, ``PUT /api/data-contracts/{id}`` and ``DELETE
/api/data-contracts/{id}`` fire ``on_create``, ``on_update`` and ``on_delete`` once
the change succeeded (not blocking: a failing workflow doesn't undo the change),
and ``PUT`` first runs the blocking ``before_update`` gates (a failing gate
answers 400 and nothing is written). Each route writes its data-contracts audit
entry (CREATE / UPDATE / DELETE, and for ``change-status`` DEPRECATE / RETIRE /
CHANGE_STATUS).
The tools ``create_draft_data_contract``, ``update_data_contract`` and
``delete_data_contract`` do the same, for the caller, through Ask Ontos
(``ToolRegistry.execute``) and MCP (``check_tool_permission`` + ``tool.execute``,
as ``mcp_routes``). A status change goes through ``transition_status``: its
``before_status_change`` gates and ``on_status_change`` see the caller.
"""
import asyncio
import json
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from unittest.mock import MagicMock

from src.common.features import FeatureAccessLevel
from src.controller import audit_manager
from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb
from src.db_models.process_workflows import (
    ProcessWorkflowDb, WorkflowExecutionDb, WorkflowStepDb,
)
from src.tools.base import ToolCaller, ToolContext, check_tool_permission
from src.tools.registry import create_default_registry

# Spelled out so the tests run (and fail) on a tree without the constant.
UPDATE_BLOCKED_CODE = 'update_blocked'
RW = {'data-contracts': FeatureAccessLevel.READ_WRITE}
SUE = ToolCaller(email='sue@example.com', auth_path='test', permissions=RW)


def _ask_ontos(ctx, tool, args):
    return asyncio.run(create_default_registry().execute(tool, ctx, args))


def _mcp(ctx, tool, args):
    # What mcp_routes does for tools/call.
    impl = create_default_registry().get(tool)
    refusal = check_tool_permission(impl, ctx)
    return refusal or asyncio.run(impl.execute(ctx, **args))


PATHS = {'ask_ontos': _ask_ontos, 'mcp': _mcp}


@pytest.fixture(params=sorted(PATHS))
def run(request):
    return PATHS[request.param]


@pytest.fixture
def world(db_session, monkeypatch):
    """A published contract, the contract manager and the audit entries written."""
    # The audit entry is written in its own session: keep it off the test's.
    audit = []
    monkeypatch.setattr(audit_manager, 'log_system_action', lambda **kw: audit.append(kw))
    row = DataContractDb(
        id=str(uuid.uuid4()), name='Published contract', version='1.0.0', status='active',
    )
    db_session.add(row)
    db_session.commit()
    contracts = DataContractsManager(data_dir=Path('/tmp'))
    contracts._update_search_index = lambda *a, **k: None
    contracts._queue_delivery = lambda *a, **k: None
    return SimpleNamespace(db=db_session, row=row, contracts=contracts, audit=audit)


def _ctx(world, caller=SUE):
    return ToolContext(db=world.db, settings=MagicMock(), caller=caller,
                       data_contracts_manager=world.contracts)


def _workflow(db, trigger, *, step_type='pass', **trigger_extra):
    """An active workflow on ``trigger`` for data contracts, with one step."""
    now = datetime.utcnow()
    wf_id = str(uuid.uuid4())
    db.add(ProcessWorkflowDb(
        id=wf_id, name=f'{trigger} {wf_id[:6]}', description='test',
        trigger_config=json.dumps({'type': trigger, 'entity_types': ['data_contract'],
                                   **trigger_extra}),
        scope_config=json.dumps({'type': 'all'}), is_active=True, is_default=False,
        workflow_type='process', created_at=now, updated_at=now,
    ))
    db.flush()
    db.add(WorkflowStepDb(
        id=str(uuid.uuid4()), workflow_id=wf_id, step_id='only', name='Only step',
        step_type=step_type, config='{}', on_pass=None, on_fail=None, order=0,
        created_at=now, updated_at=now,
    ))
    db.commit()
    return wf_id


def _runs(db, wf_id):
    """(entity_id, trigger_type, triggered_by) of each execution of the workflow."""
    db.expire_all()
    rows = db.query(WorkflowExecutionDb).filter_by(workflow_id=wf_id).all()
    out = []
    for r in rows:
        context = json.loads(r.trigger_context or '{}')
        out.append((context.get('entity_id'), context.get('trigger_type'), r.triggered_by))
    return out


def _stored(world):
    world.db.expire_all()
    return world.db.get(DataContractDb, world.row.id)


def _actions(world):
    return [(e['action'], e['success']) for e in world.audit]


class TestOnTriggers:
    def test_create_fires_on_create(self, world, run):
        wf = _workflow(world.db, 'on_create')
        res = run(_ctx(world), 'create_draft_data_contract',
                  {'name': 'Chat contract', 'description': 'made by the assistant',
                   'domain': 'Sales'})
        assert res.success is True, res.error
        assert _runs(world.db, wf) == [(res.data['contract_id'], 'on_create', SUE.email)]

    def test_update_fires_on_update(self, world, run):
        wf = _workflow(world.db, 'on_update')
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed'})
        assert res.success is True, res.error
        assert _runs(world.db, wf) == [(world.row.id, 'on_update', SUE.email)]

    def test_delete_fires_on_delete(self, world, run):
        wf = _workflow(world.db, 'on_delete')
        res = run(_ctx(world), 'delete_data_contract', {'contract_id': world.row.id})
        assert res.success is True, res.error
        assert _runs(world.db, wf) == [(world.row.id, 'on_delete', SUE.email)]

    def test_a_status_change_alone_fires_on_status_change_not_on_update(self, world, run):
        on_update = _workflow(world.db, 'on_update')
        on_status = _workflow(world.db, 'on_status_change')
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'status': 'deprecated',
                   'deprecation_reason': 'Replaced'})
        assert res.success is True, res.error
        assert _runs(world.db, on_update) == []
        assert _runs(world.db, on_status) == [(world.row.id, 'on_status_change', SUE.email)]

    def test_a_failing_on_create_workflow_keeps_the_contract(self, world, run):
        # As the route: on_* workflows run after the change and don't undo it.
        wf = _workflow(world.db, 'on_create', step_type='fail')
        res = run(_ctx(world), 'create_draft_data_contract',
                  {'name': 'Kept contract', 'description': 'd', 'domain': 'Sales'})
        assert res.success is True, res.error
        assert len(_runs(world.db, wf)) == 1
        assert world.db.get(DataContractDb, res.data['contract_id']) is not None


class TestBlockingGates:
    def test_a_failing_before_update_gate_refuses_the_update(self, world, run):
        gate = _workflow(world.db, 'before_update', step_type='fail')
        on_update = _workflow(world.db, 'on_update')
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed'})
        assert res.success is False
        assert res.error_code == UPDATE_BLOCKED_CODE
        assert _runs(world.db, gate) == [(world.row.id, 'before_update', SUE.email)]
        assert _runs(world.db, on_update) == []
        stored = _stored(world)
        assert stored.description_purpose is None
        assert _actions(world) == [('UPDATE', False)]
        assert world.audit[0]['details']['error_code'] == UPDATE_BLOCKED_CODE

    def test_a_refused_update_with_a_status_writes_nothing(self, world, run):
        _workflow(world.db, 'before_update', step_type='fail')
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed',
                   'status': 'deprecated', 'deprecation_reason': 'Replaced'})
        assert res.error_code == UPDATE_BLOCKED_CODE
        stored = _stored(world)
        assert stored.status == 'active'
        assert stored.description_purpose is None

    def test_a_passing_before_update_gate_lets_the_update_through(self, world, run):
        gate = _workflow(world.db, 'before_update')
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed'})
        assert res.success is True, res.error
        assert _runs(world.db, gate) == [(world.row.id, 'before_update', SUE.email)]
        assert _stored(world).description_purpose == 'changed'

    def test_a_before_update_gate_that_raises_lets_the_update_through(
        self, world, run, monkeypatch
    ):
        # Fail-open (no gate is on_error: fail_closed), as PUT /data-contracts/{id}
        # (workflow-authoring-guide, #1103); the gate error is audited.
        import src.common.workflow_triggers as triggers

        def _boom(db):
            raise RuntimeError('registry down')

        monkeypatch.setattr(triggers, 'get_trigger_registry', _boom)
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed'})
        assert res.success is True, res.error
        assert _stored(world).description_purpose == 'changed'
        assert _actions(world) == [('GATE_ERROR', False), ('UPDATE', True)]

    def test_a_fail_closed_before_update_gate_that_raises_refuses_the_update(
        self, world, run, monkeypatch
    ):
        import src.common.workflow_triggers as triggers

        def _boom(db):
            raise RuntimeError('registry down')

        _workflow(world.db, 'before_update', on_error='fail_closed')
        monkeypatch.setattr(triggers, 'get_trigger_registry', _boom)
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed'})
        assert res.success is False
        assert res.error_code == 'update_gate_error'
        assert _stored(world).description_purpose is None
        assert _actions(world) == [('GATE_ERROR', False), ('UPDATE', False)]

    def test_a_domain_name_is_the_domain_id_a_gate_sees(self, world, run):
        # The tool sends a business-domain name; the manager stores its id. The gate
        # sees the domain as for PUT /data-contracts/{id} (domainId) and as the
        # compliance loader keys it (#1459): name under domain, id under domain_id
        from src.db_models.compliance import CompliancePolicyDb
        from src.db_models.data_domains import DataDomain

        name = f'Sales-{uuid.uuid4().hex[:6]}'
        domain = DataDomain(id=str(uuid.uuid4()), name=name, created_by='u@example.com')
        policy = CompliancePolicyDb(
            id=str(uuid.uuid4()), name='In Sales', is_active=True,
            rule=f"MATCH (c:data_contract) ASSERT c.domain = '{name}' "
                 f"AND c.domain_id = '{domain.id}'",
        )
        world.db.add_all([domain, policy])
        world.db.commit()
        gate = _workflow(world.db, 'before_update', step_type='policy_check')
        step = world.db.query(WorkflowStepDb).filter_by(workflow_id=gate).one()
        step.config = json.dumps({'policy_id': policy.id})
        world.db.commit()

        moved = run(_ctx(world), 'update_data_contract',
                    {'contract_id': world.row.id, 'domain': name})
        unknown = run(_ctx(world), 'update_data_contract',
                      {'contract_id': world.row.id, 'domain': 'No such domain'})

        assert moved.success is True, moved.error
        assert unknown.error_code == UPDATE_BLOCKED_CODE

    def _assign_tag_gate(self, world):
        """A before_update gate whose one step assigns the tag ``tool-ns/reviewed``."""
        from src.db_models.tags import TagDb, TagNamespaceDb

        namespace = TagNamespaceDb(name=f'tool-{uuid.uuid4().hex[:6]}')
        world.db.add(namespace)
        world.db.flush()
        tag = TagDb(name='reviewed', namespace_id=namespace.id, status='active')
        world.db.add(tag)
        gate = _workflow(world.db, 'before_update', step_type='assign_tag')
        step = world.db.query(WorkflowStepDb).filter_by(workflow_id=gate).one()
        step.config = json.dumps({'key': f'{namespace.name}/reviewed', 'value': 'yes'})
        world.db.commit()
        return tag.id

    def test_the_update_writes_the_tag_of_a_passed_gate(self, world, run):
        from src.db_models.tags import EntityTagAssociationDb

        tag_id = self._assign_tag_gate(world)
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed'})

        assert res.success is True, res.error
        world.db.expire_all()
        assert [a.assigned_value for a in world.db.query(EntityTagAssociationDb).filter_by(
            entity_id=world.row.id, tag_id=tag_id,
        )] == ['yes']

    def test_a_gate_tag_that_cannot_be_written_refuses_the_update(
        self, world, run, monkeypatch
    ):
        # Whatever the gate's on_error (fail_open here): before, the failed write
        # counted as a gate error, and fail_open let the update through without it
        from src.controller.tags_manager import TagsManager

        self._assign_tag_gate(world)

        def broken(self, db, **kwargs):
            raise RuntimeError('tag table down')

        monkeypatch.setattr(TagsManager, 'add_tag_to_entity', broken)
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'description': 'changed'})

        # (the manager rolls the update back, with the test's shared session)
        assert res.success is False
        assert res.error_code == 'update_gate_tag_write_failed'

    def test_a_failed_field_update_leaves_the_status_unchanged(self, world, run, monkeypatch):
        # The status change is written after the gated field update: before, the tool
        # committed the transition first, so a refused or failed update left it done
        transitions = []
        monkeypatch.setattr(
            DataContractsManager, 'transition_status',
            lambda self, **kwargs: transitions.append(kwargs['new_status']),
        )

        def failing(self, **kwargs):
            raise RuntimeError('update failed')

        monkeypatch.setattr(DataContractsManager, 'update_contract_with_relations', failing)
        res = run(_ctx(world), 'update_data_contract', {
            'contract_id': world.row.id, 'description': 'changed', 'status': 'deprecated',
            'deprecation_reason': 'Replaced',
        })

        assert res.success is False
        assert transitions == []

    def test_a_status_change_with_fields_is_written_after_them(self, world, run):
        res = run(_ctx(world), 'update_data_contract', {
            'contract_id': world.row.id, 'description': 'changed', 'status': 'deprecated',
            'deprecation_reason': 'Replaced',
        })

        assert res.success is True, res.error
        stored = _stored(world)
        assert (stored.description_purpose, stored.status) == ('changed', 'deprecated')

    def test_a_blocked_status_change_with_fields_writes_nothing(self, world, run):
        status_gate = _workflow(world.db, 'before_status_change', step_type='fail',
                                from_status='active', to_status='deprecated')
        update_gate = _workflow(world.db, 'before_update')
        on_update = _workflow(world.db, 'on_update')
        res = run(_ctx(world), 'update_data_contract', {
            'contract_id': world.row.id, 'description': 'changed', 'status': 'deprecated',
            'deprecation_reason': 'Replaced',
        })

        # The status gates run before the fields are written. Before, the fields
        # were committed (and on_update fired) before the status change was refused
        assert res.success is False
        assert res.error_code == 'status_change_blocked'
        stored = _stored(world)
        assert (stored.description_purpose, stored.status) == (None, 'active')
        assert len(_runs(world.db, status_gate)) == 1
        assert _runs(world.db, update_gate) == []
        assert _runs(world.db, on_update) == []
        assert _actions(world) == [('DEPRECATE', False)]

    def test_a_status_change_with_fields_runs_its_gates_once(self, world, run):
        status_gate = _workflow(world.db, 'before_status_change',
                                from_status='active', to_status='deprecated')
        res = run(_ctx(world), 'update_data_contract', {
            'contract_id': world.row.id, 'description': 'changed', 'status': 'deprecated',
            'deprecation_reason': 'Replaced',
        })

        assert res.success is True, res.error
        assert len(_runs(world.db, status_gate)) == 1
        assert _actions(world) == [('UPDATE', True), ('DEPRECATE', True)]

    @staticmethod
    def _open_request(world):
        from src.controller.change_log_manager import change_log_manager
        from src.controller.certified_deprecation_guard import (
            pending_request_id, request_is_closed,
        )

        change_log_manager.log_change_with_details(
            world.db, entity_type='data_contract', entity_id=world.row.id,
            action='status_change_requested', username='requester@example.com',
            details={'request_id': 'r1', 'from_status': 'active', 'target_status': 'deprecated'},
        )
        assert pending_request_id(world.db, 'data_contract', world.row.id) == 'r1'
        # Closed, not only no longer pending (a request stops pending once the status moved)
        return lambda: request_is_closed(world.db, 'data_contract', world.row.id, 'r1')

    def test_a_status_change_with_fields_closes_the_open_requests(self, world, run):
        closed = self._open_request(world)
        res = run(_ctx(world), 'update_data_contract', {
            'contract_id': world.row.id, 'description': 'changed', 'status': 'deprecated',
            'deprecation_reason': 'Replaced',
        })

        # The status write closes them (its gates ran before the fields, gates_checked)
        assert res.success is True, res.error
        assert closed() is True

    def test_a_blocked_status_change_with_fields_keeps_the_open_requests(self, world, run):
        closed = self._open_request(world)
        _workflow(world.db, 'before_status_change', step_type='fail',
                  from_status='active', to_status='deprecated')
        res = run(_ctx(world), 'update_data_contract', {
            'contract_id': world.row.id, 'description': 'changed', 'status': 'deprecated',
            'deprecation_reason': 'Replaced',
        })

        assert res.error_code == 'status_change_blocked'
        assert closed() is False

    def test_run_update_gates_returns_pass_when_the_registry_raises(self, world, monkeypatch):
        import src.common.workflow_triggers as triggers

        class _Registry:
            def before_update(self, **kwargs):
                raise RuntimeError('gate crashed')

        monkeypatch.setattr(triggers, 'get_trigger_registry', lambda db: _Registry())
        assert world.contracts.run_update_gates(
            world.db, world.row, {'description': 'x'}, SUE.email
        ) == (True, [])

    def test_a_status_change_alone_runs_no_before_update_gate(self, world, run):
        # As change-status, which runs the before_status_change gates only.
        gate = _workflow(world.db, 'before_update', step_type='fail')
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'status': 'deprecated',
                   'deprecation_reason': 'Replaced'})
        assert res.success is True, res.error
        assert _runs(world.db, gate) == []

    def test_a_before_status_change_gate_sees_the_caller(self, world, run):
        gate = _workflow(world.db, 'before_status_change', step_type='fail',
                         from_status='active', to_status='deprecated')
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'status': 'deprecated',
                   'deprecation_reason': 'Replaced'})
        assert res.success is False
        assert res.error_code == 'status_change_blocked'
        assert _runs(world.db, gate) == [(world.row.id, 'before_status_change', SUE.email)]
        assert _stored(world).status == 'active'


class TestAuditAndCaller:
    def test_a_create_is_audited_and_owned_by_the_caller(self, world, run):
        res = run(_ctx(world), 'create_draft_data_contract',
                  {'name': 'Chat contract', 'description': 'd', 'domain': 'Sales'})
        assert res.success is True, res.error
        cid = res.data['contract_id']
        world.db.expire_all()
        created = world.db.get(DataContractDb, cid)
        # As POST /data-contracts: the creator owns the personal draft.
        assert created.draft_owner_id == SUE.email
        assert created.created_by == SUE.email
        assert _actions(world) == [('CREATE', True)]
        entry = world.audit[0]
        assert entry['username'] == SUE.email
        assert entry['feature'] == 'data-contracts'
        assert entry['details']['created_resource_id'] == cid
        assert entry['details']['params'] == {'contract_name': 'Chat contract'}
        assert entry['details']['tool_name'] == 'create_draft_data_contract'
        assert entry['details']['auth_path'] == 'test'

    def test_an_update_is_audited_and_names_the_caller(self, world, run):
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'domain': 'Finance'})
        assert res.success is True, res.error
        assert _stored(world).updated_by == SUE.email
        assert _actions(world) == [('UPDATE', True)]
        assert world.audit[0]['username'] == SUE.email
        assert world.audit[0]['details']['updated_resource_id'] == world.row.id

    def test_a_deprecation_is_audited_as_deprecate_with_its_details(self, world, run):
        # As POST /data-contracts/{id}/change-status.
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'status': 'deprecated',
                   'deprecation_reason': 'Replaced'})
        assert res.success is True, res.error
        assert _stored(world).updated_by == SUE.email
        assert _actions(world) == [('DEPRECATE', True)]
        details = world.audit[0]['details']
        assert (details['contract_id'], details['from'], details['to']) == (
            world.row.id, 'active', 'deprecated')
        assert details['deprecation_reason'] == 'Replaced'
        assert details['sunset_date'] is None
        assert details['replacement_contract_id'] is None

    def test_a_retirement_is_audited_as_retire(self, world, run):
        world.row.status = 'deprecated'
        world.db.commit()
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'status': 'retired'})
        assert res.success is True, res.error
        assert _actions(world) == [('RETIRE', True)]
        details = world.audit[0]['details']
        assert (details['from'], details['to']) == ('deprecated', 'retired')
        assert 'deprecation_reason' not in details

    def test_any_other_status_change_is_audited_as_change_status(self, world, run):
        world.row.status = 'draft'
        world.row.draft_owner_id = SUE.email
        world.db.commit()
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'status': 'proposed'})
        assert res.success is True, res.error
        assert _actions(world) == [('CHANGE_STATUS', True)]

    def test_a_delete_is_audited_and_names_the_caller(self, world, run, monkeypatch):
        seen = {}
        delete = world.contracts.delete_contract_from_db

        def _delete(db, contract_id, current_user=None):
            seen['user'] = current_user
            return delete(db=db, contract_id=contract_id, current_user=current_user)

        monkeypatch.setattr(world.contracts, 'delete_contract_from_db', _delete)
        res = run(_ctx(world), 'delete_data_contract', {'contract_id': world.row.id})
        assert res.success is True, res.error
        assert seen['user'] == SUE.email
        assert _actions(world) == [('DELETE', True)]
        assert world.audit[0]['username'] == SUE.email
        assert world.audit[0]['details']['deleted_resource_id_attempted'] == world.row.id


def test_the_update_schema_lists_retired_as_a_status():
    # A deprecated contract retires through change-status, so the tool offers it.
    from src.tools.registry import create_default_registry
    status = create_default_registry().get('update_data_contract').parameters['status']
    assert 'enum' not in status  # any stage key of the group (#1213)
    assert 'retired' in status['description']


class TestARefusedStatusChangeNamesTheNextMove:
    """A status change the contract lifecycle doesn't allow is refused with a coded
    error that names the move starting a legal path, and the attempt is audited."""

    def test_a_draft_contract_to_active_is_refused_and_names_the_review_move(self, world, run):
        draft = DataContractDb(id=str(uuid.uuid4()), name='Draft contract', version='0.1.0',
                               status='draft', draft_owner_id=SUE.email)
        world.db.add(draft)
        world.db.commit()
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': draft.id, 'status': 'active'})
        assert res.success is False
        assert res.error_code == 'agent_status_change_requires_ui'
        assert "set status 'proposed' (the submit_review action)" in res.error
        world.db.expire_all()
        assert world.db.get(DataContractDb, draft.id).status == 'draft'
        assert _actions(world) == [('CHANGE_STATUS', False)]
        assert world.audit[0]['username'] == SUE.email
        assert world.audit[0]['details']['contract_id'] == draft.id

    def test_an_agent_approves_a_contract_but_does_not_publish_it(self, world, run):
        """A move into an active-category stage is the UI's (#1121)."""
        review = DataContractDb(id=str(uuid.uuid4()), name='Review contract', version='0.1.0',
                                status='under_review', draft_owner_id=SUE.email)
        world.db.add(review)
        world.db.commit()
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': review.id, 'status': 'approved'})
        assert res.success is True, res.error
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': review.id, 'status': 'active'})
        assert res.success is False
        assert res.error_code == 'agent_status_change_requires_ui'
        world.db.expire_all()
        assert world.db.get(DataContractDb, review.id).status == 'approved'
        assert _actions(world) == [('CHANGE_STATUS', True), ('CHANGE_STATUS', False)]

    def test_a_field_update_of_a_contract_leaves_its_status_alone(self, world, run):
        draft = DataContractDb(id=str(uuid.uuid4()), name='Draft contract', version='0.1.0',
                               status='draft', draft_owner_id=SUE.email)
        world.db.add(draft)
        world.db.commit()
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': draft.id, 'domain': 'Finance'})
        assert res.success is True, res.error
        world.db.expire_all()
        assert world.db.get(DataContractDb, draft.id).status == 'draft'
        assert _actions(world) == [('UPDATE', True)]

    def test_a_refused_move_into_a_custom_deprecated_stage_is_audited_as_deprecate(
            self, world, run):
        """The audit action follows the target's Stage Category, as transition_status."""
        from src.controller.lifecycle_service import lifecycle_service

        def stage(key, category, order):
            return {'key': key, 'label': key.title(), 'category': category, 'color': None,
                    'order': order, 'is_initial': order == 0}

        keys = [('draft', 'draft'), ('live', 'active'), ('sunset', 'deprecated'),
                ('gone', 'retired')]
        lifecycle_service.invalidate()
        try:
            group = lifecycle_service.save_group(world.db, {
                'name': 'Sunset', 'description': None, 'entity_type': 'data_contract',
                'is_default_for_type': False,
                'stages': [stage(k, c, i) for i, (k, c) in enumerate(keys)],
                'transitions': [{'from_key': a, 'to_key': b} for a, b in
                                [('draft', 'live'), ('live', 'sunset'), ('sunset', 'gone')]],
            }, 'admin')
            draft = DataContractDb(id=str(uuid.uuid4()), name='Custom', version='0.1.0',
                                   status='draft', draft_owner_id=SUE.email,
                                   lifecycle_stage_group_id=group.id)
            world.db.add(draft)
            world.db.commit()
            res = run(_ctx(world), 'update_data_contract',
                      {'contract_id': draft.id, 'status': 'sunset'})
            assert res.error_code == 'invalid_status_transition'
            assert _actions(world) == [('DEPRECATE', False)]
        finally:
            lifecycle_service.invalidate()

    @pytest.mark.parametrize('target', ['live', 'live_eu'])
    def test_an_agent_cannot_move_a_contract_into_any_active_stage(self, world, run, target):
        """Every active-category stage is refused, not only the first (#1121): with
        ``rev -> live`` and ``rev -> live_eu``, both are the UI's."""
        from src.controller.lifecycle_service import lifecycle_service

        def stage(key, category, order):
            return {'key': key, 'label': key.title(), 'category': category, 'color': None,
                    'order': order, 'is_initial': order == 0}

        keys = [('draft', 'draft'), ('rev', 'review'), ('live', 'active'),
                ('live_eu', 'active'), ('gone', 'retired')]
        moves = [('draft', 'rev'), ('rev', 'live'), ('rev', 'live_eu'), ('live', 'gone'),
                 ('live_eu', 'gone')]
        lifecycle_service.invalidate()
        try:
            group = lifecycle_service.save_group(world.db, {
                'name': 'Two release stages', 'description': None,
                'entity_type': 'data_contract', 'is_default_for_type': False,
                'stages': [stage(k, c, i) for i, (k, c) in enumerate(keys)],
                'transitions': [{'from_key': a, 'to_key': b} for a, b in moves],
            }, 'admin')
            contract = DataContractDb(id=str(uuid.uuid4()), name='Custom', version='0.1.0',
                                      status='rev', draft_owner_id=SUE.email,
                                      lifecycle_stage_group_id=group.id)
            world.db.add(contract)
            world.db.commit()
            res = run(_ctx(world), 'update_data_contract',
                      {'contract_id': contract.id, 'status': target})
            assert res.success is False
            assert res.error_code == 'agent_status_change_requires_ui'
            world.db.expire_all()
            assert world.db.get(DataContractDb, contract.id).status == 'rev'
            assert _actions(world) == [('CHANGE_STATUS', False)]
        finally:
            lifecycle_service.invalidate()

    def test_an_agent_cannot_reactivate_a_deprecated_contract(self, world, run):
        deprecated = DataContractDb(id=str(uuid.uuid4()), name='Old contract', version='1.0.0',
                                    status='deprecated')
        world.db.add(deprecated)
        world.db.commit()
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': deprecated.id, 'status': 'active'})
        assert res.success is False
        assert res.error_code == 'agent_status_change_requires_ui'
        world.db.expire_all()
        assert world.db.get(DataContractDb, deprecated.id).status == 'deprecated'
        assert _actions(world) == [('CHANGE_STATUS', False)]

    def test_a_target_no_path_leads_to_is_an_invalid_transition(self, world, run):
        retired = DataContractDb(id=str(uuid.uuid4()), name='Gone', version='1.0.0',
                                 status='retired', draft_owner_id=SUE.email)
        world.db.add(retired)
        world.db.commit()
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': retired.id, 'status': 'active'})
        assert res.success is False
        assert res.error_code == 'invalid_status_transition'
        assert "No allowed path leads from 'retired' to 'active'." in res.error

    def test_a_padded_status_equal_to_the_current_one_is_no_change(self, world, run):
        res = run(_ctx(world), 'update_data_contract',
                  {'contract_id': world.row.id, 'status': ' active ', 'domain': 'Finance'})
        assert res.success is True, res.error
        world.db.expire_all()
        assert world.db.get(DataContractDb, world.row.id).status == 'active'
        assert _actions(world) == [('UPDATE', True)]
