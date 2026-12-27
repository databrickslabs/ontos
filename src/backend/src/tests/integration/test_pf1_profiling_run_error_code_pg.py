"""Local-Postgres test of the pf1 profiling run error code migration (#72).

Runs written before the migration (development's columns: completed, failed and
stuck pending/running ones) survive it with their status and message and no
code; a second upgrade changes nothing; the downgrade drops the column and
keeps the rows; upgrade again works. Auto-skips when ``SEARCH_TEST_PG_URL`` is
not set.
"""
import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

_PG_URL = os.environ.get('SEARCH_TEST_PG_URL')
_NAME = 'pf1_profiling_run_error_code'

# development's table
_TABLE = """CREATE TABLE data_profiling_runs (
    id VARCHAR PRIMARY KEY, contract_id VARCHAR NOT NULL, source VARCHAR NOT NULL,
    schema_names TEXT, status VARCHAR NOT NULL, summary_stats TEXT, run_id VARCHAR,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(), completed_at TIMESTAMPTZ,
    error_message TEXT, triggered_by VARCHAR)"""
ROWS = [
    ('completed', '11', None),
    ('failed', '12', 'Job failed: FAILED'),
    ('pending', None, None),     # left by a failed start
    ('running', '13', None),     # its job run ended in INTERNAL_ERROR
]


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
    schema = f'pf1_it_{uuid.uuid4().hex[:8]}'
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
        for status, run_id, message in ROWS:
            conn.execute(text(
                "INSERT INTO data_profiling_runs (id, contract_id, source, status, run_id, error_message) "
                "VALUES (:id, 'c1', 'dqx', :status, :run_id, :message)"),
                {'id': f'run-{status}', 'status': status, 'run_id': run_id, 'message': message})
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


def _columns(engine):
    return {c['name'] for c in inspect(engine).get_columns('data_profiling_runs')}


def _rows(engine, with_code=True):
    columns = 'id, status, run_id, error_message' + (', error_code' if with_code else '')
    with engine.connect() as conn:
        return sorted(tuple(r) for r in conn.execute(text(f'SELECT {columns} FROM data_profiling_runs')))


def test_runs_survive_and_get_no_code(engine, migration):
    before = _rows(engine, with_code=False)
    _run(engine, migration.upgrade)
    assert 'error_code' in _columns(engine)
    assert [r[:4] for r in _rows(engine)] == before
    assert {r[4] for r in _rows(engine)} == {None}


def test_a_second_upgrade_changes_nothing(engine, migration):
    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)
    assert 'error_code' in _columns(engine)


def test_upgrade_downgrade_upgrade(engine, migration):
    before = _rows(engine, with_code=False)
    _run(engine, migration.upgrade)
    with engine.begin() as conn:
        conn.execute(text("UPDATE data_profiling_runs SET status = 'failed', error_code = 'profiling_run_lost' "
                          "WHERE id = 'run-running'"))
    _run(engine, migration.downgrade)
    assert 'error_code' not in _columns(engine)
    assert len(_rows(engine, with_code=False)) == len(before)
    _run(engine, migration.downgrade)  # a second downgrade changes nothing
    _run(engine, migration.upgrade)
    assert 'error_code' in _columns(engine)
