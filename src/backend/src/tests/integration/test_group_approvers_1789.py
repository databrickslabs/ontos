"""A group as a workflow approver, as reported from the field (#1789), through the API.

The approver of the step is the group ``approvers``. In the workspace it has Ana as a
member and the group ``emea``, whose member is Ben (a nested group). Eve is in neither.
The callers' tokens name only their direct groups, and Ana's none at all (her SCIM read
failed): before, both got a 403 and saw nothing in the bell. Membership is now read in
the workspace (``GroupDirectory``), here the mock client's directory.

A refused request rolls back the test's transaction (``get_db`` rolls back on any
exception), so a test ends with its only refusal.
"""
import uuid
from unittest.mock import MagicMock

import pytest

from src.common.group_membership import GroupDirectory, set_group_directory
from src.common.mock_directory import MockDirectory

ADMIN = ('test@example.com', ['test_admins'])
# The group's direct member, whose token names no group
ANA = ('ana@example.com', [])
# A member of the nested group ``emea``: the token names ``emea`` only
BEN = ('ben@example.com', ['emea'])
# In neither group
EVE = ('eve@example.com', ['data-consumers'])

DIRECTORY = {
    'groups': [
        {'displayName': 'approvers', 'members': ['user:ana@example.com', 'group:emea']},
        {'displayName': 'emea', 'members': ['user:ben@example.com']},
        {'displayName': 'data-consumers', 'members': ['user:eve@example.com']},
    ],
}


@pytest.fixture
def workspace_directory():
    ws = MagicMock()
    MockDirectory(DIRECTORY).install(ws)
    set_group_directory(GroupDirectory(client_factory=lambda: ws))
    return ws


@pytest.fixture
def as_user(mock_test_user):
    def _switch(identity):
        email, groups = identity
        mock_test_user.email = email
        mock_test_user.username = email
        mock_test_user.user = email
        mock_test_user.groups = list(groups)
    yield _switch
    _switch(ADMIN)
    mock_test_user.username = 'test_user'
    mock_test_user.user = 'test_user'


def _paused_execution(client, as_user, approvers, require_all=False):
    as_user(ADMIN)
    response = client.post('/api/workflows', json={
        'name': f'Group approver {uuid.uuid4().hex[:8]}',
        'trigger': {'type': 'manual', 'entity_types': ['data_product']},
        'is_active': True,
        'steps': [
            {
                'step_id': 'approve', 'name': 'Approve', 'step_type': 'approval',
                'config': {'approvers': approvers, 'require_all': require_all},
                'on_pass': 'ok', 'on_fail': 'no',
            },
            {'step_id': 'ok', 'name': 'Approved', 'step_type': 'pass'},
            {'step_id': 'no', 'name': 'Rejected', 'step_type': 'fail'},
        ],
    })
    assert response.status_code == 200, response.text
    response = client.post(
        f"/api/workflows/{response.json()['id']}/execute",
        params={'entity_type': 'data_product', 'entity_id': str(uuid.uuid4())},
    )
    assert response.status_code == 200, response.text
    execution = response.json()
    assert execution['status'] == 'paused', execution
    return execution['id']


def _bell_approvals(client, as_user, identity, execution_id):
    """The open approvals of ``execution_id`` in the bell of ``identity``."""
    as_user(identity)
    response = client.get('/api/notifications')
    assert response.status_code == 200, response.text
    out = []
    for n in response.json():
        payload = n.get('action_payload') or {}
        if n.get('action_type') == 'workflow_approval' and payload.get('execution_id') == execution_id:
            out.append(n['recipient'])
    return out


def _decide(client, as_user, identity, execution_id, approved=True):
    as_user(identity)
    return client.post('/api/workflows/handle-approval', json={
        'execution_id': execution_id, 'approved': approved,
    })


class TestGroupApprover:
    def test_every_member_sees_the_approval_and_a_non_member_does_not(
        self, client, as_user, workspace_directory,
    ):
        execution_id = _paused_execution(client, as_user, 'group:approvers')

        # Stored with the group's workspace id (looked up when the workflow was saved)
        stored = 'group:approvers;id=g-approvers'
        assert _bell_approvals(client, as_user, ANA, execution_id) == [stored]
        assert _bell_approvals(client, as_user, BEN, execution_id) == [stored]
        assert _bell_approvals(client, as_user, EVE, execution_id) == []

    def test_a_nested_member_approves_and_the_bell_clears_for_all_members(
        self, client, as_user, db_session, workspace_directory,
    ):
        execution_id = _paused_execution(client, as_user, 'group:approvers')

        response = _decide(client, as_user, BEN, execution_id)

        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'succeeded'
        assert _bell_approvals(client, as_user, BEN, execution_id) == []
        assert _bell_approvals(client, as_user, ANA, execution_id) == []

    def test_a_member_whose_token_names_no_group_approves(
        self, client, as_user, workspace_directory,
    ):
        execution_id = _paused_execution(client, as_user, 'group:approvers')

        response = _decide(client, as_user, ANA, execution_id, approved=False)

        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'failed'

    def test_a_non_member_is_refused(self, client, as_user, workspace_directory):
        execution_id = _paused_execution(client, as_user, 'group:approvers')

        response = _decide(client, as_user, EVE, execution_id)

        assert response.status_code == 403, response.text

    def test_require_all_takes_one_decision_from_the_group(
        self, client, as_user, workspace_directory,
    ):
        """The group is one target: one member's decision fills it (#1119)."""
        execution_id = _paused_execution(
            client, as_user, 'group:approvers,eve@example.com', require_all=True,
        )

        first = _decide(client, as_user, BEN, execution_id)
        assert first.status_code == 200, first.text
        assert first.json()['status'] == 'paused'
        # The group's target is filled: no member is asked again, Eve still is
        assert _bell_approvals(client, as_user, ANA, execution_id) == []
        assert _bell_approvals(client, as_user, EVE, execution_id) == ['eve@example.com']

        second = _decide(client, as_user, EVE, execution_id)
        assert second.status_code == 200, second.text
        assert second.json()['status'] == 'succeeded'

    def test_without_the_workspace_only_the_token_counts(self, client, as_user):
        """The workspace can't be read (the tests' default directory): a member the
        token doesn't name is refused, it is not let through."""
        execution_id = _paused_execution(client, as_user, 'group:approvers')

        response = _decide(client, as_user, BEN, execution_id)

        assert response.status_code == 403, response.text


class TestTokenMembershipStillWorks:
    def test_a_member_named_by_the_token_approves_without_the_workspace(self, client, as_user):
        execution_id = _paused_execution(client, as_user, 'group:emea')

        response = _decide(client, as_user, BEN, execution_id)

        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'succeeded'


def _use_directory(ws_data):
    ws = MagicMock()
    MockDirectory(ws_data).install(ws)
    set_group_directory(GroupDirectory(client_factory=lambda: ws))
    return ws


class TestStableGroupIds:
    """Lars's decision on #1990: a stored group carries its workspace id and its IdP id;
    matching prefers the id and falls back to the name."""

    WITH_EXTERNAL_ID = {
        'groups': [
            {'id': '1001', 'externalId': '5f0c1d2e-0000-4000-8000-000000000001',
             'displayName': 'approvers', 'members': ['user:ana@example.com']},
            {'displayName': 'data-consumers', 'members': ['user:eve@example.com']},
        ],
    }

    def _workflow_approvers(self, client, workflow_id):
        response = client.get(f'/api/workflows/{workflow_id}')
        assert response.status_code == 200, response.text
        return next(s for s in response.json()['steps'] if s['step_id'] == 'approve')['config']['approvers']

    def test_the_workflow_stores_the_workspace_id_and_the_idp_id(self, client, as_user):
        _use_directory(self.WITH_EXTERNAL_ID)
        as_user(ADMIN)
        response = client.post('/api/workflows', json={
            'name': f'Stable ids {uuid.uuid4().hex[:8]}',
            'trigger': {'type': 'manual', 'entity_types': ['data_product']},
            'steps': [{
                'step_id': 'approve', 'name': 'Approve', 'step_type': 'approval',
                'config': {'approvers': 'requester,group:approvers,group:nobody'},
                'on_pass': 'ok', 'on_fail': 'no',
            }, {'step_id': 'ok', 'name': 'Ok', 'step_type': 'pass'},
               {'step_id': 'no', 'name': 'No', 'step_type': 'fail'}],
        })
        assert response.status_code == 200, response.text

        # A group the workspace doesn't have stays name-only
        assert self._workflow_approvers(client, response.json()['id']) == (
            'requester,group:approvers;id=1001;ext=5f0c1d2e-0000-4000-8000-000000000001,group:nobody'
        )

    def test_a_renamed_group_keeps_its_members_and_its_new_namesake_gets_nothing(
        self, client, as_user,
    ):
        _use_directory(DIRECTORY)
        execution_id = _paused_execution(client, as_user, 'group:approvers')

        # The group is renamed; a new group takes the old name, with Eve in it
        _use_directory({'groups': [
            {'id': 'g-approvers', 'displayName': 'approvers-emea',
             'members': ['user:ana@example.com', 'group:emea']},
            {'displayName': 'emea', 'members': ['user:ben@example.com']},
            {'id': 'g-new', 'displayName': 'approvers', 'members': ['user:eve@example.com']},
        ]})

        assert _bell_approvals(client, as_user, ANA, execution_id) == ['group:approvers;id=g-approvers']
        # Eve's token even names the new group: the id decides, not the name
        assert _bell_approvals(client, as_user, ('eve@example.com', ['approvers']), execution_id) == []
        response = _decide(client, as_user, BEN, execution_id)
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'succeeded'

    def test_the_namesake_is_refused_the_decision(self, client, as_user):
        _use_directory(DIRECTORY)
        execution_id = _paused_execution(client, as_user, 'group:approvers')
        _use_directory({'groups': [
            {'id': 'g-approvers', 'displayName': 'approvers-emea', 'members': ['user:ana@example.com']},
            {'id': 'g-new', 'displayName': 'approvers', 'members': ['user:eve@example.com']},
        ]})

        response = _decide(client, as_user, ('eve@example.com', ['approvers']), execution_id)

        assert response.status_code == 403, response.text

    def test_an_id_the_workspace_cannot_read_falls_back_to_the_name(self, client, as_user):
        _use_directory(DIRECTORY)
        execution_id = _paused_execution(client, as_user, 'group:approvers')
        # The workspace can't be read now: the token's group names decide
        set_group_directory(GroupDirectory(client_factory=_no_client))

        assert _bell_approvals(client, as_user, ('eve@example.com', ['approvers']), execution_id) == [
            'group:approvers;id=g-approvers',
        ]
        assert _bell_approvals(client, as_user, ANA, execution_id) == []

    def test_a_group_stored_by_its_name_only_still_matches_by_name(self, client, as_user):
        """Saved while the workspace couldn't resolve it: name-only, as before."""
        execution_id = _paused_execution(client, as_user, 'group:approvers')
        _use_directory(DIRECTORY)

        assert _bell_approvals(client, as_user, ANA, execution_id) == ['group:approvers']
        assert _bell_approvals(client, as_user, BEN, execution_id) == ['group:approvers']


def _no_client():
    raise RuntimeError('workspace unreachable')


class TestDeletedGroupAlertsTheAdmins:
    """Lars's decision on #1990: a deleted group stays fail closed, and the admins are
    told, once per step and group, in the bell and the audit trail."""

    @pytest.fixture
    def deleted_group(self, client, as_user, db_session):
        from sqlalchemy.orm import Session

        from src.common.gone_group_alerts import GoneGroupAlerts

        _use_directory(DIRECTORY)
        execution_id = _paused_execution(client, as_user, 'group:approvers')
        alerts = GoneGroupAlerts(session_factory=lambda: Session(
            bind=db_session.connection(), join_transaction_mode='create_savepoint',
        ))
        # The group is deleted; the directory reports it (here at once, not in the background)
        ws = MagicMock()
        MockDirectory({'groups': [
            {'displayName': 'emea', 'members': ['user:ben@example.com']},
            {'id': 'g-new', 'displayName': 'approvers', 'members': ['user:eve@example.com']},
        ]}).install(ws)
        set_group_directory(GroupDirectory(client_factory=lambda: ws, on_gone=alerts.report))
        return execution_id

    def _alerts(self, client, as_user):
        as_user(ADMIN)
        response = client.get('/api/notifications')
        assert response.status_code == 200, response.text
        return [n for n in response.json() if n.get('action_type') == 'workflow_group_gone']

    def test_the_admins_see_the_alert_once_and_the_audit_has_it(
        self, client, as_user, deleted_group,
    ):
        # Fail closed: nobody reaches it, not even the namesake
        assert _bell_approvals(client, as_user, ANA, deleted_group) == []
        assert _bell_approvals(client, as_user, ('eve@example.com', ['approvers']), deleted_group) == []

        [alert] = self._alerts(client, as_user)
        assert alert['type'] == 'warning'
        assert alert['action_payload']['group_id'] == 'g-approvers'
        assert alert['action_payload']['group_name'] == 'approvers'
        assert alert['action_payload']['step_id'] == 'approve'
        assert alert['action_payload']['pending_approvals'] == 1
        assert 'the group "approvers" (id g-approvers) no longer exists' in alert['description']
        assert alert['link'] == f"/workflows/{alert['action_payload']['workflow_id']}"

        # Every request checks the group again: still one alert
        for _ in range(3):
            _bell_approvals(client, as_user, ANA, deleted_group)
        assert len(self._alerts(client, as_user)) == 1

        response = client.get('/api/audit', params={
            'feature': 'process-workflows', 'action': 'APPROVER_GROUP_GONE',
        })
        assert response.status_code == 200, response.text
        [entry] = response.json()['items']
        assert entry['details']['group_id'] == 'g-approvers'
        assert 'pending approvals need reassigning' in entry['details']['message']

        # Last: a refusal rolls the test's transaction back
        assert _decide(client, as_user, BEN, deleted_group).status_code == 403

    def test_a_non_admin_does_not_see_the_alert(self, client, as_user, deleted_group):
        _bell_approvals(client, as_user, ANA, deleted_group)

        as_user(EVE)
        response = client.get('/api/notifications')
        assert response.status_code == 200, response.text
        assert [n for n in response.json() if n.get('action_type') == 'workflow_group_gone'] == []
