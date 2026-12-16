"""
Data Contracts tools for LLM.

Tools for searching, creating, updating, and deleting data contracts.
"""

import asyncio
import json
from typing import Any, Dict, List, Optional, Tuple
from src.common.features import FeatureAccessLevel
from src.tools.write_audit import (
    agent_status_refusal, audit_change, audited, caller_email, next_step_hint,
)
from src.tools import read_access
from src.tools import visibility as vis

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.controller.lifecycle_fields import (
    LIFECYCLE_AUDIT_ACTIONS, contract_status_audit, deprecation_details_from_strings,
)
from src.tools.base import (
    ANY_CALLER,
    INVALID_TRANSITION_CODE, BaseTool, ToolContext, ToolResult, invalid_transition, tool_failure,
)

logger = get_logger(__name__)


# The update tool's answer to a sunset_date that isn't YYYY-MM-DD
INVALID_SUNSET_DATE = "Invalid sunset_date: expected YYYY-MM-DD"
INVALID_SUNSET_DATE_CODE = "sunset_date_invalid"


def _original_id_from_props(custom_properties) -> Optional[str]:
    """Return the preserved YAML id (``ontosOriginalId``) from a contract's
    customProperties. Contracts expose customProperties as a dict (not a list
    of CustomProperty like products), so this is a direct lookup."""
    if not custom_properties:
        return None
    if isinstance(custom_properties, dict):
        value = custom_properties.get('ontosOriginalId')
        return value if value else None
    # Defensive: fall back to the list-of-objects shape used elsewhere.
    for prop in custom_properties:
        name = getattr(prop, 'property', None) if not isinstance(prop, dict) else prop.get('property')
        if name == 'ontosOriginalId':
            value = getattr(prop, 'value', None) if not isinstance(prop, dict) else prop.get('value')
            return value if value else None
    return None


def _serialize_contract(contract) -> Dict[str, Any]:
    """Full-detail dict for a single data contract.

    Shared by get_data_contract and the bulk get_data_contracts so both return
    the identical shape.
    """
    desc = getattr(contract, 'description', None)
    desc_purpose = getattr(desc, 'purpose', None) if desc is not None else None

    # ODCS team: a flat List[TeamMember] on DataContractRead (not wrapped in a
    # Team object like products). Project username/name/role so an agent can
    # answer ownership questions. dateIn/dateOut/replacedByUsername omitted.
    team = []
    for member in (getattr(contract, 'team', None) or []):
        if member is None:
            continue
        team.append({
            "username": getattr(member, 'username', None),
            "name": getattr(member, 'name', None),
            "role": getattr(member, 'role', None),
        })

    return {
        "id": contract.id,
        "name": contract.name,
        "domain": getattr(contract, 'domain', None),
        "description": desc_purpose,
        "status": contract.status,
        "version": contract.version,
        "owner_team_name": getattr(contract, 'owner_team_name', None),
        "team": team,
        "data_product": getattr(contract, 'dataProduct', None),
        # Preserved original id when adopt_ids=false (or the YAML id was invalid /
        # colliding) — enables upstream-reference reconciliation.
        "original_id": _original_id_from_props(getattr(contract, 'customProperties', None)),
        # Lifecycle timestamps — DataContractRead stores these as pre-serialized
        # ISO strings (unlike products which hold datetime objects).
        "created_at": getattr(contract, 'created', None),
        "updated_at": getattr(contract, 'updated', None),
        "published_at": getattr(contract, 'published_at', None),
        "url": f"/data-contracts/{contract.id}",
    }


DATA_CONTRACTS_FEATURE_ID = "data-contracts"
# A before_update workflow failed: PUT /data-contracts/{id} answers 400 and
# nothing is written.
UPDATE_BLOCKED_CODE = "update_blocked"


def _transition_status(
    ctx: ToolContext, tool_name: str, contract_id: str, from_status: str, status: str,
    **kwargs: Any,
) -> Any:
    """The change-status route's call (the caller for the gates), audited as the route does
    (``DEPRECATE`` / ``RETIRE`` for those targets, ``CHANGE_STATUS`` otherwise).

    ``kwargs`` go to ``transition_status``.
    """
    from src.controller.lifecycle_service import lifecycle_service
    from src.repositories.data_contracts_repository import data_contract_repo

    details = {"contract_id": contract_id, "from": from_status}
    # By the target's Stage Category in the contract's lifecycle stage group
    contract = data_contract_repo.get(ctx.db, id=contract_id)
    category = (
        lifecycle_service.group_for(ctx.db, 'data_contract', contract).category(status)
        if contract is not None else None
    )
    action = LIFECYCLE_AUDIT_ACTIONS.get(category or status.lower(), "CHANGE_STATUS")
    with audited(ctx, DATA_CONTRACTS_FEATURE_ID, tool_name, action, details) as outcome:
        updated = ctx.data_contracts_manager.transition_status(
            db=ctx.db, contract_id=contract_id, new_status=status,
            current_user=caller_email(ctx), **kwargs,
        )
        details.update(contract_status_audit(updated, contract_id, from_status, status)[1])
        outcome["success"] = True
    return updated


def _check_transition(
    ctx: ToolContext, tool_name: str, contract_id: str, from_status: str, status: str,
    deprecation: Any,
) -> None:
    """A status change's checks and gates before the call writes its fields
    (``check_transition_gates``); a refusal is audited as ``_transition_status``
    audits it, and raised."""
    try:
        ctx.data_contracts_manager.check_transition_gates(
            db=ctx.db, contract_id=contract_id, new_status=status,
            current_user=caller_email(ctx), deprecation=deprecation,
        )
    except Exception:
        action = LIFECYCLE_AUDIT_ACTIONS.get(status.lower(), "CHANGE_STATUS")
        audit_change(ctx, DATA_CONTRACTS_FEATURE_ID, tool_name, action, False, {
            "contract_id": contract_id, "from": from_status,
        })
        raise


def _update_refusal(
    ctx: ToolContext, tool_name: str, contract: Any, changes: Dict[str, Any]
) -> Tuple[Optional[ToolResult], List[Any]]:
    """The PUT route's before_update gates (``run_update_gates``).

    ``(refusal, executions)``: the refusal is None when the contract may be
    updated, and the update gets the executions (their tag steps' changes are
    written with it). A ``fail_closed`` gate that couldn't be evaluated raises
    its coded error, audited here as a refused update.
    """
    contract_id = str(contract.id)
    try:
        passed, executions = ctx.data_contracts_manager.run_update_gates(
            ctx.db, contract, changes, caller_email(ctx)
        )
    except CodedValueError as err:
        audit_change(ctx, DATA_CONTRACTS_FEATURE_ID, tool_name, "UPDATE", False, {
            "params": {"contract_id": contract_id}, "error_code": err.code,
        })
        raise
    if passed:
        return None, executions
    from src.common.workflow_triggers import (
        describe_failed_executions, failed_execution_reasons,
    )
    audit_change(ctx, DATA_CONTRACTS_FEATURE_ID, tool_name, "UPDATE", False, {
        "params": {"contract_id": contract_id}, "error_code": UPDATE_BLOCKED_CODE,
    })
    return ToolResult(
        success=False,
        error=f"Update blocked by workflow: {describe_failed_executions(executions)}",
        error_code=UPDATE_BLOCKED_CODE,
        data={"contract_id": contract_id, "reasons": failed_execution_reasons(executions)},
    ), executions


class CreateDraftDataContractTool(BaseTool):
    """Create a new draft data contract based on schema information."""
    
    name = "create_draft_data_contract"
    category = "data_contracts"
    description = "Create a new draft data contract based on schema information. The contract will be created in 'draft' status for user review. Use after exploring a catalog schema to formalize a data asset."
    parameters = {
        "name": {
            "type": "string",
            "description": "Name for the contract (e.g., 'Customer Master Data Contract')"
        },
        "description": {
            "type": "string",
            "description": "Business description of what this contract governs"
        },
        "domain": {
            "type": "string",
            "description": "Business domain (e.g., 'Customer', 'Sales', 'Finance')"
        },
        "tables": {
            "type": "array",
            "description": "List of tables to include in the contract schema",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Table name"},
                    "full_name": {"type": "string", "description": "Fully qualified table name (catalog.schema.table)"},
                    "description": {"type": "string", "description": "Table description"},
                    "columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "type": {"type": "string"},
                                "description": {"type": "string"}
                            }
                        }
                    }
                }
            }
        }
    }
    required_params = ["name", "description", "domain"]
    required_scope = "contracts:write"
    required_permission = ("data-contracts", FeatureAccessLevel.READ_WRITE)
    
    async def execute(
        self,
        ctx: ToolContext,
        name: str,
        description: str,
        domain: str,
        tables: Optional[List[Dict[str, Any]]] = None
    ) -> ToolResult:
        """Create a draft data contract from schema information."""
        logger.info(f"[create_draft_data_contract] Starting - name='{name}', domain={domain}, tables={len(tables) if tables else 0}")
        
        if not ctx.data_contracts_manager:
            logger.error(f"[create_draft_data_contract] FAILED: Data contracts manager not available")
            return ToolResult(success=False, error="Data contracts manager not available")
        
        try:
            logger.debug(f"[create_draft_data_contract] Building contract data for '{name}'")
            
            # Build schema objects from tables
            schema_objects = []
            if tables:
                for table in tables:
                    properties = []
                    for col in table.get("columns", []):
                        properties.append({
                            "property": col.get("name"),
                            "logicalType": col.get("type", "string"),
                            "physicalType": col.get("type", "STRING"),
                            "businessName": col.get("name"),
                            "description": col.get("description", "")
                        })
                    
                    schema_objects.append({
                        "name": table.get("name"),
                        "physicalName": table.get("full_name") or table.get("name"),
                        "description": table.get("description", ""),
                        "properties": properties
                    })
            
            # Build contract data in ODCS format
            contract_data = {
                "apiVersion": "v3.1.0",
                "kind": "DataContract",
                "name": name,
                "version": "0.1.0",
                "status": "draft",
                "domain": domain,
                "description": {
                    "purpose": description
                },
                "schema": schema_objects
            }
            
            # Create the contract. The caller is its draft owner, as with POST
            # /data-contracts, so they can read and edit it afterwards.
            audit_details: Dict[str, Any] = {"params": {"contract_name": name}}
            with audited(
                ctx, DATA_CONTRACTS_FEATURE_ID, self.name, "CREATE", audit_details
            ) as outcome:
                created = ctx.data_contracts_manager.create_contract_with_relations(
                    db=ctx.db,
                    contract_data=contract_data,
                    current_user=caller_email(ctx),
                )
                audit_details["created_resource_id"] = str(created.id)
                outcome["success"] = True
            # The on_create workflows of POST /data-contracts.
            ctx.data_contracts_manager.fire_create_trigger(ctx.db, created, caller_email(ctx))
            
            logger.info(f"[create_draft_data_contract] SUCCESS: Created contract id={created.id}, name={created.name}")
            return ToolResult(
                success=True,
                data={
                    "success": True,
                    "contract_id": created.id,
                    "name": created.name,
                    "version": created.version,
                    "status": created.status,
                    "message": f"Draft contract '{name}' created successfully. Review and publish it in the Data Contracts UI.",
                    "url": f"/data-contracts/{created.id}"
                }
            )
            
        except Exception as e:
            return ToolResult(success=False, **tool_failure("create_draft_data_contract", e))


class UpdateDataContractTool(BaseTool):
    """Update an existing data contract's properties."""
    
    name = "update_data_contract"
    category = "data_contracts"
    description = (
        "Update an existing data contract's properties like domain, description, or status. "
        "It can move the contract into and through review, deprecate and retire it, but "
        "not into a released (active-category) stage: that is done in the Ontos UI, "
        "for every caller."
    )
    parameters = {
        "contract_id": {
            "type": "string",
            "description": "ID of the data contract to update"
        },
        "domain": {
            "type": "string",
            "description": "New business domain"
        },
        "description": {
            "type": "string",
            "description": "New business description/purpose"
        },
        "status": {
            "type": "string",
            "description": (
                "New status: a stage key of the contract's lifecycle stage group (draft, "
                "active, deprecated, retired, ... by default; a custom group has its own "
                "stages). Applied as a lifecycle transition: only an allowed transition, "
                "and status change workflows can block it. A stage of the active "
                "(released) category, e.g. active, is refused for every caller of this "
                "tool (code agent_status_change_requires_ui): publishing and "
                "reactivating are done in the Ontos UI and its review workflow."
            ),
        },
        "deprecation_reason": {
            "type": "string",
            "description": "Why the contract is deprecated (required with status deprecated)"
        },
        "sunset_date": {
            "type": "string",
            "description": (
                "Date the contract stops being supported, YYYY-MM-DD "
                "(with status deprecated; not in the past)"
            )
        },
        "replacement_id": {
            "type": "string",
            "description": "ID of the contract that replaces it (with status deprecated)"
        }
    }
    required_params = ["contract_id"]
    required_scope = "contracts:write"
    required_permission = ("data-contracts", FeatureAccessLevel.READ_WRITE)
    
    async def execute(
        self,
        ctx: ToolContext,
        contract_id: str,
        domain: Optional[str] = None,
        description: Optional[str] = None,
        status: Optional[str] = None,
        deprecation_reason: Optional[str] = None,
        sunset_date: Optional[str] = None,
        replacement_id: Optional[str] = None,
    ) -> ToolResult:
        """Update an existing data contract."""
        logger.info(f"[update_data_contract] Starting - contract_id={contract_id}, domain={domain}, status={status}")
        
        if not ctx.data_contracts_manager:
            logger.error(f"[update_data_contract] FAILED: Data contracts manager not available")
            return ToolResult(success=False, error="Data contracts manager not available")

        # A contract the caller can't read is answered like a missing one; one
        # in a project needs a project member, as on PUT /api/data-contracts/{id}.
        refusal = read_access.unreadable_target(
            ctx, self.name, "data_contract", contract_id,
            f"Data contract '{contract_id}' not found",
        )
        if refusal:
            return refusal
        from src.repositories.data_contracts_repository import data_contract_repo as _repo
        target = _repo.get(ctx.db, id=contract_id)
        refusal = read_access.project_refusal(
            ctx, getattr(target, "project_id", None), "contract"
        )
        if refusal:
            return refusal
        
        try:
            # Build update data
            update_data: Dict[str, Any] = {}
            if domain is not None:
                update_data["domain"] = domain
            if description is not None:
                update_data["description"] = {"purpose": description}
            
            if not update_data and status is None:
                return ToolResult(
                    success=False,
                    error="No fields to update. Provide at least one of: domain, description, status"
                )

            # A status change goes through the lifecycle transition (allowed
            # transitions, before_status_change gates), like the change-status
            # route; an update can't change it. Checked first, written last: a
            # refused or failed field update leaves the status as it was.
            transition = None
            updated = None
            if status is not None:
                # As the refusal reads it: a padded stage key is the same stage
                status = status.strip()
                from src.repositories.data_contracts_repository import data_contract_repo
                current = data_contract_repo.get(ctx.db, id=contract_id)
                if not current:
                    return ToolResult(
                        success=False,
                        error=f"Data contract '{contract_id}' not found"
                    )
                current_status = (current.status or 'draft').lower()
                if current_status != status.lower():
                    agent_refusal = agent_status_refusal(
                        ctx, self.name, DATA_CONTRACTS_FEATURE_ID, 'data_contract', current,
                        status, {"contract_id": contract_id, "from": current_status},
                    )
                    if agent_refusal:
                        return agent_refusal
                    # The contract's lifecycle stage group, as transition_status checks it
                    from src.controller.lifecycle_service import lifecycle_service
                    allowed = lifecycle_service.allowed_target_keys(
                        ctx.db, 'data_contract', current
                    )
                    if status.lower() not in allowed:
                        # A refused attempt is audited to the caller, as for a product
                        audit_change(
                            ctx, DATA_CONTRACTS_FEATURE_ID, self.name,
                            # By the target's Stage Category, as transition_status
                            LIFECYCLE_AUDIT_ACTIONS.get(
                                lifecycle_service.group_for(
                                    ctx.db, 'data_contract', current
                                ).category(status.lower()) or status.lower(),
                                "CHANGE_STATUS",
                            ), False,
                            {"contract_id": contract_id, "from": current_status},
                        )
                        hint = lifecycle_service.next_step_hint(
                            ctx.db, 'data_contract', current, status.lower()
                        )
                        return ToolResult(
                            success=False,
                            **invalid_transition(current_status, status.lower(), allowed, hint),
                        )
                    try:
                        deprecation = deprecation_details_from_strings(
                            deprecation_reason, sunset_date, replacement_id
                        )
                    except ValueError:
                        return ToolResult(
                            success=False, error=INVALID_SUNSET_DATE,
                            error_code=INVALID_SUNSET_DATE_CODE,
                        )
                    transition = (current_status, status.lower(), deprecation)
                else:
                    updated = current

            # With fields, the status change's checks and before_status_change gates
            # run first (a refusal writes nothing), then the before_update gates of
            # PUT /data-contracts/{id} and the update, then the status write, so a
            # refused or failed update writes no status either. A status change
            # alone runs only the before_status_change gates, as change-status.
            if transition is not None and update_data:
                _check_transition(ctx, self.name, contract_id, *transition)
            gate_executions: List[Any] = []
            if update_data:
                if not target:
                    return ToolResult(
                        success=False,
                        error=f"Data contract '{contract_id}' not found"
                    )
                refusal, gate_executions = _update_refusal(ctx, self.name, target, update_data)
                if refusal:
                    return refusal

            # Update the contract
            if update_data:
                details = {"params": {"contract_id": contract_id}}
                with audited(
                    ctx, DATA_CONTRACTS_FEATURE_ID, self.name, "UPDATE", details
                ) as outcome:
                    updated = ctx.data_contracts_manager.update_contract_with_relations(
                        db=ctx.db,
                        contract_id=contract_id,
                        contract_data=update_data,
                        current_user=caller_email(ctx),
                        gate_executions=gate_executions,
                    )
                    if updated is not None:
                        details["updated_resource_id"] = contract_id
                        outcome["success"] = True
                if updated is not None:
                    # The on_update workflows of PUT /data-contracts/{id}; a status
                    # change alone fires on_status_change only, as change-status.
                    ctx.data_contracts_manager.fire_update_trigger(
                        ctx.db, contract_id, updated, update_data, caller_email(ctx)
                    )

            if transition is not None:
                from_status, to_status, deprecation = transition
                updated = _transition_status(
                    ctx, self.name, contract_id, from_status, to_status,
                    deprecation=deprecation, gates_checked=bool(update_data),
                )
            
            if not updated:
                return ToolResult(
                    success=False,
                    error=f"Data contract '{contract_id}' not found"
                )
            
            # The domain lives in the entity-domain associations, not on the row.
            from src.repositories.entity_domain_association_repository import entity_domain_repo
            assigned = entity_domain_repo.get_domains_for_entity(
                ctx.db, entity_type="data_contract", entity_id=str(updated.id)
            )
            primary = next((d for d in assigned if d.is_primary), None)
            domain_name = (primary or (assigned[0] if assigned else None))
            domain_name = domain_name.domain_name if domain_name else None

            logger.info(f"[update_data_contract] SUCCESS: Updated contract id={updated.id}")
            return ToolResult(
                success=True,
                data={
                    "success": True,
                    "contract_id": updated.id,
                    "name": updated.name,
                    "domain": domain_name,
                    "status": updated.status,
                    "message": f"Contract '{updated.name}' updated successfully.",
                    "url": f"/data-contracts/{updated.id}"
                }
            )
            
        except CodedValueError as err:
            # An expected, app-written error (a deprecation the details don't allow,
            # a status change a workflow blocks): no SQL or internal text, so its
            # message and code go to the client, like the API's coded 400.
            # Anything else stays generic (tool_failure).
            error = str(err)
            if err.code == INVALID_TRANSITION_CODE and status is not None:
                hint = next_step_hint(ctx, 'data_contract', contract_id, status)
                error = f"{error} {hint}" if hint else error
            return ToolResult(success=False, error=error, error_code=err.code or None)
        except Exception as e:
            return ToolResult(success=False, **tool_failure("update_data_contract", e))


class SearchDataContractsTool(BaseTool):
    """Search for data contracts via the shared, tokenized search index."""

    name = "search_data_contracts"
    alternative_scopes = ("search:read",)  # #1871
    category = "data_contracts"
    description = (
        "Search data contracts by name, domain, description or tags. Use FEW BROAD "
        "terms, not full sentences — each term is matched independently and results are "
        "ranked by relevance. Narrow with the 'domain'/'status' filters and page with "
        "'offset' instead of broadening the query. Leave 'query' empty (or '*') to list "
        "contracts; the response is always paginated and includes 'total_count', "
        "'has_more' and (by default) 'facets' so you can refine rather than fetch "
        "everything. Set include_facets=false to skip the facet block on cheap list "
        "calls, or fields=['title','status'] to narrow each row. "
        + vis.VISIBILITY_DESCRIPTION
    )
    parameters = {
        "query": {
            "type": "string",
            "description": "Search terms (e.g., 'orders', 'customer'). Empty or '*' lists all contracts."
        },
        "domain": {
            "type": "string",
            "description": "Optional filter by domain."
        },
        "status": {
            "type": "string",
            "description": (
                "Optional filter by status: a stage key (draft, active, deprecated, ... "
                "by default, or a custom stage)."
            )
        },
        "limit": {
            "type": "integer",
            "description": "Max results to return (default: 25, max: 100)."
        },
        "offset": {
            "type": "integer",
            "description": "Number of results to skip for pagination (default: 0)."
        },
        "include_facets": {
            "type": "boolean",
            "description": "Include the global facets block (domain/status/owner/tags counts). "
                           "Default true. Set false on cheap list calls to save tokens.",
        },
        "fields": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional allowlist of result-row keys to keep (e.g. ['title','status']). "
                           "'id' is always included. Shrinks payload for 'then fetch details' flows.",
        },
        "visibility": vis.VISIBILITY_PARAM,
        "min_certification_level": vis.MIN_CERTIFICATION_PARAM,
        "include_history": vis.INCLUDE_HISTORY_PARAM,
    }
    required_params = ["query"]
    required_scope = "contracts:read"
    required_permission = ANY_CALLER

    async def execute(
        self,
        ctx: ToolContext,
        query: str = "",
        domain: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
        include_facets: bool = True,
        fields: Optional[List[str]] = None,
        visibility: Optional[str] = None,
        min_certification_level: Optional[int] = None,
        include_history: bool = False,
    ) -> ToolResult:
        """Search data contracts over the shared in-memory index."""
        logger.info(
            f"[search_data_contracts] Starting - query='{query}', domain={domain}, "
            f"status={status}, limit={limit}, offset={offset}, "
            f"include_facets={include_facets}, fields={fields}"
        )

        if not ctx.search_manager:
            logger.warning("[search_data_contracts] FAILED: search_manager is None")
            return ToolResult(success=False, error="Search not available", data={"contracts": []})

        # Reject unknown `fields` names loudly instead of silently dropping them
        # (otherwise `fields=['name']` returns just `{id}` without hint — #954
        # reviewer note). The row key is `title`, not `name`.
        from src.controller.search_scoring import KNOWN_RESULT_FIELDS
        if fields:
            unknown = [f for f in fields if f not in KNOWN_RESULT_FIELDS]
            if unknown:
                return ToolResult(
                    success=False,
                    error=(
                        f"unknown fields: {sorted(unknown)}. "
                        f"known: {sorted(KNOWN_RESULT_FIELDS)}"
                    ),
                    data={"contracts": []},
                )

        search_filters = {"domain": domain, "status": status}
        applied = vis.applied_visibility(ctx, visibility)
        if applied is None:
            return vis.invalid_visibility(visibility, **{"contracts": []})

        try:
            # The read rule and the visibility, before pagination and facets.
            # Both searches run off the event loop: the query may be embedded
            # by a remote endpoint (#1061, #1097 review).
            allowed = await vis.allowed_ids_by_type(
                ctx, "data-contract", visibility=applied,
                min_certification_level=min_certification_level,
                include_history=include_history, query=query, filters=search_filters,
            )
            data = await asyncio.to_thread(
                ctx.search_manager.query_index,
                query,
                type_filter="data-contract",
                filters=search_filters,
                limit=limit,
                offset=offset,
                include_facets=include_facets,
                fields=fields,
                allowed_ids_by_type=allowed,
            )
            vis.annotate(ctx, data["results"], default_type="data-contract")
            # Tool name already carries the type; `link` is a UI-only route path.
            # Neither helps an MCP agent, so drop them from every record.
            for r in data["results"]:
                r.pop("type", None)
                r.pop("link", None)
            logger.info(
                f"[search_data_contracts] SUCCESS: returned {data['returned']} of "
                f"{data['total_count']} matching contracts"
            )
            return ToolResult(
                success=True,
                data={
                    "contracts": data["results"],
                    "total_found": data["total_count"],
                    "returned": data["returned"],
                    "offset": data["offset"],
                    "limit": data["limit"],
                    "has_more": data["has_more"],
                    "facets": data["facets"],
                    "query": query,
                    "visibility": applied,
                },
            )

        except Exception as e:
            return ToolResult(success=False, **tool_failure("search_data_contracts", e), data={"contracts": []})


class GetDataContractTool(BaseTool):
    """Get a data contract by ID."""
    
    name = "get_data_contract"
    category = "data_contracts"
    description = (
        "Get detailed information about a specific data contract by its ID. "
        "Includes the ODCS team members with their roles so you can answer "
        "ownership / data-steward questions, lifecycle timestamps (created / "
        "updated / published), and the preserved original id from the source "
        "YAML when adoption was off."
    )
    parameters = {
        "contract_id": {
            "type": "string",
            "description": "ID of the data contract to retrieve"
        }
    }
    required_params = ["contract_id"]
    required_scope = "contracts:read"
    required_permission = ANY_CALLER
    
    async def execute(self, ctx: ToolContext, contract_id: str) -> ToolResult:
        """Get a data contract by ID."""
        logger.info(f"[get_data_contract] Starting - contract_id={contract_id}")
        
        if not ctx.data_contracts_manager:
            logger.error(f"[get_data_contract] FAILED: Data contracts manager not available")
            return ToolResult(success=False, error="Data contracts manager not available")
        
        try:
            # DB-backed read: the legacy in-memory manager.get_contract() is empty in a
            # deployed app, so go through the repo + API builder used by the REST path (#918).
            from src.repositories.data_contracts_repository import data_contract_repo

            db_obj = data_contract_repo.get_with_all(ctx.db, id=contract_id)
            if not db_obj or not read_access.can_read_contract(ctx, db_obj):
                # An unreadable contract is answered like a missing one.
                result = ToolResult(
                    success=False,
                    error=f"Data contract '{contract_id}' not found"
                )
                if db_obj:
                    read_access.denied(ctx, self.name, result, [contract_id])
                return result

            contract = ctx.data_contracts_manager._build_contract_api_model(ctx.db, db_obj)

            logger.info(f"[get_data_contract] SUCCESS: Found contract {contract.name}")
            return ToolResult(success=True, data=_serialize_contract(contract))

        except Exception as e:
            return ToolResult(success=False, **tool_failure("get_data_contract", e))


class GetDataContractsBulkTool(BaseTool):
    """Fetch full details for several data contracts by ID in one call."""

    name = "get_data_contracts"
    category = "data_contracts"
    description = (
        "Fetch full details for MULTIPLE data contracts by ID in a single call "
        "(including the ODCS team members with their roles, lifecycle timestamps, "
        "and the preserved original id from the source YAML). Prefer this over "
        "repeated get_data_contract when you already hold a set of ids. Returns "
        "up to 20 by default; raise 'limit' up to 100. Ids beyond the limit are "
        "not fetched and reported via 'truncated'/'requested' so you can page."
    )
    parameters = {
        "contract_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": "IDs of the data contracts to retrieve.",
        },
        "limit": {
            "type": "integer",
            "description": "Max contracts to return (default: 20, server max: 100).",
        },
    }
    required_params = ["contract_ids"]
    required_scope = "contracts:read"

    DEFAULT_LIMIT = 20
    MAX_LIMIT = 100
    required_permission = ANY_CALLER

    async def execute(
        self,
        ctx: ToolContext,
        contract_ids: List[str],
        limit: int = DEFAULT_LIMIT,
    ) -> ToolResult:
        """Bulk-get data contracts by id, capped by a server-enforced maximum."""
        if not ctx.data_contracts_manager:
            return ToolResult(success=False, error="Data contracts manager not available")

        from src.repositories.data_contracts_repository import data_contract_repo

        # Server safeguard: clamp the batch size regardless of what the caller asks.
        effective_limit = max(1, min(int(limit or self.DEFAULT_LIMIT), self.MAX_LIMIT))
        # De-duplicate while preserving order.
        unique_ids = list(dict.fromkeys(contract_ids or []))
        requested = len(unique_ids)
        ids = unique_ids[:effective_limit]
        logger.info(
            f"[get_data_contracts] Starting - requested={requested}, "
            f"limit={effective_limit}, fetching={len(ids)}"
        )

        contracts: List[Dict[str, Any]] = []
        not_found: List[str] = []
        unreadable: List[str] = []
        try:
            for cid in ids:
                db_obj = data_contract_repo.get_with_all(ctx.db, id=cid)
                if db_obj and read_access.can_read_contract(ctx, db_obj):
                    contract = ctx.data_contracts_manager._build_contract_api_model(ctx.db, db_obj)
                    contracts.append(_serialize_contract(contract))
                else:
                    # An unreadable contract is answered like a missing one.
                    not_found.append(cid)
                    if db_obj:
                        unreadable.append(cid)

            logger.info(
                f"[get_data_contracts] SUCCESS: {len(contracts)} found, "
                f"{len(not_found)} not found"
            )
            result = ToolResult(
                success=True,
                data={
                    "contracts": contracts,
                    "not_found": not_found,
                    "returned": len(contracts),
                    "requested": requested,
                    "limit": effective_limit,
                    "truncated": requested > effective_limit,
                },
            )
            return read_access.denied(ctx, self.name, result, unreadable)
        except Exception as e:
            return ToolResult(success=False, **tool_failure("get_data_contracts", e))


class ListDataContractsTool(BaseTool):
    """List all data contracts — thin wrapper over search_data_contracts."""

    name = "list_data_contracts"
    category = "data_contracts"
    description = (
        "List all data contracts, optionally filtered by domain or status. This is a "
        "thin wrapper over search_data_contracts with query='*'; prefer search_data_contracts "
        "directly when you need relevance ranking, pagination offsets, facets, or a free-text "
        "query. The response shape matches search_data_contracts (contracts / total_found / "
        "has_more / offset / limit / facets). "
        + vis.VISIBILITY_DESCRIPTION
    )
    parameters = {
        "domain": {
            "type": "string",
            "description": "Optional filter by domain",
        },
        "status": {
            "type": "string",
            "description": (
                "Optional filter by status: a stage key (draft, active, deprecated, ... "
                "by default, or a custom stage)."
            ),
        },
        "limit": {
            "type": "integer",
            "description": "Maximum number of contracts to return (default: 50, max: 100)",
        },
        "visibility": vis.VISIBILITY_PARAM,
        "min_certification_level": vis.MIN_CERTIFICATION_PARAM,
        "include_history": vis.INCLUDE_HISTORY_PARAM,
    }
    required_params = []
    required_scope = "contracts:read"
    required_permission = ANY_CALLER

    async def execute(
        self,
        ctx: ToolContext,
        domain: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        visibility: Optional[str] = None,
        min_certification_level: Optional[int] = None,
        include_history: bool = False,
    ) -> ToolResult:
        """Delegate to search_data_contracts with query='*' so list / search / get
        collapse to a single implementation. The previous version returned a
        thin {contracts, total_found} shape with no facets or pagination
        metadata, forcing agents to switch tools to refine. Now the response
        matches search_data_contracts exactly."""
        return await SearchDataContractsTool().execute(
            ctx,
            query="*",
            domain=domain,
            status=status,
            limit=limit,
            offset=0,
            visibility=visibility,
            min_certification_level=min_certification_level,
            include_history=include_history,
        )


class DeleteDataContractTool(BaseTool):
    """Delete a data contract by ID."""
    
    name = "delete_data_contract"
    category = "data_contracts"
    description = "Delete a data contract by its ID. This action cannot be undone."
    parameters = {
        "contract_id": {
            "type": "string",
            "description": "ID of the data contract to delete"
        }
    }
    required_params = ["contract_id"]
    required_scope = "contracts:write"
    required_permission = ("data-contracts", FeatureAccessLevel.READ_WRITE)
    
    async def execute(self, ctx: ToolContext, contract_id: str) -> ToolResult:
        """Delete a data contract."""
        logger.info(f"[delete_data_contract] Starting - contract_id={contract_id}")
        
        if not ctx.data_contracts_manager:
            logger.error(f"[delete_data_contract] FAILED: Data contracts manager not available")
            return ToolResult(success=False, error="Data contracts manager not available")

        # A contract the caller can't read (e.g. another user's personal draft)
        # is answered like a missing one, and nothing is deleted.
        refusal = read_access.unreadable_target(
            ctx, self.name, "data_contract", contract_id,
            f"Data contract '{contract_id}' not found",
        )
        if refusal:
            return refusal
        
        try:
            # DB-backed delete: the legacy in-memory manager.delete_contract() never touches
            # Postgres, so use the repo + manager delete-with-logging the REST path uses (#918).
            from src.repositories.data_contracts_repository import data_contract_repo

            db_obj = data_contract_repo.get_with_all(ctx.db, id=contract_id)
            if not db_obj:
                return ToolResult(
                    success=False,
                    error=f"Data contract '{contract_id}' not found"
                )
            contract_name = db_obj.name

            details: Dict[str, Any] = {
                "params": {"contract_id": contract_id},
                "deleted_resource_id_attempted": contract_id,
            }
            with audited(
                ctx, DATA_CONTRACTS_FEATURE_ID, self.name, "DELETE", details
            ) as outcome:
                ctx.data_contracts_manager.delete_contract_from_db(
                    db=ctx.db,
                    contract_id=contract_id,
                    current_user=caller_email(ctx),
                )
                ctx.db.commit()
                details["response_status_code"] = 204
                outcome["success"] = True
            # The on_delete workflows of DELETE /data-contracts/{id}.
            ctx.data_contracts_manager.fire_delete_trigger(
                ctx.db, contract_id, caller_email(ctx)
            )

            logger.info(f"[delete_data_contract] SUCCESS: Deleted contract {contract_name}")
            return ToolResult(
                success=True,
                data={
                    "success": True,
                    "contract_id": contract_id,
                    "name": contract_name,
                    "message": f"Data contract '{contract_name}' deleted successfully."
                }
            )
            
        except Exception as e:
            return ToolResult(success=False, **tool_failure("delete_data_contract", e))

