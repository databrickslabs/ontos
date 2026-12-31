"""A business-owner group with a nested group, as the approver of a workflow step
(#1795 with #1990), through the API.

The group ``contract-owners`` is the Data Owner of a data contract (#1795: stored by its
workspace id, looked up when it is assigned). In the workspace it has Ana as a member
and the group ``emea-owners``, whose members are Ben and the requester (a nested group).
The step's approvers are the contract's owners (``ContractApprover``): the group's
members are read through #1990's ``GroupDirectory``, by the stored id, nested groups
included. Ben may decide; the requester, a member too, may not.

A refused request rolls back the test's transaction (``get_db`` rolls back on any
exception), so a test ends with its only refusal.
"""
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest

from src.common.group_membership import GroupDirectory, set_group_directory
from src.common.mock_directory import MockDirectory
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.notifications import NotificationDb

WS = 'src.common.workspace_client.get_directory_lookup_client'

ADMIN = ('test@example.com', ['test_admins'])
# The requester: in the nested group, and an admin, so the request can be started
REQUESTER = ('req@example.com', ['test_admins'])
# A member of the nested group, whose token names no group
BEN = ('ben@example.com', [])

DIRECTORY = {
    'groups': [
        {'id': '7001', 'displayName': 'contract-owners',
         'members': ['user:ana@example.com', 'group:emea-owners']},
        {'id': '7002', 'displayName': 'emea-owners',
         'members': ['user:ben@example.com', 'user:req@example.com']},
        {'id': '7003', 'displayName': 'others', 'members': ['user:eve@example.com']},
    ],
}


@pytest.fixture
def workspace():
    ws = MagicMock()
    MockDirectory(DIRECTORY).install(ws)
    set_group_directory(GroupDirectory(client_factory=lambda: ws))
    with patch(WS, return_value=ws):
        yield ws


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


def _owner_role(db_session):
    role = (
        db_session.query(BusinessRoleDb).filter(BusinessRoleDb.name == 'Data Owner').one_or_none()
    )
    if role is None:
        role = BusinessRoleDb(id=uuid.uuid4(), name='Data Owner')
        db_session.add(role)
    role.status = 'active'
    db_session.commit()
    return role


def _paused_owner_approval(client, db_session, as_user):
    """A data contract owned by ``contract-owners``, and an execution started by the
    requester, paused at the owners' approval. Returns (contract id, execution id)."""
    as_user(ADMIN)
    contract_id = f'c-{uuid.uuid4().hex[:8]}'
    response = client.post('/api/business-owners', json={
        'object_type': 'data_contract', 'object_id': contract_id, 'principal_type': 'group',
        'group_name': 'contract-owners', 'role_id': str(_owner_role(db_session).id),
    })
    assert response.status_code in (200, 201), response.text
    response = client.post('/api/workflows', json={
        'name': f'Owner group approver {uuid.uuid4().hex[:8]}',
        'trigger': {'type': 'manual', 'entity_types': ['data_contract']},
        'is_active': True,
        'steps': [
            {
                'step_id': 'approve', 'name': 'Approve', 'step_type': 'approval',
                'config': {'approvers': 'ContractApprover'},
                'on_pass': 'ok', 'on_fail': 'no',
            },
            {'step_id': 'ok', 'name': 'Approved', 'step_type': 'pass'},
            {'step_id': 'no', 'name': 'Rejected', 'step_type': 'fail'},
        ],
    })
    assert response.status_code == 200, response.text
    workflow_id = response.json()['id']

    as_user(REQUESTER)
    response = client.post(
        f'/api/workflows/{workflow_id}/execute',
        params={'entity_type': 'data_contract', 'entity_id': contract_id},
    )
    assert response.status_code == 200, response.text
    execution = response.json()
    assert execution['status'] == 'paused', execution
    return contract_id, execution['id']


def _approval_recipients(db_session, execution_id):
    rows = db_session.query(NotificationDb).filter(
        NotificationDb.action_type == 'workflow_approval',
    ).all()
    out = []
    for row in rows:
        payload = row.action_payload
        if isinstance(payload, str):
            payload = json.loads(payload)
        if (payload or {}).get('execution_id') == execution_id:
            out.append(row.recipient)
    return sorted(out)


def _decide(client, as_user, identity, execution_id):
    as_user(identity)
    return client.post('/api/workflows/handle-approval', json={
        'execution_id': execution_id, 'approved': True,
    })


class TestNestedBusinessOwnerGroupApproves:
    def test_the_group_is_stored_by_its_workspace_id(
        self, client, db_session, as_user, workspace,
    ):
        contract_id, _ = _paused_owner_approval(client, db_session, as_user)

        row = db_session.query(BusinessOwnerDb).filter(
            BusinessOwnerDb.object_id == contract_id,
        ).one()
        assert (row.principal_type, row.group_id, row.user_email) == ('group', '7001', None)

    def test_a_member_of_the_nested_group_decides_and_the_requester_is_no_approver(
        self, client, db_session, as_user, workspace,
    ):
        _, execution_id = _paused_owner_approval(client, db_session, as_user)

        # The direct member and the nested group's member; not the requester
        assert _approval_recipients(db_session, execution_id) == [
            'ana@example.com', 'ben@example.com',
        ]
        response = _decide(client, as_user, BEN, execution_id)

        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'succeeded'

    def test_the_requester_in_the_nested_group_is_refused(
        self, client, db_session, as_user, workspace,
    ):
        _, execution_id = _paused_owner_approval(client, db_session, as_user)

        response = _decide(client, as_user, REQUESTER, execution_id)

        assert response.status_code == 403, response.text
        assert response.json()['detail']['code'] == 'own_owner_approval'
