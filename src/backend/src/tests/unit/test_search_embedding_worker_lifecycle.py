"""Embedding worker lifecycle (#1096 Isaac review): replacement on another engine or
embedder, stopping every worker on shutdown, and a failed claim release."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.search_embeddings import EmbeddingStats
from src.controller import search_backend
from src.controller.search_embedding_worker import EmbeddingWorker


class _Embedder:
    endpoint = "m"
    dim = 4

    def __init__(self):
        self.stats = EmbeddingStats()

    def embed(self, texts):
        return [[0.5] * 4 for _ in texts]


def _engine(name="pg", method="hnsw", dim=4):
    return SimpleNamespace(name=name, vector_index_method=method, embedding_dim=dim,
                           vec=lambda t: t)


def test_serves_compares_the_engine_and_the_embedder():
    emb = _Embedder()
    worker = EmbeddingWorker(MagicMock(), _engine(), emb)
    assert worker.serves(_engine(), emb)
    assert not worker.serves(_engine("lakebase", "lakebase_ann"), emb)
    assert not worker.serves(_engine(dim=8), emb)
    assert not worker.serves(_engine(), _Embedder())


def test_a_backend_on_another_engine_replaces_the_cached_worker(monkeypatch):
    monkeypatch.setattr(search_backend.PostgresBackend, "_embedding_workers", {})
    monkeypatch.setattr(EmbeddingWorker, "start", lambda self: None)
    factory, emb = MagicMock(), _Embedder()
    first = search_backend.PostgresBackend(factory, embedder=emb)
    first.engine = _engine()
    first.start_embeddings()
    old = first.embedding_worker
    second = search_backend.PostgresBackend(factory, embedder=emb)
    second.engine = _engine("lakebase", "lakebase_ann")
    second.start_embeddings()
    assert second.embedding_worker is not old
    assert old._stop.is_set()                         # the old one was stopped
    third = search_backend.PostgresBackend(factory, embedder=emb)
    third.engine = _engine("lakebase", "lakebase_ann")
    third.start_embeddings()
    assert third.embedding_worker is second.embedding_worker   # same setup: reused


def test_shutdown_stops_every_worker_not_only_the_active_backends(monkeypatch):
    stopped = []
    workers = {object(): SimpleNamespace(stop=lambda timeout: stopped.append(timeout))
               for _ in range(2)}
    monkeypatch.setattr(search_backend.PostgresBackend, "_embedding_workers", workers)
    search_backend.PostgresBackend.stop_embedding_workers(5)
    assert stopped == [5, 5] and workers == {}


def test_a_failed_claim_release_doesnt_mask_the_batch_error(monkeypatch):
    from src.repositories import search_repository as repo

    @contextmanager
    def session():
        yield MagicMock()

    row = {"id": "a", "title": "t", "description": "", "aux_text": "", "embedding_hash": None,
           "updated_at": 1, "has_embedding": False, "embedding_error": None,
           "embedding_attempts": 0}
    monkeypatch.setattr(repo, "claim_pending_embeddings", lambda *a, **k: [row])
    monkeypatch.setattr(repo, "store_embeddings", MagicMock(side_effect=ValueError("store")))

    def broken_release(*a, **k):
        raise ConnectionError("db gone")

    monkeypatch.setattr(repo, "release_embedding_claims", broken_release)
    worker = EmbeddingWorker(session, _engine(), _Embedder())
    with pytest.raises(ValueError, match="store"):
        worker.run_batch()
