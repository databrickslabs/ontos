"""The aq1 migration (ontology_lint_decisions, #2181) through Alembic: retry-safe,
reversible, and the same table as the model, without a redundant index."""
import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine

from src.common.database import Base
from src.db_models.ontology_lint import OntologyLintDecisionDb

_NAME = 'aq1_ontology_lint_decisions'
_TABLE = 'ontology_lint_decisions'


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


def _state(conn):
    inspector = sa.inspect(conn)
    if _TABLE not in inspector.get_table_names():
        return None
    columns = {c['name'] for c in inspector.get_columns(_TABLE)}
    uniques = {tuple(u['column_names']) for u in inspector.get_unique_constraints(_TABLE)}
    indexes = {i['name'] for i in inspector.get_indexes(_TABLE) if not i.get('unique')}
    return columns, uniques, indexes


def test_upgrade_twice_downgrade_and_upgrade_again(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 'aq1.db'}")
    model_columns = {c.name for c in OntologyLintDecisionDb.__table__.columns}
    with engine.begin() as conn:
        _apply(conn, migration.upgrade)
        state = _state(conn)
        # The unique key serves the lookups by model_iri: no other index.
        assert state == (model_columns, {('model_iri', 'rule_id', 'iri')}, set())

        _apply(conn, migration.upgrade)  # a retried upgrade
        assert _state(conn) == state

        _apply(conn, migration.downgrade)
        assert _state(conn) is None
        _apply(conn, migration.downgrade)  # nothing left to drop

        _apply(conn, migration.upgrade)
        assert _state(conn) == state
    engine.dispose()


def test_upgrade_keeps_the_table_create_all_made(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 'aq1.db'}")
    Base.metadata.create_all(engine, tables=[OntologyLintDecisionDb.__table__])
    with engine.begin() as conn:
        before = _state(conn)
        _apply(conn, migration.upgrade)
        assert _state(conn) == before
        assert before[2] == set()
    engine.dispose()


def test_downgrade_drops_the_index_an_earlier_draft_made(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 'aq1.db'}")
    with engine.begin() as conn:
        _apply(conn, migration.upgrade)
        conn.execute(sa.text(f'CREATE INDEX {migration._OLD_INDEX} ON {_TABLE} (model_iri)'))
        _apply(conn, migration.downgrade)
        assert _state(conn) is None
    engine.dispose()
