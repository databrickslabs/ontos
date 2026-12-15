"""POST /data-contracts/{id}/handle-deploy records the decision and deploys nothing
(#1151 item 1). Only an approver of the deployment request decides it.

A refused request rolls back the test's transaction (``get_db`` rolls back on
any exception), so a test ends with its refusal."""
import json
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from src.db_models.notifications import NotificationDb


def _contract_id(
    client: TestClient, db_session=None, recipient='Admin', role_id=None,
    requester='req@example.com',
) -> str:
    """A contract with a pending deployment request of ``requester`` addressed
    to ``recipient`` (the request route addresses the Admin role)."""
    response = client.post('/api/data-contracts', json={
        'name': 'Deploy Route Contract', 'version': '1.0.0', 'status': 'draft',
        'owner': 'test@example.com',
    })
    assert response.status_code == 200, response.text
    contract_id = response.json()['id']
    if db_session is not None:
        db_session.add(NotificationDb(
            id=str(uuid.uuid4()), type='action_required', title='Contract Deployment Request',
            recipient=recipient, recipient_role_id=role_id, created_at=datetime.utcnow(),
            action_type='handle_deploy_request', can_delete=False, read=False,
            action_payload=json.dumps({
                'contract_id': contract_id, 'requester_email': requester,
            }),
        ))
        db_session.commit()
    return contract_id


@pytest.fixture
def as_user(mock_test_user):
    def _switch(email, groups):
        mock_test_user.email = email
        mock_test_user.username = email
        mock_test_user.user = email
        mock_test_user.groups = list(groups)
    yield _switch
    _switch('test@example.com', ['test_admins'])
    mock_test_user.username = 'test_user'
    mock_test_user.user = 'test_user'


def _decide(client, contract_id):
    return client.post(
        f'/api/data-contracts/{contract_id}/handle-deploy', json={'decision': 'approve'},
    )


# A Data Producer (data-contracts read/write), not an admin
EDITOR = ('pat@example.com', ['data-producers'])


class TestDeployApprover:
    def test_an_editor_who_is_no_approver_is_refused(self, client, db_session, as_user):
        contract_id = _contract_id(client, db_session)
        as_user(*EDITOR)

        response = _decide(client, contract_id)

        assert response.status_code == 403, response.text
        assert response.json()['detail']['code'] == 'deploy_request_not_an_approver'

    def test_an_admin_decides_the_request_to_the_admin_role(self, client, db_session):
        contract_id = _contract_id(client, db_session)

        assert _decide(client, contract_id).status_code == 200

    def test_without_a_request_nobody_decides(self, client):
        response = _decide(client, _contract_id(client))

        assert response.status_code == 403, response.text

    def test_a_request_is_decided_once(self, client, db_session):
        contract_id = _contract_id(client, db_session)
        assert _decide(client, contract_id).status_code == 200
        db_session.expire_all()
        payload = json.loads(db_session.query(NotificationDb).filter_by(
            action_type='handle_deploy_request',
        ).one().action_payload)
        assert (payload['handled'], payload['decision']) == (True, 'approve')

        again = client.post(
            f'/api/data-contracts/{contract_id}/handle-deploy', json={'decision': 'deny'},
        )

        assert again.status_code == 409, again.text
        assert again.json()['detail']['code'] == 'deploy_request_already_decided'

    def test_of_two_decisions_together_the_second_gets_409(self, client, db_session):
        """Another approver decides between this call's check and its write
        (#1309 review): the write re-checks under the row lock and refuses."""
        from unittest.mock import patch
        from src.controller.data_contracts_manager import DataContractsManager

        contract_id = _contract_id(client, db_session)
        check = DataContractsManager.deploy_request_access

        def check_then_another_decides(manager, db, notifications, cid, user_info):
            access = check(manager, db, notifications, cid, user_info)
            manager.handle_deploy_response(
                db=db, notifications_manager=notifications, contract_id=cid,
                approver_email='other@example.com', decision='deny',
            )
            db.commit()
            return access

        with patch.object(DataContractsManager, 'deploy_request_access',
                          check_then_another_decides):
            response = _decide(client, contract_id)

        assert response.status_code == 409, response.text
        assert response.json()['detail']['code'] == 'deploy_request_already_decided'


    def test_a_request_a_workflow_handles_is_decided_by_the_workflow(self, client, db_session):
        """Only a workflow approval notification: even an admin is refused here."""
        contract_id = _contract_id(client)
        db_session.add(NotificationDb(
            id=str(uuid.uuid4()), type='action_required', title='Approval Required',
            recipient='Admin', created_at=datetime.utcnow(), action_type='workflow_approval',
            can_delete=False, read=False, action_payload=json.dumps({
                'execution_id': str(uuid.uuid4()), 'entity_type': 'data_contract',
                'entity_id': contract_id, 'contract_id': contract_id,
            }),
        ))
        db_session.commit()

        response = _decide(client, contract_id)

        assert response.status_code == 403, response.text
        assert response.json()['detail']['code'] == 'deploy_request_not_an_approver'

    def test_a_member_of_a_recipient_group_decides(self, client, db_session, as_user):
        contract_id = _contract_id(client, db_session, recipient='group:release-managers')
        as_user('rita@example.com', ['data-producers', 'release-managers'])

        assert _decide(client, contract_id).status_code == 200

    def test_a_member_of_a_recipient_role_decides(self, client, db_session, as_user):
        from src.db_models.settings import AppRoleDb

        role = db_session.query(AppRoleDb).filter(AppRoleDb.name == 'Data Producer').one()
        contract_id = _contract_id(client, db_session, recipient=role.name, role_id=role.id)
        as_user(*EDITOR)

        assert _decide(client, contract_id).status_code == 200


def test_execute_deployment_is_accepted_and_answered_with_a_warning(
    client: TestClient, db_session,
):
    contract_id = _contract_id(client, db_session)

    response = client.post(
        f'/api/data-contracts/{contract_id}/handle-deploy',
        json={'decision': 'approve', 'execute_deployment': True},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body['message'] == "Deploy decision 'approve' recorded successfully"
    assert [w['code'] for w in body['warnings']] == ['deployment_not_available']
    assert 'job_id' not in body


def test_an_approval_without_the_flag_has_no_warning(client: TestClient, db_session):
    contract_id = _contract_id(client, db_session)

    response = client.post(
        f'/api/data-contracts/{contract_id}/handle-deploy', json={'decision': 'approve'},
    )

    assert response.status_code == 200, response.text
    assert 'warnings' not in response.json()


def test_the_openapi_description_says_the_flag_is_ignored(client: TestClient):
    schema = client.get('/openapi.json').json()
    field = schema['components']['schemas']['HandleDeployPayload']['properties'][
        'execute_deployment'
    ]
    assert field['description'].startswith('Ignored.')


# --- Own request: only admins waive separation of duties (#1693) ---


def _decide_audited(client, contract_id, decision='approve'):
    """The decision and the details of its DEPLOY_* audit entry (None without one)."""
    from unittest.mock import patch
    from src.controller.audit_manager import AuditManager

    with patch.object(AuditManager, 'log_action') as log_action:
        response = client.post(
            f'/api/data-contracts/{contract_id}/handle-deploy', json={'decision': decision},
        )
    details = [
        c.kwargs['details'] for c in log_action.call_args_list
        if str(c.kwargs.get('action', '')).startswith('DEPLOY_')
    ]
    return response, (details[0] if details else None)


def _decision_change(db_session, contract_id, decision='approve'):
    from src.db_models.change_log import ChangeLogDb

    db_session.expire_all()
    [row] = db_session.query(ChangeLogDb).filter(
        ChangeLogDb.entity_type == 'data_contract', ChangeLogDb.entity_id == contract_id,
        ChangeLogDb.action == f'deploy_{decision}',
    ).all()
    return json.loads(row.details_json) if isinstance(row.details_json, str) else row.details_json


def _data_producer_role(db_session):
    from src.db_models.settings import AppRoleDb

    return db_session.query(AppRoleDb).filter(AppRoleDb.name == 'Data Producer').one()


class TestOwnDeployRequest:
    @pytest.mark.parametrize('requester', ['test@example.com', 'Test@Example.COM'])
    @pytest.mark.parametrize('decision', ['approve', 'deny'])
    def test_a_direct_ontos_admin_decides_their_own_request_as_an_override(
        self, client, db_session, requester, decision, monkeypatch,
    ):
        """The request goes to the Admin role, which its requester holds by group.

        The workspace admin groups are set to another group, so the waiver comes
        from the Ontos admin role, not from APP_ADMIN_DEFAULT_GROUPS.
        """
        import src.common.authorization as authorization

        settings = authorization.get_settings().model_copy(
            update={'APP_ADMIN_DEFAULT_GROUPS': '["ws-admins"]'},
        )
        monkeypatch.setattr(authorization, 'get_settings', lambda: settings)
        contract_id = _contract_id(client, db_session, requester=requester)

        response, audit = _decide_audited(client, contract_id, decision)

        assert response.status_code == 200, response.text
        assert (audit['override'], audit['overridden']) == (True, ['self_approval'])
        change = _decision_change(db_session, contract_id, decision)
        assert (change['override'], change['overridden']) == (True, ['self_approval'])
        assert '(own request, admin override)' in change['summary']

    def test_an_admin_deciding_another_users_request_is_no_override(self, client, db_session):
        contract_id = _contract_id(client, db_session)

        response, audit = _decide_audited(client, contract_id)

        assert response.status_code == 200, response.text
        assert 'override' not in audit
        change = _decision_change(db_session, contract_id)
        assert 'override' not in change
        assert 'admin override' not in change['summary']

    def test_an_ontos_admin_by_email_decides_their_own_request(
        self, client, db_session, as_user,
    ):
        """An is_admin role assigned to the user's email is a direct assignment too."""
        from src.db_models.settings import AppRoleDb

        admin_role = db_session.query(AppRoleDb).filter(AppRoleDb.name == 'Admin').one()
        admin_role.assigned_users = json.dumps(
            json.loads(admin_role.assigned_users or '[]') + ['ada@example.com'],
        )
        db_session.commit()
        role = _data_producer_role(db_session)
        contract_id = _contract_id(
            client, db_session, recipient=role.name, role_id=role.id, requester='ada@example.com',
        )
        as_user('ada@example.com', ['data-producers'])

        response, audit = _decide_audited(client, contract_id)

        assert response.status_code == 200, response.text
        assert audit['override'] is True

    def test_a_workspace_admin_decides_their_own_request(
        self, client, db_session, as_user, monkeypatch,
    ):
        """A group of APP_ADMIN_DEFAULT_GROUPS, without any is_admin role."""
        import src.common.authorization as authorization

        settings = authorization.get_settings().model_copy(
            update={'APP_ADMIN_DEFAULT_GROUPS': '["ws-admins"]'},
        )
        monkeypatch.setattr(authorization, 'get_settings', lambda: settings)
        role = _data_producer_role(db_session)
        contract_id = _contract_id(
            client, db_session, recipient=role.name, role_id=role.id, requester='wanda@example.com',
        )
        as_user('wanda@example.com', ['data-producers', 'ws-admins'])

        response, audit = _decide_audited(client, contract_id)

        assert response.status_code == 200, response.text
        assert (audit['override'], audit['overridden']) == (True, ['self_approval'])

    @pytest.mark.parametrize('decision', ['approve', 'deny'])
    def test_a_non_admin_approver_does_not_decide_their_own_request(
        self, client, db_session, as_user, decision,
    ):
        role = _data_producer_role(db_session)
        contract_id = _contract_id(
            client, db_session, recipient=role.name, role_id=role.id, requester=EDITOR[0],
        )
        as_user(*EDITOR)

        response, audit = _decide_audited(client, contract_id, decision)

        assert response.status_code == 403, response.text
        assert response.json()['detail']['code'] == 'deploy_request_own_request'
        assert audit is None

    def test_an_own_request_seen_only_under_the_lock_is_refused(
        self, client, db_session, as_user,
    ):
        """The own-request check runs again under the manager's row lock (a request
        re-requested by the caller after the route's check is still refused)."""
        from unittest.mock import patch
        from src.controller.data_contracts_manager import DataContractsManager

        role = _data_producer_role(db_session)
        contract_id = _contract_id(
            client, db_session, recipient=role.name, role_id=role.id, requester=EDITOR[0],
        )
        as_user(*EDITOR)
        with patch.object(DataContractsManager, 'is_own_deploy_request', return_value=False):
            response, audit = _decide_audited(client, contract_id)

        assert response.status_code == 403, response.text
        assert response.json()['detail']['code'] == 'deploy_request_own_request'
        assert audit is None

    def test_an_admins_own_request_seen_only_under_the_lock_is_an_override(
        self, client, db_session,
    ):
        """The audit entry follows the locked result, not the route's earlier check."""
        from unittest.mock import patch
        from src.controller.data_contracts_manager import DataContractsManager

        contract_id = _contract_id(client, db_session, requester='test@example.com')
        with patch.object(DataContractsManager, 'is_own_deploy_request', return_value=False):
            response, audit = _decide_audited(client, contract_id)

        assert response.status_code == 200, response.text
        assert 'self_approval_override' not in response.json()
        assert (audit['override'], audit['overridden']) == (True, ['self_approval'])
        change = _decision_change(db_session, contract_id)
        assert (change['override'], change['overridden']) == (True, ['self_approval'])

    def test_an_admin_role_through_a_team_override_does_not_waive(
        self, client, db_session, as_user,
    ):
        """The Admin role from a team's role override is not a direct assignment."""
        from src.db_models.settings import AppRoleDb
        from src.db_models.teams import TeamDb, TeamMemberDb

        team = TeamDb(name=f'Team {uuid.uuid4().hex[:8]}', created_by='seed', updated_by='seed')
        db_session.add(team)
        db_session.flush()
        # Once overrides are stored by role id (#1453), app_role_override is a read-only
        # name; set the override through the id when that column exists.
        if hasattr(TeamMemberDb, 'app_role_override_id'):
            admin = db_session.query(AppRoleDb).filter(AppRoleDb.name == 'Admin').one()
            override = {'app_role_override_id': admin.id}
        else:
            override = {'app_role_override': 'Admin'}
        db_session.add(TeamMemberDb(
            team_id=team.id, member_type='user', member_identifier=EDITOR[0],
            added_by='seed', **override,
        ))
        db_session.commit()
        role = _data_producer_role(db_session)
        contract_id = _contract_id(
            client, db_session, recipient=role.name, role_id=role.id, requester=EDITOR[0],
        )
        as_user(*EDITOR)
        # The override applies: the editor has the Admin role's permissions
        assert client.get('/api/user/permissions').json()['settings'] == 'Admin'

        response, audit = _decide_audited(client, contract_id)

        assert response.status_code == 403, response.text
        assert response.json()['detail']['code'] == 'deploy_request_own_request'
        assert audit is None
