"""
Metric view tools for LLM and MCP (#2107).

Read tools over the Unity Catalog metric views known to Ontos as assets: find a view
by name, comment, field name or field synonym, and read its definition with the
usage metadata and AI context stored in Ontos. Both apply the asset read rule of
``GET /api/assets/{id}`` and answer an unreadable view like a missing one.
"""

from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import func

from src.common.logging import get_logger
from src.common.repository import coerce_uuid
from src.controller.metric_view_context_manager import (
    build_context, is_metric_view_asset, spec_fields, stored_spec,
)
from src.controller.semantic_links_manager import SemanticLinksManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.metric_view_context import VIEW_FIELD_NAME
from src.models.assets import METRIC_VIEW_ASSET_TYPE, METRIC_VIEW_PROPERTY
from src.repositories.metric_view_context_repository import metric_view_context_repo
from src.tools import read_access
from src.tools.base import ANY_CALLER, BaseTool, ToolContext, ToolResult, tool_failure

logger = get_logger(__name__)

NOT_FOUND_CODE = "metric_view_not_found"
INVALID_ARGUMENTS_CODE = "invalid_arguments"
MAX_LIMIT = 100
SEMANTIC_MODELS_FEATURE = "semantic-models"

# The keys of a search result row; 'id' is always kept
RESULT_FIELDS = (
    "id", "name", "fqn", "description", "status", "certification_level", "matched_fields",
    "has_usage_metadata", "has_ai_context",
)


def _not_found(ctx: ToolContext, tool_name: str, ref: str, unreadable: bool) -> ToolResult:
    """The answer for a view that is missing, not a metric view, or not readable."""
    result = ToolResult(
        success=False, error=f"Metric view '{ref}' not found", error_code=NOT_FOUND_CODE,
    )
    if unreadable:
        read_access.denied(ctx, tool_name, result, [ref])
    return result


def _readable(ctx: ToolContext, asset_id: Any) -> bool:
    ids = read_access.readable_asset_ids(ctx)
    return ids is None or str(asset_id) in {str(i) for i in ids}


def _search_terms(query: str) -> List[str]:
    query = (query or "").strip().lower()
    return [] if query in ("", "*") else query.split()


def _field_texts(field: Dict[str, Any]) -> List[tuple]:
    """``(weight, text)`` of what a search matches in a dimension or measure."""
    texts = [(2, str(field.get("name") or "")), (2, str(field.get("display_name") or ""))]
    texts += [(2, str(s)) for s in field.get("synonyms") or []]
    texts.append((1, str(field.get("comment") or "")))
    return [(w, t.lower()) for w, t in texts if t]


def _match(
    asset: AssetDb, spec: Optional[Dict[str, Any]], hidden: set, terms: List[str]
) -> Optional[Dict[str, Any]]:
    """``{score, matched_fields}`` when any term matches the view, else None.

    Matches on the view's name, location and description and on the name, display
    name, synonyms and comment of each field that is not hidden.
    """
    own = [(3, (asset.name or "").lower()), (1, (asset.location or "").lower()),
           (1, (asset.description or "").lower())]
    score = 0
    matched: List[str] = []
    fields = [(f["name"], _field_texts(f)) for _, f in spec_fields(spec)
              if f["name"].casefold() not in hidden]
    for term in terms:
        score += sum(w for w, text in own if term in text)
        for name, texts in fields:
            field_score = sum(w for w, text in texts if term in text)
            if field_score:
                score += field_score
                if name not in matched:
                    matched.append(name)
    if terms and not score:
        return None
    return {"score": score, "matched_fields": matched}


def _metric_view_assets(ctx: ToolContext, status: Optional[str]) -> List[AssetDb]:
    query = (
        ctx.db.query(AssetDb).join(AssetTypeDb, AssetDb.asset_type_id == AssetTypeDb.id)
        .filter(AssetTypeDb.name == METRIC_VIEW_ASSET_TYPE)
    )
    if status:
        query = query.filter(func.lower(AssetDb.status) == status.strip().lower())
    ids = read_access.readable_asset_ids(ctx)
    if ids is not None:
        if not ids:
            return []
        # The read rule returns ids as strings; the column takes UUIDs
        query = query.filter(AssetDb.id.in_([coerce_uuid(i) for i in ids]))
    return query.all()


class SearchMetricViewsTool(BaseTool):
    """Find Unity Catalog metric views known to Ontos."""

    name = "search_metric_views"
    alternative_scopes = ("search:read",)
    category = "assets"
    description = (
        "Search the metric views (Unity Catalog metric views) Ontos knows, by name, "
        "location, description, and the name, display name, synonyms or comment of their "
        "dimensions and measures. Use FEW BROAD terms, each matched independently; a term "
        "that is a field synonym ('turnover') finds the view with that measure. Results "
        "list 'matched_fields' (fields that are not hidden). Leave 'query' empty (or '*') "
        "to list all. Paginated: use 'offset' with 'has_more'. Call get_metric_view for "
        "the definition, usage metadata and AI context."
    )
    parameters = {
        "query": {
            "type": "string",
            "description": "Search terms (e.g. 'revenue', 'churn rate'). Empty or '*' lists all.",
        },
        "status": {
            "type": "string",
            "description": "Optional filter by the asset's status (e.g. 'active', 'draft').",
        },
        "limit": {
            "type": "integer",
            "description": f"Max results to return (default: 25, max: {MAX_LIMIT}).",
        },
        "offset": {
            "type": "integer",
            "description": "Number of results to skip for pagination (default: 0).",
        },
        "fields": {
            "type": "array",
            "items": {"type": "string"},
            "description": f"Optional allowlist of result-row keys to keep, from "
                           f"{list(RESULT_FIELDS)}. 'id' is always included.",
        },
    }
    required_params = ["query"]
    required_scope = "assets:read"
    required_permission = ANY_CALLER

    async def execute(
        self,
        ctx: ToolContext,
        query: str = "",
        status: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
        fields: Optional[List[str]] = None,
    ) -> ToolResult:
        """Search the metric view assets the caller may read."""
        logger.info("[search_metric_views] query=%r status=%s limit=%s offset=%s",
                    query, status, limit, offset)
        if fields:
            unknown = sorted(f for f in fields if f not in RESULT_FIELDS)
            if unknown:
                return ToolResult(
                    success=False,
                    error=f"unknown fields: {unknown}. known: {sorted(RESULT_FIELDS)}",
                    error_code=INVALID_ARGUMENTS_CODE,
                    data={"metric_views": []},
                )
        limit = max(1, min(int(limit or 25), MAX_LIMIT))
        offset = max(0, int(offset or 0))
        try:
            assets = _metric_view_assets(ctx, status)
            by_asset: Dict[Any, List[Any]] = {}
            for row in metric_view_context_repo.list_for_assets(ctx.db, [a.id for a in assets]):
                by_asset.setdefault(row.asset_id, []).append(row)
            terms = _search_terms(query)
            found = []
            for asset in assets:
                context_rows = by_asset.get(asset.id, [])
                hidden = {r.field_name.casefold() for r in context_rows if r.hidden}
                match = _match(asset, stored_spec(asset), hidden, terms)
                if match is None:
                    continue
                found.append((match["score"], asset, match["matched_fields"], context_rows))
            found.sort(key=lambda item: (-item[0], (item[1].name or "").lower()))
            page = found[offset:offset + limit]
            results = []
            for _, asset, matched, context_rows in page:
                # A row of a field that left the definition shows on no field
                live = {f["name"].casefold() for _, f in spec_fields(stored_spec(asset))}
                context_rows = [
                    r for r in context_rows
                    if r.field_name == VIEW_FIELD_NAME or r.field_name.casefold() in live]
                row = {
                    "id": str(asset.id),
                    "name": asset.name,
                    "fqn": asset.location,
                    "description": asset.description,
                    "status": asset.status,
                    "certification_level": asset.certification_level,
                    "matched_fields": matched,
                    "has_usage_metadata": any(
                        r.field_name != VIEW_FIELD_NAME and (
                            r.desired_direction or r.default_aggregation
                            or r.default_time_granularity or r.hidden)
                        for r in context_rows),
                    "has_ai_context": any(r.instructions or r.examples for r in context_rows),
                }
                if fields:
                    row = {k: v for k, v in row.items() if k == "id" or k in fields}
                results.append(row)
            return ToolResult(success=True, data={
                "metric_views": results,
                "total_found": len(found),
                "returned": len(results),
                "offset": offset,
                "limit": limit,
                "has_more": offset + len(results) < len(found),
                "query": query,
            })
        except Exception as e:
            return ToolResult(
                success=False, **tool_failure("search_metric_views", e),
                data={"metric_views": []},
            )


def _find_asset(ctx: ToolContext, asset_id: Optional[str], fqn: Optional[str]) -> Optional[AssetDb]:
    """The asset by id, or by its location (``catalog.schema.view``, ignoring case)."""
    query = ctx.db.query(AssetDb)
    if asset_id:
        try:
            return query.filter(AssetDb.id == UUID(str(asset_id))).first()
        except ValueError:
            return None
    needle = (fqn or "").strip().lower()
    candidates = query.filter(func.lower(AssetDb.location) == needle).all()
    return next((a for a in candidates if is_metric_view_asset(a)), None)


def _concept_links(ctx: ToolContext, asset: AssetDb, spec, hidden: set) -> Optional[Dict[str, Any]]:
    """The concept links of the view and of its visible fields; None without Read-only on
    the Concept Browser (as the REST route leaves them out)."""
    if not read_access.has_feature_read_level(ctx, SEMANTIC_MODELS_FEATURE):
        return None
    links = SemanticLinksManager(
        ctx.db, semantic_models_manager=ctx.semantic_models_manager,
    ).list_for_metric_view(asset.location or "", spec)

    def short(items) -> List[Dict[str, Any]]:
        return [{"iri": i.iri, "label": i.label} for i in items]

    return {
        "view": short(links.view_links),
        "fields": {
            f.name: short(f.links) for f in links.fields
            if f.links and f.name.casefold() not in hidden
        },
    }


class GetMetricViewTool(BaseTool):
    """Read a metric view with its usage metadata and AI context."""

    name = "get_metric_view"
    category = "assets"
    description = (
        "Get a metric view by its asset id or its fully qualified name "
        "(catalog.schema.view). Returns the parsed definition (source, filter, joins, "
        "dimensions and measures with display_name, comment, format and synonyms), the "
        "concept links, status and certification, and what Ontos stores next to it: per "
        "field usage metadata (desired_direction, default_aggregation, "
        "default_time_granularity, hidden) and AI context (instructions and example "
        "questions) for the view and its fields. Follow the instructions when you query "
        "the view. Hidden fields are left out unless include_hidden=true. The definition "
        "is the one Ontos stored when it last read the view."
    )
    parameters = {
        "id": {"type": "string", "description": "The metric view's asset id."},
        "fqn": {
            "type": "string",
            "description": "The metric view's name as catalog.schema.view (instead of 'id').",
        },
        "include_hidden": {
            "type": "boolean",
            "description": "Also return the fields marked hidden (default: false).",
        },
    }
    required_params: List[str] = []
    required_scope = "assets:read"
    required_permission = ANY_CALLER

    async def execute(
        self,
        ctx: ToolContext,
        id: Optional[str] = None,
        fqn: Optional[str] = None,
        include_hidden: bool = False,
    ) -> ToolResult:
        """Get a metric view the caller may read."""
        logger.info("[get_metric_view] id=%s fqn=%s include_hidden=%s", id, fqn, include_hidden)
        if not id and not fqn:
            return ToolResult(
                success=False, error="Pass 'id' or 'fqn'.", error_code=INVALID_ARGUMENTS_CODE,
            )
        ref = str(id or fqn)
        try:
            asset = _find_asset(ctx, id, fqn)
            if asset is None or not is_metric_view_asset(asset):
                return _not_found(ctx, self.name, ref, unreadable=False)
            if not _readable(ctx, asset.id):
                return _not_found(ctx, self.name, ref, unreadable=True)
            return ToolResult(success=True, data=self._serialize(ctx, asset, include_hidden))
        except Exception as e:
            return ToolResult(success=False, **tool_failure("get_metric_view", e))

    @staticmethod
    def _serialize(ctx: ToolContext, asset: AssetDb, include_hidden: bool) -> Dict[str, Any]:
        spec = stored_spec(asset)
        rows = metric_view_context_repo.list_for_asset(ctx.db, asset.id)
        context = build_context(asset, spec, rows)
        by_name = {f.name: f for f in context.fields}
        hidden = {f.name.casefold() for f in context.fields if f.usage.hidden}
        shown_hidden = set() if include_hidden else hidden

        definition: Optional[Dict[str, Any]] = None
        if spec is not None:
            definition = {k: v for k, v in spec.items() if k not in ("dimensions", "measures")}
            for key in ("dimensions", "measures"):
                definition[key] = []
                for field in spec.get(key) or []:
                    meta = by_name.get(field["name"])
                    if meta is None or field["name"].casefold() in shown_hidden:
                        continue
                    definition[key].append({
                        **field,
                        "usage": meta.usage.model_dump(),
                        "ai_context": meta.ai_context.model_dump(),
                    })
        stored = (asset.properties or {}).get(METRIC_VIEW_PROPERTY)
        return {
            "id": str(asset.id),
            "name": asset.name,
            "fqn": asset.location,
            "description": asset.description,
            "status": asset.status,
            "certification": {
                "level": asset.certification_level,
                "certified_at": asset.certified_at.isoformat() if asset.certified_at else None,
                "expires_at": (asset.certification_expires_at.isoformat()
                               if asset.certification_expires_at else None),
                "notes": asset.certification_notes,
            },
            "ai_context": context.ai_context.model_dump(),
            "definition": definition,
            "definition_stored_at": stored.get("stored_at") if isinstance(stored, dict) else None,
            "hidden_fields_omitted": len(shown_hidden),
            "orphaned_fields": [f.name for f in context.orphaned],
            "concept_links": _concept_links(ctx, asset, spec, shown_hidden),
        }
