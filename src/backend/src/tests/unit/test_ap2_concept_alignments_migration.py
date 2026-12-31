"""ap2_concept_alignments (#2189 review): safe to run again, and the same indexes as the model.

The migration runs through Alembic on SQLite. A schema built with ``create_all`` (the
project's way to start a database) and then upgraded must not fail on the existing table, and
``source_iri`` has no index of its own (it leads ``uq_concept_alignment_pair``).
"""
import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine

from src.db_models.concept_alignments import ConceptAlignmentDecisionDb

_NAME = "ap2_concept_alignments"
_TABLE = "concept_alignment_decisions"


@pytest.fixture
def migration():
    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / f"{_NAME}.py"
    spec = importlib.util.spec_from_file_location(_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _apply(conn, step):
    with Operations.context(MigrationContext.configure(conn)):
        step()


def _indexes(conn):
    return {i["name"]: i["column_names"] for i in sa.inspect(conn).get_indexes(_TABLE)}


def _unique(conn):
    return {u["name"]: u["column_names"] for u in sa.inspect(conn).get_unique_constraints(_TABLE)}


def test_revision_and_parent_are_unchanged(migration):
    assert migration.revision == _NAME
    assert migration.down_revision == "aq1_ontology_lint_decisions"


def test_upgrade_creates_the_table_with_the_models_indexes(migration, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn:
        _apply(conn, migration.upgrade)
        migrated = (_indexes(conn), _unique(conn))
    model = create_engine(f"sqlite:///{tmp_path / 'model.db'}")
    ConceptAlignmentDecisionDb.__table__.create(bind=model)
    with model.begin() as conn:
        modelled = (_indexes(conn), _unique(conn))
    assert migrated == modelled
    indexes, unique = migrated
    assert indexes == {"ix_concept_alignment_decisions_target_iri": ["target_iri"]}
    assert unique == {"uq_concept_alignment_pair": ["source_iri", "target_iri"]}


def test_upgrade_over_an_existing_table_is_a_noop(migration, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    ConceptAlignmentDecisionDb.__table__.create(bind=engine)  # as create_all leaves it
    with engine.begin() as conn:
        before = _indexes(conn)
        _apply(conn, migration.upgrade)  # no DuplicateTable / duplicate index
        _apply(conn, migration.upgrade)
        assert _indexes(conn) == before


def test_downgrade_drops_the_table_and_runs_again(migration, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn:
        _apply(conn, migration.upgrade)
        _apply(conn, migration.downgrade)
        assert _TABLE not in sa.inspect(conn).get_table_names()
        _apply(conn, migration.downgrade)
        _apply(conn, migration.upgrade)
        assert _TABLE in sa.inspect(conn).get_table_names()

