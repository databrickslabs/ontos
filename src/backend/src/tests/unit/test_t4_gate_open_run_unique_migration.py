"""Migration t4: one open before_publish gate run per gate, entity and version (#996).

It adds ``workflow_executions.gate_key`` and the partial unique index
``uq_wf_exec_open_gate_run`` over open runs; the model builds the same index.
"""
import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

PATH = (Path(__file__).resolve().parents[3] / 'alembic' / 'versions'
        / 't4_gate_open_run_unique.py')


def _migration():
    spec = importlib.util.spec_from_file_location('t4_gate_open_run_unique', PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(conn, run_id, status, gate_key, workflow_id='gate'):
    conn.execute(sa.text(
        "INSERT INTO workflow_executions (id, workflow_id, status, gate_key) "
        "VALUES (:i, :w, :s, :k)"
    ), {'i': run_id, 'w': workflow_id, 's': status, 'k': gate_key})


def test_upgrade_allows_one_open_run_per_gate_and_key_and_downgrade_removes_it():
    module = _migration()
    assert module.revision == 't4_gate_open_run_unique'
    assert module.down_revision == 't3_before_publish_inactive'
    assert len(module.revision) <= 32

    engine = sa.create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(sa.text(
            "CREATE TABLE workflow_executions (id TEXT PRIMARY KEY, workflow_id TEXT, status TEXT)"
        ))
        conn.execute(sa.text("INSERT INTO workflow_executions VALUES ('old', 'gate', 'paused')"))
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()

        _run(conn, 'a', 'paused', 'k1')
        _run(conn, 'b', 'succeeded', 'k1')
        _run(conn, 'c', 'failed', 'k1')
        _run(conn, 'd', 'paused', 'k2')
        _run(conn, 'e', 'paused', 'k1', workflow_id='other-gate')
        _run(conn, 'f', 'paused', None)  # a run that isn't a gate run
        for status in ('pending', 'running', 'paused'):
            with pytest.raises(sa.exc.IntegrityError):
                with conn.begin_nested():
                    _run(conn, f'dup-{status}', status, 'k1')

        with Operations.context(MigrationContext.configure(conn)):
            module.downgrade()
        columns = {c['name'] for c in sa.inspect(conn).get_columns('workflow_executions')}
        assert 'gate_key' not in columns
        assert not sa.inspect(conn).get_indexes('workflow_executions')


def test_the_model_index_matches_the_migration():
    from src.db_models.process_workflows import OPEN_GATE_RUN_PREDICATE, WorkflowExecutionDb

    module = _migration()
    (index,) = [i for i in WorkflowExecutionDb.__table__.indexes
                if i.name == 'uq_wf_exec_open_gate_run']
    assert index.unique and [c.name for c in index.columns] == ['workflow_id', 'gate_key']
    assert module._OPEN == OPEN_GATE_RUN_PREDICATE
    assert str(index.dialect_options['postgresql']['where']) == OPEN_GATE_RUN_PREDICATE
