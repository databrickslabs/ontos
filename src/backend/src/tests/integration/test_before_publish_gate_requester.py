"""The ``before_publish`` gates of an approved publish request run for its requester (#996).

For products and contracts alike: the gates evaluate as the requester, as if they had
published the entity themselves, not as the approver who decides the request. With no
request recorded, the approver publishes it themselves and the gates run for them.
"""
import json
import uuid
from unittest.mock import MagicMock

import pytest

from src.controller.change_log_manager import change_log_manager
from src.controller.workflows_manager import WorkflowsManager
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb
from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowExecutionDb
from src.models.process_workflows import (
    EntityType, ProcessWorkflowCreate, ScopeType, StepType, TriggerType, WorkflowScope,
    WorkflowStepCreate, WorkflowTrigger,
)

REQUESTER = 'requester@example.com'


def _drop_publish_gates(db):
    for row in db.query(ProcessWorkflowDb).all():
        if '"before_publish"' in (row.trigger_config or ''):
            db.delete(row)
    db.commit()


@pytest.fixture(autouse=True)
def no_leftover_gates(db_session):
    _drop_publish_gates(db_session)
    yield
    db_session.rollback()
    _drop_publish_gates(db_session)


def _gate(db, entity_type, *, approval=True):
    """A gate with an approval step, or one that passes at once (``approval=False``: a
    route's 409 rolls the request's writes back, the gate run included)."""
    step = WorkflowStepCreate(
        step_id='sign_off', name='Sign-off', step_type=StepType.APPROVAL,
        config={'approvers': 'cro@example.com'},
    ) if approval else WorkflowStepCreate(step_id='ok', name='OK', step_type=StepType.PASS)
    workflow = WorkflowsManager(db).create_workflow(ProcessWorkflowCreate(
        name=f'Pre-publish {uuid.uuid4().hex[:6]}',
        trigger=WorkflowTrigger(type=TriggerType.BEFORE_PUBLISH, entity_types=[entity_type]),
        scope=WorkflowScope(type=ScopeType.ALL),
        steps=[step],
    ))
    db.commit()
    return workflow


def _gate_user(db, workflow_id):
    """Who the gate's only run ran for: the trigger context's user and ``triggered_by``."""
    db.expire_all()
    (run,) = db.query(WorkflowExecutionDb).filter(
        WorkflowExecutionDb.workflow_id == workflow_id,
    ).all()
    return json.loads(run.trigger_context)['user_email'], run.triggered_by


def _product(db):
    row = DataProductDb(
        id=str(uuid.uuid4()), name=f'risk-{uuid.uuid4().hex[:6]}', version='1.0.0',
        status='active', api_version='v1.0.0', kind='DataProduct', publication_scope='none',
    )
    db.add(row)
    db.commit()
    return row


class TestProductPublishRequest:
    @staticmethod
    def _handle(client, product_id):
        return client.post(f'/api/data-products/{product_id}/handle-publish',
                           json={'approved': True, 'scope': 'organization'})

    def test_the_gates_run_for_the_requester(self, client, db_session):
        gate = _gate(db_session, EntityType.DATA_PRODUCT, approval=False)
        product = _product(db_session)
        change_log_manager.log_change_with_details(
            db_session, entity_type='data_product', entity_id=product.id,
            action='publication_requested', username=REQUESTER,
            details={'scope': 'organization', 'justification': 'Quarterly reporting'},
        )
        db_session.commit()

        response = self._handle(client, product.id)

        assert response.status_code == 200, response.text
        assert response.json()['publication_scope'] == 'organization'
        assert _gate_user(db_session, gate.id) == (REQUESTER, REQUESTER)

    def test_a_denied_request_is_no_longer_the_requester(self, client, db_session):
        from datetime import timedelta
        from src.db_models.change_log import ChangeLogDb

        gate = _gate(db_session, EntityType.DATA_PRODUCT, approval=False)
        product = _product(db_session)
        for action in ('publication_requested', 'publication_denied'):
            change_log_manager.log_change_with_details(
                db_session, entity_type='data_product', entity_id=product.id,
                action=action, username=REQUESTER if action.endswith('requested') else 'x',
                details={},
            )
        db_session.commit()
        requested, denied = (
            db_session.query(ChangeLogDb).filter(ChangeLogDb.entity_id == product.id,
                                                 ChangeLogDb.action == a).one()
            for a in ('publication_requested', 'publication_denied')
        )
        denied.timestamp = requested.timestamp + timedelta(minutes=1)
        db_session.commit()

        response = self._handle(client, product.id)

        assert response.status_code == 200, response.text
        assert _gate_user(db_session, gate.id) == ('test_user', 'test_user')

    def test_without_a_request_the_gates_run_for_the_approver(self, client, db_session):
        gate = _gate(db_session, EntityType.DATA_PRODUCT, approval=False)
        product = _product(db_session)

        response = self._handle(client, product.id)

        assert response.status_code == 200, response.text
        assert _gate_user(db_session, gate.id) == ('test_user', 'test_user')


class TestContractPublishRequest:
    def test_the_gates_run_for_the_requester(self, db_session):
        from src.common.workflow_triggers import PublishBlockedError
        from src.controller.data_contracts_manager import DataContractsManager

        gate = _gate(db_session, EntityType.DATA_CONTRACT)
        contract = DataContractDb(
            id=str(uuid.uuid4()), name=f'c-{uuid.uuid4().hex[:6]}', version='1.0.0',
            status='active', publication_scope='none',
        )
        db_session.add(contract)
        change_log_manager.log_change_with_details(
            db_session, entity_type='data_contract', entity_id=contract.id,
            action='publish_requested', username=REQUESTER,
            details={'requester_email': REQUESTER, 'requested_scope': 'organization'},
        )
        db_session.commit()

        with pytest.raises(PublishBlockedError):
            DataContractsManager(data_dir=None).handle_publish_response(
                db_session, MagicMock(), contract.id, 'approver@example.com', 'approve',
            )

        assert _gate_user(db_session, gate.id) == (REQUESTER, REQUESTER)


class TestWorkflowPublishStep:
    def test_the_gates_run_for_the_requester_not_the_reviewer(self, db_session):
        """An approved Publication Request Review resumes with the reviewer as the step's
        user; the gates still run for who asked (the trigger's user)."""
        from types import SimpleNamespace
        from src.common.workflow_executor import EntityActionStepHandler

        gate = _gate(db_session, EntityType.DATA_PRODUCT, approval=False)
        product = _product(db_session)
        context = SimpleNamespace(
            user_email='reviewer@example.com', entity_name=product.name,
            trigger_context=SimpleNamespace(user_email=REQUESTER, trigger_type='on_request_publish'),
        )

        refusal = EntityActionStepHandler(db_session, {'action': 'publish'})._publish_gates_refusal(
            'data_product', product.id, product, context,
        )

        assert refusal is None
        assert _gate_user(db_session, gate.id) == (REQUESTER, REQUESTER)


# --- R6: a decided request no longer names who the gates run for -------------------------


def _set_later(db, entity_id, earlier_action, later_action):
    """Put ``later_action``'s change-log entry a minute after ``earlier_action``'s."""
    from datetime import timedelta
    from src.db_models.change_log import ChangeLogDb

    earlier, later = (
        db.query(ChangeLogDb).filter(ChangeLogDb.entity_id == entity_id,
                                     ChangeLogDb.action == a).one()
        for a in (earlier_action, later_action)
    )
    later.timestamp = earlier.timestamp + timedelta(minutes=1)
    db.commit()


class TestAPublicationRequestIsClosedOnApproval:
    def test_an_approved_product_request_is_no_longer_open(self, client, db_session):
        """After its approval, a later handle-publish without a new request (the product was
        unpublished meanwhile) runs the gates for its approver, not the old requester."""
        from src.routes.data_product_routes import _open_publication_requester

        _gate(db_session, EntityType.DATA_PRODUCT, approval=False)
        product = _product(db_session)
        change_log_manager.log_change_with_details(
            db_session, entity_type='data_product', entity_id=product.id,
            action='publication_requested', username=REQUESTER, details={'scope': 'organization'},
        )
        db_session.commit()
        assert _open_publication_requester(change_log_manager, db_session, product.id) == REQUESTER

        response = client.post(f'/api/data-products/{product.id}/handle-publish',
                               json={'approved': True, 'scope': 'organization'})

        assert response.status_code == 200, response.text
        _set_later(db_session, product.id, 'publication_requested', 'publication_approved')
        assert _open_publication_requester(change_log_manager, db_session, product.id) is None


class TestContractRequestDeniedSince:
    def test_a_denied_contract_request_is_no_longer_the_requester(self, db_session):
        """As for a product: the latest request, denied since, runs the gates as the approver."""
        from src.common.workflow_triggers import PublishBlockedError
        from src.controller.data_contracts_manager import DataContractsManager

        gate = _gate(db_session, EntityType.DATA_CONTRACT)
        contract = DataContractDb(
            id=str(uuid.uuid4()), name=f'c-{uuid.uuid4().hex[:6]}', version='1.0.0',
            status='active', publication_scope='none',
        )
        db_session.add(contract)
        change_log_manager.log_change_with_details(
            db_session, entity_type='data_contract', entity_id=contract.id,
            action='publish_requested', username=REQUESTER,
            details={'requester_email': REQUESTER, 'requested_scope': 'organization'},
        )
        change_log_manager.log_change_with_details(
            db_session, entity_type='data_contract', entity_id=contract.id,
            action='publish_deny', username='approver@example.com',
            details={'approver_email': 'approver@example.com', 'decision': 'deny'},
        )
        db_session.commit()
        _set_later(db_session, contract.id, 'publish_requested', 'publish_deny')

        with pytest.raises(PublishBlockedError):
            DataContractsManager(data_dir=None).handle_publish_response(
                db_session, MagicMock(), contract.id, 'approver@example.com', 'approve',
            )

        assert _gate_user(db_session, gate.id) == ('approver@example.com', 'approver@example.com')


class TestContractRequestDeniedThenApproved:
    def test_the_requester_is_still_told_when_a_denied_request_is_approved(self, db_session):
        """Closing the decided request changes who the gates run for, not who is notified."""
        from src.controller.data_contracts_manager import DataContractsManager

        gate = _gate(db_session, EntityType.DATA_CONTRACT, approval=False)
        contract = DataContractDb(
            id=str(uuid.uuid4()), name=f'c-{uuid.uuid4().hex[:6]}', version='1.0.0',
            status='active', publication_scope='none',
        )
        db_session.add(contract)
        for action, user in (('publish_requested', REQUESTER), ('publish_deny', 'approver@example.com')):
            change_log_manager.log_change_with_details(
                db_session, entity_type='data_contract', entity_id=contract.id,
                action=action, username=user,
                details={'requester_email': REQUESTER, 'requested_scope': 'organization'},
            )
        db_session.commit()
        _set_later(db_session, contract.id, 'publish_requested', 'publish_deny')
        notifications = MagicMock()

        DataContractsManager(data_dir=None).handle_publish_response(
            db_session, notifications, contract.id, 'approver@example.com', 'approve',
        )

        assert _gate_user(db_session, gate.id) == ('approver@example.com', 'approver@example.com')
        recipients = [c.kwargs['notification'].recipient
                      for c in notifications.create_notification.call_args_list]
        assert REQUESTER in recipients
