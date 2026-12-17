from datetime import datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query

from src.common.dependencies import DBSessionDep, AuditManagerDep
from src.common.authorization import PermissionChecker
from src.common.features import FeatureAccessLevel
from src.models.audit_log import PaginatedAuditLogResponse

router = APIRouter(prefix="/api/audit", tags=["Audit Trail"])

@router.get(
    "",
    response_model=PaginatedAuditLogResponse,
)
async def get_audit_trail(
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    skip: int = Query(0, ge=0, description="Number of records to skip for pagination"),
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of records to return"),
    start_time: Optional[datetime] = Query(None, description="Filter logs from this time (ISO 8601)"),
    end_time: Optional[datetime] = Query(None, description="Filter logs up to this time (ISO 8601)"),
    username: Optional[str] = Query(None, description="Filter logs by username"),
    feature: Optional[str] = Query(None, description="Filter logs by feature name"),
    action: Optional[str] = Query(None, description="Filter logs by action type (e.g., CREATE, UPDATE, DELETE)"),
    success: Optional[bool] = Query(None, description="Filter logs by success status"),
    action_type: Optional[Literal["create", "update", "approve", "delete"]] = Query(
        None, description="Filter by action bucket (create, update, approve, delete)"
    ),
    include_reads: bool = Query(True, description="Include read events (GET/LIST/VIEW); false hides them"),
    _: bool = Depends(PermissionChecker('audit', FeatureAccessLevel.READ_ONLY))
):
    """Retrieve audit log entries with optional filtering and pagination."""
    total, logs = await audit_manager.get_audit_logs(
        db=db,
        skip=skip,
        limit=limit,
        start_time=start_time,
        end_time=end_time,
        username=username,
        feature=feature,
        action=action,
        success=success,
        action_type=action_type,
        include_reads=include_reads,
    )
    return PaginatedAuditLogResponse(total=total, items=logs)


@router.get(
    "/features",
    response_model=List[str],
)
async def get_audit_features(
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    _: bool = Depends(PermissionChecker('audit', FeatureAccessLevel.READ_ONLY))
):
    """List the feature ids that appear in the audit trail, for filter options."""
    return await audit_manager.get_audit_features(db)

# --- Register Routes --- #
def register_routes(app: APIRouter):
    """Register audit routes with the FastAPI app."""
    app.include_router(router)
    # Optional: Add logging confirmation
    # from src.common.logging import get_logger
    # logger = get_logger(__name__)
    # logger.info("Audit routes registered") 