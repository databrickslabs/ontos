"""The v1.1.x twin migrations, upgraded and downgraded on a real Postgres.

Development carries each backported migration twice: the original and a ``v111_*``
copy on a side branch off ``c5_merge_cv2_b8``, joined by a merge revision. Each
twin skips its change while the other one is applied (``_twin_applied``).

- Downgrades: the reversible twins own one object each (``OWNED``). It must exist
  while either twin is applied and be gone once both are, so the downgrade is run
  by whichever twin is removed last. Each test takes the database across the merge
  a different way and checks the objects after each step.
- Upgrades: the originals' DDL is idempotent anyway (s1, o2 and o3 check first), so
  only data shows a second run. A v1.1.1 database gets rows that the copies didn't
  see; the originals must leave them alone on the way to development.

Migrations run the way startup runs them: AUTOCOMMIT, no transaction wrapper.

The database is a fresh install (create_all + stamp). Only the twins and the merge
run their SQL; the other revisions on the way are stepped through (Alembic updates
``alembic_version`` as usual) without it. A fresh install's schema doesn't match
what some of them expect to drop (``b11_data_product_types`` names a foreign key
that ``create_all`` names differently), and they aren't under test here. The full
upgrade and downgrade paths from a database built by v1.1.0 were run by hand (#1743).

The unit tests in ``unit/test_alembic_v111_twins.py`` cover the layout and the skip
on SQLite; dropping a check constraint needs Postgres. So this module
**auto-skips** without one. CI sets ``UC_BULK_IMPORT_TEST_PG_URL``; locally point
``MIGRATION_TEST_PG_URL`` (or one of the other ``*_TEST_PG_URL`` variables) at a
throwaway database. Each test builds the app's tables in its own schema and drops
it afterwards.
"""
import json
import os
import uuid
from collections.abc import Iterator
from typing import NamedTuple

import pytest
from alembic import context
from alembic.runtime.environment import EnvironmentContext
from alembic.runtime.migration import MigrationStep
from sqlalchemy import create_engine, pool, text
from sqlalchemy.engine import Engine

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.common.database import Base
from src.tests.alembic_twins import (
    COPIES_HEAD,
    MERGE,
    PAIRS,
    RELEASE_BASE,
    alembic_config,
    dev_head,
    script_directory,
)

_PG_URL = (
    os.environ.get('MIGRATION_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
    or os.environ.get('SCHEDULER_TEST_PG_URL')
)
RUN = {revision for pair in PAIRS for revision in pair} | {MERGE}
COPIES_DOWN = f'{COPIES_HEAD}@-{len(PAIRS)}'  # the copies branch, down to RELEASE_BASE
BELOW_S1 = 'o1_merge_r1_c7'  # s1_workflow_is_customized's parent: below every original
# What the reversible twins own: (kind, table, name)
OWNED = [
    ('column', 'process_workflows', 'is_customized'),          # s1
    ('column', 'workflow_step_executions', 'message'),         # o2
    ('constraint', 'cost_items', 'ck_cost_items_cost_center'),  # o3_canonical_cost_centers
]


class Db(NamedTuple):
    engine: Engine
    schema: str


def _check_pg_or_skip() -> None:
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: the twin migrations are checked on Postgres')
    try:
        eng = create_engine(_PG_URL)
        with eng.connect() as c:
            c.execute(text('SELECT 1'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')


@pytest.fixture()
def db() -> Iterator[Db]:
    """A fresh install at the head, as startup builds one (create_all + stamp)."""
    _check_pg_or_skip()
    admin = create_engine(_PG_URL)
    schema = f'v111_twins_it_{uuid.uuid4().hex[:8]}'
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
            conn.execute(text('INSERT INTO alembic_version VALUES (:v)'), {'v': MERGE})
        yield Db(engine, schema)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _migrate(db: Db, direction: str, target: str) -> None:
    """``alembic upgrade|downgrade <target>`` on this schema.

    Not through env.py: it builds its URL from the app's settings. ``steps`` is what
    ``alembic.command.upgrade``/``downgrade`` hand to the environment.
    """
    script = script_directory()

    def steps(rev, _context) -> list[MigrationStep]:
        if direction == 'upgrade':
            planned = script._upgrade_revs(target, rev)
        else:
            planned = script._downgrade_revs(target, rev)
        for step in planned:
            if step.revision.revision not in RUN:
                step.migration_fn = lambda: None  # stepped through, see the module docstring
        return planned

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


def _owned(db: Db) -> list[bool]:
    """Whether each of ``OWNED`` exists."""
    found = []
    with db.engine.connect() as conn:
        for kind, table, name in OWNED:
            if kind == 'column':
                sql = ('SELECT count(*) FROM information_schema.columns '
                       'WHERE table_schema = :s AND table_name = :t AND column_name = :n')
            else:
                sql = ('SELECT count(*) FROM pg_constraint '
                       'WHERE conname = :n AND conrelid = CAST(:q AS regclass)')
            found.append(conn.execute(text(sql), {
                's': db.schema, 't': table, 'n': name, 'q': f'"{db.schema}".{table}',
            }).scalar() == 1)
    return found


def _all_owned(db: Db) -> bool:
    return all(_owned(db))


def _none_owned(db: Db) -> bool:
    return not any(_owned(db))


def test_a_downgrade_across_the_merge_removes_each_object_once(db):
    assert _all_owned(db)
    _migrate(db, 'downgrade', RELEASE_BASE)
    assert _versions(db) == {RELEASE_BASE}
    assert _none_owned(db)


def test_removing_the_copies_leaves_the_objects_to_the_originals(db):
    _migrate(db, 'downgrade', dev_head())  # the merge only: both sides are heads now
    assert _versions(db) == {dev_head(), COPIES_HEAD}
    _migrate(db, 'downgrade', COPIES_DOWN)
    assert _versions(db) == {dev_head()}
    assert _all_owned(db)
    _migrate(db, 'downgrade', RELEASE_BASE)
    assert _none_owned(db)


def test_removing_the_development_side_leaves_the_objects_to_the_copies(db):
    _migrate(db, 'downgrade', dev_head())
    _migrate(db, 'downgrade', BELOW_S1)
    assert _versions(db) == {BELOW_S1, COPIES_HEAD}
    assert _all_owned(db)
    _migrate(db, 'downgrade', RELEASE_BASE)
    assert _versions(db) == {RELEASE_BASE}
    assert _none_owned(db)


def test_a_round_trip_ends_where_it_started(db):
    _migrate(db, 'downgrade', RELEASE_BASE)
    _migrate(db, 'upgrade', MERGE)
    assert _versions(db) == {MERGE}
    assert _all_owned(db)


def _notification(db: Db, id_: str, payload: dict) -> None:
    """An access request the user has opened (read)."""
    with db.engine.connect() as conn:
        conn.execute(text(
            "INSERT INTO notifications (id, type, title, read, can_delete, action_type, action_payload) "
            "VALUES (:id, 'action_required', 'request', true, true, 'access_request', :p)"
        ), {'id': id_, 'p': json.dumps(payload)})


def _payload(db: Db, id_: str) -> dict:
    with db.engine.connect() as conn:
        return json.loads(conn.execute(
            text('SELECT action_payload FROM notifications WHERE id = :id'), {'id': id_},
        ).scalar())


def _contract_with_odcs_tag(db: Db, tag: str) -> str:
    contract_id = str(uuid.uuid4())
    with db.engine.connect() as conn:
        conn.execute(text(
            "INSERT INTO data_contracts (id, name, kind, api_version, version, status, published, "
            "version_family_id, publication_scope) "
            "VALUES (:id, 'c', 'DataContract', 'v3.0.2', '1.0.0', 'draft', false, :id, 'none')"
        ), {'id': contract_id})
        conn.execute(text(
            'INSERT INTO data_contract_tags (id, contract_id, name) VALUES (:id, :c, :n)'
        ), {'id': str(uuid.uuid4()), 'c': contract_id, 'n': tag})
    return contract_id


def _contract_tag_assignments(db: Db, contract_id: str) -> int:
    with db.engine.connect() as conn:
        return conn.execute(text(
            "SELECT count(*) FROM entity_tag_associations "
            "WHERE entity_type = 'data_contract' AND entity_id = :c"
        ), {'c': contract_id}).scalar()


def test_the_originals_leave_a_v111_database_alone_on_the_way_to_development(db):
    """1.1.0 → 1.1.1 (the copies) → development: the copies make the change, the originals skip.

    Rows that appear after the copies ran are what a second run would change:
    s3 marks an opened request handled, t1 assigns a contract's ODCS tag.
    """
    _migrate(db, 'downgrade', RELEASE_BASE)
    _notification(db, 'decided-in-110', {})  # 1.1.0 decided it: read, no marker
    before = _contract_with_odcs_tag(db, 'pii')

    _migrate(db, 'upgrade', COPIES_HEAD)
    assert _versions(db) == {COPIES_HEAD}
    assert _all_owned(db)
    assert _payload(db, 'decided-in-110') == {'handled': True}  # the copies ran
    assert _contract_tag_assignments(db, before) == 1

    _notification(db, 'opened-in-111', {'x': 1})  # opened in 1.1.1, not decided yet
    after = _contract_with_odcs_tag(db, 'pii')    # the tag isn't assigned in 1.1.1
    _migrate(db, 'upgrade', MERGE)

    assert _versions(db) == {MERGE}
    assert _all_owned(db)
    assert _payload(db, 'opened-in-111') == {'x': 1}
    assert _contract_tag_assignments(db, after) == 0
