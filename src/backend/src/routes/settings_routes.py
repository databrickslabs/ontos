from typing import Any, Callable, Dict, List, Optional
import uuid
from datetime import datetime

from databricks.sdk import WorkspaceClient
from fastapi import APIRouter, Depends, HTTPException, status, Body, Request, BackgroundTasks, Query
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..common.workspace_client import get_workspace_client
from ..controller.settings_manager import SettingsManager
from ..controller.search_backend import PostgresBackend
from ..models.settings import AppRole, AppRoleCreate, JobCluster
from ..models.search_config import SearchConfig, SearchConfigResponse, SearchConfigUpdate
from ..common.database import get_db
from ..common.dependencies import (
    get_settings_manager,
    get_notifications_manager,
    get_change_log_manager,
    get_search_manager,
    AuditManagerDep,
    AuditCurrentUserDep,
    CurrentUserDep,
    DBSessionDep,
)
from ..common.authorization import PermissionChecker, get_user_details_from_sdk
from ..common.manager_dependencies import get_auth_manager
from ..controller.authorization_manager import AuthorizationManager, normalize_email, role_matches
from ..models.users import UserInfo
from ..models.settings import HandleRoleRequest
from ..models.notifications import Notification, NotificationType
from ..controller.notifications_manager import NotificationsManager
from ..common.config import get_settings
from ..common.git import GIT_LEFTOVER_REBASE_CONFLICT, GIT_PUSH_CONFLICT
from ..common.sanitization import coerce_hex_color, sanitize_markdown_input
from ..common.search_config_loader import get_search_config_loader
from ..common.app_state import get_app_state_manager
from ..common.authorization import (
    PermissionChecker,
    enforce_feature_permission,
    has_feature_permission,
    require_demo_admin_or_setup_token,
)
from ..common.features import FeatureAccessLevel
from ..common.api_errors import CodedValueError

# Configure logging
from src.common.logging import get_logger, redact_sensitive_keys
from src.common.role_name_lock import RoleNameLockedError, check_role_rename
from src.common.llm_client import resolve_llm_target
logger = get_logger(__name__)


router = APIRouter(prefix="/api", tags=["Settings"])

SETTINGS_FEATURE_ID = "settings" # Define a feature ID for settings
ROLE_NOT_FOUND = "Role not found"
UI_SETTINGS_KEY_PREFIX = "ui_"


async def require_settings_write(
    request: Request,
    user_details: UserInfo = Depends(get_user_details_from_sdk),
) -> None:
    """Gate ``PUT /api/settings`` per key: ``ui_*`` keys (UI customization and branding)
    need ``settings-ui`` READ_WRITE, every other key ``settings-general`` READ_WRITE.

    A payload with both kinds needs both; one with no keys needs ``settings-general``.
    """
    payload = await request.json()
    keys = list(payload) if isinstance(payload, dict) else []
    needs_ui = any(str(k).startswith(UI_SETTINGS_KEY_PREFIX) for k in keys)
    needs_general = not keys or any(
        not str(k).startswith(UI_SETTINGS_KEY_PREFIX) for k in keys
    )
    if needs_general:
        await enforce_feature_permission(
            'settings-general', FeatureAccessLevel.READ_WRITE, user_details, request
        )
    if needs_ui:
        await enforce_feature_permission(
            'settings-ui', FeatureAccessLevel.READ_WRITE, user_details, request
        )


@router.get('/settings')
async def get_settings_route(
    request: Request,
    user_details: UserInfo = Depends(get_user_details_from_sdk),
    manager: SettingsManager = Depends(get_settings_manager),
):
    """Get all settings including available job clusters.

    ``settings-general`` Read-only gets everything. A caller with only ``settings-ui``
    Read-only gets just the ``ui_*`` keys, which the UI Customization page loads.
    """
    if await has_feature_permission(
        'settings-general', FeatureAccessLevel.READ_ONLY, user_details, request
    ):
        ui_only = False
    else:
        await enforce_feature_permission(
            'settings-ui', FeatureAccessLevel.READ_ONLY, user_details, request
        )
        ui_only = True
    try:
        settings_data = manager.get_settings() # Renamed variable to avoid conflict
        if ui_only:
            return {
                k: v for k, v in settings_data.items() if k.startswith(UI_SETTINGS_KEY_PREFIX)
            }
        return settings_data
    except Exception as e:
        logger.error("Error getting settings", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get settings")

@router.put('/settings')
async def update_settings(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    settings_payload: dict, # Renamed to avoid conflict with module
    manager: SettingsManager = Depends(get_settings_manager),
    _: None = Depends(require_settings_write),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
):
    """Update settings (UI customization keys need settings-ui, the rest settings-general)"""
    # Turning on the Unity Catalog description write-back changes what every user's
    # save writes to Unity Catalog, so only an admin may turn it on. (Turning it off,
    # or saving it unchanged, needs only READ_WRITE: the form always sends the value.)
    if 'uc_description_writeback_enabled' in settings_payload and not isinstance(
            settings_payload['uc_description_writeback_enabled'], bool):
        raise HTTPException(
            status_code=400, detail="uc_description_writeback_enabled must be true or false")
    if settings_payload.get('uc_description_writeback_enabled') is True \
            and not manager.uc_description_writeback_enabled:
        await PermissionChecker('settings-general', FeatureAccessLevel.ADMIN)(
            request, user_details, auth_manager)
    success = False
    details = {}
    try:
        # Redact secret-shaped keys before logging — `settings_payload` may
        # contain GitHub PATs, MCP tokens, etc. The unredacted payload is
        # still passed to `manager.update_settings` below.
        logger.info(f"Received settings update request: {redact_sensitive_keys(settings_payload)}")
        logger.info(f"job_cluster_id in payload: {settings_payload.get('job_cluster_id')}")

        # Track what settings changed. This is an explicit allowlist of
        # safe keys that land in the audit-log `details` column — do NOT
        # mirror the full payload here, or secret-shaped fields will leak
        # into the audit table.
        if 'job_cluster_id' in settings_payload:
            details['job_cluster_id'] = settings_payload.get('job_cluster_id')
        if 'sync_enabled' in settings_payload:
            details['sync_enabled'] = settings_payload.get('sync_enabled')
        if 'sync_repository' in settings_payload:
            details['sync_repository'] = settings_payload.get('sync_repository')
        if 'enabled_jobs' in settings_payload:
            details['enabled_jobs'] = settings_payload.get('enabled_jobs')
        if 'allow_job_enablement_requests' in settings_payload:
            details['allow_job_enablement_requests'] = settings_payload.get('allow_job_enablement_requests')
        if 'schema_import_child_limit' in settings_payload:
            details['schema_import_child_limit'] = settings_payload.get('schema_import_child_limit')
        if 'uc_description_writeback_enabled' in settings_payload:
            details['uc_description_writeback_enabled'] = settings_payload.get(
                'uc_description_writeback_enabled')
        if 'uc_description_import_write_limit' in settings_payload:
            details['uc_description_import_write_limit'] = settings_payload.get(
                'uc_description_import_write_limit')
        # The Git token itself never goes to the audit log, only what happened to it.
        if settings_payload.get('git_password'):
            details['git_password'] = 'set'
        elif settings_payload.get('git_password_clear'):
            details['git_password'] = 'cleared'

        if 'ontos_instance_id' in settings_payload:
            details['ontos_instance_id'] = settings_payload.get('ontos_instance_id')
        if 'ontos_instance_name' in settings_payload:
            details['ontos_instance_name'] = settings_payload.get('ontos_instance_name')

        # Off the event loop: a save can install, remove or update Databricks jobs and
        # deploy their code, all blocking calls. It uses its own DB session there.
        updated, warnings = await run_in_threadpool(
            manager.update_settings_off_loop, settings_payload,
        )
        success = True
        # Saved, with what didn't apply ({code, params, message}; the UI translates the code)
        return {**updated.to_dict(), 'warnings': warnings}
    except ValueError as e:
        # Validation errors from manager (e.g. invalid branding URL, name too long)
        logger.warning(f"Settings validation error: {e}")
        details['exception'] = str(e)
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Error updating settings", exc_info=True)
        details['exception'] = str(e)
        raise HTTPException(status_code=500, detail="Failed to update settings")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="UPDATE",
            success=success,
            details=details
        )

@router.get('/settings/llm')
async def get_llm_config(_current_user: CurrentUserDep):
    """Get LLM configuration (any authenticated user; consumed by frontend bootstrap)."""
    try:
        app_settings = get_settings()
        return {
            "enabled": app_settings.LLM_ENABLED,
            "endpoint": app_settings.LLM_ENDPOINT,
            # model_service (Unity Gateway) or serving_endpoint (legacy, deprecated)
            "target_kind": resolve_llm_target(app_settings).kind,
            "disclaimer_text": sanitize_markdown_input(app_settings.LLM_DISCLAIMER_TEXT) if app_settings.LLM_DISCLAIMER_TEXT else None,
            # Do not expose system_prompt or injection_check_prompt to frontend
        }
    except Exception as e:
        logger.error("Error getting LLM config", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get LLM config")


@router.get('/settings/ui-customization')
async def get_ui_customization(_current_user: CurrentUserDep):
    """Get UI customization settings (any authenticated user; drives UI theming and branding).

    Returns settings for:
    - i18n_enabled: Whether internationalization is enabled (disable forces English)
    - custom_logo_url: URL to custom logo image
    - about_content: Custom Markdown content for About page
    - custom_css: Custom CSS to inject into the app
    - app_display_name: Global application display name (overrides default product name)
    - app_short_name: Optional short/abbreviated name for compact UI surfaces
    - favicon_url: URL to custom favicon image
    - app_tagline: Optional subtitle shown next to the name (sidebar, home)
    - custom_logo_dark_url: Optional logo for dark mode (falls back to custom_logo_url)
    - theme: primary/accent colors (#rrggbb) for light and dark mode; invalid -> None
    - show_powered_by: Show "powered by Ontos" in the sidebar while a custom brand is set
    """
    try:
        app_settings = get_settings()
        return {
            "i18n_enabled": app_settings.UI_I18N_ENABLED,
            "custom_logo_url": app_settings.UI_CUSTOM_LOGO_URL,
            "about_content": sanitize_markdown_input(app_settings.UI_ABOUT_CONTENT) if app_settings.UI_ABOUT_CONTENT else None,
            "custom_css": app_settings.UI_CUSTOM_CSS,
            "app_display_name": app_settings.UI_APP_DISPLAY_NAME,
            "app_short_name": app_settings.UI_APP_SHORT_NAME,
            "favicon_url": app_settings.UI_FAVICON_URL,
            "app_tagline": app_settings.UI_APP_TAGLINE,
            "custom_logo_dark_url": app_settings.UI_CUSTOM_LOGO_DARK_URL,
            "theme": {
                "primary": coerce_hex_color(app_settings.UI_THEME_PRIMARY),
                "primary_dark": coerce_hex_color(app_settings.UI_THEME_PRIMARY_DARK),
                "accent": coerce_hex_color(app_settings.UI_THEME_ACCENT),
                "accent_dark": coerce_hex_color(app_settings.UI_THEME_ACCENT_DARK),
            },
            "show_powered_by": app_settings.UI_SHOW_POWERED_BY,
        }
    except Exception as e:
        logger.error("Error getting UI customization settings", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get UI customization settings")


@router.get('/settings/health')
async def health_check(manager: SettingsManager = Depends(get_settings_manager)):
    """Check if the settings API is healthy"""
    try:
        manager.list_available_workflows()
        logger.info("Workflows health check successful")
        return {"status": "healthy"}
    except Exception as e:
        error_msg = f"Workflows health check failed: {e!s}"
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

@router.get('/settings/job-clusters', response_model=List[JobCluster])
async def list_job_clusters(
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('jobs', FeatureAccessLevel.READ_ONLY)),
):
    """List all available job clusters"""
    try:
        return manager.get_job_clusters()
    except Exception as e:
        logger.error("Error fetching job clusters", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch job clusters")

# --- RBAC Routes ---

@router.get("/settings/features", response_model=Dict[str, Dict[str, Any]])
async def get_features_config(
    _current_user: CurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
):
    """Get the application feature configuration including allowed access levels.

    Any authenticated user can read the feature catalog (it is permission
    metadata, not sensitive data, and is consumed by role-request flows that
    every user must be able to use).
    """
    try:
        features = manager.get_features_with_access_levels()
        return features
    except Exception as e:
        logger.error("Error getting features configuration", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get features configuration")

@router.get("/settings/roles", response_model=List[AppRole])
async def list_roles(
    manager: SettingsManager = Depends(get_settings_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
):
    """List application roles.

    Ontos admins (members of an AppRole with ``is_admin=True``) receive the
    full role catalog — required for the admin role-switcher impersonation
    path and for Settings admin UI. Non-admins receive only roles whose
    ``assigned_groups`` intersect their own groups or whose ``assigned_users``
    hold their email (case-insensitive, #1713); this
    is the set they may legitimately switch to via the membership-scoped
    role switcher, and avoids leaking the full role catalog (see #404).

    Note: this endpoint intentionally does NOT use
    ``PermissionChecker('settings-roles', READ_ONLY)``. The frontend role
    switcher (``permissions-store.fetchAvailableRoles`` /
    ``user-info.tsx``) calls this endpoint for every authenticated user;
    access control is enforced via the group-scoping above rather than via
    a feature permission.
    """
    try:
        roles = manager.list_app_roles()
        if auth_manager.is_user_ontos_admin(
            user_details.groups, user_details.email, user_details.username,
        ):
            return roles

        user_group_set = {(g or '').lower() for g in (user_details.groups or [])}
        user_email_norm = normalize_email(user_details.email)
        if not user_group_set and not user_email_norm:
            return []
        # Roles the user holds by group or by assigned user (#1713)
        return [
            r for r in roles
            if role_matches(r, user_group_set, user_email_norm, user_details.username)
        ]
    except Exception as e:
        logger.error("Error listing roles", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list roles")

@router.get("/settings/roles/summary", response_model=List[dict])
async def list_roles_summary(
    _current_user: CurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
):
    """Get a simple summary list of role names for dropdowns/selection.

    Available to any authenticated user since this powers the role-request
    dropdown that everyone must be able to use.
    """
    try:
        roles = manager.list_app_roles()
        return [{"name": role.name} for role in roles]
    except Exception as e:
        logger.error("Error listing roles summary", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list roles summary")

@router.post("/settings/roles", response_model=AppRole, status_code=status.HTTP_201_CREATED)
async def create_role(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    role_data: AppRoleCreate = Body(..., embed=False),
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-roles', FeatureAccessLevel.ADMIN)),
):
    """Create a new application role."""
    success = False
    details = {"role_name": role_data.name}
    try:
        # Delivery handled via DeliveryMixin in manager
        created_role = manager.create_app_role(
            role=role_data,
            user=current_user.email if current_user else None,
            background_tasks=background_tasks,
        )
        success = True
        if created_role and hasattr(created_role, 'id'):
            details["created_role_id"] = str(created_role.id)
        
        return created_role
    except CodedValueError as e:
        # Coded refusals (e.g. unknown hidden_nav_features) keep their code and params.
        details["exception"] = str(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except ValueError as e:
        logger.warning("Validation error creating role '%s': %s", role_data.name, e)
        details["exception"] = str(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid role data")
    except Exception as e:
        logger.error("Error creating role '%s'", role_data.name, exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail="Failed to create role")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="CREATE",
            success=success,
            details=details
        )

@router.get("/settings/roles/{role_id}/usage")
async def get_role_usage(
    role_id: str,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-roles', FeatureAccessLevel.READ_ONLY)),
):
    """What refers to the role, shown before a rename (#1872): team member overrides."""
    role = manager.get_app_role(role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ROLE_NOT_FOUND)
    return {"team_overrides": manager.count_team_role_overrides(str(role.id))}


@router.get("/settings/roles/{role_id}", response_model=AppRole)
async def get_role(
    role_id: str,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-roles', FeatureAccessLevel.READ_ONLY)),
):
    """Get a specific application role by ID."""
    try:
        role = manager.get_app_role(role_id)
        if role is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ROLE_NOT_FOUND)
        return role
    except Exception as e:
        logger.error("Error getting role %s", role_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get role")

@router.put("/settings/roles/{role_id}", response_model=AppRole)
async def update_role(
    role_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    role_data: AppRole = Body(..., embed=False),
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-roles', FeatureAccessLevel.ADMIN)),
):
    """Update an existing application role. The name is locked: an Ontos admin renames with ``allow_rename``."""
    success = False
    details = {"role_id": role_id, "role_name": role_data.name}
    renamed_from = None
    try:
        # Locked until the update commits: the rename check sees the name the update replaces
        current = manager.get_app_role_for_update(role_id)
        if current is not None and check_role_rename(
            request, current_user, current_name=current.name,
            new_name=role_data.name, allow_rename=role_data.allow_rename,
            fixed=current.name.strip().lower() == "admin", reserved=("admin",),
        ):
            renamed_from = current.name
        # Delivery handled via DeliveryMixin in manager
        updated_role = manager.update_app_role(
            role_id,
            role_data,
            user=current_user.email if current_user else None,
            background_tasks=background_tasks,
        )
        if updated_role is None:
            details["exception"] = ROLE_NOT_FOUND
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ROLE_NOT_FOUND)
        success = True
        
        return updated_role
    except RoleNameLockedError as e:
        details["exception"] = str(e)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e
    except CodedValueError as e:
        details["exception"] = str(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except ValueError as e:
        logger.warning("Validation error updating role %s: %s", role_id, e)
        details["exception"] = str(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid role data")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error updating role %s", role_id, exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail="Failed to update role")
    finally:
        if not success:
            # Nothing committed the row lock taken above
            manager.release_app_role_lock()
        if success and renamed_from is not None:
            details["rename"] = {"from": renamed_from, "to": role_data.name}
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="UPDATE",
            success=success,
            details=details
        )

@router.delete("/settings/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(
    role_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-roles', FeatureAccessLevel.ADMIN)),
):
    """Delete an application role."""
    success = False
    details = {"deleted_role_id": role_id}
    try:
        deleted = manager.delete_app_role(
            role_id, user=current_user.email if current_user else None,
            background_tasks=background_tasks,
        )
        if not deleted:
            details["exception"] = ROLE_NOT_FOUND
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ROLE_NOT_FOUND)
        success = True
        return None # Return None for 204
    except ValueError as e: # Catch potential error like deleting admin role
        logger.warning("Error deleting role %s: %s", role_id, e)
        details["exception"] = str(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete role")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error deleting role %s", role_id, exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail="Failed to delete role")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="DELETE",
            success=success,
            details=details
        )

# --- Role Request Handling ---
@router.post("/settings/roles/handle-request", status_code=status.HTTP_200_OK)
async def handle_role_request_decision(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    request_data: HandleRoleRequest = Body(...),
    settings_manager: SettingsManager = Depends(get_settings_manager),
    notifications_manager: NotificationsManager = Depends(get_notifications_manager),
    change_log_manager = Depends(get_change_log_manager),
    _: bool = Depends(PermissionChecker('settings-roles', FeatureAccessLevel.ADMIN)),
):
    """Handles the admin decision (approve/deny) for a role access request."""
    try:
        # Delegate to manager
        result = settings_manager.handle_role_request_decision(
            db=db,
            request_data=request_data,
            notifications_manager=notifications_manager,
            change_log_manager=change_log_manager
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='settings',
            action='HANDLE_ROLE_REQUEST',
            success=True,
            details={'role_id': request_data.role_id, 'approved': request_data.approved, 'user_email': request_data.requester_email}
        )
        
        return result
    except ValueError as e:
        # Role not found
        logger.error(f"Role validation error: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Error handling role request decision: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to process role request decision due to an internal error.")

# --- Demo Data Loading ---

# Allowed presets — one self-contained SQL file per preset.
DEMO_DATA_PRESETS = ("retail", "hls", "fsi", "mfg", "auto", "arf")


def _rebuild_search_index(request: Request) -> None:
    """Rebuild the global search index after a demo load/clear.

    The index is built once at startup; demo SQL writes bypass the managers'
    incremental index updates, so without this the loaded (or cleared) entities
    stay invisible to (or linger in) search until the next restart. Best-effort:
    a failed rebuild must not fail the demo operation.
    """
    search_manager = getattr(request.app.state, "search_manager", None)
    if search_manager is None:
        return
    try:
        search_manager.build_index()
    except Exception:
        logger.warning("Search index rebuild after demo data change failed", exc_info=True)


def _rebuild_knowledge_graph(request: Request) -> None:
    """Rebuild the knowledge graph after a demo load/clear (#2212).

    The packs write ``rdf_triples`` directly, but concepts are served from the
    SemanticModelsManager's in-memory graph, built at startup. Without this a
    loaded pack's concepts answer 404 (and a cleared pack's are still served)
    until the next restart. Same rebuild startup runs after it loads demo data.
    Best-effort: a failed rebuild must not fail the demo operation.
    """
    semantic_models_manager = getattr(request.app.state, "semantic_models_manager", None)
    if semantic_models_manager is None:
        return
    try:
        semantic_models_manager.rebuild_graph_from_enabled()
    except Exception:
        logger.warning("Knowledge graph rebuild after demo data change failed", exc_info=True)


def _refresh_after_demo_change(request: Request) -> None:
    """Refresh what startup builds from the data a demo load/clear just changed.

    The graph goes first: the search index takes its glossary terms from it.
    """
    _rebuild_knowledge_graph(request)
    _rebuild_search_index(request)


@router.post("/settings/demo-data/load", status_code=status.HTTP_200_OK)
async def load_demo_data(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
    access_via: str = Depends(require_demo_admin_or_setup_token),
    preset: str = Query(
        default="retail",
        description=(
            "Demo preset to load. Each preset is a fully self-contained vertical demo "
            "(no implicit content from other packs). Allowed values: "
            f"{', '.join(DEMO_DATA_PRESETS)}. Defaults to 'retail'."
        ),
    ),
):
    """
    Load a single demo preset from its self-contained SQL file.

    Each preset maps to exactly one SQL file (`demo_data_{preset}.sql`) and is
    designed to be loaded standalone on an empty database. Loading a preset does
    not pull in content from any other preset.

    Example: POST /api/settings/demo-data/load?preset=hls

    The SQL uses ON CONFLICT DO NOTHING to make re-runs and clear+reload safe.
    """
    success = False
    preset_slug = (preset or "").strip().lower()
    details: Dict[str, Any] = {
        "action": "load_demo_data", "preset": preset_slug, "via": access_via,
    }

    if preset_slug not in DEMO_DATA_PRESETS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid preset '{preset}'. Allowed values: "
                f"{', '.join(DEMO_DATA_PRESETS)}."
            ),
        )

    try:
        from pathlib import Path
        from sqlalchemy import text

        data_dir = Path(__file__).parent.parent / "data"
        sql_file: Path = data_dir / f"demo_data_{preset_slug}.sql"

        if not sql_file.exists():
            details["exception"] = f"{sql_file.name} not found"
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Demo data SQL file not found: {sql_file.name}",
            )

        connection = db.connection()
        sql_content = sql_file.read_text(encoding="utf-8")

        statements = []
        current_statement = []
        in_dollar_quote = False

        for line in sql_content.split('\n'):
            stripped = line.strip()

            if not stripped or stripped.startswith('--'):
                if current_statement:
                    current_statement.append(line)
                continue

            if "E'" in line or "$$" in line:
                in_dollar_quote = not in_dollar_quote if "$$" in line else in_dollar_quote

            current_statement.append(line)

            if stripped.endswith(';') and not in_dollar_quote:
                full_statement = '\n'.join(current_statement).strip()
                if full_statement and not full_statement.startswith('--'):
                    if full_statement.upper() not in ('BEGIN;', 'COMMIT;'):
                        statements.append(full_statement)
                current_statement = []

        executed_count = 0
        failures: List[Dict[str, str]] = []
        for stmt in statements:
            if stmt.strip():
                try:
                    nested = connection.begin_nested()
                    connection.execute(text(stmt))
                    nested.commit()
                    executed_count += 1
                except Exception as stmt_error:
                    nested.rollback()
                    err_short = str(stmt_error).splitlines()[0][:200]
                    # First token(s) of the statement identify what failed
                    # (e.g. "INSERT INTO assets") without dumping the payload.
                    head = " ".join(stmt.split()[:3])
                    logger.warning(
                        f"Statement execution FAILED ({sql_file.name}): {err_short} | at: {head}"
                    )
                    failures.append({"statement": head, "error": err_short})

        db.commit()
        _refresh_after_demo_change(request)

        # A "success" that silently dropped half the statements is a lie that
        # hides schema drift (the packs falling out of sync with migrations).
        # Report the real outcome so callers see partial loads.
        failed_count = len(failures)
        success = failed_count == 0
        details["statements_executed"] = executed_count
        details["statements_failed"] = failed_count
        details["file"] = sql_file.name
        if failures:
            details["failures"] = failures[:20]

        if success:
            logger.info(
                f"Demo data loaded successfully. Preset='{preset_slug}', "
                f"file='{sql_file.name}', statements={executed_count}."
            )
            message = (
                f"Demo data loaded successfully (preset='{preset_slug}'). "
                f"Executed {executed_count} SQL statements from {sql_file.name}."
            )
        else:
            logger.error(
                f"Demo data load INCOMPLETE. Preset='{preset_slug}', "
                f"file='{sql_file.name}': {executed_count} executed, "
                f"{failed_count} FAILED (schema drift?)."
            )
            message = (
                f"Demo data load incomplete (preset='{preset_slug}'): "
                f"{executed_count} statements executed, {failed_count} failed "
                f"from {sql_file.name}. See 'failures' for details — the pack may "
                f"be out of sync with the current schema."
            )

        return {
            "status": "success" if success else "partial",
            "message": message,
            "preset": preset_slug,
            "file": sql_file.name,
            "statements_executed": executed_count,
            "statements_failed": failed_count,
            "failures": failures[:20],
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error loading demo data", exc_info=True)
        details["exception"] = str(e)
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load demo data: {str(e)}"
        )
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="LOAD_DEMO_DATA",
            success=success,
            details=details
        )


@router.delete("/settings/demo-data", status_code=status.HTTP_200_OK)
async def clear_demo_data(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
    dry_run: bool = Query(
        default=False,
        description=(
            "List what would be deleted, and what blocks the clear, without changing anything."
        ),
    ),
    access_via: str = Depends(require_demo_admin_or_setup_token),
):
    """
    Clear all demo data from the database.

    Deletes the rows inserted by the demo packs, together with the rows that
    are part of them and were added later, also by users (e.g. subscriptions
    to a demo product, runs and results of a demo compliance policy, custom
    properties of a demo product). Comments posted on a demo entity are not
    linked to it by a foreign key and are left in place.

    User data that refers to demo rows (an asset of a demo asset type, a tag in
    a demo tag namespace, a product owned by a demo team, ...) is never deleted
    or detached: if there is any, nothing is deleted and the response (409)
    lists it per table with row ids. The clear is all or nothing.

    With `dry_run=true`, returns the rows that would be deleted per table
    (`would_delete`), how many of them were added later as parts of demo rows
    (`added_later`, per table), and the rows that would block the clear,
    without changing anything.
    """
    success = False
    details = {"action": "clear_demo_data", "dry_run": dry_run, "via": access_via}

    try:
        from pathlib import Path
        from src.utils.demo_data_sql import parse_demo_inserts
        from src.utils.demo_data_cleanup import plan_demo_clear, run_demo_clear

        # Derive the teardown directly from the demo packs instead of maintaining a
        # hand-written prefix list. The prefix list silently drifted from the packs
        # (columns/tables change under migrations, the list did not), so teardown
        # left orphaned rows behind. Parsing the packs recovers the exact
        # (table, pk_column, ids) each preset inserts; deleting those precise keys
        # in reverse insertion order is drift-proof and FK-safe (a referencing row
        # is always inserted after — thus deleted before — the row it points at),
        # and can never touch a built-in row that merely shares an id prefix.
        data_dir = Path(__file__).parent.parent / "data"
        all_inserts = []
        for preset_slug in DEMO_DATA_PRESETS:
            pack = data_dir / f"demo_data_{preset_slug}.sql"
            if pack.exists():
                all_inserts.extend(parse_demo_inserts(pack.read_text(encoding="utf-8")))

        # Coalesce every (table, pk_column) into a single DELETE, anchored at its
        # first reverse-encounter. Coalescing is required for self-referential
        # tables (e.g. data_domains.parent_id): splitting the hierarchy across
        # multiple statements can delete a parent before its child under the FK's
        # NO ACTION check, whereas one multi-row DELETE is validated at
        # end-of-statement and succeeds.
        order: List[tuple] = []
        agg: Dict[tuple, List[str]] = {}
        for ins in reversed(all_inserts):
            key = (ins.table, ins.pk_column)
            if key not in agg:
                agg[key] = []
                order.append(key)
            agg[key].extend(ins.pk_values)
        demo = [
            (table_name, pk_column, list(dict.fromkeys(agg[(table_name, pk_column)])))
            for table_name, pk_column in order
        ]

        plan = plan_demo_clear(db, demo)
        blocking = plan.blocking_report()
        details["blocking"] = [
            {k: v for k, v in b.items() if k != "ids"} for b in blocking
        ]

        if dry_run:
            would_delete = plan.deletes_report(db)
            total = sum(len(ids) for ids in would_delete.values())
            # Rows added after the demo was loaded that are part of demo rows
            # (a subscription to a demo product, a run of a demo policy): they
            # go with them, so the dry run names them apart.
            added_later = {t: len(rows) for t, rows in sorted(plan.dependents.items()) if rows}
            added_later_count = sum(added_later.values())
            success = True
            details["would_delete_counts"] = {t: len(ids) for t, ids in would_delete.items()}
            blocking_count = sum(b['count'] for b in blocking)
            return {
                "status": "dry_run",
                # code + params for clients to translate; message is the English fallback
                "code": "demo_clear_dry_run",
                "params": {
                    "would_delete": total, "added_later": added_later_count,
                    "blocking": blocking_count,
                },
                "message": (
                    f"Clearing would delete {total} records"
                    + (f", {added_later_count} of them added after the demo was loaded "
                       f"as parts of demo records (e.g. subscriptions to demo products)"
                       if added_later_count else "")
                    + (f"; {blocking_count} records of user data refer to "
                       f"demo data and would block it." if blocking else ".")
                ),
                "would_delete": would_delete,
                "added_later": added_later,
                "blocking": blocking,
            }

        if blocking:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "demo_clear_blocked",
                    "params": {"blocking": sum(b['count'] for b in blocking)},
                    "message": (
                        "Demo data was not cleared: these records were not created by the demo "
                        "but refer to demo data. Delete them, or move them off the demo data, "
                        "and clear again. Nothing was deleted."
                    ),
                    "blocking": blocking,
                },
            )

        # One transaction: if any delete fails, nothing is deleted
        deleted_counts = run_demo_clear(db, plan)
        db.commit()
        _refresh_after_demo_change(request)

        success = True
        details["deleted_counts"] = deleted_counts
        total_deleted = sum(deleted_counts.values())
        logger.info(f"Demo data cleared. Deleted {total_deleted} records.")

        return {
            "status": "success",
            "code": "demo_clear_succeeded",
            "params": {"deleted": total_deleted},
            "message": f"Demo data cleared. Deleted {total_deleted} records.",
            "deleted_counts": deleted_counts,
        }

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        logger.error("Error clearing demo data", exc_info=True)
        details["exception"] = str(e)
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "demo_clear_failed",
                "params": {"error": str(e)},
                "message": f"Failed to clear demo data; nothing was deleted: {str(e)}",
            },
        )
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="CLEAR_DEMO_DATA",
            success=success,
            details=details
        )


# --- Registration --- 

def register_routes(app):
    """Register routes with the app"""
    app.include_router(router)
    logger.info("Settings routes registered")


# --- Compliance mapping (object-type policies) ---

@router.get('/settings/compliance-mapping')
async def get_compliance_mapping(
    _: bool = Depends(PermissionChecker('compliance', FeatureAccessLevel.READ_ONLY)),
):
    """Return compliance mapping YAML content as JSON.

    See structure documented in self_service_routes._load_compliance_mapping.
    """
    try:
        from src.common.config import get_config_manager
        cfg = get_config_manager()
        data = cfg.load_yaml('compliance_mapping.yaml')
        return data or {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.error("Error loading compliance mapping", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load compliance mapping")


@router.put('/settings/compliance-mapping')
async def save_compliance_mapping(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: Dict[str, Any] = Body(...),
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('compliance', FeatureAccessLevel.ADMIN)),
):
    """Persist compliance mapping to YAML.

    422 ``compliance_mapping_policy_uses_llm_check`` when it names a policy with
    LLM_CHECK: self-service evaluates it without a model, so it would refuse every
    object of that type.
    """
    from src.controller.self_service_manager import (
        MappingPolicyUsesLlmCheckError, refuse_llm_check_in_mapping,
    )

    try:
        refuse_llm_check_in_mapping(db, payload)
    except MappingPolicyUsesLlmCheckError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        from src.common.config import get_config_manager
        cfg = get_config_manager()
        cfg.save_yaml('compliance_mapping.yaml', payload)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='settings',
            action='SAVE_COMPLIANCE_MAPPING',
            success=True,
            details={}
        )
        
        return {"status": "ok"}
    except Exception as e:
        logger.error("Error saving compliance mapping", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to save compliance mapping")


# --- Documentation System ---

@router.get('/user-docs')
async def list_available_docs(manager: SettingsManager = Depends(get_settings_manager)):
    """List all available user documentation files"""
    try:
        docs = manager.get_available_docs()
        # Return without the internal 'path' field
        result = {}
        for doc_key, doc_info in docs.items():
            entry = {
                "title": doc_info["title"],
                "description": doc_info["description"],
                "file": doc_info["file"]
            }
            # Include optional category field if present
            if "category" in doc_info:
                entry["category"] = doc_info["category"]
            result[doc_key] = entry
        return result
    except Exception as e:
        logger.error("Error listing documentation", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list documentation")

@router.get('/user-docs/{doc_name}')
async def get_documentation(doc_name: str, manager: SettingsManager = Depends(get_settings_manager)):
    """Serve a specific user documentation file by name"""
    try:
        return manager.get_documentation_content(doc_name)
    except ValueError as e:
        # Doc not found in registry
        logger.warning(f"Documentation not found: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error("Error reading documentation '%s'", doc_name, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to read documentation")

@router.get('/user-guide')
async def get_user_guide(manager: SettingsManager = Depends(get_settings_manager)):
    """Serve the USER-GUIDE.md content (alias for /user-docs/user-guide for backward compatibility)"""
    return await get_documentation("user-guide", manager)


# --- Database Schema ERD ---

@router.get('/database-schema')
async def get_database_schema(
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-general', FeatureAccessLevel.READ_ONLY)),
):
    """Extract database schema from SQLAlchemy models for ERD visualization"""
    try:
        return manager.extract_database_schema()
    except Exception as e:
        logger.error("Error extracting database schema", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to extract database schema")


# --- Search Configuration ---

@router.get('/settings/search-config', response_model=SearchConfigResponse)
async def get_search_config(
    _: bool = Depends(PermissionChecker('settings-search', FeatureAccessLevel.READ_ONLY)),
):
    """
    Get the current search configuration.
    
    Returns the search configuration including:
    - Default field settings (title, description, tags)
    - Per-asset-type configurations
    - Ranking/sorting behavior
    """
    try:
        loader = get_search_config_loader()
        config = loader.load()
        response = SearchConfigResponse.from_config(config)
        manager = get_app_state_manager('search_manager')
        if manager is not None:
            response.search_status = manager.search_status()
        return response
    except Exception as e:
        logger.error("Error getting search config", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get search configuration")


@router.put('/settings/search-config', response_model=SearchConfigResponse)
async def update_search_config(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    config_update: SearchConfigUpdate = Body(...),
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-search', FeatureAccessLevel.ADMIN)),
):
    """
    Update the search configuration.
    
    Accepts partial updates - only provided fields will be updated.
    Requires Admin permissions.
    
    After updating, the search index should be rebuilt to apply changes.
    """
    success = False
    details = {"action": "update_search_config"}
    
    try:
        loader = get_search_config_loader()
        
        # Build updates dict from the Pydantic model
        updates = {}
        if config_update.defaults is not None:
            updates["defaults"] = {
                "fields": {
                    "title": _field_config_to_dict(config_update.defaults.fields.title),
                    "description": _field_config_to_dict(config_update.defaults.fields.description),
                    "tags": _field_config_to_dict(config_update.defaults.fields.tags),
                }
            }
        
        if config_update.asset_types is not None:
            updates["asset_types"] = {}
            for asset_type, asset_config in config_update.asset_types.items():
                asset_dict = {
                    "enabled": asset_config.enabled,
                    "inherit_defaults": asset_config.inherit_defaults,
                }
                if "stemming" in asset_config.model_fields_set:  # null clears the type's flag
                    asset_dict["stemming"] = asset_config.stemming
                if asset_config.fields:
                    asset_dict["fields"] = {
                        k: _field_config_to_dict(v) 
                        for k, v in asset_config.fields.items()
                    }
                if asset_config.extra_fields:
                    asset_dict["extra_fields"] = {
                        k: _field_config_to_dict(v) 
                        for k, v in asset_config.extra_fields.items()
                    }
                updates["asset_types"][asset_type] = asset_dict
        
        if config_update.ranking is not None:
            updates["ranking"] = {
                "primary_sort": config_update.ranking.primary_sort.value,
                "secondary_sort": config_update.ranking.secondary_sort.value,
                "tertiary_sort": config_update.ranking.tertiary_sort.value,
            }

        if config_update.hybrid is not None:
            # Only the fields the request set, so a partial update keeps the rest.
            updates["hybrid"] = config_update.hybrid.model_dump(mode="json", exclude_unset=True)

        if config_update.stemming is not None:
            updates["stemming"] = config_update.stemming.model_dump(mode="json", exclude_unset=True)
        
        # Apply updates
        updated_config = loader.update(updates)
        
        success = True
        details["updated_sections"] = list(updates.keys())
        
        return SearchConfigResponse.from_config(updated_config)
        
    except ValueError as e:
        logger.warning("Validation error updating search config: %s", e)
        details["exception"] = str(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error("Error updating search config", exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail="Failed to update search configuration")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="UPDATE_SEARCH_CONFIG",
            success=success,
            details=details
        )


@router.post('/settings/search-config/rebuild-index', status_code=status.HTTP_200_OK)
async def rebuild_search_index(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-search', FeatureAccessLevel.ADMIN)),
):
    """
    Rebuild the search index.
    
    This reloads the search configuration and rebuilds the entire search index
    from all registered searchable asset managers.
    
    Use this after updating the search configuration to apply changes.
    """
    success = False
    details = {"action": "rebuild_search_index"}
    
    try:
        search_manager = get_search_manager(request)
        if search_manager is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Search manager not available"
            )
        
        # Reload config and rebuild index
        search_manager.reload_config()
        search_manager.build_index()
        
        success = True
        if isinstance(search_manager.backend, PostgresBackend):
            # Postgres reconciles in a background thread; the row count is only
            # known when it ends, and the in-memory list is always empty here.
            details["background"] = True
            return {
                "status": "started",
                "message": "Search index rebuild started in the background",
                "index_size": None
            }
        details["index_size"] = len(search_manager.index)
        
        return {
            "status": "success",
            "message": f"Search index rebuilt with {len(search_manager.index)} items",
            "index_size": len(search_manager.index)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error rebuilding search index", exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail="Failed to rebuild search index")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="REBUILD_SEARCH_INDEX",
            success=success,
            details=details
        )


def _field_config_to_dict(field) -> dict:
    """Helper to convert FieldConfig to dict for loader."""
    from ..models.search_config import FieldConfig
    if isinstance(field, FieldConfig):
        result = {
            "indexed": field.indexed,
            "match_type": field.match_type.value,
            "priority": field.priority,
            "boost": field.boost,
        }
        if field.source:
            result["source"] = field.source
        if "stemming" in field.model_fields_set:  # null clears the field's flag
            result["stemming"] = field.stemming
        return result
    return field


# --- Git Repository Management ---

def _working_copy_locked(operation: Callable[..., Any], *args: Any) -> Any:
    """``operation(*args)`` holding the delivery service's working-copy lock: a
    clone, pull or push waits for a running Sync All (and a delivery writing
    files) instead of committing half of it or changing files under it. Called
    in a worker thread."""
    try:
        from ..controller.delivery_service import get_delivery_service
        lock = get_delivery_service().git_lock
    except RuntimeError:
        return operation(*args)
    with lock:
        return operation(*args)


def _clone_or_pull_and_migrate(git_service: Any, db: Session, operation: Callable[[], Any]) -> Any:
    """Clone or pull, then the legacy migration when it went through (#255)."""
    result = operation()
    if result.clone_status.value == "cloned" and not result.error_message:
        return result, _with_legacy_migration(git_service, db, result.to_dict())
    return result, None


def _with_legacy_migration(git_service: Any, db: Session, status_dict: Dict[str, Any]) -> Dict[str, Any]:
    """A cloned or pulled repository may still have the shared domain, role and tag
    files of before #255: they are split into per-record files (see
    ``legacy_migration``); the status then counts those changes."""
    from ..file_models.legacy_migration import run_legacy_migration
    migration = run_legacy_migration(git_service, db)
    if migration is None or not (migration.migrated or migration.errors):
        return status_dict
    return {**git_service.get_status().to_dict(), "legacy_migration": migration.to_dict()}

@router.get('/settings/git/status')
async def get_git_status(
    include_diffs: bool = False,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-git', FeatureAccessLevel.READ_ONLY)),
):
    """Get the current status of the Git repository.
    
    Returns clone status, pending changes count, and optionally file diffs.
    
    Args:
        include_diffs: Whether to include file-level diffs in the response
    """
    try:
        from ..common.git import get_git_service
        git_service = get_git_service()
        status = git_service.get_status(include_diffs=include_diffs)
        return status.to_dict()
    except RuntimeError as e:
        # Git service not initialized
        return {
            "clone_status": "not_configured",
            "error_message": str(e)
        }
    except Exception as e:
        logger.error("Error getting Git status", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get Git status: {str(e)}")


@router.post('/settings/git/clone', status_code=status.HTTP_200_OK)
async def clone_git_repository(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-git', FeatureAccessLevel.READ_WRITE)),
):
    """Clone the Git repository to the export location.
    
    This is an explicit admin action to initialize the Git repository.
    The repository is cloned to {DATABRICKS_VOLUME}/git-export/, or to a
    local working copy whose exports are written there when the volume
    isn't mounted (Databricks Apps).
    """
    success = False
    details = {"action": "clone_git_repository"}
    
    try:
        from ..common.git import get_git_service
        git_service = get_git_service()
        from starlette.concurrency import run_in_threadpool
        result, migrated = await run_in_threadpool(
            _working_copy_locked, _clone_or_pull_and_migrate, git_service, db, git_service.clone)
        
        # A refused clone leaves the working copy (still cloned) as it was
        if result.clone_status.value == "cloned" and not result.error_code:
            success = True
            details["volume_path"] = result.volume_path
            return migrated if migrated is not None else result.to_dict()
        else:
            details["error"] = result.error_message
            message = result.error_message or "Failed to clone repository"
            detail: Any = message
            if result.error_code:
                detail = {
                    "code": result.error_code,
                    "message": message,
                    "params": result.error_params or {},
                }
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)
    except RuntimeError as e:
        details["exception"] = str(e)
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error cloning Git repository", exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail=f"Failed to clone repository: {str(e)}")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="GIT_CLONE",
            success=success,
            details=details
        )


@router.post('/settings/git/pull', status_code=status.HTTP_200_OK)
async def pull_git_repository(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-git', FeatureAccessLevel.READ_WRITE)),
):
    """Pull latest changes from the remote Git repository."""
    success = False
    details = {"action": "pull_git_repository"}
    
    try:
        from ..common.git import get_git_service
        git_service = get_git_service()
        from starlette.concurrency import run_in_threadpool
        result, migrated = await run_in_threadpool(
            _working_copy_locked, _clone_or_pull_and_migrate, git_service, db, git_service.pull)
        
        if result.error_message:
            details["error"] = result.error_message
            raise HTTPException(status_code=400, detail=result.error_message)
        
        success = True
        return migrated if migrated is not None else result.to_dict()
    except RuntimeError as e:
        details["exception"] = str(e)
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error pulling Git repository", exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail=f"Failed to pull repository: {str(e)}")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="GIT_PULL",
            success=success,
            details=details
        )


@router.get('/settings/git/diff')
async def get_git_diff(
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-git', FeatureAccessLevel.READ_ONLY)),
):
    """Get detailed diff of all pending changes in the Git repository."""
    try:
        from ..common.git import get_git_service
        git_service = get_git_service()
        status = git_service.get_status(include_diffs=True)
        orphans = _last_sync_orphans()
        return {
            "pending_changes_count": status.pending_changes_count,
            "changed_files": [
                {
                    "path": f.path,
                    "change_type": f.change_type,
                    "diff": f.diff,
                    # Deleted by Sync All: a file of a record type with no record (#258)
                    "orphaned": f.change_type == "deleted" and f.path in orphans,
                }
                for f in status.changed_files
            ]
        }
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Error getting Git diff", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get diff: {str(e)}")


@router.post('/settings/git/push', status_code=status.HTTP_200_OK)
async def push_git_repository(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    commit_message: Optional[str] = Body(None, embed=True),
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-git', FeatureAccessLevel.READ_WRITE)),
):
    """Commit and push all pending changes to the remote Git repository.
    
    Args:
        commit_message: Optional commit message. Auto-generated if not provided.
    """
    success = False
    details = {"action": "push_git_repository"}
    
    try:
        from ..common.git import get_git_service
        git_service = get_git_service()
        from starlette.concurrency import run_in_threadpool
        # Not half way through a Sync All, nor while a delivery writes files
        result = await run_in_threadpool(_working_copy_locked, git_service.commit_and_push, commit_message)
        
        if result.error_message and "No changes to commit" not in result.error_message:
            details["error"] = result.error_message
            if result.error_code:
                # A conflict with the remote branch is 409; the UI shows the coded text
                details["error_code"] = result.error_code
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT
                    if result.error_code in (GIT_PUSH_CONFLICT, GIT_LEFTOVER_REBASE_CONFLICT)
                    else status.HTTP_400_BAD_REQUEST,
                    detail={"code": result.error_code, "message": result.error_message,
                            "params": result.error_params or {}},
                )
            raise HTTPException(status_code=400, detail=result.error_message)
        
        success = True
        details["commit_message"] = commit_message or "(auto-generated)"
        return result.to_dict()
    except RuntimeError as e:
        details["exception"] = str(e)
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error pushing Git repository", exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail=f"Failed to push repository: {str(e)}")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="GIT_PUSH",
            success=success,
            details=details
        )


def _last_sync_orphans() -> set:
    try:
        from ..controller.delivery_service import get_delivery_service
        return get_delivery_service().last_sync_orphans
    except RuntimeError:
        return set()


@router.post('/settings/git/sync', status_code=status.HTTP_200_OK)
async def sync_all_to_git(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-git', FeatureAccessLevel.READ_WRITE)),
):
    """Sync All (#258): write every governance record to the Git working copy and
    delete the orphaned files this app wrote; nothing is committed. Returns the
    counts and files, the unknown files left on disk and coded notices.

    It runs in this request, in a worker thread, with the request's session. It
    only reads, so the session holds one pooled connection for the run; a
    background run would need a run status and polling in the UI. A delivery in
    another worker thread waits for the working-copy lock meanwhile rather than
    being deferred: a deferred delivery reports success before it is written, and
    the outbox would then take an undelivered change for delivered. (A delivery
    on the event loop is deferred, so no request is held up.)"""
    from starlette.concurrency import run_in_threadpool
    from ..controller.delivery_service import (
        SyncInProgressError, SyncUnavailableError, get_delivery_service,
    )

    success = False
    details: Dict[str, Any] = {"action": "git_sync_all"}
    try:
        try:
            delivery_service = get_delivery_service()
        except RuntimeError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={
                "code": SyncUnavailableError.code, "message": "Delivery service not available",
                "params": {}})
        try:
            result = await run_in_threadpool(delivery_service.sync_all, db)
        except SyncInProgressError as e:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail={"code": e.code, "message": str(e), "params": {}})
        except SyncUnavailableError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail={"code": e.code, "message": str(e), "params": {}})
        body = result.to_dict()
        details.update({k: body[k] for k in ("written", "unchanged", "deleted", "errors")})
        success = True
        return body
    except HTTPException as e:
        details["exception"] = {"status_code": e.status_code}
        raise
    except Exception:
        logger.error("Sync All failed", exc_info=True)
        details["exception"] = {"status_code": 500}
        raise HTTPException(status_code=500, detail={
            "code": "git_sync_failed", "message": "Sync All failed", "params": {}})
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="GIT_SYNC_ALL",
            success=success,
            details=details,
        )


# --- Delivery Mode Management ---

@router.get('/settings/delivery/status')
async def get_delivery_status(
    manager: SettingsManager = Depends(get_settings_manager),
    _: bool = Depends(PermissionChecker('settings-delivery', FeatureAccessLevel.READ_ONLY)),
):
    """Get the current delivery mode configuration and status."""
    try:
        from ..controller.delivery_service import get_delivery_service
        delivery_service = get_delivery_service()
        active_modes = delivery_service.get_active_modes()
        return {
            "modes": {
                "direct": {
                    "enabled": manager._settings.DELIVERY_MODE_DIRECT,
                    "dry_run": manager._settings.DELIVERY_DIRECT_DRY_RUN,
                },
                "indirect": {
                    "enabled": manager._settings.DELIVERY_MODE_INDIRECT,
                },
                "manual": {
                    "enabled": manager._settings.DELIVERY_MODE_MANUAL,
                },
            },
            "active_modes": [m.value for m in active_modes],
        }
    except RuntimeError:
        # Delivery service not initialized
        return {
            "modes": {
                "direct": {"enabled": False, "dry_run": False},
                "indirect": {"enabled": False},
                "manual": {"enabled": True},
            },
            "active_modes": ["manual"],
        }


def _is_ontos_admin(auth_manager: AuthorizationManager, current_user: Optional[UserInfo]) -> bool:
    return auth_manager.is_user_ontos_admin(
        current_user.groups if current_user else None,
        current_user.email if current_user else None,
        current_user.username if current_user else None,
    )


@router.get('/settings/delivery/pending')
async def get_pending_delivery_tasks(
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    change_type: Optional[str] = None,
    notifications_manager = Depends(get_notifications_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('settings-delivery', FeatureAccessLevel.READ_ONLY)),
):
    """Get pending manual delivery tasks (notifications).

    The caller's own tasks: those addressed to them, their group or their role
    (strictly: no broadcast, no Admin-role fallback). An Ontos admin sees all.
    """
    try:
        pending = notifications_manager.get_pending_delivery_notifications(
            db=db,
            change_type=change_type
        )
        if not _is_ontos_admin(auth_manager, current_user):
            pending = notifications_manager.accessible_notifications(
                db=db, notifications=pending, user_info=current_user,
                strict=True, admin_fallback=False,
            )
        return {
            "count": len(pending),
            "tasks": [n.model_dump() for n in pending]
        }
    except Exception as e:
        logger.error("Error getting pending delivery tasks", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post('/settings/delivery/complete/{notification_id}', status_code=status.HTTP_200_OK)
async def complete_delivery_task(
    notification_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notes: Optional[str] = Body(None, embed=True),
    notifications_manager = Depends(get_notifications_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('settings-delivery', FeatureAccessLevel.READ_WRITE)),
):
    """Mark a manual delivery task as completed.

    The permission says the caller may complete delivery tasks, not someone else's:
    only a manual delivery task (``delivery_manual``) addressed to the caller (the
    user, their group or their role; strictly, with no Admin-role fallback) can be
    completed, or any by an Ontos admin. Another kind of notification answers 404,
    someone else's task 403 (``notification_access_denied``).

    Args:
        notification_id: ID of the delivery notification to complete
        notes: Optional notes about the completion
    """
    success = False
    details = {"notification_id": notification_id}

    try:
        from ..controller.notifications_manager import (
            NotificationAccessDeniedError, NotificationNotFoundError,
        )

        # A failed read raises (500): it is not a missing notification
        notification = notifications_manager.find_notification(db=db, notification_id=notification_id)
        if not notification or notification.action_type != 'delivery_manual':
            raise HTTPException(status_code=404, detail="Notification not found")
        if not _is_ontos_admin(auth_manager, current_user) and not notifications_manager.can_user_access_notification(
            db=db, notification=notification, user_info=current_user,
            strict=True, admin_fallback=False,
        ):
            denied = NotificationAccessDeniedError(
                "You can only complete delivery tasks addressed to you.",
                notification_id=notification_id,
            )
            # Coded, as the notification DELETE route: the UI shows its code's message
            details["exception"] = {"type": type(denied).__name__, "code": denied.code, "status_code": 403}
            raise HTTPException(status_code=403, detail=str(denied)) from denied

        result = notifications_manager.complete_delivery_notification(
            db=db,
            notification_id=notification_id,
            completed_by=current_user.username,
            notes=notes,
        )
        
        if result is None:
            raise HTTPException(status_code=404, detail="Notification not found")
        
        success = True
        details["completed_by"] = current_user.username
        return result.model_dump()
        
    except NotificationNotFoundError:
        raise HTTPException(status_code=404, detail="Notification not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error completing delivery task", exc_info=True)
        details["exception"] = str(e)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=SETTINGS_FEATURE_ID,
            action="DELIVERY_COMPLETE",
            success=success,
            details=details
        )


# ============================================================================
# Legacy connector config endpoints (DEPRECATED — use /api/connections instead)
# Kept for backward compatibility; will be removed in a future version.
# ============================================================================

@router.get('/settings/connectors')
async def list_connectors_legacy():
    """DEPRECATED: Use GET /api/connections instead."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/api/connections", status_code=307)


@router.post('/settings/connectors/{connector_type}/test')
async def test_connector_legacy(connector_type: str):
    """DEPRECATED: Use POST /api/connections/{id}/test instead."""
    return {"error": "Deprecated. Use /api/connections/{id}/test with a connection ID."}
