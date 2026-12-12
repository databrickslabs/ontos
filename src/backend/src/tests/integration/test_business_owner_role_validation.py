"""POST / PUT /api/business-owners check the role (#1700).

An inactive (deprecated) role is refused with a coded 400
(``business_role_inactive``, params ``role``), and every owner tells whether its
role makes the user an owner for owner-routed approvals (``is_owner_role``,
the rule of ``resolve_owner_emails``).

A refused request rolls back the test's transaction (``get_db`` rolls back on
any exception), so a test ends with its refusal.
"""
import uuid

import pytest

from src.db_models.business_roles import BusinessRoleDb
from src.repositories.entity_owners_repository import (
    is_owner_business_role, resolve_owner_emails,
)


def _role(db_session, name, status='active'):
    """The business role called ``name`` (created when missing), with ``status``."""
    role = db_session.query(BusinessRoleDb).filter(BusinessRoleDb.name == name).one_or_none()
    if role is None:
        role = BusinessRoleDb(id=uuid.uuid4(), name=name)
        db_session.add(role)
    role.status = status
    db_session.commit()
    return role


def _assign(client, role, object_id=None, email='owner@example.com'):
    return client.post('/api/business-owners', json={
        'object_type': 'data_contract',
        'object_id': object_id or f'c-{uuid.uuid4().hex[:8]}',
        'user_email': email,
        'role_id': str(role.id),
    })


def _listed(client, object_id):
    return client.get(
        '/api/business-owners/by-object/data_contract', params={'object_id': object_id},
    )


def _deprecated_name():
    return f'Retired Role {uuid.uuid4().hex[:6]}'


class TestInactiveRole:
    def test_assigning_a_deprecated_role_is_refused(self, client, db_session):
        name = _deprecated_name()
        role = _role(db_session, name, status='deprecated')

        response = _assign(client, role)

        assert response.status_code == 400, response.text
        detail = response.json()['detail']
        assert detail['code'] == 'business_role_inactive'
        assert detail['params'] == {'role': name}

    def test_nothing_is_stored_for_a_refused_assignment(self, client, db_session):
        role = _role(db_session, _deprecated_name(), status='deprecated')
        object_id = f'c-{uuid.uuid4().hex[:8]}'

        assert _assign(client, role, object_id).status_code == 400

        listed = _listed(client, object_id)
        assert listed.status_code == 200, listed.text
        assert listed.json() == []

    def test_assigning_an_active_role_still_works(self, client, db_session):
        role = _role(db_session, f'Active Role {uuid.uuid4().hex[:6]}')

        response = _assign(client, role)

        assert response.status_code == 201, response.text

    def test_changing_an_owner_to_a_deprecated_role_is_refused(self, client, db_session):
        active = _role(db_session, f'Active Role {uuid.uuid4().hex[:6]}')
        owner = _assign(client, active).json()
        name = _deprecated_name()
        deprecated = _role(db_session, name, status='deprecated')

        response = client.put(
            f"/api/business-owners/{owner['id']}", json={'role_id': str(deprecated.id)},
        )

        assert response.status_code == 400, response.text
        detail = response.json()['detail']
        assert (detail['code'], detail['params']) == ('business_role_inactive', {'role': name})

    def test_an_owner_whose_role_was_deprecated_later_can_still_be_edited(
        self, client, db_session,
    ):
        """Resending the role the owner already has is no new assignment."""
        role = _role(db_session, f'Aging Role {uuid.uuid4().hex[:6]}')
        owner = _assign(client, role).json()
        _role(db_session, role.name, status='deprecated')

        response = client.put(
            f"/api/business-owners/{owner['id']}",
            json={'role_id': str(role.id), 'user_name': 'Renamed'},
        )

        assert response.status_code == 200, response.text
        assert response.json()['user_name'] == 'Renamed'

    def test_bringing_back_a_removed_owner_with_a_deprecated_role_is_refused(
        self, client, db_session,
    ):
        role = _role(db_session, f'Aging Role {uuid.uuid4().hex[:6]}')
        owner = _assign(client, role).json()
        removed = client.post(f"/api/business-owners/{owner['id']}/remove", json={})
        assert removed.status_code == 200, removed.text
        _role(db_session, role.name, status='deprecated')

        response = client.put(f"/api/business-owners/{owner['id']}", json={'is_active': True})

        assert response.status_code == 400, response.text
        assert response.json()['detail']['code'] == 'business_role_inactive'

    def test_moving_a_deprecated_role_to_another_user_is_refused(self, client, db_session):
        role = _role(db_session, f'Aging Role {uuid.uuid4().hex[:6]}')
        owner = _assign(client, role).json()
        _role(db_session, role.name, status='deprecated')

        response = client.put(
            f"/api/business-owners/{owner['id']}", json={'user_email': 'other@example.com'},
        )

        assert response.status_code == 400, response.text
        assert response.json()['detail']['code'] == 'business_role_inactive'

    def test_removing_an_owner_whose_role_was_deprecated_works(self, client, db_session):
        role = _role(db_session, f'Aging Role {uuid.uuid4().hex[:6]}')
        owner = _assign(client, role).json()
        _role(db_session, role.name, status='deprecated')

        response = client.put(f"/api/business-owners/{owner['id']}", json={'is_active': False})

        assert response.status_code == 200, response.text
        assert response.json()['is_active'] is False

    def test_import_from_team_reports_a_deprecated_role_as_an_error(self, client, db_session):
        name = _deprecated_name()
        role = _role(db_session, name, status='deprecated')

        response = client.post('/api/business-owners/import-from-team', json={
            'object_type': 'data_contract', 'object_id': f'c-{uuid.uuid4().hex[:8]}',
            'members': [{'username': 'member@example.com', 'role_id': str(role.id)}],
        })

        assert response.status_code == 200, response.text
        body = response.json()
        assert body['created'] == 0
        assert len(body['errors']) == 1 and name in body['errors'][0]


class TestIsOwnerRole:
    @pytest.mark.parametrize('name, expected', [
        ('Data Owner', True), ('Owner', True), ('Business Sponsor', False),
    ])
    def test_is_owner_role_on_assign_and_read(self, client, db_session, name, expected):
        role = _role(db_session, name)

        created = _assign(client, role)

        assert created.status_code == 201, created.text
        assert created.json()['is_owner_role'] is expected
        read = client.get(f"/api/business-owners/{created.json()['id']}")
        assert read.json()['is_owner_role'] is expected

    @pytest.mark.parametrize('name', ['Data Owner', 'Owner', 'Business Sponsor'])
    def test_is_owner_role_matches_who_resolve_owner_emails_returns(
        self, client, db_session, name,
    ):
        role = _role(db_session, name)
        object_id = f'c-{uuid.uuid4().hex[:8]}'
        created = _assign(client, role, object_id, email='holder@example.com').json()

        resolved = 'holder@example.com' in resolve_owner_emails(
            db_session, 'data_contract', object_id,
        )

        assert created['is_owner_role'] is resolved

    def test_the_owner_lists_carry_it(self, client, db_session):
        object_id = f'c-{uuid.uuid4().hex[:8]}'
        _assign(client, _role(db_session, 'Data Owner'), object_id, email='a@example.com')
        _assign(client, _role(db_session, 'Business Sponsor'), object_id, email='b@example.com')

        listed = _listed(client, object_id).json()

        flags = {o['user_email']: o['is_owner_role'] for o in listed}
        assert flags == {'a@example.com': True, 'b@example.com': False}


@pytest.mark.parametrize('name, expected', [
    ('Data Owner', True), ('data owner', True), ('OWNER', True), ('Owner', True),
    ('Business Sponsor', False), ('Data Steward', False), (None, False), ('', False),
    # Untrimmed, as resolve_owner_emails compares lower(name) in SQL
    (' Data Owner ', False),
])
def test_is_owner_business_role(name, expected):
    assert is_owner_business_role(name) is expected
