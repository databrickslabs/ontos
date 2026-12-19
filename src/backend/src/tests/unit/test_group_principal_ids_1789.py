"""Stable group ids (Lars's decision on #1990, #1789).

- A stored group principal carries the group's workspace (SCIM) id and, when the
  workspace has one, its IdP id (``externalId``), next to its display name:
  ``group:<name>;id=..;ext=..`` in workflow steps, two columns on team members.
- Matching prefers the id and falls back to the name.
- Migration ``t3_group_principal_ids`` only adds the columns: rows stored before
  stay name-only until the lazy backfill or their next save.
- ``is_user_admin`` matches an email in ``APP_ADMIN_DEFAULT_GROUPS`` explicitly.
- The directory reads don't stall on an unreachable workspace (#1865's review).
"""

import importlib.util
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from databricks.sdk.errors import NotFound
from sqlalchemy import create_engine

from src.common.authorization import is_user_admin
from src.common.group_membership import GroupDirectory, set_group_directory
from src.common.group_principals import (
    GroupRef,
    format_group_principal,
    parse_group_principal,
    split_group_ids,
    with_group_ids_in_config,
    with_group_ids_in_spec,
)
from src.common.mock_directory import MockDirectory
from src.controller.notifications_manager import _RecipientMembership
from src.controller.teams_manager import TeamsManager
from src.db_models.teams import TeamDb, TeamMemberDb
from src.models.teams import MemberType, TeamMemberCreate
from src.models.users import UserInfo

EXT = '5f0c1d2e-0000-4000-8000-000000000001'
DIRECTORY = {
    'users': [{'userName': 'ana@x.com'}, {'userName': 'ben@x.com'}],
    'groups': [
        {'id': '1001', 'externalId': EXT, 'displayName': 'approvers',
         'members': ['user:ana@x.com', 'group:emea']},
        {'id': '1002', 'displayName': 'emea', 'members': ['user:ben@x.com']},
        {'id': '1003', 'displayName': 'others', 'members': ['user:eve@x.com']},
    ],
}


def _ws(data=DIRECTORY):
    ws = MagicMock()
    MockDirectory(data).install(ws)
    return ws


def _user(email, groups=()):
    return UserInfo(email=email, username=email, user=email, ip=None, groups=list(groups))


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# ----- the stored form ------------------------------------------------------

class TestGroupPrincipalStrings:
    def test_ids_follow_the_name(self):
        ref = GroupRef('approvers', '1001', EXT)
        assert format_group_principal(ref) == f'group:approvers;id=1001;ext={EXT}'
        assert parse_group_principal(f'group:approvers;id=1001;ext={EXT}') == ref
        assert parse_group_principal('group:approvers;id=1001') == GroupRef('approvers', '1001')

    def test_a_legacy_name_has_no_ids(self):
        assert parse_group_principal('group:approvers') == GroupRef('approvers')
        assert format_group_principal(GroupRef('approvers')) == 'group:approvers'

    def test_only_a_real_suffix_is_read_as_ids(self):
        """A group name may contain ``;``: only ``;id=<id>[;ext=<id>]`` at the end counts."""
        assert split_group_ids('a;b') == GroupRef('a;b')
        assert split_group_ids('a;id=') == GroupRef('a;id=')
        assert split_group_ids('a;id=1 2') == GroupRef('a;id=1 2')
        assert split_group_ids(';id=1') == GroupRef(';id=1')
        assert parse_group_principal('alice@x.com') is None

    def test_a_spec_gets_ids_for_resolved_groups_only(self):
        resolved = {'approvers': GroupRef('approvers', '1001', EXT), 'sales%2c emea': GroupRef('Sales, EMEA', '7')}
        spec = 'requester, group:approvers,group:Sales%2C EMEA,group:nobody,ana@x.com'

        assert with_group_ids_in_spec(spec, resolved) == (
            f'requester,group:approvers;id=1001;ext={EXT},group:Sales%2C EMEA;id=7,group:nobody,ana@x.com'
        )

    def test_stored_ids_are_kept_and_a_repeated_group_is_kept_once(self):
        spec = 'group:approvers;id=999,group:approvers'
        resolved = {'approvers': GroupRef('approvers', '1001')}

        assert with_group_ids_in_spec(spec, resolved) == 'group:approvers;id=999'

    def test_a_stored_id_wins_over_a_looked_up_one_for_the_same_name(self):
        """Isaac review: the name-only copy first must not replace the stored id."""
        resolve = {'a': GroupRef('a', '1')}
        assert with_group_ids_in_spec('group:a,group:a;id=999', resolve) == 'group:a;id=999'
        assert with_group_ids_in_spec('group:a;id=999,group:a', resolve) == 'group:a;id=999'

    def test_only_principal_keys_of_a_step_config_change(self):
        config = {'approvers': 'group:approvers', 'message': 'group:approvers', 'timeout_days': 3}
        out = with_group_ids_in_config(config, {'approvers': GroupRef('approvers', '1001')})

        assert out == {'approvers': 'group:approvers;id=1001', 'message': 'group:approvers', 'timeout_days': 3}
        assert config['approvers'] == 'group:approvers'


# ----- the directory: by id first, then by name -----------------------------

class TestDirectoryById:
    def test_find_returns_the_workspace_id_and_the_idp_id(self):
        directory = GroupDirectory(client_factory=_ws)

        assert directory.find('Approvers') == GroupRef('approvers', '1001', EXT)
        assert directory.find('emea') == GroupRef('emea', '1002', None)
        assert directory.find('nobody') is None

    def test_the_id_wins_over_the_name_after_a_rename(self):
        renamed = {'groups': [
            {'id': '1001', 'displayName': 'approvers-emea', 'members': ['user:ana@x.com']},
            {'id': '2001', 'displayName': 'approvers', 'members': ['user:eve@x.com']},
        ]}
        directory = GroupDirectory(client_factory=lambda: _ws(renamed))

        assert directory.members('approvers', '1001').user_names == ('ana@x.com',)
        assert directory.members('approvers').user_names == ('eve@x.com',)
        assert directory.member_user_names([GroupRef('approvers', '1001')]) == ['ana@x.com']

    def test_an_id_that_cannot_be_read_falls_back_to_the_name(self):
        ws = _ws()
        real_get = ws.groups.get.side_effect

        def _get(gid):
            if gid == '1001':
                raise RuntimeError('timeout')
            return real_get(gid)

        ws.groups.get.side_effect = _get
        directory = GroupDirectory(client_factory=lambda: ws)

        assert directory.members_by_id('1001') is None
        # The failed read backs the workspace off; once it answers again, the name is read
        directory._client_down_until = 0.0
        assert directory.members('approvers', '1001').user_names == ('ana@x.com', 'ben@x.com')

    def test_an_id_the_workspace_no_longer_has_reaches_nobody(self):
        directory = GroupDirectory(client_factory=_ws)

        assert directory.members('approvers', '404') is None
        assert directory.members_by_id('404') is None

    def test_a_client_that_answers_for_another_id_is_not_trusted(self):
        ws = MagicMock()
        ws.groups.get.return_value = SimpleNamespace(id='other', display_name='x', members=[])
        ws.groups.list.return_value = []

        assert GroupDirectory(client_factory=lambda: ws).members_by_id('1001') is None


class TestRecipientMatchingPrefersTheId:
    ROW = f'approvers;id=1001;ext={EXT}'

    def _membership(self, user, data=DIRECTORY):
        return _RecipientMembership(user, [], directory=GroupDirectory(client_factory=lambda: _ws(data)))

    def test_a_member_of_the_group_of_that_id_is_in_it(self):
        assert self._membership(_user('ben@x.com')).in_group(self.ROW)

    def test_the_token_naming_a_namesake_does_not_count_when_the_id_is_read(self):
        renamed = {'groups': [
            {'id': '1001', 'displayName': 'approvers-emea', 'members': ['user:ana@x.com']},
            {'id': '2001', 'displayName': 'approvers', 'members': ['user:eve@x.com']},
        ]}
        assert not self._membership(_user('eve@x.com', ['approvers']), renamed).in_group(self.ROW)
        assert self._membership(_user('ana@x.com'), renamed).in_group(self.ROW)

    def test_the_name_decides_when_the_id_cannot_be_read(self):
        def _down():
            raise RuntimeError('unreachable')

        membership = _RecipientMembership(
            _user('eve@x.com', ['approvers']), [], directory=GroupDirectory(client_factory=_down),
        )
        assert membership.in_group(self.ROW)
        membership = _RecipientMembership(_user('ana@x.com'), [], directory=GroupDirectory(client_factory=_down))
        assert not membership.in_group(self.ROW)

    def test_the_bell_prefilter_selects_the_stored_row(self):
        membership = self._membership(_user('ben@x.com'))
        membership.add_directory_groups([self.ROW, 'others'])

        groups = membership.recipient_keys().groups
        assert f'group:{self.ROW.lower()}' in groups
        assert 'group:others' not in groups


    def test_the_prefilter_selects_old_rows_stored_with_ids_for_a_token_group(self, db_session):
        """Isaac review: a token group's history row stored with ids, outside the newest
        rows ``group_recipient_names`` looks at, still reaches the bell's row check."""
        from src.db_models.notifications import NotificationDb
        from src.repositories.notification_repository import notification_repo

        recipients = {
            'n-old': f'group:Approvers;id=1001;ext={EXT}',
            'n-pct': 'group:sales%2C emea;id=7',
            'n-like': 'group:salesX2C emea;id=8',  # ``%`` is not a wildcard
            'n-other': 'group:approvers-emea;id=2',
            'n-prefix': 'group:approvers;idx=1',
        }
        for row_id, recipient in recipients.items():
            db_session.add(NotificationDb(id=row_id, type='info', title='t', recipient=recipient))
        db_session.flush()
        keys = _RecipientMembership(_user('eve@x.com', ['approvers', 'Sales%2C EMEA']), []).recipient_keys()

        rows = notification_repo.get_addressed_to(db_session, keys=keys, history_limit=100)

        assert {r.id for r in rows} & set(recipients) == {'n-old', 'n-pct'}


# ----- no stall (#1865's review), on the directory --------------------------

class TestDirectoryDoesNotStall:
    def test_after_a_failed_read_no_other_group_is_read_for_a_while(self):
        ws, clock = MagicMock(), _Clock()
        ws.groups.list.side_effect = RuntimeError('timeout')
        directory = GroupDirectory(client_factory=lambda: ws, failure_ttl=60, clock=clock)

        assert directory.member_user_names(['a', 'b', 'c']) == []
        assert ws.groups.list.call_count == 1

        clock.now += 61
        directory.members('b')
        assert ws.groups.list.call_count == 2

    def test_reading_one_group_has_a_deadline(self):
        clock = _Clock()
        ws = _ws({'groups': [{'id': 'g', 'displayName': 'big', 'members': [
            f'user:u{i}@x.com' for i in range(10)
        ]}]})
        real_get = ws.users.get.side_effect

        def _slow(uid):
            clock.now += 4
            return real_get(uid)

        ws.users.get.side_effect = _slow
        directory = GroupDirectory(client_factory=lambda: ws, load_deadline=15, clock=clock)

        group = directory.members('big')
        assert not group.complete
        assert 0 < len(group.user_names) < 10

    def test_owner_expansion_adds_nobody_when_a_group_is_read_in_part(self):
        ws = _ws()
        real_get = ws.users.get.side_effect

        def _flaky(uid):
            if uid == 'u-ben@x.com':
                raise RuntimeError('timeout')
            return real_get(uid)

        ws.users.get.side_effect = _flaky
        directory = GroupDirectory(client_factory=lambda: ws)

        assert directory.member_user_names(['approvers']) == ['ana@x.com']
        assert directory.member_user_names(['approvers'], complete_only=True) == []

    def test_owner_expansion_adds_nobody_when_a_later_group_fails(self):
        ws = _ws()
        real_list = ws.groups.list.side_effect

        def _list(filter=None, **kw):
            if 'others' in (filter or ''):
                raise RuntimeError('timeout')
            return real_list(filter=filter, **kw)

        ws.groups.list.side_effect = _list
        directory = GroupDirectory(client_factory=lambda: ws)

        assert directory.member_user_names(['emea', 'others'], complete_only=True) == []
        # A group the workspace doesn't have adds nobody, and isn't a failure
        directory.clear()
        assert directory.member_user_names(['emea', 'nobody'], complete_only=True) == ['ben@x.com']

    def test_the_app_directory_uses_the_short_timeout_client(self, monkeypatch):
        from src.common import group_membership, workspace_client

        sentinel = object()
        monkeypatch.setattr(workspace_client, 'get_directory_lookup_client', lambda: sentinel)
        assert group_membership._default_client() is sentinel


# ----- team members ---------------------------------------------------------

class TestTeamGroupIds:
    @pytest.fixture
    def team(self, db_session):
        team = TeamDb(name='owners-1789', created_by='t', updated_by='t')
        db_session.add(team)
        db_session.flush()
        return team

    def test_adding_a_group_stores_its_ids(self, db_session, team):
        set_group_directory(GroupDirectory(client_factory=_ws))

        member = TeamsManager().add_team_member(
            db_session, team.id,
            TeamMemberCreate(member_type=MemberType.GROUP, member_identifier='approvers'), 'admin',
        )

        assert (member.member_group_id, member.member_group_external_id) == ('1001', EXT)

    def test_a_user_or_an_unresolved_group_is_stored_by_name_only(self, db_session, team, caplog):
        set_group_directory(GroupDirectory(client_factory=_ws))
        manager = TeamsManager()

        user = manager.add_team_member(
            db_session, team.id,
            TeamMemberCreate(member_type=MemberType.USER, member_identifier='ana@x.com'), 'admin',
        )
        with caplog.at_level(logging.WARNING):
            group = manager.add_team_member(
                db_session, team.id,
                TeamMemberCreate(member_type=MemberType.GROUP, member_identifier='nobody'), 'admin',
            )

        assert user.member_group_id is None
        assert group.member_group_id is None
        assert 'stored by its name only' in caplog.text

    def test_replacing_the_members_resolves_new_and_name_only_groups(self, db_session, team):
        db_session.add(TeamMemberDb(
            team_id=team.id, member_type='group', member_identifier='emea', added_by='t',
        ))
        db_session.flush()
        set_group_directory(GroupDirectory(client_factory=_ws))

        members = TeamsManager().replace_team_members(db_session, team.id, [
            TeamMemberCreate(member_type=MemberType.GROUP, member_identifier='emea'),
            TeamMemberCreate(member_type=MemberType.GROUP, member_identifier='approvers'),
        ], 'admin')

        ids = {m.member_identifier: (m.member_group_id, m.member_group_external_id) for m in members}
        assert ids == {'emea': ('1002', None), 'approvers': ('1001', EXT)}

    # The role override is written as the team code stores it: by name before #1503,
    # by role id (``app_role_override_id``) after it. These pass either way.

    @staticmethod
    def _assert_override_stored(row, role):
        """The stored column holds the role: its id once #1503 stores ids, else its name."""
        if 'app_role_override_id' in TeamMemberDb.__table__.columns:
            assert row.app_role_override_id == role.id
        else:
            assert row.app_role_override == role.name

    @pytest.fixture
    def role(self, db_session):
        from src.db_models.settings import AppRoleDb

        role = AppRoleDb(name='Approvers 1789')
        db_session.add(role)
        db_session.flush()
        return role

    def test_adding_a_group_with_a_role_override_stores_both(self, db_session, team, role):
        set_group_directory(GroupDirectory(client_factory=_ws))

        member = TeamsManager().add_team_member(
            db_session, team.id,
            TeamMemberCreate(
                member_type=MemberType.GROUP, member_identifier='approvers',
                app_role_override=role.name,
            ), 'admin',
        )

        assert (member.member_group_id, member.member_group_external_id) == ('1001', EXT)
        assert member.app_role_override == role.name
        self._assert_override_stored(db_session.get(TeamMemberDb, member.id), role)

    def test_replacing_the_members_keeps_overrides_and_group_ids_apart(self, db_session, team, role):
        db_session.add(TeamMemberDb(
            team_id=team.id, member_type='group', member_identifier='emea',
            member_group_id='1002', added_by='t',
        ))
        db_session.flush()
        set_group_directory(GroupDirectory(client_factory=_ws))

        members = TeamsManager().replace_team_members(db_session, team.id, [
            # was a group with ids, now a user: ids cleared, override set
            TeamMemberCreate(member_type=MemberType.USER, member_identifier='emea', app_role_override=role.name),
            # new group with an override
            TeamMemberCreate(member_type=MemberType.GROUP, member_identifier='approvers', app_role_override=role.name),
        ], 'admin')

        got = {
            m.member_identifier: (m.member_group_id, m.member_group_external_id, m.app_role_override)
            for m in members
        }
        assert got == {'emea': (None, None, role.name), 'approvers': ('1001', EXT, role.name)}
        for m in members:
            self._assert_override_stored(db_session.get(TeamMemberDb, m.id), role)

        # Changing only the override of a group entry keeps its ids
        from src.models.teams import TeamMemberUpdate

        approvers = next(m for m in members if m.member_identifier == 'approvers')
        cleared = TeamsManager().update_team_member(
            db_session, team.id, approvers.id, TeamMemberUpdate(app_role_override=None), 'admin',
        )
        assert (cleared.member_group_id, cleared.member_group_external_id, cleared.app_role_override) == (
            '1001', EXT, None,
        )
        updated = TeamsManager().update_team_member(
            db_session, team.id, approvers.id, TeamMemberUpdate(app_role_override=role.name), 'admin',
        )
        assert (updated.member_group_id, updated.member_group_external_id, updated.app_role_override) == (
            '1001', EXT, role.name,
        )
        self._assert_override_stored(db_session.get(TeamMemberDb, approvers.id), role)

        # Dropping the override leaves the group's ids alone
        members = TeamsManager().replace_team_members(db_session, team.id, [
            TeamMemberCreate(member_type=MemberType.GROUP, member_identifier='approvers'),
        ], 'admin')
        assert [(m.member_group_id, m.app_role_override) for m in members] == [('1001', None)]

    def test_owner_groups_are_read_by_their_stored_id(self, db_session, team):
        from src.common.workflow_executor import _with_group_owner_members
        from src.db_models.data_products import DataProductDb
        from src.repositories.entity_owners_repository import resolve_owner_group_names

        db_session.add(TeamMemberDb(
            team_id=team.id, member_type='group', member_identifier='approvers',
            member_group_id='1001', added_by='t',
        ))
        product = DataProductDb(id='dp-1789', owner_team_id=team.id)
        for attr, value in (('name', 'P'), ('status', 'draft'), ('version', '1.0.0')):
            if hasattr(DataProductDb, attr):
                setattr(product, attr, value)
        db_session.add(product)
        db_session.flush()

        assert resolve_owner_group_names(db_session, 'data_product', 'dp-1789') == [
            GroupRef('approvers', '1001', None),
        ]
        # Renamed in the workspace: still its members
        renamed = {'groups': [
            {'id': '1001', 'displayName': 'approvers-emea', 'members': ['user:ana@x.com']},
            {'id': '2001', 'displayName': 'approvers', 'members': ['user:eve@x.com']},
        ]}
        set_group_directory(GroupDirectory(client_factory=lambda: _ws(renamed)))
        assert _with_group_owner_members(db_session, 'data_product', 'dp-1789', []) == ['ana@x.com']


# ----- is_user_admin: email entries (decision 2) ----------------------------

class TestAdminEmailEntries:
    @staticmethod
    def _settings(entries):
        return SimpleNamespace(APP_ADMIN_DEFAULT_GROUPS=json.dumps(entries))

    def test_an_email_entry_names_that_user_whatever_the_groups(self):
        settings = self._settings(['admins', 'Boot.Strap@x.com'])

        assert is_user_admin([], settings, user_email='boot.strap@X.com')
        assert is_user_admin(['data-consumers'], settings, user_email='boot.strap@x.com')
        assert is_user_admin(None, settings, user_email='boot.strap@x.com')

    def test_an_email_entry_names_no_one_else(self):
        settings = self._settings(['admins', 'boot.strap@x.com'])

        assert not is_user_admin([], settings, user_email='eve@x.com')
        assert not is_user_admin([], settings)
        assert not is_user_admin(['data-consumers'], settings, user_email=None)

    def test_group_entries_still_match(self):
        settings = self._settings(['admins', 'ops'])

        assert is_user_admin(['Admins'], settings)
        assert is_user_admin(['ops'], settings, user_email='eve@x.com')
        assert not is_user_admin(['data-consumers'], settings, user_email='eve@x.com')

    def test_a_service_principal_application_id_entry_still_matches(self):
        """Its ``email`` is its application id: it matched through the old fallback."""
        app_id = '8c1b2a3d-0000-4000-8000-00000000abcd'
        settings = self._settings(['admins', app_id])

        assert is_user_admin([], settings, user_email=app_id.upper())
        assert not is_user_admin([], settings, user_email='9d2c3b4e-0000-4000-8000-00000000abcd')

    def test_the_bell_admin_check_and_feature_paths_pass_the_email(self):
        """The call sites hand the email over (no regression from dropping the
        email-as-group fallback): the read rule of products, for one."""
        from unittest.mock import patch

        from src.common import product_read_rule

        with patch('src.common.authorization.is_user_admin', return_value=True) as check:
            product_read_rule.lookup_member_project_ids(MagicMock(), 'boot.strap@x.com', [])
        assert check.call_args.kwargs.get('user_email') == 'boot.strap@x.com'


# ----- the migration ---------------------------------------------------------

_MIGRATION = 't3_group_principal_ids'


@pytest.fixture
def migration():
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / f'{_MIGRATION}.py'
    spec = importlib.util.spec_from_file_location(_MIGRATION, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _apply(conn, step):
    with Operations.context(MigrationContext.configure(conn)):
        step()


def _seed(conn, steps):
    conn.execute(sa.text(
        "CREATE TABLE team_members (id VARCHAR PRIMARY KEY, team_id VARCHAR, member_type VARCHAR, "
        "member_identifier VARCHAR, app_role_override VARCHAR, added_by VARCHAR)"
    ))
    conn.execute(sa.text("CREATE TABLE workflow_steps (id VARCHAR PRIMARY KEY, config TEXT)"))
    for row_id, kind, name in (('m1', 'group', 'approvers'), ('m2', 'group', 'gone'), ('m3', 'user', 'ana@x.com')):
        conn.execute(sa.text(
            "INSERT INTO team_members (id, team_id, member_type, member_identifier, added_by) "
            "VALUES (:id, 't', :kind, :name, 'x')"
        ), {'id': row_id, 'kind': kind, 'name': name})
    for row_id, config in steps.items():
        conn.execute(sa.text("INSERT INTO workflow_steps (id, config) VALUES (:id, :c)"),
                     {'id': row_id, 'c': config if isinstance(config, str) else json.dumps(config)})


class TestMigration:
    STEPS = {
        's1': {'approvers': 'requester, group:approvers,group:Sales%2C EMEA', 'require_all': False},
        's2': {'recipients': 'group:gone', 'template': 'request_submitted'},
        's3': {'approvers': 'group:approvers;id=999'},
        's4': {'message': 'group:approvers is not a principal key'},
        's5': 'not json {group:',
    }

    def test_it_revises_the_head_it_was_written_on(self, migration):
        assert migration.revision == _MIGRATION
        assert migration.down_revision == 'o6_compliance_value_is_default'
        assert len(migration.revision) <= 32

    def test_it_adds_the_columns_and_changes_no_row(self, tmp_path, migration, monkeypatch):
        """Lars's decision on #1990: no workspace lookup in the migration."""
        from src.common import workspace_client

        monkeypatch.setattr(
            workspace_client, 'get_directory_lookup_client',
            lambda: pytest.fail('the migration must not read the workspace'),
        )
        engine = create_engine(f"sqlite:///{tmp_path / 't3.db'}")
        with engine.begin() as conn:
            _seed(conn, self.STEPS)
            before = {r[0]: r[1] for r in conn.execute(sa.text("SELECT id, config FROM workflow_steps"))}
            _apply(conn, migration.upgrade)

            columns = {c['name'] for c in sa.inspect(conn).get_columns('team_members')}
            members = [tuple(r) for r in conn.execute(sa.text(
                "SELECT member_group_id, member_group_external_id FROM team_members"
            ))]
            after = {r[0]: r[1] for r in conn.execute(sa.text("SELECT id, config FROM workflow_steps"))}

        assert {'member_group_id', 'member_group_external_id'} <= columns
        assert members == [(None, None)] * 3
        assert after == before

    def test_upgrade_again_downgrade_and_upgrade_again(self, tmp_path, migration):
        engine = create_engine(f"sqlite:///{tmp_path / 't3r.db'}")
        with engine.begin() as conn:
            _seed(conn, self.STEPS)
            _apply(conn, migration.upgrade)
            # Ids stored by the app after the upgrade (a save, the lazy backfill)
            conn.execute(sa.text(
                "UPDATE team_members SET member_group_id = '1001' WHERE id = 'm1'"
            ))
            conn.execute(sa.text("UPDATE workflow_steps SET config = :c WHERE id = 's1'"), {'c': json.dumps(
                {'approvers': f'requester,group:approvers;id=1001;ext={EXT},group:Sales%2C EMEA;id=7'},
            )})
            _apply(conn, migration.upgrade)  # a retried upgrade: nothing changes
            assert conn.execute(sa.text(
                "SELECT member_group_id FROM team_members WHERE id = 'm1'"
            )).scalar() == '1001'

            _apply(conn, migration.downgrade)
            columns = {c['name'] for c in sa.inspect(conn).get_columns('team_members')}
            assert 'member_group_id' not in columns
            s1 = conn.execute(sa.text("SELECT config FROM workflow_steps WHERE id = 's1'")).scalar()
            assert json.loads(s1)['approvers'] == 'requester,group:approvers,group:Sales%2C EMEA'

            _apply(conn, migration.upgrade)
            columns = {c['name'] for c in sa.inspect(conn).get_columns('team_members')}
            assert {'member_group_id', 'member_group_external_id'} <= columns

    def test_the_downgrade_strips_the_ids_the_app_copied_from_a_step(self, tmp_path, migration):
        """A pending group approval created after the upgrade still reaches its group
        when the code before it reads the rows (Isaac review of item 7)."""
        engine = create_engine(f"sqlite:///{tmp_path / 't3d.db'}")
        target = f'group:approvers;id=1001;ext={EXT}'
        payload = json.dumps({'approver': target, 'others': ['group:Sales%2C EMEA;id=7', 'ana@x.com']})
        result = json.dumps({'resolved_targets': [[target, None], ['bob@x.com', None]]})
        with engine.begin() as conn:
            _seed(conn, {})
            conn.execute(sa.text(
                "CREATE TABLE notifications (id VARCHAR PRIMARY KEY, recipient VARCHAR, action_payload VARCHAR)"
            ))
            conn.execute(sa.text("CREATE TABLE workflow_step_executions (id VARCHAR PRIMARY KEY, result_data TEXT)"))
            _apply(conn, migration.upgrade)
            conn.execute(sa.text("INSERT INTO notifications VALUES ('n1', :r, :p), ('n2', 'ana@x.com', NULL)"),
                         {'r': target, 'p': payload})
            conn.execute(sa.text("INSERT INTO workflow_step_executions VALUES ('e1', :d)"), {'d': result})

            _apply(conn, migration.downgrade)

            rows = {r[0]: (r[1], r[2]) for r in conn.execute(sa.text("SELECT * FROM notifications"))}
            data = conn.execute(sa.text("SELECT result_data FROM workflow_step_executions")).scalar()

        assert rows['n1'][0] == 'group:approvers'
        assert json.loads(rows['n1'][1]) == {'approver': 'group:approvers', 'others': ['group:Sales%2C EMEA', 'ana@x.com']}
        assert rows['n2'] == ('ana@x.com', None)
        assert json.loads(data) == {'resolved_targets': [['group:approvers', None], ['bob@x.com', None]]}

    def test_no_team_members_table_is_left_alone(self, tmp_path, migration):
        engine = create_engine(f"sqlite:///{tmp_path / 't3e.db'}")
        with engine.begin() as conn:
            _apply(conn, migration.upgrade)
            assert 'team_members' not in sa.inspect(conn).get_table_names()

    def test_the_migration_reads_ids_the_way_the_app_does(self, migration):
        """Its own copy of the suffix rule matches ``group_principals``."""
        for value in ('a;id=1', f'a;id=1;ext={EXT}', 'a;b', 'a;id=', 'a;id=1 2'):
            assert bool(migration._ID_SUFFIX_RE.search(value)) == bool(split_group_ids(value).group_id)


# ----- from the review of this change ----------------------------------------

class TestReviewFixes:
    RENAMED_AWAY = {'groups': [
        # 1001 was deleted; a new group took its name
        {'id': '2001', 'displayName': 'approvers', 'members': ['user:eve@x.com']},
    ]}

    def test_a_deleted_groups_namesake_gets_nothing(self):
        directory = GroupDirectory(client_factory=lambda: _ws(self.RENAMED_AWAY))

        assert directory.members('approvers', '1001') is None
        assert directory.id_verdict(['eve@x.com'], '1001') is False
        assert directory.member_user_names([GroupRef('approvers', '1001')], complete_only=True) == []
        membership = _RecipientMembership(_user('eve@x.com', ['approvers']), [], directory=directory)
        assert not membership.in_group('approvers;id=1001')

    def test_a_group_read_in_part_by_id_falls_back_to_the_name(self):
        ws = _ws()
        real_get = ws.users.get.side_effect

        def _flaky(uid):
            if uid == 'u-ben@x.com':
                raise RuntimeError('timeout')
            return real_get(uid)

        ws.users.get.side_effect = _flaky
        directory = GroupDirectory(client_factory=lambda: ws)

        assert directory.id_verdict(['ben@x.com'], '1001') is None
        assert directory.id_verdict(['ana@x.com'], '1001') is True
        # Ben wasn't read: his token naming the group decides, not a final "no"
        membership = _RecipientMembership(_user('ben@x.com', ['approvers']), [], directory=directory)
        assert membership.in_group('approvers;id=1001')

    def test_a_group_read_in_part_by_id_is_not_read_again_by_its_name(self):
        """Isaac review of #1990: the group of the stored id was renamed, and another
        group now has its old name. A partial read by id must not fall back to a
        workspace read by the name, which would read that other group."""
        data = {
            'users': [{'userName': 'ana@x.com'}, {'userName': 'ben@x.com'},
                      {'userName': 'cy@x.com'}],
            'groups': [
                {'id': '1001', 'displayName': 'approvers-renamed',
                 'members': ['user:ana@x.com', 'user:ben@x.com']},
                {'id': '2002', 'displayName': 'approvers', 'members': ['user:cy@x.com']},
            ],
        }
        ws = _ws(data)
        real_get = ws.users.get.side_effect
        clock = _Clock()

        def _slow(uid):
            # A slow read: the group's read runs out of time after Ana (a deadline
            # cut, which doesn't mark the workspace down)
            clock.now += 31
            return real_get(uid)

        ws.users.get.side_effect = _slow
        directory = GroupDirectory(client_factory=lambda: ws, clock=clock)

        cy = _RecipientMembership(_user('cy@x.com'), [], directory=directory)
        assert not cy.in_group('approvers;id=1001')
        # The token's groups still decide, as for Ben above
        cy_token = _RecipientMembership(_user('cy@x.com', ['approvers']), [], directory=directory)
        assert cy_token.in_group('approvers;id=1001')

    def test_a_service_principal_member_counts_by_its_application_id(self):
        ws = MagicMock()
        ws.groups.get.return_value = SimpleNamespace(
            id='1001', display_name='approvers', members=[
                SimpleNamespace(value='sp-1', ref='ServicePrincipals/sp-1'),
            ],
        )
        ws.service_principals.get.return_value = SimpleNamespace(application_id='APP-123')
        directory = GroupDirectory(client_factory=lambda: ws)

        assert directory.id_verdict(['app-123'], '1001') is True
        assert directory.members_by_id('1001').user_names == ()

    def test_nesting_cut_at_the_depth_limit_is_not_complete(self):
        directory = GroupDirectory(client_factory=_ws, max_depth=0)

        group = directory.members('approvers')
        assert group.user_names == ('ana@x.com',)
        assert not group.complete
        assert directory.member_user_names(['approvers'], complete_only=True) == []

    def test_the_name_fallback_asks_the_workspace_with_the_name_as_stored(self):
        ws = _ws()
        membership = _RecipientMembership(_user('ana@x.com'), [], directory=GroupDirectory(lambda: ws))

        membership.in_group('Approvers')

        filters = [c.kwargs.get('filter') for c in ws.groups.list.call_args_list]
        assert 'displayName eq "Approvers"' in filters

    def test_a_lowercase_prefix_only_is_a_group_principal(self):
        assert parse_group_principal('GROUP:approvers') is None
        assert with_group_ids_in_spec('GROUP:approvers', {'approvers': GroupRef('approvers', '1')}) == (
            'GROUP:approvers'
        )


class TestCallerGroupsWithTheAppsClient:
    def test_uses_the_short_timeout_client_and_backs_off_after_a_failure(self):
        from src.controller.users_manager import UsersManager

        main, lookup = MagicMock(), MagicMock()
        lookup.users.list.side_effect = RuntimeError('timeout')
        manager = UsersManager(ws_client=main, lookup_client=lookup)

        assert manager._groups_via_app_client('ana@x.com', 'ana') == []
        assert manager._groups_via_app_client('ana@x.com', 'ana') == []
        assert lookup.users.list.call_count == 1
        main.users.list.assert_not_called()


class TestMigrationReviewFixes:
    def test_offline_adds_the_columns_without_inspecting(self, migration, monkeypatch):
        import io

        monkeypatch.setattr(migration, '_offline', lambda: True)
        buf = io.StringIO()
        ctx = MigrationContext.configure(dialect_name='postgresql', opts={'as_sql': True, 'output_buffer': buf})
        with Operations.context(ctx):
            migration.upgrade()
            migration.downgrade()

        sql = buf.getvalue()
        assert 'ADD COLUMN member_group_id' in sql and 'ADD COLUMN member_group_external_id' in sql
        assert 'DROP COLUMN member_group_id' in sql
