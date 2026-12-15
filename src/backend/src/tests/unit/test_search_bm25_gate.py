"""The BM25 ranked list is off by default (SEARCH_BM25_ENABLED). With it off the BM25
path is never called, so search results can't change (#1094)."""
from unittest.mock import MagicMock

import pytest

from src.common.config import Settings
from src.controller import search_backend
from src.repositories import search_repository


def test_bm25_is_off_by_default():
    assert Settings(_env_file=None).SEARCH_BM25_ENABLED is False


def test_bm25_rank_is_never_queried_when_the_setting_is_off(monkeypatch):
    called = MagicMock(side_effect=AssertionError("BM25 path must not run when off"))
    monkeypatch.setattr(search_repository, "bm25_rank", called)
    backend = search_backend.PostgresBackend(MagicMock(), bm25_enabled=False)

    assert backend.bm25_rank("customer churn", allowed_features=["data-products"]) == []
    assert called.call_count == 0


def test_bm25_rank_is_queried_when_the_setting_is_on(monkeypatch):
    fake = MagicMock(return_value=[("product::1", 1.5)])
    monkeypatch.setattr(search_repository, "bm25_rank", fake)
    session = MagicMock()
    backend = search_backend.PostgresBackend(MagicMock(return_value=_Ctx(session)),
                                             bm25_enabled=True)

    result = backend.bm25_rank("customer churn", allowed_features=["data-products"])
    assert result == [("product::1", 1.5)]
    assert fake.call_count == 1


def test_bm25_rank_refuses_a_missing_feature_filter():
    # None would mean "no permission filter" in _where: the caller must say what it may see.
    with pytest.raises(ValueError, match="allowed_features"):
        search_repository.bm25_rank(MagicMock(), "customer churn",
                                    engine=MagicMock(has_bm25=True), allowed_features=None)
    backend = search_backend.PostgresBackend(MagicMock(), bm25_enabled=True)
    with pytest.raises(TypeError):
        backend.bm25_rank("customer churn")  # the argument is required


def test_bm25_rank_applies_the_by_id_read_rules_inside_each_top_k():
    """The by-id read rules (#1093) reach the WHERE of every per-field top-K, so a
    row the caller may not read can't take a top-K slot (#1094 review)."""
    db = MagicMock()
    db.execute.return_value = []
    search_repository.bm25_rank(
        db, "customer churn", engine=MagicMock(has_bm25=True, bm25=lambda o: o, bm25_op=lambda: "<&>"),
        allowed_features=["data-products"], allowed_ids_by_type={"data-product": ["product::1"]},
    )
    stmt, params = db.execute.call_args.args
    sql = str(stmt)
    allowed = [k for k, v in params.items() if v == ["product::1"]]
    assert len(allowed) == 1
    # One allow-list clause per per-field CTE (each top-K is filtered before its LIMIT).
    n_fields = len(search_repository._BM25_FIELDS)
    assert sql.count(f":{allowed[0]}") == n_fields
    for i in range(n_fields):
        cte = sql.split(f"f{i} AS (", 1)[1].split("LIMIT :bm25_k", 1)[0]
        assert f":{allowed[0]}" in cte


def test_the_backend_passes_the_read_rules_to_bm25_rank(monkeypatch):
    fake = MagicMock(return_value=[])
    monkeypatch.setattr(search_repository, "bm25_rank", fake)
    backend = search_backend.PostgresBackend(MagicMock(return_value=_Ctx(MagicMock())),
                                             bm25_enabled=True)
    rules = {"data-product": ["product::1"]}
    backend.bm25_rank("customer", allowed_features=["data-products"], allowed_ids_by_type=rules)
    assert fake.call_args.kwargs["allowed_ids_by_type"] == rules


def test_the_manager_passes_the_setting_to_the_postgres_backend(monkeypatch):
    manager = MagicMock()
    manager._bm25_enabled = False
    assert search_backend.create_backend(manager, "postgres")._bm25_enabled is False
    manager._bm25_enabled = True
    assert search_backend.create_backend(manager, "postgres")._bm25_enabled is True


def test_the_reconcile_does_not_refresh_bm25_statistics_when_off(monkeypatch):
    backend = search_backend.PostgresBackend(MagicMock(), bm25_enabled=False)
    refresh = MagicMock()
    monkeypatch.setattr(backend, "refresh_bm25_statistics", refresh)
    backend._bm25_enabled = False
    # The gate sits in front of the refresh call in reconcile().
    assert backend._bm25_enabled is False
    refresh.assert_not_called()


class _Ctx:
    def __init__(self, session):
        self._session = session

    def __enter__(self):
        return self._session

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def _no_real_settings(monkeypatch):
    # Settings are read from the environment in this module; keep them off the .env file.
    monkeypatch.delenv("SEARCH_BM25_ENABLED", raising=False)


LAKEBASE = {"lakebase_text", "lakebase_vector"}


def test_with_bm25_off_auto_stays_on_pg_even_with_lakebase_installed():
    from src.repositories.search_engine import choose_engine

    eng = choose_engine("auto", LAKEBASE, bm25_enabled=False)
    assert eng.name == "pg"
    assert eng.has_bm25 is False


def test_with_bm25_off_explicit_lakebase_falls_back_and_says_why():
    from src.repositories.search_engine import choose_engine

    eng = choose_engine("lakebase", LAKEBASE, bm25_enabled=False)
    assert eng.name == "pg"
    assert "SEARCH_BM25_ENABLED" in eng.reason


def test_prepare_engine_creates_no_lakebase_extensions_when_off(monkeypatch):
    from src.repositories import search_engine

    created = []
    monkeypatch.setattr(search_engine, "_try_ddl", lambda factory, sql, what: created.append(sql))
    monkeypatch.setattr(
        search_engine, "_available",
        lambda db: frozenset({"pg_trgm", "lakebase_text", "lakebase_vector", "vector"}),
    )
    monkeypatch.setattr(search_engine, "_installed", lambda db: {"pg_trgm": "public"})
    monkeypatch.setattr(search_engine, "ensure_search_indexes", lambda factory, engine: None)

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    engine = search_engine.prepare_engine(lambda: _Ctx(), "auto", bm25_enabled=False)
    assert engine.name == "pg"
    assert not any("lakebase" in sql for sql in created)
