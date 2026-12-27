"""
Access Policies tools for LLM / MCP.

Deterministic access checks against the active W3C ODRL Access Policies, plus
read access to policies, audiences and the Ontos ODRL profile.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.common import odrl
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.tools.base import BaseTool, ToolContext, ToolResult, tool_failure

logger = get_logger(__name__)

# The feature the Access Policies routes check (routes/access_policies_routes.py FEATURE_ID).
FEATURE_ID = "access-policies"


def _manager():
    from src.controller.access_policies_manager import AccessPoliciesManager
    return AccessPoliciesManager()


def _viewer(ctx: ToolContext) -> Tuple[Optional[str], bool]:
    """The caller's email and whether the caller is an Access Policies admin, as the REST routes resolve them."""
    from src.common.authorization import is_user_admin
    from src.common.config import get_settings
    from src.common.features import FeatureAccessLevel
    caller = ctx.caller
    if caller is None:
        return None, False
    # Acting as a lower applied role: not an admin, even for a workspace admin (as the REST routes).
    is_admin = not caller.acts_as_lower_role and (
        caller.has_level(FEATURE_ID, FeatureAccessLevel.ADMIN) or is_user_admin(caller.groups, get_settings(), user_email=caller.email))
    return caller.email, bool(is_admin)


class CheckAccessTool(BaseTool):
    """Can a principal perform an action on an asset under the active Access Policies?"""

    name = "check_access"
    category = "governance"
    description = (
        "Decide deterministically whether a principal may perform an action on a data asset, "
        "evaluated against the ACTIVE W3C ODRL Access Policies. Returns a verdict "
        "(allow | deny | conditional | not_applicable), an explanation, matching rules and any "
        "pending duties (e.g. ontos:acknowledgeTerms) that must be fulfilled first. "
        "Assets are UC refs like 'uc:catalog.schema.table' (a catalog/schema covers its children)."
    )
    parameters = {
        "principal": {"type": "string", "description": "User email or service principal id."},
        "action": {"type": "string", "description": "Profile action, e.g. read, modify, ontos:create, ontos:manage."},
        "asset": {"type": "string", "description": "Asset ref, e.g. uc:main.sales.orders."},
        "principal_groups": {"type": "array", "items": {"type": "string"},
                             "description": "Identity-provider groups of the principal."},
        "asset_attributes": {"type": "object",
                             "description": "Asset attributes keyed by leftOperand (ontos:domain, ontos:tag, ontos:classification)."},
        "context": {"type": "object", "description": "Request context keyed by leftOperand (purpose, spatial, dateTime)."},
        "fulfilled_duties": {"type": "array", "items": {"type": "string"},
                             "description": "Duty actions already fulfilled (e.g. ontos:acknowledgeTerms)."},
        "policy_ids": {"type": "array", "items": {"type": "string"},
                       "description": "What-if: evaluate these policies (drafts included) instead of the active ones. "
                                      "Only policies the caller may see."},
    }
    required_params = ["principal", "action", "asset"]
    required_scope = "access-policies:read"
    required_permission = ("access-policies", FeatureAccessLevel.READ_ONLY)  # as the REST reads (#1772)

    async def execute(self, ctx: ToolContext, principal: str = "", action: str = "", asset: str = "",
                      principal_groups: Optional[List[str]] = None, asset_attributes: Optional[Dict[str, Any]] = None,
                      context: Optional[Dict[str, Any]] = None, fulfilled_duties: Optional[List[str]] = None,
                      policy_ids: Optional[List[str]] = None, **_: Any) -> ToolResult:
        from src.models.access_policies import CheckAccessRequest
        try:
            req = CheckAccessRequest(
                principal=principal, action=action, asset=asset,
                principal_groups=principal_groups or [], asset_attributes=asset_attributes or {},
                context=context or {}, fulfilled_duties=fulfilled_duties or [], policy_ids=policy_ids or [],
            )
            # The caller's visibility, as the REST route resolves it: what-if can't evaluate another user's draft.
            viewer, is_admin = _viewer(ctx)
            return ToolResult(success=True, data=_manager().check_access(ctx.db, req, viewer=viewer, is_admin=is_admin))
        except Exception as e:
            return ToolResult(success=False, **tool_failure("check_access", e))


class ListAccessPoliciesTool(BaseTool):
    """List Access Policies (one row per version family)."""

    name = "list_access_policies"
    category = "governance"
    description = (
        "List W3C ODRL Access Policies (latest relevant version per family) with status, version, "
        "policy type and rule counts. Optionally filter by status (e.g. 'active')."
    )
    parameters = {
        "status": {"type": "string", "description": "Optional status filter: draft, under_review, approved, active, deprecated, retired."},
    }
    required_params: List[str] = []
    required_scope = "access-policies:read"
    required_permission = ("access-policies", FeatureAccessLevel.READ_ONLY)  # as the REST reads (#1772)

    async def execute(self, ctx: ToolContext, status: Optional[str] = None, **_: Any) -> ToolResult:
        from src.controller.access_policies_manager import KIND_POLICY
        mgr = _manager()
        viewer, is_admin = _viewer(ctx)
        rows = mgr.list(ctx.db, KIND_POLICY, status=status, viewer=viewer, is_admin=is_admin)
        items = []
        for r in rows:
            d = mgr.to_read_dict(ctx.db, KIND_POLICY, r)
            items.append({k: d[k] for k in ("id", "uid", "name", "description", "status", "version",
                                            "policy_type", "conflict", "rule_counts")})
        return ToolResult(success=True, data={"policies": items, "total_count": len(items)})


class GetAccessPolicyTool(BaseTool):
    """Get one Access Policy as ODRL JSON-LD."""

    name = "get_access_policy"
    category = "governance"
    description = (
        "Get an Access Policy by id as a W3C ODRL JSON-LD document (rules, assignees, targets, "
        "constraints, duties), plus its lifecycle status and validation issues."
    )
    parameters = {"policy_id": {"type": "string", "description": "Access Policy id (UUID)."}}
    required_params = ["policy_id"]
    required_scope = "access-policies:read"
    required_permission = ("access-policies", FeatureAccessLevel.READ_ONLY)  # as the REST reads (#1772)

    async def execute(self, ctx: ToolContext, policy_id: str = "", **_: Any) -> ToolResult:
        from src.controller.access_policies_manager import KIND_POLICY, AccessPolicyError
        mgr = _manager()
        viewer, is_admin = _viewer(ctx)
        # Same visibility as the REST routes: another user's personal draft is not found.
        try:
            row = mgr.require_visible(ctx.db, KIND_POLICY, policy_id, viewer, is_admin)
        except AccessPolicyError:
            return ToolResult(success=False, error=f"Access Policy {policy_id} not found")
        issues = mgr.validate_body(
            ctx.db, row.policy_type, row.conflict, row.inherit_from or [], row.body or {},
            uid=row.uid)
        return ToolResult(success=True, data={
            "id": row.id, "status": row.status, "version": row.version,
            "document": mgr.to_jsonld(ctx.db, row), "issues": issues,
        })


class GetOdrlProfileTool(BaseTool):
    """The Ontos ODRL profile vocabulary."""

    name = "get_odrl_profile"
    category = "governance"
    description = (
        "Return the Ontos ODRL profile: allowed actions (with includedIn hierarchy), constraint "
        "left operands (with enforcement class: platform | workflow | advisory) and operators."
    )
    parameters: Dict[str, Any] = {}
    required_params: List[str] = []
    required_scope = "access-policies:read"
    required_permission = ("access-policies", FeatureAccessLevel.READ_ONLY)  # as the REST reads (#1772)

    async def execute(self, ctx: ToolContext, **_: Any) -> ToolResult:
        return ToolResult(success=True, data=odrl.profile_vocabulary())


class PreviewAccessReleaseTool(BaseTool):
    """Compile the active Access Policies for a target and show what would change."""

    name = "preview_access_release"
    category = "governance"
    description = (
        "Compile all ACTIVE Access Policies for a target platform (currently 'uc' = Unity Catalog) and "
        "return the desired grants, the diff against the Grant Ledger (grants to add / revoke), the SQL "
        "runbook, rules that are gated (need workflow/ABAC and are not granted) and compile issues. "
        "Read-only: nothing is saved or delivered."
    )
    parameters = {
        "target": {"type": "string", "description": "Target platform key (default 'uc')."},
    }
    required_params: List[str] = []
    required_scope = "access-policies:read"
    required_permission = ("access-policies", FeatureAccessLevel.READ_ONLY)  # as the REST reads (#1772)

    async def execute(self, ctx: ToolContext, target: str = "uc", **_: Any) -> ToolResult:
        from src.controller.access_policy_releases_manager import PolicyReleaseManager, uc_object_kind_resolver
        try:
            resolver = None
            try:
                from src.controller.grant_manager import get_grant_manager
                ws = get_grant_manager().workspace_client
                resolver = uc_object_kind_resolver(ws) if ws else None
            except RuntimeError:
                pass  # No grant manager (e.g. tests): 3-part names default to tables, like the routes.
            out = PolicyReleaseManager(_manager()).compile(ctx.db, target or "uc", resolve_object_kind=resolver)
            return ToolResult(success=True, data={k: out[k] for k in ("target", "changes", "issues", "has_errors",
                                                                      "source_policies")}
                              | {"gated": out["plan"]["gated"], "grant_count": len(out["plan"]["grants"])})
        except Exception as e:
            return ToolResult(success=False, **tool_failure("preview_access_release", e))


class ListAccessGrantsTool(BaseTool):
    """Grants Ontos applied and tracks (the Grant Ledger)."""

    name = "list_access_grants"
    category = "governance"
    description = (
        "List grants that Ontos applied through Access Policy releases and tracks in the Grant Ledger, "
        "with expiry (time-bound access) and the policies they come from. Filter by principal or status."
    )
    parameters = {
        "target": {"type": "string", "description": "Target platform key (default 'uc')."},
        "principal": {"type": "string", "description": "Optional principal (email / group / SP id)."},
        "status": {"type": "string", "description": "active (default) or revoked."},
    }
    required_params: List[str] = []
    required_scope = "access-policies:read"
    required_permission = ("access-policies", FeatureAccessLevel.READ_ONLY)  # as the REST reads (#1772)

    async def execute(self, ctx: ToolContext, target: str = "uc", principal: Optional[str] = None,
                      status: str = "active", **_: Any) -> ToolResult:
        from src.controller.access_policy_releases_manager import PolicyReleaseManager
        try:
            rows = PolicyReleaseManager(_manager()).ledger(ctx.db, target or "uc", status or None, principal)
            # The LLM tool result is serialised as JSON without a default: send datetimes as ISO strings.
            rows = [{k: v.isoformat() if isinstance(v, datetime) else v for k, v in r.items()} for r in rows]
            return ToolResult(success=True, data={"grants": rows, "count": len(rows)})
        except Exception as e:
            return ToolResult(success=False, **tool_failure("list_access_grants", e))
