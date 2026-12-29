"""The search_index_reindex workflow (#1059) against real Postgres / Lakebase.

``run_reindex`` is the job's whole logic (``main`` only adds the Lakebase OAuth
connection), so the tests drive it with an engine on a throwaway schema.
``SEARCH_TEST_PG_URL`` covers the pg engine (CI); ``SEARCH_TEST_LAKEBASE_URL``
covers BM25 rebuilds on a Lakebase Search branch (manual / nightly).
"""
import importlib.util
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from src.common.search_config_loader import SearchConfigLoader
from src.common.search_interfaces import SearchIndexItem
from src.repositories import search_repository as repo
from src.repositories.search_engine import BM25_INDEXES, prepare_engine
from src.tests.integration.test_search_engine_pg import _schema_env
from src.tests.integration.test_search_settings_parity_pg import _YAML, ITEMS

_PG_URL = os.environ.get("SEARCH_TEST_PG_URL")
_LAKEBASE_URL = os.environ.get("SEARCH_TEST_LAKEBASE_URL")
# Every feature the seeds use: BM25 calls must name what the caller may see.
ALL_FEATURES = [
    "assets", "compliance", "data-contracts", "data-products", "glossary", "projects",
    "semantic-models", "teams",
]

_JOB = (
    Path(__file__).resolve().parents[2] / "workflows" / "search_index_reindex"
    / "search_index_reindex.py"
)
_spec = importlib.util.spec_from_file_location("search_index_reindex", _JOB)
job = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(job)


def _env(url):
    factory, teardown = _schema_env(url)
    with factory() as db:
        schema = db.execute(text("SELECT current_schema()")).scalar()
    engine = create_engine(url, future=True, connect_args={"options": f"-csearch_path={schema}"})
    return factory, schema, engine, teardown


@pytest.fixture(autouse=True)
def _job_uses_the_test_lock_key(monkeypatch, search_lock_keys):
    """The job loads its own copy of the key; it shares the app's per-test key
    (conftest), as it shares (866002, hashtext(schema)) in production."""
    monkeypatch.setattr(job, "SEARCH_INDEX_LOCK_KEY", search_lock_keys["index"])


def _lock(schema):
    """Bind parameters of the job's index lock on ``schema``."""
    return {"k": job.SEARCH_INDEX_LOCK_KEY, "s": schema}


@pytest.fixture()
def pg():
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set")
    factory, schema, engine, teardown = _env(_PG_URL)
    try:
        prepare_engine(factory, "pg")  # trigram index
        with factory() as db:
            repo.upsert_documents(db, ITEMS)
        yield schema, engine
    finally:
        engine.dispose()
        teardown()


def test_pg_engine_has_nothing_stale_by_default(pg):
    schema, engine = pg
    summary = job.run_reindex(engine, schema)
    assert summary["engine"] == "pg" and summary["rows"] == len(ITEMS)
    assert summary["reindexed"] == {} and summary["failed"] == []
    assert (summary["analyze_seconds"] >= 0
            and summary["total_seconds"] >= summary["analyze_seconds"])


def test_a_run_skips_while_another_index_maintenance_run_holds_the_lock(pg):
    """Two REINDEX CONCURRENTLY runs on one index deadlock: the second one skips."""
    schema, engine = pg
    with engine.connect() as holder:
        holder = holder.execution_options(isolation_level="AUTOCOMMIT")
        assert holder.execute(text("SELECT pg_try_advisory_lock(:k, hashtext(:s))"),
                              _lock(schema)).scalar()
        try:
            summary = job.run_reindex(engine, schema, reindex_all=True)
            assert summary["status"] == "skipped" and summary["failed"] == []
        finally:
            holder.execute(text("SELECT pg_advisory_unlock(:k, hashtext(:s))"), _lock(schema))
    # Released: the next run does the work and releases the lock again.
    summary = job.run_reindex(engine, schema)
    assert summary["engine"] == "pg" and "status" not in summary
    with engine.connect() as probe:
        assert probe.execute(text("SELECT pg_try_advisory_lock(:k, hashtext(:s))"),
                             _lock(schema)).scalar()
        probe.execute(text("SELECT pg_advisory_unlock(:k, hashtext(:s))"), _lock(schema))
        probe.commit()


def test_reindex_all_rebuilds_every_search_index_except_the_primary_key(pg):
    schema, engine = pg
    summary = job.run_reindex(engine, schema, reindex_all=True)
    assert summary["failed"] == []
    assert "ix_search_documents_title_trgm" in summary["reindexed"]
    assert "ix_search_documents_type" in summary["reindexed"]
    assert not any(n.endswith("_pkey") for n in summary["reindexed"])
    assert all(t is not None for t in summary["reindexed"].values())


def test_reindex_fails_fast_behind_an_open_transaction_instead_of_queueing(pg):
    """REINDEX CONCURRENTLY waits for older transactions that touch the table. An open
    transaction (here an uncommitted ROW EXCLUSIVE lock) must not hold the job for
    its whole timeout: lock_timeout (5 s per step) fails each step instead."""
    schema, engine = pg
    with engine.connect() as holder:
        holder.execute(text(f'LOCK TABLE "{schema}".{job.TABLE} IN ROW EXCLUSIVE MODE'))
        try:
            summary = job.run_reindex(engine, schema, reindex_all=True)
        finally:
            holder.rollback()
    assert "status" not in summary  # ran, not skipped by the advisory lock
    rebuilds = [n for n in summary["failed"] if n in summary["reindexed"]]
    assert rebuilds and all(summary["reindexed"][n] is None for n in rebuilds)
    # Each step (rebuild or leftover drop) gives up after DDL_LOCK_TIMEOUT (5 s); the
    # run does not wait out the holder.
    assert summary["total_seconds"] < 10 * len(summary["reindexed"]) + 10


def test_missing_table_is_a_clear_error():
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set")
    engine = create_engine(_PG_URL, future=True)
    try:
        with pytest.raises(RuntimeError, match="SEARCH_BACKEND=postgres"):
            job.run_reindex(engine, "no_such_schema_for_search")
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not _LAKEBASE_URL,
    reason="SEARCH_TEST_LAKEBASE_URL not set (Lakebase Search branch)",
)
def test_lakebase_job_rebuilds_bm25_and_fixes_stale_scores():
    factory, schema, engine, teardown = _env(_LAKEBASE_URL)
    try:
        search_engine = prepare_engine(factory, "auto", bm25_enabled=True)
        config = SearchConfigLoader(config_path=_YAML).load(force_reload=True)
        with factory() as db:
            repo.upsert_documents(db, ITEMS)
        job.run_reindex(engine, schema)  # indexes were built on the empty table

        def score():
            with factory() as db:
                return dict(
                    repo.bm25_rank(db, "churn", config=config, engine=search_engine,
                    allowed_features=ALL_FEATURES, limit=1000)
                )["product::1"]

        before = score()
        with factory() as db:
            repo.upsert_documents(db, [
                SearchIndexItem(id=f"product::bulk{n}", type="data-product",
                    feature_id="data-products",
                                title=f"Churn report {n}", description="churn",
                                    link="/", tags=[], extra_data={})
                for n in range(300)
            ])
        stale = score()
        summary = job.run_reindex(engine, schema)
        fresh = score()

        assert summary["engine"] == "lakebase" and summary["rows"] == len(ITEMS) + 300
        assert set(summary["reindexed"]) == set(BM25_INDEXES.values()) and summary["failed"] == []
        assert stale == pytest.approx(before, rel=1e-6) and fresh < before
    finally:
        engine.dispose()
        teardown()


def test_leftover_reindex_copies_are_not_targets(pg):
    """<name>_ccnew / <name>_ccold copies of an interrupted REINDEX are cleaned up, not
    rebuilt: with reindex_all, rebuilding one after its base index dropped it failed
    the run (#1095 Isaac review)."""
    schema, engine = pg
    with engine.connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        conn.execute(text("CREATE INDEX ix_probe ON search_documents (title)"))
        conn.execute(text("CREATE INDEX ix_probe_ccnew ON search_documents (title)"))
        conn.execute(text("CREATE INDEX ix_probe_ccold ON search_documents (title)"))
        info = job.detect_engine(conn, schema)
    assert "ix_probe" in info["other_indexes"]
    assert not {"ix_probe_ccnew", "ix_probe_ccold"} & set(info["other_indexes"])
    summary = job.run_reindex(engine, schema, reindex_all=True)
    assert summary["failed"] == [] and "ix_probe" in summary["reindexed"]


def test_a_failing_lock_timeout_setting_still_releases_the_lock(pg, monkeypatch):
    schema, engine = pg
    monkeypatch.setattr(job, "DDL_LOCK_TIMEOUT", "not-an-interval")
    with pytest.raises(Exception):
        job.run_reindex(engine, schema)
    with engine.connect() as probe:
        assert probe.execute(text("SELECT pg_try_advisory_lock(:k, hashtext(:s))"),
                             _lock(schema)).scalar()
        probe.execute(text("SELECT pg_advisory_unlock(:k, hashtext(:s))"), _lock(schema))
        probe.commit()
