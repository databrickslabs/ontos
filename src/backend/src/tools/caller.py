"""Resolve the caller the assistant tools act for (Ask Ontos and MCP).

The tools check the caller's feature levels and read rules themselves
(``check_tool_permission`` in ``src.tools.base``, ``src.tools.read_access``),
so everything they need is resolved here once per request, the same way as
the REST routes: the levels like ``PermissionChecker``, the admin flags like
the product and contract read rules, and the caller's teams in one lookup.
"""

from typing import Any, Dict

from fastapi import Request

from src.common.authorization import (
    applied_role_for,
    is_user_feature_admin,
    resolve_effective_permissions,
)
from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel
from src.common.logging import get_logger
from src.common.product_read_rule import (
    is_product_read_admin,
    lookup_member_project_ids,
    lookup_team_ids,
)
from src.models.users import UserInfo
from src.tools.base import ToolCaller

logger = get_logger(__name__)

ASK_ONTOS_AUTH_PATH = "ask_ontos"
MCP_API_KEY_AUTH_PATH = "mcp_api_key"
MCP_FORWARDED_TOKEN_AUTH_PATH = "mcp_forwarded_token"


async def resolve_tool_caller(
    user: UserInfo, request: Request, auth_path: str, db: Any = None
) -> ToolCaller:
    """Build the ``ToolCaller`` of a resolved user.

    Each part that can't be resolved falls back to the least: no levels (tools
    that need one are refused), not admin, no teams (only published products
    and contracts, plus the caller's own drafts). The failure is logged; the
    request itself goes on.
    """
    groups = list(user.groups or [])
    try:
        permissions = dict(await resolve_effective_permissions(
            user.email, groups, request, user_username=user.username,
        ))
    except Exception:
        logger.error(
            "Could not resolve the feature levels of %s (auth path %s); "
            "tools that need one will be refused.",
            user.email,
            auth_path,
            exc_info=True,
        )
        permissions = {}

    try:
        products_admin = bool(is_product_read_admin(request, user))
    except Exception:
        logger.error("Could not resolve the product read admin flag of %s", user.email,
                     exc_info=True)
        products_admin = False
    contracts_admin = await is_user_feature_admin(
        user_email=user.email, user_groups=groups, feature_id="data-contracts", request=request,
        user_username=user.username,
    )

    team_ids: set = set()
    if db is not None and not (products_admin and contracts_admin):
        try:
            # In a savepoint: a failed lookup must not abort the request's
            # transaction (Postgres) for the tools and the audit entry after it.
            with db.begin_nested():
                team_ids = lookup_team_ids(db, user.email, groups)
        except Exception:
            logger.error("Could not resolve the teams of %s (auth path %s)", user.email,
                         auth_path, exc_info=True)
    project_ids: Any = set()
    if db is not None:
        try:
            with db.begin_nested():
                project_ids = lookup_member_project_ids(db, user.email, groups)
        except Exception:
            logger.error("Could not resolve the projects of %s (auth path %s)", user.email,
                         auth_path, exc_info=True)
    try:
        applied = applied_role_for(user, request.app.state.settings_manager)
        acts_as_lower_role = applied is not None and not applied.is_admin
    except Exception:
        # Fail closed, as the REST ``_is_admin``: an unknown applied role is not an admin role.
        logger.error("Could not resolve the applied role of %s (auth path %s); treating it as a lower role",
                     user.email, auth_path, exc_info=True)
        acts_as_lower_role = True

    return ToolCaller(
        email=user.email,
        username=getattr(user, "username", None),
        auth_path=auth_path,
        groups=groups,
        permissions=permissions,
        products_admin=products_admin,
        contracts_admin=contracts_admin,
        team_ids=team_ids,
        project_ids=project_ids,
        acts_as_lower_role=acts_as_lower_role,
    )


# MCP token scope prefix -> the feature it reads (the tools' ``required_scope``).
SCOPE_FEATURES = {
    "data-products": "data-products",
    "contracts": "data-contracts",
    "domains": "data-domains",
    "teams": "teams",
    "projects": "projects",
    "semantic": "semantic-models",
    "tags": "tags",
    "authority": "authority-resolution",
}

# Scopes that also grant Read-write on their feature; every other scope is Read-only.
# Only Authority Resolution has a write scope today (the ARF tools' authority:write).
_WRITE_SCOPES = {"authority:write", "authority:*"}
# Scopes that grant Use on their feature (Authority Resolution: resolve and record for
# others, no authoring). Read-write scopes above include Use.
_USE_SCOPES = {"authority:use"}


# ``search:read`` reads the features the search index covers (#1871): products,
# contracts, domains, tags and semantic models, read-only. Per-item rules still apply
# (published products and contracts only, for the API-key principal).
SEARCH_SCOPE_FEATURES = (
    "data-products", "data-contracts", "data-domains", "tags", "semantic-models",
)


def scope_read_levels(scopes: Any) -> Dict[str, FeatureAccessLevel]:
    """The level each feature a token scope names gets: Read-only for
    ``<prefix>:read``, ``<prefix>:write`` or ``<prefix>:*``, Use on Authority
    Resolution for ``authority:use``, and Read-write on Authority Resolution for
    ``authority:write`` / ``authority:*``. Where a token names a feature twice, the
    higher level wins. ``*`` names every feature (Read-only, Authority Resolution
    Read-write). ``search:read`` names the searchable features (Read-only)."""
    levels: Dict[str, FeatureAccessLevel] = {}
    for scope in scopes or []:
        scope = str(scope)
        if scope == "*":
            levels = {f: FeatureAccessLevel.READ_ONLY for f in SCOPE_FEATURES.values()}
            levels["authority-resolution"] = FeatureAccessLevel.READ_WRITE
            return levels
        if scope == "search:read":
            for feature in SEARCH_SCOPE_FEATURES:
                levels[feature] = FeatureAccessLevel.READ_ONLY
            continue
        feature = SCOPE_FEATURES.get(scope.split(":", 1)[0])
        if not feature:
            continue
        if scope in _WRITE_SCOPES:
            level = FeatureAccessLevel.READ_WRITE
        elif scope in _USE_SCOPES:
            level = FeatureAccessLevel.USE
        else:
            level = FeatureAccessLevel.READ_ONLY
        current = levels.get(feature, FeatureAccessLevel.NONE)
        if ACCESS_LEVEL_ORDER[level] > ACCESS_LEVEL_ORDER[current]:
            levels[feature] = level
    return levels


# Scopes that also satisfy a required scope. The Authority Resolution use and write scopes
# read the authority tools too: a token that can resolve must still look a relation up.
_IMPLIED_SCOPES = {"authority:read": ("authority:use", "authority:write")}


def scope_allows(required_scope: Any, alternative_scopes: Any, token_scopes: Any) -> bool:
    """Whether a token's scopes allow a tool: its own ``required_scope`` (or the
    ``*`` / ``<prefix>:*`` wildcards), or one of its ``alternative_scopes``. A tool
    declaring no scope (``None``) is open to any token. (#1871)"""
    if not required_scope:
        return True
    scopes = list(token_scopes or [])
    if "*" in scopes:
        return True
    for wanted in (required_scope, *(alternative_scopes or ()), *_IMPLIED_SCOPES.get(required_scope, ())):
        if wanted in scopes:
            return True
        if ":" in wanted and f"{wanted.split(':')[0]}:*" in scopes:
            return True
    return False


def mcp_api_key_caller(token_info: Any) -> ToolCaller:
    """The caller of an MCP request that has an API key and no forwarded user token.

    # Open decision (the policy for API-key clients without a user, decided as
    # consumer-only on 2026-10-30, read levels from the scopes on 2026-10-31):
    # the caller has no identity and no teams, and Read-only on the features
    # its token's scopes name (``scope_read_levels``). So it reads only
    # published products and contracts, only with ``data-products:*`` /
    # ``contracts:*`` (or ``*``) scopes, and every tool that changes data is
    # refused; the scopes still limit which tools it may call. The previous
    # behaviour (act as the token's creator, with no checks) is
    # ``ToolCaller(..., full_access=True)``. Change it here, nowhere else.
    """
    return ToolCaller(
        email=None,
        auth_path=MCP_API_KEY_AUTH_PATH,
        permissions=scope_read_levels(getattr(token_info, "scopes", None)),
    )
