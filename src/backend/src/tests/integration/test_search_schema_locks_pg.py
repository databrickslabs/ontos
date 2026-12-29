"""The search advisory locks are per schema (#1097): Ontos instances that share a
database, one schema each, don't contend; the replicas of one instance still serialize.

Every lock is ``(key, hashtext(schema))``. Under xdist each test also has its own
first keys (conftest ``_own_search_lock_keys``), so both schemas of a test share the
key and only the schema part tells them apart.
"""
import importlib.util
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from src.repositories import search_engine as se
from src.repositories import search_repository as repo
from src.tests.integration.test_search_engine_pg import _schema_env
from src.tests.integration.test_search_settings_parity_pg import ITEMS

_PG_URL = os.environ.get("SEARCH_TEST_PG_URL")

_JOB = (
    Path(__file__).resolve().parents[2] / "workflows" / "search_index_reindex"
    / "search_index_reindex.py"
)
_spec = importlib.util.spec_from_file_location("search_index_reindex_locks", _JOB)
job = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(job)


@pytest.fixture(autouse=True)
def _job_uses_the_test_lock_key(monkeypatch, search_lock_keys):
    monkeypatch.setattr(job, "SEARCH_INDEX_LOCK_KEY", search_lock_keys["index"])


def _schema_of(factory):
    with factory() as db:
        return db.execute(text("SELECT current_schema()")).scalar()


@pytest.fixture()
def two_schemas():
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set")
    a, teardown_a = _schema_env(_PG_URL)
    try:
        b, teardown_b = _schema_env(_PG_URL)
    except BaseException:
        teardown_a()
        raise
    try:
        yield a, b
    finally:
        teardown_b()
        teardown_a()


def test_index_lock_two_schemas_dont_contend_and_one_schema_serializes(two_schemas):
    a, b = two_schemas
    with se._index_lock(a):
        # Another instance (schema b) gets its index lock right away.
        with se._index_lock(b, wait="2s"):
            pass
        # Another replica of the same instance (schema a, its own connection) waits.
        with pytest.raises(OperationalError, match="lock timeout"):
            with se._index_lock(a, wait="300ms"):
                pass
    with se._index_lock(a, wait="2s"):  # released
        pass


def test_reconcile_lock_two_schemas_dont_contend_and_one_schema_serializes(two_schemas):
    a, b = two_schemas
    with a() as holder, a() as replica, b() as other_instance:
        assert repo.try_reconcile_lock(holder)
        try:
            assert not repo.try_reconcile_lock(replica)
            assert repo.try_reconcile_lock(other_instance)
            repo.release_reconcile_lock(other_instance)
        finally:
            repo.release_reconcile_lock(holder)
        assert repo.try_reconcile_lock(replica)
        repo.release_reconcile_lock(replica)


def test_rebuild_lock_two_schemas_dont_contend_and_one_schema_serializes(two_schemas):
    a, b = two_schemas
    with a() as holder:
        repo.replace_all(holder, ITEMS)  # holds the rebuild lock until this transaction ends
        with b() as other_instance:
            other_instance.execute(text("SET LOCAL lock_timeout = '2s'"))
            assert repo.replace_all(other_instance, ITEMS) >= 0
        with pytest.raises(OperationalError, match="lock timeout"):
            with a() as replica:
                replica.execute(text("SET LOCAL lock_timeout = '300ms'"))
                repo.replace_all(replica, ITEMS)
        holder.rollback()


def test_the_reindex_job_takes_the_apps_lock_of_its_own_schema_only(two_schemas):
    """The job hashes --postgres_schema; the app hashes current_schema(): the same lock."""
    a, b = two_schemas
    schema_a, schema_b = _schema_of(a), _schema_of(b)
    engines = {
        s: create_engine(_PG_URL, future=True, connect_args={"options": f"-csearch_path={s}"})
        for s in (schema_a, schema_b)
    }
    try:
        with se._index_lock(a):
            assert job.run_reindex(engines[schema_a], schema_a)["status"] == "skipped"
            summary = job.run_reindex(engines[schema_b], schema_b)
            assert "status" not in summary and summary["schema"] == schema_b
        with se._index_lock(b):
            assert "status" not in job.run_reindex(engines[schema_a], schema_a)
    finally:
        for engine in engines.values():
            engine.dispose()


def test_the_schema_key_is_never_null():
    """current_schema() is NULL without an existing search_path schema, and the lock
    functions are strict: a NULL second key would silently take no lock."""
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set")
    engine = create_engine(_PG_URL, future=True,
                           connect_args={"options": "-csearch_path=no_such_schema_x"})
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT current_schema()")).scalar() is None
            assert conn.execute(text(f"SELECT {se.SCHEMA_LOCK_KEY_SQL}")).scalar() is not None
    finally:
        engine.dispose()
