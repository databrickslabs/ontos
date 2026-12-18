"""Reviewer suggestions keep the team members' display names (#1783 review).

``suggest_user_principals`` lists team members first and takes their names
from the active business-owner rows (team rows carry only the e-mail). The
limit was checked before that merge, so once the team members filled the
limit their names were dropped and the picker showed e-mails only, and a
search by name missed them.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid

from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.repositories.entity_owners_repository import suggest_user_principals


def _seed(db, members, owners):
    """``members``: team-member e-mails; ``owners``: (email, display name, active)."""
    team = TeamDb(id=str(uuid.uuid4()), name=f'team-{uuid.uuid4().hex[:6]}',
                  created_by='admin@example.com', updated_by='admin@example.com')
    role = BusinessRoleDb(id=uuid.uuid4(), name=f'Owner {uuid.uuid4().hex[:6]}')
    db.add_all([team, role])
    db.flush()
    for email in members:
        db.add(TeamMemberDb(team_id=team.id, member_type='user',
                            member_identifier=email, added_by='admin@example.com'))
    db.add(TeamMemberDb(team_id=team.id, member_type='group',
                        member_identifier='admins', added_by='admin@example.com'))
    for email, name, active in owners:
        db.add(BusinessOwnerDb(object_type='business_term', object_id=str(uuid.uuid4()),
                               user_email=email, user_name=name, role_id=role.id,
                               is_active=active))
    db.flush()


def test_team_members_keep_their_names_when_they_fill_the_limit(db_session):
    _seed(db_session, ['ann@x.com', 'bob@x.com'],
          [('ann@x.com', 'Ann Author', True), ('BOB@x.com', 'Bob Builder', True)])

    found = suggest_user_principals(db_session, '', 2)

    assert found == [
        {'email': 'ann@x.com', 'display_name': 'Ann Author'},
        {'email': 'bob@x.com', 'display_name': 'Bob Builder'},
    ]


def test_a_team_member_is_found_by_name(db_session):
    _seed(db_session, ['ann@x.com', 'bob@x.com', 'cy@x.com'],
          [('cy@x.com', 'Cyrus Reviewer', True)])

    assert suggest_user_principals(db_session, 'cyrus', 1) == [
        {'email': 'cy@x.com', 'display_name': 'Cyrus Reviewer'},
    ]


def test_only_active_owners_name_a_member_and_owners_follow_members(db_session):
    _seed(db_session, ['ann@x.com'],
          [('ann@x.com', 'Old Name', False), ('zed@x.com', 'Zed Owner', True)])

    assert suggest_user_principals(db_session, '', 10) == [
        {'email': 'ann@x.com', 'display_name': 'ann@x.com'},
        {'email': 'zed@x.com', 'display_name': 'Zed Owner'},
    ]


def test_the_limit_still_caps_the_answer(db_session):
    _seed(db_session, ['ann@x.com', 'bob@x.com'], [('zed@x.com', 'Zed Owner', True)])

    assert [p['email'] for p in suggest_user_principals(db_session, '', 1)] == ['ann@x.com']


def test_a_member_beyond_the_owner_rows_keeps_the_name_and_owners_fill_up(db_session):
    """Many owner rows per user count once; members first, then other owners."""
    _seed(db_session, ['ann@x.com'],
          [('ann@x.com', 'Ann Author', True)] * 3 + [('zed@x.com', 'Zed Owner', True)] * 3)

    assert suggest_user_principals(db_session, '', 5) == [
        {'email': 'ann@x.com', 'display_name': 'Ann Author'},
        {'email': 'zed@x.com', 'display_name': 'Zed Owner'},
    ]


def test_a_member_found_by_e_mail_still_shows_the_name(db_session):
    _seed(db_session, ['ann@x.com'], [('ann@x.com', 'Ann Author', True)])

    assert suggest_user_principals(db_session, 'ANN@', 5) == [
        {'email': 'ann@x.com', 'display_name': 'Ann Author'},
    ]


def test_wildcards_in_the_query_match_literally(db_session):
    _seed(db_session, ['a_b@x.com', 'axb@x.com'], [('pct@x.com', '100% Owner', True)])

    assert [p['email'] for p in suggest_user_principals(db_session, 'a_b', 5)] == ['a_b@x.com']
    assert [p['email'] for p in suggest_user_principals(db_session, '0%', 5)] == ['pct@x.com']
