"""
Routes for Sync Domains (#761).

Bidirectional sync of data domains between Ontos and Unity Catalog. UC domains
are account-scoped, so — unlike the Schema Importer — there is no connection to
choose. The app service principal performs the sync consistently for every
authorized Ontos user and requires MANAGE DISCOVER on the Databricks account.

The handlers are plain ``def``: the manager makes blocking SDK calls (one or two per
domain) and blocking DB work, so FastAPI runs them in its threadpool, off the event loop.
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

from src.common.authorization import PermissionChecker
from src.common.dependencies import (
    AuditCurrentUserDep,
    AuditManagerDep,
    DBSessionDep,
)
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.common.uc_domains_client import (
    DomainPermissionError,
    UcDomainError,
    UcDomainsClient,
)
from src.common.workspace_client import get_workspace_client
from src.controller.domain_sync_manager import DomainSyncError, DomainSyncManager
from src.models.domain_sync import (
    DomainSyncPreview,
    DomainSyncResult,
    ExportRequest,
    ImportRequest,
    sync_message,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api/domain-sync", tags=["Domain Sync"])

FEATURE_ID = "data-domains"


def _get_manager() -> DomainSyncManager:
    """Build a manager backed by the app service principal.

    Domain sync is an Ontos administrative integration. Ontos RBAC controls who
    may invoke it; the stable app identity prevents results from depending on
    which authorized administrator happened to start the sync.
    """
    ws = get_workspace_client()
    if ws is None:
        raise HTTPException(
            status_code=503,
            detail="No Databricks workspace client available for domain sync.",
        )
    return DomainSyncManager(uc_client=UcDomainsClient(ws))


def _detail(code: str, **params) -> dict:
    """``detail`` of an error response: the code and params the UI translates, plus the
    English text as a fallback."""
    _code, message, out = sync_message(code, **params)
    return {"code": code, "message": message, "params": out}


def _handle(exc: Exception):
    if isinstance(exc, DomainPermissionError):
        raise HTTPException(status_code=403, detail=_detail("domain_permission_denied"))
    if isinstance(exc, DomainSyncError):
        raise HTTPException(status_code=exc.status_code, detail=_detail(exc.code, **exc.params))
    if isinstance(exc, UcDomainError):
        raise HTTPException(status_code=502, detail=_detail(exc.code, **exc.params))
    if isinstance(exc, ValueError):
        # A bad value in the request, as before codes: a 400, without the raised text
        logger.warning("Domain sync request refused: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail=_detail("domain_sync_invalid_request"))
    logger.error("Domain sync failed: %s", exc, exc_info=True)
    raise HTTPException(status_code=500, detail=_detail("domain_sync_failed"))


# ------------------------------------------------------------------
# Import (UC -> Ontos)
# ------------------------------------------------------------------

@router.post(
    "/import/preview",
    response_model=DomainSyncPreview,
    summary="Preview importing UC domains into Ontos",
)
def import_preview(
    payload: ImportRequest,
    db: DBSessionDep = None,
    manager: DomainSyncManager = Depends(_get_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
):
    try:
        return manager.preview_import(db=db, target_root_id=payload.target_root_id)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post(
    "/import/execute",
    response_model=DomainSyncResult,
    summary="Import UC domains into Ontos",
)
def import_execute(
    payload: ImportRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    db: DBSessionDep = None,
    manager: DomainSyncManager = Depends(_get_manager),
    audit_manager: AuditManagerDep = None,
    current_user: AuditCurrentUserDep = None,
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    try:
        user_id = current_user.email if current_user else "system"
        result = manager.execute_import(db=db, target_root_id=payload.target_root_id, user_id=user_id)
        _audit(background_tasks, audit_manager, current_user, request, "DOMAIN_SYNC_IMPORT", result)
        return result
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


# ------------------------------------------------------------------
# Export (Ontos -> UC)
# ------------------------------------------------------------------

@router.post(
    "/export/preview",
    response_model=DomainSyncPreview,
    summary="Preview exporting Ontos domains to UC",
)
def export_preview(
    payload: ExportRequest,
    db: DBSessionDep = None,
    manager: DomainSyncManager = Depends(_get_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
):
    try:
        return manager.preview_export(db=db, anchor_domain_id=payload.anchor_domain_id)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post(
    "/export/execute",
    response_model=DomainSyncResult,
    summary="Export Ontos domains to UC",
)
def export_execute(
    payload: ExportRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    db: DBSessionDep = None,
    manager: DomainSyncManager = Depends(_get_manager),
    audit_manager: AuditManagerDep = None,
    current_user: AuditCurrentUserDep = None,
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    try:
        user_id = current_user.email if current_user else "system"
        result = manager.execute_export(db=db, anchor_domain_id=payload.anchor_domain_id, user_id=user_id)
        _audit(background_tasks, audit_manager, current_user, request, "DOMAIN_SYNC_EXPORT", result)
        return result
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


def _audit(background_tasks, audit_manager, current_user, request, action, result: DomainSyncResult):
    if not (audit_manager and current_user):
        return
    background_tasks.add_task(
        audit_manager.log_action_background,
        username=current_user.username,
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action=action,
        success=result.errors == 0,
        details={
            "direction": result.direction.value,
            "created": result.created,
            "matched": result.matched,
            "skipped": result.skipped,
            "errors": result.errors,
        },
    )


def register_routes(app):
    app.include_router(router)
    logger.info("Domain sync routes registered with prefix /api/domain-sync")
