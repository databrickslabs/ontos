"""Downstream Use of tables, views and metric views from Unity Catalog lineage.

``system.access.table_lineage`` records which entities read a table: a dashboard
(``entity_metadata.dashboard_id``, entity type ``DASHBOARD_V3``), a Genie Agent
(``entity_metadata.genie_space_id``: Genie Agents were Genie spaces, and the
system table and APIs still say space; Genie is not a documented ``entity_type``)
or a notebook (``entity_metadata.notebook_id``). It is read with the app's own
client on the configured SQL warehouse, at import and on request, and handed to
``downstream_use.record_consumers``: consumers in Ontos are linked, the others
are counted on the asset. Lineage holds a subset of all reads (not every read
can be captured), so the result is best effort. The app needs SELECT on
``system.access.table_lineage``.
"""
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.common.uc_table_enrichment import SourceUnavailable, SqlRunner
from src.controller.downstream_use import READ_ASSET_TYPES, record_consumers
from src.db_models.assets import AssetDb

logger = get_logger(__name__)

LINEAGE_SOURCE = "system.access.table_lineage"
# Reads older than this are not Downstream Uses any more
LINEAGE_WINDOW_DAYS = 90
# Names asked for in one statement
MAX_NAMES_PER_STATEMENT = 200

# entity_metadata field → Downstream Use kind
_CONSUMER_FIELDS = (
    ("dashboard_id", "dashboard"),
    ("genie_space_id", "genie_agent"),
    ("notebook_id", "notebook"),
)


def consumers_statement(names: List[str]) -> Tuple[str, Dict[str, str]]:
    """The distinct dashboards, Genie Agents and notebooks that read the tables ``names``."""
    params = {f"n{i}": name for i, name in enumerate(names)}
    placeholders = ", ".join(f":{key}" for key in params)
    ids = ", ".join(f"entity_metadata.{field} AS {field}" for field, _ in _CONSUMER_FIELDS)
    any_id = " OR ".join(f"entity_metadata.{field} IS NOT NULL" for field, _ in _CONSUMER_FIELDS)
    statement = (
        f"SELECT DISTINCT lower(source_table_full_name) AS read_name, {ids} "
        f"FROM {LINEAGE_SOURCE} "
        f"WHERE event_time >= current_timestamp() - INTERVAL {LINEAGE_WINDOW_DAYS} DAYS "
        f"AND lower(source_table_full_name) IN ({placeholders}) "
        f"AND ({any_id})"
    )
    return statement, params


def consumers_by_name(rows: Iterable[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Lineage rows as ``{read name: [{kind, id}]}``, each consumer once per name."""
    found: Dict[str, List[Dict[str, Any]]] = {}
    seen = set()
    for row in rows:
        name = str(row.get("read_name") or "").lower()
        if not name:
            continue
        for field, kind in _CONSUMER_FIELDS:
            value = row.get(field)
            if value in (None, ""):
                continue
            key = (name, kind, str(value))
            if key in seen:
                continue
            seen.add(key)
            found.setdefault(name, []).append({"kind": kind, "id": str(value)})
    return found


def refresh_downstream_use(
    db: Session, runner: Optional[SqlRunner], assets: Iterable[AssetDb],
    current_user_id: Optional[str],
) -> Optional[Tuple[int, int]]:
    """Read the Downstream Uses of ``assets`` from lineage and record them.

    Only Databricks tables, views and metric views are asked for. Returns
    ``(links created, unresolved consumers)``, or None when lineage couldn't be
    read (no warehouse, no grant, an error): what the assets stored stays.
    Flushes, doesn't commit.
    """
    by_name = {
        (a.location or "").replace("`", "").strip().lower(): a for a in assets
        if a.location and (a.platform or "").lower() == "databricks"
        and getattr(getattr(a, "asset_type", None), "name", None) in READ_ASSET_TYPES
    }
    by_name.pop("", None)
    if runner is None or not by_name:
        return None
    names = sorted(by_name)
    rows: List[Dict[str, Any]] = []
    try:
        for start in range(0, len(names), MAX_NAMES_PER_STATEMENT):
            statement, params = consumers_statement(names[start:start + MAX_NAMES_PER_STATEMENT])
            rows.extend(runner.rows(statement, params))
    except SourceUnavailable as e:
        logger.info("Lineage for Downstream Use not read (%s)", e.reason)
        return None
    except Exception:
        logger.warning("Lineage for Downstream Use not read", exc_info=True)
        return None
    found = consumers_by_name(rows)
    created = unresolved = 0
    for name, asset in by_name.items():
        linked, missing = record_consumers(db, asset, found.get(name, []), current_user_id)
        created += linked
        unresolved += missing
    return created, unresolved


def app_lineage_runner() -> Optional[SqlRunner]:
    """A runner on the configured SQL warehouse with the app's own client, or None."""
    from src.common.config import get_settings
    from src.common.uc_table_enrichment import WarehouseSqlRunner
    from src.common.workspace_client import get_workspace_client

    try:
        warehouse_id = (get_settings().DATABRICKS_WAREHOUSE_ID or "").strip()
    except Exception:
        return None
    if not warehouse_id:
        return None
    try:
        return WarehouseSqlRunner(get_workspace_client(), warehouse_id)
    except Exception:
        logger.warning("No workspace client for lineage", exc_info=True)
        return None
