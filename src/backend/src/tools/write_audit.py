"""The caller and the audit entries of the assistant write tools.

A tool that changes an entity writes the audit entry of the REST route doing
the same change (same feature and action), with the caller as username and
the tool name and auth path in the details, for Ask Ontos and MCP alike.
"""

from contextlib import contextmanager
from typing import Any, Dict, Optional

from src.common.logging import get_logger
from src.tools.base import ToolContext, ToolResult

logger = get_logger(__name__)


def caller_email(ctx: ToolContext) -> Optional[str]:
    """The caller's email: the user the REST routes pass to the managers and workflows."""
    return ctx.caller.email if ctx.caller else None


def audit_change(
    ctx: ToolContext, feature: str, tool_name: str, action: str, success: bool,
    details: Dict[str, Any],
) -> None:
    """Write the ``feature`` audit entry of the REST route doing the same change."""
    # The module, not the function, so tests can replace log_system_action.
    from src.controller import audit_manager

    caller = ctx.caller
    audit_manager.log_system_action(
        username=(caller.email or caller.auth_path) if caller else "unknown",
        feature=feature,
        action=action,
        success=success,
        details={
            **details,
            "tool_name": tool_name,
            "auth_path": caller.auth_path if caller else None,
        },
    )


@contextmanager
def audited(
    ctx: ToolContext, feature: str, tool_name: str, action: str, details: Dict[str, Any]
):
    """Audit the change in the block once it ends: failed unless it sets ``success``."""
    outcome = {"success": False}
    try:
        yield outcome
    finally:
        audit_change(ctx, feature, tool_name, action, outcome["success"], details)


def next_step_hint(ctx: ToolContext, entity_type: str, entity_id: str, status: str) -> str:
    """For a refused status change: the move that starts a legal path to ``status``
    (``lifecycle_service.next_step_hint``). Empty when the entity can't be read."""
    from src.controller.lifecycle_service import lifecycle_service

    try:
        # Through ctx.db, the session the lifecycle is evaluated in
        if entity_type == 'data_product':
            from src.repositories.data_products_repository import data_product_repo

            entity = data_product_repo.get(ctx.db, id=entity_id)
        else:
            from src.repositories.data_contracts_repository import data_contract_repo

            entity = data_contract_repo.get(ctx.db, id=entity_id)
        if entity is None:
            return ""
        return lifecycle_service.next_step_hint(ctx.db, entity_type, entity, status.lower())
    except Exception:
        logger.exception("Next-step hint for %s %s failed", entity_type, entity_id)
        return ""


AGENT_STATUS_REFUSED_CODE = "agent_status_change_requires_ui"


def agent_status_refusal(
    ctx: ToolContext, tool_name: str, feature: str, entity_type: str, entity: Any,
    target: str, details: Dict[str, Any],
) -> Optional[ToolResult]:
    """The agent surface (MCP and Ask Ontos tools) doesn't release an entity.

    A move into any active-category stage of the group (``approving_stages``:
    publishing, a move between active stages, reactivating) is refused with a coded
    error whatever the caller's levels and auth path, a person using MCP or Ask Ontos
    included; the UI and its review workflow keep that move.
    Moves into and through the review stages stay allowed, and a target no allowed
    path leads to is left to the caller's invalid transition. From a draft stage, the
    refusal names the review move an agent can make instead. The refused attempt is
    audited to the caller as a failed status change. None = not refused.
    """
    from src.controller.lifecycle_service import _first_move, approving_stages, lifecycle_service

    key = str(target or "").strip().lower()
    group = lifecycle_service.group_for(ctx.db, entity_type, entity)
    if key not in approving_stages(group):
        return None
    current = str(getattr(entity, 'status', None) or 'draft').lower()
    # No allowed path at all (retired -> active): the UI can't make it either, so it is
    # the caller's invalid_status_transition, not a refusal that points to the UI
    if _first_move(group, current, key, False) is None:
        return None
    error = (
        f"Moving to the released stage '{key}' (publishing or reactivating) is done in "
        f"the Ontos UI and its review workflow, not through MCP or Ask Ontos tools."
    )
    review = (
        lifecycle_service.submit_review_stage(ctx.db, entity_type, entity)
        if group.category(current) == 'draft' else None
    )
    # Only a review stage the entity can move to from where it is
    if review and review in {s.key for s in group.targets(current)}:
        error += f" To request review, set status '{review}' (the submit_review action)."
    # An active-category target: never a deprecation or retirement
    audit_change(ctx, feature, tool_name, "CHANGE_STATUS",
                 False, {**details, "to": key, "error_code": AGENT_STATUS_REFUSED_CODE})
    return ToolResult(success=False, error=error, error_code=AGENT_STATUS_REFUSED_CODE)
