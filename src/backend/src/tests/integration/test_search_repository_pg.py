"""Local-Postgres integration test for the DB-backed search repository.

The main unit suite runs on in-memory SQLite, which cannot execute Postgres
full-text search (`to_tsvector`, `websearch_to_tsquery`, `ts_rank_cd`, GIN,
generated columns). This module exercises the real SQL against a Postgres
database and **auto-skips** when none is reachable, so it is safe in CI.

To run it, point it at a throwaway Postgres (e.g. a Lakebase branch or a local
container) via ``SEARCH_TEST_PG_URL``::

    SEARCH_TEST_PG_URL=postgresql+psycopg2://user:pw@localhost:5432/postgres \
        hatch -e dev run pytest src/tests/integration/test_search_repository_pg.py
"""
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.tests.integration.search_pg_support import preinstall_search_extensions
from src.common.search_interfaces import SearchIndexItem
from src.db_models.search_documents import SearchDocumentDb
from src.repositories import search_repository as repo

_PG_URL = os.environ.get("SEARCH_TEST_PG_URL")


def _check_pg_or_skip():
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set — Postgres FTS integration test skipped")
    try:
        eng = create_engine(_PG_URL, future=True)
        with eng.connect() as c:
            c.execute(text("SELECT 1"))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f"Postgres not reachable at SEARCH_TEST_PG_URL: {e}")


@pytest.fixture()
def pg_session():
    """A session against a freshly created search_documents table in a throwaway schema.

    The schema is set via libpq ``search_path`` on every connection (not
    schema_translate_map) so that the model's raw ``after_create`` DDL (the
    Postgres ``tsvector`` column + GIN index) lands in the temp schema too. The
    schema is dropped on teardown, so nothing outside it is touched.
    """
    _check_pg_or_skip()
    schema = f"search_it_{uuid.uuid4().hex[:8]}"
    admin = create_engine(_PG_URL, future=True)
    with admin.begin() as conn:
        preinstall_search_extensions(conn)
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    # Every connection from this engine uses the temp schema as its search_path.
    engine = create_engine(_PG_URL, future=True, connect_args={"options": f"-csearch_path={schema}"})
    SearchDocumentDb.__table__.create(bind=engine)  # CREATE TABLE + after_create DDL run in the schema
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _item(id_, type_, feature_id, title, description="", tags=None, extra=None):
    return SearchIndexItem(
        id=id_, type=type_, feature_id=feature_id, title=title,
        description=description, link=f"/{type_}/{id_}", tags=tags or [], extra_data=extra or {},
    )


@pytest.fixture()
def seeded(pg_session):
    repo.upsert_documents(pg_session, [
        _item("product::1", "data-product", "data-products", "Customer Churn",
              "Predicts customer churn risk", tags=["ml"],
              extra={"status": "active", "domain": "Customer", "domains": ["Customer", "Sales"], "version": "1.2.0"}),
        _item("product::2", "data-product", "data-products", "Sales Transactions",
              "Daily sales facts", tags=["finance"], extra={"status": "draft", "domain": "Sales", "domains": ["Sales"]}),
        _item("contract::3", "data-contract", "data-contracts", "Orders Contract",
              "Contract for order events", tags=["orders"], extra={"status": "active", "domain": "Sales"}),
    ])
    pg_session.flush()
    return pg_session


def test_fulltext_multiword_query(seeded):
    out = repo.search(seeded, "customer churn")
    assert out["total_count"] >= 1
    assert out["results"][0]["title"] == "Customer Churn"
    assert out["results"][0]["version"] == "1.2.0"  # surfaced from extra_data


def test_type_filter_and_pagination(seeded):
    out = repo.search(seeded, "*", type_filter="data-product", limit=1, offset=0)
    assert out["total_count"] == 2
    assert out["returned"] == 1
    assert out["has_more"] is True
    assert all(r["type"] == "data-product" for r in out["results"])


def test_domains_filter_matches_any_assigned(seeded):
    out = repo.search(seeded, "*", filters={"domains": "sales"})
    ids = sorted(r["id"] for r in out["results"])
    assert ids == ["1", "2"]  # both products carry an assigned 'Sales' domain


def test_status_filter_exact(seeded):
    out = repo.search(seeded, "*", filters={"status": "active"})
    assert out["total_count"] == 2  # product::1 + contract::3


def test_permission_filter_by_feature(seeded):
    # Result rows omit feature_id on purpose (it duplicates type; see
    # _row_to_result and search_scoring._to_result), so the feature filter is
    # checked through each row's type.
    out = repo.search(seeded, "*", allowed_features=["data-products"])
    assert out["total_count"] == 2
    assert all(r["type"] == "data-product" for r in out["results"])
    out = repo.search(seeded, "*", allowed_features=["data-contracts"])
    assert out["total_count"] == 1
    assert all(r["type"] == "data-contract" for r in out["results"])


def test_search_never_uses_the_bm25_path(seeded, monkeypatch):
    """BM25 is a hybrid-fusion input only (#1061): keyword search doesn't call it, so
    with SEARCH_BM25_ENABLED off the results are the same with or without it."""
    from unittest.mock import MagicMock

    before = repo.search(seeded, "customer churn")
    blocked = MagicMock(side_effect=AssertionError("BM25 path must not run"))
    monkeypatch.setattr(repo, "bm25_rank", blocked)
    after = repo.search(seeded, "customer churn")
    assert blocked.call_count == 0
    assert after["results"] == before["results"]
    assert after["total_count"] == before["total_count"]


def test_facets(seeded):
    out = repo.search(seeded, "*")
    assert out["facets"]["type"]["data-product"] == 2
    assert out["facets"]["status"]["active"] == 2


def test_search_index_items_reconstructs_full_item(seeded):
    from src.common.search_interfaces import SearchIndexItem
    items = repo.search_index_items(seeded, "customer churn")
    assert items and isinstance(items[0], SearchIndexItem)
    top = items[0]
    assert top.id == "product::1"          # full id preserved (not the bare entity id)
    assert top.type == "data-product"
    assert top.feature_id == "data-products"
    assert top.extra_data.get("version") == "1.2.0"   # full extra_data round-trips


def test_search_index_items_permission_filter(seeded):
    # REST search needs a real term (like the in-memory SearchManager, "*" lists nothing).
    items = repo.search_index_items(seeded, "contract", allowed_features=["data-contracts"])
    assert [i.id for i in items] == ["contract::3"]
    assert repo.search_index_items(seeded, "*", allowed_features=["data-contracts"]) == []


def test_replace_all_rebuild_removes_stale(seeded):
    # Rebuild with a single item — stale rows must be gone.
    from src.common.search_interfaces import SearchIndexItem
    repo.replace_all(seeded, [
        SearchIndexItem(id="product::99", type="data-product", feature_id="data-products",
                        title="Fresh Only", description="", link="/data-products/99", tags=[], extra_data={}),
    ])
    seeded.flush()
    out = repo.search(seeded, "*")
    assert out["total_count"] == 1
    assert out["results"][0]["id"] == "99"


def test_allowed_ids_apply_before_pagination_and_facets(seeded):
    """Only the listed ids of a restricted type are kept, in pages, counts and facets."""
    out = repo.search(seeded, "*", type_filter="data-product", limit=1,
                      allowed_ids_by_type={"data-product": ["product::1"]})
    assert out["total_count"] == 1
    assert out["has_more"] is False
    assert [r["id"] for r in out["results"]] == ["1"]
    assert out["facets"]["status"] == {"active": 1}

    # Other types are not restricted; an empty list hides the whole type.
    everything = repo.search(seeded, "*", allowed_ids_by_type={
        "data-product": ["product::1", "product::unknown"], "data-contract": []})
    assert everything["total_count"] == 1
    assert everything["facets"]["type"] == {"data-product": 1}


def test_a_type_prefix_key_restricts_every_type_with_the_prefix(pg_session):
    """``asset-*`` covers ``asset-table`` and ``asset-view``, not other types (#1637)."""
    repo.upsert_documents(pg_session, [
        _item("asset::1", "asset-table", "assets", "Orders table"),
        _item("asset::2", "asset-view", "assets", "Orders view"),
        _item("product::1", "data-product", "data-products", "Orders product"),
    ])
    pg_session.flush()

    out = repo.search(pg_session, "*", allowed_ids_by_type={"asset-*": ["asset::2"]})
    assert sorted(r["id"] for r in out["results"]) == ["1", "2"]
    assert out["facets"]["type"] == {"asset-view": 1, "data-product": 1}
    assert repo.match_ids(pg_session, "orders", allowed_ids_by_type={"asset-*": []}) == [
        "product::1"]


def test_match_ids_uses_the_search_where(seeded):
    assert sorted(repo.match_ids(seeded, "*", type_filter="data-product")) == [
        "product::1", "product::2"]
    assert repo.match_ids(seeded, "churn") == ["product::1"]
    assert repo.match_ids(seeded, "*", allowed_ids_by_type={"data-product": ["product::2"]},
                          filters={"status": "draft"}) == ["product::2"]


def test_allowed_ids_never_return_for_a_scored_query(seeded):
    """An id outside the allow-list never comes back, even when it matches the
    query best; the scoring CTE sees only the listed documents."""
    # "sales" matches product::2 (title) and contract::3 (domain); product::2 is
    # not allowed, so only the unrestricted contract may come back.
    out = repo.search(seeded, "sales", allowed_ids_by_type={"data-product": ["product::1"]})
    assert "2" not in [r["id"] for r in out["results"]]
    assert [r["id"] for r in out["results"]] == ["3"]
    assert out["total_count"] == 1

    ids = repo.match_ids(seeded, "sales", allowed_ids_by_type={"data-product": ["product::1"]})
    assert ids == ["contract::3"]
    assert "product::2" not in ids
def test_search_index_items_types_filter_applies_before_limit(pg_session):
    """250 better-ranked glossary terms must not crowd the product out of the limit."""
    repo.upsert_documents(pg_session, [
        _item(f"term::{i}", "glossary-term", "glossary", "customer customer", "customer")
        for i in range(250)
    ] + [
        _item("product::p1", "data-product", "data-products", "Shoppers 360", "about customer"),
    ])
    pg_session.flush()
    plain = repo.search_index_items(pg_session, "customer", limit=200)
    assert "product::p1" not in [i.id for i in plain]
    typed = repo.search_index_items(pg_session, "customer", limit=200, types=["data-product"])
    assert [i.id for i in typed] == ["product::p1"]
    tagged = repo.search_index_items(pg_session, "tag:x", types=["data-product"])
    assert tagged == []
    assert set(repo.indexed_types(pg_session)) == {"glossary-term", "data-product"}


def test_search_scores_once_per_request(seeded):
    """The scored match set is materialized once; the page, count and every facet
    query read it. Counting scoring statements pins the single-scoring contract."""
    from sqlalchemy import event

    statements = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = seeded.get_bind()
    event.listen(engine, "before_cursor_execute", _record)
    try:
        out = repo.search(seeded, "customer")
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    assert out["results"]
    assert out["facets"].get("type")
    scoring = [s for s in statements if "WITH b0 AS" in s]
    assert len(scoring) == 1, scoring
    assert sum("search_matches_" in s for s in statements) >= 2


def test_match_ids_keeps_bm25_hits_when_hybrid_has_no_vector(seeded, monkeypatch):
    """#1097 Isaac review: with the embedder off (or failing) hybrid still fuses
    the keyword and BM25 lists. The visibility stage's match_ids must keep the
    BM25-only hits too, or the final search loses them."""
    from types import SimpleNamespace

    from src.models.search_config import HybridConfig, SearchConfig

    config = SearchConfig(hybrid=HybridConfig(bm25_weight=1.0))
    engine = SimpleNamespace(has_bm25=True, has_trgm=False, name="test", installed=set(),
                             reason=None)
    # "churn" matches product::1 by keyword; BM25 also ranks product::2
    monkeypatch.setattr(repo, "bm25_rank", lambda *a, **k: [("product::2", 1.0)])

    found = repo.hybrid_search(seeded, "churn", query_vector=None, mode="hybrid",
                               config=config, engine=engine, limit=50)
    ids = repo.match_ids(seeded, "churn", query_vector=None, mode="hybrid",
                         config=config, engine=engine)

    assert {r["id"] for r in found["results"]} == {"1", "2"}  # result rows carry bare ids
    assert sorted(ids) == ["product::1", "product::2"]
    # lexical stays the keyword matches alone
    assert repo.match_ids(seeded, "churn", config=config, engine=engine) == ["product::1"]
