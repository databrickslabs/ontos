"""v9 adds content_updated_by to every governed Access Policies table (#1546 review).

GovernedEntityMixin maps the column onto policies, audiences, asset collections and targets. An
installation upgrades through Alembic (no create_all), so a table the migration skips fails every ORM
read after the upgrade. The migration runs on SQLite here, against a predecessor schema.
"""
import importlib.util
import os
from pathlib import Path

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

from src.db_models.access_policies import (
    AccessAssetCollectionDb,
    AccessAudienceDb,
    AccessPolicyDb,
    AccessTargetDb,
    GovernedEntityMixin,
)

_NAME = 'v9_access_policy_content_editor'
GOVERNED = (AccessPolicyDb, AccessAudienceDb, AccessAssetCollectionDb, AccessTargetDb)


@pytest.fixture
def migration():
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / f'{_NAME}.py'
    spec = importlib.util.spec_from_file_location(_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _apply(conn, step):
    with Operations.context(MigrationContext.configure(conn)):
        step()


def _has_column(conn, table):
    return any(c['name'] == 'content_updated_by' for c in sa.inspect(conn).get_columns(table))


def _predecessor(conn):
    # The four governed tables as they stand before v9: without content_updated_by.
    for model in GOVERNED:
        conn.execute(text(f"CREATE TABLE {model.__tablename__} (id VARCHAR PRIMARY KEY, name VARCHAR)"))


def test_every_governed_table_maps_the_column():
    assert all(issubclass(m, GovernedEntityMixin) and 'content_updated_by' in m.__table__.c for m in GOVERNED)


def test_upgrade_adds_the_column_to_every_governed_table_and_downgrade_removes_it(tmp_path, migration):
    assert migration.down_revision == 'v81_drop_retired_entitlements'
    engine = create_engine(f"sqlite:///{tmp_path / 'v9.db'}")
    with engine.begin() as conn:
        _predecessor(conn)
        _apply(conn, migration.upgrade)
        assert {m.__tablename__: _has_column(conn, m.__tablename__) for m in GOVERNED} == {
            m.__tablename__: True for m in GOVERNED}
        # The ORM reads what it maps.
        for model in GOVERNED:
            conn.execute(text(f"INSERT INTO {model.__tablename__} (id, name, content_updated_by) "
                              "VALUES ('1', 'x', 'editor@example.com')"))
            assert conn.execute(text(f"SELECT content_updated_by FROM {model.__tablename__}")).scalar() == \
                'editor@example.com'
        _apply(conn, migration.downgrade)
        assert not any(_has_column(conn, m.__tablename__) for m in GOVERNED)


def test_upgrade_after_the_first_v9_keeps_access_policies_and_adds_the_rest(tmp_path, migration):
    # A database that ran the first v9 (access_policies only) from a pre-release branch: the column is there
    # already on one table; the upgrade must add the other three, not fail on the existing one.
    engine = create_engine(f"sqlite:///{tmp_path / 'v9-partial.db'}")
    with engine.begin() as conn:
        _predecessor(conn)
        conn.execute(text("ALTER TABLE access_policies ADD COLUMN content_updated_by VARCHAR"))
        _apply(conn, migration.upgrade)
        assert all(_has_column(conn, m.__tablename__) for m in GOVERNED)
