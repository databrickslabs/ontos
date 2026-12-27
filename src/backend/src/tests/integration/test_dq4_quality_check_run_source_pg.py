"""Local-Postgres test of the dq4 migration (#2236): run source and job run.

Runs and results of the built-in checks written before the migration (the
job's columns) survive it with null sources, run ids and rules; a job run gives
a contract one run (the unique index), while runs without a job run stay
unconstrained; a second upgrade changes nothing; the downgrade drops the index
and the columns and keeps the rows; up again works.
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
_NAME = 'dq4_quality_check_run_source'

# the tables before dq4, as the job writes them
_TABLES = (
    """CREATE TABLE data_quality_check_runs (
        id VARCHAR PRIMARY KEY, contract_id VARCHAR NOT NULL, status VARCHAR NOT NULL,
        started_at TIMESTAMPTZ NOT NULL, finished_at TIMESTAMPTZ, checks_passed INTEGER NOT NULL,
        checks_failed INTEGER NOT NULL, score DOUBLE PRECISION NOT NULL, error_message TEXT)""",
    """CREATE TABLE data_quality_check_results (
        id VARCHAR PRIMARY KEY, run_id VARCHAR NOT NULL REFERENCES data_quality_check_runs(id),
        contract_id VARCHAR NOT NULL, object_name VARCHAR NOT NULL, check_type VARCHAR NOT NULL,
        column_name VARCHAR, passed BOOLEAN NOT NULL, violations_count INTEGER NOT NULL, message TEXT,
        created_at TIMESTAMPTZ NOT NULL)""",
)
RUNS = [(str(uuid.uuid4()), 'c1'), (str(uuid.uuid4()), 'c1'), (str(uuid.uuid4()), 'c2')]
_RUN_COLUMNS = {'source', 'external_run_id', 'error_code', 'triggered_by'}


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
    schema = f'dq4_it_{uuid.uuid4().hex[:8]}'
    admin = create_engine(_PG_URL, future=True)
    try:
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    except Exception as e:  # pragma: no cover - environment dependent
        admin.dispose()
        pytest.skip(f'Postgres not reachable at SEARCH_TEST_PG_URL: {e}')
    engine = create_engine(_PG_URL, future=True, connect_args={'options': f'-csearch_path={schema}'})
    with engine.begin() as conn:
        for ddl in _TABLES:
            conn.execute(text(ddl))
        for rid, cid in RUNS:
            conn.execute(text(
                "INSERT INTO data_quality_check_runs (id, contract_id, status, started_at, checks_passed, "
                "checks_failed, score) VALUES (:id, :cid, 'succeeded', now(), 4, 1, 80.0)"), {'id': rid, 'cid': cid})
            conn.execute(text(
                "INSERT INTO data_quality_check_results (id, run_id, contract_id, object_name, check_type, "
                "column_name, passed, violations_count, message, created_at) VALUES "
                "(:id, :run, :cid, 'main.s.t', 'required', 'a', false, 3, 'required(a)=FAIL nulls=3', now())"),
                {'id': str(uuid.uuid4()), 'run': rid, 'cid': cid})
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


def _columns(engine, table):
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = :t AND table_schema = current_schema()"), {'t': table})}


def _rows(engine):
    with engine.connect() as conn:
        runs = {tuple(r) for r in conn.execute(text(
            'SELECT id, contract_id, status, checks_passed, checks_failed, score FROM data_quality_check_runs'))}
        results = {tuple(r) for r in conn.execute(text(
            'SELECT run_id, check_type, column_name, passed, violations_count, message '
            'FROM data_quality_check_results'))}
    return runs, results


def _insert_run(engine, contract_id, source, external_run_id):
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO data_quality_check_runs (id, contract_id, status, started_at, checks_passed, "
            "checks_failed, score, source, external_run_id) VALUES "
            "(:id, :cid, 'running', now(), 0, 0, 0, :src, :run)"),
            {'id': str(uuid.uuid4()), 'cid': contract_id, 'src': source, 'run': external_run_id})


def test_existing_runs_and_results_survive_with_nulls(migration, engine):
    before = _rows(engine)
    _run(engine, migration.upgrade)
    assert _RUN_COLUMNS <= _columns(engine, 'data_quality_check_runs')
    assert 'check_id' in _columns(engine, 'data_quality_check_results')
    assert _rows(engine) == before
    with engine.connect() as conn:
        assert set(conn.execute(text(
            'SELECT source, external_run_id, error_code, triggered_by FROM data_quality_check_runs'))) == \
            {(None, None, None, None)}
        assert set(conn.execute(text('SELECT check_id FROM data_quality_check_results'))) == {(None,)}


def test_a_job_run_gives_a_contract_one_run(migration, engine):
    _run(engine, migration.upgrade)
    _insert_run(engine, 'c1', 'dqx', '901')
    _insert_run(engine, 'c2', 'dqx', '901')       # the same job run, another contract
    _insert_run(engine, 'c1', 'soda', '901')      # another source
    _insert_run(engine, 'c1', 'dqx', None)        # no job run: unconstrained
    _insert_run(engine, 'c1', 'dqx', None)
    with pytest.raises(Exception, match='ux_dq_check_runs_external'):
        _insert_run(engine, 'c1', 'dqx', '901')


def test_upgrade_downgrade_upgrade(migration, engine):
    before = _rows(engine)

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # idempotent: a second run changes nothing

    _run(engine, migration.downgrade)
    assert not (_RUN_COLUMNS & _columns(engine, 'data_quality_check_runs'))
    assert 'check_id' not in _columns(engine, 'data_quality_check_results')
    assert _rows(engine) == before
    _run(engine, migration.downgrade)

    _run(engine, migration.upgrade)
    assert _RUN_COLUMNS <= _columns(engine, 'data_quality_check_runs')
    assert _rows(engine) == before
