"""Migration ad5_owner_group_principal (#1795, review of #2130).

The CHECK ties ``user_email`` and ``group_id`` to ``principal_type``; the upgrade is safe to
run again over a schema that has the columns; the downgrade copes with group rows and with
user rows without an email. On SQLite and, when one is configured, on Postgres.
"""
import importlib.util
import os
import uuid
from pathlib import Path

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, pool, text
from sqlalchemy.exc import IntegrityError

_NAME = 'ad5_owner_group_principal'
_CHECK = 'ck_business_owners_principal'
_PG_URL = (
    os.environ.get('MIGRATION_TEST_PG_URL')
    or os.environ.get('SEARCH_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
)


@pytest.fixture
def migration():
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / f'{_NAME}.py'
    spec = importlib.util.spec_from_file_location(_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=['sqlite', 'postgres'])
def engine(request, tmp_path):
    """An engine on an empty database (Postgres: a schema of its own)."""
    if request.param == 'sqlite':
        eng = create_engine(f"sqlite:///{tmp_path / 'ad5.db'}")
        yield eng
        eng.dispose()
        return
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set')
    try:
        admin = create_engine(_PG_URL, poolclass=pool.NullPool)
        with admin.connect() as conn:
            conn.execute(text('SELECT 1'))
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')
    schema = f'ad5_it_{uuid.uuid4().hex[:8]}'
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    eng = create_engine(_PG_URL, poolclass=pool.NullPool,
                        connect_args={'options': f'-csearch_path={schema}'})
    try:
        yield eng
    finally:
        eng.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _apply(engine, step):
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        step()


def _before_ad5(engine):
    """business_owners as development has it: every owner a user, with an email."""
    id_type = 'UUID' if engine.dialect.name == 'postgresql' else 'VARCHAR'
    with engine.begin() as conn:
        conn.execute(text(
            f"CREATE TABLE business_owners (id {id_type} PRIMARY KEY, "
            "object_type VARCHAR NOT NULL, object_id VARCHAR NOT NULL, "
            "user_email VARCHAR NOT NULL, user_name VARCHAR, role_id VARCHAR NOT NULL, "
            "is_active BOOLEAN NOT NULL)"
        ))


def _insert(engine, *, principal=None, email=None, group_id=None, name=None):
    row_id = str(uuid.uuid4())
    values = {'id': row_id, 'email': email, 'name': name}
    columns, params = 'id, object_type, object_id, user_email, user_name, role_id, is_active', \
        ":id, 'data_domain', 'd-1', :email, :name, 'r-1', true"
    if principal is not None:
        columns += ', principal_type, group_id'
        params += ', :principal, :group_id'
        values.update(principal=principal, group_id=group_id)
    with engine.begin() as conn:
        conn.execute(text(f"INSERT INTO business_owners ({columns}) VALUES ({params})"), values)
    return row_id


def _rows(engine):
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT CAST(id AS VARCHAR), user_email, is_active FROM business_owners"
        )).all()
    return {row_id: (email, active) for row_id, email, active in rows}


def _columns(engine):
    return {c['name']: c for c in sa.inspect(engine).get_columns('business_owners')}


def _checks(engine):
    return {c['name'] for c in sa.inspect(engine).get_check_constraints('business_owners')}


def _drop_check(engine, migration):
    def drop():
        with migration.op.batch_alter_table('business_owners') as batch:
            batch.drop_constraint(_CHECK, type_='check')
    _apply(engine, drop)


def test_the_check_ties_email_and_group_id_to_the_principal(engine, migration):
    assert migration.down_revision == 'o6_compliance_value_is_default'
    _before_ad5(engine)
    _apply(engine, migration.upgrade)
    assert _CHECK in _checks(engine)

    _insert(engine, principal='user', email='ana@example.com')
    _insert(engine, principal='group', group_id='ws-123', name='Data Platform')
    for bad in (
        dict(principal='user'),                                  # user without an email
        dict(principal='user', email='a@x.com', group_id='g'),   # user with a group id
        dict(principal='group', name='Data Platform'),           # group without a group id
        dict(principal='group', email='a@x.com', group_id='g'),  # group with an email
        dict(principal='team', email='a@x.com'),                 # neither
    ):
        with pytest.raises(IntegrityError):
            _insert(engine, **bad)


def test_the_upgrade_runs_again_over_the_columns_and_repairs_emailless_users(
    engine, migration,
):
    _before_ad5(engine)
    _apply(engine, migration.upgrade)
    # The schema an earlier build of ad5 left: the columns, no CHECK, a user without email
    _drop_check(engine, migration)
    kept = _insert(engine, principal='user', email='ana@example.com')
    emailless = _insert(engine, principal='user', name='Data Platform')

    _apply(engine, migration.upgrade)

    assert _CHECK in _checks(engine)
    assert set(_columns(engine)) >= {'principal_type', 'group_id'}
    rows = _rows(engine)
    assert rows[kept] == ('ana@example.com', True)
    assert rows[emailless] == (f'unknown-owner:{emailless}', False)


def test_the_downgrade_copes_with_groups_and_emailless_users(engine, migration):
    _before_ad5(engine)
    _apply(engine, migration.upgrade)
    user = _insert(engine, principal='user', email='ana@example.com')
    group = _insert(engine, principal='group', group_id='ws-123', name='Data Platform')
    # Rows a build without the CHECK could store
    _drop_check(engine, migration)
    emailless = _insert(engine, principal='user', name='Data Platform')
    group_without_id = _insert(engine, principal='group', name='Ops')

    _apply(engine, migration.downgrade)

    columns = _columns(engine)
    assert 'principal_type' not in columns and 'group_id' not in columns
    assert columns['user_email']['nullable'] is False
    assert _rows(engine) == {
        user: ('ana@example.com', True),
        group: ('group:ws-123', False),
        emailless: (f'unknown-owner:{emailless}', False),
        group_without_id: (f'group:{group_without_id}', False),
    }
