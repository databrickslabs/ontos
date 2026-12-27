"""Test the ap1 migration (team member role overrides stored by role id) through Alembic."""
import importlib.util
import logging
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

_NAME = 'ap1_team_override_role_id'


@pytest.fixture
def migration():
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / f'{_NAME}.py'
    spec = importlib.util.spec_from_file_location(_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _apply(conn, step):
    with Operations.context(MigrationContext.configure(conn)):
        step()


def _create_tables(conn):
    conn.execute(text("CREATE TABLE app_roles (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL)"))
    conn.execute(text(
        "CREATE TABLE team_members (id VARCHAR PRIMARY KEY, team_id VARCHAR NOT NULL, "
        "member_type VARCHAR NOT NULL, member_identifier VARCHAR NOT NULL, app_role_override VARCHAR)"
    ))
    conn.execute(text(
        "INSERT INTO app_roles VALUES ('role-admin', 'Admin'), ('role-steward', 'Data Steward')"
    ))
    conn.execute(text(
        "INSERT INTO team_members VALUES "
        "('m-admin', 't1', 'group', 'admins', 'Admin'), "
        "('m-padded', 't1', 'user', 'a@example.com', '  Data Steward '), "
        "('m-unknown', 't1', 'user', 'b@example.com', 'Retired Role'), "
        "('m-none', 't1', 'user', 'c@example.com', NULL), "
        "('m-blank', 't1', 'user', 'd@example.com', '   ')"
    ))


def _ids(conn):
    return dict(conn.execute(text("SELECT id, app_role_override_id FROM team_members")).all())


def test_revision_chains_onto_the_development_head(migration):
    assert migration.revision == _NAME
    assert migration.down_revision == 't3_group_principal_ids'
    assert len(migration.revision) <= 32


def test_upgrade_stores_role_ids_and_logs_names_that_match_no_role(tmp_path, migration, caplog):
    engine = create_engine(f"sqlite:///{tmp_path / 'ap1.db'}")
    with engine.begin() as conn:
        _create_tables(conn)

        with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
            _apply(conn, migration.upgrade)

        assert _ids(conn) == {
            'm-admin': 'role-admin',
            'm-padded': 'role-steward',
            'm-unknown': None,
            'm-none': None,
            'm-blank': None,
        }
        assert 'Retired Role' in caplog.text
        assert 'Admin' not in caplog.text
        columns = {c['name'] for c in sa.inspect(conn).get_columns('team_members')}
        assert 'app_role_override' not in columns
        assert 'app_role_override_id' in columns
        # SQLite reflection skips expression indexes, so read the catalog.
        indexes = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'"))}
        assert 'ix_team_members_lower_identifier' in indexes


def test_renamed_role_keeps_its_overrides(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 'ap1-rename.db'}")
    with engine.begin() as conn:
        _create_tables(conn)
        _apply(conn, migration.upgrade)

        conn.execute(text("UPDATE app_roles SET name = 'Administrators' WHERE id = 'role-admin'"))

        name = conn.execute(text(
            "SELECT r.name FROM team_members m JOIN app_roles r ON r.id = m.app_role_override_id "
            "WHERE m.id = 'm-admin'"
        )).scalar()
        assert name == 'Administrators'


def test_downgrade_writes_the_current_role_names_back(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 'ap1-down.db'}")
    with engine.begin() as conn:
        _create_tables(conn)
        _apply(conn, migration.upgrade)
        _apply(conn, migration.downgrade)

        names = dict(conn.execute(text("SELECT id, app_role_override FROM team_members")).all())
        assert names == {
            'm-admin': 'Admin',
            'm-padded': 'Data Steward',
            'm-unknown': None,
            'm-none': None,
            'm-blank': None,
        }
        columns = {c['name'] for c in sa.inspect(conn).get_columns('team_members')}
        assert 'app_role_override_id' not in columns


def test_upgrade_trims_padded_member_identifiers(tmp_path, migration):
    # The resolver finds override entries through lower(member_identifier), so a padded
    # legacy identifier would stop matching its user or group.
    engine = create_engine(f"sqlite:///{tmp_path / 'ap1-trim.db'}")
    with engine.begin() as conn:
        _create_tables(conn)
        conn.execute(text(
            "INSERT INTO team_members VALUES "
            "('m-padded-user', 't1', 'user', '  Pat@Example.com ', 'Admin'), "
            "('m-padded-group', 't1', 'group', ' data-stewards', 'Data Steward')"
        ))

        _apply(conn, migration.upgrade)

        identifiers = dict(conn.execute(text("SELECT id, member_identifier FROM team_members")).all())
        assert identifiers['m-padded-user'] == 'Pat@Example.com'
        assert identifiers['m-padded-group'] == 'data-stewards'
        assert identifiers['m-admin'] == 'admins'
        found = conn.execute(text(
            "SELECT id FROM team_members WHERE lower(member_identifier) = 'pat@example.com'"
        )).scalar()
        assert found == 'm-padded-user'


def test_upgrade_keeps_a_padded_identifier_that_would_duplicate_an_entry(tmp_path, migration, caplog):
    engine = create_engine(f"sqlite:///{tmp_path / 'ap1-twin.db'}")
    with engine.begin() as conn:
        _create_tables(conn)
        conn.execute(text(
            "INSERT INTO team_members VALUES "
            "('m-twin', 't1', 'user', ' A@example.com', 'Admin'), "
            "('m-other-team', 't2', 'user', ' a@example.com ', 'Admin')"
        ))

        with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
            _apply(conn, migration.upgrade)

        identifiers = dict(conn.execute(text("SELECT id, member_identifier FROM team_members")).all())
        # t1 already has 'a@example.com' (m-padded): trimming m-twin would make a second entry
        assert identifiers['m-twin'] == ' A@example.com'
        assert 'm-twin' in caplog.text
        # In another team there is no twin, so it is trimmed
        assert identifiers['m-other-team'] == 'a@example.com'

        # Both of t1's entries for the user still grant their roles: m-padded (Data
        # Steward) and the padded twin m-twin (Admin), as before the upgrade, when the
        # resolver trimmed whole teams' entries. The lookup is the resolver's own.
        assert _override_role_ids(conn, 'A@Example.com') == ['role-steward', 'role-admin']


def _override_role_ids(conn, user):
    """Role ids the resolver grants *user* through t1's entries on the migrated table."""
    from src.common.team_role_override import team_role_overrides
    from src.db_models.teams import member_identifier_key

    members = sa.table(
        'team_members', sa.column('id'), sa.column('team_id'), sa.column('member_type'),
        sa.column('member_identifier'), sa.column('app_role_override_id'),
    )
    rows = conn.execute(
        sa.select(members.c.member_type, members.c.member_identifier, members.c.app_role_override_id)
        .where(
            members.c.team_id == 't1',
            members.c.app_role_override_id.isnot(None),
            member_identifier_key(members.c.member_identifier).in_([user.strip().lower()]),
        )
        .order_by(members.c.id)
    ).all()
    return team_role_overrides(rows, user, [])


def test_a_kept_twin_padded_with_tabs_still_grants_its_role(tmp_path, migration):
    # SQL trim() drops spaces only; Python's strip() (the caller's name) any whitespace
    engine = create_engine(f"sqlite:///{tmp_path / 'ap1-tab.db'}")
    with engine.begin() as conn:
        _create_tables(conn)
        conn.execute(text("INSERT INTO team_members VALUES ('m-tab', 't1', 'user', '\tA@example.com\n', 'Admin')"))

        _apply(conn, migration.upgrade)

        identifiers = dict(conn.execute(text("SELECT id, member_identifier FROM team_members")).all())
        assert identifiers['m-tab'] == ' A@example.com '  # still distinct from m-padded's entry
        assert _override_role_ids(conn, '\tA@Example.com ') == ['role-steward', 'role-admin']


def test_padded_twins_without_an_unpadded_entry_trim_the_first(tmp_path, migration, caplog):
    # Trimming one of them duplicates nothing; the second would, so it stays padded
    engine = create_engine(f"sqlite:///{tmp_path / 'ap1-twins.db'}")
    with engine.begin() as conn:
        _create_tables(conn)
        conn.execute(text(
            "INSERT INTO team_members VALUES "
            "('m-p1', 't3', 'user', ' e@example.com', 'Admin'), "
            "('m-p2', 't3', 'user', 'E@example.com  ', 'Data Steward')"
        ))

        with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
            _apply(conn, migration.upgrade)

        identifiers = dict(conn.execute(text("SELECT id, member_identifier FROM team_members")).all())
        assert identifiers['m-p1'] == 'e@example.com'
        assert identifiers['m-p2'] == 'E@example.com  '
        assert 'm-p2' in caplog.text and 'm-p1' not in caplog.text
