"""aq1 adds data_contracts' lineage columns where they are missing, on Postgres (#813).

``parent_contract_id``, ``base_name`` and ``change_summary`` entered ``DataContractDb``
without a migration. A database whose tables predate them and that startup then
stamped at the head (``init_db``: no ``alembic_version`` -> ``create_all`` + stamp)
never got them, and every ``SELECT`` over the model fails with ``UndefinedColumn``.

Three kinds of install, each upgraded from aq1's parent to the head:

- a fresh install (``create_all`` + stamp): already has everything, aq1 changes nothing;
- a database that lacks the three columns (their index and foreign key with them):
  aq1 adds them, keeps the rows and the ORM can read the table again;
- a database that has the columns but lacks the index or foreign key: aq1 adds those.

Running aq1 a second time is a no-op. ``j1_add_version_family_id`` reads
``parent_contract_id`` in its backfill, so it gets the same guard; checked by running
its ``upgrade()`` on a table without the column.

Migrations run the way startup runs them: AUTOCOMMIT, no transaction wrapper.
The module **auto-skips** without a Postgres URL (``MIGRATION_TEST_PG_URL`` or
``SEARCH_TEST_PG_URL``). Each test builds the app's tables in its own schema and drops it.
"""

import importlib.util
import os
import uuid
from collections.abc import Iterator
from typing import NamedTuple

import pytest
from alembic import context
from alembic.operations import Operations
from alembic.runtime.environment import EnvironmentContext
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, pool, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.common.database import Base
from src.db_models.data_contracts import DataContractDb
from src.tests.alembic_twins import alembic_config, script_directory

_PG_URL = (
    os.environ.get('MIGRATION_TEST_PG_URL')
    or os.environ.get('SEARCH_TEST_PG_URL')
    or os.environ.get('SCHEDULER_TEST_PG_URL')
)
AQ1 = 'aq1_dc_lineage_cols_repair'
LINEAGE_COLUMNS = ('parent_contract_id', 'base_name', 'change_summary')


class Db(NamedTuple):
    engine: Engine
    schema: str


def _check_pg_or_skip() -> None:
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: the aq1 repair is checked on Postgres')
    try:
        eng = create_engine(_PG_URL)
        with eng.connect() as c:
            c.execute(text('SELECT 1'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')


def _aq1_parent() -> str:
    rev = script_directory().get_revision(AQ1)
    assert rev is not None, f'{AQ1} is missing from the migration chain'
    assert isinstance(rev.down_revision, str)
    return rev.down_revision


@pytest.fixture()
def db() -> Iterator[Db]:
    """A fresh install built the way startup builds one, stamped at aq1's parent."""
    _check_pg_or_skip()
    admin = create_engine(_PG_URL)
    schema = f'aq1_repair_it_{uuid.uuid4().hex[:8]}'
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        _PG_URL,
        isolation_level='AUTOCOMMIT',
        poolclass=pool.NullPool,
        connect_args={'options': f'-csearch_path={schema}'},
    )
    try:
        Base.metadata.create_all(bind=engine)
        with engine.connect() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text('INSERT INTO alembic_version VALUES (:v)'), {'v': _aq1_parent()})
        yield Db(engine, schema)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _migrate(db: Db, direction: str, target: str) -> None:
    """``alembic upgrade|downgrade <target>`` on this schema, running every step's SQL."""
    script = script_directory()

    def steps(rev, _context):
        if direction == 'upgrade':
            return script._upgrade_revs(target, rev)
        return script._downgrade_revs(target, rev)

    with (
        db.engine.connect() as conn,
        EnvironmentContext(alembic_config(), script, fn=steps, destination_rev=target),
    ):
        context.configure(
            connection=conn,
            transactional_ddl=False,
            transaction_per_migration=False,
            version_table_schema=db.schema,
        )
        context.run_migrations()


def _columns(db: Db) -> set[str]:
    return {c['name'] for c in inspect(db.engine).get_columns('data_contracts', schema=db.schema)}


def _parent_fks(db: Db) -> list[dict]:
    return [
        fk
        for fk in inspect(db.engine).get_foreign_keys('data_contracts', schema=db.schema)
        if fk['constrained_columns'] == ['parent_contract_id']
    ]


def _indexed_columns(db: Db) -> list[tuple[str, ...]]:
    return [
        tuple(ix['column_names'])
        for ix in inspect(db.engine).get_indexes('data_contracts', schema=db.schema)
    ]


def _assert_repaired(db: Db) -> None:
    assert set(LINEAGE_COLUMNS) <= _columns(db)
    fks = _parent_fks(db)
    assert len(fks) == 1, f'exactly one parent foreign key, got {fks}'
    assert fks[0]['referred_table'] == 'data_contracts'
    assert fks[0]['referred_columns'] == ['id']
    assert (fks[0].get('options') or {}).get('ondelete', '').upper() == 'SET NULL'
    indexed = _indexed_columns(db)
    assert indexed.count(('parent_contract_id',)) == 1
    assert indexed.count(('base_name',)) == 1


def _insert_contract(db: Db, contract_id: str) -> None:
    with db.engine.connect() as conn:
        conn.execute(
            text(
                "INSERT INTO data_contracts (id, name, kind, api_version, version, status, published, "
                "publication_scope, version_family_id) "
                "VALUES (:id, :name, 'DataContract', 'v3.1.0', '1.0.0', 'draft', false, 'none', :id)"
            ),
            {'id': contract_id, 'name': f'contract {contract_id}'},
        )


def _drop_lineage_columns(db: Db) -> None:
    """What a database created before ce378b26 and stamped at the head looks like."""
    with db.engine.connect() as conn:
        for col in LINEAGE_COLUMNS:
            conn.execute(text(f'ALTER TABLE data_contracts DROP COLUMN {col}'))


def test_fresh_install_is_unchanged(db: Db) -> None:
    _assert_repaired(db)
    before = (_columns(db), _parent_fks(db), sorted(_indexed_columns(db)))

    _migrate(db, 'upgrade', 'head')

    assert (_columns(db), _parent_fks(db), sorted(_indexed_columns(db))) == before


def test_missing_columns_are_added_and_rows_kept(db: Db) -> None:
    _insert_contract(db, 'c-old-1')
    _drop_lineage_columns(db)
    assert not set(LINEAGE_COLUMNS) & _columns(db)

    _migrate(db, 'upgrade', 'head')

    _assert_repaired(db)
    with Session(db.engine) as session:
        rows = session.query(DataContractDb).all()  # the SELECT that failed in #813
    assert [(r.id, r.parent_contract_id, r.base_name, r.change_summary) for r in rows] == [
        ('c-old-1', None, None, None)
    ]
    # The foreign key behaves like the model's: deleting a parent clears the link.
    _insert_contract(db, 'c-child')
    with db.engine.connect() as conn:
        conn.execute(text("UPDATE data_contracts SET parent_contract_id = 'c-old-1' WHERE id = 'c-child'"))
        conn.execute(text("DELETE FROM data_contracts WHERE id = 'c-old-1'"))
        parent = conn.execute(text("SELECT parent_contract_id FROM data_contracts WHERE id = 'c-child'")).scalar()
    assert parent is None


def test_missing_index_and_foreign_key_are_added(db: Db) -> None:
    with db.engine.connect() as conn:
        for fk in _parent_fks(db):
            conn.execute(text(f'ALTER TABLE data_contracts DROP CONSTRAINT "{fk["name"]}"'))
        conn.execute(text('DROP INDEX ix_data_contracts_parent_contract_id'))
        conn.execute(text('DROP INDEX ix_data_contracts_base_name'))
    _insert_contract(db, 'c-orphan')
    with db.engine.connect() as conn:
        # Without the key a dangling link could be written; it must not block the repair.
        conn.execute(text("UPDATE data_contracts SET parent_contract_id = 'gone' WHERE id = 'c-orphan'"))

    _migrate(db, 'upgrade', 'head')

    _assert_repaired(db)
    with db.engine.connect() as conn:
        parent = conn.execute(text("SELECT parent_contract_id FROM data_contracts WHERE id = 'c-orphan'")).scalar()
    assert parent is None


def test_running_aq1_again_is_a_no_op(db: Db) -> None:
    _drop_lineage_columns(db)
    _migrate(db, 'upgrade', 'head')
    after_first = (_columns(db), _parent_fks(db), sorted(_indexed_columns(db)))

    _migrate(db, 'downgrade', _aq1_parent())
    # The columns are part of the model: the downgrade leaves them in place.
    assert set(LINEAGE_COLUMNS) <= _columns(db)
    _migrate(db, 'upgrade', 'head')

    assert (_columns(db), _parent_fks(db), sorted(_indexed_columns(db))) == after_first
    _assert_repaired(db)


def test_j1_backfill_runs_without_parent_contract_id(db: Db) -> None:
    """A database stamped before j1 that also lacks parent_contract_id gets past j1."""
    _insert_contract(db, 'c-pre-j1')
    _drop_lineage_columns(db)
    with db.engine.connect() as conn:
        conn.execute(text('DROP INDEX IF EXISTS ix_data_contracts_version_family_id'))
        conn.execute(text('ALTER TABLE data_contracts DROP COLUMN version_family_id'))

    path = os.path.join(script_directory().dir, 'versions', 'j1_add_version_family_id.py')
    spec = importlib.util.spec_from_file_location('j1_under_test', path)
    j1 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(j1)
    with db.engine.connect() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            j1.upgrade()

    assert {'parent_contract_id', 'version_family_id'} <= _columns(db)
    with db.engine.connect() as conn:
        family = conn.execute(text("SELECT version_family_id FROM data_contracts WHERE id = 'c-pre-j1'")).scalar()
    assert family == 'c-pre-j1'
