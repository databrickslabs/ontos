"""Local-Postgres test of the dq1 quality rule model migration (#1101).

Rows written before the migration (development's columns only) survive it, get
their metric from the alias table, and get the ``contract`` origin; a second
upgrade changes nothing; the downgrade drops the new columns and keeps the rows,
and moves the metric of a rule written after the upgrade (``rule`` NULL) into
``rule``, where the code before dq1 reads it.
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

from src.utils import quality_rule_model as qrm

_PG_URL = os.environ.get('SEARCH_TEST_PG_URL')
_NAME = 'dq1_quality_rule_model'

# development's table before dq1 (the columns the migration doesn't add)
_TABLE = """
CREATE TABLE data_contract_quality_checks (
    id VARCHAR PRIMARY KEY, object_id VARCHAR NOT NULL, stable_id VARCHAR,
    property_id VARCHAR, level VARCHAR, name VARCHAR, description TEXT, dimension VARCHAR,
    business_impact VARCHAR, method VARCHAR, schedule VARCHAR, scheduler VARCHAR,
    severity VARCHAR, type VARCHAR NOT NULL, unit VARCHAR, tags TEXT, rule VARCHAR,
    query TEXT, engine VARCHAR, implementation TEXT, must_be VARCHAR, must_not_be VARCHAR,
    must_be_gt VARCHAR, must_be_ge VARCHAR, must_be_lt VARCHAR, must_be_le VARCHAR,
    must_be_between_min VARCHAR, must_be_between_max VARCHAR,
    must_not_between_min VARCHAR, must_not_between_max VARCHAR
)
"""
ROWS = [
    # id, type, rule, must_be -> expected metric
    ('r-notnull', 'library', 'notNull', None, 'nullValues'),
    ('r-unique', 'library', ' unique ', None, 'duplicateValues'),
    ('r-metric', 'library', 'NULLVALUES', '0', 'nullValues'),
    ('r-rowcount', 'library', 'rowCountCheck', None, 'rowCount'),
    ('r-enum', 'library', 'enumValues', 'a,b', None),
    ('r-free', 'library', 'amount > 0', None, None),
    ('r-sql', 'sql', None, '0', None),
    ('r-sql-rule', 'sql', 'nullCheck', None, None),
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
    schema = f'dq1_it_{uuid.uuid4().hex[:8]}'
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
        for rid, kind, rule, must_be, _ in ROWS:
            conn.execute(text(
                "INSERT INTO data_contract_quality_checks (id, object_id, name, type, rule, must_be) "
                "VALUES (:id, 'o1', :id, :type, :rule, :must_be)"),
                {'id': rid, 'type': kind, 'rule': rule, 'must_be': must_be})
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


def _rows(engine, columns='id, type, rule, must_be, metric, origin, arguments'):
    with engine.connect() as conn:
        return {r[0]: tuple(r[1:]) for r in conn.execute(
            text(f'SELECT {columns} FROM data_contract_quality_checks ORDER BY id'))}


def _columns(engine):
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'data_contract_quality_checks' AND table_schema = current_schema()"))}


def test_existing_rows_survive_and_get_their_metric_and_origin(migration, engine):
    _run(engine, migration.upgrade)

    rows = _rows(engine)
    assert len(rows) == len(ROWS)
    for rid, kind, rule, must_be, metric in ROWS:
        assert rows[rid] == (kind, rule, must_be, metric, 'contract', None), rid


def test_upgrade_downgrade_upgrade(migration, engine):
    before = _rows(engine, 'id, type, rule, must_be')

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # idempotent: a second run changes nothing
    once = _rows(engine)

    _run(engine, migration.downgrade)
    assert not {'metric', 'arguments', 'origin'} & _columns(engine)
    assert _rows(engine, 'id, type, rule, must_be') == before

    _run(engine, migration.upgrade)
    assert _rows(engine) == once


def test_a_metric_already_set_is_left_alone(migration, engine):
    _run(engine, migration.upgrade)
    with engine.begin() as conn:
        conn.execute(text("UPDATE data_contract_quality_checks SET metric = 'rowCount' WHERE id = 'r-notnull'"))
    _run(engine, migration.upgrade)
    assert _rows(engine)['r-notnull'][3] == 'rowCount'


def test_the_frozen_backfill_table_maps_as_the_app_does(migration):
    for lowered, metric in migration.BACKFILL.items():
        assert qrm.resolve_rule_name(rule=lowered).metric == metric


def test_the_downgrade_keeps_the_metric_of_rules_written_after_the_upgrade(migration, engine):
    """From dq1 on, an ODCS v3.1/v3.2 import and a form rule with only a metric
    store it in ``metric`` with ``rule`` NULL. The code before dq1 reads a library
    rule's metric from ``rule`` (``odcs_quality_check`` exports ``metric`` from it),
    so the downgrade copies it there; a rule that has its own name keeps it."""
    _run(engine, migration.upgrade)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO data_contract_quality_checks "
            "(id, object_id, name, type, rule, metric, arguments, origin, must_be) VALUES "
            "('n-metric-only', 'o1', 'n', 'library', NULL, 'invalidValues', "
            " '{\"validValues\": [\"01\"]}', 'ontology', '0'), "
            "('n-both', 'o1', 'n', 'library', 'notNull', 'nullValues', NULL, 'contract', '0'), "
            "('n-none', 'o1', 'n', 'library', NULL, NULL, NULL, 'contract', NULL)"))

    _run(engine, migration.downgrade)

    rows = _rows(engine, 'id, type, rule, must_be')
    assert rows['n-metric-only'] == ('library', 'invalidValues', '0')
    assert rows['n-both'] == ('library', 'notNull', '0')  # its own name is kept
    assert rows['n-none'] == ('library', None, None)
    # the rows written before the upgrade are as they were
    for rid, kind, rule, must_be, _ in ROWS:
        assert rows[rid] == (kind, rule, must_be), rid
