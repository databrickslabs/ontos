"""Pluggable search backend behind the ``SEARCH_BACKEND`` setting.

Two implementations, selected at startup:

- ``InMemoryBackend`` — the historical in-process index + tokenized scorer
  (``search_scoring``). Default; used for LOCAL/dev and as a fallback.
- ``PostgresBackend`` — DB-backed full-text search over the ``search_documents``
  table (``search_repository``). Lets the in-memory index be retired so search
  RAM drops from O(entities) to ~O(1).

Both expose the same surface so callers (REST route, MCP tools, index-sync
hooks) don't care which is active:

- ``search(...)``   -> paginated/faceted dict (MCP tools; matches ``search_scoring.search_index``)
- ``search_items(...)`` -> ranked ``List[SearchIndexItem]`` (REST; caller applies auth)
- ``upsert`` / ``remove`` / ``rebuild`` -> index maintenance
"""
from __future__ import annotations

import threading
import time
import functools
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.exc import InterfaceError, OperationalError

from src.common.logging import get_logger
from src.common.search_interfaces import SearchIndexItem
from src.controller import search_scoring

logger = get_logger(__name__)


class SearchBackend(ABC):
    @abstractmethod
    def search(
        self,
        query: str,
        *,
        type_filter: Optional[str] = None,
        filters: Optional[Dict[str, Optional[str]]] = None,
        allowed_features: Optional[Iterable[str]] = None,
        limit: int = 25,
        offset: int = 0,
        include_facets: bool = True,
        fields: Optional[List[str]] = None,
        allowed_ids_by_type: Optional[Dict[str, Iterable[str]]] = None,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Paginated/faceted search (MCP tools).

        ``allowed_ids_by_type`` (index type -> the only index ids kept for that
        type) applies before pagination and facets. ``mode`` overrides the Settings
        search mode (evaluation); backends without fusion ignore it.
        """

    def match_ids(
        self,
        query: str,
        *,
        type_filter: Optional[str] = None,
        filters: Optional[Dict[str, Optional[str]]] = None,
        allowed_ids_by_type: Optional[Dict[str, Iterable[str]]] = None,
        mode: Optional[str] = None,
    ) -> List[str]:  # pragma: no cover - overridden
        """Index ids that ``search`` would match, unpaginated (no result rows)."""
        raise NotImplementedError

    @abstractmethod
    def search_items(
        self, query: str, *, limit: int = 200, types: Optional[Iterable[str]] = None,
        mode: Optional[str] = None,
    ) -> List[SearchIndexItem]:
        """Ranked items for the REST path; the caller applies permission filtering.

        ``types`` keeps only items of those index types, before ``limit`` is applied.
        """

    @abstractmethod
    def indexed_types(self) -> List[str]:
        """Index types that currently have documents."""

    # --- index maintenance (no-op-safe) ---
    def upsert(self, items: Iterable[SearchIndexItem]) -> None:  # pragma: no cover - overridden
        ...

    def remove(self, item_id: str) -> None:  # pragma: no cover - overridden
        ...

    def rebuild(self, items: Iterable[SearchIndexItem]) -> None:  # pragma: no cover - overridden
        ...


class InMemoryBackend(SearchBackend):
    """Wraps the SearchManager's in-memory index + tokenized scorer."""

    def status(self) -> Dict[str, Any]:
        return {
            "backend_active": "memory",
            "engine_requested": None,
            "engine_active": None,
            "trgm": False,
            "lakebase_installed": [],
            "reason": None,
        }

    def __init__(self, manager: Any):
        self._m = manager  # SearchManager (duck-typed to avoid a circular import)

    def search(self, query, *, type_filter=None, filters=None, allowed_features=None,
               limit=25, offset=0, include_facets=True, fields=None,
               allowed_ids_by_type=None, mode=None) -> Dict[str, Any]:
        return search_scoring.search_index(
            self._m.index, query, self._m.config,
            type_filter=type_filter, filters=filters,
            limit=limit, offset=offset, include_facets=include_facets, fields=fields,
            allowed_ids_by_type=allowed_ids_by_type, allowed_features=allowed_features,
        )

    def match_ids(self, query, *, type_filter=None, filters=None,
                  allowed_ids_by_type=None, mode=None) -> List[str]:
        return search_scoring.match_ids(
            self._m.index, query, self._m.config, type_filter=type_filter, filters=filters,
            allowed_ids_by_type=allowed_ids_by_type,
        )

    def search_items(self, query, *, limit=200, types=None, mode=None) -> List[SearchIndexItem]:
        index = self._m.index
        if types is not None:
            wanted = set(types)
            index = [i for i in index if i.type in wanted]
        scored = search_scoring.score_and_rank(index, query, self._m.config)
        return [s.item for s in scored[:limit]]

    def indexed_types(self) -> List[str]:
        return sorted({i.type for i in self._m.index})

    def upsert(self, items: Iterable[SearchIndexItem]) -> None:
        for item in items:
            self._m._index_upsert_local(item)

    def remove(self, item_id: str) -> None:
        self._m._index_remove_local(item_id)

    def rebuild(self, items: Iterable[SearchIndexItem]) -> None:
        self._m.index = list(items)


_SERVER_LOSS_SQLSTATES = frozenset({"57P01", "57P02", "57P03", "53300"})


def _is_connectivity_error(exc: BaseException) -> bool:
    """A database that can't be reached or dropped the connection (not a bad query).

    A dropped connection has no SQLSTATE, or one of the server-loss codes: 57P01
    admin_shutdown, 57P02 crash_shutdown, 57P03 cannot_connect_now, 53300
    too_many_connections, class 08 (connection exceptions). Statement timeouts
    (57014), deadlocks (40P01) and lock timeouts (55P03) are not connectivity.
    """
    if isinstance(exc, InterfaceError):
        return True
    if isinstance(exc, OperationalError):
        code = getattr(getattr(exc, "orig", None), "pgcode", None) or ""
        return code == "" or code.startswith("08") or code in _SERVER_LOSS_SQLSTATES
    return False


def _reports_connectivity(method):
    """Report connectivity failures to the manager (it may fall back to memory)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as e:
            self._report_failure(e)
            raise
    return wrapper


class PostgresBackend(SearchBackend):
    """DB-backed search over the search_documents table, ranked by the
    advanced-search Settings exactly like the in-memory scorer."""

    def __init__(
        self,
        session_factory,
        config_provider: Optional[Callable[[], Any]] = None,
        engine_name: str = "auto",
        trgm_threshold: float = 0.45,
        on_failure: Optional[Callable[[Any, Exception], None]] = None,
        bm25_enabled: bool = False,
        embedder: Any = None,
        embedding_batch_size: int = 32,
    ):
        self._bm25_enabled = bool(bm25_enabled)
        # session_factory() -> context manager yielding a Session (get_db_session).
        # config_provider() -> the current SearchConfig (hot-reloaded per call), so
        # Settings changes apply on the next query without a reindex.
        self._session_factory = session_factory
        self._config_provider = config_provider
        self._engine_name = engine_name
        self._trgm_threshold = trgm_threshold
        # Called as on_failure(backend, exc) for connectivity errors only.
        self._on_failure = on_failure
        self.engine = None  # SearchEngine, set by prepare()
        # Semantic search (#1060): only with an embedder AND a vector column.
        self._embedder = embedder
        self._embedding_batch_size = embedding_batch_size
        self.embedding_worker = None
        self._query_vectors = None
        self._prepared = False
        self.unusable_reason: Optional[str] = None  # set when the database can't be used

    # Engine detection + index DDL runs once per process and database: startup
    # builds more than one SearchManager, and each needs the same engine.
    _prepare_lock = threading.Lock()
    _prepared_engines: Dict[Tuple[Callable, str, int], Any] = {}
    _embedding_workers: Dict[Callable, Any] = {}

    def _report_failure(self, exc: BaseException) -> None:
        if self._on_failure is None or not _is_connectivity_error(exc):
            return
        try:
            self._on_failure(self, exc)
        except Exception:
            logger.exception("search backend failure callback raised")

    def prepare(self) -> None:
        """Engine detection under the process lock, then the embedding worker (outside
        it: starting the worker takes the same lock)."""
        self._prepare_locked()
        self._maybe_start_embeddings()

    def _prepare_locked(self) -> None:
        """Detect the engine from installed extensions and ensure its indexes.


        Runs on the reconcile thread before the backfill (never on the startup
        path) and, through the manager's probe, before a Postgres backend serves.
        Never raises: an unusable ``SEARCH_ENGINE`` falls back to the pg engine with
        the reason recorded (``search_engine.choose_engine``); a database that can't
        be probed sets ``unusable_reason``. The result is cached per process and
        database; a failed probe is not cached, so the next one runs again.
        """
        from src.repositories.search_engine import prepare_engine
        dim = int(getattr(self._embedder, "dim", 0) or 0)
        key = (self._session_factory, self._engine_name, self._bm25_enabled, dim)
        with PostgresBackend._prepare_lock:
            if key in PostgresBackend._prepared_engines:
                self.engine = PostgresBackend._prepared_engines[key]
                self._prepared = True
                self.unusable_reason = None
                return
            try:
                self.engine = prepare_engine(
                    self._session_factory, self._engine_name,
                    bm25_enabled=self._bm25_enabled, embedding_dim=dim,
                )
                self.unusable_reason = None
            except Exception as e:
                logger.error(f"Postgres search backend is not usable: {type(e).__name__}: {e}")
                self.engine = None
                self._prepared = False
                self.unusable_reason = f"Postgres search backend not usable ({type(e).__name__})"
                return
            PostgresBackend._prepared_engines[key] = self.engine
            self._prepared = True

    @classmethod
    def stop_embedding_workers(cls, timeout: float = 10.0) -> None:
        """Stop every embedding worker of this process (shutdown). Also the ones of a
        backend that is no longer active, e.g. after a fallback to memory search."""
        with cls._prepare_lock:
            workers = list(cls._embedding_workers.values())
            cls._embedding_workers.clear()
        for worker in workers:
            worker.stop(timeout=timeout)

    def _maybe_start_embeddings(self) -> None:
        """Semantic search runs only with an embedder (SEARCH_EMBEDDING_ENDPOINT set) and
        a vector column on the engine; otherwise there is no worker and no vectors."""
        if self._embedder is not None and self.engine is not None and self.engine.embedding_dim:
            self.start_embeddings()

    def start_embeddings(self) -> None:
        """Start the background embedding worker and the query-embedding cache."""
        from src.common.search_embeddings import QueryEmbeddingCache
        from src.controller.search_embedding_worker import EmbeddingWorker
        self._query_vectors = QueryEmbeddingCache(self._embedder)
        # One worker per process and database (startup builds more than one
        # SearchManager); replicas share the work via SKIP LOCKED.
        with PostgresBackend._prepare_lock:
            worker = PostgresBackend._embedding_workers.get(self._session_factory)
            if worker is not None and not worker.serves(self.engine, self._embedder):
                # Another engine (e.g. pg -> lakebase after a re-probe) or embedder:
                # the old worker would write with the wrong index type or model.
                worker.stop(timeout=10)
                worker = None
            if worker is None:
                worker = EmbeddingWorker(
                    self._session_factory, self.engine, self._embedder,
                    batch_size=self._embedding_batch_size,
                )
                PostgresBackend._embedding_workers[self._session_factory] = worker
        self.embedding_worker = worker
        worker.start()
        logger.info(
            f"Semantic search on ({self.engine.vector_index_method}, "
            f"{self.engine.embedding_dim} dims, "
            f"endpoint {getattr(self._embedder, 'endpoint', '?')})."
        )

    @property
    def semantic_enabled(self) -> bool:
        return self._query_vectors is not None

    def vector_rank(self, query, *, type_filter=None, filters=None, allowed_features,
                    allowed_ids_by_type=None, types=None,
                    limit=100) -> List[Tuple[str, float]]:
        """Semantic ranked list (``[]`` when semantic search is off or fails); input
        for hybrid fusion (#1061). The query is embedded once and cached briefly."""
        from src.controller.search_scoring import is_list_query, tokenize
        from src.repositories import search_repository
        if self._query_vectors is None or is_list_query(query) or not tokenize(query or ""):
            return []
        try:
            qvec = self._query_vectors.get(query)
            with self._session_factory() as db:
                return search_repository.vector_rank(
                    db, qvec, config=self._config(), engine=self.engine, type_filter=type_filter,
                    filters=filters, allowed_features=allowed_features,
                    allowed_ids_by_type=allowed_ids_by_type, types=types, limit=limit,
                )
        except Exception as e:
            logger.warning(f"Semantic ranking unavailable: {e}")
            return []

    def status(self) -> Dict[str, Any]:
        """Active backend/engine and why they differ from the request (health, Settings)."""
        eng = self.engine
        return {
            "backend_active": "postgres",
            "engine_requested": (self._engine_name or "auto").strip().lower() or "auto",
            "engine_active": eng.name if eng else None,
            "trgm": bool(eng and eng.has_trgm),
            "lakebase_installed": sorted(eng.installed & {"lakebase_text", "lakebase_vector"}) if eng else [],
            "reason": (eng.reason if eng else None) or self.unusable_reason,
        }

    def _config(self):
        return self._config_provider() if self._config_provider else None

    def resolve_mode(self, config: Any, mode: Optional[str] = None) -> str:
        """``lexical`` | ``semantic`` | ``hybrid`` for this query. The Settings default
        is ``lexical``, so an unset mode keeps the keyword ranking. ``auto`` is hybrid
        when semantic search is on; ``semantic`` without it falls back to lexical."""
        requested = (mode or (config.hybrid.mode.value if config is not None else "lexical")).lower()
        if requested == "auto":
            return "hybrid" if self.semantic_enabled else "lexical"
        if requested == "semantic" and not self.semantic_enabled:
            return "lexical"
        return requested if requested in ("lexical", "semantic", "hybrid") else "lexical"

    def _query_vector(self, query: str) -> Optional[List[float]]:
        from src.controller.search_scoring import is_list_query, tokenize
        q = (query or "").strip()
        # tag: queries are answered from tags alone; don't pay for an embedding.
        if self._query_vectors is None or is_list_query(q) or q.lower().startswith("tag:") or not tokenize(q):
            return None
        try:
            return self._query_vectors.get(query)
        except Exception as e:  # endpoint down: answer from the keyword lists
            logger.warning(f"Query embedding failed; searching without the semantic list: {e}")
            return None

    def search(self, query, *, type_filter=None, filters=None, allowed_features=None,
               limit=25, offset=0, include_facets=True, fields=None,
               allowed_ids_by_type=None, mode=None) -> Dict[str, Any]:
        from src.repositories import search_repository
        config = self._config()
        resolved = self.resolve_mode(config, mode)
        qvec = self._query_vector(query) if resolved != "lexical" else None
        with self._session_factory() as db:
            if resolved == "lexical":
                return search_repository.search(
                    db, query, type_filter=type_filter, filters=filters,
                    allowed_features=allowed_features, limit=limit, offset=offset,
                    include_facets=include_facets, fields=fields,
                    allowed_ids_by_type=allowed_ids_by_type, config=config,
                    engine=self.engine, trgm_threshold=self._trgm_threshold,
                )
            return search_repository.hybrid_search(
                db, query, query_vector=qvec, mode=resolved, type_filter=type_filter, filters=filters,
                allowed_features=allowed_features, limit=limit, offset=offset,
                include_facets=include_facets, fields=fields, allowed_ids_by_type=allowed_ids_by_type,
                config=config, engine=self.engine, trgm_threshold=self._trgm_threshold,
            )

    def match_ids(self, query, *, type_filter=None, filters=None,
                  allowed_ids_by_type=None, mode=None) -> List[str]:
        from src.repositories import search_repository
        config = self._config()
        resolved = self.resolve_mode(config, mode)
        qvec = self._query_vector(query) if resolved != "lexical" else None
        with self._session_factory() as db:
            return search_repository.match_ids(
                db, query, type_filter=type_filter, filters=filters,
                allowed_ids_by_type=allowed_ids_by_type, config=config,
                engine=self.engine, trgm_threshold=self._trgm_threshold,
                query_vector=qvec, mode=resolved,
            )

    def search_items(self, query, *, limit=200, types=None, mode=None, allowed_features=None,
                     allowed_ids_by_type=None) -> List[SearchIndexItem]:
        """Ranked items for REST. The permission rules are applied in SQL, before
        ``limit``: ``allowed_features`` (feature ids) and ``allowed_ids_by_type``."""
        from src.repositories import search_repository
        config = self._config()
        resolved = self.resolve_mode(config, mode)
        qvec = self._query_vector(query) if resolved != "lexical" else None
        with self._session_factory() as db:
            if resolved == "lexical":
                return search_repository.search_index_items(
                    db, query, limit=limit, types=types, allowed_features=allowed_features,
                    allowed_ids_by_type=allowed_ids_by_type, config=config,
                    engine=self.engine, trgm_threshold=self._trgm_threshold,
                )
            return search_repository.hybrid_search_items(
                db, query, query_vector=qvec, mode=resolved, limit=limit, types=types,
                allowed_features=allowed_features, allowed_ids_by_type=allowed_ids_by_type,
                config=config, engine=self.engine, trgm_threshold=self._trgm_threshold,
            )

    # --- writes during a reconcile ------------------------------------------
    # The reconcile writes a snapshot fetched before it started. Incremental
    # writes that land meanwhile are newer, so they're recorded here (process
    # wide; one reconcile per process at a time) and win: the reconcile skips
    # those ids and re-applies them once it's done, so an entity deleted or
    # edited mid-reconcile isn't resurrected or rolled back.
    _reconcile_lock = threading.Lock()
    _dirty_lock = threading.Lock()
    _dirty: Optional[Dict[str, Optional[SearchIndexItem]]] = None   # id -> item, None = removed
    _dirty_types: Optional[Dict[str, List[SearchIndexItem]]] = None  # replace_type calls

    @classmethod
    def _start_tracking(cls) -> None:
        """Start recording incremental writes. Called before a reconcile takes its
        snapshot (SearchManager._start_reconcile), so a write made while the
        snapshot is fetched is recorded too. Idempotent: a run already tracking keeps
        its state."""
        with cls._dirty_lock:
            if cls._dirty is None:
                cls._dirty, cls._dirty_types = {}, {}

    @classmethod
    def _track(cls, items: Iterable[SearchIndexItem] = (), removed: Iterable[str] = ()) -> None:
        with cls._dirty_lock:
            if cls._dirty is None:
                return
            for it in items:
                cls._dirty[it.id] = it
            for item_id in removed:
                cls._dirty[item_id] = None

    def indexed_types(self) -> List[str]:
        from src.repositories import search_repository
        with self._session_factory() as db:
            return search_repository.indexed_types(db)

    def bm25_rank(self, query, *, type_filter=None, filters=None, allowed_features,
                  allowed_ids_by_type=None, limit=100) -> List[Tuple[str, float]]:
        """BM25 ranked list (lakebase engine only, else ``[]``); input for hybrid fusion (#1061).
        Off unless ``SEARCH_BM25_ENABLED``: then nothing is queried and the result is ``[]``."""
        if not self._bm25_enabled:
            return []
        from src.repositories import search_repository
        try:
            with self._session_factory() as db:
                return search_repository.bm25_rank(
                    db, query, config=self._config(), engine=self.engine, type_filter=type_filter,
                    filters=filters, allowed_features=allowed_features,
                    allowed_ids_by_type=allowed_ids_by_type, limit=limit,
                )
        except Exception as e:
            # e.g. a BM25 index whose startup build failed: degrade to "no BM25
            # signal" so hybrid fusion still answers from the other lists.
            logger.warning(f"BM25 ranking unavailable: {e}")
            return []

    def refresh_bm25_statistics(self) -> Dict[str, Any]:
        from src.repositories.search_engine import refresh_bm25_statistics
        return refresh_bm25_statistics(self._session_factory, self.engine)

    def upsert(self, items: Iterable[SearchIndexItem]) -> None:
        from src.repositories import search_repository
        rows = list(items)
        if not rows:
            return
        self._track(items=rows)
        try:
            with self._session_factory() as db:
                search_repository.upsert_documents(db, rows)
        except Exception as e:  # best-effort incremental sync; periodic reindex is the backstop
            logger.warning(f"PostgresBackend.upsert failed for {len(rows)} item(s): {e}")
            self._report_failure(e)
            return
        if self.embedding_worker is not None:
            self.embedding_worker.notify()

    def remove(self, item_id: str) -> None:
        from src.repositories import search_repository
        self._track(removed=[item_id])
        try:
            with self._session_factory() as db:
                search_repository.delete_document(db, item_id)
        except Exception as e:
            logger.warning(f"PostgresBackend.remove failed for {item_id}: {e}")
            self._report_failure(e)

    def rebuild(self, items: Iterable[SearchIndexItem]) -> None:
        from src.repositories import search_repository
        rows = list(items)
        with self._session_factory() as db:
            search_repository.replace_all(db, rows)
        logger.info(f"PostgresBackend: rebuilt search_documents with {len(rows)} items.")
        if self.embedding_worker is not None:
            self.embedding_worker.notify()

    def replace_type(self, type_: str, items: Iterable[SearchIndexItem]) -> None:
        """Make the rows of one type exactly ``items`` (e.g. all glossary terms),
        in one transaction; unchanged rows aren't rewritten."""
        rows = [it for it in items if it.type == type_]
        with PostgresBackend._dirty_lock:
            if PostgresBackend._dirty_types is not None:
                PostgresBackend._dirty_types[type_] = rows
        try:
            self._replace_type(type_, rows)
        except Exception as e:
            logger.warning(f"PostgresBackend.replace_type failed for {type_}: {e}")
            return
        if self.embedding_worker is not None:
            self.embedding_worker.notify()

    def _replace_type(self, type_: str, rows: List[SearchIndexItem]) -> None:
        from src.repositories import search_repository
        with self._session_factory() as db:
            search_repository.delete_missing(db, [type_], [it.id for it in rows])
            search_repository.upsert_documents(db, rows)

    def count(self) -> int:
        from src.repositories import search_repository
        with self._session_factory() as db:
            return search_repository.count_documents(db)

    def reconcile(
        self,
        sources: Iterable[Tuple[str, Callable[[], List[SearchIndexItem]]]],
        *,
        is_indexable: Callable[[SearchIndexItem], bool],
        batch_size: int = 500,
    ) -> Dict[str, Any]:
        """Bring ``search_documents`` in line with the managers.

        Sends every current item (``batch_size`` rows per statement and
        transaction, so lock time stays bounded and search keeps answering
        from the table meanwhile); rows whose content didn't change aren't
        rewritten. Then deletes rows of the types this run saw whose ids it
        didn't see, which are entities whose incremental removal was missed.
        The sweep is skipped if any source failed, and a type no source
        returned is never swept, so a broken manager can't empty its part of
        the index. One reconcile per process at a time (later ones wait), and
        one replica at a time (advisory lock; the others return ``skipped``).
        """
        from src.repositories import search_repository as repo
        started = time.monotonic()
        stats: Dict[str, Any] = {
            "status": "done", "upserted": 0, "inserted": 0, "removed": 0, "backfilled": 0,
            "failed_sources": [],
        }
        with PostgresBackend._reconcile_lock:
            try:
                PostgresBackend._start_tracking()  # idempotent: build_index may have started it
                if not self._prepared:
                    self.prepare()
                with self._session_factory() as lock_db:
                    if not repo.try_reconcile_lock(lock_db):
                        logger.info("Search reconcile: another replica holds the lock; skipping.")
                        return {**stats, "status": "skipped"}
                    try:
                        self._reconcile_sources(
                            repo, list(sources), is_indexable, batch_size, stats,
                        )
                        # BM25 corpus statistics are fixed at index build time; refresh them after
                        # loading rows (no-op off the lakebase engine).
                        # Rows written before the per-field tsvectors existed get them here,
                        # in batches (n2_search_field_tsv). Under the reconcile lock.
                        stats["backfilled"] = self._backfill_field_tsv(repo)
                        # BM25 statistics follow the corpus: refresh when documents were added,
                        # removed or backfilled. Edits of existing rows wait for the scheduled
                        # reindex job, so a restart with no new documents doesn't rebuild.
                        if self._bm25_enabled and (
                            stats["inserted"] or stats["removed"] or stats["backfilled"]
                        ):
                            try:
                                stats["bm25_refresh"] = self.refresh_bm25_statistics()
                            except Exception as e:
                                logger.warning(f"Search reconcile: BM25 refresh failed: {e}")
                    finally:
                        self._apply_dirty()
                        repo.release_reconcile_lock(lock_db)
            finally:
                # No-op unless tracking is still on (the lock was held elsewhere, or
                # the run failed before its sources): never leave it recording.
                self._apply_dirty()
        if self.embedding_worker is not None:
            self.embedding_worker.notify()  # embed what the reconcile added or changed
        stats["seconds"] = round(time.monotonic() - started, 2)
        logger.info(
            f"Search reconcile {stats['status']}: {stats['upserted']} upserted, "
            f"{stats['removed']} stale removed in {stats['seconds']}s."
        )
        return stats

    def _backfill_field_tsv(self, repo) -> int:
        """Fill the per-field tsvectors of the rows that lack them, one short
        transaction per batch. Failure is logged, not raised: the rows stay NULL and
        BM25 skips them (bm25_rank), so the next reconcile retries."""
        total = 0
        try:
            for _ in range(repo.FIELD_TSV_BACKFILL_MAX_BATCHES):
                with self._session_factory() as db:
                    n = repo.backfill_field_tsv(db, repo.FIELD_TSV_BACKFILL_BATCH)
                total += n
                if n < repo.FIELD_TSV_BACKFILL_BATCH:
                    break
            else:
                logger.info(
                    f"Search reconcile: per-field tsvector backfill paused after {total} "
                    "rows; the next reconcile continues"
                )
        except Exception as e:
            logger.warning(
                f"Search reconcile: per-field tsvector backfill stopped after {total} rows: {e}"
            )
        if total:
            logger.info(f"Search reconcile: backfilled per-field tsvectors for {total} rows.")
        return total

    def _reconcile_sources(self, repo, sources, is_indexable, batch_size, stats) -> None:
        seen_types, seen_ids = set(), set()
        for n, (name, fetch) in enumerate(sources, 1):
            try:
                items = [it for it in fetch() if is_indexable(it)]
                seen_types.update(it.type for it in items)
                seen_ids.update(it.id for it in items)
                for i in range(0, len(items), batch_size):
                    with PostgresBackend._dirty_lock:
                        dirty, dirty_types = set(self._dirty or ()), set(self._dirty_types or ())
                    batch = [it for it in items[i:i + batch_size]
                             if it.id not in dirty and it.type not in dirty_types]
                    with self._session_factory() as db:
                        stats["inserted"] += repo.upsert_documents(db, batch, count_inserted=True)
                stats["upserted"] += len(items)
                logger.info(f"Search reconcile: {name} {len(items)} items ({n}/{len(sources)}).")
            except Exception as e:
                stats["failed_sources"].append(name)
                logger.error(f"Search reconcile: {name} failed: {e}", exc_info=True)
        if stats["failed_sources"]:
            stats["status"] = "partial"
            logger.warning(
                "Search reconcile: skipped the stale-row sweep because "
                f"{', '.join(stats['failed_sources'])} failed."
            )
            return
        with PostgresBackend._dirty_lock:
            dirty_types = set(self._dirty_types or ())
            keep = seen_ids | {i for i, it in (self._dirty or {}).items() if it is not None}
        with self._session_factory() as db:
            stats["removed"] = repo.delete_missing(db, seen_types - dirty_types, keep)

    def _apply_dirty(self) -> None:
        """Re-apply the incremental writes made during the reconcile (they're
        newer than its snapshot), then stop tracking. Tracking stays on while a
        batch is replayed: a write that lands meanwhile is recorded and replayed
        in the next round, so the last replay for an id is always its newest write
        (a delete can't be undone by a stale upsert still in flight)."""
        from src.repositories import search_repository as repo
        while True:
            with PostgresBackend._dirty_lock:
                dirty = PostgresBackend._dirty or {}
                dirty_types = PostgresBackend._dirty_types or {}
                if not (dirty or dirty_types):
                    PostgresBackend._dirty = PostgresBackend._dirty_types = None
                    return
                PostgresBackend._dirty, PostgresBackend._dirty_types = {}, {}
            try:
                for type_, rows in dirty_types.items():
                    self._replace_type(type_, rows)
                with self._session_factory() as db:
                    repo.delete_documents(db, [i for i, it in dirty.items() if it is None])
                    repo.upsert_documents(db, [it for it in dirty.values() if it is not None])
            except Exception as e:
                logger.warning(
                    f"Search reconcile: re-applying {len(dirty)} concurrent change(s) failed: {e}"
                )


for _name in ("search", "match_ids", "search_items", "indexed_types"):
    setattr(PostgresBackend, _name, _reports_connectivity(getattr(PostgresBackend, _name)))


def create_backend(
    manager: Any, backend_name: str, engine_name: str = "auto", trgm_threshold: float = 0.45,
) -> SearchBackend:
    """Factory: 'postgres' -> PostgresBackend, anything else -> InMemoryBackend."""
    if (backend_name or "memory").lower() == "postgres":
        from src.common.database import get_db_session
        from src.common.search_embeddings import create_embedder
        logger.info("SearchManager using PostgresBackend (DB-backed, Settings-driven ranking).")
        embedder, batch_size = None, 32
        try:
            from src.common.config import get_settings
            settings = get_settings()
            embedder = create_embedder(settings)
            batch_size = int(getattr(settings, "SEARCH_EMBEDDING_BATCH_SIZE", 32))
        except Exception as e:
            logger.warning(f"Semantic search disabled (no embedder): {e}")
        return PostgresBackend(
            get_db_session, config_provider=lambda: manager.config,
            engine_name=engine_name, trgm_threshold=trgm_threshold,
            on_failure=getattr(manager, "_postgres_failed", None),
            bm25_enabled=bool(getattr(manager, "_bm25_enabled", False)),
            embedder=embedder, embedding_batch_size=batch_size,
        )
    logger.info("SearchManager using InMemoryBackend (in-process index).")
    return InMemoryBackend(manager)
