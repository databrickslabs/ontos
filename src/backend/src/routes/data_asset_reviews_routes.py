from typing import List, Optional, Dict, Any, Annotated

from fastapi import APIRouter, Depends, HTTPException, status, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

# Import API models
from src.models.data_asset_reviews import (
    DataAssetReviewRequest as DataAssetReviewRequestApi,
    DataAssetReviewRequestCreate,
    DataAssetReviewRequestUpdate,
    DataAssetReviewRequestUpdateStatus,
    ReviewedAsset as ReviewedAssetApi,
    ReviewedAssetUpdate,
    AssetType,
    AssetAnalysisRequest,
    AssetAnalysisResponse
)

# Import Manager and other dependencies
from src.controller.data_asset_reviews_manager import DataAssetReviewManager
from src.controller.notifications_manager import NotificationsManager # Assuming manager is here
from src.controller.semantic_links_manager import SemanticLinksManager
from src.common.database import get_db
from src.common.workspace_client import get_workspace_client_dependency
from databricks.sdk import WorkspaceClient
from src.common.workspace_client import get_obo_workspace_client

from src.common.authorization import PermissionChecker, get_user_details_from_sdk, user_has_feature_level
from src.common.manager_dependencies import get_auth_manager
from src.common.review_access import caller_is_named_authority_reviewer
from src.controller.authorization_manager import AuthorizationManager
from src.models.users import UserInfo
from src.common.features import FeatureAccessLevel
from src.common.dependencies import (
    DBSessionDep,
    DataAssetReviewManagerDep,
    NotificationsManagerDep,
    WorkspaceClientDep,
    AuditManagerDep,
    AuditCurrentUserDep,
    CurrentUserDep,
)
from src.common.asset_access import user_has_feature
from src.models.metric_views import MetricViewLinks
from src.common.metric_views import metric_view_entity_id

from src.common.logging import get_logger
logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Data Asset Reviews"])

# --- Routes (using Annotated Types directly) --- #

@router.post("/data-asset-reviews", response_model=DataAssetReviewRequestApi, status_code=status.HTTP_201_CREATED)
def create_review_request(
    request: Request,
    request_data: DataAssetReviewRequestCreate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_WRITE))
):
    """Create a new data asset review request (Unity Catalog assets typed as the user)."""
    success = False
    details = {
        "params": {
            "requester_email": request_data.requester_email,
            "reviewer_email": request_data.reviewer_email,
            "asset_count": len(request_data.asset_fqns)
        }
    }

    try:
        logger.info(f"Received request to create data asset review from {request_data.requester_email} for {request_data.reviewer_email}")
        # Typed with the user's client, so a review doesn't reveal the type of an object
        # they can't see. Resolved here, not as a dependency, so a refusal is audited.
        user_client = None
        if manager.reads_catalog(request_data.asset_fqns):
            user_client = get_obo_workspace_client(request)
        created_request = manager.create_review_request(
            request_data=request_data, ws_client=user_client
        )
        success = True
        details["request_id"] = created_request.id
        return created_request
    except ValueError as e:
        logger.warning("Value error creating review request: %s", e)
        details["exception"] = {"type": "ValueError", "message": str(e)}
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid review request")
    except HTTPException as e:
        details["exception"] = {"type": "HTTPException", "status_code": e.status_code, "detail": e.detail}
        raise
    except Exception as e:
        logger.exception("Unexpected error creating review request")
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error creating review request.")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="data-asset-reviews",
            action="CREATE",
            success=success,
            details=details
        )

@router.get("/data-asset-reviews")
def list_review_requests(
    db: DBSessionDep,
    manager: DataAssetReviewManagerDep,
    skip: int = 0,
    limit: Optional[int] = None,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_ONLY))
):
    """Retrieve a list of data asset review requests."""
    logger.info(f"Listing data asset review requests (skip={skip}, limit={limit})")
    try:
        requests = manager.list_review_requests(skip=skip, limit=limit)
        if not requests:
            return JSONResponse(content={"items": []})
        else:
            return requests
            
    except HTTPException as http_exc:
        logger.warning(f"HTTPException caught in list_review_requests: {http_exc.status_code} - {http_exc.detail}")
        raise http_exc
    except Exception as e:
        # Catch any other exception, log it clearly, and raise a standard 500
        logger.exception(f"Unexpected error in list_review_requests: {e}") # Use logger.exception to include traceback
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, 
            detail=f"Internal server error processing request: {e}"
        )

@router.get("/data-asset-reviews/{request_id}", response_model=DataAssetReviewRequestApi)
def get_review_request(
    request_id: str,
    request: Request,
    manager: DataAssetReviewManagerDep,
    db: DBSessionDep,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
):
    """Get a specific data asset review request by its ID.

    Read-only on ``data-asset-reviews``, or a named reviewer of an Authority
    Relation review, in any status (R5): an AR reviewer opens their task without that feature.
    """
    logger.info(f"Fetching data asset review request ID: {request_id}")
    if not user_has_feature_level(auth_manager, user, 'data-asset-reviews', FeatureAccessLevel.READ_ONLY, request):
        if not caller_is_named_authority_reviewer(db, user, request_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for feature 'data-asset-reviews'. Required level: Read-only.",
            )
    try:
        request = manager.get_review_request(request_id=request_id)
        if request is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review request not found")
        return request
    except ValueError as e: # Catch mapping errors
         logger.error(f"Mapping error retrieving request {request_id}: {e}")
         raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Internal data error: {e}")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error getting review request {request_id}: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error getting review request.")

@router.patch("/data-asset-reviews/{request_id}", response_model=DataAssetReviewRequestApi)
def update_review_request(
    request: Request,
    request_id: str,
    update: DataAssetReviewRequestUpdate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_WRITE))
):
    """Update editable fields (title, notes) on a review request."""
    success = False
    details: Dict[str, Any] = {
        "params": {
            "request_id": request_id,
            "fields": list(update.dict(exclude_unset=True).keys()),
        }
    }

    try:
        logger.info(f"Updating review request {request_id} fields: {details['params']['fields']}")
        updated = manager.update_review_request(request_id=request_id, update_data=update)
        if updated is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review request not found")
        success = True
        return updated
    except ValueError as e:
        logger.warning("Value error updating review request %s: %s", request_id, e)
        details["exception"] = {"type": "ValueError", "message": str(e)}
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid update")
    except HTTPException as e:
        details["exception"] = {"type": "HTTPException", "status_code": e.status_code, "detail": e.detail}
        raise
    except Exception as e:
        logger.exception("Error updating review request %s", request_id)
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error updating review request.")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="data-asset-reviews",
            action="UPDATE",
            success=success,
            details=details,
        )


@router.put("/data-asset-reviews/{request_id}/status", response_model=DataAssetReviewRequestApi)
def update_review_request_status(
    request: Request,
    request_id: str,
    status_update: DataAssetReviewRequestUpdateStatus,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_WRITE))
):
    """Update the overall status of a data asset review request."""
    success = False
    details = {
        "params": {
            "request_id": request_id,
            "new_status": status_update.status
        }
    }

    try:
        logger.info(f"Updating status for review request ID: {request_id} to {status_update.status}")
        updated_request = manager.update_review_request_status(
            request_id=request_id, update_data=status_update,
        )
        if updated_request is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review request not found")
        success = True
        return updated_request
    except ValueError as e:
        logger.warning("Value error updating status for request %s: %s", request_id, e)
        details["exception"] = {"type": "ValueError", "message": str(e)}
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid status update")
    except HTTPException as e:
        details["exception"] = {"type": "HTTPException", "status_code": e.status_code, "detail": e.detail}
        raise
    except Exception as e:
        logger.exception("Error updating status for request %s", request_id)
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error updating request status.")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="data-asset-reviews",
            action="UPDATE",
            success=success,
            details=details
        )

@router.put("/data-asset-reviews/{request_id}/assets/{asset_id}/status", response_model=ReviewedAssetApi)
def update_reviewed_asset_status(
    request: Request,
    request_id: str,
    asset_id: str,
    asset_update: ReviewedAssetUpdate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_WRITE))
):
    """Update the status and comments of a specific asset within a review request."""
    success = False
    details = {
        "params": {
            "request_id": request_id,
            "asset_id": asset_id,
            "new_status": asset_update.status,
            "comments": asset_update.comments
        }
    }

    try:
        logger.info(f"Updating status for asset ID: {asset_id} in request {request_id} to {asset_update.status}")
        updated_asset = manager.update_reviewed_asset_status(request_id=request_id, asset_id=asset_id, update_data=asset_update)
        if updated_asset is None:
            # Distinguish between request not found and asset not found in request
            request_exists = manager.get_review_request(request_id=request_id)
            if not request_exists:
                 raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review request not found")
            else:
                 raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found within the specified review request")

        success = True
        return updated_asset
    except ValueError as e:
        logger.warning("Value error updating status for asset %s: %s", asset_id, e)
        details["exception"] = {"type": "ValueError", "message": str(e)}
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid status update")
    except HTTPException as e:
        details["exception"] = {"type": "HTTPException", "status_code": e.status_code, "detail": e.detail}
        raise
    except Exception as e:
        logger.exception("Error updating status for asset %s", asset_id)
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error updating asset status.")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="data-asset-reviews",
            action="UPDATE",
            success=success,
            details=details
        )

@router.delete("/data-asset-reviews/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_review_request(
    request: Request,
    request_id: str,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.ADMIN))
):
    """Delete a data asset review request."""
    success = False
    details = {
        "params": {
            "request_id": request_id
        }
    }

    try:
        logger.info(f"Deleting review request ID: {request_id}")
        deleted = manager.delete_review_request(request_id=request_id)
        if not deleted:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review request not found")
        success = True
        return
    except HTTPException as e:
        details["exception"] = {"type": "HTTPException", "status_code": e.status_code, "detail": e.detail}
        raise
    except Exception as e:
        logger.exception(f"Error deleting review request {request_id}: {e}")
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error deleting review request.")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="data-asset-reviews",
            action="DELETE",
            success=success,
            details=details
        )

# --- Routes for Asset Content/Preview --- #

@router.get("/data-asset-reviews/{request_id}/assets/{asset_id}/definition")
async def get_asset_definition(
    request_id: str,
    asset_id: str,
    manager: DataAssetReviewManagerDep,
    # db: DBSessionDep # No longer needed here
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_ONLY)),
    user_client: WorkspaceClient = Depends(get_obo_workspace_client),
):
    """Get the definition (e.g., SQL) for a view or function asset, read as the user."""
    logger.info(f"Getting definition for asset {asset_id} in request {request_id}")
    try:
        reviewed_asset = manager.get_reviewed_asset(request_id=request_id, asset_id=asset_id)
        if not reviewed_asset:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reviewed asset not found")

        if reviewed_asset.asset_type not in [AssetType.VIEW, AssetType.METRIC, AssetType.FUNCTION, AssetType.NOTEBOOK]:
             raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Asset definition can only be fetched for VIEW, METRIC, FUNCTION, or NOTEBOOK types, not {reviewed_asset.asset_type.value}")

        definition, language = await manager.get_asset_definition_with_language(
            asset_fqn=reviewed_asset.asset_fqn,
            asset_type=reviewed_asset.asset_type,
            ws_client=user_client,
        )

        if definition is None:
             # This might indicate asset not found by ws_client or permission issue, handled by manager logging
             raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset definition not found by the workspace client, or access denied.")
                 
        from fastapi.responses import PlainTextResponse
        # The definition's language (sql, python, …) so the editor highlights it right
        headers = {"X-Definition-Language": language} if language else None
        return PlainTextResponse(content=definition, headers=headers)
        
    except HTTPException as e:
        raise e # Re-raise specific HTTP exceptions
    except Exception as e:
        logger.exception(f"Error getting definition for asset {asset_id}: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error getting asset definition.")

@router.get("/data-asset-reviews/{request_id}/assets/{asset_id}/metric-view")
async def get_metric_view_definition(
    request_id: str,
    asset_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_ONLY)),
    user_client: WorkspaceClient = Depends(get_obo_workspace_client),
):
    """Get a metric view's definition: its YAML, its dimensions and measures, and the
    concept links of the view and of each field (``links``).

    The links need Read-only on ``semantic-models`` (like the semantic-links routes);
    without it ``links`` is empty and the rest is returned."""
    try:
        reviewed_asset = manager.get_reviewed_asset(request_id=request_id, asset_id=asset_id)
        if not reviewed_asset:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reviewed asset not found")
        if reviewed_asset.asset_type != AssetType.METRIC:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only metric views have a metric view definition, not {reviewed_asset.asset_type.value}",
            )
        result = await manager.get_metric_view_definition(
            reviewed_asset.asset_fqn, ws_client=user_client
        )
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Metric view definition not found by the workspace client, or access denied.",
            )
        if user_has_feature(request, current_user, 'semantic-models', FeatureAccessLevel.READ_ONLY):
            links_manager = SemanticLinksManager(
                db,
                semantic_models_manager=getattr(request.app.state, 'semantic_models_manager', None),
            )
            links = links_manager.list_for_metric_view(
                reviewed_asset.asset_fqn, result['metric_view'])
        else:
            links = MetricViewLinks(view_entity_id=metric_view_entity_id(reviewed_asset.asset_fqn))
        return {**result, 'links': links.model_dump()}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error getting metric view definition for asset {asset_id}: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error getting the metric view definition.")

@router.get("/data-asset-reviews/{request_id}/assets/{asset_id}/preview")
async def get_table_preview(
    request_id: str,
    asset_id: str,
    # db: DBSessionDep, # No longer needed here
    manager: DataAssetReviewManagerDep,
    limit: int = Query(25, ge=1, le=100, description="Number of rows to preview"),
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_ONLY)),
    user_client: WorkspaceClient = Depends(get_obo_workspace_client),
):
    """Get a preview of data for a table asset, read as the user."""
    logger.info(f"Getting preview for asset {asset_id} (table) in request {request_id} (limit={limit})")
    try:
        reviewed_asset = manager.get_reviewed_asset(request_id=request_id, asset_id=asset_id)
        if not reviewed_asset:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reviewed asset not found")

        if reviewed_asset.asset_type != AssetType.TABLE:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Table preview can only be fetched for TABLE types, not {reviewed_asset.asset_type.value}")

        preview_data = await manager.get_table_preview(
            table_fqn=reviewed_asset.asset_fqn, 
            limit=limit,
            ws_client=user_client,
        )

        if preview_data is None:
             # This might indicate asset not found by ws_client or permission issue, handled by manager logging
             raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Table preview not available, or access denied by the workspace client.")
             
        return preview_data
        
    except HTTPException as e:
        raise e
    except Exception as e:
        logger.exception(f"Error getting preview for asset {asset_id}: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error getting table preview.")

@router.post("/data-asset-reviews/{request_id}/assets/{asset_id}/analyze", response_model=AssetAnalysisResponse)
async def analyze_asset_with_llm(
    request: Request,
    request_id: str,
    asset_id: str,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_ONLY)),
):
    """Triggers LLM analysis for a specific asset's content (read as the user)."""
    success = False
    details = {
        "params": {
            "request_id": request_id,
            "asset_id": asset_id
        }
    }

    try:
        logger.info(f"Received request to analyze asset {asset_id} in request {request_id} with LLM.")
        # Resolved here, not as a dependency, so a refusal is audited like other failures
        user_client = get_obo_workspace_client(request)

        # Extract user token from request headers (Databricks Apps context)
        user_token = request.headers.get("x-forwarded-access-token")
        if user_token:
            logger.debug("Using user token from x-forwarded-access-token header")
        else:
            logger.debug("No user token in headers, will use DATABRICKS_TOKEN")

        # 1. Fetch the reviewed asset to get its FQN and type
        reviewed_asset_api = manager.get_reviewed_asset(request_id=request_id, asset_id=asset_id)
        if not reviewed_asset_api:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reviewed asset not found")

        details["asset_fqn"] = reviewed_asset_api.asset_fqn
        details["asset_type"] = reviewed_asset_api.asset_type.value

        # 2. Fetch the asset's definition (content) - this is an async call
        asset_content = await manager.get_asset_definition(
            asset_fqn=reviewed_asset_api.asset_fqn,
            asset_type=reviewed_asset_api.asset_type,
            ws_client=user_client,
        )

        if asset_content is None:
            if reviewed_asset_api.asset_type not in [AssetType.VIEW, AssetType.FUNCTION, AssetType.NOTEBOOK]:
                 raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"LLM content analysis currently only supports VIEW, FUNCTION, or NOTEBOOK types, not {reviewed_asset_api.asset_type.value}. Content could not be retrieved.")
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset content not found or not available for analysis.")

        # 3. Call the manager's analysis method with user token
        analysis_result = manager.analyze_asset_content(
            request_id=request_id,
            asset_id=asset_id,
            asset_content=asset_content,
            asset_type=reviewed_asset_api.asset_type,
            user_token=user_token
        )

        if not analysis_result:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="LLM analysis failed or returned no result. Check server logs.")

        success = True
        details["analysis_completed"] = True
        return analysis_result

    except HTTPException as http_exc:
        logger.error(f"HTTPException during LLM analysis for asset {asset_id}: {http_exc.detail}")
        details["exception"] = {"type": "HTTPException", "status_code": http_exc.status_code, "detail": http_exc.detail}
        raise http_exc
    except Exception as e:
        logger.exception(f"Unexpected error during LLM analysis for asset {asset_id} in request {request_id}: {e}")
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"An unexpected error occurred: {str(e)}")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="data-asset-reviews",
            action="ANALYZE_ASSET",
            success=success,
            details=details
        )

# --- Register Routes (if using a central registration pattern) --- #
def register_routes(app):
    """Register Data Asset Review routes with the FastAPI app."""
    app.include_router(router)
    logger.info("Data Asset Review routes registered") 