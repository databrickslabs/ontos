"""The product and contract read rules, applied to what the assistant tools return.

The same rules as the REST routes: ``src.common.product_read_rule`` for data
products and ``DataContractsManager.readable_contracts`` for data contracts,
with the caller's facts resolved once per request in ``ctx.caller``. Without a
caller a tool reads like a consumer: published items only.

The filter is an allow-list: a product or contract (or anything that belongs to
one: a contract's schemas and properties, its graph node) is returned only when
its id is in the caller's readable set, computed from the committed rows. So an
index entry or link whose row the caller can't see, for any reason, is left out.
Feature admins skip the filter. The readable sets are kept in ``ctx.cache`` for
the request.

An item the caller can't read is answered like a missing one; the result's
``denied_reason`` (audit only) says it was the read rule.

Teams and projects follow their REST list routes: Read-only on the feature,
and for projects the list's visibility (``visible_project_ids``).
"""

from contextlib import nullcontext
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.common.product_read_rule import can_read_product as _can_read_product_rule
from src.tools.base import ToolCaller, ToolContext, ToolResult

logger = get_logger(__name__)

NOT_READABLE = "not_readable"
PRODUCT_ITEM_PREFIX = "product::"
CONTRACT_ITEM_PREFIX = "contract::"
PRODUCT_TYPE = "data-product"
CONTRACT_TYPE = "data-contract"

_ANONYMOUS = ToolCaller(email=None, auth_path="none")

# Entity types (semantic links, tag assignments, cost items, graph nodes) and
# the kind of row whose read rule applies. Schema and property ids are
# ``<contract_id>#<schema>[#<property>]``.
_KIND_BY_ENTITY_TYPE = {
    "data_product": PRODUCT_TYPE,
    "data_contract": CONTRACT_TYPE,
    "data_contract_schema": CONTRACT_TYPE,
    "data_contract_property": CONTRACT_TYPE,
}
_ITEM_PREFIX_BY_KIND = {PRODUCT_TYPE: PRODUCT_ITEM_PREFIX, CONTRACT_TYPE: CONTRACT_ITEM_PREFIX}
# The feature whose Read-only level a product / contract item needs, as the
# REST GETs (PermissionChecker(..., READ_ONLY)).
FEATURE_BY_KIND = {PRODUCT_TYPE: "data-products", CONTRACT_TYPE: "data-contracts"}
_GRAPH_PREFIX = "urn:ontos:"


def _caller(ctx: ToolContext) -> ToolCaller:
    return ctx.caller or _ANONYMOUS


def has_read_level(ctx: ToolContext, kind: str) -> bool:
    """Whether the caller has the feature's Read-only level for products (or contracts).

    A feature admin (``products_admin`` / ``contracts_admin``) has it.
    """
    caller = _caller(ctx)
    if caller.full_access or reads_all(ctx, kind):
        return True
    return caller.has_level(FEATURE_BY_KIND[kind], FeatureAccessLevel.READ_ONLY)


def allowed_features(ctx: ToolContext) -> Optional[List[str]]:
    """Features whose index rows the caller may see in ``global_search``, as
    ``/api/search`` keeps a row only with Read-only on its ``feature_id``.

    ``None`` = every feature.
    """
    caller = _caller(ctx)
    if caller.full_access:
        return None
    features = {f for f in caller.permissions
                if caller.has_level(f, FeatureAccessLevel.READ_ONLY)}
    features |= {FEATURE_BY_KIND[k] for k in FEATURE_BY_KIND if has_read_level(ctx, k)}
    return sorted(features)


def can_read_product(ctx: ToolContext, product: Any) -> bool:
    caller = _caller(ctx)
    if caller.full_access:
        return True
    if not has_read_level(ctx, PRODUCT_TYPE):
        return False
    try:
        return _can_read_product_rule(
            ctx.db,
            product,
            is_admin=caller.products_admin,
            caller_email=caller.email,
            caller_groups=caller.groups,
            caller_team_ids=caller.team_ids,
            caller_project_ids=caller.project_ids,
            caller_username=caller.username,
        )
    except Exception:
        logger.exception("Product read rule failed for %s; denying", getattr(product, "id", None))
        return False


def readable_contract_rows(ctx: ToolContext, rows: Iterable[Any]) -> List[Any]:
    """The contract rows (``DataContractDb``) the caller may read, in their order."""
    rows = list(rows)
    caller = _caller(ctx)
    if caller.full_access or caller.contracts_admin:
        return rows
    if not has_read_level(ctx, CONTRACT_TYPE):
        return []
    manager = ctx.data_contracts_manager
    if manager is None or not hasattr(manager, "readable_contracts"):
        # Without the manager only the consumer part of the rule can be applied:
        # published rows (a personal draft never is one), whatever their owner stamp.
        from src.controller.data_contracts_manager import DataContractsManager

        return [r for r in rows if DataContractsManager._visible_to_non_admin(r, set())]
    return manager.readable_contracts(
        ctx.db,
        rows,
        is_admin=False,
        caller_email=caller.email,
        caller_team_ids=caller.team_ids,
        caller_username=caller.username,
    )


def can_read_contract(ctx: ToolContext, row: Any) -> bool:
    try:
        # The rule's lookups run in a savepoint: a failed one only denies the read,
        # without aborting the transaction (Postgres) the tool and its audit entry use.
        with ctx.db.begin_nested() if ctx.db is not None else nullcontext():
            return bool(readable_contract_rows(ctx, [row]))
    except Exception:
        logger.exception("Contract read rule failed for %s; denying", getattr(row, "id", None))
        return False


def reads_all(ctx: ToolContext, kind: str) -> bool:
    """Whether the caller reads every product (or contract): no filter at all."""
    caller = _caller(ctx)
    if caller.full_access:
        return True
    return caller.products_admin if kind == PRODUCT_TYPE else caller.contracts_admin


def readable_ids(ctx: ToolContext, kind: str) -> Optional[set]:
    """Ids of the products (``data-product``) or contracts the caller may read.

    ``None`` when the caller reads them all; empty without the feature's
    Read-only level. Computed once per request.
    """
    if reads_all(ctx, kind):
        return None
    if not has_read_level(ctx, kind):
        return set()
    key = f"readable_ids:{kind}"
    if key not in ctx.cache:
        from sqlalchemy.orm import lazyload, load_only

        # The lookup runs in a savepoint: a failed query fails closed (no rows
        # readable) without aborting the caller's transaction (Postgres).
        try:
            with ctx.db.begin_nested():
                # Only the columns the rule reads, and none of the eager relationships.
                if kind == PRODUCT_TYPE:
                    from src.db_models.data_products import DataProductDb as M

                    cols = (M.id, M.status, M.draft_owner_id, M.owner_team_id, M.project_id)
                    rows = ctx.db.query(M).options(load_only(*cols), lazyload("*")).all()
                    ids = {str(r.id) for r in rows if can_read_product(ctx, r)}
                else:
                    from src.db_models.data_contracts import DataContractDb as M

                    # lifecycle_stage_group_id: the rule reads the row's stage group
                    cols = (M.id, M.status, M.draft_owner_id, M.owner_team_id, M.version_family_id,
                            M.created_by, M.lifecycle_stage_group_id)
                    rows = ctx.db.query(M).options(load_only(*cols), lazyload("*")).all()
                    ids = {str(r.id) for r in readable_contract_rows(ctx, rows)}
        except Exception:
            logger.exception("Readable %s lookup failed; leaving them out", kind)
            ids = set()
        ctx.cache[key] = ids
    return ctx.cache[key]


def allowed_ids_by_type(ctx: ToolContext, type_filter: Optional[str] = None) -> Dict[str, set]:
    """For the search: index type -> the index ids (``product::<id>``) the caller may see.

    A type that is not in the dict is not filtered (other types, or a feature
    admin). Passed to the search so the filter applies before pagination,
    counts and facets.
    """
    allowed: Dict[str, set] = {}
    for kind, prefix in _ITEM_PREFIX_BY_KIND.items():
        if type_filter not in (None, "", kind):
            continue
        ids = readable_ids(ctx, kind)
        if ids is not None:
            allowed[kind] = {f"{prefix}{i}" for i in ids}
    return allowed


# --- Teams and projects: the rules of the REST list routes -----------------------

TEAMS_FEATURE = "teams"
PROJECTS_FEATURE = "projects"
DOMAINS_FEATURE = "data-domains"
TAGS_FEATURE = "tags"
PROJECT_TYPE = "project"
PROJECT_ITEM_PREFIX = "project::"


def has_feature_read_level(ctx: ToolContext, feature_id: str) -> bool:
    """Whether the caller has Read-only on ``feature_id``, as the REST GETs require."""
    return _caller(ctx).has_level(feature_id, FeatureAccessLevel.READ_ONLY)


def without_read_level(
    ctx: ToolContext, tool_name: str, feature_id: str, result: ToolResult, item_id: Any
) -> Optional[ToolResult]:
    """For a get tool: ``result`` (its own "not found" answer) when the caller lacks
    Read-only on ``feature_id`` (the REST GET answers 403), else None."""
    if has_feature_read_level(ctx, feature_id):
        return None
    return denied(ctx, tool_name, result, [str(item_id)])


def _sees_every_project(ctx: ToolContext) -> bool:
    caller = _caller(ctx)
    # ``project_ids`` is None for the configured admin groups (resolve_tool_caller).
    return caller.full_access or (
        caller.project_ids is None and has_feature_read_level(ctx, PROJECTS_FEATURE)
    )


def visible_project_ids(ctx: ToolContext, project_ids: Iterable[Any]) -> set:
    """The subset of ``project_ids`` the caller sees on ``GET /api/projects``.

    Read-only on ``projects``, then the list's rule, also applied by
    ``/api/search`` (``ProjectsManager.visible_project_ids``): the admin groups
    see every project, others the projects related to their teams' domains,
    and a caller without a user sees none. Fails closed.
    """
    ids = {str(i) for i in project_ids}
    if not ids or not has_feature_read_level(ctx, PROJECTS_FEATURE):
        return set()
    if _sees_every_project(ctx):
        return ids
    from src.controller.projects_manager import projects_manager

    caller = _caller(ctx)
    return projects_manager.visible_project_ids(
        ctx.db, sorted(ids),
        user_identifier=caller.email,
        user_groups=list(caller.groups or []),
        is_admin=False,
    )


def allowed_project_ids_by_type(
    ctx: ToolContext, type_filter: Optional[str] = None
) -> Dict[str, set]:
    """For ``global_search``: ``{"project": <the project index ids the caller sees>}``.

    Empty (not filtered) when the type is filtered out or the caller sees
    every project. Merged into ``allowed_ids_by_type``.
    """
    if type_filter not in (None, "", PROJECT_TYPE) or _sees_every_project(ctx):
        return {}
    if not has_feature_read_level(ctx, PROJECTS_FEATURE):
        return {PROJECT_TYPE: set()}
    key = "visible_project_ids:all"
    if key not in ctx.cache:
        ctx.cache[key] = _visible_project_list(ctx)
    return {PROJECT_TYPE: {f"{PROJECT_ITEM_PREFIX}{i}" for i in ctx.cache[key]}}


def _visible_project_list(ctx: ToolContext) -> set:
    """Ids of every project the caller sees on the list. Empty on a failed lookup
    (fail closed), which the savepoint keeps from aborting the caller's transaction."""
    from src.db_models.projects import ProjectDb

    try:
        with ctx.db.begin_nested():
            all_ids = [r[0] for r in ctx.db.query(ProjectDb.id).all()]
    except Exception:
        logger.exception("Project lookup for the search read rule failed; leaving projects out")
        return set()
    return visible_project_ids(ctx, all_ids)


# --- Assets: the rule of GET /api/assets/{id} ---------------------------------------

ASSETS_FEATURE = "assets"
# The entity type of an asset in tag assignments, semantic links and metadata rows.
ASSET_ENTITY_TYPE = "asset"
# Every asset index type (``asset-table``, ...; ``search_interfaces.TYPE_PREFIX_WILDCARD``).
ASSET_TYPES = "asset-*"
ASSET_ITEM_PREFIX = "asset::"
DOCUMENT_TYPE = "document"
DOCUMENT_ITEM_PREFIX = "document::"


def reads_every_asset(ctx: ToolContext) -> bool:
    """``assets`` READ_WRITE reads every asset, as on the REST routes."""
    caller = _caller(ctx)
    return caller.full_access or caller.has_level(ASSETS_FEATURE, FeatureAccessLevel.READ_WRITE)


def readable_asset_ids(ctx: ToolContext) -> Optional[set]:
    """Ids of the assets the caller may read; ``None`` when they read every asset.

    Others read the assets linked to a published Data Product
    (``SearchManager.readable_asset_ids``). Computed once per request; empty
    without a search manager or when the lookup fails (fail closed).
    """
    if reads_every_asset(ctx):
        return None
    key = "readable_ids:asset"
    if key not in ctx.cache:
        manager = ctx.search_manager
        ids: set = set()
        if manager is not None and ctx.db is not None:
            # In a savepoint, and empty on a failed lookup (fail closed), as the
            # product and contract lookups above.
            try:
                with ctx.db.begin_nested():
                    ids = set(manager.readable_asset_ids(
                        ctx.db, data_products_manager=ctx.data_products_manager,
                    ))
            except Exception:
                logger.exception("Readable asset lookup failed; leaving them out")
        ctx.cache[key] = ids
    return ctx.cache[key]


def _readable_document_item_ids(ctx: ToolContext, asset_ids: set) -> set:
    """Index ids of the imported documents the caller may see: every document of
    another entity, and those of the assets in ``asset_ids``. Empty on failure."""
    from src.db_models.metadata import DocumentMetadataDb as D

    try:
        rows = ctx.db.query(D.id, D.entity_type, D.entity_id).filter(
            D.source_path.isnot(None)).all()
    except Exception:
        logger.exception("Document lookup for the asset read rule failed; leaving them out")
        return set()
    return {
        f"{DOCUMENT_ITEM_PREFIX}{doc_id}" for doc_id, entity_type, entity_id in rows
        if str(entity_type or "").strip().lower() != "asset" or str(entity_id) in asset_ids
    }


def allowed_asset_ids_by_type(
    ctx: ToolContext, type_filter: Optional[str] = None
) -> Dict[str, set]:
    """For ``global_search``: the asset and document index ids the caller may see.

    An asset, and a document imported for an asset (its full text), follow the
    asset read rule, as ``/api/search`` (``SearchManager._apply_asset_visibility``).
    Empty (not filtered) for a caller who reads every asset, or who lacks
    Read-only on ``assets`` (``allowed_features`` drops those rows, of the
    ``assets`` feature, already). Merged into ``allowed_ids_by_type``.
    """
    if not has_feature_read_level(ctx, ASSETS_FEATURE):
        return {}
    asset_ids = readable_asset_ids(ctx)
    if asset_ids is None:
        return {}
    allowed: Dict[str, set] = {ASSET_TYPES: {f"{ASSET_ITEM_PREFIX}{i}" for i in asset_ids}}
    if type_filter in (None, "", DOCUMENT_TYPE):
        allowed[DOCUMENT_TYPE] = _readable_document_item_ids(ctx, asset_ids)
    return allowed


def owning_row(entity_type: str, entity_id: Any) -> Optional[Tuple[str, str]]:
    """``(kind, row id)`` whose read rule applies to the entity, or None."""
    kind = _KIND_BY_ENTITY_TYPE.get(str(entity_type or ""))
    if kind is None or entity_id is None:
        return None
    row_id = str(entity_id)
    if kind == CONTRACT_TYPE:
        row_id = row_id.split("#", 1)[0]
    return kind, row_id


def entity_is_unreadable(ctx: ToolContext, entity_type: str, entity_id: Any) -> bool:
    """True when the entity belongs to a product or contract the caller can't read,
    or is an asset the caller can't read (``readable_asset_ids``, any casing of ``asset``).

    Other entity types are not under a read rule here. An id without a
    committed row the caller may read counts as unreadable (fail closed).
    """
    if str(entity_type or "").strip().lower() == ASSET_ENTITY_TYPE:
        asset_ids = readable_asset_ids(ctx)
        if asset_ids is None:
            return False
        from src.common.asset_access import canonical_asset_id

        return canonical_asset_id(entity_id) not in asset_ids
    owner = owning_row(entity_type, entity_id)
    if owner is None:
        return False
    kind, row_id = owner
    ids = readable_ids(ctx, kind)
    return ids is not None and row_id not in ids


# Semantic links name an asset ``asset`` (or the older ``dataset``); both are asset ids.
ASSET_LINK_TYPES = frozenset({"asset", "dataset"})


def link_is_unreadable(ctx: ToolContext, entity_type: str, entity_id: Any) -> bool:
    """``entity_is_unreadable``, plus the asset read rule (``readable_asset_ids``) for a
    link to an asset, so a list of linked entities hides what GET /api/assets/{id} refuses."""
    if entity_is_unreadable(ctx, entity_type, entity_id):
        return True
    if str(entity_type or "").strip().lower() not in ASSET_LINK_TYPES:
        return False
    asset_ids = readable_asset_ids(ctx)
    return asset_ids is not None and str(entity_id) not in asset_ids


def graph_entity(iri: Any) -> Optional[Tuple[str, str]]:
    """``(entity_type, entity_id)`` of an app-entity graph node (``urn:ontos:<type>:<id>``)."""
    text = str(iri or "")
    if not text.startswith(_GRAPH_PREFIX):
        return None
    entity_type, sep, entity_id = text[len(_GRAPH_PREFIX):].partition(":")
    if not sep or entity_type not in _KIND_BY_ENTITY_TYPE or not entity_id:
        return None
    return entity_type, entity_id


def iri_is_unreadable(ctx: ToolContext, iri: Any) -> bool:
    """True for the graph node of a product or contract (or its schema/property), or of
    an asset (``urn:ontos:asset:<id>``), the caller can't read."""
    entity = graph_entity(iri)
    if entity is not None:
        return entity_is_unreadable(ctx, *entity)
    text = str(iri or "")
    if not text.startswith(_GRAPH_PREFIX):
        return False
    entity_type, sep, entity_id = text[len(_GRAPH_PREFIX):].partition(":")
    return (bool(sep and entity_id) and entity_type in ASSET_LINK_TYPES
            and link_is_unreadable(ctx, entity_type, entity_id))


def unreadable_target(
    ctx: ToolContext, tool_name: str, entity_type: str, entity_id: Any, error: str
) -> Optional[ToolResult]:
    """For tools that change or link an entity: ``error`` (the tool's own "not
    found" answer) when the entity belongs to a product or contract the caller
    can't read, else None. Checked before anything is read or written, so the
    answer is the same as for a missing id."""
    if not entity_is_unreadable(ctx, entity_type, entity_id):
        return None
    return denied(ctx, tool_name, ToolResult(success=False, error=error), [str(entity_id)])


PROJECT_MEMBERSHIP_CODE = "project_membership_required"


def project_refusal(ctx: ToolContext, project_id: Optional[str], what: str) -> Optional[ToolResult]:
    """The REST PUT's project rule: only a project member may edit ``what`` in a project."""
    if not project_id:
        return None
    caller = _caller(ctx)
    if caller.full_access or caller.project_ids is None or str(project_id) in caller.project_ids:
        return None
    return ToolResult(
        success=False,
        error=f"You must be a member of the project to edit this {what}",
        error_code=PROJECT_MEMBERSHIP_CODE,
    )


def denied(ctx: ToolContext, tool_name: str, result: ToolResult, ids: Iterable[str]) -> ToolResult:
    """Mark ``result`` as limited by the read rule (audit only) and log it."""
    ids = list(ids)
    if not ids:
        return result
    caller = _caller(ctx)
    logger.info(
        "[%s] read rule: %d item(s) answered as not found; caller=%s auth_path=%s",
        tool_name, len(ids), caller.email, caller.auth_path,
    )
    result.denied_reason = NOT_READABLE
    return result
