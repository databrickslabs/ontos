"""Hybrid RRF search (#1061): labeled evaluation + fusion behaviour on real Postgres.

The catalog (retail demo entities) and labeled queries live in ``tests/eval``;
embeddings are real ``databricks-gte-large-en`` vectors recorded there, so CI
measures real semantic behaviour without an endpoint.

- ``SEARCH_TEST_PG_URL`` with pgvector (CI): ``pg`` engine (Settings ranking +
  pg_trgm + HNSW).
- ``SEARCH_TEST_LAKEBASE_URL`` (opt-in): the ``lakebase`` engine (adds BM25 and
  lakebase_ann); results are printed for the record.
"""
import os

import pytest
from sqlalchemy import text

from src.common.search_config_loader import SearchConfigLoader
from src.common.search_embeddings import QueryEmbeddingCache
from src.controller.search_backend import PostgresBackend
from src.controller.search_embedding_worker import EmbeddingWorker
from src.models.search_config import SearchMode
from src.repositories import search_repository as repo
from src.repositories.search_engine import prepare_engine
from src.tests.eval import search_eval as ev
from src.tests.integration.test_search_engine_pg import _schema_env

_PG_URL = os.environ.get("SEARCH_TEST_PG_URL")
_LAKEBASE_URL = os.environ.get("SEARCH_TEST_LAKEBASE_URL")
MODES = ("lexical", "semantic", "hybrid")
# Hybrid may trade a little MRR for recall against the best single method.
MRR_TOLERANCE = 0.05
# (recall@5, MRR) per mode on this catalog with the shipped Settings. Stemming off
# must reproduce the scores from before stemming existed exactly (#1851); "on" is
# the shipped stemming (plurals + final -y, weight 0.5) switched on globally.
STEMMING_OFF = {"lexical": (0.702, 0.638), "hybrid": (0.899, 0.823)}
STEMMING_ON = {"lexical": (0.689, 0.656), "hybrid": (0.886, 0.819)}


def _load_env(url, requested):
    factory, teardown = _schema_env(url)
    with factory() as db:
        has_vector = db.execute(text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")).scalar()
    if not has_vector:
        teardown()
        pytest.skip("pgvector not available on this Postgres")
    engine = prepare_engine(factory, requested, embedding_dim=ev.DIM, bm25_enabled=True)
    if not engine.embedding_dim:
        teardown()
        pytest.skip("embedding column unavailable")
    with factory() as db:
        repo.upsert_documents(db, ev.load_items())
    embedder = ev.RecordedEmbedder()
    EmbeddingWorker(factory, engine, embedder, batch_size=64).run_until_idle()
    config = SearchConfigLoader().load(force_reload=True).model_copy(deep=True)  # the shipped Settings
    backend = PostgresBackend(factory, config_provider=lambda: config, embedder=embedder)
    backend.engine, backend._prepared = engine, True
    backend._query_vectors = QueryEmbeddingCache(embedder)
    return backend, config, teardown


@pytest.fixture(scope="module")
def pg_eval():
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set")
    backend, config, teardown = _load_env(_PG_URL, "pg")
    try:
        yield backend, config
    finally:
        teardown()


def _ranker(backend, mode):
    return lambda q: [it.id for it in backend.search_items(q, limit=20, mode=mode)]


def _report(backend, label, capsys):
    """Evaluate every mode and print the table to the test log, even without ``-s``."""
    queries, _ = ev.load_queries()
    results = {m: ev.evaluate(m, queries, _ranker(backend, m)) for m in MODES}
    with capsys.disabled():
        print(f"\n[{label}] {len(queries)} labeled queries")
        for m in MODES:
            print("  " + results[m].row())
        for miss in results["hybrid"].misses:
            print(f"  hybrid miss  {miss}")
    return results


# ------------------------------------------------------------ evaluation

def test_hybrid_beats_lexical_and_semantic(pg_eval, capsys):
    backend, _ = pg_eval
    r = _report(backend, "pg engine", capsys)
    assert r["hybrid"].recall_at_5 > r["lexical"].recall_at_5
    assert r["hybrid"].recall_at_5 > r["semantic"].recall_at_5
    assert r["hybrid"].mrr >= max(r["lexical"].mrr, r["semantic"].mrr) - MRR_TOLERANCE


def _metrics(backend, capsys, label):
    queries, _ = ev.load_queries()
    out = {m: ev.evaluate(m, queries, _ranker(backend, m)) for m in ("lexical", "hybrid")}
    with capsys.disabled():
        print(f"\n[{label}]")
        for m in out:
            print("  " + out[m].row())
    return {m: (round(r.recall_at_5, 3), round(r.mrr, 3)) for m, r in out.items()}


def test_stemming_off_and_on_evaluation(pg_eval, capsys):
    """Off (shipped): the scores from before stemming existed. On: the measured trade."""
    backend, config = pg_eval
    assert not config.uses_stemming()
    assert _metrics(backend, capsys, "stemming off (shipped)") == STEMMING_OFF
    saved = config.stemming.model_copy()
    try:
        config.stemming.enabled = True
        assert _metrics(backend, capsys, "stemming on") == STEMMING_ON
    finally:
        config.stemming = saved


def test_stemming_makes_the_plural_match_the_singular(pg_eval):
    backend, config = pg_eval

    def ids(q):
        return set(backend.match_ids(q, mode="lexical"))

    singular, off_plural = ids("customer"), ids("customers")
    assert len(off_plural) < len(singular) / 4             # the gap #1851 reported
    saved = config.stemming.model_copy()
    try:
        config.stemming.enabled = True
        assert ids("customers") == ids("customer") == singular
        assert ids("policies") == ids("policy") and ids("policy")
    finally:
        config.stemming = saved


def test_zero_overlap_paraphrases_resolve_in_hybrid(pg_eval):
    """Fusion keeps every paraphrase the embedding model resolves, and most
    resolve. Two in the set are beyond the model (rank 8 and 11 semantically)
    and are kept as honest hard cases."""
    backend, _ = pg_eval
    queries, _ = ev.load_queries()
    paraphrases = [q for q in queries if q.category == "paraphrase"]
    hybrid, semantic = _ranker(backend, "hybrid"), _ranker(backend, "semantic")
    resolved = {q.q for q in paraphrases if ev.recall_at_k(hybrid(q.q), q.expected)}
    by_model = {q.q for q in paraphrases if ev.recall_at_k(semantic(q.q), q.expected)}
    assert by_model <= resolved
    assert len(resolved) >= 0.8 * len(paraphrases)


def test_nonsense_queries_find_nothing(pg_eval):
    backend, _ = pg_eval
    _, nonsense = ev.load_queries()
    for q in nonsense:
        assert backend.search(q, mode="hybrid")["total_count"] == 0, q


# ------------------------------------------------------- fusion behaviour

def test_settings_changes_apply_on_the_next_request(pg_eval):
    backend, config = pg_eval
    target = "asset::dashboard-customer-lifetime-value-overview"
    config.hybrid.mode = SearchMode.AUTO    # the shipped default is lexical; this test exercises hybrid
    assert target in _ranker(backend, None)("client attrition")[:5]   # auto = hybrid here
    saved = config.hybrid.model_copy()
    try:
        config.hybrid.vector_weight = 0.0                             # semantic list off
        assert target not in _ranker(backend, None)("client attrition")[:5]
        config.hybrid.vector_weight = saved.vector_weight
        config.hybrid.mode = SearchMode.LEXICAL                       # keyword search only
        assert backend.resolve_mode(config) == "lexical"
        assert target not in _ranker(backend, None)("client attrition")[:5]
        config.hybrid.mode = saved.mode
        config.hybrid.min_vector_similarity = 0.99                    # floor above every match
        assert target not in _ranker(backend, None)("client attrition")[:5]
    finally:
        config.hybrid = saved
    assert target in _ranker(backend, None)("client attrition")[:5]


def test_pagination_total_count_and_facets_are_exact(pg_eval):
    backend, _ = pg_eval
    query = "customer personal data protection rules"  # broad keyword match + semantic hits
    assert backend._query_vector(query) is not None       # recorded, so the semantic list takes part
    full = backend.search(query, mode="hybrid", limit=100)
    assert full["total_count"] <= 100 or full["has_more"]
    whole = [(r["type"], r["id"]) for r in full["results"]]
    paged, offset = [], 0
    while True:
        page = backend.search(query, mode="hybrid", limit=7, offset=offset, include_facets=False)
        assert page["total_count"] == full["total_count"]
        paged += [(r["type"], r["id"]) for r in page["results"]]
        if not page["has_more"]:
            break
        offset += 7
    assert len(paged) == full["total_count"] == len(set(paged))     # no gaps, no duplicates
    assert paged[:len(whole)] == whole                                # same order as one big page
    assert sum(full["facets"]["type"].values()) == full["total_count"]


def test_semantic_hits_without_keyword_match_are_counted_once(pg_eval):
    backend, _ = pg_eval
    lexical = backend.search("client attrition", mode="lexical")
    hybrid = backend.search("client attrition", mode="hybrid", limit=100)
    lexical_ids = {r["id"] for r in backend.search("client attrition", mode="lexical", limit=100)["results"]}
    extra = [r for r in hybrid["results"] if r["id"] not in lexical_ids]
    assert extra and hybrid["total_count"] == lexical["total_count"] + len(extra)


def test_filters_and_permissions_apply_to_the_fused_list(pg_eval):
    backend, _ = pg_eval
    res = backend.search("what a shopper is worth", mode="hybrid", type_filter="asset-business-term", limit=50)
    assert res["results"] and {r["type"] for r in res["results"]} == {"asset-business-term"}
    res = backend.search("what a shopper is worth", mode="hybrid", allowed_features=["teams"], limit=50)
    assert {r["type"] for r in res["results"]} <= {"team"}


def test_list_queries_are_unchanged(pg_eval):
    backend, _ = pg_eval
    assert backend.search("*", mode="hybrid", limit=5) == backend.search("*", mode="lexical", limit=5)


# ----------------------------------------- unfiltered search (REST/MCP default)

_ALL_FEATURES = sorted({i.feature_id for i in ev.load_items()})


def _ids(result):
    return [r["id"] for r in result["results"]]  # bare entity ids


def _bare(doc_id):
    """``type::entity`` (labels, index rows) -> the bare entity id search results carry."""
    return doc_id.split("::", 1)[1] if "::" in doc_id else doc_id


def test_unfiltered_hybrid_search_still_uses_the_semantic_list(pg_eval):
    """REST and MCP search with allowed_features=None. The vector list refuses None, so
    hybrid expands it to every feature. The semantic list must still take part:
    some labeled paraphrase's expected document is found only through it (#1097)."""
    backend, _ = pg_eval
    queries, _ = ev.load_queries()
    semantic_only_hits = []
    for q in (q for q in queries if q.category == "paraphrase"):
        keyword = set(_ids(backend.search(q.q, mode="lexical", limit=100, include_facets=False)))
        unfiltered = _ids(backend.search(q.q, mode="hybrid", limit=100, include_facets=False))
        if any(_bare(e) in unfiltered and _bare(e) not in keyword for e in q.expected):
            semantic_only_hits.append(q.q)
    assert semantic_only_hits, "no paraphrase whose expected document only the semantic list finds"
    query = semantic_only_hits[0]
    unfiltered = _ids(backend.search(query, mode="hybrid", limit=100, include_facets=False))
    everything = _ids(backend.search(query, mode="hybrid", allowed_features=_ALL_FEATURES,
                                     limit=100, include_facets=False))
    assert unfiltered == everything  # None means every feature, not "no vector list"


@pytest.fixture(scope="module")
def lakebase_eval():
    if not _LAKEBASE_URL:
        pytest.skip("SEARCH_TEST_LAKEBASE_URL not set (the BM25 list is lakebase only)")
    backend, config, teardown = _load_env(_LAKEBASE_URL, "auto")
    try:
        yield backend, config
    finally:
        teardown()


def test_unfiltered_hybrid_search_still_uses_the_bm25_list(lakebase_eval):
    """Lakebase only: with the semantic list switched off, a document only BM25 finds
    must still come back for allowed_features=None (#1097)."""
    backend, config = lakebase_eval
    if not backend.engine.has_bm25:
        pytest.skip("this lakebase engine has no BM25 list")
    query = "inventory stock levels by warehouse"
    saved = config.hybrid.model_copy()
    try:
        config.hybrid.vector_weight = 0.0      # keyword + BM25 only
        config.hybrid.bm25_weight = 0.5
        with backend._session_factory() as db:
            bm25 = [_bare(i) for i, _ in repo.bm25_rank(
                db, query, config=config, engine=backend.engine,
                allowed_features=_ALL_FEATURES, limit=50)]
        keyword = set(_ids(backend.search(query, mode="lexical", limit=100, include_facets=False)))
        bm25_only = [i for i in bm25 if i not in keyword]
        assert bm25_only, "no BM25-only match for this query; pick another"
        unfiltered = set(_ids(backend.search(query, mode="hybrid", limit=100, include_facets=False)))
        assert set(bm25_only) <= unfiltered
    finally:
        config.hybrid = saved


# ------------------------------------------------------- lakebase engine

@pytest.mark.skipif(not _LAKEBASE_URL, reason="SEARCH_TEST_LAKEBASE_URL not set (Lakebase Search branch)")
def test_lakebase_engine_evaluation(capsys):
    backend, config, teardown = _load_env(_LAKEBASE_URL, "auto")
    try:
        assert backend.engine.name == "lakebase"
        # The BM25 list (off by default) fuses with exact totals and paging too.
        config.hybrid.bm25_weight = 0.5
        query = "inventory stock levels by warehouse"
        full = backend.search(query, mode="hybrid", limit=100, include_facets=False)
        paged = [r["id"] for off in range(0, full["total_count"], 9)
                 for r in backend.search(query, mode="hybrid", limit=9, offset=off, include_facets=False)["results"]]
        assert len(paged) == len(set(paged)) == full["total_count"]
        config.hybrid.bm25_weight = 0.0
        r = _report(backend, "lakebase engine (lakebase_ann; BM25 at its default weight)", capsys)
        assert r["hybrid"].recall_at_5 > r["lexical"].recall_at_5
        assert r["hybrid"].recall_at_5 > r["semantic"].recall_at_5
    finally:
        teardown()


def test_a_failing_semantic_list_degrades_to_keyword_results(pg_eval):
    """A SQL error in the semantic list (here a query vector of the wrong size)
    must not fail the search: it answers from the keyword lists."""
    backend, config = pg_eval
    with backend._session_factory() as db:
        res = repo.hybrid_search(db, "inventory levels", query_vector=[0.1, 0.2, 0.3], config=config,
                                 engine=backend.engine)
        lexical = repo.search(db, "inventory levels", config=config, engine=backend.engine)
    assert res["total_count"] == lexical["total_count"] > 0
    assert [r["id"] for r in res["results"]] == [r["id"] for r in lexical["results"]]


def test_a_failing_semantic_list_in_semantic_mode_falls_back_to_keyword_results(pg_eval):
    """Semantic-only mode has no keyword list to fuse with. A SQL error in the
    semantic list must answer like an embedding failure does (keyword search),
    not as a successful empty result (#1097 review)."""
    backend, config = pg_eval
    bad = [0.1, 0.2, 0.3]  # wrong size: the vector SQL fails
    q = "inventory levels"
    with backend._session_factory() as db:
        res = repo.hybrid_search(db, q, query_vector=bad, mode="semantic", config=config,
                                 engine=backend.engine)
        lexical = repo.search(db, q, config=config, engine=backend.engine)
        items = repo.hybrid_search_items(db, q, query_vector=bad, mode="semantic", config=config,
                                         engine=backend.engine)
        lexical_items = repo.search_index_items(db, q, config=config, engine=backend.engine)
        ids = repo.match_ids(db, q, query_vector=bad, mode="semantic", config=config,
                             engine=backend.engine)
        lexical_ids = repo.match_ids(db, q, config=config, engine=backend.engine)
    assert res["total_count"] == lexical["total_count"] > 0
    assert [r["id"] for r in res["results"]] == [r["id"] for r in lexical["results"]]
    assert [i.id for i in items] == [i.id for i in lexical_items] != []
    assert sorted(ids) == sorted(lexical_ids) != []


def test_a_semantic_query_with_no_hits_stays_empty(pg_eval):
    """A semantic list that ran and found nothing above the similarity floor is
    a real answer, not a failure: no keyword fallback."""
    backend, config = pg_eval
    saved = config.hybrid.min_vector_similarity
    config.hybrid.min_vector_similarity = 1.01  # nothing can reach it
    try:
        vec = [ev.DIM ** -0.5] * ev.DIM  # a valid unit vector
        with backend._session_factory() as db:
            res = repo.hybrid_search(db, "inventory levels", query_vector=vec, mode="semantic",
                                     config=config, engine=backend.engine)
            items = repo.hybrid_search_items(db, "inventory levels", query_vector=vec, mode="semantic",
                                             config=config, engine=backend.engine)
        assert res["total_count"] == 0 and res["results"] == []
        assert items == []
    finally:
        config.hybrid.min_vector_similarity = saved


def test_typo_fallback_paging_is_exact_too(pg_eval):
    backend, _ = pg_eval
    query = "demmand forcast"  # no keyword match: trigram list + semantic list
    titles = " ".join(f"{i.title} {i.description}" for i in ev.load_items()).lower()
    assert not any(t in titles for t in query.split())   # really only the fallback matches
    full = backend.search(query, mode="hybrid", limit=100)
    assert full["total_count"] > 0
    paged = [r["id"] for off in range(0, full["total_count"], 3)
             for r in backend.search(query, mode="hybrid", limit=3, offset=off, include_facets=False)["results"]]
    assert len(paged) == len(set(paged)) == full["total_count"]
    assert sum(full["facets"]["type"].values()) == full["total_count"]


def test_tag_queries_are_not_embedded(pg_eval):
    backend, _ = pg_eval
    calls = backend._embedder.stats.calls
    backend.search_items("tag:pii", mode="hybrid")
    assert backend._embedder.stats.calls == calls


def test_type_filter_applies_before_the_limit(pg_eval):
    """A types filter returns a full page of that type, not what is left of the
    fused top ``limit`` after the other types are dropped (#1097 review)."""
    backend, _ = pg_eval
    query, kind = "what a shopper is worth", "asset-business-term"
    everything = backend.search_items(query, limit=200, types=[kind], mode="hybrid")
    assert len(everything) >= 2
    page = backend.search_items(query, limit=2, types=[kind], mode="hybrid")
    assert [i.id for i in page] == [i.id for i in everything[:2]]
    assert {i.type for i in page} == {kind}


def test_visibility_matches_include_semantic_hits(pg_eval):
    """The allow-list for hybrid tool search keeps semantic-only matches (#1097 review)."""
    backend, _ = pg_eval
    query = "anticipating how much shoppers will buy"  # zero keyword overlap, semantic hits only
    lexical = set(backend.match_ids(query, mode="lexical"))
    hybrid = set(backend.match_ids(query, mode="hybrid"))
    assert lexical <= hybrid
    assert hybrid - lexical, "expected at least one semantic-only match"


def test_the_tools_visibility_match_embeds_off_the_event_loop(pg_eval, monkeypatch):
    """#1097 review: the visibility stage of the search tools embeds the query
    through the real PostgresBackend on a worker thread, and opens the backend's
    own sessions there, not on the event loop."""
    import asyncio
    import threading
    from types import SimpleNamespace

    from src.tools import visibility as vis

    backend, _ = pg_eval
    query = "anticipating how much shoppers will buy"
    embed_threads, session_threads = [], []

    class _Recording:
        def __init__(self, inner):
            self._inner = inner

        def embed(self, texts):
            embed_threads.append(threading.get_ident())
            return self._inner.embed(texts)

    factory = backend._session_factory

    def _session():
        session_threads.append(threading.get_ident())
        return factory()

    # A cold cache, so the query is really embedded
    monkeypatch.setattr(backend, "_query_vectors", QueryEmbeddingCache(_Recording(backend._embedder)))
    monkeypatch.setattr(backend, "_session_factory", _session)
    candidates = [SimpleNamespace(id=d.id.split("::", 1)[1]) for d in ev.load_items()
                  if d.type == "data-product"]
    plan = {"data-product": ("product::", candidates,
                             {f"product::{r.id}" for r in candidates})}
    monkeypatch.setattr(vis, "_visibility_plan", lambda *a, **k: plan)
    monkeypatch.setattr(vis, "_newest_per_family", lambda rows: rows)
    config = backend._config()
    monkeypatch.setattr(config.hybrid, "mode", SearchMode.HYBRID)
    ctx = SimpleNamespace(search_manager=SimpleNamespace(match_ids=backend.match_ids))

    async def _run():
        return threading.get_ident(), await vis.allowed_ids_by_type(
            ctx, "data-product", visibility="readable", query=query)

    loop_thread, allowed = asyncio.run(_run())

    assert allowed["data-product"], "the hybrid match found nothing"
    assert embed_threads and loop_thread not in embed_threads
    assert session_threads and loop_thread not in session_threads
