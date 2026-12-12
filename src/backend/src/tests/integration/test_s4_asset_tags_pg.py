"""s4 (asset tags onto the shared store) on Postgres, where the driver decodes json columns.

A stored JSON string ``"pii"`` comes back as the Python str ``'pii'``, not as JSON text, so
it must count as one entry, not as a value that "isn't JSON". The SQLite tests can't show
this: SQLite returns the stored text.

Auto-skips without ``MIGRATION_TEST_PG_URL`` (or another ``*_TEST_PG_URL``). Works in its
own schema and drops it afterwards.
"""
import importlib.util
import json
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

_PG_URL = (
    os.environ.get('MIGRATION_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
    or os.environ.get('SCHEDULER_TEST_PG_URL')
)
_NAME = 's4_asset_tags_shared_store'


@pytest.fixture
def migration():
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / f'{_NAME}.py'
    spec = importlib.util.spec_from_file_location(_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn():
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: s4 on Postgres is skipped')
    schema = f"s4_{uuid.uuid4().hex[:8]}"
    engine = create_engine(_PG_URL)
    try:
        with engine.begin() as c:
            c.execute(text(f'CREATE SCHEMA "{schema}"'))
        with engine.begin() as c:
            c.execute(text(f'SET search_path TO "{schema}"'))
            yield c
    finally:
        with engine.begin() as c:
            c.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def _create_schema(conn):
    conn.execute(text("CREATE TABLE assets (id UUID PRIMARY KEY, tags JSON)"))
    conn.execute(text(
        "CREATE TABLE tag_namespaces (id UUID PRIMARY KEY, name VARCHAR UNIQUE, "
        "description VARCHAR, created_by VARCHAR)"
    ))
    conn.execute(text(
        "CREATE TABLE tags (id UUID PRIMARY KEY, name VARCHAR, status VARCHAR, "
        "namespace_id UUID REFERENCES tag_namespaces(id), created_by VARCHAR)"
    ))
    conn.execute(text(
        "CREATE TABLE entity_tag_associations (id UUID PRIMARY KEY, tag_id UUID, entity_id VARCHAR, "
        "entity_type VARCHAR, assigned_value VARCHAR, assigned_by VARCHAR, "
        "UNIQUE (tag_id, entity_id, entity_type))"
    ))


def test_a_json_string_is_one_entry_and_a_list_moves(conn, migration):
    _create_schema(conn)
    a_str, a_list = str(uuid.uuid4()), str(uuid.uuid4())
    conn.execute(
        text("INSERT INTO assets VALUES (CAST(:a AS UUID), CAST(:s AS JSON)), (CAST(:b AS UUID), CAST(:l AS JSON))"),
        {'a': a_str, 's': json.dumps('pii'), 'b': a_list, 'l': json.dumps(['keep', 'pii'])},
    )

    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()

    names = dict(
        (entity, sorted(n.split(',')))
        for entity, n in conn.execute(text(
            "SELECT eta.entity_id, string_agg(t.name, ',') FROM entity_tag_associations eta "
            "JOIN tags t ON t.id = eta.tag_id GROUP BY eta.entity_id"
        )).all()
    )
    assert names == {a_str: ['pii'], a_list: ['keep', 'pii']}


def test_table_view_and_metric_view_tags_of_an_asset_id_move_onto_the_asset(conn, migration):
    """UUID-typed ids on Postgres: the asset's id is matched to the association's text
    id (also in upper case), and a duplicate of an asset tag is dropped."""
    _create_schema(conn)
    asset, other_asset = str(uuid.uuid4()), str(uuid.uuid4())
    ns, pii, gold = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    conn.execute(text("INSERT INTO tag_namespaces VALUES (CAST(:ns AS UUID), 'default', '', 'system')"), {'ns': ns})
    conn.execute(text(
        "INSERT INTO tags VALUES (CAST(:p AS UUID), 'pii', 'active', CAST(:ns AS UUID), 'system'), "
        "(CAST(:g AS UUID), 'gold', 'active', CAST(:ns AS UUID), 'system')"
    ), {'p': pii, 'g': gold, 'ns': ns})
    conn.execute(text("INSERT INTO assets VALUES (CAST(:a AS UUID), NULL), (CAST(:b AS UUID), NULL)"),
                 {'a': asset, 'b': other_asset})
    rows = [
        (pii, asset, 'asset', 'kept'),
        (pii, asset, 'table', 'dropped'),            # the asset has it: dropped
        (gold, asset.upper(), 'metric_view', 'mv'),  # moves, with the canonical id
        (pii, other_asset, 'view', None),            # moves
        (pii, 'main.sales.orders', 'table', None),   # a UC name: stays
    ]
    for tag, entity, entity_type, value in rows:
        conn.execute(text(
            "INSERT INTO entity_tag_associations VALUES (CAST(:id AS UUID), CAST(:t AS UUID), :e, :et, :v, 'wf')"
        ), {'id': str(uuid.uuid4()), 't': tag, 'e': entity, 'et': entity_type, 'v': value})

    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()

    found = sorted(conn.execute(text(
        "SELECT t.name, eta.entity_type, eta.entity_id, eta.assigned_value FROM entity_tag_associations eta "
        "JOIN tags t ON t.id = eta.tag_id"
    )).all(), key=lambda r: (r[0], r[1], r[2]))
    assert [tuple(r) for r in found] == sorted([
        ('gold', 'asset', asset, 'mv'),
        ('pii', 'asset', asset, 'kept'),
        ('pii', 'asset', other_asset, None),
        ('pii', 'table', 'main.sales.orders', None),
    ], key=lambda r: (r[0], r[1], r[2]))
