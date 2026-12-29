"""Semantic search: embedding columns, ANN index, background embedding, vector ranking (#1060).

- ``SEARCH_TEST_PG_URL`` with pgvector (the CI ``pgvector/pgvector:pg17`` service;
  skipped where ``vector`` isn't available): HNSW path with a deterministic
  concept-based fake embedder, so "a zero-lexical-overlap query finds the right
  item" is testable without a model.
- ``SEARCH_TEST_LAKEBASE_URL``: the same on Lakebase Search (``lakebase_ann``).
- ``SEARCH_TEST_EMBEDDING_PROFILE`` (+ optional ``SEARCH_TEST_EMBEDDING_ENDPOINT``,
  default ``databricks-gte-large-en``): the real Databricks embedding endpoint.
"""
import math
import os
import re
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from src.common.search_config_loader import SearchConfigLoader
from src.common.search_embeddings import (
    DatabricksEmbedder, EmbeddingInputRejected, EmbeddingSchemaMismatch, EmbeddingStats, QueryEmbeddingCache,
)
from src.common.search_interfaces import SearchIndexItem
from src.controller.search_backend import PostgresBackend
from src.controller.search_embedding_worker import EmbeddingWorker
from src.repositories import search_repository as repo
from src.repositories.search_engine import EMBEDDING_INDEXES, prepare_engine
from src.tests.integration.test_search_engine_pg import _schema_env
from src.tests.integration.test_search_settings_parity_pg import _YAML, ITEMS

_PG_URL = os.environ.get("SEARCH_TEST_PG_URL")
_LAKEBASE_URL = os.environ.get("SEARCH_TEST_LAKEBASE_URL")
_EMBED_PROFILE = os.environ.get("SEARCH_TEST_EMBEDDING_PROFILE")

# Concept axes: synonyms share an axis, so related wording lands close together
# without any shared token ("client attrition" ~ "Customer Churn").
_CONCEPTS = {
    "customer": 0, "customers": 0, "client": 0, "clients": 0, "consumer": 0,
    "churn": 1, "attrition": 1, "retention": 1, "leaving": 1,
    "sales": 2, "revenue": 2, "transactions": 2, "income": 2,
    "order": 3, "orders": 3, "purchase": 3, "purchases": 3,
    "contract": 4, "agreement": 4,
    "team": 5, "squad": 5, "crew": 5,
    "value": 6, "lifetime": 6, "worth": 6,
    "profile": 7, "360": 7, "unified": 7,
}
DIM = len(set(_CONCEPTS.values()))
MODEL = "concepts-v1"  # ConceptEmbedder's default endpoint: what the queue is keyed on


class ConceptEmbedder:
    dim = DIM

    def __init__(self, fail_after_calls=None, endpoint=MODEL, reject=None, on_embed=None):
        self.stats = EmbeddingStats()
        self.fail_after_calls = fail_after_calls
        self.endpoint = endpoint
        self.reject = reject          # texts containing this word get a 400
        self.on_embed = on_embed      # side effect while the "endpoint call" runs

    def embed(self, texts):
        if self.fail_after_calls is not None and self.stats.calls >= self.fail_after_calls:
            self.stats.add(calls=1, errors=1)
            raise RuntimeError("endpoint unavailable")
        if self.reject and any(self.reject in t for t in texts):
            self.stats.add(calls=1, errors=1)
            raise EmbeddingInputRejected("input too long")
        if self.on_embed:
            self.on_embed()
        out = []
        for t in texts:
            v = [0.0] * DIM
            for w in re.findall(r"\w+", t.lower()):
                if w in _CONCEPTS:
                    v[_CONCEPTS[w]] += 1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / norm if any(v) else 1.0 / math.sqrt(DIM) for x in v])
        self.stats.add(calls=1, texts=len(texts), tokens=sum(len(t.split()) for t in texts))
        return out


def _config():
    return SearchConfigLoader(config_path=_YAML).load(force_reload=True)


def _vector_env(url, requested="pg"):
    factory, teardown = _schema_env(url)
    with factory() as db:
        has_vector = db.execute(
            text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")).scalar()
    if not has_vector:
        teardown()
        pytest.skip("pgvector not available on this Postgres")
    engine = prepare_engine(factory, requested, embedding_dim=DIM, bm25_enabled=True)
    with factory() as db:
        repo.upsert_documents(db, ITEMS)
    return factory, engine, teardown


@pytest.fixture()
def pgv():
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set")
    factory, engine, teardown = _vector_env(_PG_URL)
    try:
        yield factory, engine
    finally:
        teardown()


def _worker(factory, engine, embedder=None, batch_size=4, sleep=None):
    return EmbeddingWorker(factory, engine, embedder or ConceptEmbedder(), batch_size=batch_size,
                           sleep=sleep or (lambda seconds: None))


def _ids(ranked):
    return [i for i, _ in ranked]


# Every feature the seeds use: vector calls must name what the caller may see (#1096 review).
ALL_FEATURES = [
    "assets", "compliance", "data-contracts", "data-products", "glossary", "projects",
    "semantic-models", "teams",
]


def _rank(factory, engine, embedder, query, **kw):
    kw.setdefault("allowed_features", ALL_FEATURES)
    with factory() as db:
        return repo.vector_rank(
            db, embedder.embed([query])[0], config=_config(), engine=engine, **kw)


# ------------------------------------------------------------------ pgvector

def test_embedding_columns_and_hnsw_index(pgv):
    factory, engine = pgv
    assert engine.embedding_dim == DIM and engine.vector_index_method == "hnsw"
    with factory() as db:
        idx = db.execute(text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"),
                         {"n": EMBEDDING_INDEXES["hnsw"]}).scalar()
        pending = repo.count_pending_embeddings(db, model=MODEL)
    assert idx and "hnsw" in idx and "vector_cosine_ops" in idx
    assert pending == len(ITEMS)  # nothing embedded yet


def test_zero_lexical_overlap_query_finds_the_item_semantically(pgv):
    factory, engine = pgv
    embedder = ConceptEmbedder()
    _worker(factory, engine, embedder).run_until_idle()
    with factory() as db:
        # no lexical match
        assert repo.search(db, "client attrition", config=_config())["total_count"] == 0
    ranked = _rank(factory, engine, embedder, "client attrition")
    assert ranked[0][0] == "product::1"            # Customer Churn
    assert 0 < ranked[0][1] <= 1.0001


def test_unchanged_documents_are_not_re_embedded(pgv):
    factory, engine = pgv
    embedder = ConceptEmbedder()
    worker = _worker(factory, engine, embedder)
    worker.run_until_idle()
    texts_after_backfill = embedder.stats.texts
    assert texts_after_backfill == len(ITEMS)

    with factory() as db:  # a reconcile re-sends every row; unchanged ones aren't rewritten...
        repo.upsert_documents(db, ITEMS)
        assert repo.count_pending_embeddings(db, model=MODEL) == 0
        # ...and a row whose updated_at moved without a text change (e.g. only
        # extra_data changed) matches its hash: no endpoint call.
        db.execute(text("UPDATE search_documents SET updated_at = clock_timestamp()"))
    stats = worker.run_until_idle()
    assert embedder.stats.texts == texts_after_backfill
    assert stats["unchanged"] == len(ITEMS)

    changed = ITEMS[1].model_copy(update={"description": "Revenue and income by store"})
    with factory() as db:
        repo.upsert_documents(db, [changed])
    worker.run_until_idle()
    assert embedder.stats.texts == texts_after_backfill + 1  # only the edited document
    with factory() as db:
        assert repo.count_pending_embeddings(db, model=MODEL) == 0


def test_backfill_is_resumable_after_an_endpoint_failure(pgv):
    factory, engine = pgv
    flaky = ConceptEmbedder(fail_after_calls=1)        # first batch works, then the endpoint fails
    with pytest.raises(RuntimeError, match="unavailable"):
        _worker(factory, engine, flaky, batch_size=4).run_until_idle()
    with factory() as db:
        assert repo.count_pending_embeddings(db, model=MODEL) == len(ITEMS) - 4   # first batch kept
    resumed = ConceptEmbedder()
    _worker(factory, engine, resumed, batch_size=4).run_until_idle()
    assert resumed.stats.texts == len(ITEMS) - 4                     # only the remainder
    with factory() as db:
        assert repo.count_pending_embeddings(db, model=MODEL) == 0


def test_vector_rank_applies_filters_permissions_and_disabled_types(pgv):
    factory, engine = pgv
    embedder = ConceptEmbedder()
    _worker(factory, engine, embedder).run_until_idle()
    contracts = _rank(factory, engine, embedder, "client agreement", type_filter="data-contract")
    assert contracts and all(i.startswith("contract::") for i in _ids(contracts))
    allowed = _rank(factory, engine, embedder, "client attrition", allowed_features=["teams"])
    assert _ids(allowed) == ["team::9"]
    config = _config()
    config.asset_types["data-product"].enabled = False
    with factory() as db:
        no_products = repo.vector_rank(db, embedder.embed(["client attrition"])[0], config=config,
                                       engine=engine, allowed_features=ALL_FEATURES)
    assert not any(i.startswith("product::") for i in _ids(no_products))


def test_backend_embeds_in_the_background_and_degrades_when_the_endpoint_fails(pgv):
    factory, engine = pgv
    embedder = ConceptEmbedder()
    backend = PostgresBackend(factory, config_provider=_config, embedder=embedder)
    backend.engine = engine
    backend.start_embeddings()
    try:
        backend.embedding_worker._debounce = 0
        new = SearchIndexItem(id="product::77", type="data-product", feature_id="data-products",
                              title="Consumer Attrition Signals", description="", link="/",
                                  tags=[], extra_data={})
        backend.upsert([new])  # wakes the worker
        import time
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with factory() as db:
                if not repo.count_pending_embeddings(db, model=MODEL):
                    break
            time.sleep(0.2)
        assert "product::77" in _ids(
            backend.vector_rank("client churn", allowed_features=ALL_FEATURES)
        )[:2]

        embedder.fail_after_calls = 0                     # endpoint goes down
        backend._query_vectors = QueryEmbeddingCache(embedder)  # no cached query vector
        # degrades, never raises
        assert backend.vector_rank("client attrition", allowed_features=ALL_FEATURES) == []
    finally:
        backend.embedding_worker.stop(timeout=5)


def _pending(factory, model=MODEL):
    with factory() as db:
        return repo.count_pending_embeddings(db, model=model)


def test_writes_dont_wait_on_the_endpoint_and_edits_made_meanwhile_are_re_embedded(pgv):
    factory, engine = pgv
    edited = ITEMS[0].model_copy(update={"description": "Revenue by store"})

    def user_saves_during_the_call():
        with factory() as db:  # another session; would block if the worker held row locks
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            repo.upsert_documents(db, [edited])

    embedder = ConceptEmbedder(on_embed=user_saves_during_the_call)
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS))
    worker.run_batch()
    assert _pending(factory) == 1          # the stale vector for the edited row wasn't stored
    embedder.on_embed = None
    worker.run_until_idle()
    assert _pending(factory) == 0


def test_a_document_the_endpoint_rejects_doesnt_stall_the_rest(pgv):
    factory, engine = pgv
    with factory() as db:
        repo.upsert_documents(db, [ITEMS[0].model_copy(update={"description": "POISON " * 50})])
    stats = _worker(
        factory, engine, ConceptEmbedder(reject="POISON"), batch_size=len(ITEMS),
    ).run_until_idle()
    assert stats["rejected"] == 1 and stats["embedded"] == len(ITEMS) - 1
    assert _pending(factory) == 0          # the rejected text isn't retried until it changes
    with factory() as db:
        repo.upsert_documents(db, [ITEMS[0]])  # fixed
    assert _pending(factory) == 1


def test_an_outage_still_backs_off_instead_of_rejecting_documents(pgv):
    factory, engine = pgv
    with pytest.raises(RuntimeError):
        _worker(factory, engine, ConceptEmbedder(fail_after_calls=0)).run_batch()
    assert _pending(factory) == len(ITEMS)  # claims released, nothing marked


class _ShortReply(ConceptEmbedder):
    def embed(self, texts):
        return super().embed(texts)[:-1]  # the endpoint returns one vector too few


def test_a_short_embedding_reply_fails_the_batch_instead_of_dropping_rows(pgv):
    factory, engine = pgv
    # Each row's own call comes back short too, so the outage guard stops the cycle.
    with pytest.raises(RuntimeError, match="unavailable"):
        _worker(factory, engine, _ShortReply()).run_batch()
    assert _pending(factory) == len(ITEMS)  # nothing stored, claims released


def test_a_re_created_embedding_column_is_re_embedded(pgv):
    factory, engine = pgv
    _worker(factory, engine).run_until_idle()
    with factory() as db:
        db.execute(text("UPDATE search_documents SET embedding = NULL"))  # as after DROP + re-add
    assert _pending(factory) == len(ITEMS)
    stats = _worker(factory, engine).run_until_idle()
    assert stats["embedded"] == len(ITEMS) and stats["unchanged"] == 0


def test_switching_the_model_re_embeds_everything(pgv):
    """Same vector size, other model: every row is pending again with no edit at all
    (the queue is keyed on the model, not only on timestamps; #1096 review of 15 Dec)."""
    factory, engine = pgv
    _worker(factory, engine, ConceptEmbedder(endpoint="model-a")).run_until_idle()
    assert _pending(factory, "model-a") == 0
    assert _pending(factory, "model-b") == len(ITEMS)
    model_b = ConceptEmbedder(endpoint="model-b")
    stats = _worker(factory, engine, model_b).run_until_idle()
    assert stats["embedded"] == len(ITEMS) and stats["unchanged"] == 0
    assert model_b.stats.texts == len(ITEMS)
    assert _pending(factory, "model-b") == 0
    with factory() as db:
        models = db.execute(text("SELECT DISTINCT embedding_model FROM search_documents")).all()
    assert [m for (m,) in models] == ["model-b"]


class _VersionedEmbedder(DatabricksEmbedder):
    """The real embedder's model key (endpoint + SEARCH_EMBEDDING_MODEL_VERSION) over
    the concept vectors, so no endpoint is needed."""

    def __init__(self, version=None):
        super().__init__(SimpleNamespace(), MODEL, DIM, model_version=version)
        self._fake = ConceptEmbedder()
        self.stats = self._fake.stats

    def embed(self, texts):
        return self._fake.embed(texts)


def test_bumping_the_model_version_re_embeds_everything(pgv):
    """Same endpoint name, new SEARCH_EMBEDDING_MODEL_VERSION: every row is pending
    again and is re-embedded, not just marked current (#1097)."""
    factory, engine = pgv
    _worker(factory, engine).run_until_idle()           # embedded under the endpoint name
    unversioned = _VersionedEmbedder()
    stats = _worker(factory, engine, unversioned).run_until_idle()
    assert stats.get("embedded", 0) == 0 and unversioned.stats.calls == 0  # no version: same key

    v2 = _VersionedEmbedder("2")
    assert _pending(factory, f"{MODEL}@2") == len(ITEMS)
    stats = _worker(factory, engine, v2).run_until_idle()
    assert stats["embedded"] == len(ITEMS) and stats["unchanged"] == 0
    assert v2.stats.texts == len(ITEMS)
    assert _pending(factory, f"{MODEL}@2") == 0
    with factory() as db:
        models = db.execute(text("SELECT DISTINCT embedding_model FROM search_documents")).all()
    assert [m for (m,) in models] == [f"{MODEL}@2"]

    again = _VersionedEmbedder("2")                     # a restart on the same version
    _worker(factory, engine, again).run_until_idle()
    assert again.stats.calls == 0


def test_a_switch_also_retries_rows_set_aside_under_the_old_model(pgv):
    factory, engine = pgv
    poison = _set_description(factory, 0, "POISON " * 50)
    _worker(factory, engine, ConceptEmbedder(endpoint="model-a", reject="POISON"),
            batch_size=len(ITEMS)).run_until_idle()
    assert _pending(factory, "model-a") == 0         # rejected, and stays out for model-a
    stats = _worker(factory, engine, ConceptEmbedder(endpoint="model-b"),
                    batch_size=len(ITEMS)).run_until_idle()
    assert stats["embedded"] == len(ITEMS) and stats["rejected"] == 0
    assert not _embedding_state(factory, poison.id).no_vector


def test_rows_embedded_before_the_model_column_are_checked_once_without_endpoint_calls(pgv):
    factory, engine = pgv
    _worker(factory, engine).run_until_idle()
    with factory() as db:                            # as right after the upgrade adds the column
        db.execute(text("UPDATE search_documents SET embedding_model = NULL"))
    assert _pending(factory) == len(ITEMS)
    embedder = ConceptEmbedder()
    stats = _worker(factory, engine, embedder).run_until_idle()
    assert stats["unchanged"] == len(ITEMS) and embedder.stats.calls == 0
    assert _pending(factory) == 0


def test_filtered_semantic_query_isnt_starved_by_the_ann_candidate_limit(pgv):
    """HNSW returns ~ef_search (40) candidates before WHERE filters apply."""
    factory, engine = pgv
    with factory() as db:
        repo.upsert_documents(db, [
            SearchIndexItem(id=f"product::churn{n}", type="data-product",
                feature_id="data-products",
                            title=f"Customer Churn {n}", description="client attrition",
                                link="/", tags=[],
                            extra_data={})
            for n in range(300)
        ])
    embedder = ConceptEmbedder()
    _worker(factory, engine, embedder, batch_size=100).run_until_idle()
    teams = _rank(factory, engine, embedder, "client attrition", type_filter="team")
    assert "team::9" in _ids(teams)


def test_by_id_read_rules_apply_before_the_top_n(pgv):
    """Documents the caller can't read must not take top-N slots (#1096 review of 15 Dec):
    300 closer neighbours the caller may not read, one readable product further away."""
    factory, engine = pgv
    with factory() as db:
        repo.upsert_documents(db, [
            SearchIndexItem(id=f"product::churn{n}", type="data-product",
                            feature_id="data-products", title=f"Client Attrition {n}",
                            description="client attrition", link="/", tags=[],
                            extra_data={})
            for n in range(300)
        ])
    embedder = ConceptEmbedder()
    _worker(factory, engine, embedder, batch_size=100).run_until_idle()
    rules = {"data-product": ["product::1"]}
    ranked = _rank(factory, engine, embedder, "client attrition", limit=3,
                   type_filter="data-product", allowed_ids_by_type=rules)
    assert _ids(ranked) == ["product::1"]
    unrestricted = _rank(factory, engine, embedder, "client attrition", limit=3,
                         type_filter="data-product")
    assert "product::1" not in _ids(unrestricted)       # the rule is what made room for it

    backend = PostgresBackend(factory, config_provider=_config, embedder=embedder)
    backend.engine = engine
    backend._query_vectors = QueryEmbeddingCache(embedder)
    via_backend = backend.vector_rank("client attrition", type_filter="data-product",
                                      allowed_features=ALL_FEATURES,
                                      allowed_ids_by_type=rules, limit=3)
    assert _ids(via_backend) == ["product::1"]


def test_filtered_semantic_queries_widen_the_hnsw_scan(pgv):
    # Small test tables are planned without the HNSW index, so check the
    # settings the query runs with (pgvector >= 0.8 for iterative_scan).
    factory, _ = pgv
    with factory() as db:
        repo._hnsw_filtered_scan(db, 200)
        assert db.execute(text("SELECT current_setting('hnsw.ef_search')")).scalar() == "200"
        version = db.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")).scalar()
        if tuple(int(x) for x in version.split(".")[:2]) >= (0, 8):
            assert (db.execute(text("SELECT current_setting('hnsw.iterative_scan')")).scalar()
                        == "relaxed_order")
    with factory() as db:  # transaction-local
        assert (db.execute(text("SELECT current_setting('hnsw.ef_search', true)")).scalar()
                    in (None, "", "40"))


def test_full_rebuild_keeps_embeddings(pgv):
    factory, engine = pgv
    _worker(factory, engine).run_until_idle()
    with factory() as db:
        repo.replace_all(db, ITEMS[1:])
        assert repo.count_pending_embeddings(db, model=MODEL) == 0
        embedded = db.execute(text(
            "SELECT count(*) FROM search_documents WHERE embedding IS NOT NULL")).scalar()
        assert embedded == len(ITEMS) - 1


def test_a_changed_embedding_size_turns_semantic_search_off(pgv):
    factory, _ = pgv
    assert prepare_engine(factory, "pg", embedding_dim=DIM * 2).embedding_dim == 0


class ServerError(Exception):
    """A non-4xx endpoint failure. Its message echoes the input, which must never be stored."""
    status_code = 500


class _BrokenFor(ConceptEmbedder):
    """Fails with a 500 for any text containing ``broken`` (set it to None to heal)."""

    def __init__(self, broken, **kw):
        super().__init__(**kw)
        self.broken = broken
        self.alone_calls = 0  # single-text calls: the per-row attempts

    def embed(self, texts):
        if self.broken and any(self.broken in t for t in texts):
            if len(texts) == 1:
                self.alone_calls += 1
            self.stats.add(calls=1, errors=1)
            raise ServerError(f"500 for input: {texts}")
        return super().embed(texts)


def _set_description(factory, index, description):
    row = ITEMS[index].model_copy(update={"description": description})
    with factory() as db:
        repo.upsert_documents(db, [row])
    return row


def _embedding_state(factory, doc_id):
    with factory() as db:
        return db.execute(text(
            "SELECT embedding IS NULL AS no_vector, embedding_attempts AS attempts, "
            "embedding_error AS error FROM search_documents WHERE id = :id"
        ), {"id": doc_id}).one()


def test_one_bad_row_is_isolated_and_skipped_after_three_attempts(pgv):
    factory, engine = pgv
    bad = _set_description(factory, 1, "BROKEN Revenue and income by store")
    sleeps = []
    embedder = _BrokenFor("BROKEN")
    stats = _worker(factory, engine, embedder, batch_size=len(ITEMS),
                    sleep=sleeps.append).run_until_idle()
    assert stats["embedded"] == len(ITEMS) - 1       # the good rows still got vectors
    assert stats["skipped"] == 1
    assert embedder.alone_calls == 3                  # 3 attempts for the bad row
    assert sleeps == [1.0, 4.0]                       # backoff before attempts 2 and 3
    state = _embedding_state(factory, bad.id)
    assert state.no_vector and state.attempts == 3
    assert state.error == "ServerError"               # class name only, no endpoint text
    assert _pending(factory) == 0


def test_a_skipped_row_is_not_retried_in_the_same_run(pgv):
    factory, engine = pgv
    _set_description(factory, 1, "BROKEN Revenue and income by store")
    embedder = _BrokenFor("BROKEN")
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS))
    worker.run_until_idle()
    assert embedder.alone_calls == 3
    assert worker.run_batch() == 0                    # nothing pending: the skip holds
    assert worker.run_until_idle()["batches"] == 0
    assert embedder.alone_calls == 3


def test_a_skipped_row_is_re_embedded_only_when_its_content_changes(pgv):
    factory, engine = pgv
    bad = _set_description(factory, 1, "BROKEN Revenue and income by store")
    embedder = _BrokenFor("BROKEN")
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS))
    worker.run_until_idle()
    assert embedder.alone_calls == 3
    with factory() as db:                             # saved again, same text: no write
        repo.upsert_documents(db, [bad])
    assert _pending(factory) == 0
    worker.run_until_idle()
    assert embedder.alone_calls == 3
    with factory() as db:                             # the text changes
        repo.upsert_documents(db, [bad.model_copy(update={"description": "Revenue by store"})])
    assert _pending(factory) == 1
    embedder.broken = None                            # and the endpoint is back
    worker.run_until_idle()
    state = _embedding_state(factory, bad.id)
    assert not state.no_vector and state.attempts == 0 and state.error is None
    assert _pending(factory) == 0


def test_a_4xx_is_set_aside_at_once_without_retry_or_backoff(pgv):
    factory, engine = pgv
    poison = _set_description(factory, 0, "POISON " * 50)
    sleeps = []
    stats = _worker(factory, engine, ConceptEmbedder(reject="POISON"), batch_size=len(ITEMS),
                    sleep=sleeps.append).run_until_idle()
    assert stats["rejected"] == 1 and stats["skipped"] == 0
    assert sleeps == []
    state = _embedding_state(factory, poison.id)
    assert state.no_vector and state.attempts == 0 and state.error is None


class _StatusError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


class _Down(ConceptEmbedder):
    """Every call fails with ``status`` while ``down`` (None: a transport error)."""

    def __init__(self, status, **kw):
        super().__init__(**kw)
        self.status = status
        self.down = True

    def embed(self, texts):
        if self.down:
            self.stats.add(calls=1, errors=1)
            raise _StatusError(self.status) if self.status else ConnectionError("reset")
        return super().embed(texts)


@pytest.mark.parametrize("n_edited", [1, 2])
@pytest.mark.parametrize("status", [500, 503, None])
def test_a_small_batch_during_an_outage_stays_pending(pgv, n_edited, status):
    """One or two edits while the endpoint is down: the usual case. The guard used to
    need three failures in a row, so these were stored as skipped (#1096 review)."""
    factory, engine = pgv
    _worker(factory, engine).run_until_idle()
    edited = [_set_description(factory, i, f"Revenue by store {i}") for i in range(n_edited)]
    embedder = _Down(status)
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS))
    with pytest.raises(RuntimeError, match="unavailable"):
        worker.run_batch()
    assert worker.stats()["skipped"] == 0
    assert _pending(factory) == n_edited
    for row in edited:
        state = _embedding_state(factory, row.id)
        assert state.attempts == 0 and state.error is None
    embedder.down = False                              # the endpoint is back
    assert worker.run_until_idle()["embedded"] == n_edited
    assert _pending(factory) == 0


@pytest.mark.parametrize("status", [401, 403, 404, 408, 409, 423, 429])
def test_auth_and_rate_limit_errors_defer_the_batch_without_row_attempts(pgv, status):
    factory, engine = pgv
    sleeps = []
    embedder = _Down(status)
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS), sleep=sleeps.append)
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        worker.run_batch()
    assert embedder.stats.calls == 1                  # the batch call only: no per-row tries
    assert sleeps == []
    assert worker.stats()["skipped"] == 0 and worker.stats()["rejected"] == 0
    assert _pending(factory) == len(ITEMS)


def test_a_429_on_a_single_row_stops_the_rest_of_the_batch(pgv):
    """The batch fails on one text (500), then the endpoint starts rate limiting."""
    factory, engine = pgv
    _set_description(factory, 0, "BROKEN Customer churn")

    class _ThenLimited(_BrokenFor):
        def embed(self, texts):
            if self.stats.calls >= 1:
                self.stats.add(calls=1, errors=1)
                raise _StatusError(429)
            return super().embed(texts)

    embedder = _ThenLimited("BROKEN")
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS))
    with pytest.raises(RuntimeError, match="HTTP 429"):
        worker.run_batch()
    assert embedder.stats.calls == 2                  # batch call, then one row's 429
    assert worker.stats()["skipped"] == 0
    assert _pending(factory) == len(ITEMS)


def test_one_bad_row_alone_in_its_batch_is_still_skipped_when_the_endpoint_is_up(pgv):
    """The probe tells "this text fails" from "the endpoint is down"."""
    factory, engine = pgv
    _worker(factory, engine).run_until_idle()
    bad = _set_description(factory, 1, "BROKEN Revenue and income by store")
    embedder = _BrokenFor("BROKEN")
    stats = _worker(factory, engine, embedder, batch_size=len(ITEMS)).run_until_idle()
    assert stats["skipped"] == 1
    assert embedder.alone_calls == 4                  # the one-row batch call + 3 attempts
    assert _embedding_state(factory, bad.id).error == "ServerError"
    assert _pending(factory) == 0


def test_a_skipped_row_whose_text_is_unchanged_is_not_sent_again(pgv):
    """Only the link changed: updated_at moves, the embedding text doesn't (Isaac)."""
    factory, engine = pgv
    bad = _set_description(factory, 1, "BROKEN Revenue and income by store")
    embedder = _BrokenFor("BROKEN")
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS))
    worker.run_until_idle()
    calls = embedder.stats.calls
    with factory() as db:
        repo.upsert_documents(db, [bad.model_copy(update={"link": "/elsewhere"})])
    assert _pending(factory) == 1
    worker.run_until_idle()
    assert embedder.stats.calls == calls             # no endpoint call for the same text
    state = _embedding_state(factory, bad.id)
    assert state.error == "ServerError" and state.attempts == 3
    assert _pending(factory) == 0


class _NanFor(ConceptEmbedder):
    def embed(self, texts):
        out = super().embed(texts)
        return [[float("nan")] * DIM if "NAN" in t else v for t, v in zip(texts, out)]


def test_a_non_finite_vector_is_one_rows_failure_not_a_stuck_batch(pgv):
    factory, engine = pgv
    bad = _set_description(factory, 0, "NAN Customer churn")
    stats = _worker(factory, engine, _NanFor(), batch_size=len(ITEMS)).run_until_idle()
    assert stats["embedded"] == len(ITEMS) - 1 and stats["skipped"] == 1
    assert _embedding_state(factory, bad.id).error == "RuntimeError"
    assert _pending(factory) == 0


def test_stopping_mid_retry_leaves_the_row_pending(pgv):
    """After stop() the backoff no longer waits; the attempts must not burn at once (Isaac)."""
    factory, engine = pgv
    _worker(factory, engine).run_until_idle()
    row = _set_description(factory, 1, "BROKEN Revenue and income by store")
    embedder = _BrokenFor("BROKEN")
    worker = _worker(factory, engine, embedder, batch_size=len(ITEMS))
    worker._stop.set()                                  # as if shutdown began during the call
    with pytest.raises(RuntimeError, match="stopping"):
        worker.run_batch()
    assert embedder.alone_calls == 2                    # the batch call and one attempt
    state = _embedding_state(factory, row.id)
    assert state.error is None and state.attempts == 0
    assert _pending(factory) == 1


class _ResizedAfter(ConceptEmbedder):
    """After ``calls_ok`` calls the endpoint answers with another vector size (model or column changed)."""

    def __init__(self, calls_ok, **kw):
        super().__init__(**kw)
        self.calls_ok = calls_ok

    def embed(self, texts):
        if self.stats.calls >= self.calls_ok:
            self.stats.add(calls=1, texts=len(texts))
            return [[1.0] * (DIM + 1) for _ in texts]
        return super().embed(texts)


def test_a_schema_change_fails_the_cycle_without_retrying(pgv):
    factory, engine = pgv
    sleeps = []
    embedder = _ResizedAfter(calls_ok=1)
    worker = _worker(factory, engine, embedder, batch_size=2, sleep=sleeps.append)
    with pytest.raises(EmbeddingSchemaMismatch, match="stay pending"):
        worker.run_until_idle()
    assert embedder.stats.calls == 2                  # first batch ok, the second once: no loop
    assert sleeps == []                               # no in-process retry or backoff
    assert _pending(factory) == len(ITEMS) - 2        # the first batch kept, the rest pending
    with pytest.raises(EmbeddingSchemaMismatch):      # still mismatched: fails again, next run
        worker.run_batch()
    assert embedder.stats.calls == 3


# ------------------------------------------------------------- lakebase_ann

@pytest.mark.skipif(not _LAKEBASE_URL,
                    reason="SEARCH_TEST_LAKEBASE_URL not set (Lakebase Search branch)")
def test_lakebase_ann_index_and_semantic_query():
    factory, engine, teardown = _vector_env(_LAKEBASE_URL, requested="auto")
    try:
        assert engine.name == "lakebase" and engine.vector_index_method == "lakebase_ann"
        with factory() as db:
            idx = db.execute(text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"),
                             {"n": EMBEDDING_INDEXES["lakebase_ann"]}).scalar()
        assert idx and "lakebase_ann" in idx
        embedder = ConceptEmbedder()
        _worker(factory, engine, embedder).run_until_idle()
        assert _ids(_rank(factory, engine, embedder, "client attrition"))[0] == "product::1"
        with factory() as db:  # filtered query behind many closer neighbours
            repo.upsert_documents(db, [
                SearchIndexItem(id=f"product::churn{n}", type="data-product",
                    feature_id="data-products",
                                title=f"Customer Churn {n}", description="client attrition",
                                    link="/",
                                tags=[], extra_data={})
                for n in range(300)
            ])
        _worker(factory, engine, embedder, batch_size=100).run_until_idle()
        assert "team::9" in _ids(
            _rank(factory, engine, embedder, "client attrition", type_filter="team")
        )
    finally:
        teardown()


# ---------------------------------------------------- real embedding endpoint

@pytest.mark.skipif(not (_EMBED_PROFILE and _PG_URL),
                    reason="SEARCH_TEST_EMBEDDING_PROFILE / SEARCH_TEST_PG_URL not set")
def test_databricks_embedding_endpoint_finds_paraphrases(monkeypatch):
    from types import SimpleNamespace

    from databricks.sdk.core import Config

    from src.common.search_embeddings import DatabricksEmbedder

    # conftest points DATABRICKS_HOST at a placeholder host, which would override
    # the profile's (and the SDK would retry its metadata lookup for minutes).
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    cfg = Config(profile=_EMBED_PROFILE)
    settings = SimpleNamespace(
        DATABRICKS_TOKEN=None, DATABRICKS_CONFIG_PROFILE=_EMBED_PROFILE, DATABRICKS_HOST=cfg.host,
        LLM_BASE_URL=None,
    )
    endpoint = os.environ.get("SEARCH_TEST_EMBEDDING_ENDPOINT", "databricks-gte-large-en")
    embedder = DatabricksEmbedder(settings, endpoint, 1024)
    factory, teardown = _schema_env(_LAKEBASE_URL or _PG_URL)
    try:
        engine = prepare_engine(factory, "auto", embedding_dim=1024)
        if not engine.embedding_dim:
            pytest.skip("pgvector not available on this Postgres")
        with factory() as db:
            repo.upsert_documents(db, ITEMS)
        stats = EmbeddingWorker(factory, engine, embedder, batch_size=16).run_until_idle()
        assert stats["embedded"] == len(ITEMS) and stats["endpoint"]["tokens"] > 0
        with factory() as db:
            ranked = repo.vector_rank(
                db, embedder.embed(["which clients are likely to leave us"])[0],
                                      config=_config(), engine=engine, limit=3,
                                      allowed_features=ALL_FEATURES)
        assert "product::1" in _ids(ranked)
    finally:
        teardown()
