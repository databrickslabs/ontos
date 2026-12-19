"""Capability-detected search engine for the Postgres search backend.

One backend, two engines, chosen by what the database actually has installed
(not by where the app runs):

- ``pg``       — portable: works on local Postgres, CI, and a Lakebase project
                 without Lakebase Search. Uses ``pg_trgm`` (and later pgvector).
- ``lakebase`` — Lakebase Search enabled: ``lakebase_text`` (BM25) +
                 ``lakebase_vector`` (ANN). Keyword results still come from the
                 Settings-driven scorer, exactly as on ``pg``; BM25 is an extra
                 ranked list (``search_repository.bm25_rank``, #1059) that hybrid
                 fusion (#1061) combines with it and the vector list (#1060).

``pg_trgm`` is available on Lakebase too, so typo tolerance works everywhere
the extension can be created.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from src.common.logging import get_logger

logger = get_logger(__name__)

LAKEBASE_EXTENSIONS = frozenset({"lakebase_text", "lakebase_vector"})
# Portable extensions the engines use; created if available and permitted.
# ``vector`` (pgvector) only when semantic search is on (an embedding size).
PORTABLE_EXTENSIONS = ("pg_trgm", "vector")
VALID_ENGINES = ("auto", "pg", "lakebase")

TITLE_TRGM_INDEX = "ix_search_documents_title_trgm"
# Embedding ANN index (#1060): HNSW (pgvector) on pg, lakebase_ann on lakebase.
# Separate names, so switching engine replaces one with the other.
EMBEDDING_INDEXES = {
    "hnsw": "ix_search_documents_embedding_hnsw",
    "lakebase_ann": "ix_search_documents_embedding_ann",
}
# lakebase engine: one lakebase_bm25 index per field tsvector (#1059).
BM25_INDEXES = {
    col: f"ix_search_documents_{col}_bm25" for col in ("title_tsv", "description_tsv", "aux_tsv")
}


def _qident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class SearchEngine:
    name: str                          # active engine: "pg" | "lakebase"
    installed: frozenset[str]          # extensions installed in the database
    ext_schemas: Mapping[str, str] = field(default_factory=dict)  # extension -> schema
    requested: str = "auto"            # SEARCH_ENGINE as configured (normalized)
    reason: Optional[str] = None       # why the active engine differs from the request
    # Size of the embedding column once ensured (0 = no vector column, semantic off).
    embedding_dim: int = 0

    @property
    def has_trgm(self) -> bool:
        return "pg_trgm" in self.installed

    def trgm(self, obj: str) -> str:
        """Schema-qualified pg_trgm object. The app pins ``search_path`` to its
        own schema, so an extension installed elsewhere (e.g. ``public``) must
        be referenced explicitly."""
        schema = self.ext_schemas.get("pg_trgm")
        return f"{_qident(schema)}.{obj}" if schema else obj

    def trgm_op(self, op: str) -> str:
        schema = self.ext_schemas.get("pg_trgm")
        return f"OPERATOR({_qident(schema)}.{op})" if schema else op

    @property
    def has_vector(self) -> bool:
        return "vector" in self.installed

    @property
    def vector_index_method(self) -> str:
        """lakebase_ann (storage-backed, survives scale-to-zero) where Lakebase
        Search is on, pgvector HNSW everywhere else."""
        return ("lakebase_ann" if self.name == "lakebase" and "lakebase_vector" in self.installed
                else "hnsw")

    def vec(self, obj: str) -> str:
        schema = self.ext_schemas.get("vector")
        return f"{_qident(schema)}.{obj}" if schema else obj

    def vec_op(self, op: str = "<=>") -> str:
        schema = self.ext_schemas.get("vector")
        return f"OPERATOR({_qident(schema)}.{op})" if schema else op

    def vector_opclass(self) -> str:
        """Cosine operator class of the ANN index method. lakebase_ann's comes
        from lakebase_vector, which may live in another schema than pgvector
        (e.g. pgvector preinstalled in public, lakebase_vector created later)."""
        ext = "lakebase_vector" if self.vector_index_method == "lakebase_ann" else "vector"
        schema = self.ext_schemas.get(ext)
        return f"{_qident(schema)}.vector_cosine_ops" if schema else "vector_cosine_ops"

    @property
    def has_bm25(self) -> bool:
        """BM25 ranking (lakebase_text) is used only on the lakebase engine."""
        return self.name == "lakebase" and "lakebase_text" in self.installed

    def bm25(self, obj: str) -> str:
        schema = self.ext_schemas.get("lakebase_text")
        return f"{_qident(schema)}.{obj}" if schema else obj

    def bm25_op(self) -> str:
        schema = self.ext_schemas.get("lakebase_text")
        return f"OPERATOR({_qident(schema)}.<@>)" if schema else "<@>"


def choose_engine(
    requested: str, installed: Iterable[str], ext_schemas: Mapping[str, str] | None = None,
    *, bm25_enabled: bool = True,
) -> SearchEngine:
    """Pure selection rule (unit-testable): see module docstring.

    Never raises. A value that is not auto/pg/lakebase, or ``lakebase`` without its
    extensions, falls back to the portable ``pg`` engine and records why in
    ``reason``; callers log it and report it on health and Settings.

    The lakebase engine serves the BM25 ranked list, so it is chosen only when
    ``bm25_enabled`` (SEARCH_BM25_ENABLED). Off, every setting runs on ``pg`` and
    the lakebase indexes and autovacuum setting are never touched.
    """
    raw = (requested or "auto").strip()
    req = raw.lower()
    inst = frozenset(installed)
    has_lakebase = bm25_enabled and inst >= LAKEBASE_EXTENSIONS
    reason: Optional[str] = None
    if req not in VALID_ENGINES:
        reason = (
            f"SEARCH_ENGINE={raw!r} is not one of {', '.join(VALID_ENGINES)}; "
            "using the pg engine"
        )
        req = "auto"
    if req == "lakebase" and not bm25_enabled:
        reason = (
            "SEARCH_ENGINE=lakebase needs SEARCH_BM25_ENABLED (the lakebase engine serves "
            "the BM25 ranked list); using the pg engine."
        )
    elif req == "lakebase" and not has_lakebase:
        missing = ", ".join(sorted(LAKEBASE_EXTENSIONS - inst))
        reason = (
            f"SEARCH_ENGINE=lakebase but the database is missing: {missing}; "
            "using the pg engine. Enable Lakebase Search on the Lakebase project "
            "(this restarts all project computes and can't be undone) or set "
            "SEARCH_ENGINE=auto."
        )
    name = "lakebase" if (req in ("lakebase", "auto") and has_lakebase) else "pg"
    return SearchEngine(
        name=name, installed=inst, ext_schemas=dict(ext_schemas or {}),
        requested=raw.lower() or "auto", reason=reason,
    )


def _installed(db) -> dict[str, str]:
    """Installed extension -> the schema it lives in."""
    rows = db.execute(text(
        "SELECT e.extname, n.nspname FROM pg_extension e "
        "JOIN pg_namespace n ON n.oid = e.extnamespace"
    ))
    return {r[0]: r[1] for r in rows}


def _available(db) -> frozenset[str]:
    return frozenset(r[0] for r in db.execute(text("SELECT name FROM pg_available_extensions")))


def prepare_engine(
    session_factory: Callable, requested: str, *, bm25_enabled: bool = False,
    embedding_dim: int = 0,
) -> SearchEngine:
    """Create usable portable extensions, pick the engine, ensure its indexes.

    Idempotent; safe on every startup and across replicas. Missing privileges,
    unavailable extensions, or an unusable ``SEARCH_ENGINE`` degrade the engine
    (logged; the reason is recorded on the returned engine), never fail search.
    """
    with session_factory() as db:
        available = _available(db)
        installed = _installed(db)
    wanted = [e for e in PORTABLE_EXTENSIONS if e != "vector" or embedding_dim]
    if bm25_enabled and (requested or "auto").strip().lower() in ("auto", "lakebase"):
        # Only with SEARCH_BM25_ENABLED, and only once Lakebase Search is enabled on the
        # project (that switch is the irreversible step; creating the extensions is not).
        wanted += sorted(LAKEBASE_EXTENSIONS)
    for ext in wanted:
        if ext in installed or ext not in available:
            continue
        # CASCADE: lakebase_vector requires pgvector's ``vector`` extension.
        _try_ddl(
            session_factory, f"CREATE EXTENSION IF NOT EXISTS {ext} CASCADE", f"extension {ext}",
        )
    with session_factory() as db:
        installed = _installed(db)

    engine = choose_engine(requested, installed.keys(), installed, bm25_enabled=bm25_enabled)
    if engine.reason:
        logger.error("Search engine fallback: %s", engine.reason)
    if embedding_dim and not engine.has_vector:
        logger.info("pgvector not available: semantic search is off (lexical only).")
    elif embedding_dim and ensure_embedding_columns(session_factory, engine, embedding_dim):
        from dataclasses import replace
        engine = replace(engine, embedding_dim=embedding_dim)
    # (ensure_embedding_columns logs why semantic search is off otherwise)
    ensure_search_indexes(session_factory, engine)
    logger.info(
        "Search engine: %s (requested=%s; pg_trgm=%s; lakebase_text=%s; lakebase_vector=%s)",
        engine.name, requested, engine.has_trgm,
        "lakebase_text" in engine.installed, "lakebase_vector" in engine.installed,
    )
    if not engine.has_trgm:
        logger.info("pg_trgm not available: the typo-tolerant search fallback is off.")
    return engine


# Session-level advisory lock: replicas build and drop engine indexes one at a time, so
# one replica's cleanup of an invalid CONCURRENTLY build can't drop another's in-progress one.
# Advisory locks are database-wide, so every search lock is the two-key form
# ``(key, SCHEMA_LOCK_KEY_SQL)``: Ontos instances that share a database, one schema each,
# don't contend, and the replicas of one instance (same schema) still serialize. The
# reindex job takes the same pair (workflows/search_index_reindex).
SEARCH_INDEX_LOCK_KEY = 866002
# Second advisory-lock key: the schema the session works in. coalesce: current_schema()
# is NULL when no search_path schema exists, and the lock functions are strict (a NULL
# key would return NULL without taking any lock).
SCHEMA_LOCK_KEY_SQL = "hashtext(coalesce(current_schema(), ''))"


# How long startup waits for another replica's index DDL before it leaves the
# indexes to that replica (``ensure_search_indexes``).
ENSURE_INDEX_LOCK_WAIT = "120s"


@contextmanager
def _index_lock(session_factory: Callable, wait: Optional[str] = None):
    """Cross-replica lock for engine index DDL (CONCURRENTLY builds, REINDEX and their
    cleanup). It runs on an autocommit connection: a lock taken inside a transaction
    would keep a snapshot open, and CONCURRENTLY DDL on another replica waits for that.
    Without the app's statement timeout (see ``_autocommit``), so by default it waits
    as long as another replica holds the lock; ``wait`` (a Postgres interval) bounds
    the wait, after which it raises (lock_timeout)."""
    with _autocommit(session_factory) as conn:
        if wait:
            conn.execute(text("SELECT set_config('lock_timeout', :t, false)"), {"t": wait})
        conn.execute(text(f"SELECT pg_advisory_lock(:k, {SCHEMA_LOCK_KEY_SQL})"),
                     {"k": SEARCH_INDEX_LOCK_KEY})
        if wait:
            conn.execute(text("RESET lock_timeout"))
        try:
            yield
        finally:
            conn.execute(text(f"SELECT pg_advisory_unlock(:k, {SCHEMA_LOCK_KEY_SQL})"),
                         {"k": SEARCH_INDEX_LOCK_KEY})
# Added outside Alembic (pgvector is optional); alembic/env.py ignores them.
# embedding_model (#1096): the model a row was embedded with, so another model of the
# same size re-embeds it.
EMBEDDING_COLUMNS = (
    "embedding", "embedding_hash", "embedded_at", "embedding_claimed_at", "embedding_model",
)


def ensure_embedding_columns(session_factory: Callable, engine: SearchEngine, dim: int) -> bool:
    """Add the embedding columns (needs pgvector, so not in Alembic). Returns
    True when the column exists with ``dim`` dimensions.

    ``ALTER TABLE`` takes an ACCESS EXCLUSIVE lock even when every column
    already exists, and a waiting one blocks all reads behind it, so it only
    runs for missing columns and gives up quickly if the table is busy (the
    next startup retries)."""
    types = {
        "embedding": f"{engine.vec('vector')}({int(dim)})", "embedding_hash": "text",
        "embedded_at": "timestamptz", "embedding_claimed_at": "timestamptz",
        "embedding_model": "text",
    }
    try:
        with session_factory() as db:
            cols = dict(db.execute(text(
                "SELECT attname, atttypmod FROM pg_attribute "
                "WHERE attrelid = 'search_documents'::regclass AND attnum > 0 AND NOT attisdropped "
                "AND attname = ANY(:names)"
            ), {"names": list(EMBEDDING_COLUMNS)}).all())
            missing = [c for c in EMBEDDING_COLUMNS if c not in cols]
            if missing:
                db.execute(text("SET LOCAL lock_timeout = '5s'"))
                db.execute(text(
                    "ALTER TABLE search_documents "
                    + ", ".join(f"ADD COLUMN IF NOT EXISTS {c} {types[c]}" for c in missing)
                ))
                db.commit()
                cols["embedding"] = int(dim) if "embedding" in missing else cols["embedding"]
    except Exception as e:  # pragma: no cover - environment dependent
        logger.warning(
            f"Could not add the embedding columns to search_documents; "
            f"semantic search is off: {e}"
        )
        return False
    actual = cols.get("embedding")
    if int(actual) != int(dim):
        logger.error(
            f"search_documents.embedding has {actual} dimensions "
            f"but SEARCH_EMBEDDING_DIM is {dim}; "
            "semantic search is off until they match. To switch models, drop the column "
            "(ALTER TABLE search_documents DROP COLUMN embedding) and restart: every document "
            "is embedded again."
        )
        return False
    return True


def ensure_search_indexes(session_factory: Callable, engine: SearchEngine) -> None:
    """Engine-specific indexes on search_documents (Alembic only adds portable columns).

    Never raises, as the DDL steps don't: the indexes are optional for searching.
    If another replica holds the index lock longer than ENSURE_INDEX_LOCK_WAIT (a long
    CONCURRENTLY build or REINDEX), that replica is doing this work, so this one
    skips it instead of holding up its search backend."""
    try:
        with _index_lock(session_factory, wait=ENSURE_INDEX_LOCK_WAIT):
            _ensure_search_indexes(session_factory, engine)
    except Exception as e:
        logger.warning(
            f"Search indexes not checked by this replica ({type(e).__name__}): "
            "the index lock was busy or unavailable"
        )


def _ensure_search_indexes(session_factory: Callable, engine: SearchEngine) -> None:
    if engine.has_trgm:
        _try_ddl(
            session_factory,
            f"CREATE INDEX IF NOT EXISTS {TITLE_TRGM_INDEX} "
            f"ON search_documents USING gin (lower(title) {engine.trgm('gin_trgm_ops')})",
            "trigram index on search_documents.title",
        )
    if engine.has_bm25:
        for col, name in BM25_INDEXES.items():
            # CONCURRENTLY: building on a populated table must not block the
            # writes other replicas keep making to search_documents.
            _create_index_concurrently(
                session_factory, name,
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} "
                f"ON search_documents USING lakebase_bm25 ({col})",
            )
    if engine.embedding_dim:
        method = engine.vector_index_method
        name = EMBEDDING_INDEXES[method]
        _create_index_concurrently(
            session_factory, name,
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON search_documents "
            f"USING {method} (embedding {engine.vector_opclass()})",
        )
        for other_method, other in EMBEDDING_INDEXES.items():
            if other_method != method:
                try:
                    with _autocommit(session_factory) as conn:
                        conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {other}"))
                except Exception as e:  # pragma: no cover - environment dependent
                    logger.warning(f"Could not drop {other}: {e}")
    if engine.has_bm25:
        # Lakebase guidance for text-search tables: VACUUM (which refreshes BM25
        # statistics) should follow inserts at a fixed threshold, not a growing one.
        _try_ddl(
            session_factory,
            "ALTER TABLE search_documents SET (autovacuum_vacuum_insert_scale_factor = 0)",
            "autovacuum setting on search_documents",
        )


def refresh_bm25_statistics(
    session_factory: Callable, engine: Optional[SearchEngine],
) -> Dict[str, Any]:
    """Rebuild the BM25 indexes so their corpus statistics (IDF, average length)
    reflect the current rows. BM25 statistics are computed at index build time,
    so run this after a bulk load (the startup reconcile) or on a schedule.
    Returns {index: seconds}; no-op off the lakebase engine."""
    if engine is None or not engine.has_bm25:
        return {}
    out: Dict[str, Any] = {}
    with _index_lock(session_factory):
        for name in BM25_INDEXES.values():
            started = time.monotonic()
            try:
                with _autocommit(session_factory) as conn:
                    conn.execute(text(f"REINDEX INDEX CONCURRENTLY {name}"))
                out[name] = round(time.monotonic() - started, 3)
            except Exception as e:  # pragma: no cover - environment dependent
                logger.warning(f"Could not rebuild {name}: {e}")
                out[name] = None
            # An interrupted REINDEX CONCURRENTLY leaves an INVALID copy that still
            # costs a write on every upsert: <name>_ccnew before the swap, <name>_ccold
            # after it. Drop any such leftovers.
            for suffix in ("_ccnew", "_ccold"):
                _drop_invalid_indexes(session_factory, f"{name}{suffix}")
    logger.info(f"BM25 statistics refreshed: {out}")
    return out


@contextmanager
def _autocommit(session_factory: Callable):
    """A connection outside a transaction block (CONCURRENTLY DDL requires it),
    with the same connect options (pinned search_path) as the app's sessions.

    Without a statement timeout: the app's connections carry one (30 s,
    ``common/database.py``), which would cancel a CONCURRENTLY build or REINDEX
    on a large catalog (leaving an invalid index that is retried on every boot)
    and a replica's wait for the index lock. The connection goes back to the
    pool, so the timeout is restored (to its connect-time value) on the way out."""
    with session_factory() as db:
        bind = db.get_bind()
    with bind.connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        conn.execute(text("SET statement_timeout = 0"))
        try:
            yield conn
        finally:
            try:
                conn.execute(text("RESET statement_timeout"))
                conn.execute(text("RESET lock_timeout"))
            except Exception:  # pragma: no cover - a broken connection is discarded by the pool
                conn.invalidate()


def _drop_invalid_indexes(session_factory: Callable, name_prefix: str) -> List[str]:
    """Drop INVALID indexes (failed/interrupted CONCURRENTLY builds) in the current
    schema whose name starts with ``name_prefix``. Returns the dropped names.
    A prefix match, not LIKE: ``_`` in index names is a wildcard in LIKE."""
    dropped: List[str] = []
    try:
        with _autocommit(session_factory) as conn:
            names = [r[0] for r in conn.execute(text(
                "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = current_schema() AND NOT i.indisvalid "
                "AND left(c.relname, length(:p)) = :p"
            ), {"p": name_prefix})]
            for name in names:
                conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_qident(name)}"))
                dropped.append(name)
    except Exception as e:  # pragma: no cover - environment dependent
        logger.warning(f"Could not clean up invalid indexes starting with {name_prefix}: {e}")
    if dropped:
        logger.warning(f"Dropped invalid search indexes: {dropped}")
    return dropped


def _create_index_concurrently(session_factory: Callable, name: str, ddl: str) -> None:
    """``CREATE INDEX CONCURRENTLY IF NOT EXISTS`` that heals a previous failed
    build: such a build leaves an INVALID index under the same name, which
    IF NOT EXISTS would otherwise skip forever."""
    _drop_invalid_indexes(session_factory, name)
    try:
        with _autocommit(session_factory) as conn:
            conn.execute(text(ddl))
    except Exception as e:  # pragma: no cover - environment dependent
        logger.warning(f"Could not create index {name}: {e}")
        _drop_invalid_indexes(session_factory, name)


def _try_ddl(session_factory: Callable, sql: str, what: str) -> None:
    """Run one DDL statement in its own transaction; log and continue on failure
    (insufficient privilege, a concurrent replica creating the same object)."""
    try:
        with session_factory() as db:
            db.execute(text(sql))
            db.commit()
    except Exception as e:  # pragma: no cover - environment dependent
        logger.warning(f"Could not create {what}: {e}")
