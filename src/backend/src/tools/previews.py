"""What a destructive MCP tool would remove, read without changing anything (#2190).

One builder per destructive tool, run by the MCP handler for the first call of a
two-call tool. A preview reads the same rows the tool would act on, applies the same
read rule (an entity the caller can't read is answered like a missing one), and counts
what goes with it: links, tags, subscribers, members, children. It is a snapshot: the
apply call acts on what exists when it runs.

A target that doesn't exist or isn't readable is a coded failure, and no token is
issued for it.
"""

import uuid
from typing import Any, Callable, Dict, Optional

from sqlalchemy import func

from src.common.logging import get_logger
from src.tools import read_access
from src.tools.base import ToolContext, ToolResult

logger = get_logger(__name__)

ENTITY_NOT_FOUND_CODE = "entity_not_found"
# Descendants counted when previewing a domain delete (the walk stops at this depth).
_MAX_DOMAIN_DEPTH = 20


def _not_found(message: str) -> ToolResult:
    return ToolResult(success=False, error=message, error_code=ENTITY_NOT_FOUND_CODE)


def _count(ctx: ToolContext, column: Any, *filters: Any) -> int:
    return int(ctx.db.query(func.count(column)).filter(*filters).scalar() or 0)


def _ok(tool: str, entity_type: str, entity_id: str, name: Optional[str],
        dependents: Dict[str, Any], **extra: Any) -> ToolResult:
    return ToolResult(success=True, data={
        "tool": tool,
        "entity_type": entity_type,
        "id": str(entity_id),
        "name": name,
        "dependents": dependents,
        "irreversible": True,
        **extra,
    })


def _tag_and_semantic_counts(ctx: ToolContext, entity_type: str, entity_id: str) -> Dict[str, int]:
    from src.db_models.semantic_links import EntitySemanticLinkDb
    from src.db_models.tags import EntityTagAssociationDb

    return {
        "tag_assignments": _count(
            ctx, EntityTagAssociationDb.id,
            EntityTagAssociationDb.entity_type == entity_type,
            EntityTagAssociationDb.entity_id == str(entity_id),
        ),
        "semantic_links": _count(
            ctx, EntitySemanticLinkDb.id,
            EntitySemanticLinkDb.entity_type == entity_type,
            EntitySemanticLinkDb.entity_id == str(entity_id),
        ),
    }


def _delete_data_product(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.data_products import DataProductDb, DataProductSubscriptionDb

    product_id = str(args["product_id"])
    missing = _not_found(f"Data product '{product_id}' not found")
    refusal = read_access.unreadable_target(ctx, tool, "data_product", product_id, missing.error)
    if refusal:
        refusal.error_code = ENTITY_NOT_FOUND_CODE
        return refusal
    product = ctx.db.get(DataProductDb, product_id)
    if product is None:
        return missing
    dependents = {
        "input_ports": len(product.input_ports or []),
        "output_ports": len(product.output_ports or []),
        "subscribers": _count(
            ctx, DataProductSubscriptionDb.id, DataProductSubscriptionDb.product_id == product_id
        ),
        **_tag_and_semantic_counts(ctx, "data_product", product_id),
    }
    return _ok(tool, "data_product", product_id, product.name, dependents,
               status=product.status, version=product.version)


def _delete_data_contract(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.data_contracts import DataContractDb

    contract_id = str(args["contract_id"])
    missing = _not_found(f"Data contract '{contract_id}' not found")
    refusal = read_access.unreadable_target(
        ctx, tool, "data_contract", contract_id, missing.error
    )
    if refusal:
        refusal.error_code = ENTITY_NOT_FOUND_CODE
        return refusal
    contract = ctx.db.get(DataContractDb, contract_id)
    if contract is None:
        return missing
    dependents = {
        "other_versions": _count(
            ctx, DataContractDb.id,
            DataContractDb.version_family_id == contract.version_family_id,
            DataContractDb.id != contract_id,
        ),
        "servers": len(contract.servers or []),
        "roles": len(contract.roles or []),
        **_tag_and_semantic_counts(ctx, "data_contract", contract_id),
    }
    return _ok(tool, "data_contract", contract_id, contract.name, dependents,
               status=contract.status, version=contract.version)


def _delete_domain(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.data_domains import DataDomain
    from src.db_models.domain_associations import EntityDomainAssociationDb

    domain_id = str(args["domain_id"])
    domain = ctx.db.get(DataDomain, domain_id)
    if domain is None:
        return _not_found(f"Domain '{domain_id}' not found")
    # The children go with the domain (cascade), so the whole subtree counts.
    frontier, descendants = [domain_id], 0
    for _ in range(_MAX_DOMAIN_DEPTH):
        children = [
            row[0] for row in ctx.db.query(DataDomain.id).filter(DataDomain.parent_id.in_(frontier))
        ] if frontier else []
        descendants += len(children)
        frontier = children
        if not frontier:
            break
    link = EntityDomainAssociationDb
    assigned = dict(
        ctx.db.query(link.entity_type, func.count(link.id))
        .filter(link.domain_id == domain_id)
        .group_by(link.entity_type).all()
    )
    dependents = {
        "child_domains_deleted_with_it": descendants,
        "assigned_entities": {str(k): int(v) for k, v in assigned.items()},
    }
    return _ok(tool, "data_domain", domain_id, domain.name, dependents)


def _delete_team(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.data_contracts import DataContractDb
    from src.db_models.data_products import DataProductDb
    from src.db_models.projects import project_team_association
    from src.db_models.teams import TeamDb

    team_id = str(args["team_id"])
    team = ctx.db.get(TeamDb, team_id)
    if team is None:
        return _not_found(f"Team '{team_id}' not found")
    dependents = {
        "members": len(team.members or []),
        "projects": _count(
            ctx, project_team_association.c.project_id,
            project_team_association.c.team_id == team_id,
        ),
        "owned_data_products": _count(
            ctx, DataProductDb.id, DataProductDb.owner_team_id == team_id
        ),
        "owned_data_contracts": _count(
            ctx, DataContractDb.id, DataContractDb.owner_team_id == team_id
        ),
    }
    return _ok(tool, "team", team_id, team.name, dependents)


def _delete_project(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.data_contracts import DataContractDb
    from src.db_models.data_products import DataProductDb
    from src.db_models.projects import ProjectDb

    project_id = str(args["project_id"])
    if not read_access.visible_project_ids(ctx, [project_id]):
        return read_access.denied(
            ctx, tool, _not_found(f"Project '{project_id}' not found"), [project_id]
        )
    project = ctx.db.get(ProjectDb, project_id)
    if project is None:
        return _not_found(f"Project '{project_id}' not found")
    dependents = {
        "teams": len(project.teams or []),
        "data_products": _count(ctx, DataProductDb.id, DataProductDb.project_id == project_id),
        "data_contracts": _count(ctx, DataContractDb.id, DataContractDb.project_id == project_id),
    }
    return _ok(tool, "project", project_id, project.name, dependents)


def _tag_row(ctx: ToolContext, tag_id: str) -> Any:
    from src.db_models.tags import TagDb

    try:
        return ctx.db.get(TagDb, uuid.UUID(str(tag_id)))
    except ValueError:
        return None


def _delete_tag(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.tags import EntityTagAssociationDb, TagDb

    tag_id = str(args["tag_id"])
    tag = _tag_row(ctx, tag_id)
    if tag is None:
        return _not_found(f"Tag '{tag_id}' not found")
    dependents = {
        "child_tags": _count(ctx, TagDb.id, TagDb.parent_id == tag.id),
        "assignments": _count(
            ctx, EntityTagAssociationDb.id, EntityTagAssociationDb.tag_id == tag.id
        ),
    }
    name = f"{tag.namespace.name}/{tag.name}" if getattr(tag, "namespace", None) else tag.name
    note = None
    if dependents["child_tags"]:
        note = "A tag with child tags is refused by the delete until its children are removed."
    return _ok(tool, "tag", tag_id, name, dependents, **({"note": note} if note else {}))


def _remove_tag_from_entity(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.tags import EntityTagAssociationDb

    entity_type, entity_id, tag_id = (
        str(args["entity_type"]), str(args["entity_id"]), str(args["tag_id"])
    )
    missing = _not_found(f"{entity_type} '{entity_id}' not found")
    refusal = read_access.unreadable_target(ctx, tool, entity_type, entity_id, missing.error)
    if refusal:
        refusal.error_code = ENTITY_NOT_FOUND_CODE
        return refusal
    tag = _tag_row(ctx, tag_id)
    assignment = None if tag is None else (
        ctx.db.query(EntityTagAssociationDb).filter(
            EntityTagAssociationDb.tag_id == tag.id,
            EntityTagAssociationDb.entity_type == entity_type,
            EntityTagAssociationDb.entity_id == entity_id,
        ).first()
    )
    if assignment is None:
        return _not_found(f"Tag '{tag_id}' is not assigned to {entity_type}:{entity_id}")
    return _ok(tool, "tag_assignment", tag_id, tag.name, {},
               target={"entity_type": entity_type, "entity_id": entity_id},
               assigned_value=assignment.assigned_value)


def _remove_semantic_link(ctx: ToolContext, tool: str, args: Dict[str, Any]) -> ToolResult:
    from src.db_models.semantic_links import EntitySemanticLinkDb

    link_id = str(args["link_id"])
    missing = _not_found(f"Semantic link '{link_id}' not found")
    try:
        link = ctx.db.get(EntitySemanticLinkDb, uuid.UUID(link_id))
    except ValueError:
        link = None
    if link is None:
        return missing
    refusal = read_access.unreadable_target(
        ctx, tool, link.entity_type, link.entity_id, missing.error
    )
    if refusal:
        refusal.error_code = ENTITY_NOT_FOUND_CODE
        return refusal
    return _ok(tool, "semantic_link", link_id, link.label or link.iri, {},
               iri=link.iri,
               target={"entity_type": link.entity_type, "entity_id": link.entity_id})


_BUILDERS: Dict[str, Callable[[ToolContext, str, Dict[str, Any]], ToolResult]] = {
    "delete_data_product": _delete_data_product,
    "delete_data_contract": _delete_data_contract,
    "delete_domain": _delete_domain,
    "delete_team": _delete_team,
    "delete_project": _delete_project,
    "delete_tag": _delete_tag,
    "remove_tag_from_entity": _remove_tag_from_entity,
    "remove_semantic_link": _remove_semantic_link,
}


def has_preview(tool_name: str) -> bool:
    return tool_name in _BUILDERS


def build_preview(ctx: ToolContext, tool_name: str, arguments: Dict[str, Any]) -> ToolResult:
    """The preview of ``tool_name(**arguments)``; the arguments must already be checked
    against the tool's schema (``missing_arguments``)."""
    return _BUILDERS[tool_name](ctx, tool_name, arguments)
