"""Local-Postgres test of the dq3 quality item runs migration (#1102).

Measurements written before the migration (development's columns plus dq2's
links) survive it without a run id; duplicates of those rows stay allowed; a run
gets one row per source, dimension and rule; a second upgrade changes nothing; the
downgrade drops the column and the index and keeps the rows.
Auto-skips when ``SEARCH_TEST_PG_URL`` is not set.
"""
import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

_PG_URL = os.environ.get('SEARCH_TEST_PG_URL')
_NAME = 'dq3_quality_item_runs'

# the table after dq2 (development's columns plus the links)
_TABLE = """CREATE TABLE quality_items (
    id UUID PRIMARY KEY, entity_type VARCHAR NOT NULL, entity_id VARCHAR NOT NULL,
    title VARCHAR, description TEXT, dimension VARCHAR NOT NULL, source VARCHAR NOT NULL,
    score_percent DOUBLE PRECISION NOT NULL, checks_passed INTEGER, checks_total INTEGER,
    check_id VARCHAR, property_id VARCHAR, check_fingerprint VARCHAR(64),
    measured_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_by VARCHAR, updated_by VARCHAR,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"""
# two identical manual rows and a dqx row: allowed before, allowed after
ROWS = [
    (str(uuid.uuid4()), 'manual', 50.0),
    (str(uuid.uuid4()), 'manual', 50.0),
    (str(uuid.uuid4()), 'dqx', 99.0),
]
_OLD = 'id, entity_type, entity_id, dimension, source, score_percent'


@pytest.fixture(scope='module')
def migration():
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / f'{_NAME}.py'
    spec = importlib.util.spec_from_file_location(_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def engine():
    if not _PG_URL:
        pytest.skip('SEARCH_TEST_PG_URL not set: Postgres migration test skipped')
    schema = f'dq3_it_{uuid.uuid4().hex[:8]}'
    admin = create_engine(_PG_URL, future=True)
    try:
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    except Exception as e:  # pragma: no cover - environment dependent
        admin.dispose()
        pytest.skip(f'Postgres not reachable at SEARCH_TEST_PG_URL: {e}')
    engine = create_engine(_PG_URL, future=True, connect_args={'options': f'-csearch_path={schema}'})
    with engine.begin() as conn:
        conn.execute(text(_TABLE))
        for rid, source, score in ROWS:
            conn.execute(text(
                "INSERT INTO quality_items (id, entity_type, entity_id, dimension, source, score_percent) "
                "VALUES (:id, 'data_contract', 'c1', 'completeness', :src, :score)"),
                {'id': rid, 'src': source, 'score': score})
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _run(engine, step):
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            step()


def _rows(engine, columns=_OLD):
    with engine.connect() as conn:
        return {str(r[0]): tuple(r[1:]) for r in conn.execute(
            text(f'SELECT {columns} FROM quality_items ORDER BY id'))}


def _columns(engine):
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'quality_items' AND table_schema = current_schema()"))}


def _insert(engine, run_id, check_id=None, source='dqx', fingerprint=None):
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO quality_items (id, entity_type, entity_id, dimension, source, score_percent, "
            "check_id, check_fingerprint, external_run_id) "
            "VALUES (:id, 'data_contract', 'c1', 'completeness', :src, 1, :chk, :fp, :run)"),
            {'id': str(uuid.uuid4()), 'src': source, 'chk': check_id, 'fp': fingerprint, 'run': run_id})


def test_existing_rows_survive_without_a_run(migration, engine):
    before = _rows(engine)
    _run(engine, migration.upgrade)
    assert 'external_run_id' in _columns(engine)
    assert _rows(engine) == before
    assert set(_rows(engine, 'id, external_run_id').values()) == {(None,)}
    _insert(engine, None, source='manual')  # rows without a run: duplicates still allowed


def test_a_run_has_one_row_per_source_dimension_and_rule(migration, engine):
    _run(engine, migration.upgrade)
    _insert(engine, 'run-1')
    _insert(engine, 'run-1', check_id='r1')  # another rule
    _insert(engine, 'run-1', source='dbt')  # another source
    _insert(engine, 'run-2')  # another run
    for check_id in (None, 'r1'):
        with pytest.raises(Exception, match='ux_quality_items_run'):
            _insert(engine, 'run-1', check_id=check_id)


def test_rows_of_deleted_rules_of_a_run_do_not_collide(migration, engine):
    # a deleted rule's row: check_id cleared, the fingerprint kept (ON DELETE SET NULL)
    _run(engine, migration.upgrade)
    _insert(engine, 'run-1', fingerprint='f1')
    _insert(engine, 'run-1', fingerprint='f2')
    _insert(engine, 'run-1', fingerprint='f1')  # two rules of one fingerprint
    _insert(engine, 'run-1')  # the run's row of no rule
    with pytest.raises(Exception, match='ux_quality_items_run'):
        _insert(engine, 'run-1')  # still one of those


def _index_definition(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ux_quality_items_run' "
                                 "AND schemaname = current_schema()")).scalar()


def test_an_index_of_the_earlier_draft_is_built_again(migration, engine):
    with engine.begin() as conn:  # the draft's index: every row with a run id, keyed on the cleared link
        conn.execute(text('ALTER TABLE quality_items ADD COLUMN external_run_id VARCHAR(255)'))
        conn.execute(text("CREATE UNIQUE INDEX ux_quality_items_run ON quality_items (entity_type, entity_id, "
                          "source, dimension, coalesce(check_id, ''), external_run_id) "
                          "WHERE external_run_id IS NOT NULL"))
    _run(engine, migration.upgrade)
    assert 'check_fingerprint IS NULL' in _index_definition(engine)
    before = _index_definition(engine)
    _run(engine, migration.upgrade)
    assert _index_definition(engine) == before
    _insert(engine, 'run-1', fingerprint='f1')
    _insert(engine, 'run-1', fingerprint='f1')


def test_upgrade_downgrade_upgrade(migration, engine):
    before = _rows(engine)

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # idempotent: a second run changes nothing

    _run(engine, migration.downgrade)
    assert 'external_run_id' not in _columns(engine)
    assert _rows(engine) == before
    _run(engine, migration.downgrade)

    _run(engine, migration.upgrade)
    assert 'external_run_id' in _columns(engine)
    assert _rows(engine) == before
