"""POST / PUT /api/business-owners with a workspace group (#1795).

A group owner is stored by the workspace id of the group, looked up from its display
name when it is saved. A group that can't be identified is refused with a coded error
(404 / 400 / 503) and nothing is stored. A user owner is unchanged.
"""
import logging
import uuid
from unittest.mock import patch

from src.common.owner_groups import (
    OwnerGroupAmbiguousError,
    OwnerGroupDirectoryError,
    OwnerGroupNotFoundError,
)
from src.db_models.business_roles import BusinessRoleDb

FIND = 'src.controller.business_owners_manager.find_group'


def _role(db_session, name='Data Owner'):
    role = db_session.query(BusinessRoleDb).filter(BusinessRoleDb.name == name).one_or_none()
    if role is None:
        role = BusinessRoleDb(id=uuid.uuid4(), name=name)
        db_session.add(role)
    role.status = 'active'
    db_session.commit()
    return role


def _object_id():
    return f'c-{uuid.uuid4().hex[:8]}'


def _assign_group(client, role, object_id, group_name='Ops'):
    return client.post('/api/business-owners', json={
        'object_type': 'data_contract',
        'object_id': object_id,
        'principal_type': 'group',
        'group_name': group_name,
        'role_id': str(role.id),
    })


def _listed(client, object_id):
    response = client.get(
        '/api/business-owners/by-object/data_contract', params={'object_id': object_id},
    )
    assert response.status_code == 200, response.text
    return response.json()


class TestAssignAGroup:
    def test_the_group_is_stored_by_its_id_with_no_email(self, client, db_session):
        role = _role(db_session)
        object_id = _object_id()

        with patch(FIND, return_value=('ws-123', 'Ops')) as find:
            response = _assign_group(client, role, object_id)

        assert response.status_code == 201, response.text
        owner = response.json()
        assert find.call_args.args == ('Ops',)
        assert owner['principal_type'] == 'group'
        assert owner['group_id'] == 'ws-123'
        assert owner['user_email'] is None
        assert owner['user_name'] == 'Ops'
        assert owner['is_owner_role'] is True
        assert [row['id'] for row in _listed(client, object_id)] == [owner['id']]

    def test_the_log_names_the_group_not_none(self, client, db_session, caplog):
        role = _role(db_session)

        with caplog.at_level(logging.INFO), \
                patch(FIND, return_value=('ws-123', 'Ops')):
            assert _assign_group(client, role, _object_id()).status_code == 201

        assert "Assigned group 'Ops'" in caplog.text
        assert "Assigned 'None'" not in caplog.text

    def test_the_same_group_is_not_assigned_twice_for_the_role(self, client, db_session):
        role = _role(db_session)
        object_id = _object_id()

        with patch(FIND, return_value=('ws-123', 'Ops')):
            assert _assign_group(client, role, object_id).status_code == 201
            again = _assign_group(client, role, object_id)

        assert again.status_code == 409, again.text

    def test_a_group_not_in_the_workspace_is_refused_nothing_stored(self, client, db_session):
        role = _role(db_session)
        object_id = _object_id()

        with patch(FIND, side_effect=OwnerGroupNotFoundError("No group.", group='Nope')):
            response = _assign_group(client, role, object_id, group_name='Nope')

        assert response.status_code == 400, response.text
        detail = response.json()['detail']
        assert detail['code'] == 'owner_group_not_found'
        assert detail['params'] == {'group': 'Nope'}
        assert _listed(client, object_id) == []

    def test_an_ambiguous_group_name_is_refused(self, client, db_session):
        role = _role(db_session)

        with patch(FIND, side_effect=OwnerGroupAmbiguousError("Two.", group='Ops')):
            response = _assign_group(client, role, _object_id())

        assert response.status_code == 400, response.text
        assert response.json()['detail']['code'] == 'owner_group_ambiguous'

    def test_an_unreadable_workspace_is_503(self, client, db_session):
        role = _role(db_session)
        object_id = _object_id()

        with patch(FIND, side_effect=OwnerGroupDirectoryError("Down.", group='Ops')):
            response = _assign_group(client, role, object_id)

        assert response.status_code == 503, response.text
        assert response.json()['detail']['code'] == 'owner_group_directory_unavailable'
        assert _listed(client, object_id) == []

    def test_a_group_owner_needs_a_group_name(self, client, db_session):
        role = _role(db_session)

        response = client.post('/api/business-owners', json={
            'object_type': 'data_contract',
            'object_id': _object_id(),
            'principal_type': 'group',
            'role_id': str(role.id),
        })

        assert response.status_code == 422, response.text


class TestUserOwnersUnchanged:
    def test_a_user_owner_without_an_email_is_still_refused(self, client, db_session):
        role = _role(db_session)

        response = client.post('/api/business-owners', json={
            'object_type': 'data_contract',
            'object_id': _object_id(),
            'role_id': str(role.id),
        })

        assert response.status_code == 422, response.text

    def test_a_user_owner_is_stored_as_before(self, client, db_session):
        role = _role(db_session)
        email = f'{uuid.uuid4().hex[:6]}@example.com'

        response = client.post('/api/business-owners', json={
            'object_type': 'data_contract',
            'object_id': _object_id(),
            'user_email': email,
            'role_id': str(role.id),
        })

        assert response.status_code == 201, response.text
        owner = response.json()
        assert owner['principal_type'] == 'user'
        assert owner['user_email'] == email
        assert owner['group_id'] is None


def test_a_group_owner_cannot_be_changed_into_a_user(client, db_session):
    role = _role(db_session)
    object_id = _object_id()
    with patch(FIND, return_value=('ws-123', 'Ops')):
        owner = _assign_group(client, role, object_id).json()

    response = client.put(f"/api/business-owners/{owner['id']}", json={
        'user_email': 'ana@example.com',
    })

    assert response.status_code == 400, response.text
    assert response.json()['detail']['code'] == 'owner_principal_change'


def test_a_group_owner_can_still_change_its_role(client, db_session):
    owner_role = _role(db_session, 'Data Owner')
    other = _role(db_session, 'Data Steward Lead')
    object_id = _object_id()
    with patch(FIND, return_value=('ws-123', 'Ops')):
        owner = _assign_group(client, owner_role, object_id).json()

    response = client.put(f"/api/business-owners/{owner['id']}", json={'role_id': str(other.id)})

    assert response.status_code == 200, response.text
    assert response.json()['role_name'] == 'Data Steward Lead'
    assert response.json()['principal_type'] == 'group'


def _assign_user(client, role, object_id, email='ana@example.com'):
    response = client.post('/api/business-owners', json={
        'object_type': 'data_contract', 'object_id': object_id,
        'user_email': email, 'role_id': str(role.id),
    })
    assert response.status_code == 201, response.text
    return response.json()


class TestUpdateKeepsThePrincipal:
    """PUT can't leave an owner that reaches nobody (review of #2130)."""

    def test_a_user_owner_cannot_lose_its_email(self, client, db_session):
        role = _role(db_session)
        object_id = _object_id()
        owner = _assign_user(client, role, object_id)

        for email in (None, '', '   '):
            response = client.put(f"/api/business-owners/{owner['id']}",
                                  json={'user_email': email})
            assert response.status_code == 400, response.text
            assert response.json()['detail']['code'] == 'owner_email_required'
        [listed] = _listed(client, object_id)
        assert listed['user_email'] == 'ana@example.com'

    def test_a_user_owner_update_without_an_email_keeps_it(self, client, db_session):
        role = _role(db_session)
        owner = _assign_user(client, role, _object_id())

        response = client.put(f"/api/business-owners/{owner['id']}", json={'user_name': 'Ana'})

        assert response.status_code == 200, response.text
        assert response.json()['user_email'] == 'ana@example.com'

    def test_a_group_owner_keeps_the_workspace_name(self, client, db_session):
        role = _role(db_session)
        with patch(FIND, return_value=('ws-123', 'Ops')):
            owner = _assign_group(client, role, _object_id()).json()

        response = client.put(f"/api/business-owners/{owner['id']}", json={'user_name': 'Other'})
        assert response.status_code == 400, response.text
        assert response.json()['detail'] == {
            'code': 'owner_group_name_fixed', 'params': {'group': 'Ops'},
            'message': response.json()['detail']['message'],
        }
        same = client.put(f"/api/business-owners/{owner['id']}", json={'user_name': 'Ops'})
        assert same.status_code == 200, same.text

    def test_a_group_given_back_a_role_it_holds_again_is_a_conflict(self, client, db_session):
        role = _role(db_session)
        object_id = _object_id()
        with patch(FIND, return_value=('ws-123', 'Ops')):
            first = _assign_group(client, role, object_id).json()
            removed = client.post(f"/api/business-owners/{first['id']}/remove", json={})
            assert removed.status_code == 200, removed.text
            _assign_group(client, role, object_id)

        response = client.put(f"/api/business-owners/{first['id']}", json={'is_active': True})

        assert response.status_code == 409, response.text
        assert len([o for o in _listed(client, object_id) if o['is_active']]) == 1
