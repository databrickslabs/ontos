from __future__ import annotations # Ensure forward references work
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Iterable, Set, TYPE_CHECKING
import copy
import re
import threading
import types
from datetime import datetime, timezone

# Import Search Interfaces
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
# Import Permission Checker and Feature Access Level
if TYPE_CHECKING:
    from src.common.authorization import PermissionChecker
# Import AuthorizationManager and UserInfo
from src.controller.authorization_manager import AuthorizationManager
from src.models.users import UserInfo
from src.common.features import FeatureAccessLevel
# Import search configuration
from src.common.search_config_loader import get_search_config_loader, SearchConfigLoader
from src.models.search_config import (
    SearchConfig,
    FieldConfig,
    MatchType,
    SortField,
)
# Shared, tokenized scoring core (single source of truth for match logic).
from src.controller import search_scoring
from src.controller.search_backend import create_backend, PostgresBackend, _is_connectivity_error

from src.common.logging import get_logger
logger = get_logger(__name__)

# Assets follow their own read rule in search (``SearchManager._apply_asset_visibility``).
ASSETS_FEATURE_ID = "assets"
ASSET_ENTITY_TYPE = "asset"
# Assets are indexed as ``asset::<id>``, typed ``asset-<asset type>``.
ASSET_ITEM_PREFIX = "asset::"
ASSET_TYPE_PREFIX = "asset-"


@dataclass
class SearchMatch:
    """Represents a search match with scoring information."""
    item: SearchIndexItem
    matched_field: str          # Which field matched (title, description, tags, etc.)
    field_priority: int         # Priority of the matched field (lower = better)
    boost_score: float          # Boost score from the field config
    match_quality: float        # Quality of the match (1.0 = exact, 0.5 = partial, etc.)
    
    @property
    def total_score(self) -> float:
        """Calculate total score for ranking."""
        return self.boost_score * self.match_quality


# Objects from these packages are shared infrastructure (drivers, SDK clients, loggers):
# they are never copied, and the session references they hold are not rebound.
_NO_REBIND_MODULES = ("sqlalchemy", "databricks", "pydantic", "threading", "logging", "requests", "httpx")


def _rebindable(value) -> bool:
    cls = type(value)
    return (
        hasattr(value, "__dict__")
        and not isinstance(value, (type, types.ModuleType, types.FunctionType, types.MethodType))
        and not cls.__module__.startswith(_NO_REBIND_MODULES)
    )


def _rebind_sessions(obj, old, new, memo: dict):
    """Copy ``obj`` and the app objects reachable through its attributes, replacing
    every reference to the session ``old`` with ``new``. The originals are untouched.
    ``memo`` keeps shared and cyclic references pointing at one copy each."""
    key = id(obj)
    if key in memo:
        return memo[key]
    clone = copy.copy(obj)
    memo[key] = clone
    for name, value in list(vars(obj).items()):
        if value is old:
            setattr(clone, name, new)
        elif _rebindable(value):
            setattr(clone, name, _rebind_sessions(value, old, new, memo))
    return clone


class SearchManager:
    def __init__(
        self,
        searchable_managers: Iterable[SearchableAsset],
        config_loader: Optional[SearchConfigLoader] = None,
        *,
        probe: Optional[Callable[[], Any]] = None,
        wait: Optional[Callable[[float], bool]] = None,
        startup_retry_delays: Iterable[float] = (1.0, 3.0),
        reprobe_base_seconds: float = 30.0,
        reprobe_max_seconds: float = 300.0,
        supervise: bool = True,
    ):
        """
        Initialize search manager with a collection of pre-instantiated searchable asset managers.
        
        Args:
            searchable_managers: Iterable of managers implementing SearchableAsset
            config_loader: Optional SearchConfigLoader instance. Uses global loader if not provided.
        """
        self.searchable_managers = list(searchable_managers)
        self.index: List[SearchIndexItem] = []
        self._config_loader = config_loader or get_search_config_loader()

        # Choose the backend from settings ("memory" default, "postgres" = DB-backed FTS).
        engine_name, trgm_threshold = "auto", 0.45
        try:
            from src.common.config import get_settings
            settings = get_settings()
            backend_name = settings.SEARCH_BACKEND
            engine_name = settings.SEARCH_ENGINE
            trgm_threshold = settings.SEARCH_TRGM_THRESHOLD
        except Exception:
            backend_name = "memory"
        self._backend_requested = (backend_name or "memory").strip().lower()
        self._engine_requested = (engine_name or "auto").strip().lower() or "auto"
        self._engine_name = engine_name
        self._trgm_threshold = trgm_threshold

        # Recovery state: probe injection and timing are parameters so tests never sleep.
        self._stop = threading.Event()
        self._bg_lock = threading.Lock()        # at most one recovery task at a time
        self._bg_active = False
        self._supervise_enabled = supervise
        self._write_lock = threading.RLock()    # writes and backend switches are serialized
        self._wait: Callable[[float], bool] = wait if wait is not None else self._stop.wait
        self._probe: Callable[[], Any] = probe if probe is not None else self._probe_postgres
        self._startup_retry_delays = tuple(startup_retry_delays)
        self._reprobe_base = float(reprobe_base_seconds)
        self._reprobe_max = float(reprobe_max_seconds)
        self._probe_last_at: Optional[str] = None
        self._probe_last_outcome: Optional[str] = None
        self._last_failure: Optional[str] = None
        self._backend_fallback_reason: Optional[str] = None

        if self._backend_requested == "postgres":
            # Engine detection + engine-specific indexes, before the backfill below.
            backend, error = self._probe_with_retries()
            if backend is not None:
                self._backend = backend
            else:
                # The database can't serve search: keep search working in memory.
                self._backend_fallback_reason = (
                    f"Postgres search backend not usable ({error}); using the in-memory backend"
                )
                logger.error(f"Search falls back to the in-memory backend: {self._backend_fallback_reason}")
                self._backend = create_backend(self, "memory", engine_name, trgm_threshold)
        else:
            self._backend = create_backend(self, backend_name, engine_name, trgm_threshold)

        logger.info(
            f"SearchManager initialized with {len(self.searchable_managers)} managers "
            f"(backend={backend_name})."
        )

        self.build_index() # Build index after receiving managers

        if self._backend_requested == "postgres" and self._uses_postgres() is False:
            # Memory fallback: re-probe Postgres in the background until it can serve.
            self._start_background(lambda: self._reprobe_until_recovered(self._wait))

    @property
    def backend(self):
        """The active SearchBackend (InMemory or Postgres)."""
        return self._backend

    def search_status(self) -> Dict[str, Any]:
        """Requested vs active backend and engine, with the reason for any fallback.

        Reported on ``/api/health`` and the Settings > Search page.
        """
        status = dict(self._backend.status())
        status["backend_requested"] = self._backend_requested
        status["engine_requested"] = status.get("engine_requested") or self._engine_requested
        reasons = [r for r in (self._backend_fallback_reason, status.get("reason")) if r]
        status["reason"] = "; ".join(reasons) or None
        status["probe_last_at"] = self._probe_last_at
        status["probe_last_outcome"] = self._probe_last_outcome
        return status

    def _uses_postgres(self) -> bool:
        return isinstance(self._backend, PostgresBackend)

    @property
    def config(self) -> SearchConfig:
        """Get the current search configuration (with hot-reload support)."""
        return self._config_loader.load()

    def _is_item_enabled(self, item: SearchIndexItem) -> bool:
        """Check whether an item passes feature_id and config-enabled checks."""
        if not hasattr(item, 'feature_id') or not item.feature_id:
            return False
        config = self.config
        asset_config = config.asset_types.get(item.type)
        if not asset_config and item.type.startswith("asset-"):
            asset_config = config.asset_types.get("asset")
        if asset_config and not asset_config.enabled:
            return False
        return True

    def _is_item_indexable(self, item: SearchIndexItem, uses_postgres: bool) -> bool:
        """Whether to store the item in the active index.

        The Postgres backend stores items of disabled asset types too and
        excludes them at query time, so toggling a type in Settings applies on
        the next query in both directions without a rebuild.
        """
        if uses_postgres:
            return bool(getattr(item, 'feature_id', None))
        return self._is_item_enabled(item)

    def _collect_items(
        self, uses_postgres: bool, strict: bool = False, isolated: bool = False,
    ) -> List[SearchIndexItem]:
        """Items of every searchable manager that belong in the index.

        ``strict``: a manager that fails because the database is unreachable raises
        instead of being skipped, so a destructive rebuild never replaces the table
        with a partial list. Other failures (a bug in one manager) are logged and
        skipped, as before; that manager's rows stay missing until it works again.

        ``isolated`` (background reconcile and re-probe): the managers read through
        a session of this call, opened and closed here. Each manager's shared
        ``_db`` is never used from another thread; SQLAlchemy sessions aren't
        thread-safe, and request threads keep using the shared one.
        """
        if not isolated:
            return self._gather(self.searchable_managers, uses_postgres, strict)
        from src.common.database import get_db_session
        with get_db_session() as session:
            sources = [self._bound_to_session(m, session) for m in self.searchable_managers]
            return self._gather(sources, uses_postgres, strict)

    @staticmethod
    def _bound_to_session(manager, session):
        """A copy of ``manager`` and of the app objects it references, with every
        reference to its shared session replaced by ``session``. The shared objects
        are not modified."""
        if getattr(manager, "_db", None) is None:
            return manager
        return _rebind_sessions(manager, manager._db, session, {})

    def _gather(self, sources, uses_postgres: bool, strict: bool) -> List[SearchIndexItem]:
        items: List[SearchIndexItem] = []
        for manager in sources:
            manager_name = manager.__class__.__name__
            try:
                for item in manager.get_search_index_items():
                    if not self._is_item_indexable(item, uses_postgres):
                        logger.debug(f"Skipping item {item.id} from {manager_name} (disabled or missing feature_id)")
                        continue
                    items.append(item)
            except Exception as e:
                # The database itself is gone: never rebuild from a partial list.
                if strict and _is_connectivity_error(e):
                    raise
                logger.error(f"Failed to get search items from {manager_name}: {e}", exc_info=True)
        return items

    def build_index(self):
        """Builds or rebuilds the search index by querying searchable managers."""
        with self._write_lock:
            logger.info(f"Building search index from {len(self.searchable_managers)} managers...")
            uses_postgres = self._uses_postgres()
            try:
                items = self._collect_items(uses_postgres, strict=uses_postgres)
            except Exception as e:
                logger.error(f"Search index not rebuilt (a source failed; table left as is): {e}")
                return
            self.index = items
            logger.info(f"Search index build complete. Total items: {len(self.index)}")

            # Postgres backend: backfill the search_documents table, then drop the
            # in-memory copy so search RAM is O(1) rather than O(entities).
            if uses_postgres:
                try:
                    self._backend.rebuild(self.index)
                except Exception as e:
                    logger.error(f"Failed to backfill search_documents: {e}", exc_info=True)
                    self._backend._report_failure(e)
                self.index = []

    def upsert_item(self, item: SearchIndexItem) -> None:
        """Insert or update a single item in the active backend's index."""
        with self._write_lock:
            if not self._is_item_indexable(item, self._uses_postgres()):
                logger.debug(f"upsert_item: skipping {item.id} (disabled or missing feature_id)")
                # A now-disabled item should also be removed if present.
                self._backend.remove(item.id)
                return
            self._backend.upsert([item])

    def upsert_items(self, items: List[SearchIndexItem]) -> None:
        """Insert or update several items in one backend call; disabled items are removed."""
        enabled: List[SearchIndexItem] = []
        with self._write_lock:
            uses_postgres = self._uses_postgres()
            for item in items:
                if self._is_item_indexable(item, uses_postgres):
                    enabled.append(item)
                else:
                    self._backend.remove(item.id)
            if enabled:
                self._backend.upsert(enabled)

    def remove_item(self, item_id: str) -> None:
        """Remove an item from the active backend's index. No-op if not found."""
        with self._write_lock:
            self._backend.remove(item_id)

    # --- Postgres availability: bounded retry, memory fallback, background re-probe ---

    def _probe_postgres(self):
        """One probe of the Postgres backend (engine detection, indexes). Raises on failure."""
        backend = create_backend(self, "postgres", self._engine_name, self._trgm_threshold)
        backend.prepare()
        if backend.unusable_reason:
            raise RuntimeError(backend.unusable_reason)
        return backend

    def _record_probe(self, ok: bool, error: Optional[str]) -> None:
        self._probe_last_at = datetime.now(timezone.utc).isoformat()
        self._probe_last_outcome = "ok" if ok else f"failed: {error}"

    def _probe_with_retries(self):
        """The first attempt, then one retry per startup delay. Returns (backend, error)."""
        error: Optional[str] = None
        for delay in (0.0,) + self._startup_retry_delays:
            if delay and self._wait(delay):
                return None, "stopped"
            try:
                backend = self._probe()
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
                logger.warning(f"Postgres search probe failed: {error}")
                self._record_probe(False, error)
                continue
            self._record_probe(True, None)
            return backend, None
        return None, error

    def _fall_back_to_memory(self, error: str) -> None:
        """Serve from memory. The index is filled before the backend swap, so a request
        never sees the memory backend with an empty index."""
        with self._write_lock:
            self._backend_fallback_reason = (
                f"Postgres search backend not usable ({error}); using the in-memory backend"
            )
            logger.error(f"Search falls back to the in-memory backend: {error}")
            try:
                self.index = self._collect_items(uses_postgres=False, isolated=True)
            except Exception as e:
                # Session open/commit can fail while the database is down. Install the
                # memory backend anyway; it fills when the sources can read again.
                logger.error(f"Memory index could not be filled from the sources: {e}")
                self.index = []
            self._backend = create_backend(self, "memory", self._engine_name, self._trgm_threshold)

    def _switch_to_postgres(self, backend) -> bool:
        """Full reconcile into search_documents, then serve from Postgres.

        Writes are held off (write lock) while the table is rebuilt from the managers'
        current state, and the rebuild holds the advisory lock. Writes made while this
        replica was on memory never reached the table, so a stale-row sweep alone
        would not be enough. A failing source aborts the switch (no partial rebuild).
        """
        with self._write_lock:
            try:
                items = self._collect_items(uses_postgres=True, strict=True, isolated=True)
                backend.rebuild(items)
            except Exception as e:
                error = f"resync failed: {type(e).__name__}: {e}"
                logger.error(f"Switch back to Postgres aborted: {error}")
                self._record_probe(False, error)
                return False
            self._backend = backend
            self.index = []
            self._backend_fallback_reason = None
            self._last_failure = None
            self._record_probe(True, None)
        logger.info(f"Search switched back to Postgres ({len(items)} items reconciled).")
        return True

    def _reprobe_until_recovered(self, wait: Callable[[float], bool]) -> bool:
        """Memory fallback: re-probe Postgres with exponential backoff (base, doubling,
        capped at max) until it can serve again. Returns False if stopped first."""
        delay = self._reprobe_base
        while True:
            if wait(delay):
                return False
            try:
                backend = self._probe()
            except Exception as e:
                self._record_probe(False, f"{type(e).__name__}: {e}")
                delay = min(delay * 2, self._reprobe_max)
                continue
            if self._switch_to_postgres(backend):
                return True
            delay = min(delay * 2, self._reprobe_max)

    def _recover_from_postgres_failure(self) -> None:
        """The active Postgres backend reported a connectivity failure: the same bounded
        retry as startup, then memory fallback, then the background re-probe."""
        error = self._last_failure or "backend failed"
        backend, why = self._probe_with_retries()
        if backend is not None and self._switch_to_postgres(backend):
            return
        if why == "stopped":
            return
        self._fall_back_to_memory(why or error)
        self._reprobe_until_recovered(self._wait)

    def _postgres_failed(self, backend, exc: BaseException) -> None:
        """Called from request and write threads: starts one recovery task, never blocks."""
        if backend is not self._backend:
            return  # a backend we already left
        self._last_failure = f"{type(exc).__name__}: {exc}"
        logger.error(f"Postgres search backend failed: {self._last_failure}")
        self._start_background(self._recover_from_postgres_failure)

    def _start_background(self, task: Callable[[], Any]) -> None:
        """Run ``task`` on a daemon thread; at most one such task is active at a time.

        Nothing runs while Postgres serves normally: recovery starts on a failure, and
        the re-probe starts on the memory fallback. Both end when the task returns.
        """
        if not self._supervise_enabled or self._stop.is_set():
            return
        with self._bg_lock:
            if self._bg_active:
                return
            self._bg_active = True

        def run() -> None:
            try:
                task()
            except Exception:
                logger.exception("Search recovery task failed")
            finally:
                with self._bg_lock:
                    self._bg_active = False

        threading.Thread(target=run, name="search-backend-recovery", daemon=True).start()

    def stop(self) -> None:
        """Stop background recovery (called on shutdown and when a manager is replaced).
        Running tasks end at their next wait."""
        self._stop.set()

    # --- in-memory index mutation used by InMemoryBackend ---
    def _index_upsert_local(self, item: SearchIndexItem) -> None:
        for i, existing in enumerate(self.index):
            if existing.id == item.id:
                self.index[i] = item
                logger.debug(f"Search index: updated {item.id}")
                return
        self.index.append(item)
        logger.debug(f"Search index: added {item.id}")

    def _index_remove_local(self, item_id: str) -> None:
        for i, existing in enumerate(self.index):
            if existing.id == item_id:
                self.index.pop(i)
                logger.debug(f"Search index: removed {item_id}")
                return
        logger.debug(f"Search index: {item_id} not found for removal")

    def search(
        self, 
        query: str, 
        auth_manager: AuthorizationManager, 
        user: UserInfo, 
        team_role_override: Optional[str] = None,
        effective_permissions: Optional[Dict[str, FeatureAccessLevel]] = None,
        types: Optional[Iterable[str]] = None,
    ) -> List[SearchIndexItem]:
        """
        Performs a configurable search on indexed items.
        
        Uses search configuration to determine:
        - Which fields to search (based on indexed flag)
        - How to match (prefix, substring, exact, fuzzy)
        - How to rank results (by field priority, then boost score)
        
        Supports special query prefixes:
        - tag:namespace/tagname - Filter by exact tag match
        - tag:namespace - Filter by namespace prefix (matches all tags in namespace)
        
        Results are filtered by user permissions.
        
        Args:
            query: The search query string
            auth_manager: AuthorizationManager for permission checking
            user: Current user info
            team_role_override: Optional team role override
            effective_permissions: The user's resolved permissions
                (``resolve_effective_permissions``). When given, they're used as
                they are and ``team_role_override`` is ignored.
            types: Keep only items of these index types. Applied to the candidates
                before the candidate limit, in every backend; permission filtering
                is unchanged.
            
        Returns:
            List of matching SearchIndexItem, sorted by relevance
        """
        if not query:
            return []

        query_stripped = query.strip()
        if not query_stripped:
            return []

        # Postgres backend: candidates come from the DB (ranked), then the SAME
        # per-item permission check is applied in Python — no auth logic in SQL.
        if self._uses_postgres():
            return self._search_postgres(
                query_stripped, auth_manager, user, team_role_override, effective_permissions,
                types,
            )

        config = self.config
        matches: List[SearchMatch] = []
        
        # Check for tag: prefix filter
        if query_stripped.lower().startswith('tag:'):
            tag_pattern = query_stripped[4:].strip()  # Extract pattern after 'tag:'
            matches = self._filter_by_tag(tag_pattern, config)
            if types is not None:
                wanted = set(types)
                matches = [m for m in matches if m.item.type in wanted]
        else:
            # Normal search: tokenized scoring via the shared scorer, then wrapped
            # in SearchMatch so downstream permission-filtering and ranking are unchanged.
            candidates = self.index
            if types is not None:
                wanted = set(types)
                candidates = [i for i in candidates if i.type in wanted]
            for scored in search_scoring.score_and_rank(candidates, query_stripped, config):
                matches.append(SearchMatch(
                    item=scored.item,
                    matched_field="",
                    field_priority=scored.field_priority,
                    boost_score=scored.total_score,
                    match_quality=1.0,
                ))

        # Filter based on permissions using AuthorizationManager. Resolved permissions
        # also cover email and team roles, so only the group-based fallback needs groups.
        if effective_permissions is None and not user.groups:
             logger.warning(f"User {user.username} has no groups, returning empty search results.")
             return []
             
        filtered_matches: List[SearchMatch] = []
        try:
             if effective_permissions is None:
                 effective_permissions = auth_manager.get_user_effective_permissions(user.groups, team_role_override)
             for match in matches:
                 if auth_manager.has_permission(effective_permissions, match.item.feature_id, FeatureAccessLevel.READ_ONLY):
                     filtered_matches.append(match)
        except Exception as e:
            logger.error(f"Error checking permissions during search for user {user.username}: {e}", exc_info=True)
            return []

        # Sort results based on ranking configuration
        sorted_matches = self._sort_matches(filtered_matches, config)

        # Extract items from matches
        results = [m.item for m in sorted_matches]

        # Project search leaks names the list hides (same feature permission, but
        # the list filters by team-domain membership). Apply the same visibility
        # here so search isn't a side-channel (#919 review).
        results = self._apply_entity_read_rules(results, auth_manager, effective_permissions, user)
        results = self._apply_project_visibility(results, user)
        results = self._apply_asset_visibility(results, auth_manager, effective_permissions)

        logger.info(
            f"Search for '{query}' returned {len(results)} results "
            f"after permission filtering for user {user.username}."
        )
        return results

    def _search_postgres(
        self,
        query: str,
        auth_manager: AuthorizationManager,
        user: UserInfo,
        team_role_override: Optional[str],
        effective_permissions: Optional[Dict[str, FeatureAccessLevel]] = None,
        types: Optional[Iterable[str]] = None,
    ) -> List[SearchIndexItem]:
        """REST search via the Postgres backend: DB-ranked candidates, then the
        existing per-item permission filter (reused verbatim — no SQL auth)."""
        REST_CANDIDATE_LIMIT = 200
        candidates = self._backend.search_items(query, limit=REST_CANDIDATE_LIMIT, types=types)

        if effective_permissions is None and not user.groups:
            logger.warning(f"User {user.username} has no groups, returning empty search results.")
            return []
        try:
            if effective_permissions is None:
                effective_permissions = auth_manager.get_user_effective_permissions(
                    user.groups, team_role_override
                )
        except Exception as e:
            logger.error(f"Error checking permissions during search for user {user.username}: {e}", exc_info=True)
            return []

        results = [
            item for item in candidates
            if auth_manager.has_permission(effective_permissions, item.feature_id, FeatureAccessLevel.READ_ONLY)
        ]
        results = self._apply_entity_read_rules(results, auth_manager, effective_permissions, user)
        results = self._apply_project_visibility(results, user)
        results = self._apply_asset_visibility(results, auth_manager, effective_permissions)
        logger.info(
            f"Postgres search for '{query}' returned {len(results)} results "
            f"after permission filtering for user {user.username}."
        )
        return results

    def known_types(self) -> set:
        """Index types a REST ``types`` filter may name: the configured asset types plus
        the types that currently have documents."""
        known = set(self.config.asset_types.keys())
        try:
            known.update(self._backend.indexed_types())
        except Exception as e:
            logger.warning(f"Could not list indexed search types: {e}")
        return known

    def _apply_project_visibility(self, results: List[SearchIndexItem], user: UserInfo) -> List[SearchIndexItem]:
        """Hide `project::` items the caller cannot see on the list page.

        Project list filters by team-domain membership, but search only filters by
        feature permission — so without this post-filter a user with ``projects:
        READ_ONLY`` could discover project names/descriptions their list hides
        (#919 review). Resolves project ids once and delegates the membership
        check to ProjectsManager so the same predicate runs in both places.
        """
        project_ids = [item.id.split("::", 1)[1] for item in results
                       if getattr(item, 'type', '') == 'project' and '::' in (item.id or '')]
        if not project_ids:
            return results
        projects_manager = next(
            (m for m in self.searchable_managers if m.__class__.__name__ == 'ProjectsManager'),
            None,
        )
        if projects_manager is None:
            return results
        try:
            from src.common.database import get_session_factory
            from src.common.authorization import is_user_admin
            from src.common.config import get_settings
            session_factory = get_session_factory()
            if not session_factory:
                return results
            # Mirror the list route (projects_routes.py) exactly: configured admin
            # groups from APP_ADMIN_DEFAULT_GROUPS via is_user_admin — not a substring
            # match, which would misclassify e.g. a `billing-admin-viewers` group as
            # admin and skip the visibility filter entirely (#919 re-review).
            is_admin = is_user_admin(user.groups or [], get_settings())
            with session_factory() as db:
                visible = projects_manager.visible_project_ids(
                    db, project_ids,
                    user_identifier=user.email,
                    user_groups=user.groups or [],
                    is_admin=is_admin,
                )
        except Exception as e:
            logger.warning(f"Project visibility post-filter failed; dropping project results: {e}")
            visible = set()
        return [
            item for item in results
            if getattr(item, 'type', '') != 'project'
            or ('::' in (item.id or '') and item.id.split('::', 1)[1] in visible)
        ]

    @staticmethod
    def asset_of_item(item: SearchIndexItem) -> Optional[str]:
        """The id of the asset whose read rule applies to an index item, or None.

        An asset (``asset::<id>``), and an item stored on an asset, such as a
        document imported for it (``extra_data.entity_type`` is ``asset``, in any
        casing): its text is the asset's data.
        """
        item_id = getattr(item, 'id', '') or ''
        if item_id.startswith(ASSET_ITEM_PREFIX):
            return item_id[len(ASSET_ITEM_PREFIX):]
        extra = getattr(item, 'extra_data', None) or {}
        if str(extra.get('entity_type') or '').strip().lower() == ASSET_ENTITY_TYPE:
            return str(extra.get('entity_id'))
        return None

    def _manager_of(self, cls):
        return next((m for m in self.searchable_managers if isinstance(m, cls)), None)

    def readable_asset_ids(self, db, *, data_products_manager=None) -> Set[str]:
        """Ids of the assets a user without ``assets`` READ_WRITE may read.

        The rule of ``GET /api/assets/{id}`` (``AssetsManager.resolve_accessible_asset_ids``):
        the assets linked to a published Data Product or its output ports. One
        lookup for all the assets of a result set. Fails closed: without the
        managers, or when the lookup raises, no asset is readable.
        """
        from src.controller.assets_manager import AssetsManager
        from src.controller.data_products_manager import DataProductsManager

        assets_manager = self._manager_of(AssetsManager)
        products = data_products_manager or self._manager_of(DataProductsManager)
        if assets_manager is None or products is None:
            logger.warning("Asset read rule unavailable in search; leaving out asset results")
            return set()
        try:
            ids = assets_manager.resolve_accessible_asset_ids(
                db, data_products_manager=products, is_admin=False,
            )
        except Exception:
            logger.exception("Asset read rule failed in search; leaving out asset results")
            return set()
        return {str(i) for i in ids or []}

    def _apply_asset_visibility(
        self,
        results: List[SearchIndexItem],
        auth_manager: AuthorizationManager,
        effective_permissions: Optional[Dict[str, FeatureAccessLevel]],
    ) -> List[SearchIndexItem]:
        """Leave out assets, and items stored on assets, the user may not read.

        ``assets`` READ_WRITE reads every asset; others only the assets of the
        asset read rule (``readable_asset_ids``), as ``GET /api/assets/{id}`` and
        the asset's documents route. Otherwise the feature check alone would
        hand the full text of an asset's imported documents to every ``assets``
        reader. Fails closed.
        """
        if not any(self.asset_of_item(item) is not None for item in results):
            return results
        try:
            reads_every_asset = effective_permissions is not None and auth_manager.has_permission(
                effective_permissions, ASSETS_FEATURE_ID, FeatureAccessLevel.READ_WRITE,
            )
        except Exception:
            logger.exception("Assets permission check failed in search; leaving out asset results")
            reads_every_asset = False
        if reads_every_asset:
            return results
        readable: Set[str] = set()
        try:
            from src.common.database import get_session_factory
            session_factory = get_session_factory()
            if session_factory:
                with session_factory() as db:
                    readable = self.readable_asset_ids(db)
        except Exception:
            logger.exception("Asset read rule failed in search; leaving out asset results")
            readable = set()
        return [
            item for item in results
            if (asset_id := self.asset_of_item(item)) is None or asset_id in readable
        ]

    def query_index(
        self,
        query: str,
        *,
        type_filter: Optional[str] = None,
        filters: Optional[Dict[str, Optional[str]]] = None,
        limit: int = 25,
        offset: int = 0,
        include_facets: bool = True,
        fields: Optional[List[str]] = None,
        allowed_ids_by_type: Optional[Dict[str, Iterable[str]]] = None,
        allowed_features: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """MCP entry point: paginated/faceted search via the active backend.

        The caller's rules come in as arguments (the assistant tools pass the
        read rules, ``src.tools.read_access``). Returns the
        ``search_scoring.search_index`` result shape regardless of backend.
        ``allowed_features`` keeps only rows of those features.

        ``include_facets=False`` saves the facet-computation pass when the
        caller only wants records. ``fields=[...]`` narrows each result row to
        the requested keys (plus ``id``) so "then fetch details" flows don't
        pay for description/tags/owner they won't use. ``allowed_ids_by_type``
        (index type -> the only index ids kept for that type, e.g. the products
        the caller may read) applies before pagination and facets.
        """
        return self._backend.search(
            query, type_filter=type_filter, filters=filters,
            limit=limit, offset=offset, include_facets=include_facets, fields=fields,
            allowed_ids_by_type=allowed_ids_by_type,
            allowed_features=allowed_features,
        )

    def match_ids(
        self,
        query: str,
        *,
        type_filter: Optional[str] = None,
        filters: Optional[Dict[str, Optional[str]]] = None,
        allowed_ids_by_type: Optional[Dict[str, Iterable[str]]] = None,
    ) -> List[str]:
        """Index ids ``query_index`` would match with the same arguments, unpaginated.

        Lets a caller pick among the matching rows (e.g. one version per family)
        before the real, paginated search.
        """
        return self._backend.match_ids(
            query, type_filter=type_filter, filters=filters,
            allowed_ids_by_type=allowed_ids_by_type,
        )

    def _filter_by_tag(
        self,
        tag_pattern: str,
        config: SearchConfig
    ) -> List[SearchMatch]:
        """
        Filter indexed items by tag pattern.
        
        Supports:
        - Exact match: tag:namespace/tagname - matches items with exactly that tag
        - Namespace prefix: tag:namespace - matches all items with tags starting with 'namespace/'
        
        Args:
            tag_pattern: The tag pattern to match (e.g., 'finance/pii' or 'finance')
            config: Search configuration
            
        Returns:
            List of SearchMatch for items that have matching tags
        """
        matches: List[SearchMatch] = []
        pattern_lower = tag_pattern.lower()
        
        # Determine if this is an exact match or prefix match
        # If pattern contains '/', it's an exact match; otherwise prefix match
        is_exact_match = '/' in pattern_lower
        
        for item in self.index:
            if not item.tags:
                continue
            
            # Check if any tag matches the pattern
            tag_matched = False
            for tag in item.tags:
                tag_lower = str(tag).lower()
                
                if is_exact_match:
                    # Exact match: pattern must equal the tag
                    if tag_lower == pattern_lower:
                        tag_matched = True
                        break
                else:
                    # Prefix match: tag must start with pattern + '/'
                    # e.g., pattern 'finance' matches 'finance/pii', 'finance/sensitive'
                    if tag_lower.startswith(pattern_lower + '/') or tag_lower == pattern_lower:
                        tag_matched = True
                        break
            
            if tag_matched:
                # Get the tags field config for scoring
                field_configs = config.get_all_field_configs(item.type)
                tags_config = field_configs.get('tags')
                
                matches.append(SearchMatch(
                    item=item,
                    matched_field='tags',
                    field_priority=tags_config.priority if tags_config else 10,
                    boost_score=tags_config.boost if tags_config else 1.0,
                    match_quality=1.0,  # Exact tag matches get full quality
                ))
        
        return matches

    def _find_best_match(
        self, 
        item: SearchIndexItem, 
        query: str, 
        config: SearchConfig
    ) -> Optional[SearchMatch]:
        """
        Find the best matching field for an item.
        
        Returns the match with the lowest priority (highest importance) if multiple fields match.
        """
        best_match: Optional[SearchMatch] = None
        
        # Get all field configs for this asset type
        field_configs = config.get_all_field_configs(item.type)
        
        # Check each configured field
        for field_name, field_config in field_configs.items():
            if not field_config.indexed:
                continue
            
            # Get the field value
            value = self._get_field_value(item, field_name)
            if value is None:
                continue
            
            # Check if this field matches
            match_quality = self._check_match(value, query, field_config.match_type)
            if match_quality > 0:
                match = SearchMatch(
                    item=item,
                    matched_field=field_name,
                    field_priority=field_config.priority,
                    boost_score=field_config.boost,
                    match_quality=match_quality,
                )
                
                # Keep the best match (lowest priority = highest importance)
                if best_match is None or match.field_priority < best_match.field_priority:
                    best_match = match
                elif match.field_priority == best_match.field_priority:
                    # Same priority, prefer higher boost score
                    if match.total_score > best_match.total_score:
                        best_match = match
        
        return best_match

    def _get_field_value(self, item: SearchIndexItem, field_name: str) -> Optional[str]:
        """Get the value of a field from a SearchIndexItem (delegates to the shared scorer)."""
        return search_scoring.get_field_value(item, field_name)

    def _check_match(self, value: str, query: str, match_type: MatchType) -> float:
        """Check how well a query matches a value (delegates to the shared scorer)."""
        return search_scoring.check_match(value, query, match_type)

    def _fuzzy_match(self, value: str, query: str) -> float:
        """Fuzzy match score in [0, 1] (delegates to the shared scorer)."""
        return search_scoring.fuzzy_match(value, query)

    def _sort_matches(self, matches: List[SearchMatch], config: SearchConfig) -> List[SearchMatch]:
        """
        Sort matches according to ranking configuration.
        """
        ranking = config.ranking
        
        def sort_key(match: SearchMatch) -> tuple:
            """Generate sort key based on ranking config."""
            keys = []
            
            for sort_field in [ranking.primary_sort, ranking.secondary_sort, ranking.tertiary_sort]:
                if sort_field == SortField.MATCH_PRIORITY:
                    keys.append(match.field_priority)  # Lower is better
                elif sort_field == SortField.BOOST_SCORE:
                    keys.append(-match.total_score)  # Higher is better (negate for ascending sort)
                elif sort_field == SortField.TITLE_ASC:
                    keys.append(match.item.title.lower() if match.item.title else "")
                elif sort_field == SortField.TITLE_DESC:
                    # Reverse by using a tuple that inverts string comparison
                    keys.append(tuple(-ord(c) for c in (match.item.title.lower() if match.item.title else "")))
            
            return tuple(keys)
        
        return sorted(matches, key=sort_key)

    def reload_config(self) -> None:
        """Force reload the search configuration from disk."""
        self._config_loader.load(force_reload=True)
        logger.info("Search configuration reloaded")

    def get_config(self) -> SearchConfig:
        """Get the current search configuration."""
        return self.config

    def _apply_entity_read_rules(self, results, auth_manager, effective_permissions, user):
        """Leave out products and contracts the caller can't read by id (drafts...)."""
        from src.common.app_state import get_app_state_manager
        from src.common.search_entity_visibility import apply_entity_read_rules
        from src.controller.data_contracts_manager import DataContractsManager

        return apply_entity_read_rules(
            results, auth_manager, effective_permissions, user,
            contracts_manager=self._manager_of(DataContractsManager),
            notifications_manager=get_app_state_manager('notifications_manager'),
        )
