"""Lazy backfill of name-only team groups (Lars's decision on #1990, #1789).

A team group stored by its name only (the startup Admin Team, demo data, rows the
migration couldn't resolve) gets its SCIM id and ``externalId`` on its first lookup
through ``GroupDirectory``, best effort:

- the ids are stored on that first lookup, and a later lookup reads the group by id;
- a failed lookup keeps it name-only, and it is tried again after the back-off;
- nothing reads the workspace at startup.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.common.group_membership import GroupDirectory, set_group_directory
from src.common.group_principals import GroupRef
from src.common.mock_directory import MockDirectory
from src.db_models.data_products import DataProductDb
from src.db_models.teams import TeamDb, TeamMemberDb

EXT = '5f0c1d2e-0000-4000-8000-000000000001'
DIRECTORY = {
    'users': [{'userName': 'ana@x.com'}, {'userName': 'ben@x.com'}, {'userName': 'eve@x.com'}],
    'groups': [
        {'id': '1001', 'externalId': EXT, 'displayName': 'approvers',
         'members': ['user:ana@x.com', 'group:emea']},
        {'id': '1002', 'displayName': 'emea', 'members': ['user:ben@x.com']},
    ],
}
# ``approvers`` renamed, and a new group took its old name
RENAMED = {
    'users': DIRECTORY['users'],
    'groups': [
        {'id': '1001', 'externalId': EXT, 'displayName': 'approvers-emea',
         'members': ['user:ana@x.com', 'group:emea']},
        {'id': '1002', 'displayName': 'emea', 'members': ['user:ben@x.com']},
        {'id': '2001', 'displayName': 'approvers', 'members': ['user:eve@x.com']},
    ],
}
PRODUCT = 'dp-1990-backfill'


def _ws(data=DIRECTORY):
    ws = MagicMock()
    MockDirectory(data).install(ws)
    return ws


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _owners(db):
    from src.common.workflow_executor import _with_group_owner_members

    return _with_group_owner_members(db, 'data_product', PRODUCT, [])


def _ids(db, member):
    db.refresh(member)
    return member.member_group_id, member.member_group_external_id


@pytest.fixture
def team(db_session):
    team = TeamDb(name='owners-1990-backfill', created_by='t', updated_by='t')
    db_session.add(team)
    db_session.flush()
    product = DataProductDb(id=PRODUCT, owner_team_id=team.id)
    for attr, value in (('name', 'P'), ('status', 'draft'), ('version', '1.0.0')):
        if hasattr(DataProductDb, attr):
            setattr(product, attr, value)
    db_session.add(product)
    db_session.flush()
    return team


@pytest.fixture
def name_only(db_session, team):
    """A group stored by its name only, as the startup Admin Team and the demo data do."""
    member = TeamMemberDb(
        team_id=team.id, member_type='group', member_identifier='approvers', added_by='t',
    )
    db_session.add(member)
    db_session.flush()
    return member


class TestBackfillOnFirstLookup:
    def test_the_first_lookup_stores_the_ids(self, db_session, name_only):
        set_group_directory(GroupDirectory(client_factory=_ws))

        assert _owners(db_session) == ['ana@x.com', 'ben@x.com']

        assert _ids(db_session, name_only) == ('1001', EXT)

    def test_a_later_lookup_uses_the_stored_id(self, db_session, name_only):
        set_group_directory(GroupDirectory(client_factory=_ws))
        _owners(db_session)

        # Renamed in the workspace, a namesake took its old name; a fresh process
        ws = _ws(RENAMED)
        set_group_directory(GroupDirectory(client_factory=lambda: ws))

        assert _owners(db_session) == ['ana@x.com', 'ben@x.com']
        assert [c.args[0] for c in ws.groups.get.call_args_list][:1] == ['1001']
        assert not any(
            'approvers' in str(c.kwargs.get('filter')) for c in ws.groups.list.call_args_list
        )
        assert _ids(db_session, name_only) == ('1001', EXT)

    def test_without_the_backfill_the_rename_would_have_moved_it(self, db_session, name_only):
        # The same rename with the row still name-only: the namesake's members
        set_group_directory(GroupDirectory(client_factory=lambda: _ws(RENAMED)))

        assert _owners(db_session) == ['eve@x.com']
        # ... and that lookup stored the namesake's id: it is the group of that name now
        assert _ids(db_session, name_only) == ('2001', None)

    def test_a_row_with_an_id_and_a_user_row_are_left_alone(self, db_session, team, name_only):
        with_id = TeamMemberDb(
            team_id=team.id, member_type='group', member_identifier='emea',
            member_group_id='1002', member_group_external_id='kept', added_by='t',
        )
        user = TeamMemberDb(
            team_id=team.id, member_type='user', member_identifier='approvers', added_by='t',
        )
        db_session.add_all([with_id, user])
        db_session.flush()
        set_group_directory(GroupDirectory(client_factory=_ws))

        _owners(db_session)

        assert _ids(db_session, name_only) == ('1001', EXT)
        assert _ids(db_session, with_id) == ('1002', 'kept')
        assert _ids(db_session, user) == (None, None)

    def test_only_the_owner_teams_rows_are_written(self, db_session, name_only):
        other_team = TeamDb(name='other-1990-backfill', created_by='t', updated_by='t')
        db_session.add(other_team)
        db_session.flush()
        other = TeamMemberDb(
            team_id=other_team.id, member_type='group', member_identifier='approvers', added_by='t',
        )
        db_session.add(other)
        db_session.flush()
        set_group_directory(GroupDirectory(client_factory=_ws))

        _owners(db_session)

        assert _ids(db_session, name_only) == ('1001', EXT)
        assert _ids(db_session, other) == (None, None)


class TestAFailedLookupStaysNameOnly:
    def test_a_failure_keeps_it_name_only_and_it_is_retried_after_the_back_off(
        self, db_session, name_only,
    ):
        clock, state = _Clock(), {'up': False}
        ws_down = MagicMock()
        ws_down.groups.list.side_effect = RuntimeError('SCIM unavailable')
        ws_up = _ws()
        directory = GroupDirectory(
            client_factory=lambda: ws_up if state['up'] else ws_down,
            failure_ttl=60, clock=clock,
        )
        set_group_directory(directory)

        assert _owners(db_session) == []
        assert _ids(db_session, name_only) == (None, None)

        # Back within the back-off: the workspace isn't asked again
        state['up'] = True
        assert _owners(db_session) == []
        assert ws_up.groups.list.call_count == 0
        assert _ids(db_session, name_only) == (None, None)

        # After it: read and stored
        clock.now += 61
        assert _owners(db_session) == ['ana@x.com', 'ben@x.com']
        assert _ids(db_session, name_only) == ('1001', EXT)

    def test_a_group_the_workspace_does_not_have_stays_name_only(self, db_session, team):
        member = TeamMemberDb(
            team_id=team.id, member_type='group', member_identifier='nobody', added_by='t',
        )
        db_session.add(member)
        db_session.flush()
        set_group_directory(GroupDirectory(client_factory=_ws))

        assert _owners(db_session) == []
        assert _ids(db_session, member) == (None, None)

    def test_a_failed_write_leaves_the_answer_and_the_transaction_alone(
        self, db_session, name_only, caplog,
    ):
        set_group_directory(GroupDirectory(client_factory=_ws))

        with patch.object(db_session, 'begin_nested', side_effect=RuntimeError('locked')):
            assert _owners(db_session) == ['ana@x.com', 'ben@x.com']

        assert 'stay name-only' in caplog.text
        assert _ids(db_session, name_only) == (None, None)
        # The session still works, and the next lookup stores the ids
        assert _owners(db_session) == ['ana@x.com', 'ben@x.com']
        assert _ids(db_session, name_only) == ('1001', EXT)

    def test_a_db_error_inside_the_savepoint_is_rolled_back_to_it(
        self, db_session, team, name_only, caplog,
    ):
        from sqlalchemy import text
        from sqlalchemy.orm import Query

        # The step's own write, made before the lookup, must survive
        team.description = 'kept by the step'
        set_group_directory(GroupDirectory(client_factory=_ws))
        real_all = Query.all

        def _failing_all(query):
            # Only the backfill's query of whole rows (the owner lookup reads columns)
            if [d['type'] for d in query.column_descriptions] == [TeamMemberDb]:
                db_session.execute(text('SELECT * FROM no_such_table_1990'))
            return real_all(query)

        with patch.object(Query, 'all', _failing_all):
            assert _owners(db_session) == ['ana@x.com', 'ben@x.com']

        assert 'stay name-only' in caplog.text
        assert _ids(db_session, name_only) == (None, None)
        db_session.refresh(team)
        assert team.description == 'kept by the step'
        assert _owners(db_session) == ['ana@x.com', 'ben@x.com']
        assert _ids(db_session, name_only) == ('1001', EXT)

    def test_a_flush_error_of_the_steps_own_changes_is_not_hidden(self, db_session, name_only):
        from src.repositories.entity_owners_repository import store_owner_group_ids

        with patch.object(db_session, 'flush', side_effect=RuntimeError('step flush failed')), \
                pytest.raises(RuntimeError, match='step flush failed'):
            store_owner_group_ids(
                db_session, 'data_product', PRODUCT, [GroupRef('approvers', '1001', EXT)],
            )

    def test_a_name_stored_with_surrounding_whitespace_is_matched(self, db_session, team):
        member = TeamMemberDb(
            team_id=team.id, member_type='group', member_identifier='\tApprovers \n', added_by='t',
        )
        db_session.add(member)
        db_session.flush()
        set_group_directory(GroupDirectory(client_factory=_ws))

        assert _owners(db_session) == ['ana@x.com', 'ben@x.com']
        assert _ids(db_session, member) == ('1001', EXT)


class TestDirectoryReportsNameOnlyGroups:
    def test_on_resolved_gets_the_ids_of_name_only_groups_only(self):
        directory = GroupDirectory(client_factory=_ws)
        found = []

        directory.member_user_names(
            ['approvers', GroupRef('emea', '1002'), 'nobody'], on_resolved=found.append,
        )

        assert found == [GroupRef('approvers', '1001', EXT)]

    def test_a_group_read_in_part_still_reports_its_ids(self):
        directory = GroupDirectory(client_factory=_ws, max_depth=0)
        found = []

        assert directory.member_user_names(
            ['approvers'], complete_only=True, on_resolved=found.append,
        ) == []
        assert found == [GroupRef('approvers', '1001', EXT)]

    def test_a_failing_callback_does_not_change_the_answer(self):
        directory = GroupDirectory(client_factory=_ws)

        def _boom(ref):
            raise RuntimeError('db down')

        assert directory.member_user_names(['approvers'], on_resolved=_boom) == [
            'ana@x.com', 'ben@x.com',
        ]


class TestNoWorkspaceReadAtStartup:
    def test_the_admin_team_is_created_name_only_without_a_read(self, db_session):
        from src.controller.settings_manager import SettingsManager

        for existing in db_session.query(TeamDb).filter(TeamDb.name == 'Admin Team').all():
            db_session.delete(existing)
        db_session.flush()

        def _no_read():
            pytest.fail('the workspace was read at startup')

        from src.db_models.settings import AppRoleDb
        from src.repositories.settings_repository import app_role_repo

        # After #1503 the Admin Team is seeded only once the Admin role exists, and its
        # override is stored by that role's id; before it, by the name 'Admin'.
        admin_role = db_session.query(AppRoleDb).filter(AppRoleDb.name == 'Admin').first()
        if admin_role is None:
            admin_role = AppRoleDb(name='Admin')
            db_session.add(admin_role)
            db_session.flush()

        set_group_directory(GroupDirectory(client_factory=_no_read))
        fake = SimpleNamespace(
            _db=db_session,
            _settings=SimpleNamespace(APP_ADMIN_DEFAULT_GROUPS=json.dumps(['approvers'])),
            app_role_repo=app_role_repo,
        )

        SettingsManager.ensure_default_team_and_project(fake)

        team = db_session.query(TeamDb).filter(TeamDb.name == 'Admin Team').one()
        rows = db_session.query(TeamMemberDb).filter(TeamMemberDb.team_id == team.id).all()
        assert [(r.member_identifier, r.member_group_id, r.member_group_external_id) for r in rows] == [
            ('approvers', None, None),
        ]
        # The override is stored next to the (empty) group ids, as the team code stores it
        if 'app_role_override_id' in TeamMemberDb.__table__.columns:
            assert rows[0].app_role_override_id == admin_role.id
        else:
            assert rows[0].app_role_override == 'Admin'


class TestUpgradeLeavesItToTheBackfill:
    """Lars's decision on #1990: ``t3_group_principal_ids`` only adds the columns."""

    @staticmethod
    def _migration():
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / 't3_group_principal_ids.py'
        spec = importlib.util.spec_from_file_location('t3_group_principal_ids_backfill', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_without_a_workspace_client_the_upgrade_is_instant_and_the_first_lookup_backfills(
        self, tmp_path, monkeypatch,
    ):
        """On a database of its own whose ``team_members`` predates t3 (no id columns)."""
        import time

        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy.orm import Session

        from src.common import database, workspace_client

        asked = []

        def _no_client():
            asked.append('client')
            raise ValueError('default auth: cannot configure default credentials')

        monkeypatch.setattr(workspace_client, 'get_directory_lookup_client', _no_client)
        monkeypatch.setattr(workspace_client, 'get_workspace_client', _no_client)
        engine = sa.create_engine(f"sqlite:///{tmp_path / 't3_backfill.db'}")
        database.Base.metadata.create_all(engine)
        with engine.begin() as conn:
            for column in ('member_group_id', 'member_group_external_id'):
                conn.execute(sa.text(f'ALTER TABLE team_members DROP COLUMN {column}'))
            conn.execute(sa.text(
                "INSERT INTO teams (id, name, created_by, updated_by, created_at, updated_at) "
                "VALUES ('t-1990', 'owners', 't', 't', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ))
            conn.execute(sa.text(
                "INSERT INTO team_members (id, team_id, member_type, member_identifier, added_by, "
                "created_at, updated_at) VALUES ('m-1990', 't-1990', 'group', 'approvers', 't', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ))

            started = time.monotonic()
            with Operations.context(MigrationContext.configure(conn)):
                self._migration().upgrade()
            assert time.monotonic() - started < 1.0
            assert asked == []  # no workspace client was even asked for

            columns = {c['name'] for c in sa.inspect(conn).get_columns('team_members')}
            assert {'member_group_id', 'member_group_external_id'} <= columns
            assert conn.execute(sa.text(
                "SELECT member_group_id, member_group_external_id FROM team_members"
            )).one() == (None, None)

        # The first lookup in the app stores its ids
        with Session(engine) as db:
            product = DataProductDb(id=PRODUCT, owner_team_id='t-1990')
            for attr, value in (('name', 'P'), ('status', 'draft'), ('version', '1.0.0')):
                if hasattr(DataProductDb, attr):
                    setattr(product, attr, value)
            db.add(product)
            db.flush()
            set_group_directory(GroupDirectory(client_factory=_ws))

            assert _owners(db) == ['ana@x.com', 'ben@x.com']
            member = db.get(TeamMemberDb, 'm-1990')
            assert _ids(db, member) == ('1001', EXT)
