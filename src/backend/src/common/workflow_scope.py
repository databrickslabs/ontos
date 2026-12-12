"""Which workflow scopes an entity falls in (#1118).

A workflow's scope (``scope_config``: ``{"type": "domain" | "project" | "catalog", "ids": [...]}``,
or ``all``) limits it to entities inside it. When a trigger fires, the registry resolves the
entity's scopes here and passes them to ``process_workflow_repo.get_for_trigger``, which keeps a
scoped workflow only if the entity is in one of its ids. An entity with no domain (project,
catalog) is outside every workflow scoped by domain (project, catalog).

What each entity kind is in:

- ``domain``: the domains assigned to a data product, data contract or asset (every assigned
  domain, not just the primary one); a domain is in itself. A table or view fired by its UC
  name is in the domains of the asset at that location. An entity in a domain is also in every
  ancestor of it (its parent, the parent's parent, ...): a workflow scoped to a domain applies to
  its whole subtree.
- ``project``: the project of a data product or data contract; a project is in itself.
- ``catalog``: the first part of a catalog, schema, table or view name; for a metric view (fired
  by its asset id), the catalog of the asset's location.

For those kinds the event's ``entity_data`` counts too (``domain_ids``, ``primary_domain_id``,
``domain_id``, ``project_id``, ``catalog_name``), so a ``before_create`` gate sees the scope of an
entity that isn't stored yet.

``None`` means the scope is unknown and isn't checked (scoped workflows run, as before #1118): for
kinds that have no scope here (access grants, roles, jobs, users, concepts, ...), and for a product,
contract or asset that isn't stored (any more, e.g. an ``on_delete`` fired after the delete) and whose
payload names no scope.
"""
from typing import Any, Dict, Iterable, Optional, Set

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.models.process_workflows import EntityType

logger = get_logger(__name__)

SCOPE_DOMAIN, SCOPE_PROJECT, SCOPE_CATALOG = "domain", "project", "catalog"

# Workflow entity type -> the entity_type key of entity_domain_associations
_DOMAIN_ENTITY_TYPES = {
    EntityType.DATA_PRODUCT: "data_product",
    EntityType.DATA_CONTRACT: "data_contract",
}
_UC_NAMED = {EntityType.CATALOG, EntityType.SCHEMA, EntityType.TABLE, EntityType.VIEW}
_ASSET_BACKED = {EntityType.TABLE, EntityType.VIEW, EntityType.METRIC_VIEW}
# The kinds that have a scope; the others' is unknown (None).
SCOPED_ENTITY_TYPES = frozenset(set(_DOMAIN_ENTITY_TYPES) | _UC_NAMED | _ASSET_BACKED
                                | {EntityType.DOMAIN, EntityType.PROJECT})


def _strings(values: Iterable[Any]) -> Set[str]:
    return {str(v).strip() for v in values if v is not None and str(v).strip()}


def _ids(value: Any) -> list:
    """A payload id list: a string is one id; a domain object or dict gives its ``id``."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple, set)) else [value]
    out = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("id")
        elif not isinstance(item, (str, int)):
            item = getattr(item, "id", None)
        if item is not None:
            out.append(item)
    return out


def _from_entity_data(data: Optional[Dict[str, Any]]) -> Dict[str, Set[str]]:
    """Scope hints the event's payload carries (an entity not stored yet, a create's form)."""
    out: Dict[str, Set[str]] = {}
    if not isinstance(data, dict):
        return out
    domains = _ids(data.get("domain_ids") or data.get("domainIds"))
    for key in ("primary_domain_id", "primaryDomainId", "domain_id", "domainId"):
        domains += _ids(data.get(key))
    if _strings(domains):
        out[SCOPE_DOMAIN] = _strings(domains)
    project = data.get("project_id") or data.get("projectId")
    if project:
        out[SCOPE_PROJECT] = _strings([project])
    catalog = data.get("catalog_name") or data.get("catalogName")
    if catalog:
        out[SCOPE_CATALOG] = _strings([catalog])
    return out


def _asset_by_id_or_location(db: Session, entity_id: str):
    from src.db_models.assets import AssetDb

    try:
        import uuid
        return db.get(AssetDb, uuid.UUID(entity_id))
    except (ValueError, TypeError):
        name = entity_id.replace("`", "").strip().lower()
        return db.query(AssetDb).filter(func.lower(AssetDb.location) == name).first()


def resolve_entity_scopes(
    db: Session,
    entity_type: EntityType,
    entity_id: Optional[str],
    entity_data: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Set[str]]]:
    """The scopes (type -> ids) the entity is in; empty when it's in none; None when unknown."""
    from src.repositories.entity_domain_association_repository import entity_domain_repo

    if entity_type not in SCOPED_ENTITY_TYPES:
        return None
    scopes = _from_entity_data(entity_data)
    hinted = bool(scopes)
    stored = True

    def add(scope: str, values: Iterable[Any]) -> None:
        values = _strings(values)
        if values:
            scopes.setdefault(scope, set()).update(values)

    entity_id = str(entity_id or "").strip()
    if not entity_id:
        return scopes if hinted else None
    if entity_type == EntityType.DOMAIN:
        # A domain being created (or one deleted already) names its parent in the payload.
        add(SCOPE_DOMAIN, [entity_id] + _ids((entity_data or {}).get("parent_id") or (entity_data or {}).get("parentId")))
    elif entity_type == EntityType.PROJECT:
        add(SCOPE_PROJECT, [entity_id])
    if entity_type in _DOMAIN_ENTITY_TYPES:
        key = _DOMAIN_ENTITY_TYPES[entity_type]
        add(SCOPE_DOMAIN, [a.domain_id for a in entity_domain_repo.get_associations_for_entity(
            db, entity_type=key, entity_id=entity_id)])
        if entity_type == EntityType.DATA_PRODUCT:
            from src.db_models.data_products import DataProductDb as Model
        else:
            from src.db_models.data_contracts import DataContractDb as Model
        row = db.get(Model, entity_id)
        if row is not None:
            add(SCOPE_PROJECT, [getattr(row, "project_id", None)])
        else:
            stored = False
    if entity_type == EntityType.CATALOG or (entity_type in _UC_NAMED and "." in entity_id):
        add(SCOPE_CATALOG, [entity_id.split(".", 1)[0]])
    if entity_type in _ASSET_BACKED:
        asset = _asset_by_id_or_location(db, entity_id)
        if asset is not None:
            add(SCOPE_DOMAIN, [a.domain_id for a in entity_domain_repo.get_associations_for_entity(
                db, entity_type="asset", entity_id=str(asset.id))])
            if asset.location and "." in asset.location:
                add(SCOPE_CATALOG, [asset.location.split(".", 1)[0]])
        elif entity_type == EntityType.METRIC_VIEW:
            stored = False
    if not stored and not hinted:
        return None  # e.g. an on_delete after the delete: the scope can't be told
    return scopes


# Bounds the walk up the domain tree (a parent_id cycle in bad data ends there too).
_MAX_DOMAIN_DEPTH = 50


def with_ancestor_domains(db: Session, scopes: Optional[Dict[str, Set[str]]]) -> Optional[Dict[str, Set[str]]]:
    """``scopes`` with every ancestor of its domains added: a workflow scoped to a domain applies to the
    entities of its child domains, at any depth. ``get_for_trigger`` and the fail-closed gate fallback call
    it when a candidate is scoped to a domain. The lookup runs in a savepoint; a failure keeps the scopes as
    they are (logged), without aborting the caller's transaction."""
    if not scopes or not scopes.get(SCOPE_DOMAIN):
        return scopes
    from src.db_models.data_domains import DataDomain

    seen = set(scopes[SCOPE_DOMAIN])
    frontier = set(seen)
    try:
        with db.begin_nested():
            for _ in range(_MAX_DOMAIN_DEPTH):
                parents = {str(p) for (p,) in db.query(DataDomain.parent_id).filter(
                    DataDomain.id.in_(list(frontier)), DataDomain.parent_id.isnot(None)).all()} - seen
                if not parents:
                    break
                seen |= parents
                frontier = parents
            else:
                logger.warning("Domain tree deeper than %d levels above %s: higher ancestors not checked",
                               _MAX_DOMAIN_DEPTH, sorted(scopes[SCOPE_DOMAIN]))
    except Exception as e:
        logger.warning("Could not resolve the parent domains of %s: %s", sorted(scopes[SCOPE_DOMAIN]), e)
        return scopes
    out = {k: set(v) for k, v in scopes.items()}
    out[SCOPE_DOMAIN] = seen
    return out


def workflow_in_scope(scope_config: Optional[Dict[str, Any]], scopes: Dict[str, Set[str]]) -> bool:
    """Does a workflow with this ``scope_config`` apply to an entity in ``scopes``?"""
    if not isinstance(scope_config, dict):
        return True  # nothing readable to restrict it
    scope_type = str(scope_config.get("type") or "all").lower()
    if scope_type == "all":
        return True
    ids = _strings(scope_config.get("ids") or [])
    have = scopes.get(scope_type, set())
    if scope_type == SCOPE_CATALOG:  # Unity Catalog names are case-insensitive
        ids, have = {i.lower() for i in ids}, {h.lower() for h in have}
    return bool(ids & have)


def merge_scopes(scopes: Optional[Dict[str, Set[str]]], scope_type: Optional[str],
                 scope_id: Optional[str]) -> Optional[Dict[str, Set[str]]]:
    """``scopes`` plus one explicitly given (type, id); None when neither is known."""
    if not (scope_type and scope_id):
        return scopes
    out = {k: set(v) for k, v in (scopes or {}).items()}
    out.setdefault(str(scope_type).lower(), set()).add(str(scope_id))
    return out
