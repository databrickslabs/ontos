"""Semantic search is off by default (#1096): without SEARCH_EMBEDDING_ENDPOINT there is
no embedder, no embedding worker, no vector columns or indexes, and keyword search is
exactly as before."""
from contextlib import nullcontext
from types import SimpleNamespace

from src.common.config import Settings
from src.common import search_embeddings
from src.controller import search_backend
from src.repositories import search_engine


def test_the_endpoint_is_unset_by_default():
    assert Settings(_env_file=None).SEARCH_EMBEDDING_ENDPOINT is None


def test_no_endpoint_means_no_embedder():
    assert search_embeddings.create_embedder(SimpleNamespace(SEARCH_EMBEDDING_ENDPOINT=None)) is None


def test_no_embedder_means_no_worker_and_no_query_embedding(monkeypatch):
    called = []
    monkeypatch.setattr(search_backend.PostgresBackend, "start_embeddings",
                        lambda self: called.append(True))
    backend = search_backend.PostgresBackend(lambda: None)
    backend._maybe_start_embeddings()
    assert called == []
    assert backend.embedding_worker is None


def test_prepare_without_embeddings_creates_no_vector_columns_or_indexes(monkeypatch):
    touched = []

    def refuse(*args, **kwargs):
        touched.append(args)
        raise AssertionError("embedding columns must not be touched when off")

    monkeypatch.setattr(search_engine, "ensure_embedding_columns", refuse)
    monkeypatch.setattr(search_engine, "_try_ddl", lambda factory, sql, what: None)
    monkeypatch.setattr(search_engine, "_available", lambda db: frozenset({"pg_trgm", "vector"}))
    monkeypatch.setattr(search_engine, "_installed", lambda db: {"pg_trgm": "public"})
    monkeypatch.setattr(search_engine, "_index_lock", lambda factory: nullcontext())
    monkeypatch.setattr(search_engine, "ensure_search_indexes", lambda factory, engine: None)

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    engine = search_engine.prepare_engine(lambda: _Ctx(), "auto")
    assert engine.embedding_dim == 0
    assert touched == []


def test_the_vector_extension_is_not_created_without_embeddings(monkeypatch):
    created = []
    monkeypatch.setattr(search_engine, "_try_ddl", lambda factory, sql, what: created.append(sql))
    monkeypatch.setattr(search_engine, "_available", lambda db: frozenset({"pg_trgm", "vector"}))
    monkeypatch.setattr(search_engine, "_installed", lambda db: {"pg_trgm": "public"})
    monkeypatch.setattr(search_engine, "_index_lock", lambda factory: nullcontext())
    monkeypatch.setattr(search_engine, "ensure_search_indexes", lambda factory, engine: None)

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    search_engine.prepare_engine(lambda: _Ctx(), "auto", embedding_dim=0)
    assert not any("vector" in sql.split() for sql in created)
