"""BM25 ranked list on the lakebase engine (#1059).

- ``SEARCH_TEST_PG_URL`` (local Postgres / CI): per-field tsvector columns exist,
  and the pg engine has no BM25 list.
- ``SEARCH_TEST_LAKEBASE_URL`` (a Lakebase branch with Lakebase Search enabled;
  manual / nightly): engine detection + BM25 indexes, ranking, Settings boosts,
  filters, unchanged keyword results, and the stale-statistics refresh.

Each connection pins ``search_path`` to a throwaway schema like the app, so the
extension objects (installed in ``public``) are only reachable schema-qualified.
"""
import copy
import os

import pytest
from sqlalchemy import text

from src.common.search_config_loader import SearchConfigLoader
from src.common.search_interfaces import SearchIndexItem
from src.controller.search_backend import PostgresBackend
from src.repositories import search_repository as repo
from src.repositories.search_engine import BM25_INDEXES, prepare_engine, refresh_bm25_statistics
from src.tests.integration.test_search_engine_pg import _schema_env
from src.tests.integration.test_search_settings_parity_pg import _YAML, ITEMS

_PG_URL = os.environ.get("SEARCH_TEST_PG_URL")
_LAKEBASE_URL = os.environ.get("SEARCH_TEST_LAKEBASE_URL")

needs_lakebase = pytest.mark.skipif(
    not _LAKEBASE_URL, reason="SEARCH_TEST_LAKEBASE_URL not set (Lakebase Search branch)"
)


def _config():
    return SearchConfigLoader(config_path=_YAML).load(force_reload=True)


# Every feature the seeds use: BM25 calls must name what the caller may see (#1094 review).
ALL_FEATURES = [
    "assets", "compliance", "data-contracts", "data-products", "glossary", "projects",
    "semantic-models", "teams",
]


@pytest.fixture()
def pg():
    if not _PG_URL:
        pytest.skip("SEARCH_TEST_PG_URL not set")
    factory, teardown = _schema_env(_PG_URL)
    try:
        yield factory
    finally:
        teardown()


@pytest.fixture()
def lakebase():
    factory, teardown = _schema_env(_LAKEBASE_URL)
    try:
        engine = prepare_engine(factory, "auto", bm25_enabled=True)
        with factory() as db:
            repo.upsert_documents(db, ITEMS)
        refresh_bm25_statistics(factory, engine)  # indexes were built on an empty table
        yield factory, engine
    finally:
        teardown()


def _index_lock_key(factory):
    """Bind parameters of the index lock for ``factory``'s schema: the lock is the pair
    (SEARCH_INDEX_LOCK_KEY, hashtext(schema)), and a holder connection made from the
    plain URL works in another schema (public)."""
    from src.repositories import search_engine as se

    with factory() as db:
        schema = db.execute(text("SELECT current_schema()")).scalar()
    return {"k": se.SEARCH_INDEX_LOCK_KEY, "s": schema}


def _ids(ranked):
    return [i for i, _ in ranked]


# ------------------------------------------------------------- pg engine (CI)

def test_field_tsv_columns_exist_and_pg_has_no_bm25_list(pg):
    with pg() as db:
        cols = {r[0] for r in db.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'search_documents' AND table_schema = current_schema()"
        ))}
        repo.upsert_documents(db, ITEMS)
        tsv = db.execute(
            text("SELECT title_tsv::text FROM search_documents WHERE id = 'product::1'")
        ).scalar()
    assert {"title_tsv", "description_tsv", "aux_tsv"} <= cols
    assert "churn" in tsv and "custom" in tsv  # english stems
    engine = prepare_engine(pg, "auto", bm25_enabled=True)
    assert engine.name == "pg" and not engine.has_bm25
    with pg() as db:
        assert repo.bm25_rank(
            db, "customer churn", config=_config(), engine=engine, allowed_features=ALL_FEATURES,
        ) == []


# ------------------------------------------------------- lakebase engine

@needs_lakebase
def test_lakebase_engine_builds_one_bm25_index_per_field(lakebase):
    factory, engine = lakebase
    assert engine.name == "lakebase" and engine.has_bm25
    with factory() as db:
        defs = {r[0]: r[1] for r in db.execute(text(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema()"
        ))}
    for col, name in BM25_INDEXES.items():
        assert name in defs and "lakebase_bm25" in defs[name] and col in defs[name]


@needs_lakebase
def test_bm25_ranks_by_relevance_with_stemming(lakebase):
    factory, engine = lakebase
    with factory() as db:
        churn = repo.bm25_rank(
            db, "customer churn", config=_config(), engine=engine, allowed_features=ALL_FEATURES,
        )
        stemmed = repo.bm25_rank(
            db, "churning customers", config=_config(), engine=engine,
            allowed_features=ALL_FEATURES,
        )
        prefix = repo.bm25_rank(
            db, "cust", config=_config(), engine=engine, allowed_features=ALL_FEATURES,
        )
    assert churn[0][0] == "product::1"                 # both terms in the title
    assert all(s > 0 for _, s in churn)
    assert _ids(stemmed)[:2] == _ids(churn)[:2]        # stems match
    assert prefix == []  # whole words only (keyword search keeps prefixes)


@needs_lakebase
def test_settings_boosts_change_the_bm25_order(lakebase):
    factory, engine = lakebase
    base = _config()
    desc_heavy = copy.deepcopy(base)
    desc_heavy.defaults.fields.title.boost = 0.1
    desc_heavy.defaults.fields.description.boost = 10.0
    for at in desc_heavy.asset_types.values():
        if "title" in at.fields:
            at.fields["title"].boost = 0.1
        if "description" in at.fields:
            at.fields["description"].boost = 10.0
    with factory() as db:
        by_title = repo.bm25_rank(
            db, "customer", config=base, engine=engine, allowed_features=ALL_FEATURES,
        )
        by_desc = repo.bm25_rank(
            db, "customer", config=desc_heavy, engine=engine, allowed_features=ALL_FEATURES,
        )
    # "Orders Contract" mentions customer only in its description.
    assert _ids(by_desc).index("contract::4") < _ids(by_title).index("contract::4")


@needs_lakebase
def test_bm25_applies_filters_permissions_and_disabled_types(lakebase):
    factory, engine = lakebase
    config = _config()
    with factory() as db:
        products = repo.bm25_rank(
            db, "customer", config=config, engine=engine, allowed_features=ALL_FEATURES,
            type_filter="data-product",
        )
        allowed = repo.bm25_rank(
            db, "customer", config=config, engine=engine, allowed_features=["data-contracts"],
        )
        config.asset_types["data-contract"].enabled = False
        no_contracts = repo.bm25_rank(
            db, "customer", config=config, engine=engine, allowed_features=ALL_FEATURES,
        )
    assert products and all(i.startswith("product::") for i in _ids(products))
    assert allowed and all(i.startswith("contract::") for i in _ids(allowed))
    assert not any(i.startswith("contract::") for i in _ids(no_contracts))


@needs_lakebase
def test_keyword_results_are_unchanged_on_the_lakebase_engine(lakebase):
    """BM25 is only an extra signal until hybrid fusion (#1061)."""
    factory, engine = lakebase
    with factory() as db:
        for q in ("customer", "customer churn", "cust", "orders contract"):
            assert repo.search(db, q, config=_config(), engine=engine) == repo.search(
                db, q, config=_config(),
            )


@needs_lakebase
def test_bm25_statistics_are_stale_until_refreshed(lakebase):
    """BM25 corpus statistics are fixed at index build time: bulk-inserting more
    documents with the same term leaves existing scores unchanged until the
    indexes are rebuilt, after which the term's IDF (and the score) drops."""
    factory, engine = lakebase

    def score_of(doc_id):
        with factory() as db:
            return dict(repo.bm25_rank(
                db, "churn", config=_config(), engine=engine,
                allowed_features=ALL_FEATURES, limit=1000,
            ))[doc_id]

    before = score_of("product::1")
    filler = [
        SearchIndexItem(id=f"product::bulk{n}", type="data-product", feature_id="data-products",
                        title=f"Churn report {n}", description="churn churn", link="/",
                        tags=[], extra_data={})
        for n in range(300)
    ]
    with factory() as db:
        repo.upsert_documents(db, filler)
    stale = score_of("product::1")
    timings = refresh_bm25_statistics(factory, engine)
    fresh = score_of("product::1")

    assert stale == pytest.approx(before, rel=1e-6)
    assert fresh < before
    assert set(timings) == set(BM25_INDEXES.values())
    assert all(t is not None for t in timings.values())


@needs_lakebase
def test_reconcile_refreshes_bm25_statistics(lakebase):
    factory, engine = lakebase
    backend = PostgresBackend(factory, config_provider=_config, bm25_enabled=True)
    backend.engine = engine
    extra = SearchIndexItem(id="product::new", type="data-product", feature_id="data-products",
                            title="Customer Churn Forecast", description="", link="/",
                            tags=[], extra_data={})
    stats = backend.reconcile(
        [("All", lambda: ITEMS + [extra])], is_indexable=lambda it: bool(it.feature_id),
    )
    assert stats["status"] == "done" and stats["inserted"] == 1
    assert set(stats["bm25_refresh"]) == set(BM25_INDEXES.values())
    assert backend.bm25_rank("customer churn", allowed_features=ALL_FEATURES)[0][0] in (
        "product::1", "product::new",
    )


# ------------------------------------------- review fixes (pg engine, CI)

def test_upsert_counts_only_new_rows(pg):
    with pg() as db:
        assert repo.upsert_documents(db, ITEMS[:3], count_inserted=True) == 3
        # 3 updates + 2 inserts
        assert repo.upsert_documents(db, ITEMS[:5], count_inserted=True) == 2
        # default: rows written
        assert repo.upsert_documents(db, ITEMS[:5]) == 5


def test_reconcile_reports_inserts_so_restarts_skip_the_bm25_rebuild(pg):
    # The refresh runs only with SEARCH_BM25_ENABLED (#1094); this test turns it on.
    backend = PostgresBackend(pg, config_provider=_config, bm25_enabled=True)
    first = backend.reconcile([("All", lambda: ITEMS)], is_indexable=lambda it: True)
    second = backend.reconcile([("All", lambda: ITEMS)], is_indexable=lambda it: True)
    assert first["inserted"] == len(ITEMS) and "bm25_refresh" in first
    assert second["inserted"] == 0 and second["removed"] == 0 and "bm25_refresh" not in second


def test_concurrent_index_build_heals_a_failed_previous_build(pg):
    from src.repositories.search_engine import _create_index_concurrently, _drop_invalid_indexes

    name = "ix_search_documents_probe"
    ddl = f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON search_documents (type)"
    with pg() as db:
        db.execute(text(f"CREATE INDEX {name} ON search_documents (type)"))
        db.execute(text(f"CREATE INDEX {name}_ccnew ON search_documents (type)"))
        try:  # simulate interrupted CONCURRENTLY builds (needs superuser, as in CI / local)
            db.execute(text(
                "UPDATE pg_index SET indisvalid = false WHERE indexrelid IN "
                f"('{name}'::regclass, '{name}_ccnew'::regclass)"
            ))
        except Exception:
            pytest.skip("needs superuser to mark an index invalid")

    def valid(n):
        with pg() as db:
            return db.execute(text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n"), {"n": n}).scalar()

    assert _drop_invalid_indexes(pg, f"{name}_ccnew") == [f"{name}_ccnew"]
    assert valid(f"{name}_ccnew") is None
    _create_index_concurrently(pg, name, ddl)   # IF NOT EXISTS alone would skip the invalid one
    assert valid(name) is True


# --------------------------------------- review fixes (lakebase engine)

@needs_lakebase
def test_stopword_only_query_returns_nothing(lakebase):
    factory, engine = lakebase
    with factory() as db:
        assert repo.bm25_rank(
            db, "the and or", config=_config(), engine=engine, allowed_features=ALL_FEATURES,
        ) == []


@needs_lakebase
def test_zero_boost_types_dont_take_top_k_slots(lakebase):
    factory, engine = lakebase
    config = _config()
    config.asset_types["data-product"].fields["title"] = copy.deepcopy(config.defaults.fields.title)
    config.asset_types["data-product"].fields["title"].boost = 0.0
    config.asset_types["data-product"].fields["description"] = copy.deepcopy(
        config.defaults.fields.description
    )
    config.asset_types["data-product"].fields["description"].boost = 0.0
    config.asset_types["data-product"].inherit_defaults = False
    with factory() as db:
        ranked = repo.bm25_rank(
            db, "customer", config=config, engine=engine, allowed_features=ALL_FEATURES, limit=1,
        )
    assert ranked and not ranked[0][0].startswith("product::")


@needs_lakebase
def test_repeated_calls_keep_search_path_stable(lakebase):
    factory, engine = lakebase
    with factory() as db:
        repo.bm25_rank(
            db, "customer", config=_config(), engine=engine, allowed_features=ALL_FEATURES,
        )
        first = db.execute(text("SHOW search_path")).scalar()
        repo.bm25_rank(db, "churn", config=_config(), engine=engine, allowed_features=ALL_FEATURES)
        assert db.execute(text("SHOW search_path")).scalar() == first
        assert first.count("public") == 1


@needs_lakebase
def test_aux_field_counts_where_tags_are_not_indexed(lakebase):
    """Domain/owner text in aux_tsv still scores for a type that doesn't index tags."""
    factory, engine = lakebase
    config = _config()
    config.asset_types["data-contract"].fields["tags"] = copy.deepcopy(config.defaults.fields.tags)
    config.asset_types["data-contract"].fields["tags"].indexed = False
    with factory() as db:
        # contract::4's owner
        ranked = repo.bm25_rank(
            db, "order platform", config=config, engine=engine, allowed_features=ALL_FEATURES,
        )
    assert "contract::4" in [i for i, _ in ranked]


@needs_lakebase
def test_restart_without_corpus_changes_skips_the_bm25_rebuild(lakebase):
    factory, engine = lakebase
    backend = PostgresBackend(factory, config_provider=_config, bm25_enabled=True)
    backend.engine = engine
    stats = backend.reconcile([("All", lambda: ITEMS)], is_indexable=lambda it: bool(it.feature_id))
    assert stats["inserted"] == 0 and "bm25_refresh" not in stats


def test_field_tsv_columns_are_plain_nullable_not_generated(pg):
    """The per-field columns are written by the upsert, not generated: a generated
    column would make ADD COLUMN rewrite the table (n2_search_field_tsv)."""
    with pg() as db:
        rows = db.execute(text(
            "SELECT column_name, is_nullable, column_default, is_generated "
            "FROM information_schema.columns WHERE table_name = 'search_documents' "
            "AND table_schema = current_schema() AND column_name IN "
            "('title_tsv', 'description_tsv', 'aux_tsv') ORDER BY column_name"
        )).all()
    assert [r[0] for r in rows] == ["aux_tsv", "description_tsv", "title_tsv"]
    for _name, nullable, default, generated in rows:
        assert nullable == "YES" and default is None and generated == "NEVER"


def test_backfill_fills_rows_written_before_the_columns_existed(pg):
    """Rows with NULL tsvectors (the state after ADD COLUMN) are filled in batches,
    to the same values the upsert writes; a second run finds nothing to do."""
    with pg() as db:
        repo.upsert_documents(db, ITEMS)
        expected = {r[0]: r[1] for r in db.execute(text(
            "SELECT id, title_tsv::text FROM search_documents"))}
        db.execute(text("UPDATE search_documents SET title_tsv = NULL, "
                        "description_tsv = NULL, aux_tsv = NULL"))
        assert db.execute(text(
            "SELECT count(*) FROM search_documents WHERE title_tsv IS NULL")).scalar() == len(ITEMS)
    total, calls = 0, 0
    while True:
        with pg() as db:
            n = repo.backfill_field_tsv(db, batch_size=2)  # several batches, one tx each
        calls += 1
        total += n
        if n < 2:
            break
    assert total == len(ITEMS) and calls > 1
    with pg() as db:
        got = {r[0]: r[1] for r in db.execute(text(
            "SELECT id, title_tsv::text FROM search_documents"))}
        assert got == expected
        assert repo.backfill_field_tsv(db, batch_size=2) == 0


def test_reconcile_runs_the_backfill(pg):
    """The reconcile fills NULL tsvectors under its lock, and reports the count."""
    with pg() as db:
        repo.upsert_documents(db, ITEMS)
        db.execute(text("UPDATE search_documents SET aux_tsv = NULL"))
    backend = PostgresBackend(pg, config_provider=_config)
    stats = backend.reconcile([], is_indexable=lambda it: True, batch_size=500)
    assert stats["backfilled"] == len(ITEMS)
    with pg() as db:
        assert db.execute(text(
            "SELECT count(*) FROM search_documents WHERE aux_tsv IS NULL")).scalar() == 0


def test_index_ddl_waits_for_the_cross_replica_lock(pg, monkeypatch):
    """A replica's invalid-index cleanup runs under the cross-replica index lock, so it
    can't drop another replica's CONCURRENTLY build (#1094 review, finding 6).

    The holder keeps its own connection (NullPool). A session that commits returns its
    connection to the pool, and the next checkout would reuse the same backend, where
    the advisory lock is re-entrant, so the holder must not share the pool."""
    import os
    import threading
    import time

    from sqlalchemy import create_engine

    from src.repositories import search_engine as se
    from sqlalchemy.pool import NullPool

    url = os.environ["SEARCH_TEST_PG_URL"]
    dropped = []
    monkeypatch.setattr(se, "_drop_invalid_indexes", lambda factory, prefix: dropped.append(prefix) or [])
    engine = se.choose_engine(
        "lakebase", ["lakebase_text", "lakebase_vector", "pg_trgm", "vector"], {}, bm25_enabled=True,
    )
    assert engine.has_bm25

    lock_key = _index_lock_key(pg)
    holder_engine = create_engine(url, poolclass=NullPool)
    try:
        with holder_engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:k, hashtext(:s))"), lock_key)
            conn.commit()
            worker = threading.Thread(target=lambda: se.ensure_search_indexes(pg, engine))
            worker.start()
            time.sleep(0.5)
            assert dropped == [], "cleanup ran while another replica held the index lock"
            conn.execute(text("SELECT pg_advisory_unlock(:k, hashtext(:s))"), lock_key)
            conn.commit()
        worker.join(timeout=60)
        assert not worker.is_alive()
        assert dropped, "cleanup should run once the lock is free"
    finally:
        holder_engine.dispose()


def _timeout_env(statement_timeout_ms):
    """A schema + session factory whose connections carry a statement timeout, as the
    app's do (``-cstatement_timeout=30000`` in common/database.py)."""
    import uuid
    from contextlib import contextmanager

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.db_models.search_documents import SearchDocumentDb

    schema = f"search_to_{uuid.uuid4().hex[:8]}"
    admin = create_engine(_PG_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_PG_URL, future=True, pool_size=1, max_overflow=0, connect_args={
        "options": f"-csearch_path={schema} -cstatement_timeout={statement_timeout_ms}"})
    SearchDocumentDb.__table__.create(bind=engine)
    Session = sessionmaker(bind=engine, future=True)

    @contextmanager
    def factory():
        s = Session()
        try:
            yield s
            s.commit()
        finally:
            s.close()

    def teardown():
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()

    return factory, teardown


def test_index_ddl_connections_have_no_statement_timeout(pg):
    """Index DDL and the index-lock wait run without the app's statement timeout, so a
    long CONCURRENTLY build isn't cancelled; the pooled connection gets its timeout
    back afterwards (#1094 review)."""
    from sqlalchemy.exc import OperationalError

    from src.repositories import search_engine as se

    factory, teardown = _timeout_env(200)
    try:
        with factory() as db:
            with pytest.raises(OperationalError, match="statement timeout"):
                db.execute(text("SELECT pg_sleep(0.5)"))
        with se._autocommit(factory) as conn:
            assert conn.execute(text("SHOW statement_timeout")).scalar() == "0"
            conn.execute(text("SELECT pg_sleep(0.5)"))  # longer than the app's timeout
        # pool_size=1: the same backend comes back, with the connect-time timeout.
        with factory() as db:
            assert db.execute(text("SHOW statement_timeout")).scalar() == "200ms"
    finally:
        teardown()


def test_index_lock_waits_longer_than_the_statement_timeout(pg):
    """A replica waiting for the index lock longer than the app's statement timeout
    gets it, instead of being cancelled (#1094 review)."""
    import threading
    import time

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from src.repositories import search_engine as se

    factory, teardown = _timeout_env(200)
    lock_key = _index_lock_key(factory)
    holder_engine = create_engine(_PG_URL, poolclass=NullPool)
    got, errors = [], []

    def take():
        try:
            with se._index_lock(factory):
                got.append(time.monotonic())
        except Exception as e:  # pragma: no cover - the failure being tested for
            errors.append(e)

    try:
        with holder_engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:k, hashtext(:s))"), lock_key)
            conn.commit()
            worker = threading.Thread(target=take)
            worker.start()
            time.sleep(0.6)  # three times the statement timeout
            conn.execute(text("SELECT pg_advisory_unlock(:k, hashtext(:s))"), lock_key)
            conn.commit()
        worker.join(timeout=30)
        assert not errors and len(got) == 1
    finally:
        holder_engine.dispose()
        teardown()


def _n2_migration():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "n2_search_field_tsv.py"
    spec = importlib.util.spec_from_file_location("n2_search_field_tsv", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("autocommit", [False, True])
def test_n2_add_column_gives_up_on_a_held_lock(pg, monkeypatch, autocommit):
    """The migration's ADD COLUMN waits at most LOCK_TIMEOUT behind a long transaction
    on search_documents (so readers don't queue behind it), then fails; once the lock
    is free it adds the columns, and leaves the session's lock_timeout as it was.
    Both ways the app runs migrations: one transaction (CLI) and AUTOCOMMIT."""
    import time

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.pool import NullPool

    mod = _n2_migration()
    monkeypatch.setattr(mod, "LOCK_TIMEOUT", "200ms")
    with pg() as db:
        schema = db.execute(text("SELECT current_schema()")).scalar()
        db.execute(text("ALTER TABLE search_documents DROP COLUMN title_tsv, "
                        "DROP COLUMN description_tsv, DROP COLUMN aux_tsv"))

    opts = {"options": f"-csearch_path={schema}"}
    kw = {"isolation_level": "AUTOCOMMIT"} if autocommit else {}
    engine = create_engine(_PG_URL, poolclass=NullPool, connect_args=opts, **kw)
    reader = create_engine(_PG_URL, poolclass=NullPool, connect_args=opts)

    def upgrade(conn):
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

    try:
        with reader.connect() as rconn:
            rconn.execute(text("SELECT count(*) FROM search_documents"))  # holds ACCESS SHARE
            with engine.connect() as conn:
                started = time.monotonic()
                with pytest.raises(OperationalError, match="lock timeout"):
                    upgrade(conn)
                assert time.monotonic() - started < 5
            rconn.rollback()  # the long transaction ends
        with engine.connect() as conn:
            upgrade(conn)
            assert conn.execute(text("SHOW lock_timeout")).scalar() == "0"
            if not autocommit:
                conn.commit()
        with pg() as db:
            cols = {r[0] for r in db.execute(text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'search_documents' AND table_schema = current_schema()"))}
        assert {"title_tsv", "description_tsv", "aux_tsv"} <= cols
    finally:
        engine.dispose()
        reader.dispose()


def test_startup_leaves_the_indexes_to_a_replica_that_holds_the_lock(pg, monkeypatch):
    """ensure_search_indexes waits a bounded time for another replica's index work,
    then skips it without raising, so prepare() doesn't stall or mark the backend
    unusable for optional indexes (#1094 Isaac review)."""
    import time

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from src.repositories import search_engine as se

    ran = []
    monkeypatch.setattr(se, "ENSURE_INDEX_LOCK_WAIT", "300ms")
    monkeypatch.setattr(se, "_ensure_search_indexes", lambda factory, engine: ran.append(engine))
    lock_key = _index_lock_key(pg)
    holder_engine = create_engine(_PG_URL, poolclass=NullPool)
    try:
        with holder_engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:k, hashtext(:s))"), lock_key)
            conn.commit()
            started = time.monotonic()
            se.ensure_search_indexes(pg, "engine")  # returns, doesn't raise
            assert time.monotonic() - started < 5
            assert ran == []
            conn.execute(text("SELECT pg_advisory_unlock(:k, hashtext(:s))"), lock_key)
            conn.commit()
        se.ensure_search_indexes(pg, "engine")
        assert ran == ["engine"]
        # The pooled connection's lock_timeout is back to its default.
        with pg() as db:
            assert db.execute(text("SHOW lock_timeout")).scalar() == "0"
    finally:
        holder_engine.dispose()


def test_startup_survives_an_index_lock_error(pg, monkeypatch):
    from contextlib import contextmanager

    from src.repositories import search_engine as se

    @contextmanager
    def broken(factory, wait=None):
        raise RuntimeError("connection refused")
        yield  # pragma: no cover

    monkeypatch.setattr(se, "_index_lock", broken)
    se.ensure_search_indexes(pg, "engine")  # logged, not raised


def test_bm25_refresh_drops_both_leftover_copies(pg, monkeypatch):
    """An interrupted REINDEX CONCURRENTLY can leave <name>_ccnew (before the swap) or
    <name>_ccold (after it); both are dropped (#1094 Isaac review)."""
    from unittest.mock import MagicMock

    from src.repositories import search_engine as se

    prefixes = []
    monkeypatch.setattr(se, "_drop_invalid_indexes", lambda factory, p: prefixes.append(p) or [])
    se.refresh_bm25_statistics(pg, MagicMock(has_bm25=True))  # REINDEX fails here: no index
    for name in se.BM25_INDEXES.values():
        assert f"{name}_ccnew" in prefixes and f"{name}_ccold" in prefixes


@pytest.mark.parametrize("enabled", [False, True])
def test_the_reconcile_refreshes_bm25_statistics_only_when_on(pg, monkeypatch, enabled):
    """A reconcile that inserts documents refreshes the BM25 statistics only with
    SEARCH_BM25_ENABLED (replaces a unit test that never ran reconcile())."""
    from unittest.mock import MagicMock

    backend = PostgresBackend(pg, config_provider=_config, bm25_enabled=enabled)
    refresh = MagicMock(return_value={})
    monkeypatch.setattr(backend, "refresh_bm25_statistics", refresh)
    stats = backend.reconcile([("All", lambda: ITEMS)], is_indexable=lambda it: True)
    assert stats["inserted"] == len(ITEMS)
    assert refresh.call_count == (1 if enabled else 0)


def test_the_backfill_stops_after_its_batch_budget(pg, monkeypatch):
    """The backfill loop is bounded per reconcile (#1094 Isaac review): with writers
    that keep adding NULL rows every batch comes back full."""
    from src.repositories import search_repository as srepo

    calls = []
    monkeypatch.setattr(srepo, "FIELD_TSV_BACKFILL_MAX_BATCHES", 3)
    monkeypatch.setattr(srepo, "backfill_field_tsv",
                        lambda db, batch_size: calls.append(batch_size) or batch_size)
    backend = PostgresBackend(pg, config_provider=_config)
    assert backend._backfill_field_tsv(srepo) == 3 * srepo.FIELD_TSV_BACKFILL_BATCH
    assert len(calls) == 3


def test_upsert_counts_inserts_only_when_asked(pg):
    with pg() as db:
        assert repo.upsert_documents(db, ITEMS[:3]) == 3
        assert repo.upsert_documents(db, ITEMS, count_inserted=True) == len(ITEMS) - 3
        assert repo.upsert_documents(db, ITEMS, count_inserted=True) == 0
