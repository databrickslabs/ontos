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

        assert _bell_approvals(client, as_user, ANA, execution_id) == ['group:approvers']
        assert _bell_approvals(client, as_user, BEN, execution_id) == ['group:approvers']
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
