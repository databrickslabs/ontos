import hmac
from typing import Any, Optional, Dict, List

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader
from src.common.async_work import run_request_worker

from src.controller.authorization_manager import (
    AuthorizationManager, normalize_email, role_matches,
)
from src.models.users import (
    UserInfo,
    IDENTITY_ISSUE_LOOKUP_FAILED,
    IDENTITY_ISSUE_SCOPE_MISSING,
    IDENTITY_ISSUE_USER_TOKEN_MISSING,
)
from src.common.features import FeatureAccessLevel
from src.common.api_errors import permission_check_failure
from src.common.logging import get_logger
from src.common.database import get_db, manager_session_scope
from src.common.team_role_override import team_role_overrides
# Import dependencies for user info and managers (adjust paths if needed)
# Import dependencies needed for the moved function
from databricks.sdk.errors import NotFound, PermissionDenied
from src.controller.users_manager import UsersManager
from src.common.config import MIN_DEMO_SETUP_TOKEN_LENGTH, get_settings, Settings
# Import from the new dependencies file
from src.common.manager_dependencies import get_auth_manager, get_users_manager, get_settings_manager
from src.controller.settings_manager import SettingsManager
from src.models.settings import ApprovalEntity, AppRole
# Import OBO workspace client for current user lookup
from src.common.workspace_client import get_obo_workspace_client

logger = get_logger(__name__)


def is_user_admin(
    user_groups: Optional[List[str]], settings: Settings, user_email: Optional[str] = None,
) -> bool:
    """Whether the user is a workspace admin by ``APP_ADMIN_DEFAULT_GROUPS``.

    An entry is a group the user is in (by the token's groups), or the user's own
    email (#1789): before, a user whose groups SCIM couldn't read had the email as
    their only group, and an email entry matched through it. That fallback is gone,
    so an email entry is matched here explicitly, whatever the groups (a service
    principal's application id too, its ``email``). Both ignore case.

    Args:
        user_groups: List of user's groups
        settings: Application settings containing APP_ADMIN_DEFAULT_GROUPS
        user_email: The user's email, matched against email entries

    Returns:
        True if user belongs to any admin group, or is named by email, False otherwise
    """
    email = str(user_email or '').strip().lower()
    groups_lower = [str(g).strip().lower() for g in (user_groups or []) if g]
    if not groups_lower and not email:
        return False

    try:
        import json
        admin_groups_str = settings.APP_ADMIN_DEFAULT_GROUPS or '["admins"]'
        admin_groups = json.loads(admin_groups_str)
        admin_entries = {str(g).strip().lower() for g in admin_groups if g}

        if any(group in admin_entries for group in groups_lower):
            return True
        # An email entry names that user, not a group (#1789); a service principal's
        # "email" is its application id, which matched through the old fallback too
        return bool(email) and email in admin_entries
    except (json.JSONDecodeError, Exception) as e:
        logger.error("Error parsing APP_ADMIN_DEFAULT_GROUPS: %s", e)
        # Fallback to simple check
        return "admins" in groups_lower


async def resolve_effective_permissions(
    user_email: Optional[str],
    user_groups: Optional[List[str]],
    request: Request,
    auth_manager: Optional[AuthorizationManager] = None,
    *,
    user_username: Optional[str] = None,
) -> Dict[str, FeatureAccessLevel]:
    """The caller's effective feature levels, as every feature check resolves them.

    Precedence: an applied role override, else the user's group and email roles and
    every team role override that applies to them, combined by the highest level
    per feature. Shared by :class:`PermissionChecker`, :func:`is_user_feature_admin`,
    :func:`enforce_feature_permission`, ``/api/user/permissions`` and the assistant
    tools (``src.tools.caller``), which check levels outside ``Depends``. Synchronous
    callers use :func:`effective_permissions_for_request`, which this wraps.

    ``auth_manager`` defaults to the one in ``request.app.state``
    (``PermissionChecker`` passes its injected one). ``user_username`` is the
    caller's SCIM userName, matched against ``assigned_users`` like the email (#1842).
    Raises ``RuntimeError`` when no ``AuthorizationManager`` is configured.
    """
    # Role and team lookups use synchronous SQLAlchemy sessions. Keep their
    # request context (including ManagerSession's scope) in the worker thread.
    return await run_request_worker(
        _effective_permissions_read, request, user_email, user_groups, auth_manager,
        user_username=user_username,
    )


async def is_user_feature_admin(
    user_email: Optional[str],
    user_groups: Optional[List[str]],
    feature_id: str,
    request: Request,
    *,
    user_username: Optional[str] = None,
) -> bool:
    """Async form of :func:`is_user_feature_admin_sync`, with DB work off the event loop."""
    return await run_request_worker(
        _feature_admin_read, user_email, user_groups, feature_id, request,
        user_username=user_username,
    )


def is_user_feature_admin_sync(
    user_email: str | None,
    user_groups: list[str] | None,
    feature_id: str,
    request: Request,
    *,
    user_username: str | None = None,
) -> bool:
    """Return True if the user has admin-level rights for the given feature.

    Distinct from :func:`is_user_admin`, which only checks workspace-group
    membership (``APP_ADMIN_DEFAULT_GROUPS``). This helper also consults the
    Ontos role system: a user whose effective permissions include
    ``FeatureAccessLevel.ADMIN`` on ``feature_id`` is considered admin for
    cascade-bypass purposes — even when their workspace groups don't include
    the literal ``admins`` group.

    Use this when deciding whether a user should bypass ownership scoping
    on a specific feature (e.g., "should this user see all data products?").
    It mirrors the resolution used by :func:`enforce_feature_permission`
    (team-role override → applied-role override → group-based merge) so the
    bypass stays consistent with whatever role the user is currently acting
    under.

    Resolution failures fall back to the workspace-admin check only — i.e.,
    a transient DB error never flips a non-admin into admin.

    Args:
        user_email: Caller's email (matched against role ``assigned_groups``
            via the auth manager's email-as-group support).
        user_groups: Caller's workspace groups.
        feature_id: Feature identifier (e.g., ``"data-products"``).
        request: FastAPI request — used to reach ``auth_manager`` and
            ``settings_manager`` from ``request.app.state``.

    Returns:
        True if the user is admin via workspace group OR Ontos role.
    """
    workspace_admin = is_user_admin(user_groups or [], get_settings(), user_email=user_email)
    if workspace_admin:
        return True
    if not user_email:
        return False
    try:
        if getattr(request.app.state, "authorization_manager", None) is None:
            return False
        effective = effective_permissions_for_request(
            request, user_email, user_groups, user_username=user_username,
        )
        return effective.get(feature_id) == FeatureAccessLevel.ADMIN
    except Exception:
        logger.exception(
            "is_user_feature_admin: failed to resolve Ontos-role admin for user '%s' on feature '%s'; "
            "falling back to workspace-admin check (False)",
            user_email,
            feature_id,
        )
        return False


# Local Dev Mock User (keep here for the dependency function)
LOCAL_DEV_USER = UserInfo(
    email="localdev@example.com",  # Use example.com which is reserved for documentation
    username="localdev",
    user="Local Developer",
    ip="127.0.0.1",
    groups=["admins", "local-admins", "developers"] # Added 'admins' for testing
)


# Per-request test-user override headers (see config.TEST_USER_TOKEN).
TEST_TOKEN_HEADER = "X-Test-Token"
TEST_USER_EMAIL_HEADER = "X-Test-User-Email"
TEST_USER_GROUPS_HEADER = "X-Test-User-Groups"
TEST_USER_USERNAME_HEADER = "X-Test-User-Username"
TEST_USER_NAME_HEADER = "X-Test-User-Name"
TEST_USER_IP_HEADER = "X-Test-User-Ip"


def _parse_test_groups(raw: str) -> List[str]:
    """Parse the X-Test-User-Groups header.

    Accepts a JSON array (e.g. ``["admins","data-producers"]``) or a
    comma-separated string (e.g. ``admins,data-producers``). Whitespace is
    trimmed and empty entries dropped.
    """
    import json as _json
    try:
        parsed = _json.loads(raw)
        if isinstance(parsed, list) and all(isinstance(x, str) for x in parsed):
            return [g.strip() for g in parsed if g and g.strip()]
    except Exception:
        pass
    return [g.strip() for g in raw.split(',') if g.strip()]


def _try_resolve_test_override(
    request: Request,
    settings: Settings,
    manager: Optional[UsersManager],
    real_ip: Optional[str] = None,
) -> Optional[UserInfo]:
    """Return a synthetic ``UserInfo`` when the request carries valid test headers.

    Gating: a non-empty ``TEST_USER_TOKEN`` must be configured AND the request must
    present an ``X-Test-Token`` header whose value matches it exactly. When the
    feature is not configured (token unset), this function is a no-op and returns
    ``None`` regardless of the headers present.

    Behavior when active:
      - ``X-Test-User-Email`` is required; missing/empty yields a 400.
      - ``X-Test-User-Groups`` is optional. If provided, parsed locally.
        If absent, groups are resolved via the SP-scoped SCIM lookup
        (``UsersManager.get_user_details_by_email``) so the override
        mirrors real Databricks Apps behavior.
      - Optional ``X-Test-User-{Username,Name,Ip}`` headers refine the identity.

    Returns ``None`` (without raising) when the token is unset or doesn't match,
    so the caller can fall through to the regular identity-resolution path.
    """
    if not settings.TEST_USER_TOKEN:
        return None
    presented = request.headers.get(TEST_TOKEN_HEADER)
    if not presented or not hmac.compare_digest(
        presented.encode("utf-8"), settings.TEST_USER_TOKEN.encode("utf-8"),
    ):
        return None

    email = request.headers.get(TEST_USER_EMAIL_HEADER)
    if not email or not email.strip():
        # Token matched, so the caller clearly meant to use the override;
        # surface a precise error instead of silently falling through.
        raise HTTPException(
            status_code=400,
            detail=f"{TEST_TOKEN_HEADER} matched but {TEST_USER_EMAIL_HEADER} is missing or empty",
        )
    email = email.strip()

    groups_raw = request.headers.get(TEST_USER_GROUPS_HEADER)
    if groups_raw is not None:
        groups: List[str] = _parse_test_groups(groups_raw)
        groups_source = "header"
    elif manager is not None:
        # Fall back to SCIM lookup so the persona reflects real workspace state.
        try:
            sdk_info = manager.get_user_details_by_email(user_email=email, real_ip=real_ip)
            groups = list(sdk_info.groups or [])
            groups_source = "scim"
        except NotFound:
            # No groups, not the email as one (#1789)
            logger.warning(
                "Test override: SCIM lookup for %s returned NotFound; no groups",
                email,
            )
            groups = []
            groups_source = "not-found"
        except Exception:
            logger.exception(
                "Test override: SCIM lookup for %s failed; defaulting to empty groups",
                email,
            )
            groups = []
            groups_source = "error"
    else:
        groups = []
        groups_source = "no-manager"

    username = (request.headers.get(TEST_USER_USERNAME_HEADER) or email).strip()
    name = (request.headers.get(TEST_USER_NAME_HEADER) or email).strip()
    ip = (request.headers.get(TEST_USER_IP_HEADER) or real_ip or "").strip() or None

    logger.warning(
        "TEST OVERRIDE active: identity=%s username=%s groups_source=%s groups=%s",
        email, username, groups_source, groups,
    )
    return UserInfo(
        email=email,
        username=username,
        user=name,
        ip=ip,
        groups=groups,
    )

def _classify_obo_lookup_failure(exc: BaseException) -> str:
    """Map a failed OBO ``current_user.me()`` to an ``IDENTITY_ISSUE_*`` code.

    ``me()`` needs only ``iam.current-user:read``, a default Apps scope, so a
    refusal of the user's own token almost always means the token was issued
    without the app's scopes (the consent prompt was not accepted).
    """
    seen = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, PermissionDenied) or "scope" in str(current).lower():
            return IDENTITY_ISSUE_SCOPE_MISSING
        current = current.__cause__
    return IDENTITY_ISSUE_LOOKUP_FAILED


def _degraded_identity_from_headers(
    request: Request, real_ip: Optional[str], issue: str,
) -> Optional[UserInfo]:
    """Identity asserted by the Databricks Apps proxy, without workspace groups.

    Used when the user can't be read from Databricks, so the app stays usable
    with the same email-as-implicit-group fallback ``UsersManager`` applies when
    SCIM returns no groups. ``identity_issue`` tells the UI why. None when the
    proxy sent no email either.
    """
    email = request.headers.get("X-Forwarded-Email") or request.headers.get("X-Forwarded-User")
    if not email:
        return None
    logger.warning(
        "Using proxy-forwarded identity for %s without workspace groups (identity_issue=%s).",
        email, issue,
    )
    forwarded_user = request.headers.get("X-Forwarded-User") or email
    return UserInfo(
        email=email,
        username=forwarded_user,
        user=forwarded_user,
        ip=real_ip,
        groups=[email],
        identity_issue=issue,
    )


async def get_user_details_from_sdk(
    request: Request,
    settings: Settings = Depends(get_settings),
    manager: UsersManager = Depends(get_users_manager)
) -> UserInfo:
    """
    Retrieves detailed user information via SDK using UsersManager, or mock data if local dev.
    
    For non-local environments, uses the OBO (On-Behalf-Of) client with current_user.me() API
    which doesn't require Workspace Admin permissions (unlike users.list).
    
    Falls back to get_user_details_by_email if OBO token is not available.
    """
    # Per-request test-user override (highest precedence; gated by TEST_USER_TOKEN).
    # Safe no-op when token is unset, regardless of headers present.
    override = _try_resolve_test_override(
        request, settings, manager, real_ip=request.headers.get("X-Real-Ip")
    )
    if override is not None:
        return override

    # Check for local development environment or explicit mock flag
    if settings.ENV.upper().startswith("LOCAL") or getattr(settings, "MOCK_USER_DETAILS", False):
        # Build mock user from env-var overrides if provided
        mock_email = settings.MOCK_USER_EMAIL or LOCAL_DEV_USER.email
        mock_username = settings.MOCK_USER_USERNAME or LOCAL_DEV_USER.username
        mock_name = settings.MOCK_USER_NAME or LOCAL_DEV_USER.user
        mock_ip = settings.MOCK_USER_IP or LOCAL_DEV_USER.ip
        groups_source = "default"
        mock_groups = LOCAL_DEV_USER.groups
        if settings.MOCK_USER_GROUPS:
            try:
                # Try JSON first (e.g. '["a","b"]')
                import json as _json
                parsed = _json.loads(settings.MOCK_USER_GROUPS)
                if isinstance(parsed, list) and all(isinstance(x, str) for x in parsed):
                    mock_groups = parsed
                    groups_source = "json"
                else:
                    raise ValueError("MOCK_USER_GROUPS JSON must be an array of strings")
            except Exception:
                # Fallback to comma-separated string
                csv = [g.strip() for g in settings.MOCK_USER_GROUPS.split(',') if g.strip()]
                if csv:
                    mock_groups = csv
                    groups_source = "csv"
        logger.info(
            f"Local/mock user mode: using overrides(email={mock_email}, username={mock_username}, user={mock_name}, ip={mock_ip}, groups_source={groups_source}, groups={mock_groups})"
        )
        return UserInfo(
            email=mock_email,
            username=mock_username,
            user=mock_name,
            ip=mock_ip,
            groups=mock_groups,
        )

    # Logic for non-local environments
    real_ip = request.headers.get("X-Real-Ip")

    # Try using OBO client with current_user.me() first (no admin permissions required)
    obo_token = request.headers.get('x-forwarded-access-token')
    # Diagnostic: surface which forwarded headers actually arrive from the
    # Databricks Apps proxy. Without these at INFO level we can't tell the
    # difference between "OBO header missing" vs "OBO header present but empty"
    # vs "scope not granted" when triaging a deployed app.
    fwd_email = request.headers.get('X-Forwarded-Email')
    fwd_user = request.headers.get('X-Forwarded-User')
    logger.info(
        "auth.headers: x-forwarded-access-token=%s, X-Forwarded-Email=%s, X-Forwarded-User=%s",
        "present" if obo_token else "MISSING",
        fwd_email or "<none>",
        fwd_user or "<none>",
    )
    if obo_token:
        logger.info("Using OBO token with current_user.me() for user lookup (no admin permissions required).")
        try:
            obo_client = await run_request_worker(get_obo_workspace_client, request, settings)
            user_info_response = await run_request_worker(
                manager.get_current_user, obo_client=obo_client, real_ip=real_ip,
            )
            return user_info_response
        except ValueError as e:
            logger.error("Configuration error using OBO client: %s", e)
            raise HTTPException(status_code=500, detail="Server configuration error")
        except HTTPException:
            raise
        except Exception as e:
            # Reading the user with their own token failed. Degrade to the
            # proxy-asserted identity instead of failing every request.
            issue = _classify_obo_lookup_failure(e)
            logger.error(
                "OBO current-user lookup failed (identity_issue=%s): %s", issue, e, exc_info=True,
            )
            degraded = _degraded_identity_from_headers(request, real_ip, issue)
            if degraded is not None:
                return degraded
            raise HTTPException(status_code=500, detail="Failed to retrieve user details")

    # Fallback: Use get_user_details_by_email if no OBO token (requires admin permissions)
    logger.info(
        "No OBO token (x-forwarded-access-token) on request, falling back to SP-scoped get_user_details_by_email. "
        "If groups appear missing in the response, the app's user_authorization scopes likely need iam.current-user:read."
    )
    user_email = request.headers.get("X-Forwarded-Email")
    if not user_email:
        user_email = request.headers.get("X-Forwarded-User")

    if not user_email:
        logger.error("Could not find user email in request headers (X-Forwarded-Email or X-Forwarded-User) for SDK lookup.")
        raise HTTPException(status_code=400, detail="User email not found in request headers for SDK lookup.")

    try:
        # Call the manager method (fallback, requires admin permissions)
        user_info_response = await run_request_worker(
            manager.get_user_details_by_email, user_email=user_email, real_ip=real_ip,
        )
        return user_info_response

    except ValueError as e:
        logger.error("Configuration error in UsersManager: %s", e)
        raise HTTPException(status_code=500, detail="Server configuration error")
    except (NotFound, RuntimeError) as e:
        # The service principal couldn't read the user (usually it lacks the
        # rights to). The proxy did authenticate them, so keep them signed in.
        logger.error("Service-principal lookup failed for %s: %s", user_email, e, exc_info=True)
        degraded = _degraded_identity_from_headers(
            request, real_ip, IDENTITY_ISSUE_USER_TOKEN_MISSING,
        )
        if degraded is not None:
            return degraded
        raise HTTPException(status_code=500, detail="Failed to retrieve user details")
    except HTTPException:
        raise # Re-raise potential 400 from header check above
    except Exception as e:
        logger.error("Unexpected error in get_user_details_from_sdk dependency for %s", user_email, exc_info=True)
        raise HTTPException(status_code=500, detail="An unexpected error occurred")


async def require_ontos_admin(
    user_details: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
) -> UserInfo:
    """FastAPI dependency that gates an endpoint on Ontos admin membership.

    "Ontos admin" means the caller holds at least one ``AppRole`` flagged
    ``is_admin=True``, by workspace group (``assigned_groups``) or by email
    (``assigned_users``).
    This is distinct from ``settings:ADMIN`` (which only governs administration
    of the Settings feature) and from workspace admin via
    ``APP_ADMIN_DEFAULT_GROUPS`` (which gates moderation-style operations).

    Use this for routes that grant capabilities beyond a single feature —
    impersonation, MCP token management, full role catalog access, etc.
    """
    if not auth_manager.is_user_ontos_admin(
        user_details.groups, user_details.email, user_details.username
    ):
        logger.warning(
            "Ontos admin required but caller '%s' is not in any is_admin role",
            user_details.user or user_details.email,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Ontos admin role required.",
        )
    return user_details


def is_ontos_admin(request: Request, user: Optional[UserInfo]) -> bool:
    """Whether ``user`` is an Ontos admin, as ``require_ontos_admin`` decides, for a check
    inside a route. False when it can't be told (no authorization manager, an error)."""
    if user is None:
        return False
    try:
        auth_manager = getattr(request.app.state, "authorization_manager", None)
        return bool(
            auth_manager is not None
            and auth_manager.is_user_ontos_admin(user.groups, user.email, user.username)
        )
    except Exception:
        logger.warning("Could not check whether the caller is an Ontos admin.", exc_info=True)
        return False


def can_waive_separation_of_duties(request: Request, user: Optional[UserInfo]) -> bool:
    """Whether ``user`` may approve an item they submitted themselves (separation of duties).

    Only a workspace admin (a group in ``APP_ADMIN_DEFAULT_GROUPS``, ``is_user_admin``)
    or a direct Ontos admin (an ``is_admin`` role by workspace group or email,
    ``is_ontos_admin``) may. A team's role override and an applied role ("act as
    role") never count: neither check reads them. The caller records the waiver
    (e.g. ``override: true`` in the audit entry).
    """
    if user is None:
        return False
    return (
        is_user_admin(user.groups or [], get_settings(), user_email=user.email)
        or is_ontos_admin(request, user)
    )


_TEAM_ROLES_CACHE_ATTR = "_ontos_team_roles"


def _request_cache(request: Request, attr: str) -> dict:
    """A dict on ``request.state`` that lives for the request (a throwaway one without state)."""
    state = getattr(request, "state", None)
    cache = getattr(state, attr, None) if state is not None else None
    if not isinstance(cache, dict):
        cache = {}
        if state is not None:
            try:
                setattr(state, attr, cache)
            except Exception:
                pass
    return cache


def lookup_user_team_roles(request: Request, user_identifier: Optional[str], user_groups: List[str]) -> List[str]:
    """Every team role override that applies to the user, through their own entry or a group's.

    Teams are found by the user's identifier and by each of their groups, so a team
    the user belongs to only through a group counts too (#1245). The user's own
    entries come first. A failed lookup grants nothing: it returns no roles. Cached
    on ``request.state`` for the rest of the request.
    """
    if not user_identifier and not user_groups:
        return []
    key = ((user_identifier or "").strip().lower(), tuple(sorted({(g or "").lower() for g in user_groups or []})))
    cache = _request_cache(request, _TEAM_ROLES_CACHE_ATTR)
    if key in cache:
        return cache[key]
    roles = _load_user_team_roles(request, user_identifier, user_groups)
    cache[key] = roles
    return roles


def _load_user_team_roles(request: Request, user_identifier: Optional[str], user_groups: List[str]) -> List[str]:
    try:
        teams_manager = getattr(request.app.state, 'teams_manager', None)
        if not teams_manager:
            logger.debug("Teams manager not available in app state")
            return []
        db_gen = get_db()
        db = next(db_gen)
        try:
            # Team rows with their members only; no read-model conversion per team.
            user_teams = teams_manager.get_team_rows_for_user(db, user_identifier or "", list(user_groups or []))
            roles = team_role_overrides(user_teams, user_identifier or "", user_groups or [])
            if roles:
                logger.debug("Team role overrides for user %s: %s", user_identifier, roles)
            return roles
        finally:
            db_gen.close()
    except Exception as e:
        logger.warning("Error checking team role overrides for user %s: %s", user_identifier, e)
        return []


async def get_user_team_role_overrides(user_identifier: str, user_groups: List[str], request: Request) -> Optional[str]:
    """The first team role override that applies to the user, or None.

    For role-name matching only (e.g. comment audiences). Permission checks combine
    every override; use ``resolve_effective_permissions``.
    """
    roles = lookup_user_team_roles(request, user_identifier, user_groups)
    return roles[0] if roles else None


def effective_permissions_for(
    auth_manager: AuthorizationManager,
    settings_manager: Optional[SettingsManager],
    user_email: Optional[str],
    user_groups: Optional[List[str]],
    team_roles: List[str],
    *,
    apply_role_override: bool = True,
    user_username: Optional[str] = None,
) -> Dict[str, FeatureAccessLevel]:
    """Effective permissions from the given team roles plus the user's groups and email.

    An applied role override ("act as role", from the role switcher) replaces
    everything when ``apply_role_override`` is set. Otherwise the user's group and
    email roles and every team role combine, per feature by the highest level.
    """
    if apply_role_override and settings_manager is not None and user_email:
        applied_role_id = None
        try:
            applied_role_id = settings_manager.get_applied_role_override_for_user(user_email)
        except Exception:
            applied_role_id = None
        if applied_role_id:
            try:
                return settings_manager.get_feature_permissions_for_role_id(applied_role_id)
            except ValueError:
                # The role was deleted after it was applied: use the user's own roles
                # instead of failing every request.
                logger.warning(
                    "Applied role override %s for %s no longer exists; using the user's roles",
                    applied_role_id, user_email,
                )
    return auth_manager.get_user_effective_permissions(
        user_groups or [], team_roles, user_email=user_email, user_username=user_username,
    )


def applied_role_for(user: Any, settings_manager: Any) -> Optional[AppRole]:
    """The role the caller acts as through the role switcher, or None.

    Looked up the way :func:`effective_permissions_for` resolves it: by the exact
    ``user.email`` (overrides are stored under it, case-sensitively). A dangling
    override, whose role was deleted, counts as no override.
    """
    email = getattr(user, "email", None)
    if not email:
        return None
    applied_role_id = settings_manager.get_applied_role_override_for_user(email)
    if not applied_role_id:
        return None
    return settings_manager.get_app_role(applied_role_id)


_PERMISSIONS_CACHE_ATTR = "_ontos_effective_permissions"


def effective_permissions_for_request(
    request: Request,
    user_email: Optional[str],
    user_groups: Optional[List[str]],
    auth_manager: Optional[AuthorizationManager] = None,
    *,
    apply_role_override: bool = True,
    user_username: Optional[str] = None,
) -> Dict[str, FeatureAccessLevel]:
    """The user's effective feature permissions (synchronous form of ``resolve_effective_permissions``).

    Precedence: an applied role override replaces everything; otherwise group and
    email roles and every applying team role override combine by highest level per
    feature. The result is cached on ``request.state`` for the rest of the request,
    so several checks in one request resolve once.
    """
    if auth_manager is None:
        auth_manager = getattr(request.app.state, "authorization_manager", None)
    if auth_manager is None:
        raise RuntimeError("AuthorizationManager not found in app state")

    # The email stays as given: the applied-override lookup is exact, so two casings
    # can resolve differently and must not share an entry.
    key = (
        user_email or "",
        (user_username or "").strip().lower(),
        tuple(sorted({(g or "").lower() for g in user_groups or []})),
        apply_role_override,
        id(auth_manager),
    )
    cache = _request_cache(request, _PERMISSIONS_CACHE_ATTR)
    if key in cache:
        return cache[key]

    settings_manager = getattr(request.app.state, "settings_manager", None)
    team_roles = lookup_user_team_roles(request, user_email, list(user_groups or []))
    permissions = effective_permissions_for(
        auth_manager, settings_manager, user_email, user_groups, team_roles,
        apply_role_override=apply_role_override, user_username=user_username,
    )
    cache[key] = permissions
    return permissions


@manager_session_scope(independent=True)
def _effective_permissions_read(*args, **kwargs):
    """Async entry points own a short-lived read scope in their worker thread."""
    return effective_permissions_for_request(*args, **kwargs)


@manager_session_scope(independent=True)
def _feature_admin_read(*args, **kwargs):
    return is_user_feature_admin_sync(*args, **kwargs)


async def check_user_project_access(user_identifier: str, user_groups: List[str], project_id: str, request: Request) -> bool:
    """Check if a user has access to a specific project."""
    try:
        # Get projects manager from app state
        projects_manager = getattr(request.app.state, 'projects_manager', None)
        if not projects_manager:
            logger.debug("Projects manager not available in app state")
            return False

        # Get database session
        db = next(get_db())
        try:
            # Check if user has access to the project
            return projects_manager.check_user_project_access(db, user_identifier, user_groups, project_id)
        finally:
            db.close()
    except Exception as e:
        logger.warning("Error checking project access for user %s to project %s: %s", user_identifier, project_id, e)
        return False


class ProjectAccessChecker:
    """FastAPI Dependency to check user access to a specific project."""
    def __init__(self, project_id_param: str = "project_id"):
        self.project_id_param = project_id_param
        logger.debug("ProjectAccessChecker initialized for parameter '%s'", self.project_id_param)

    async def __call__(
        self,
        request: Request,
        user_details: UserInfo = Depends(get_user_details_from_sdk)
    ):
        """Performs the project access check when the dependency is called."""
        # Extract project_id from path parameters
        project_id = request.path_params.get(self.project_id_param)
        if not project_id:
            logger.warning("Project ID parameter '%s' not found in request", self.project_id_param)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Project ID parameter '{self.project_id_param}' not found"
            )

        logger.debug("Checking project access for user '%s' to project '%s'", user_details.email, project_id)

        user_groups = user_details.groups or []
        has_access = await check_user_project_access(
            user_details.email,
            user_groups,
            project_id,
            request
        )

        if not has_access:
            logger.warning(
                f"Project access denied for user '{user_details.email}' to project '{project_id}'"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied to project '{project_id}'"
            )

        logger.debug("Project access granted for user '%s' to project '%s'", user_details.email, project_id)
        return


async def enforce_feature_permission(
    feature_id: str,
    required_level: FeatureAccessLevel,
    user_details: UserInfo,
    request: Request,
) -> None:
    """Programmatic equivalent of :class:`PermissionChecker` for use inside
    route handler bodies.

    Raises ``HTTPException(403)`` if the user lacks the required permission
    level for the given feature. Reuses the same precedence as
    ``PermissionChecker.__call__``: explicit role override > team role
    override > group-based effective permissions.

    Exists because some endpoints (notably the wizard endpoints) need to
    dispatch the feature_id at request time based on path/body data, which
    can't be done with FastAPI's ``Depends`` (resolved before the handler
    runs).
    """
    # A user with no groups may still hold a role via direct email assignment
    # (assigned_users, #196/#760), so only deny early when there is neither.
    if not user_details.groups and not user_details.email:
        logger.warning(
            "User '%s' has no groups and no email. Denying access for '%s'",
            user_details.user or user_details.email,
            feature_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User has no assigned groups or email, cannot determine permissions.",
        )

    auth_manager: AuthorizationManager = getattr(request.app.state, "authorization_manager", None)
    if not auth_manager:
        logger.critical("AuthorizationManager not found in app state during enforce_feature_permission")
        raise HTTPException(status_code=503, detail="Authorization service not configured.")

    try:
        # Mirror PermissionChecker.__call__: team override → applied role override → group merge.
        effective_permissions = await resolve_effective_permissions(
            user_details.email, user_details.groups, request,
            user_username=user_details.username,
        )

        if not auth_manager.has_permission(effective_permissions, feature_id, required_level):
            user_level = effective_permissions.get(feature_id, FeatureAccessLevel.NONE)
            logger.warning(
                "Permission denied for user '%s' on feature '%s'. Required: '%s', Found: '%s'",
                user_details.user or user_details.email,
                feature_id,
                required_level.value,
                user_level.value,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions for feature '{feature_id}'. Required level: {required_level.value}.",
            )
    except HTTPException:
        raise
    except Exception:
        logger.error(
            "Unexpected error during enforce_feature_permission for feature '%s'",
            feature_id,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error checking user permissions.",
        )


async def has_feature_permission(
    feature_id: str,
    required_level: FeatureAccessLevel,
    user_details: UserInfo,
    request: Request,
) -> bool:
    """Whether the user has ``required_level`` on the feature, resolved as
    :func:`enforce_feature_permission` does (role override, team override,
    groups), for a route that only changes what it does when it hasn't."""
    try:
        await enforce_feature_permission(feature_id, required_level, user_details, request)
    except HTTPException as e:
        if e.status_code == status.HTTP_403_FORBIDDEN:
            return False
        raise
    return True


def user_can_adopt_entity_ids_for(auth_manager, user, feature_id: str) -> bool:
    """Return True if the caller may adopt an entity's UUID from an imported file.

    Allowed when the caller holds any role flagged ``can_adopt_entity_ids=True``
    OR when they hold ADMIN on the target feature (#853 review). The toggle itself
    defaults to off; this check only matters when the client explicitly opts in.

    Both parts use the roles the user holds by group or by direct assignment
    (``assigned_users``, matched on the caller's email, #1713), not team role
    overrides or an applied role override.
    """
    groups = getattr(user, "groups", None) or []
    email = getattr(user, "email", None)
    username = getattr(user, "username", None)
    try:
        if auth_manager.user_can_adopt_entity_ids(groups, email, username):
            return True
    except Exception:
        logger.warning("user_can_adopt_entity_ids check failed; falling back to feature-admin.", exc_info=True)
    try:
        effective = auth_manager.get_user_effective_permissions(
            groups, None, user_email=email, user_username=username,
        )
        return auth_manager.has_permission(effective, feature_id, FeatureAccessLevel.ADMIN)
    except Exception:
        logger.warning("Feature-admin check for adopting ids failed for '%s'; denying.", feature_id, exc_info=True)
        return False


def user_has_feature_level(
    auth_manager, user, feature_id: str, required_level: FeatureAccessLevel,
    request: Optional[Request] = None,
) -> bool:
    """Imperative permission check for conditional in-handler gates.

    For secondary checks such as the import "create missing domains" toggle, which
    must require ``data-domains`` write on top of the entity's own write permission.
    The level is resolved as :class:`PermissionChecker` resolves it
    (``effective_permissions_for_request``: an applied role override, else group,
    email and team roles combined), so a gate and the route it guards agree.

    **Fails closed.** Any exception during resolution is caught and ``False`` is
    returned (with a warning log), so a transient error denies the extra capability
    rather than silently granting it. A call without ``request`` denies too.
    """
    if request is None:
        logger.warning(
            "user_has_feature_level called without a request for '%s'; denying.", feature_id,
        )
        return False
    try:
        effective = effective_permissions_for_request(
            request, getattr(user, "email", None), getattr(user, "groups", None) or [], auth_manager,
            user_username=getattr(user, "username", None),
        )
        return auth_manager.has_permission(effective, feature_id, required_level)
    except Exception:
        logger.warning("user_has_feature_level check failed for feature '%s'; denying.", feature_id, exc_info=True)
        return False


class PermissionChecker:
    """FastAPI Dependency to check user permissions for a feature."""
    def __init__(self, feature_id: str, required_level: FeatureAccessLevel):
        self.feature_id = feature_id
        self.required_level = required_level
        logger.debug("PermissionChecker initialized for feature '%s' requiring level '%s'", self.feature_id, self.required_level.value)

    async def __call__(
        self,
        request: Request, # Inject request to potentially access app state
        user_details: UserInfo = Depends(get_user_details_from_sdk), # Now uses local function
        auth_manager: AuthorizationManager = Depends(get_auth_manager)
    ):
        """Performs the permission check when the dependency is called."""
        logger.debug("Checking permission for feature '%s' (level: '%s') for user '%s'", self.feature_id, self.required_level.value, user_details.user or user_details.email)

        # A user with no groups may still hold a role via direct email assignment
        # (assigned_users, #196/#760), so only deny early when there is neither.
        if not user_details.groups and not user_details.email:
            logger.warning("User '%s' has no groups and no email. Denying access for '%s'", user_details.user or user_details.email, self.feature_id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User has no assigned groups or email, cannot determine permissions."
            )

        failure = None
        try:
            # Applied role override, else team role override + group/email roles.
            effective_permissions = await resolve_effective_permissions(
                user_details.email, user_details.groups, request, auth_manager=auth_manager,
                user_username=user_details.username,
            )
            has_required_permission = auth_manager.has_permission(
                effective_permissions,
                self.feature_id,
                self.required_level
            )

            if not has_required_permission:
                user_level = effective_permissions.get(self.feature_id, FeatureAccessLevel.NONE)
                logger.warning(
                    f"Permission denied for user '{user_details.user or user_details.email}' "
                    f"on feature '{self.feature_id}'. Required: '{self.required_level.value}', Found: '{user_level.value}'"
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Insufficient permissions for feature '{self.feature_id}'. Required level: {self.required_level.value}."
                )

            logger.debug("Permission granted for user '%s' on feature '%s'", user_details.user or user_details.email, self.feature_id)
            # If permission is granted, the dependency resolves successfully (returns None implicitly)
            return

        except HTTPException:
            raise # Re-raise exceptions from dependencies (like 503 from get_auth_manager)
        except Exception as e:
            failure = permission_check_failure(self.feature_id, e)
        raise failure

# --- Pre-configured Dependency Instances (Optional but convenient) ---
# You can create instances here for common permission levels

def require_admin(feature_id: str) -> PermissionChecker:
    return PermissionChecker(feature_id, FeatureAccessLevel.ADMIN)

def require_read_write(feature_id: str) -> PermissionChecker:
    return PermissionChecker(feature_id, FeatureAccessLevel.READ_WRITE)

def require_read_only(feature_id: str) -> PermissionChecker:
    return PermissionChecker(feature_id, FeatureAccessLevel.READ_ONLY)

# Example for a feature-specific check
def require_data_product_read() -> PermissionChecker:
    return PermissionChecker('data-products', FeatureAccessLevel.READ_ONLY)

# Project access convenience functions
def require_project_access(project_id_param: str = "project_id") -> ProjectAccessChecker:
    return ProjectAccessChecker(project_id_param) 


class ApprovalChecker:
    """FastAPI Dependency to check if the user has approval privilege for an entity.

    Example: ApprovalChecker(ApprovalEntity.CONTRACTS) or ApprovalChecker('CONTRACTS')
    """
    def __init__(self, entity: ApprovalEntity | str):
        self.entity = ApprovalEntity(entity) if not isinstance(entity, ApprovalEntity) else entity
        logger.debug("ApprovalChecker initialized for entity '%s'", self.entity.value)

    async def __call__(
        self,
        request: Request,
        user_details: UserInfo = Depends(get_user_details_from_sdk),
        settings_manager: SettingsManager = Depends(get_settings_manager)
    ):
        try:
            # If a role override is applied, use it
            applied_role_id = settings_manager.get_applied_role_override_for_user(user_details.email)
            approval = False
            if applied_role_id:
                role = settings_manager.get_app_role(applied_role_id)
                ap = (role.approval_privileges or {}) if role else {}
                approval = bool(ap.get(self.entity, False))
            else:
                # Union across roles the user holds (by group or by user)
                # Normalize to lowercase for case-insensitive matching
                user_groups = set(g.lower() for g in (user_details.groups or []))
                user_email_norm = normalize_email(user_details.email)
                roles = settings_manager.list_app_roles()
                ap_union: dict[ApprovalEntity, bool] = {}
                for role in roles:
                    try:
                        # By group or by user assignment (case-insensitive)
                        if not role_matches(
                            role, user_groups, user_email_norm, user_details.username,
                        ):
                            continue
                        for k, v in (role.approval_privileges or {}).items():
                            ap_union[ApprovalEntity(k)] = ap_union.get(ApprovalEntity(k), False) or bool(v)
                    except Exception:
                        continue
                approval = bool(ap_union.get(self.entity, False))

            if not approval:
                logger.warning(
                    f"Approval denied for user '{user_details.user or user_details.email}' on entity '{self.entity.value}'"
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Insufficient approval privilege for '{self.entity.value}'."
                )
            return
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Unexpected error during approval check for '%s'", self.entity.value, exc_info=True)
            raise HTTPException(status_code=500, detail="Error checking approval privileges")


# --- Demo-data routes: settings admin OR optional setup token ---

DEMO_SETUP_TOKEN_HEADER = "X-Demo-Setup-Token"

# Declared as a security scheme so Swagger "Authorize" can send the token.
demo_setup_token_scheme = APIKeyHeader(
    name=DEMO_SETUP_TOKEN_HEADER,
    auto_error=False,
    description=(
        "Optional setup token (the DEMO_SETUP_TOKEN app setting). Accepted instead of the "
        "settings-general ADMIN permission on the demo-data load/clear routes."
    ),
)


DEMO_ACCESS_VIA_ADMIN = "admin"
DEMO_ACCESS_VIA_SETUP_TOKEN = "setup_token"


def is_valid_demo_setup_token(provided: Optional[str], configured: Optional[str]) -> bool:
    """Constant-time check of a presented token.

    Always False when no token is configured, or when the configured one is shorter than
    ``MIN_DEMO_SETUP_TOKEN_LENGTH`` (settings drop it at startup; this guards later changes).
    """
    if not configured or not provided or len(configured) < MIN_DEMO_SETUP_TOKEN_LENGTH:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), configured.encode("utf-8"))


async def require_demo_admin_or_setup_token(
    request: Request,
    setup_token: Optional[str] = Depends(demo_setup_token_scheme),
    settings: Settings = Depends(get_settings),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
) -> str:
    """Allow the call for a ``settings-general`` ADMIN, or for a valid ``DEMO_SETUP_TOKEN``.

    Returns how access was granted (``"setup_token"`` or ``"admin"``) for the routes' audit
    entries.

    A presented token that is wrong, or presented while ``DEMO_SETUP_TOKEN`` is unset, does
    not grant access; the request then falls through to the admin check (403 for non-admins).
    The token value is never logged.
    """
    if is_valid_demo_setup_token(setup_token, settings.DEMO_SETUP_TOKEN):
        logger.info(
            "Demo-data access granted by setup token for '%s'",
            user_details.user or user_details.email,
        )
        return DEMO_ACCESS_VIA_SETUP_TOKEN
    if setup_token:
        logger.warning("Demo-data setup token rejected or not configured")
    await PermissionChecker("settings-general", FeatureAccessLevel.ADMIN)(
        request, user_details, auth_manager
    )
    return DEMO_ACCESS_VIA_ADMIN
