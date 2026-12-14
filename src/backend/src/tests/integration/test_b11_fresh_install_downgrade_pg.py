"""A fresh install downgrades below b11_data_product_types, and back up to head, on Postgres.

Regression for #1804: b11's downgrade dropped its foreign key by the migration's name
(``fk_data_products_product_type_id``). A database built by ``create_all`` (a fresh
install, see ``init_db``) names that key differently, so the downgrade failed.

Unlike ``test_alembic_v111_twins_pg.py``, every revision on the way runs its real SQL.
Migrations run the way startup runs them: AUTOCOMMIT, no transaction wrapper.

The module **auto-skips** without a Postgres URL. Point ``MIGRATION_TEST_PG_URL`` (or one
of the other ``*_TEST_PG_URL`` variables) at a throwaway database. The test builds the
app's tables in its own schema and drops it afterwards.
"""

import os
import uuid
from collections.abc import Iterator
from typing import NamedTuple

import pytest
from alembic import context
from alembic.runtime.environment import EnvironmentContext
from sqlalchemy import create_engine, inspect, pool, text
from sqlalchemy.engine import Engine

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.common.database import Base
from src.tests.alembic_twins import alembic_config, script_directory

_PG_URL = (
    os.environ.get('MIGRATION_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
    or os.environ.get('SCHEDULER_TEST_PG_URL')
)
BELOW_B11 = 'o4_shared_library_documents'  # b11's parent: the target of the downgrade
B11 = 'b11_data_product_types'


class Db(NamedTuple):
    engine: Engine
    schema: str


def _check_pg_or_skip() -> None:
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: the b11 downgrade is checked on Postgres')
    try:
        eng = create_engine(_PG_URL)
        with eng.connect() as c:
            c.execute(text('SELECT 1'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')


@pytest.fixture()
def db() -> Iterator[Db]:
    """A fresh install at the head, built the way startup builds one (create_all + stamp)."""
    _check_pg_or_skip()
    admin = create_engine(_PG_URL)
    schema = f'b11_fresh_it_{uuid.uuid4().hex[:8]}'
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
        head = script_directory().get_current_head()
        with engine.connect() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text('INSERT INTO alembic_version VALUES (:v)'), {'v': head})
        yield Db(engine, schema)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _migrate(db: Db, direction: str, target: str) -> None:
    """``alembic upgrade|downgrade <target>`` on this schema, running every step's SQL.

    Not through env.py: it builds its URL from the app's settings. ``steps`` is what
    ``alembic.command.upgrade``/``downgrade`` hand to the environment.
    """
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


def _versions(db: Db) -> set[str]:
    with db.engine.connect() as conn:
        return set(conn.execute(text('SELECT version_num FROM alembic_version')).scalars())


def _product_type_fks(db: Db) -> list[str]:
    return [
        fk['name']
        for fk in inspect(db.engine).get_foreign_keys('data_products', schema=db.schema)
        if fk['constrained_columns'] == ['product_type_id']
    ]


def test_fresh_install_downgrades_below_b11_and_back_to_head(db: Db) -> None:
    head = script_directory().get_current_head()
    assert _versions(db) == {head}
    assert _product_type_fks(db), 'a fresh install has the product_type_id foreign key'

    _migrate(db, 'downgrade', BELOW_B11)

    # The copies branch of the v1.1.x twins is not a descendant of b11 and can stay applied.
    assert BELOW_B11 in _versions(db)
    assert B11 not in _versions(db)
    insp = inspect(db.engine)
    assert 'data_product_types' not in insp.get_table_names(schema=db.schema)
    assert 'product_type_id' not in {c['name'] for c in insp.get_columns('data_products', schema=db.schema)}

    _migrate(db, 'upgrade', head)

    assert head in _versions(db)
    insp = inspect(db.engine)
    assert 'data_product_types' in insp.get_table_names(schema=db.schema)
    assert _product_type_fks(db), 'the foreign key is back after the upgrade'
    with db.engine.connect() as conn:
        seeded = conn.execute(text('SELECT count(*) FROM data_product_types')).scalar_one()
    assert seeded == 5, 'b11 seeds the five default types'
