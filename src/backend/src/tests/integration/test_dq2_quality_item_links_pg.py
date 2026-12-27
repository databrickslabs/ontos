"""Local-Postgres test of the dq2 quality item links migration (#898).

Measurements written before the migration (development's columns only) survive it
without links; the links are foreign keys that a deleted rule or column clears
(``ON DELETE SET NULL``) and keep the measurement; a second upgrade changes
nothing; the downgrade drops the new columns and keeps the rows.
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
_NAME = 'dq2_quality_item_links'

# development's tables before dq2 (the rule and column tables reduced to their keys)
_TABLES = [
    "CREATE TABLE data_contract_schema_properties (id VARCHAR PRIMARY KEY, name VARCHAR)",
    "CREATE TABLE data_contract_quality_checks (id VARCHAR PRIMARY KEY, property_id VARCHAR "
    "REFERENCES data_contract_schema_properties(id) ON DELETE CASCADE, name VARCHAR)",
    """CREATE TABLE quality_items (
        id UUID PRIMARY KEY, entity_type VARCHAR NOT NULL, entity_id VARCHAR NOT NULL,
        title VARCHAR, description TEXT, dimension VARCHAR NOT NULL, source VARCHAR NOT NULL,
        score_percent DOUBLE PRECISION NOT NULL, checks_passed INTEGER, checks_total INTEGER,
        measured_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_by VARCHAR, updated_by VARCHAR,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "CREATE INDEX ix_quality_items_entity ON quality_items (entity_type, entity_id)",
]
ROWS = [
    (str(uuid.uuid4()), 'data_contract', 'c1', 'completeness', 'dqx', 99.5),
    (str(uuid.uuid4()), 'data_product', 'p1', 'accuracy', 'manual', 80.0),
    (str(uuid.uuid4()), 'asset', 'a1', 'timeliness', 'external', 100.0),
]
_OLD = 'id, entity_type, entity_id, dimension, source, score_percent'
_NEW = {'check_id', 'property_id', 'check_fingerprint'}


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
    schema = f'dq2_it_{uuid.uuid4().hex[:8]}'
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
        conn.execute(text("INSERT INTO data_contract_schema_properties VALUES ('p-1', 'order_id')"))
        conn.execute(text("INSERT INTO data_contract_quality_checks VALUES ('c-1', 'p-1', 'no nulls')"))
        for rid, entity_type, entity_id, dimension, source, score in ROWS:
            conn.execute(text(
                "INSERT INTO quality_items (id, entity_type, entity_id, dimension, source, score_percent) "
                "VALUES (:id, :et, :eid, :dim, :src, :score)"),
                {'id': rid, 'et': entity_type, 'eid': entity_id, 'dim': dimension, 'src': source, 'score': score})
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


def test_existing_measurements_survive_without_links(migration, engine):
    before = _rows(engine)
    _run(engine, migration.upgrade)
    assert _NEW <= _columns(engine)
    assert _rows(engine) == before
    assert set(_rows(engine, 'id, check_id, property_id, check_fingerprint').values()) == {(None, None, None)}


def test_a_deleted_rule_or_column_clears_the_link_and_keeps_the_measurement(migration, engine):
    _run(engine, migration.upgrade)
    rid = ROWS[0][0]
    with engine.begin() as conn:
        conn.execute(text("UPDATE quality_items SET check_id = 'c-1', property_id = 'p-1' WHERE id = :id"),
                     {'id': rid})
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM data_contract_quality_checks WHERE id = 'c-1'"))
    assert _rows(engine, 'id, check_id, property_id')[rid] == (None, 'p-1')
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM data_contract_schema_properties WHERE id = 'p-1'"))
    assert _rows(engine, 'id, check_id, property_id')[rid] == (None, None)
    assert len(_rows(engine)) == len(ROWS)


def test_a_link_to_nothing_is_refused(migration, engine):
    _run(engine, migration.upgrade)
    with pytest.raises(Exception, match='foreign key'):
        with engine.begin() as conn:
            conn.execute(text("UPDATE quality_items SET check_id = 'nope' WHERE id = :id"), {'id': ROWS[0][0]})


def test_upgrade_downgrade_upgrade(migration, engine):
    before = _rows(engine)

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # idempotent: a second run changes nothing
    with engine.connect() as conn:
        indexes = {r[0] for r in conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'quality_items' AND schemaname = current_schema()"))}
    assert {'ix_quality_items_check_id', 'ix_quality_items_property_id'} <= indexes

    _run(engine, migration.downgrade)
    assert not _NEW & _columns(engine)
    assert _rows(engine) == before
    _run(engine, migration.downgrade)  # a second downgrade changes nothing

    _run(engine, migration.upgrade)
    assert _NEW <= _columns(engine)
    assert _rows(engine) == before
