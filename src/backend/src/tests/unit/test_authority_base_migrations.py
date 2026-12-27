"""The first ARF migrations, run as a chain up and down (aa1 -> ab1 -> ac1 -> ad1).

aa1 creates the Authority Relation tables (authority_relations, authority_affirmations,
authority_dna_runs, authority_decisions); ab1 adds the review columns to affirmations,
ac1 the evidence-sources column and ad1 the maturity cache on relations. Each downgrade
must return the schema to the state before it. Runs on SQLite; the DDL is the same
shape on Postgres, where CI runs the full chain.
"""
import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"
CHAIN = ["aa1_add_authority_resolution", "ab1_authority_review_participants",
         "ac1_authority_evidence_sources", "ad1_authority_maturity_cache"]
ARF_TABLES = {"authority_relations", "authority_affirmations", "authority_dna_runs", "authority_decisions"}


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(conn, module, direction: str) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(module, direction)()


def _columns(conn, table: str) -> set:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _tables(conn) -> set:
    return set(sa.inspect(conn).get_table_names())


def _mods():
    return {name: _load(name) for name in CHAIN}


def test_the_chain_is_linear_and_ends_on_ad1():
    mods = _mods()
    assert mods[CHAIN[0]].down_revision == "l1_entity_domain_associations"
    for prev, name in zip(CHAIN, CHAIN[1:]):
        assert mods[name].down_revision == mods[prev].revision, name


def test_upgrade_creates_all_four_relation_tables_and_their_columns():
    mods = _mods()
    with sa.create_engine("sqlite://").begin() as conn:
        _run(conn, mods[CHAIN[0]], "upgrade")
        assert ARF_TABLES <= _tables(conn)
        assert {"domain_context", "justification_chain", "dna_magnitude", "schedule_cron"} <= _columns(
            conn, "authority_relations")
        assert "evidence_sources" not in _columns(conn, "authority_relations")


def test_each_later_revision_adds_its_columns_and_its_downgrade_removes_them():
    mods = _mods()
    with sa.create_engine("sqlite://").begin() as conn:
        for name in CHAIN:
            _run(conn, mods[name], "upgrade")
        assert {"is_approver", "is_reviewer", "review_status", "review_answers", "review_request_id"} <= _columns(
            conn, "authority_affirmations")
        assert "evidence_sources" in _columns(conn, "authority_relations")
        assert {"maturity_level_order", "maturity_evaluated_at"} <= _columns(conn, "authority_relations")

        _run(conn, mods["ad1_authority_maturity_cache"], "downgrade")
        assert not {"maturity_level_order", "maturity_evaluated_at"} & _columns(conn, "authority_relations")
        _run(conn, mods["ac1_authority_evidence_sources"], "downgrade")
        assert "evidence_sources" not in _columns(conn, "authority_relations")
        _run(conn, mods["ab1_authority_review_participants"], "downgrade")
        assert not {"is_approver", "is_reviewer", "review_status", "review_answers", "review_request_id"} & _columns(
            conn, "authority_affirmations")
        assert ARF_TABLES <= _tables(conn)


def test_the_base_downgrade_drops_all_four_tables_and_the_chain_round_trips():
    mods = _mods()
    with sa.create_engine("sqlite://").begin() as conn:
        for name in CHAIN:
            _run(conn, mods[name], "upgrade")
        for name in reversed(CHAIN[1:]):
            _run(conn, mods[name], "downgrade")
        _run(conn, mods[CHAIN[0]], "downgrade")
        assert not ARF_TABLES & _tables(conn)
        # Upgrade again on the same database: the chain is repeatable.
        for name in CHAIN:
            _run(conn, mods[name], "upgrade")
        assert ARF_TABLES <= _tables(conn)
        assert "maturity_level_order" in _columns(conn, "authority_relations")
