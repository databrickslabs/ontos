"""A failed query embedding is remembered briefly (#1097 Isaac review).

One tool search embeds the same query several times (the visibility match per
type, then the search). With the endpoint down, that must cost one timeout per
query, not one per call, and the endpoint is asked again once the memo lapses.
"""
import pytest

from src.common import search_embeddings
from src.common.search_embeddings import QueryEmbeddingCache


class _Flaky:
    def __init__(self):
        self.calls = 0
        self.down = True

    def embed(self, texts):
        self.calls += 1
        if self.down:
            raise TimeoutError("endpoint timed out")
        return [[0.1, 0.2] for _ in texts]


def test_a_failure_is_not_retried_within_the_memo(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(search_embeddings.time, "monotonic", lambda: clock[0])
    embedder = _Flaky()
    cache = QueryEmbeddingCache(embedder, failure_ttl_seconds=30)

    for _ in range(3):
        with pytest.raises(TimeoutError):
            cache.get("Orders by region")
    assert embedder.calls == 1

    # Another query is asked for on its own
    with pytest.raises(TimeoutError):
        cache.get("customers")
    assert embedder.calls == 2


def test_a_slow_failure_is_memoized_from_when_the_attempt_finishes(monkeypatch):
    """The endpoint timeout (30 s, one retry) can outlast the failure TTL. The
    memo must count from the end of the attempt, or a slow failure stores an
    already-expired entry and every later call waits out the timeout again."""
    clock = [100.0]
    monkeypatch.setattr(search_embeddings.time, "monotonic", lambda: clock[0])

    class _Slow(_Flaky):
        def embed(self, texts):
            clock[0] += 61  # two 30 s timeouts plus a little
            return super().embed(texts)

    embedder = _Slow()
    cache = QueryEmbeddingCache(embedder, failure_ttl_seconds=30)
    with pytest.raises(TimeoutError):
        cache.get("orders")
    clock[0] += 5  # the next type's lookup in the same search
    with pytest.raises(TimeoutError):
        cache.get("orders")
    assert embedder.calls == 1


def test_the_endpoint_is_asked_again_once_the_memo_lapses(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(search_embeddings.time, "monotonic", lambda: clock[0])
    embedder = _Flaky()
    cache = QueryEmbeddingCache(embedder, failure_ttl_seconds=30)

    with pytest.raises(TimeoutError):
        cache.get("orders")
    embedder.down = False
    clock[0] += 31
    assert cache.get("orders") == [0.1, 0.2]
    assert cache.get("  ORDERS ") == [0.1, 0.2]  # cached now
    assert embedder.calls == 2
