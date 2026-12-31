"""The decision correlation revision (ao5) on SQLite: upgrade, downgrade and repeat.

The table is built with only its pre-revision columns, so the revision's own guards and batch
rebuild run as they do on a database that already has the ARF decisions table. CI runs the full
chain on Postgres.
"""
import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"
REVISION = "ao5_decision_correlation"
ADDED = {"case_id", "parent_decision_id", "trace_id", "span_id", "requested_by"}
INDEXES = {"ix_authority_decisions_case_id", "ix_authority_decisions_parent_decision_id"}


def _module():
    spec = importlib.util.spec_from_file_location(REVISION, VERSIONS / f"{REVISION}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(conn, module, direction: str) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(module, direction)()


def _before_revision(conn) -> None:
    """The decisions table as ao4 leaves it: no correlation columns, one existing row."""
    conn.execute(sa.text(
        "CREATE TABLE authority_decisions ("
        " id VARCHAR NOT NULL PRIMARY KEY,"
        " relation_id VARCHAR NOT NULL,"
        " source VARCHAR NOT NULL,"
        " created_at TIMESTAMP NOT NULL)"
    ))
    conn.execute(sa.text(
        "INSERT INTO authority_decisions (id, relation_id, source, created_at) "
        "VALUES ('old-1', 'ar-1', 'mcp', '2026-12-01 10:00:00')"
    ))


def _columns(conn) -> set:
    return {c["name"] for c in sa.inspect(conn).get_columns("authority_decisions")}


def _indexes(conn) -> set:
    return {i["name"] for i in sa.inspect(conn).get_indexes("authority_decisions")}


def _self_foreign_key(conn):
    return next((fk for fk in sa.inspect(conn).get_foreign_keys("authority_decisions")
                 if fk["referred_table"] == "authority_decisions"), None)


def test_the_revision_follows_the_merge_head_and_its_id_fits_the_alembic_version_column():
    module = _module()
    assert module.down_revision == "ap1_merge_ao4_o6"
    assert module.revision == REVISION
    assert len(REVISION) <= 32


def test_upgrade_adds_the_columns_indexes_and_foreign_key_and_keeps_existing_rows():
    module = _module()
    with sa.create_engine("sqlite://").begin() as conn:
        _before_revision(conn)
        _run(conn, module, "upgrade")
        assert _columns(conn) >= ADDED
        assert _indexes(conn) >= INDEXES
        fk = _self_foreign_key(conn)
        assert fk is not None and fk["constrained_columns"] == ["parent_decision_id"]
        # The model names the same constraint, so a database built from the model and one upgraded from here match.
        assert fk["name"] == "fk_authority_decisions_parent_decision_id"
        row = conn.execute(sa.text(
            "SELECT case_id, parent_decision_id, trace_id, span_id FROM authority_decisions WHERE id = 'old-1'"
        )).one()
        assert tuple(row) == (None, None, None, None)


def test_upgrade_leaves_an_existing_column_or_index_alone():
    module = _module()
    with sa.create_engine("sqlite://").begin() as conn:
        _before_revision(conn)
        _run(conn, module, "upgrade")
        _run(conn, module, "upgrade")
        assert _columns(conn) >= ADDED and _indexes(conn) >= INDEXES


def test_downgrade_removes_what_the_upgrade_added_and_the_upgrade_repeats():
    module = _module()
    with sa.create_engine("sqlite://").begin() as conn:
        _before_revision(conn)
        _run(conn, module, "upgrade")
        _run(conn, module, "downgrade")
        assert not ADDED & _columns(conn)
        assert not INDEXES & _indexes(conn)
        assert _self_foreign_key(conn) is None
        assert conn.execute(sa.text("SELECT id FROM authority_decisions")).scalar() == "old-1"
        _run(conn, module, "upgrade")
        assert _columns(conn) >= ADDED and _indexes(conn) >= INDEXES
