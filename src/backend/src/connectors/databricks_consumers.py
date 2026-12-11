"""Databricks workspace objects that read Unity Catalog: AI/BI dashboards and Genie Agents.

They live outside the catalog tree, so the Databricks connector browses them
under two virtual roots (``@dashboards``, ``@genie-agents``) whose children are
``@dashboards/<dashboard_id>`` and ``@genie-agents/<space_id>``. The paths hold
no dots, so the importer's catalog.schema.table handling leaves them alone.

Their metadata carries what Downstream Use needs (``controller/downstream_use.py``):
``platform_ref`` (``{kind, id}``) and ``reads``, the tables they read:

- **Genie Agent** (formerly Genie space; the API still says space): the tables
  it is configured with, from ``genie.get_space(..., include_serialized_space=True)``,
  which needs Can Edit on the agent. Without it the agent is imported with no
  ``reads``; lineage (``downstream_use_lineage``) still links it.
- **Dashboard**: the tables its datasets' queries name after FROM or JOIN, or a
  dataset's ``asset_name``. Parsed best effort: a name built in a query isn't found.
"""
import json
import re
from typing import Any, Dict, Iterable, List, Optional

from databricks.sdk.errors import DatabricksError

from src.common.logging import get_logger
from src.models.assets import AssetInfo, AssetMetadata, UnifiedAssetType

logger = get_logger(__name__)

DASHBOARDS_ROOT = "@dashboards"
GENIE_AGENTS_ROOT = "@genie-agents"
ROOTS = (DASHBOARDS_ROOT, GENIE_AGENTS_ROOT)

# A three-part name after FROM or JOIN; parts may be backquoted
_PART = r"(?:`[^`]+`|[A-Za-z0-9_\-]+)"
_TABLE_AFTER_KEYWORD = re.compile(rf"\b(?:FROM|JOIN)\s+({_PART}\.{_PART}\.{_PART})", re.IGNORECASE)


def is_consumer_path(path: Optional[str]) -> bool:
    return bool(path) and str(path).startswith("@")


def root_containers() -> List[Dict[str, Any]]:
    """The two virtual roots, listed next to the catalogs."""
    return [
        {"name": "Dashboards", "type": "folder", "path": DASHBOARDS_ROOT, "has_children": True,
         "comment": "AI/BI dashboards of this workspace"},
        {"name": "Genie Agents", "type": "folder", "path": GENIE_AGENTS_ROOT, "has_children": True,
         "comment": "Genie Agents (formerly Genie spaces) of this workspace"},
    ]


def _clean(name: str) -> str:
    return name.replace("`", "").strip().lower()


def tables_in_queries(queries: Iterable[str]) -> List[str]:
    """The three-part table names after FROM or JOIN in SQL ``queries``, lowercased."""
    found = set()
    for query in queries:
        for match in _TABLE_AFTER_KEYWORD.finditer(query or ""):
            found.add(_clean(match.group(1)))
    return sorted(found)


def dashboard_reads(serialized_dashboard: Optional[str]) -> List[str]:
    """The tables a dashboard's datasets read (best effort)."""
    try:
        spec = json.loads(serialized_dashboard or "{}")
    except (TypeError, ValueError):
        return []
    queries: List[str] = []
    names = set()
    for dataset in spec.get("datasets") or []:
        if not isinstance(dataset, dict):
            continue
        lines = dataset.get("queryLines")
        if isinstance(lines, list):
            queries.append("".join(str(line) for line in lines))
        elif isinstance(dataset.get("query"), str):
            queries.append(dataset["query"])
        if isinstance(dataset.get("asset_name"), str) and dataset["asset_name"].count(".") == 2:
            names.add(_clean(dataset["asset_name"]))
    return sorted(names | set(tables_in_queries(queries)))


def genie_agent_reads(serialized_space: Optional[str]) -> List[str]:
    """The tables a Genie Agent is configured with."""
    try:
        spec = json.loads(serialized_space or "{}")
    except (TypeError, ValueError):
        return []
    sources = spec.get("data_sources") or {}
    tables = sources.get("tables") if isinstance(sources, dict) else None
    names = set()
    for table in tables or []:
        identifier = table.get("identifier") if isinstance(table, dict) else table
        if isinstance(identifier, str) and identifier.count(".") == 2:
            names.add(_clean(identifier))
    return sorted(names)


def _url(host: Optional[str], path: str) -> Optional[str]:
    return f"{host.rstrip('/')}{path}" if host else None


def list_consumers(ws, path: str, limit: int) -> List[AssetInfo]:
    """The dashboards or Genie Agents under a virtual root (none elsewhere)."""
    results: List[AssetInfo] = []
    host = getattr(getattr(ws, "config", None), "host", None)
    if path == DASHBOARDS_ROOT:
        for dashboard in ws.lakeview.list():
            if len(results) >= limit:
                break
            if not dashboard.dashboard_id:
                continue
            results.append(AssetInfo(
                identifier=f"{DASHBOARDS_ROOT}/{dashboard.dashboard_id}",
                name=dashboard.display_name or dashboard.dashboard_id,
                asset_type=UnifiedAssetType.DATABRICKS_DASHBOARD,
                connector_type="databricks",
                path=dashboard.path,
                url=_url(host, f"/dashboardsv3/{dashboard.dashboard_id}"),
            ))
    elif path == GENIE_AGENTS_ROOT:
        token = None
        while len(results) < limit:
            page = ws.genie.list_spaces(page_token=token)
            for space in page.spaces or []:
                if len(results) >= limit:
                    break
                results.append(AssetInfo(
                    identifier=f"{GENIE_AGENTS_ROOT}/{space.space_id}",
                    name=space.title or space.space_id,
                    asset_type=UnifiedAssetType.DATABRICKS_GENIE_AGENT,
                    connector_type="databricks",
                    description=space.description,
                    url=_url(host, f"/genie/rooms/{space.space_id}"),
                ))
            token = page.next_page_token
            if not token:
                break
    return results


def consumer_metadata(ws, identifier: str) -> Optional[AssetMetadata]:
    """A dashboard's or Genie Agent's metadata, with ``platform_ref`` and ``reads``; None for a root."""
    root, _, object_id = identifier.partition("/")
    if not object_id:
        return None
    host = getattr(getattr(ws, "config", None), "host", None)
    if root == DASHBOARDS_ROOT:
        dashboard = ws.lakeview.get(object_id)
        url = _url(host, f"/dashboardsv3/{object_id}")
        return AssetMetadata(
            identifier=identifier,
            name=dashboard.display_name or object_id,
            asset_type=UnifiedAssetType.DATABRICKS_DASHBOARD,
            connector_type="databricks",
            properties={
                "platform_ref": {"kind": "dashboard", "id": object_id},
                "reads": dashboard_reads(dashboard.serialized_dashboard),
                "dashboardPlatform": "databricks",
                **({"dashboardUrl": url} if url else {}),
                **({"workspace_path": dashboard.path} if dashboard.path else {}),
            },
        )
    if root == GENIE_AGENTS_ROOT:
        try:
            space = ws.genie.get_space(object_id, include_serialized_space=True)
        except DatabricksError as e:
            # Its configuration needs Can Edit; without it the agent is still
            # imported, and what it reads comes from lineage
            logger.info("Genie Agent %s read without its tables: %s", object_id, e)
            space = ws.genie.get_space(object_id)
        url = _url(host, f"/genie/rooms/{object_id}")
        return AssetMetadata(
            identifier=identifier,
            name=space.title or object_id,
            asset_type=UnifiedAssetType.DATABRICKS_GENIE_AGENT,
            connector_type="databricks",
            description=space.description,
            properties={
                "platform_ref": {"kind": "genie_agent", "id": object_id},
                "reads": genie_agent_reads(space.serialized_space),
                **({"genie_agent_url": url} if url else {}),
            },
        )
    return None
