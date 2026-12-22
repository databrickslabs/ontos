"""The manifest tables migration creates what the models declare, and drops it again."""
import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from src.db_models import manifests as models

VERSIONS = Path(__file__).resolve().parents[3] / 'alembic' / 'versions'
MIGRATION = VERSIONS / 'ad1_signed_manifests.py'
TABLES = ('data_product_manifests', 'data_product_manifest_attestations',
          'manifest_signing_keys', 'data_product_seal_failures')


def _migration():
    spec = importlib.util.spec_from_file_location('ad1_signed_manifests', MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _shape(inspector, table):
    return (
        {c['name']: (type(c['type']).__name__, c['nullable'])
         for c in inspector.get_columns(table)},
        sorted(tuple(u['column_names']) for u in inspector.get_unique_constraints(table)),
    )


def test_the_migration_matches_the_models_and_is_reversible():
    migrated = sa.create_engine('sqlite://')
    declared = sa.create_engine('sqlite://')
    models.Base.metadata.create_all(
        declared, tables=[models.Base.metadata.tables[t] for t in TABLES])

    with migrated.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        left, right = sa.inspect(conn), sa.inspect(declared)
        for table in TABLES:
            assert _shape(left, table) == _shape(right, table), table
        with Operations.context(MigrationContext.configure(conn)):
            _migration().downgrade()
        assert not set(TABLES) & set(sa.inspect(conn).get_table_names())
