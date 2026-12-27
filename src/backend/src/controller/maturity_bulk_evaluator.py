"""Bulk maturity evaluation of table and view assets.

A run selects the table and view assets of a scope (catalog, schema and asset types),
evaluates each one with the per-asset evaluator (``MaturityEvaluator``, persisted) in
batches, with a bounded number of worker threads, and keeps progress and a summary.

- Idempotent: an asset whose latest snapshot is at or after the run's start was already
  evaluated since the run started (a retry, a double request), and is skipped with a
  counted reason. A level change is logged and fires ON_MATURITY_CHANGE as for any
  evaluation.
- Errors are counted and coded (``maturity_bulk_evaluation_failed``); the exception text
  goes to the server log only. When Unity Catalog refuses the run's token (it expired
  during a long run), the run stops and fails with ``maturity_bulk_authentication_failed``
  instead of reading the remaining tables as unreadable.
- The summary of the last run is stored in ``app_settings`` so it survives a restart.
  Progress of a running run lives in this process.

A run is started from the API (``routes/maturity_bulk_routes.py``, in the background)
or by the ``evaluate_asset_maturity`` workflow step (``run_now``, in the step's thread),
which a scheduled workflow runs on its slots.
"""
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.database import get_db_session
from src.common.logging import get_logger
from src.common.run_identity import RunIdentity
from src.common.uc_table_enrichment import CHUNK_TABLES, REASON_QUERY_FAILED, CatalogRows
from src.controller.entity_dict_builder import (
    MATURITY_ASSET_TYPES,
    UnsupportedMaturityAssetTypeError,
    uc_table_name,
)
from src.controller.maturity_evaluator import (
    MaturityEvaluator,
    MaturityUcAuthenticationError,
    uc_data_config,
    uc_data_groups,
)
from src.db_models.app_settings import AppSettingDb
from src.db_models.assets import AssetDb, AssetTypeDb
from src.repositories.maturity_repository import maturity_repo

logger = get_logger(__name__)

LAST_RUN_SETTING_KEY = "maturity_bulk_last_run"

DEFAULT_MAX_WORKERS = 4
MAX_WORKERS_LIMIT = 8
DEFAULT_BATCH_SIZE = 100
MAX_BATCH_SIZE = 500
MAX_RECORDED_ERRORS = 100

SKIP_EVALUATED_IN_RUN = "maturity_bulk_skipped_evaluated_in_run"
SKIP_NOT_FOUND = "maturity_bulk_skipped_not_found"
SKIP_NO_LEVELS = "maturity_bulk_skipped_no_levels"
SKIP_ASSET_TYPE = "maturity_bulk_skipped_asset_type"
# Evaluated, but nothing was stored: the UC table couldn't be read and the result
# wasn't certain, so the stored level stays (see MaturityEvaluator.evaluate)
SKIP_NOT_STORED = "maturity_bulk_skipped_not_stored"
ERROR_EVALUATION_FAILED = "maturity_bulk_evaluation_failed"
ERROR_RUN_FAILED = "maturity_bulk_run_failed"
# Unity Catalog refused the run's token (it expired during a long run): the run stops
ERROR_AUTHENTICATION_FAILED = "maturity_bulk_authentication_failed"

SessionFactory = Callable[[], Any]


class MaturityBulkScopeError(CodedValueError):
    """The scope of a bulk evaluation is not valid."""
    code = "maturity_bulk_scope_invalid"


class MaturityBulkRunInProgressError(CodedValueError):
    """A bulk evaluation is already running in this process."""
    code = "maturity_bulk_run_in_progress"


@dataclass(frozen=True)
class BulkScope:
    catalog: Optional[str] = None
    schema_name: Optional[str] = None
    asset_types: Tuple[str, ...] = tuple(MATURITY_ASSET_TYPES)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "catalog": self.catalog,
            "schema": self.schema_name,
            "asset_types": list(self.asset_types),
        }


def normalize_scope(
    catalog: Optional[str] = None,
    schema_name: Optional[str] = None,
    asset_types: Optional[Sequence[str]] = None,
) -> BulkScope:
    """Validate the request scope; an empty catalog means every catalog."""
    cat = (catalog or "").strip() or None
    sch = (schema_name or "").strip() or None
    if sch and not cat:
        raise MaturityBulkScopeError("A schema scope needs a catalog.")
    for part in (cat, sch):
        if part and ("." in part or "`" in part):
            raise MaturityBulkScopeError("A catalog or schema name has no dots or backticks.")
    canonical = {name.lower(): name for name in MATURITY_ASSET_TYPES}
    if not asset_types:
        types = tuple(MATURITY_ASSET_TYPES)
    else:
        if any(str(t).strip().lower() not in canonical for t in asset_types):
            raise MaturityBulkScopeError(
                "Maturity levels apply to table, view and metric view assets."
            )
        types = tuple(dict.fromkeys(canonical[str(t).strip().lower()] for t in asset_types))
    return BulkScope(catalog=cat, schema_name=sch, asset_types=types)


def _scope_query(db: Session, scope: BulkScope):
    query = (
        db.query(AssetDb.id)
        .join(AssetTypeDb, AssetDb.asset_type_id == AssetTypeDb.id)
        .filter(AssetTypeDb.name.in_(scope.asset_types))
    )
    if scope.catalog:
        prefix = f"{scope.catalog}."
        if scope.schema_name:
            prefix += f"{scope.schema_name}."
        # Unity Catalog names are case-insensitive; a literal prefix match (no LIKE)
        query = query.filter(
            func.lower(AssetDb.location).startswith(prefix.lower(), autoescape=True)
        )
    return query


def select_asset_ids(db: Session, scope: BulkScope) -> List[str]:
    """Ids of the table and view assets in the scope, in a stable order."""
    return [str(row.id) for row in _scope_query(db, scope).order_by(AssetDb.id).all()]


def select_uc_table_names(db: Session, scope: BulkScope) -> Dict[str, str]:
    """``{asset id: catalog.schema.table}`` of the scope's assets that point to a UC table."""
    names: Dict[str, str] = {}
    rows = _scope_query(db, scope).with_entities(
        AssetDb.id, AssetDb.platform, AssetDb.location,
    ).all()
    for row in rows:
        name = uc_table_name(row.platform, row.location)
        if name:
            names[str(row.id)] = name
    return names


# --- Run registry ---------------------------------------------------------------

_lock = threading.Lock()
_current: Optional[Dict[str, Any]] = None  # the running run, or the last one in this process


def _bounded(value: Optional[int], default: int, high: int) -> int:
    if value is None:
        return default
    return max(1, min(int(value), high))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _serialise(run: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of a run that can be stored as JSON and returned by the API."""
    def default(value: Any) -> Any:
        return value.isoformat() if isinstance(value, datetime) else str(value)
    return json.loads(json.dumps(run, default=default))


def start_run(
    scope: BulkScope,
    *,
    started_by: Optional[str] = None,
    max_workers: Optional[int] = None,
    batch_size: Optional[int] = None,
) -> Dict[str, Any]:
    """Register a new run and return its first snapshot; one run at a time."""
    global _current
    with _lock:
        if _current is not None and _current["state"] == "running":
            raise MaturityBulkRunInProgressError(
                "A bulk maturity evaluation is already running.",
            )
        _current = {
            "id": str(uuid.uuid4()),
            "state": "running",
            "scope": scope.as_dict(),
            "started_by": started_by,
            "started_at": _now(),
            "finished_at": None,
            "max_workers": _bounded(max_workers, DEFAULT_MAX_WORKERS, MAX_WORKERS_LIMIT),
            "batch_size": _bounded(batch_size, DEFAULT_BATCH_SIZE, MAX_BATCH_SIZE),
            "total": 0,
            "processed": 0,
            "evaluated": 0,
            "changed": 0,
            "skipped": {},
            "error_count": 0,
            "errors": [],
        }
        return _serialise(_current)


def get_latest_run(session_factory: SessionFactory = get_db_session) -> Optional[Dict[str, Any]]:
    """The running run, else the last one of this process, else the last stored one."""
    with _lock:
        if _current is not None:
            return _serialise(_current)
    try:
        with session_factory() as db:
            setting = db.get(AppSettingDb, LAST_RUN_SETTING_KEY)
            raw = setting.value if setting else None
    except Exception:
        logger.warning("Could not read the last bulk maturity run", exc_info=True)
        return None
    return json.loads(raw) if raw else None


def _update(run_id: str, **fields: Any) -> None:
    with _lock:
        if _current is not None and _current["id"] == run_id:
            _current.update(fields)


def _record(run_id: str, outcome: Dict[str, Any]) -> None:
    with _lock:
        if _current is None or _current["id"] != run_id:
            return
        _current["processed"] += 1
        kind = outcome["kind"]
        if kind == "evaluated":
            _current["evaluated"] += 1
            if outcome.get("changed"):
                _current["changed"] += 1
        elif kind == "skipped":
            code = outcome["code"]
            _current["skipped"][code] = _current["skipped"].get(code, 0) + 1
        else:
            _current["error_count"] += 1
            if len(_current["errors"]) < MAX_RECORDED_ERRORS:
                _current["errors"].append({
                    "asset_id": outcome["asset_id"], "code": outcome["code"], "params": {},
                })


def _finish(run_id: str, state: str, session_factory: SessionFactory) -> Optional[Dict[str, Any]]:
    """End the run, store its summary and return it."""
    with _lock:
        if _current is None or _current["id"] != run_id:
            return None
        _current["state"] = state
        _current["finished_at"] = _now()
        snapshot = _serialise(_current)
    try:
        with session_factory() as db:
            setting = db.get(AppSettingDb, LAST_RUN_SETTING_KEY)
            if setting is None:
                setting = AppSettingDb(key=LAST_RUN_SETTING_KEY)
                db.add(setting)
            setting.value = json.dumps(snapshot)
            db.flush()
    except Exception:
        # The run is over either way; the summary stays in memory until the next restart
        logger.warning("Could not store the bulk maturity run summary", exc_info=True)
    return snapshot


# --- Evaluation -------------------------------------------------------------------

def _batches(items: List[str], size: int) -> Iterator[List[str]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _uc_chunks(
    asset_ids: List[str], uc_names: Dict[str, str],
) -> List[Tuple[Optional[str], Set[str], List[str]]]:
    """The run's assets as ``(catalog, schemas, asset ids)`` chunks.

    The assets of one catalog go in chunks of up to ``CHUNK_TABLES``, in schema order, so
    the catalog's tags and lineage are read once per chunk (one statement per group)
    whatever the assets' number. Assets that point to no UC table come last, with no catalog.
    """
    by_catalog: Dict[str, List[Tuple[str, str]]] = {}
    others: List[str] = []
    for asset_id in asset_ids:
        name = uc_names.get(asset_id)
        if name is None:
            others.append(asset_id)
            continue
        catalog, schema, _ = name.split(".")
        by_catalog.setdefault(catalog.lower(), []).append((schema.lower(), asset_id))
    chunks: List[Tuple[Optional[str], Set[str], List[str]]] = []
    for catalog in sorted(by_catalog):
        members = sorted(by_catalog[catalog])
        for start in range(0, len(members), CHUNK_TABLES):
            part = members[start:start + CHUNK_TABLES]
            chunks.append((catalog, {schema for schema, _ in part}, [aid for _, aid in part]))
    if others:
        chunks.append((None, set(), others))
    return chunks


def _prefetch_uc_rows(
    make_evaluator: Callable[[], MaturityEvaluator], catalog: str, schemas: Set[str],
    groups: Set[str],
) -> CatalogRows:
    """The tags, column tags and lineage of a catalog chunk, read once for its assets.

    Never raises: a read that fails leaves the groups unavailable for the chunk's assets,
    as a single evaluation does.
    """
    try:
        return make_evaluator().load_catalog_rows(catalog, schemas, groups)
    except Exception:
        logger.warning("Could not read the UC data of catalog %s for a bulk run", catalog,
                       exc_info=True)
        return CatalogRows(catalog, schemas, groups, None,
                           unavailable_reason=REASON_QUERY_FAILED)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _evaluate_one(
    asset_id: str,
    *,
    started_at: datetime,
    evaluated_by: Optional[str],
    session_factory: SessionFactory,
    evaluator_factory: Callable[[], MaturityEvaluator],
    uc_rows: Optional[CatalogRows] = None,
) -> Dict[str, Any]:
    """Evaluate one asset in its own session. Never raises."""
    try:
        with session_factory() as db:
            latest = maturity_repo.list_snapshots(db, entity_type="Asset",
                                                  entity_id=asset_id, limit=1)
            if latest and _aware(latest[0].evaluated_at) >= started_at:
                return {"kind": "skipped", "code": SKIP_EVALUATED_IN_RUN}
            previous = latest[0].achieved_level_order if latest else None
            report = evaluator_factory().evaluate(
                db, entity_type="Asset", entity_id=asset_id,
                persist=True, evaluated_by=evaluated_by, uc_rows=uc_rows,
            )
            if report is None:
                return {"kind": "skipped", "code": SKIP_NOT_FOUND}
            if not report.stored:
                # Not an evaluation of the asset's level: neither evaluated nor changed
                return {"kind": "skipped", "code": SKIP_NOT_STORED}
            return {
                "kind": "evaluated",
                "changed": report.achieved_level_order != previous,
            }
    except UnsupportedMaturityAssetTypeError:
        return {"kind": "skipped", "code": SKIP_ASSET_TYPE}
    except MaturityUcAuthenticationError:
        logger.warning("Bulk maturity evaluation stopped: Unity Catalog refused the token "
                       "while reading asset %s", asset_id)
        return {"kind": "error", "code": ERROR_AUTHENTICATION_FAILED, "asset_id": asset_id,
                "stop": True}
    except Exception:
        logger.warning("Bulk maturity evaluation failed for asset %s", asset_id, exc_info=True)
        return {"kind": "error", "code": ERROR_EVALUATION_FAILED, "asset_id": asset_id}


def execute_run(
    run_id: str,
    scope: BulkScope,
    *,
    evaluated_by: Optional[str] = None,
    session_factory: SessionFactory = get_db_session,
    evaluator_factory: Optional[Callable[[], MaturityEvaluator]] = None,
    run_identity: Optional[RunIdentity] = None,
) -> Optional[Dict[str, Any]]:
    """Evaluate every asset of the scope for a run registered with start_run.

    ``run_identity``: whose permissions the UC tables are read with. A run an
    admin starts passes theirs (a table they can't read stays unreadable for
    them); the default, the app's, is for runs no user started.

    Returns the run's final summary (None when the run isn't the registered one).
    """
    make_evaluator = evaluator_factory or (
        lambda: MaturityEvaluator(run_identity=run_identity, stop_on_uc_auth_failure=True)
    )
    with _lock:
        if _current is None or _current["id"] != run_id:
            return None
        started_at = _current["started_at"]
        max_workers = _current["max_workers"]
        batch_size = _current["batch_size"]
    try:
        with session_factory() as db:
            asset_ids = select_asset_ids(db, scope)
            uc_names = select_uc_table_names(db, scope)
            levels = maturity_repo.get_all_ordered(db, entity_type="Asset")
            has_levels = bool(levels)
            # The UC groups the asset levels read, loaded once per catalog chunk; none when
            # the setting is off (each asset is then marked, as a single evaluation is)
            uc_groups = uc_data_groups(levels) if has_levels and uc_data_config()[0] else set()
        _update(run_id, total=len(asset_ids))
        if not has_levels:
            # Nothing to evaluate against: every asset is counted, none is evaluated
            for _ in asset_ids:
                _record(run_id, {"kind": "skipped", "code": SKIP_NO_LEVELS})
        else:
            stopped = False
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                for catalog, schemas, chunk_ids in _uc_chunks(asset_ids, uc_names):
                    uc_rows = None
                    if catalog and uc_groups:
                        uc_rows = _prefetch_uc_rows(make_evaluator, catalog, schemas, uc_groups)
                    for batch in _batches(chunk_ids, batch_size):
                        futures = [
                            pool.submit(
                                _evaluate_one, asset_id, started_at=started_at,
                                evaluated_by=evaluated_by, session_factory=session_factory,
                                evaluator_factory=make_evaluator, uc_rows=uc_rows,
                            )
                            for asset_id in batch
                        ]
                        for future in as_completed(futures):
                            if future.cancelled():
                                continue
                            outcome = future.result()
                            _record(run_id, outcome)
                            if outcome.get("stop") and not stopped:
                                # A refused token fails every later read: stop instead of
                                # finishing green with the remaining tables as unreadable
                                stopped = True
                                for pending in futures:
                                    pending.cancel()
                        if stopped:
                            break
                    if stopped:
                        break
            if stopped:
                return _finish(run_id, "failed", session_factory)
        return _finish(run_id, "completed", session_factory)
    except Exception:
        logger.error("Bulk maturity evaluation %s failed", run_id, exc_info=True)
        with _lock:
            if _current is not None and _current["id"] == run_id:
                _current["error_count"] += 1
                _current["errors"].append({"asset_id": "", "code": ERROR_RUN_FAILED, "params": {}})
        return _finish(run_id, "failed", session_factory)


def run_now(
    scope: BulkScope,
    *,
    started_by: Optional[str],
    session_factory: SessionFactory = get_db_session,
    evaluator_factory: Optional[Callable[[], MaturityEvaluator]] = None,
) -> Dict[str, Any]:
    """Start a run and evaluate it in the calling thread; returns its final summary.

    For the ``evaluate_asset_maturity`` workflow step: a scheduled or manual run has
    no request, so the UC tables are read with the app's identity. Raises
    ``MaturityBulkRunInProgressError`` while another run is going, as ``start_run``.
    """
    run = start_run(scope, started_by=started_by)
    summary = execute_run(
        run["id"], scope, evaluated_by=started_by,
        session_factory=session_factory, evaluator_factory=evaluator_factory,
    )
    return summary if summary is not None else run
