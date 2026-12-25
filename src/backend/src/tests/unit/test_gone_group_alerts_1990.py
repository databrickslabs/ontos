"""The admins are told when a step's stored group id is gone (Lars's decision on #1990).

A stored group id the workspace answers NotFound for (a deleted group) stays fail
closed: it reaches nobody. The admins get one bell notification and the audit trail one
entry per workflow step and group, saying the group is gone and its pending approvals
need reassigning, with the workflow, the step, the group's name and the stored id.
"""
import json
import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from src.common.gone_group_alerts import (
    ALERT_ACTION_TYPE, AUDIT_ACTION, AUDIT_FEATURE, DESCRIPTION_KEY, TITLE_KEY,
    GoneGroupAlerts, find_gone_step_groups,
)
from src.common.group_membership import GroupDirectory
from src.common.mock_directory import MockDirectory
from src.db_models.audit_log import AuditLogDb
from src.db_models.notifications import NotificationDb
from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowExecutionDb, WorkflowStepDb
from src.db_models.settings import AppRoleDb

GONE = '1001'


@pytest.fixture
def sessions(db_session):
    """Sessions in the test's transaction (a commit releases a savepoint only)."""
    return lambda: Session(bind=db_session.connection(), join_transaction_mode='create_savepoint')


@pytest.fixture
def alerts(sessions):
    return GoneGroupAlerts(session_factory=sessions)


def _workflow(db, name='Product review', steps=(('approve', 'Approve', {'approvers': f'group:approvers;id={GONE}'}),)):
    workflow = ProcessWorkflowDb(
        id=str(uuid.uuid4()), name=name, trigger_config=json.dumps({'type': 'manual'}),
    )
    db.add(workflow)
    db.flush()
    for step_id, step_name, config in steps:
        db.add(WorkflowStepDb(
            id=str(uuid.uuid4()), workflow_id=workflow.id, step_id=step_id, name=step_name,
            step_type='approval', config=json.dumps(config),
        ))
    db.flush()
    return workflow


def _approval(db, workflow, step_id='approve', recipient=f'group:approvers;id={GONE}',
              status='paused', waiting_at=None, **extra):
    """An approval of a new execution of ``workflow`` (paused at ``step_id`` by default)."""
    execution = WorkflowExecutionDb(
        id=str(uuid.uuid4()), workflow_id=workflow.id, status=status,
        current_step_id=waiting_at or step_id, trigger_context='{}',
    )
    db.add(execution)
    db.add(NotificationDb(
        id=str(uuid.uuid4()), type='action_required', title='Approval Required',
        recipient=recipient, action_type='workflow_approval', read=False, can_delete=False,
        action_payload=json.dumps({
            'execution_id': execution.id, 'step_id': step_id,
            'workflow_id': workflow.id, 'workflow_name': workflow.name, **extra,
        }),
    ))
    db.flush()


def _alert_rows(db):
    db.expire_all()
    return db.query(NotificationDb).filter(NotificationDb.action_type == ALERT_ACTION_TYPE).all()


def _audit_rows(db):
    db.expire_all()
    return db.query(AuditLogDb).filter(
        AuditLogDb.feature == AUDIT_FEATURE, AuditLogDb.action == AUDIT_ACTION,
    ).all()


class TestTheAlert:
    def test_the_admins_get_a_notification_with_the_workflow_step_group_and_id(self, db_session, alerts):
        admin = AppRoleDb(id=str(uuid.uuid4()), name='Admin', assigned_groups='["admins"]')
        db_session.add(admin)
        workflow = _workflow(db_session)
        _approval(db_session, workflow)

        alerted = alerts.report(GONE)

        assert [(a.step_id, a.group_name, a.pending_approvals) for a in alerted] == [('approve', 'approvers', 1)]
        [row] = _alert_rows(db_session)
        assert row.recipient == 'Admin'
        assert row.recipient_role_id == admin.id
        assert row.type == 'warning'
        assert row.link == f'/workflows/{workflow.id}'
        assert row.title == 'Approver group no longer in the workspace'
        assert row.description == (
            'Workflow "Product review", step "Approve": the group "approvers" (id 1001) no '
            'longer exists in the workspace. Its pending approvals reach nobody and need '
            "reassigning: change the step's approvers, then decide or restart the waiting requests."
        )
        assert json.loads(row.data) == {'i18n': {
            'title': TITLE_KEY, 'description': DESCRIPTION_KEY,
            'params': {'workflow': 'Product review', 'step': 'Approve', 'group': 'approvers', 'groupId': '1001'},
        }}
        payload = json.loads(row.action_payload)
        assert payload['workflow_id'] == workflow.id
        assert (payload['step_id'], payload['group_name'], payload['group_id']) == ('approve', 'approvers', GONE)

    def test_the_audit_entry_says_the_group_is_gone_and_its_approvals_need_reassigning(
        self, db_session, alerts,
    ):
        workflow = _workflow(db_session)
        _approval(db_session, workflow)
        _approval(db_session, workflow)

        alerts.report(GONE)

        [entry] = _audit_rows(db_session)
        assert entry.username == 'system'
        assert entry.success is False
        details = entry.details
        assert details['message'] == (
            'The approver group "approvers" (id 1001) of step "Approve" in workflow '
            '"Product review" is no longer in the workspace: its pending approvals need reassigning.'
        )
        assert details['workflow_id'] == workflow.id
        assert details['workflow_name'] == 'Product review'
        assert (details['step_id'], details['step_name']) == ('approve', 'Approve')
        assert (details['group_name'], details['group_id']) == ('approvers', GONE)
        assert details['pending_approvals'] == 2
        assert details['found_in'] == ['config', 'approvals']

    def test_each_step_of_the_group_is_alerted(self, db_session, alerts):
        _workflow(db_session, steps=(
            ('approve', 'Approve', {'approvers': f'requester,group:approvers;id={GONE};ext=abc'}),
            ('tell', 'Tell', {'recipients': f'group:approvers;id={GONE}'}),
            ('other', 'Other', {'approvers': 'group:stewards;id=2002'}),
        ))

        alerts.report(GONE)

        assert sorted(json.loads(r.action_payload)['step_id'] for r in _alert_rows(db_session)) == ['approve', 'tell']
        assert len(_audit_rows(db_session)) == 2

    def test_a_step_known_only_by_its_pending_approvals(self, db_session, alerts):
        """The step's approvers were changed since: its waiting approvals still need
        reassigning."""
        workflow = _workflow(db_session, steps=(('approve', 'Approve', {'approvers': 'requester'}),))
        _approval(db_session, workflow)
        # Decided: not pending
        _approval(db_session, workflow, handled=True)

        [item] = alerts.report(GONE)

        assert (item.step_name, item.pending_approvals, item.sources) == ('Approve', 1, ['approvals'])

    def test_only_approvals_still_waiting_count(self, db_session, alerts):
        """A cancelled or finished execution, or one waiting at another step (an
        earlier round), has nothing waiting at this step."""
        workflow = _workflow(db_session)
        _approval(db_session, workflow)
        _approval(db_session, workflow, status='cancelled')
        _approval(db_session, workflow, status='failed')
        _approval(db_session, workflow, waiting_at='second-approval')

        [item] = alerts.report(GONE)

        assert item.pending_approvals == 1

    def test_a_step_with_only_dead_approvals_is_not_alerted(self, db_session, alerts):
        workflow = _workflow(db_session, steps=(('approve', 'Approve', {'approvers': 'requester'}),))
        _approval(db_session, workflow, status='cancelled')

        assert alerts.report(GONE) == []

    def test_a_list_of_principals(self, db_session, alerts):
        _workflow(db_session, steps=(('approve', 'Approve', {'approvers': ['requester', f'group:approvers;id={GONE}']}),))

        [item] = alerts.report(GONE)

        assert item.group_name == 'approvers'

    def test_the_admin_role_of_another_name(self, db_session, alerts):
        """No role is named Admin: the role flagged as the admins' gets it."""
        role = AppRoleDb(id=str(uuid.uuid4()), name='Platform Admins', is_admin=True, assigned_groups='["ops"]')
        db_session.add(role)
        _workflow(db_session)

        alerts.report(GONE)

        [row] = _alert_rows(db_session)
        assert (row.recipient, row.recipient_role_id) == ('Platform Admins', role.id)

    def test_a_name_with_an_escaped_comma_is_shown_decoded(self, db_session, alerts):
        _workflow(db_session, steps=(('approve', 'Approve', {'approvers': f'group:emea%2C north;id={GONE}'}),))

        [item] = alerts.report(GONE)

        assert item.group_name == 'emea, north'

    def test_only_that_id(self, db_session, alerts):
        """``;id=1001`` is also the start of ``;id=10011``: another group."""
        _workflow(db_session, steps=(('approve', 'Approve', {'approvers': 'group:big;id=10011'}),))

        assert alerts.report(GONE) == []
        assert _alert_rows(db_session) == []
        assert find_gone_step_groups(db_session, GONE) == []


class TestOncePerStepAndGroup:
    def test_a_second_report_alerts_nothing(self, db_session, alerts):
        _workflow(db_session)

        assert len(alerts.report(GONE)) == 1
        assert alerts.report(GONE) == []

        assert len(_alert_rows(db_session)) == 1
        assert len(_audit_rows(db_session)) == 1

    def test_nor_after_a_restart(self, db_session, sessions):
        """Another process (or a restart): the stored alert is what deduplicates."""
        _workflow(db_session)
        GoneGroupAlerts(session_factory=sessions).report(GONE)

        assert GoneGroupAlerts(session_factory=sessions).report(GONE) == []
        assert len(_alert_rows(db_session)) == 1

    def test_nor_after_the_admins_deleted_the_notification(self, db_session, sessions):
        """The audit entry stays: the step isn't alerted again on every request."""
        _workflow(db_session)
        GoneGroupAlerts(session_factory=sessions).report(GONE)
        for row in _alert_rows(db_session):
            db_session.delete(row)
        db_session.flush()

        assert GoneGroupAlerts(session_factory=sessions).report(GONE) == []
        assert len(_audit_rows(db_session)) == 1

    def test_a_new_step_of_the_same_group_is_still_alerted(self, db_session, sessions):
        _workflow(db_session)
        GoneGroupAlerts(session_factory=sessions).report(GONE)
        _workflow(db_session, name='Another')

        [item] = GoneGroupAlerts(session_factory=sessions).report(GONE)

        assert item.workflow_name == 'Another'

    def test_the_same_step_with_another_gone_group_is_alerted(self, db_session, alerts):
        _workflow(db_session, steps=(
            ('approve', 'Approve', {'approvers': f'group:approvers;id={GONE},group:legal;id=3003'}),
        ))

        assert len(alerts.report(GONE)) == 1
        assert len(alerts.report('3003')) == 1
        assert len(alerts.report(GONE)) == 0

    def test_another_process_alerting_first_wins(self, db_session, sessions, monkeypatch):
        """Two processes saw the NotFound at once: the alert's id is derived from the step
        and the group, so the second insert fails and is skipped."""
        from src.common import gone_group_alerts

        _workflow(db_session)
        GoneGroupAlerts(session_factory=sessions).report(GONE)
        # The second process checked before the first one committed
        monkeypatch.setattr(gone_group_alerts, '_audited_keys', lambda db, gid: set())
        monkeypatch.setattr(gone_group_alerts, '_alert_exists', lambda db, item: False)

        assert GoneGroupAlerts(session_factory=sessions).report(GONE) == []
        assert len(_alert_rows(db_session)) == 1
        assert len(_audit_rows(db_session)) == 1

    def test_a_group_no_step_uses_yet_is_looked_up_again(self, db_session, alerts):
        assert alerts.report(GONE) == []
        _workflow(db_session)

        assert len(alerts.report(GONE)) == 1

    def test_a_group_reported_again_soon_is_not_looked_up(self, db_session, sessions):
        alerts = GoneGroupAlerts(session_factory=sessions)
        factory = MagicMock(side_effect=sessions)
        alerts._session_factory = factory
        _workflow(db_session)

        alerts.report(GONE)
        calls = factory.call_count
        alerts.report(GONE)

        assert factory.call_count == calls

    def test_a_failure_is_tried_again_and_never_raises(self, db_session, sessions):
        calls = []

        def broken():
            calls.append(1)
            raise RuntimeError('db down')

        alerts = GoneGroupAlerts(session_factory=broken)
        assert alerts.report(GONE) == []
        assert alerts.report(GONE) == []
        assert len(calls) == 2


class TestTheDirectoryReportsIt:
    DATA = {'groups': [{'id': '2002', 'displayName': 'stewards', 'members': ['user:ana@example.com']}]}

    def _directory(self, reported):
        ws = MagicMock()
        MockDirectory(self.DATA).install(ws)
        return GroupDirectory(client_factory=lambda: ws, on_gone=reported.append)

    def test_a_not_found_id_is_reported_once_while_cached(self):
        reported = []
        directory = self._directory(reported)

        assert directory.id_verdict(['ana@example.com'], GONE) is False
        assert directory.id_verdict(['ana@example.com'], GONE) is False
        assert directory.members('approvers', GONE) is None

        assert reported == [GONE]

    def test_an_existing_or_unreadable_id_is_not_reported(self):
        reported = []
        directory = self._directory(reported)
        assert directory.id_verdict(['ana@example.com'], '2002') is True

        def unreachable():
            raise RuntimeError('workspace unreachable')

        down = GroupDirectory(client_factory=unreachable, on_gone=reported.append)
        assert down.id_verdict(['ana@example.com'], GONE) is None

        assert reported == []

    def test_a_failing_report_does_not_change_the_answer(self):
        def broken(_group_id):
            raise RuntimeError('boom')

        ws = MagicMock()
        MockDirectory(self.DATA).install(ws)
        directory = GroupDirectory(client_factory=lambda: ws, on_gone=broken)

        assert directory.id_verdict(['ana@example.com'], GONE) is False

    def test_the_apps_directory_reports_to_the_alerts(self, monkeypatch):
        from src.common import gone_group_alerts, group_membership

        submitted = []
        monkeypatch.setattr(gone_group_alerts, 'report_gone_group', submitted.append)
        group_membership.set_group_directory(None)
        try:
            directory = group_membership.get_group_directory()
            directory._on_gone(GONE)
            assert submitted == [GONE]
        finally:
            group_membership.set_group_directory(None)

    def test_the_hook_alerts_on_a_daemon_thread(self, db_session, sessions):
        import threading

        from src.common import gone_group_alerts

        _workflow(db_session)
        alerts = GoneGroupAlerts(session_factory=sessions)
        ran_on = []
        report = alerts.report
        alerts.report = lambda gid: (ran_on.append(threading.current_thread()), report(gid))[1]
        gone_group_alerts.set_gone_group_alerts(alerts)
        try:
            thread = gone_group_alerts.report_gone_group(GONE)
            thread.join(timeout=10)
        finally:
            gone_group_alerts.set_gone_group_alerts(None)

        assert ran_on == [thread]
        assert thread is not threading.current_thread() and thread.daemon
        assert len(_alert_rows(db_session)) == 1
