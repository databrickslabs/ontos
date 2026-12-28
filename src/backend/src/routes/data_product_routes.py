import os
import asyncio
import threading
from functools import wraps
from pathlib import Path
from typing import List, Dict, Any, Optional

import yaml
from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Body, Depends, Request, BackgroundTasks, Query
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError, TypeAdapter
import json
import uuid
from sqlalchemy.orm import Session

from src.controller.data_products_manager import DataProductsManager
from src.models.data_products import (
    DataProduct,
    GenieSpaceRequest,
    NewVersionRequest,
    SubscriptionCreate,
    SubscriptionResponse,
    SubscribersListResponse,
    ChangeStatusPayload,
    DeprecationPayload,
    RequestStatusChangePayload,
    HandleStatusChangePayload,
    CommitDraftRequest,
    CommitDraftResponse,
    DiffFromParentResponse
)
from src.models.users import UserInfo
from databricks.sdk.errors import PermissionDenied

from src.common.async_work import run_request_worker
from src.common.database import manager_session_scope
from src.common.asset_access import canonical_asset_id, readable_asset_id_set
from src.common.authorization import PermissionChecker, ApprovalChecker, user_has_feature_level, user_can_adopt_entity_ids_for
from src.common.authorization import effective_permissions_for_request, has_feature_permission
from src.common.manager_dependencies import get_auth_manager
from src.controller.authorization_manager import AuthorizationManager
from src.common.api_errors import CodedValueError, VersioningRequiredError
from src.controller.lifecycle_fields import (
    LifecycleFieldError, deprecation_audit_details, product_status_audit,
)
from src.common.features import FeatureAccessLevel
from src.common.file_security import sanitize_filename

from src.common.dependencies import (
    CurrentUserDep,
    DBSessionDep,
    AuditManagerDep,
    AuditCurrentUserDep,
    ChangeLogManagerDep,
)
from src.common.workflow_triggers import request_submitted_message, request_workflow_outcome
from src.models.notifications import NotificationType
from src.models.import_results import BatchImportResult
from src.common.upload_limits import read_uploads_capped
from src.common.dependencies import NotificationsManagerDep, CurrentUserDep, DBSessionDep
from src.controller.compliance_templates_manager import ComplianceIncompleteError, compliance_templates_manager
from src.controller import compliance_template_exchange
from src.models.data_products import SHOW_COMPLIANCE_UNMATCHED
from src.common.authorization import get_user_details_from_sdk

from src.common.logging import get_logger
logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Data Products"])


def _deprecation_audit(payload: DeprecationPayload) -> dict:
    """Deprecation details for the audit log."""
    return deprecation_audit_details(payload.deprecation_details())

DATA_PRODUCTS_FEATURE_ID = "data-products"

def get_data_products_manager(
    request: Request # Inject Request
) -> DataProductsManager:
    manager = getattr(request.app.state, 'data_products_manager', None)
    if manager is None:
         logger.critical("DataProductsManager instance not found in app.state!")
         raise HTTPException(status_code=500, detail="Data Products service is not available.")
    if not isinstance(manager, DataProductsManager):
        logger.critical(f"Object found at app.state.data_products_manager is not a DataProductsManager instance (Type: {type(manager)})!")
        raise HTTPException(status_code=500, detail="Data Products service configuration error.")
    return manager


def _caller_can_read_product(request, db, current_user, manager, product) -> bool:
    """Whether ``current_user`` may read ``product`` directly.

    Published products (active/deprecated) are readable by any caller with
    data-products READ_ONLY — that's the catalog/marketplace contract.
    Unpublished products (draft/proposed/under_review/approved/...) are only
    readable by data-products admins and owners (``_caller_owns_product``) and
    by whoever can decide an open review or approval of it
    (``caller_is_pending_reviewer``, #1117).
    This stops a consumer from reading an unpublished product by its id
    (ONT-NEG-011). The published and ownership rules live in
    ``src.common.product_read_rule`` (shared with the assistant tools). Fails
    closed on error; the database lookups run in savepoints, so a failed one
    doesn't abort the caller's transaction (the approvals queue checks row
    after row).
    """
    from src.common import product_read_rule as rule

    product_id = str(getattr(product, "id", "") or "")
    try:
        if rule.is_published_product(product):
            return True
        if _caller_owns_product_or_denies(request, db, current_user, product):
            return True

        # Whoever can decide an open review or approval of this product can read
        # it (#1117). Read only: no product write route consults this gate. The
        # quality-items create route (#2017) uses it as its read gate, on top of
        # its own data-domains write check, so it narrows that write, never widens it.
        from src.common.review_access import caller_is_pending_reviewer

        return caller_is_pending_reviewer(
            db,
            current_user,
            "data_product",
            product_id,
            getattr(request.app.state, "notifications_manager", None),
        )
    except Exception:
        logger.exception("Product read gate failed for %s; denying", product_id)
        return False


def _caller_owns_product_or_denies(request, db, current_user, product) -> bool:
    """``_caller_owns_product``, False on error (fail closed)."""
    try:
        with db.begin_nested():
            return _caller_owns_product(request, db, current_user, product)
    except Exception:
        logger.exception(
            "Product ownership check failed for %s; denying", getattr(product, "id", None),
        )
        return False


def _caller_owns_product(request, db, current_user, product) -> bool:
    """Whether ``current_user`` is a data-products admin or an owner of ``product``.

    Admin: data-products ADMIN, incl. via an in-app role override. Owner: the
    draft owner, a member of the owning team, or a member of the product's
    project (``src.common.product_read_rule``, membership resolved against this
    product only, ONT-NEG-011). The read gate's ownership facts, also required
    to request a review (whose named reviewer then reads the product, #1117).
    May raise: callers fail closed.
    """
    from src.common import product_read_rule as rule

    if rule.is_product_read_admin(request, current_user):
        return True
    return rule.caller_owns_product(
        db,
        product,
        caller_email=current_user.email if current_user else None,
        caller_groups=(current_user.groups if current_user else None) or [],
        caller_username=getattr(current_user, "username", None),
    )


def readable_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
):
    """The path's product, when the caller may read it (the rule of the product page).

    A product the caller can't read answers the same 404 as a missing one.
    """
    product = manager.get_product(product_id)
    if product is None or not _caller_can_read_product(request, db, current_user, manager, product):
        raise HTTPException(status_code=404, detail="Data product not found")
    return product


_COPY_REFUSED = {
    'clone': "Only the product's owners can clone it for editing",
    'version': "Only the product's owners can create a new version of it",
}


def _require_published_or_owner(request: Request, db, current_user, product, action: str) -> None:
    """The write rule of copying a product (``action``: clone-for-editing ``clone``,
    new version ``version``): the read gate lets a pending reviewer read an unpublished
    product, for deciding the review only, so a copy also needs the product published
    or the caller among its owners. 403 otherwise."""
    from src.common import product_read_rule as rule

    if not (rule.is_published_product(product)
            or _caller_owns_product_or_denies(request, db, current_user, product)):
        raise HTTPException(status_code=403, detail=_COPY_REFUSED[action])


# --- Lifecycle transitions (minimal) ---

@router.post('/data-products/{product_id}/move-to-sandbox')
async def move_product_to_sandbox(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Move a draft product to sandbox for testing (draft → sandbox)."""
    try:
        updated_product = manager.move_to_sandbox(product_id, current_user.username if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='MOVE_TO_SANDBOX',
            success=True,
            details={'product_id': product_id, 'status': updated_product.status}
        )
        
        return {'status': updated_product.status}
    except ValueError as e:
        logger.error("Validation error moving product %s to sandbox: %s", product_id, e)
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Move to sandbox failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to move product to sandbox")


@router.post('/data-products/{product_id}/submit-review')
@router.post('/data-products/{product_id}/submit-certification')
async def submit_product_for_review(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Submit a draft/sandbox product for review (draft/sandbox → proposed)."""
    try:
        updated_product = manager.submit_for_review(product_id, current_user.username if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='SUBMIT_CERTIFICATION',
            success=True,
            details={'product_id': product_id, 'status': updated_product.status}
        )
        
        return {'status': updated_product.status}
    except ValueError as e:
        logger.error("Validation error submitting product %s: %s", product_id, e)
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Submit product certification failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to submit product certification")


@router.post('/data-products/{product_id}/approve')
async def approve_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(ApprovalChecker('PRODUCTS'))
):
    """Approve a product under review (under_review → approved)."""
    try:
        updated_product = manager.approve_product(product_id, current_user.username if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='APPROVE',
            success=True,
            details={'product_id': product_id, 'status': updated_product.status}
        )
        
        return {'status': updated_product.status}
    except ValueError as e:
        logger.error("Validation error approving product %s: %s", product_id, e)
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Approve product failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to approve product")


@router.post('/data-products/{product_id}/reject')
async def reject_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(ApprovalChecker('PRODUCTS'))
):
    """Reject a product review, returning to draft (under_review → draft)."""
    try:
        updated_product = manager.reject_product(product_id, current_user.username if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='REJECT',
            success=True,
            details={'product_id': product_id, 'status': updated_product.status}
        )
        
        return {'status': updated_product.status}
    except ValueError as e:
        logger.error("Validation error rejecting product %s: %s", product_id, e)
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Reject product failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to reject product")


@router.post('/data-products/{product_id}/publish')
async def publish_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """
    Publish an approved product to make it active and available in the marketplace.

    Validates that all output ports have dataContractId set before allowing publication.
    ODPS lifecycle (aligned with ODCS): approved → active
    """
    try:
        updated_product = manager.publish_product(product_id, current_user.username if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='PUBLISH',
            success=True,
            details={'product_id': product_id, 'status': updated_product.status}
        )
        
        return {'status': updated_product.status}
    except ValueError as e:
        logger.error("Validation error publishing product %s: %s", product_id, e)
        # 409: the lifecycle has no (or no single) publish move from this stage
        from src.common.api_errors import InvalidStatusTransitionError
        from src.common.workflow_triggers import PublishBlockedError, PublishGateEvaluationError
        from src.controller.lifecycle_service import LifecycleActionUnresolvedError
        # A before_publish gate that blocks (#996) is a refused move too
        refused_move = isinstance(e, (
            InvalidStatusTransitionError, LifecycleActionUnresolvedError,
            PublishBlockedError, PublishGateEvaluationError,
        ))
        error_status = 409 if refused_move or "Invalid transition" in str(e) else 400
        raise HTTPException(status_code=error_status, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Publish product failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to publish product")


@router.post('/data-products/{product_id}/set-publication-scope')
async def set_publication_scope(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """
    Set publication scope for a data product.
    Body: { "scope": "none" | "domain" | "organization" | "external" }
    Publishing applies the same checks as POST /publish (product active, every
    output port with an approved / active contract) and fires on_publish;
    "none" unpublishes and fires on_unpublish.
    """
    scope = body.get("scope", "none")
    valid_scopes = ["none", "domain", "organization", "external"]
    if scope not in valid_scopes:
        raise HTTPException(status_code=422, detail=f"Invalid scope. Must be one of: {valid_scopes}")

    try:
        if not manager._repo.get(db=db, id=product_id):
            raise HTTPException(status_code=404, detail="Data product not found")

        try:
            product_db = manager.set_publication_scope(
                product_id, scope, current_user.username if current_user else None, db=db
            )
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))

        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='SET_PUBLICATION_SCOPE',
            success=True,
            details={'product_id': product_id, 'scope': scope}
        )

        return {
            'publication_scope': product_db.publication_scope,
            'published_at': str(product_db.published_at) if product_db.published_at else None,
            'published_by': product_db.published_by,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Set publication scope failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to set publication scope")


@router.post('/data-products/{product_id}/unpublish')
async def unpublish_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Remove a data product from the marketplace (set publication_scope to none)."""
    try:
        # Unpublishes and fires on_unpublish
        if not manager.unpublish_product(product_id, current_user.username, db=db):
            raise HTTPException(status_code=404, detail="Data product not found")

        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='UNPUBLISH',
            success=True,
            details={'product_id': product_id}
        )

        return {'publication_scope': 'none'}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Unpublish product failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to unpublish product")


@router.post('/data-products/{product_id}/request-certify')
async def request_certify_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    change_log_manager: ChangeLogManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Request certification for a data product (workflow); approvers use handle-certify."""
    certification_level = body.get("certification_level")
    if certification_level is None:
        raise HTTPException(status_code=422, detail="certification_level is required")
    message = body.get("message")

    try:
        product_db = manager._repo.get(db=db, id=product_id)
        if not product_db:
            raise HTTPException(status_code=404, detail="Data product not found")

        # A product with no deliverables (output ports) has nothing to certify;
        # block the request rather than accepting an empty product into the
        # certification workflow (ONT-CUJ-019 / ONT-NEG-008).
        if not (product_db.output_ports or []):
            raise HTTPException(
                status_code=409,
                detail="At least one deliverable is required before requesting certification",
            )

        username = current_user.username if current_user else None
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_product",
            entity_id=product_id,
            action="certification_requested",
            username=username,
            details={"certification_level": certification_level, "message": message},
        )

        # Moves a draft/sandbox product to 'proposed' (ONT-CUJ-019) and runs the
        # on_request_certify workflows
        manager.request_certification(
            product_id, certification_level, message, username, db=db
        )

        audit_manager.log_action(
            db=db,
            username=username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="REQUEST_CERTIFY",
            success=True,
            details={"product_id": product_id, "certification_level": certification_level},
        )

        return JSONResponse(
            status_code=202,
            content={"status": "requested", "message": "Certification request submitted"},
        )
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Request certify failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to submit certification request")


@router.post('/data-products/{product_id}/handle-certify')
async def handle_certify_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    change_log_manager: ChangeLogManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(ApprovalChecker('PRODUCTS')),
):
    """Approve or deny a certification request for a data product."""
    if body.get("approved") is None:
        raise HTTPException(status_code=422, detail="approved is required")

    approved = bool(body.get("approved"))
    notes = body.get("notes")
    username = current_user.username if current_user else None

    try:
        product_db = manager._repo.get(db=db, id=product_id)
        if not product_db:
            raise HTTPException(status_code=404, detail="Data product not found")

        if not approved:
            change_log_manager.log_change_with_details(
                db,
                entity_type="data_product",
                entity_id=product_id,
                action="certification_denied",
                username=username,
                details={"notes": notes},
            )
            audit_manager.log_action(
                db=db,
                username=username,
                ip_address=request.client.host if request.client else None,
                feature=DATA_PRODUCTS_FEATURE_ID,
                action="HANDLE_CERTIFY",
                success=True,
                details={"product_id": product_id, "approved": False},
            )
            return {"status": "denied"}

        certification_level = body.get("certification_level")
        if certification_level is None:
            raise HTTPException(status_code=422, detail="certification_level is required when approved is true")

        from src.controller.lifecycle_service import lifecycle_service
        if lifecycle_service.category_of(db, 'data_product', product_db) != 'active':
            raise HTTPException(
                status_code=409,
                detail=f"Product must be active to certify. Current status: {product_db.status}",
            )

        from src.repositories.certification_levels_repository import certification_levels_repo

        level = certification_levels_repo.get_by_order(db, certification_level)
        if not level:
            raise HTTPException(status_code=404, detail=f"Certification level {certification_level} not found")

        # Certifies, propagates downstream and fires on_certify
        product_db = manager.certify_at_level(
            product_id, certification_level, username, notes=notes, db=db
        )

        audit_manager.log_action(
            db=db,
            username=username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='CERTIFY',
            success=True,
            details={'product_id': product_id, 'certification_level': certification_level},
        )

        return {
            'certification_level': product_db.certification_level,
            'certified_at': str(product_db.certified_at),
            'certified_by': product_db.certified_by,
            'certification_notes': product_db.certification_notes,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Handle certify failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to handle certification request")


def _open_publication_requester(change_log_manager, db, product_id: str):
    """Who made the product's publication request, unless it was decided since; or None.

    The latest request is open until an approval (``publication_approved``) or a
    denial (``publication_denied``) is logged after it.
    """
    requested = change_log_manager.get_changes_for_entity(
        db, "data_product", product_id, limit=1, action="publication_requested",
    )
    if not requested:
        return None
    for closing in ("publication_denied", "publication_approved"):
        decided = change_log_manager.get_changes_for_entity(
            db, "data_product", product_id, limit=1, action=closing,
        )
        if decided and decided[0].timestamp >= requested[0].timestamp:
            return None
    return requested[0].username


@router.post('/data-products/{product_id}/handle-publish')
async def handle_publish_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    change_log_manager: ChangeLogManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(ApprovalChecker('PRODUCTS')),
):
    """Approve or deny a publication request for a data product."""
    if body.get("approved") is None:
        raise HTTPException(status_code=422, detail="approved is required")

    approved = bool(body.get("approved"))
    username = current_user.username if current_user else None

    try:
        product_db = manager._repo.get(db=db, id=product_id)
        if not product_db:
            raise HTTPException(status_code=404, detail="Data product not found")

        if not approved:
            change_log_manager.log_change_with_details(
                db,
                entity_type="data_product",
                entity_id=product_id,
                action="publication_denied",
                username=username,
                details={"notes": body.get("notes")},
            )
            audit_manager.log_action(
                db=db,
                username=username,
                ip_address=request.client.host if request.client else None,
                feature=DATA_PRODUCTS_FEATURE_ID,
                action="HANDLE_PUBLISH",
                success=True,
                details={"product_id": product_id, "approved": False},
            )
            return {"status": "denied"}

        scope = body.get("scope")
        if scope is None:
            raise HTTPException(status_code=422, detail="scope is required when approved is true")

        valid_scopes = ["none", "domain", "organization", "external"]
        if scope not in valid_scopes:
            raise HTTPException(status_code=422, detail=f"Invalid scope. Must be one of: {valid_scopes}")

        # Same checks and triggers as set-publication-scope. The before_publish gates
        # (#996) run for the requester, as if they published it themselves (as for a
        # contract's publish request); the approver when no open request is recorded.
        requester = _open_publication_requester(change_log_manager, db, product_id) or username
        try:
            product_db = manager.set_publication_scope(
                product_id, scope, username, db=db, gate_user=requester,
            )
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))

        # The request is decided: a later handle-publish without a new request runs
        # the gates for its approver, not for this request's requester
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_product",
            entity_id=product_id,
            action="publication_approved",
            username=username,
            details={"scope": scope},
        )
        audit_manager.log_action(
            db=db,
            username=username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='SET_PUBLICATION_SCOPE',
            success=True,
            details={'product_id': product_id, 'scope': scope},
        )

        return {
            'publication_scope': product_db.publication_scope,
            'published_at': str(product_db.published_at) if product_db.published_at else None,
            'published_by': product_db.published_by,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Handle publish failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to handle publication request")


@router.post('/data-products/{product_id}/request-publish')
async def request_publish_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    change_log_manager: ChangeLogManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Request publication for a data product (workflow); approvers use handle-publish."""
    scope = body.get("scope")
    if scope is None:
        raise HTTPException(status_code=422, detail="scope is required")

    valid_scopes = ["none", "domain", "organization", "external"]
    if scope not in valid_scopes:
        raise HTTPException(status_code=422, detail=f"Invalid scope. Must be one of: {valid_scopes}")

    justification = body.get("justification")
    username = current_user.username if current_user else None

    try:
        product_db = manager._repo.get(db=db, id=product_id)
        if not product_db:
            raise HTTPException(status_code=404, detail="Data product not found")

        # Same rule as set-publication-scope: only active-category products are published.
        from src.controller.lifecycle_service import lifecycle_service
        current_status = (product_db.status or "").lower()
        if scope != "none" and \
                lifecycle_service.category_of(db, 'data_product', product_db) != 'active':
            raise HTTPException(
                status_code=409,
                detail=f"Product must be active to publish. Current status: {product_db.status}"
            )

        change_log_manager.log_change_with_details(
            db,
            entity_type="data_product",
            entity_id=product_id,
            action="publication_requested",
            username=username,
            details={"scope": scope, "justification": justification},
        )

        # Runs the on_request_publish workflows
        executions = manager.request_publication(
            product_id, scope, justification, username, current_status, db=db
        )
        outcome = request_workflow_outcome(executions)

        audit_manager.log_action(
            db=db,
            username=username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="REQUEST_PUBLISH",
            success=True,
            details={"product_id": product_id, "scope": scope},
        )

        failed = outcome.get("workflow_status") == "failed"
        return JSONResponse(
            status_code=202,
            content={
                "status": "requested",
                "message": (
                    request_submitted_message("Publication", outcome) if failed
                    else "Publication request submitted"
                ),
                **{k: v for k, v in outcome.items() if k != "workflow_triggered"},
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Request publish failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to submit publication request")


@router.post('/data-products/{product_id}/certify')
async def certify_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(ApprovalChecker('PRODUCTS'))
):
    """
    Certify a data product at a specific certification level.
    Requires active status. Certification is now a separate dimension from status.
    Body: { "certification_level": int, "notes": str? }
    """
    certification_level = body.get("certification_level")
    if certification_level is None:
        raise HTTPException(status_code=422, detail="certification_level is required")

    try:
        product_db = manager._repo.get(db=db, id=product_id)
        if not product_db:
            raise HTTPException(status_code=404, detail="Data product not found")

        from src.controller.lifecycle_service import lifecycle_service
        if lifecycle_service.category_of(db, 'data_product', product_db) != 'active':
            raise HTTPException(
                status_code=409,
                detail=f"Product must be active to certify. Current status: {product_db.status}"
            )

        from src.repositories.certification_levels_repository import certification_levels_repo
        level = certification_levels_repo.get_by_order(db, certification_level)
        if not level:
            raise HTTPException(status_code=404, detail=f"Certification level {certification_level} not found")

        # Certifies, propagates downstream and fires on_certify
        product_db = manager.certify_at_level(
            product_id, certification_level,
            current_user.username if current_user else None,
            notes=body.get("notes"), db=db,
        )

        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='CERTIFY',
            success=True,
            details={'product_id': product_id, 'certification_level': certification_level}
        )

        return {
            'certification_level': product_db.certification_level,
            'certified_at': str(product_db.certified_at),
            'certified_by': product_db.certified_by,
            'certification_notes': product_db.certification_notes,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Certify product failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to certify product")


@router.post('/data-products/{product_id}/decertify')
async def decertify_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(ApprovalChecker('PRODUCTS'))
):
    """Remove certification from a data product."""
    try:
        product_db = manager._repo.get(db=db, id=product_id)
        if not product_db:
            raise HTTPException(status_code=404, detail="Data product not found")

        # Removes the certification and fires on_decertify
        old_level = manager.decertify_product(product_id, current_user.username, db=db)

        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='DECERTIFY',
            success=True,
            details={'product_id': product_id, 'previous_level': old_level}
        )

        return {'certification_level': None}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Decertify product failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to decertify product")


@router.post('/data-products/{product_id}/deprecate')
async def deprecate_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: DeprecationPayload = Body(default_factory=DeprecationPayload),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """
    Deprecate an active or certified product to signal it will be retired soon.
    ODPS lifecycle: active/certified → deprecated
    Body: deprecation_reason (required), sunset_date, replacement_id.
    """
    try:
        updated_product = manager.deprecate_product(
            product_id, current_user.username if current_user else None,
            deprecation=payload.deprecation_details(),
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='DEPRECATE',
            success=True,
            details={'product_id': product_id, 'status': updated_product.status,
                     **_deprecation_audit(payload)},
        )
        
        return {'status': updated_product.status}
    except LifecycleFieldError as e:
        # Missing reason, past sunset date, unusable replacement: 400 with the
        # code, as on change-status (409 stays for a status that can't deprecate)
        logger.info("Refused deprecation of product %s: %s", product_id, e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Validation error deprecating product %s: %s", product_id, e)
        from src.controller.certified_deprecation_guard import guard_refusal_status
        raise HTTPException(status_code=guard_refusal_status(e, 409), detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Deprecate product failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to deprecate product")


@router.post('/data-products/{product_id}/request-review')
async def request_product_review(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """
    Request a data steward review for a product.
    Transitions draft/sandbox → proposed → under_review with notifications.
    The reviewer is optional: without one, the review workflow resolves it.
    """
    from pydantic import BaseModel
    
    class ReviewRequest(BaseModel):
        reviewer_email: Optional[str] = None
        message: Optional[str] = None
    
    try:
        body = await request.json()
        review_request = ReviewRequest(**body)

        # The named reviewer reads the product while the review is open (#1117),
        # so only its owners or an admin may request it. A caller who can't read
        # the product gets the same 404 as reading it.
        product = manager.get_product(product_id)
        if not product:
            raise HTTPException(status_code=404, detail="Data product not found")
        if not _caller_owns_product_or_denies(request, db, current_user, product):
            if not _caller_can_read_product(request, db, current_user, manager, product):
                raise HTTPException(status_code=404, detail="Data product not found")
            raise HTTPException(
                status_code=403,
                detail={
                    'code': 'not_product_owner',
                    'message': "Only the product's owners or an admin can request its review.",
                },
            )
        
        result = manager.request_review(
            product_id=product_id,
            reviewer_email=review_request.reviewer_email,
            # The review record needs an email; the username isn't always one
            requester_email=(
                (current_user.email or current_user.username) if current_user else "unknown"
            ),
            message=review_request.message,
            current_user=current_user.username if current_user else None
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='REQUEST_REVIEW',
            success=True,
            details={'product_id': product_id, 'reviewer': review_request.reviewer_email}
        )
        
        return result
    except ValueError as e:
        logger.error("Validation error requesting review for product %s: %s", product_id, e)
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Request review failed for product_id=%s", product_id)
        raise HTTPException(status_code=500, detail="Failed to request product review")

# --- Contract-Product Integration Endpoints ---

@router.post(
    '/data-products/from-contract',
    response_model=DataProduct,
    response_model_by_alias=False,
    status_code=201,
)
async def create_product_from_contract(
    contract_id: str = Body(..., embed=True),
    product_name: str = Body(..., embed=True),
    version: str = Body(..., embed=True),
    product_type: Optional[str] = Body(None, embed=True),
    output_port_name: Optional[str] = Body(None, embed=True),
    request: Request = None,
    db: DBSessionDep = None,
    audit_manager: AuditManagerDep = None,
    current_user: AuditCurrentUserDep = None,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """
    Create a new Data Product from an existing Data Contract.

    The contract governs one output port of the product. Inherits domain_id,
    owner_team_id, and project_id from the contract. ``product_type`` must be
    an active type key; when omitted, the default type is used.
    """
    try:
        # Create product via manager
        created_product = manager.create_from_contract(
            contract_id=contract_id,
            product_name=product_name,
            product_type=product_type,
            version=version,
            output_port_name=output_port_name,
            user_email=current_user.email if current_user else None,
        )

        # Log audit event
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='CREATE_FROM_CONTRACT',
            success=True,
            details={
                'product_id': created_product.id,
                'contract_id': contract_id,
                'product_name': product_name,
                'product_type': product_type,
            }
        )

        logger.info("Created Data Product %s from contract %s", created_product.id, contract_id)
        return created_product

    except CodedValueError as e:
        # Unknown or inactive product type; the message is safe to show
        logger.warning("Rejected product type for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Validation error creating product from contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid contract data for product creation")
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error creating product from contract %s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to create product from contract")


@router.get('/data-products/by-contract/{contract_id}', response_model=List[DataProduct])
async def get_products_by_contract(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    """
    Get all Data Products that use a specific Data Contract.

    Returns products that have output ports linked to the specified contract,
    only the ones the caller may read (the rule of the product page).
    """
    try:
        products = manager.get_products_by_contract(contract_id)
        products = [
            p for p in products
            if _caller_can_read_product(request, db, current_user, manager, p)
        ]
        logger.info(f"Found {len(products)} products for contract {contract_id}")
        return products
    except Exception as e:
        logger.exception(f"Error getting products for contract {contract_id}")
        raise HTTPException(status_code=500, detail=f"Failed to get products for contract: {str(e)}")


@router.get('/data-products/{product_id}/contracts', response_model=List[str])
async def get_contracts_for_product(
    product_id: str,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    product: Any = Depends(readable_product),
):
    """
    Get all Data Contract IDs associated with a Data Product's output ports.

    Returns a list of contract IDs (may be empty if no contracts are linked).
    A product the caller can't read answers 404, as the product page
    (``readable_product``).
    """
    try:
        contract_ids = manager.get_contracts_for_product(product_id)
        logger.info(f"Found {len(contract_ids)} contracts for product {product_id}")
        return contract_ids
    except ValueError as e:
        logger.error("Product not found %s: %s", product_id, e)
        raise HTTPException(status_code=404, detail="Product not found")
    except Exception as e:
        logger.exception(f"Error getting contracts for product {product_id}")
        raise HTTPException(status_code=500, detail=f"Failed to get contracts for product: {str(e)}")

# --- Dataset Hierarchy Endpoints (Phase 5) ---

@router.get('/data-products/{product_id}/datasets')
async def get_product_datasets(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    product: Any = Depends(readable_product),
):
    """Get all Dataset assets linked to this Data Product via hasDataset relationships.

    The product's read rule first (``readable_product``): a product the caller
    can't read answers 404, as on the product page. Of its datasets, only those
    whose assets the caller may read (#2252, ``asset_access.readable_asset_id_set``).
    """
    from src.routes.assets_routes import get_assets_manager

    success = False
    details = {"product_id": product_id, "action": "get_product_datasets"}
    try:
        datasets = manager.get_product_datasets(product_id, db=db)
        readable = readable_asset_id_set(request, db, current_user, get_assets_manager(request))
        if readable is not None:
            datasets = [d for d in datasets if canonical_asset_id(d.get("dataset_id")) in readable]
        success = True
        details["count"] = len(datasets)
        return datasets
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.exception(f"Error getting datasets for product {product_id}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="GET_PRODUCT_DATASETS",
            success=success,
            details=details,
        )


@router.get('/data-products/{product_id}/assets')
async def get_product_linked_assets(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    skip: int = 0,
    limit: int = 200,
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    product: Any = Depends(readable_product),
):
    """Return the assets linked to this Data Product via entity relationships.

    Issue #347 — gated by ``data-products`` only (NOT ``assets``), so Data
    Consumers can see Linked Assets in the DP detail view even when the
    ``assets`` feature is not granted to them. The caller's access to the
    Data Product itself is the authorization: the read rule of the product
    page (``readable_product``: published, admin, owner or pending reviewer),
    a product the caller can't read answering 404 like a missing one. It
    used the owned-products listing, which answered 403 to a consumer on a
    published product.
    """
    from src.routes.assets_routes import get_assets_manager

    # The product read rule above is the authorization here, not the assets
    # feature — so we ask the data-products manager for the asset linkage and
    # then list via AssetsManager with an explicit restriction.
    dpm = getattr(request.app.state, "data_products_manager", None)
    if dpm is None:
        raise HTTPException(status_code=503, detail="Data Products service unavailable")
    asset_ids = list(dpm.list_linked_asset_ids_for_products(
        db, product_ids=[product_id],
    ))
    return get_assets_manager(request).get_all_assets(
        db=db, skip=skip, limit=limit, restrict_to_ids=asset_ids,
    )


def _readable_hierarchy(hierarchy: Dict[str, Any], readable: set) -> Dict[str, Any]:
    """The product hierarchy cut to the assets in ``readable`` (canonical asset ids).

    A dataset, a table or view, and a column are kept only when its id is readable;
    the contract and the other keys stay. Returns new dicts: ``hierarchy`` is not changed.
    """
    def keep(item: Dict[str, Any], key: str) -> bool:
        return canonical_asset_id(item.get(key)) in readable

    datasets = []
    for ds in hierarchy.get("datasets", []):
        if not keep(ds, "dataset_id"):
            continue
        kept_ds = dict(ds)
        for children_key in ("tables", "views"):
            children = []
            for child in ds.get(children_key) or []:
                if not keep(child, "id"):
                    continue
                kept_child = dict(child)
                kept_child["columns"] = [
                    dict(c) for c in child.get("columns") or [] if keep(c, "id")
                ]
                children.append(kept_child)
            kept_ds[children_key] = children
        datasets.append(kept_ds)
    return {**hierarchy, "datasets": datasets}


@router.get('/data-products/{product_id}/hierarchy')
async def get_product_hierarchy(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    product: Any = Depends(readable_product),
):
    """Get the full DP > Dataset > Table/View > Column hierarchy for a Data Product.

    The product's read rule first (``readable_product``): a product the caller
    can't read answers 404, as on the product page. Then the asset read rule
    (``asset_access.readable_asset_id_set``) applies to the datasets, tables,
    views and columns it returns: with ``assets`` Read/Write all of them,
    otherwise only those the caller may read.
    """
    from src.routes.assets_routes import get_assets_manager

    success = False
    details = {"product_id": product_id, "action": "get_product_hierarchy"}
    try:
        hierarchy = manager.get_product_hierarchy(product_id, db=db)
        readable = readable_asset_id_set(request, db, current_user, get_assets_manager(request))
        if readable is not None:
            hierarchy = _readable_hierarchy(hierarchy, readable)
        success = True
        details["dataset_count"] = len(hierarchy.get("datasets", []))
        return hierarchy
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.exception(f"Error getting hierarchy for product {product_id}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="GET_PRODUCT_HIERARCHY",
            success=success,
            details=details,
        )


@router.get('/data-products/{product_id}/odps/export')
async def export_odps(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
):
    """Export a Data Product as ODPS v1.0.0 YAML, including entity relationship-based datasets."""
    from fastapi.responses import Response
    success = False
    details = {"product_id": product_id, "action": "export_odps"}
    try:
        # The product page's read gate: a product the caller can't read answers
        # the same 404 as a missing one (its body and compliance values included)
        product = manager.get_product(product_id)
        if product is None or not _caller_can_read_product(
            request, db, current_user, manager, product
        ):
            raise HTTPException(status_code=404, detail="Data product not found")
        # The product's compliance template values only for a user who may read them
        compliance_read = await compliance_template_exchange.read_access(
            request, user, auth_manager
        )
        odps = manager.build_odps_export(product_id, db=db, compliance_read=compliance_read)
        yaml_content = yaml.dump(odps, default_flow_style=False, allow_unicode=True, sort_keys=False)

        raw_name = (odps.get("name") or "product").lower().replace(" ", "_")
        safe_filename = f"{raw_name}-odps.yaml"
        success = True
        return Response(
            content=yaml_content,
            media_type="application/x-yaml",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_filename}"',
                "Content-Type": "application/x-yaml; charset=utf-8",
            },
        )
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.exception(f"Failed to export ODPS for product {product_id}")
        raise HTTPException(status_code=500, detail="Failed to export ODPS")
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="EXPORT_ODPS",
            success=success,
            details=details,
        )


@router.post('/data-products/{product_id}/datasets')
async def link_dataset_to_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    body: Dict[str, str] = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Link a Dataset asset to this Data Product via hasDataset relationship.
    
    Body: { "dataset_id": "<uuid>" }
    """
    success = False
    dataset_id = body.get("dataset_id", "")
    details = {"product_id": product_id, "dataset_id": dataset_id, "action": "link_dataset"}
    try:
        if not dataset_id:
            raise HTTPException(status_code=422, detail="dataset_id is required")
        result = manager.link_dataset(product_id, dataset_id, current_user.username, db=db)
        success = True
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception(f"Error linking dataset {dataset_id} to product {product_id}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="LINK_DATASET",
            success=success,
            details=details,
        )


@router.delete('/data-products/{product_id}/datasets/{dataset_id}')
async def unlink_dataset_from_product(
    product_id: str,
    dataset_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Remove the hasDataset relationship between a Data Product and a Dataset."""
    success = False
    details = {"product_id": product_id, "dataset_id": dataset_id, "action": "unlink_dataset"}
    try:
        removed = manager.unlink_dataset(product_id, dataset_id, db=db)
        if not removed:
            raise HTTPException(status_code=404, detail="Relationship not found")
        success = True
        return {"status": "removed"}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error unlinking dataset {dataset_id} from product {product_id}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="UNLINK_DATASET",
            success=success,
            details=details,
        )


# --- Utility Endpoints ---

@router.get('/data-products/statuses', response_model=List[str])
@manager_session_scope(independent=True)
def get_data_product_statuses(
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    try:
        statuses = manager.get_distinct_statuses()
        logger.info(f"Retrieved {len(statuses)} distinct data product statuses")
        return statuses
    except Exception as e:
        error_msg = f"Error retrieving data product statuses: {e!s}"
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

@router.get('/data-products/types', response_model=List[str])
@manager_session_scope(independent=True)
def get_data_product_types(
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    try:
        types = manager.get_distinct_product_types()
        logger.info(f"Retrieved {len(types)} distinct data product types")
        return types
    except Exception as e:
        error_msg = f"Error retrieving data product types: {e!s}"
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

@router.get('/data-products/owners', response_model=List[str])
async def get_data_product_owners(
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    try:
        owners = manager.get_distinct_owners()
        logger.info(f"Retrieved {len(owners)} distinct data product owners")
        return owners
    except Exception as e:
        error_msg = f"Error retrieving data product owners: {e!s}"
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

@router.get('/data-products/published', response_model=List[DataProduct])
async def get_published_products(
    scope: Optional[str] = Query(
        None,
        description="Filter by publication scope: domain, organization, external",
    ),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    """
    Get data products published to the marketplace (publication_scope other than none).

    Optional ``scope`` narrows results to a single publication scope (case-insensitive).
    """
    try:
        published_products = manager.get_published_products(scope=scope)
        logger.info(
            f"Retrieved {len(published_products)} published data products (scope={scope or 'all'})"
        )
        return published_products
    except Exception as e:
        error_msg = f"Error retrieving published data products: {e!s}"
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)


def _subscriber_identities(current_user) -> set:
    """The caller's username and email: a subscription stamped with either,
    trimmed and case-insensitive, is the caller's (#2084). The routes stamp
    the username; the agreement wizard stamps the email."""
    from src.common.product_read_rule import caller_identities

    return caller_identities(
        getattr(current_user, "username", None), getattr(current_user, "email", None)
    )


# NOTE: Static routes must be defined BEFORE dynamic {product_id} routes
@router.get('/data-products/my-subscriptions', response_model=List[DataProduct])
async def get_my_subscriptions(
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    skip: int = 0,
    limit: Optional[int] = None
):
    """Get all data products the current user is subscribed to."""
    if not current_user or not current_user.username:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    return manager.get_user_subscriptions(
        subscriber_email=current_user.username,
        skip=skip,
        limit=limit,
        db=db,
        subscriber_identities=_subscriber_identities(current_user),
    )


@router.post("/data-products/upload", response_model=BatchImportResult, status_code=200)
async def upload_data_products(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    files: List[UploadFile] = File(...),
    create_missing_domains: bool = Form(False),
    adopt_ids: bool = Form(False),
    on_duplicate: str = Form("skip"),
    manager: DataProductsManager = Depends(get_data_products_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
    user: UserInfo = Depends(get_user_details_from_sdk),
):
    """Upload one or more ODPS product files (each single-entity or an array).

    Every file may hold a single product object or a top-level array of them; all
    entities across all files are imported in one operation and reported via a
    truthful `BatchImportResult` summary. Per-entity failures are captured as
    failed items and never abort the batch.

    `create_missing_domains` is the opt-in "Create missing domains" toggle (#851),
    applied per-upload to every entity in the batch (default off).
    """
    safe_filenames = [sanitize_filename(f.filename or "upload.bin", default="upload.bin") for f in files]

    # Tracking for audit
    success = False
    details_for_audit = {
        "params": {"filenames": safe_filenames},
    }

    try:
        if create_missing_domains and not user_has_feature_level(
            auth_manager, current_user, 'data-domains', FeatureAccessLevel.READ_WRITE, request
        ):
            raise HTTPException(
                status_code=403,
                detail="Creating missing domains on import requires 'data-domains' write permission. "
                       "Re-run with the toggle off, or ask an administrator.",
            )
        if on_duplicate not in ("skip", "new"):
            raise HTTPException(
                status_code=400,
                detail=f"on_duplicate must be 'skip' or 'new' (got {on_duplicate!r}).",
            )
        effective_adopt_ids = adopt_ids and user_can_adopt_entity_ids_for(
            auth_manager, current_user, 'data-products'
        )
        details_for_audit["adopt_ids"] = {"requested": adopt_ids, "effective": effective_adopt_ids}
        # Feature-admins may see the existing row's id/name on a skipped duplicate;
        # others get a generic skip so the response isn't an existence oracle.
        reveal_dup_detail = user_has_feature_level(
            auth_manager, current_user, DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.ADMIN, request
        )
        capped = await read_uploads_capped(
            files,
            sanitize=lambda n: sanitize_filename(n or "upload.bin", default="upload.bin"),
        )
        # The product parser handles raw bytes (YAML/JSON decode UTF-8 internally);
        # we only need (filename, bytes), so drop the content_type.
        file_inputs: List[tuple] = [(name, raw) for name, raw, _ in capped]

        compliance_import = await compliance_template_exchange.import_access(
            request, user, auth_manager
        )
        result = manager.create_products_from_files(
            file_inputs, user=current_user.username if current_user else None,
            create_missing_domains=create_missing_domains,
            adopt_ids=effective_adopt_ids,
            on_duplicate=on_duplicate,
            reveal_dup_detail=reveal_dup_detail,
            workflow_user=current_user.email if current_user else None,
            compliance_import=compliance_import,
        )
        details_for_audit["compliance_values_written"] = compliance_import.written

        success = result.created > 0
        details_for_audit["summary"] = {"created": result.created, "skipped": result.skipped, "failed": result.failed}
        if result.created_ids:
            details_for_audit["created_resource_ids"] = result.created_ids
        logger.info(
            "Product upload: %d created, %d skipped, %d failed from %d file(s)",
            result.created, result.skipped, result.failed, len(files),
        )
        return result

    except HTTPException:
        raise
    except Exception as e:
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        # Log the full detail; return a generic message so no SQL/internal text leaks.
        logger.exception("Product upload failed")
        raise HTTPException(status_code=500, detail="Upload failed. See server logs for details.")
    finally:
        # Audit logging
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="UPLOAD_BATCH",
            success=success,
            details=details_for_audit,
        )

_PRODUCT_LIST_ADAPTER = TypeAdapter(List[DataProduct])


_PRODUCT_LIST_SLOTS = None
_PRODUCT_LIST_SLOTS_LOCK = threading.Lock()


def _product_list_slots():
    # lru_cache alone allows simultaneous first misses to create separate gates.
    # Serialize initialization as well as sharing the gate across ASGI loops.
    global _PRODUCT_LIST_SLOTS
    with _PRODUCT_LIST_SLOTS_LOCK:
        if _PRODUCT_LIST_SLOTS is None:
            from src.common.config import get_settings
            settings = get_settings()
            base = max(1, settings.DB_POOL_SIZE)
            overflow = settings.DB_MAX_OVERFLOW
            if settings.DB_POOL_SIZE == 0 or overflow == -1:
                # SQLAlchemy's unlimited pool/overflow still needs bounded CPU work.
                slots = 2 * base
            else:
                total = base + max(0, overflow)
                # Reserve two connections where possible (one for a two-slot pool).
                reserve = min(2, total - 1)
                slots = max(1, min(base + max(0, overflow // 2), total - reserve))
            _PRODUCT_LIST_SLOTS = threading.BoundedSemaphore(slots)
        return _PRODUCT_LIST_SLOTS


async def _product_list_read_slot(request: Request):
    """Wait on the ASGI loop, before auth/DB dependencies consume worker capacity."""
    gate = _product_list_slots()
    acquired = False
    try:
        while not acquired:
            if await request.is_disconnected():
                raise HTTPException(status_code=499, detail="Client disconnected.")
            acquired = gate.acquire(blocking=False)
            if not acquired:
                await asyncio.sleep(0.01)
        yield
    finally:
        if acquired:
            gate.release()


def _product_list_worker(func):
    @wraps(func)
    async def offloaded(*args, **kwargs):
        return await run_request_worker(func, *args, **kwargs)
    return offloaded


@router.get('/data-products', response_model=Any, dependencies=[Depends(_product_list_read_slot, scope="function")])
@_product_list_worker
@manager_session_scope(independent=True)
def get_data_products(
    request: Request,
    project_id: Optional[str] = None,
    domain_id: Optional[str] = None,
    domain_ids: Optional[str] = None,
    include_history: bool = False,
    current_user: CurrentUserDep = None,
    db: DBSessionDep = None,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    # The async wrapper runs this DB path in a request-context worker thread.
    try:
        logger.info(f"Retrieving data products via get_data_products route (project_id: {project_id})...")

        # Cascade-bypass admin check.
        #
        # PR D originally used ``is_user_admin(user_groups, settings)`` here,
        # which only matches workspace-``APP_ADMIN_DEFAULT_GROUPS`` membership.
        # That mis-classifies users whose admin status comes from the Ontos
        # role system (e.g., a customer's "Admin" role assigned to a non-
        # ``admins`` workspace group): they have FeatureAccessLevel.ADMIN on
        # data-products via their role, but get cascade-restricted and see
        # an empty Products page.
        #
        # ``is_user_feature_admin_sync`` consults the same auth manager that
        # ``/api/user/permissions`` uses, so the bypass aligns with the
        # user's effective permissions. The behavior for workspace-``admins``
        # users is unchanged (the helper short-circuits on workspace-admin
        # membership before doing role resolution).
        from src.common.authorization import is_user_feature_admin_sync
        user_groups = current_user.groups if current_user else []
        caller_email = current_user.email if current_user else None
        is_admin = is_user_feature_admin_sync(
            user_email=caller_email,
            user_groups=user_groups,
            feature_id=DATA_PRODUCTS_FEATURE_ID,
            request=request,
            user_username=current_user.username if current_user else None,
        )

        logger.info(f"User {current_user.email if current_user else 'unknown'} is_admin: {is_admin}")

        # Resolve ownership scope for non-admin callers. Admins skip scoping
        # entirely; we still pass the inputs harmlessly so the call site is
        # uniform.
        caller_team_ids: List[str] = []
        caller_project_ids: List[str] = []
        if not is_admin and current_user:
            try:
                from src.controller.teams_manager import teams_manager
                from src.controller.projects_manager import projects_manager

                user_teams = teams_manager.get_teams_for_user(
                    db, caller_email, user_groups
                )
                caller_team_ids = [t.id for t in user_teams if getattr(t, "id", None)]

                from src.common.authorization import is_user_admin
                from src.common.config import get_settings

                user_projects = projects_manager.get_user_projects(
                    db, caller_email, user_groups,
                    is_admin=is_user_admin(user_groups, get_settings(), user_email=caller_email),
                )
                caller_project_ids = [
                    p.id for p in user_projects.projects if getattr(p, "id", None)
                ]
            except Exception:
                # Scope-resolution failure is non-fatal but yields fail-closed
                # behavior downstream (empty list), which is the safe default.
                logger.exception(
                    f"Failed to resolve ownership scope for user {caller_email}; "
                    f"caller will see only their draft-owned products"
                )

        # Membership reads are complete. Return their connection before the
        # manager opens its separate read session; concurrent lists must not
        # hold one connection while waiting for another from the same pool.
        db.close()

        # Any-of domain filter (#520): a product matches when any of its assigned
        # domains (primary or additional) is in the requested set.
        wanted_domains = {d.strip() for d in (domain_ids.split(",") if domain_ids else []) if d.strip()}
        if domain_id:
            wanted_domains.add(domain_id)

        # The domain filter is applied in-process (domain_ids are attached per product
        # by the manager), so the manager must return the full candidate set — it
        # does by default (no limit, #1295).
        list_kwargs = dict(
            project_id=project_id,
            is_admin=is_admin,
            caller_email=caller_email,
            caller_team_ids=caller_team_ids,
            caller_project_ids=caller_project_ids,
            include_history=include_history,
            caller_username=current_user.username if current_user else None,
        )
        products = manager.list_products(**list_kwargs)

        if wanted_domains:
            products = [p for p in products if wanted_domains & set(getattr(p, "domain_ids", None) or [])]
        logger.info(
            f"Retrieved {len(products)} data products "
            f"(include_history={include_history})"
        )
        # Serialize the validated models directly in this worker. Avoid building
        # dictionaries only for FastAPI to walk them again on the event loop.
        return Response(
            content=_PRODUCT_LIST_ADAPTER.dump_json(products, by_alias=False),
            media_type="application/json",
        )
    except Exception as e:
        error_msg = f"Error retrieving data products: {e!s}"
        logger.exception(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

@router.post(
    '/data-products',
    response_model=DataProduct,
    response_model_by_alias=False,
    status_code=201,
)
async def create_data_product(
    request: Request,
    background_tasks: BackgroundTasks,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: Dict[str, Any] = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    success = False
    details_for_audit = {
        "params": {"product_id_in_payload": payload.get('id', 'N/A_PreCreate')},
    }
    created_product_response = None

    try:
        logger.info(f"Received raw payload for creation: {payload}")

        # create_product() always generates a UUID for the ID and preserves
        # any non-UUID original id as a sourceId custom property.
        # Pre-validate with a placeholder UUID so we return 422 early for bad payloads.
        try:
            validation_payload = {**payload, 'id': str(uuid.uuid4())}
            validated_model = DataProduct(**validation_payload)
        except ValidationError as e:
            logger.error(f"Validation failed for payload (ID: {payload.get('id', 'N/A_Validation')}): {e}")
            error_details = e.errors(include_context=False) if hasattr(e, 'errors') else str(e)
            details_for_audit["validation_error"] = error_details
            raise HTTPException(status_code=422, detail=error_details)

        # Validate project access if project_id is provided
        project_id = payload.get('project_id')
        if project_id:
            from src.controller.projects_manager import projects_manager
            from src.common.config import get_settings
            user_groups = current_user.groups or []
            settings = get_settings()
            is_member = projects_manager.is_user_project_member(
                db=db,
                user_identifier=current_user.email,
                user_groups=user_groups,
                project_id=project_id,
                settings=settings
            )
            if not is_member:
                raise HTTPException(
                    status_code=403, 
                    detail="You must be a member of the project to create a product in it"
                )

        # Fires the on_create workflows for the user's email
        created_product_response = manager.create_product(
            payload, db=db, user=current_user.username if current_user else None,
            workflow_user=current_user.email if current_user else None,
        )
        success = True

        if created_product_response and hasattr(created_product_response, 'id'):
            details_for_audit["created_resource_id"] = str(created_product_response.id)

        logger.info(f"Successfully created data product with ID: {created_product_response.id if created_product_response else payload.get('id')}")
        return created_product_response

    except CodedValueError as e:
        # A status that isn't a lifecycle status (src.common.lifecycle_status)
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=400, detail=str(e)) from e
    except HTTPException as http_exc:
        details_for_audit["exception"] = {"type": "HTTPException", "status_code": http_exc.status_code, "detail": http_exc.detail}
        raise
    except Exception as e:
        error_msg = f"Unexpected error creating data product (ID: {payload.get('id', 'N/A_Exception')}): {e!s}"
        logger.exception(error_msg)
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail=error_msg)
    finally:
        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="CREATE",
            success=success,
            details=details_for_audit.copy()
        )

@router.get("/data-products/{product_id}/versions", response_model=List[dict])
async def get_data_product_versions(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    _product: Any = Depends(readable_product),
):
    """Get every visible version of a product's family, newest first.

    Grouped by ``version_family_id`` (PRD #442): one indexed equality
    lookup returns every member, regardless of which clone path produced
    them. Personal drafts owned by other users are hidden.

    A version is listed only when a direct ``GET`` of it would answer (the
    product read gate, #1372). A product in the path the caller can't read
    answers the same 404 as a missing one (``readable_product``, #2003).
    """
    try:
        from src.common.authorization import is_user_admin
        from src.common.config import get_settings
        is_admin = is_user_admin(
            current_user.groups if current_user else [], get_settings(),
            user_email=current_user.email if current_user else None,
        )
        products = manager.get_product_versions(
            db=db,
            product_id=product_id,
            user_email=current_user.email if current_user else None,
            is_admin=is_admin,
            user_username=current_user.username if current_user else None,
        )
        products = [p for p in products if _caller_can_read_product(request, db, current_user, manager, p)]
        if not any(str(p.id) == str(product_id) for p in products):
            raise HTTPException(status_code=404, detail="Data product not found")
        # Hand back a tight shape matching the unified VersionSelector's
        # type — avoids loading every product relationship just to render
        # a dropdown.
        return [
            {
                "id": p.id,
                "name": p.name,
                "version": p.version,
                "status": p.status,
                "versionFamilyId": p.version_family_id,
                "parentProductId": p.parent_product_id,
                "baseName": p.base_name,
                "changeSummary": p.change_summary,
                "draftOwnerId": p.draft_owner_id,
                "publicationScope": getattr(p, "publication_scope", None) or "none",
                "createdAt": p.created_at.isoformat() if p.created_at else None,
                "updatedAt": p.updated_at.isoformat() if p.updated_at else None,
            }
            for p in products
        ]
    except HTTPException:
        raise
    except ValueError as ve:
        logger.error("Validation error fetching product versions for %s: %s", product_id, ve)
        raise HTTPException(status_code=404, detail="Product not found")
    except Exception:
        logger.error("Error fetching product versions for %s", product_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch product versions")


@router.get("/data-products/families/{family_id}/latest", response_model=dict)
async def get_product_family_latest(
    family_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
):
    """Resolve a family-follow-latest reference to a concrete product row.

    Returns the visible "latest" version of the family per the role-aware
    rank in :mod:`src.common.version_visibility`. Subscribers and owners
    of any version in the family see in-flight rows (draft/proposed/...);
    plain consumers see only active/deprecated. See PRD #442.
    """
    from src.common.authorization import is_user_admin
    from src.common.config import get_settings
    from src.common.version_visibility import (
        collapse_by_family,
        is_admin_only_status,
        is_visible_consumer,
    )
    from src.repositories.data_products_repository import (
        data_product_repo,
        subscription_repo,
    )

    from src.common.product_read_rule import owns_draft

    user_email = current_user.username if current_user else None
    # The draft owner and the subscriber are the username or the email (#2082, #2084)
    identities = _subscriber_identities(current_user)
    is_admin = is_user_admin(
        current_user.groups if current_user else [], get_settings(),
        user_email=current_user.email if current_user else None,
    )

    rows = data_product_repo.get_family_versions(
        db, family_id=family_id, user_email=user_email, is_admin=is_admin,
        user_identities=identities,
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Family not found or empty")

    # Elevation sources: admin > owner/draft > subscription. The first
    # match short-circuits the more expensive subscription query. The draft
    # owner is the username or the email (``owns_draft``).
    elevated = is_admin or any(owns_draft(r, identities) for r in rows)
    if not elevated and identities:
        try:
            elevated = bool(subscription_repo.subscribed_product_ids(
                db, product_ids=[r.id for r in rows], subscriber_identities=identities,
            ))
        except Exception:
            logger.exception(
                f"Subscription lookup failed for {user_email} on family {family_id}; "
                "treating as consumer"
            )

    if not is_admin:
        rows = [
            r
            for r in rows
            if elevated
            or (not is_admin_only_status(r) and is_visible_consumer(r))
        ]
    reps = collapse_by_family(
        rows,
        elevated_family_ids={family_id} if elevated else set(),
        is_admin=is_admin,
    )
    if not reps:
        raise HTTPException(status_code=404, detail="No visible version in family")

    p = reps[0]
    return {
        "id": p.id,
        "name": p.name,
        "version": p.version,
        "status": p.status,
        "versionFamilyId": p.version_family_id,
        "parentProductId": p.parent_product_id,
        "changeSummary": p.change_summary,
        "draftOwnerId": p.draft_owner_id,
        "publicationScope": getattr(p, "publication_scope", None) or "none",
        "createdAt": p.created_at.isoformat() if p.created_at else None,
        "updatedAt": p.updated_at.isoformat() if p.updated_at else None,
    }


@router.post(
    "/data-products/{product_id}/versions",
    response_model=DataProduct,
    response_model_by_alias=False,
    status_code=201,
)
async def create_data_product_version(
    product_id: str, # This is the original product ID
    request: Request, 
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    version_request: NewVersionRequest = Body(...), # Ensure Body is used if it was intended
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    success = False
    response_status_code = 500
    details_for_audit = {
        "params": {"original_product_id": product_id, "requested_new_version": version_request.new_version},
    }
    new_product_response = None

    try:
        logger.info(f"Received request to create version '{version_request.new_version}' from product ID: {product_id}")
        # The read gate of the product page, then the clone route's write rule (#2003):
        # a product the caller can't read, or that doesn't exist, is a 404 and nothing
        # is created; a pending reviewer reads an unpublished product only to decide
        # the review, so copying it takes the published or ownership rule (403).
        # In the try, so a refusal is audited as a failed CREATE_VERSION.
        source = readable_product(product_id, request, db, current_user, manager)
        _require_published_or_owner(request, db, current_user, source, 'version')
        # The manager method handles its own DB interactions
        new_product_response = manager.create_new_version(product_id, version_request)
        
        # request.state.audit_created_resource_id is no longer needed here as we capture it below
        
        success = True
        response_status_code = 201
        logger.info(f"Successfully created new version ID: {new_product_response.id} from original product ID: {product_id}")
        return new_product_response

    except ValueError as ve:
        success = False
        # Determine status code based on error message content, or default to 400/404
        response_status_code = 404 if "not found" in str(ve).lower() else 400
        details_for_audit["exception"] = {"type": "ValueError", "status_code": response_status_code, "message": str(ve)}
        logger.error(f"Value error creating version for {product_id}: {ve!s}")
        raise HTTPException(status_code=response_status_code, detail=str(ve))
    except HTTPException as http_exc: # Should come after more specific exceptions if they might raise HTTPExceptions
        success = False
        response_status_code = http_exc.status_code
        details_for_audit["exception"] = {"type": "HTTPException", "status_code": http_exc.status_code, "detail": http_exc.detail}
        raise
    except Exception as e:
        success = False
        response_status_code = 500
        error_msg = f"Unexpected error creating version for data product {product_id}: {e!s}"
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        logger.exception(error_msg)
        raise HTTPException(status_code=response_status_code, detail=error_msg)
    finally:
        if "exception" not in details_for_audit:
             details_for_audit["response_status_code"] = response_status_code
        
        if success and new_product_response and hasattr(new_product_response, 'id'):
            details_for_audit["created_version_id"] = str(new_product_response.id)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="CREATE_VERSION", # Specific action type
            success=success,
            details=details_for_audit,
        )

@router.post('/data-products/compare', response_model=dict)
async def compare_product_versions(
    body: dict = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    """Analyze changes between two product versions and recommend version bump."""
    old_product = body.get('old_product')
    new_product = body.get('new_product')

    if not old_product or not new_product:
        raise HTTPException(status_code=400, detail="Both old_product and new_product are required")

    try:
        # Business logic now in manager
        return manager.compare_products(
            old_product=old_product,
            new_product=new_product
        )
    except ValueError as e:
        logger.error("Validation error comparing products: %s", e)
        raise HTTPException(status_code=400, detail="Invalid product data")
    except Exception as e:
        logger.error("Error comparing products", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to compare products")

@router.put(
    '/data-products/{product_id}', response_model=DataProduct, response_model_by_alias=False
)
async def update_data_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
):
    """
    Update a data product with project membership authorization.

    Validates that users can only update products belonging to projects
    they are members of (if the product has a project_id).
    """
    # Parse and validate JSON body
    """
    Update a data product with project membership authorization.

    Validates that users can only update products belonging to projects
    they are members of (if the product has a project_id).

    publication_scope, published_at and published_by are read-only: they are
    accepted in the body (so a GET body can be sent back as is) but ignored.
    Use POST /data-products/{id}/publish, /set-publication-scope or /unpublish.
    """
    # Parse and validate JSON body
    try:
        body_dict = await request.json()
        logger.info(f"Received raw payload for update (ID: {product_id}): {body_dict}")
        product_update = DataProduct(**body_dict)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")
    except ValidationError as e:
        logger.error(f"Validation failed for PUT request body (ID: {product_id}): {e}")
        raise HTTPException(status_code=422, detail=e.errors(include_context=False))

    # Validate path ID matches body ID
    if product_id != product_update.id:
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="UPDATE",
            success=False,
            details={"error": "ID mismatch", "product_id": product_id}
        )
        raise HTTPException(status_code=400, detail="Product ID in path does not match ID in request body.")

    # Tracking for audit
    success = False
    response_status_code = 500
    details_for_audit = {"params": {"product_id": product_id}}
    updated_product_response = None

    try:
        logger.info(f"Updating data product ID: {product_id}")

        # Delegate to manager (includes auth check)
        user_groups = current_user.groups or []
        # PR I: exclude_unset preserves partial-update semantics. Without it,
        # Pydantic's defaults flood the dict with None for every Optional field,
        # the manager re-instantiates DataProductUpdate(**full_dump) marking all
        # fields as "set", and the repository's
        # `if 'field' in update_data: db_obj.field = ...` pattern clears every
        # unmodified Optional column (delivery_method_id, contract_id, etc).
        # The compliance values an import kept apart: only a values writer replaces
        # them (the API model leaves them out of the dump unless asked)
        values_rw = await compliance_template_exchange.can_write_values(
            request, user, auth_manager
        )
        product_dict = product_update.model_dump(
            exclude_unset=True, context={SHOW_COMPLIANCE_UNMATCHED: values_rw},
        )

        # Resolve caller's team memberships so the manager can run the
        # team-ownership branch of the cascade. Failure here is non-fatal —
        # the manager still has project-membership + draft-owner branches.
        caller_team_ids: List[str] = []
        try:
            from src.controller.teams_manager import teams_manager
            user_teams = teams_manager.get_teams_for_user(
                db, current_user.email, user_groups
            )
            caller_team_ids = [t.id for t in user_teams if getattr(t, "id", None)]
        except Exception:
            logger.exception(
                f"Failed to resolve teams for user {current_user.email} on update; "
                f"continuing without team-ownership branch"
            )

        # Resolve the caller's *feature-level* data-products permission so a
        # data-products Admin (including via an in-app role override) can edit
        # any product, not just ones they own. Mirrors the resolution used by
        # the DP-assets route. Best-effort: on failure we fall back to the
        # ownership cascade (project / team / draft-owner) only.
        is_feature_admin = False
        try:
            auth_manager = getattr(request.app.state, "authorization_manager", None)
            if auth_manager and current_user:
                eff = effective_permissions_for_request(
                    request, current_user.email, user_groups or [], auth_manager,
                    user_username=current_user.username,
                )
                is_feature_admin = auth_manager.has_permission(
                    eff, DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.ADMIN
                )
        except Exception:
            logger.exception(
                "Failed to resolve data-products admin level for product update; "
                "falling back to ownership cascade"
            )

        # The manager refuses a breaking edit of a non-draft product (409 below)
        # unless an admin forces it: an app admin or a data-products Admin, the
        # same admins who may edit any product. Others get a new version.
        from src.common.authorization import is_user_admin
        from src.common.config import get_settings
        user_is_admin = is_feature_admin or is_user_admin(
            current_user.groups, get_settings(), user_email=current_user.email,
        )
        force_update = request.headers.get('X-Force-Update') == 'true' and user_is_admin

        # Fires the on_update workflows (update_product)
        updated_product_response = manager.update_product_with_auth(
            product_id=product_id,
            product_data_dict=product_dict,
            user_email=current_user.email,
            user_groups=user_groups,
            db=db,
            background_tasks=background_tasks,
            caller_team_ids=caller_team_ids,
            is_feature_admin=is_feature_admin,
            force_update=force_update,
            user_is_admin=user_is_admin,
            user_username=current_user.username,
            keep_compliance_unmatched=not values_rw,
        )

        if not updated_product_response:
            response_status_code = 404
            raise HTTPException(status_code=404, detail="Data product not found")

        success = True
        response_status_code = 200

        # Reconcile compliance template values: materialize defaults for fields without rows.
        # Wrapped in try/except so reconcile failure never breaks the product update.
        try:
            compliance_templates_manager.reconcile_entity(
                db,
                entity_type="data_product",
                entity_id=product_id,
                user_email=current_user.email if current_user else None,
            )
        except Exception as e:
            logger.warning(f"Compliance reconcile failed for product {product_id}: {e}")

        logger.info(f"Successfully updated data product with ID: {product_id}")

        # Delivery is now handled in the manager via DeliveryMixin

        return updated_product_response

    except PermissionError as e:
        # Project membership check failed
        success = False
        response_status_code = 403
        details_for_audit["exception"] = {"type": "PermissionError", "message": str(e)}
        logger.warning(f"Permission denied updating product {product_id}: {e}")
        raise HTTPException(status_code=403, detail=str(e))
    except VersioningRequiredError as e:
        success = False
        response_status_code = 409
        details_for_audit["exception"] = {"type": "VersioningRequiredError", "message": str(e)}
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(e),
                "requires_versioning": True,
                "change_analysis": e.change_analysis,
                "user_can_override": e.user_can_override,
                "recommended_action": "clone",
            },
        )
    except ValueError as e:
        # Validation errors from manager
        success = False
        response_status_code = 400
        details_for_audit["exception"] = {"type": "ValueError", "message": str(e)}
        logger.error(f"Validation error updating product {product_id}: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        # Re-raise HTTP exceptions
        raise
    except Exception as e:
        # Unexpected errors
        success = False
        response_status_code = 500
        error_msg = f"Unexpected error updating data product {product_id}: {e!s}"
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        logger.exception(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)
    finally:
        # Audit logging
        details_for_audit["response_status_code"] = response_status_code
        if success and updated_product_response and hasattr(updated_product_response, 'id'):
            details_for_audit["updated_resource_id"] = str(updated_product_response.id)

        background_tasks.add_task(
            audit_manager.log_action_background,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="UPDATE",
            success=success,
            details=details_for_audit.copy()
        )

@router.delete('/data-products/{product_id}', status_code=204) 
async def delete_data_product(
    product_id: str,
    request: Request, 
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.ADMIN))
):
    success = False
    response_status_code = 500 # Default for audit in case of unexpected server error
    details_for_audit = {
        "params": {"product_id": product_id},
        # For delete, body_preview is not applicable from route args
    }

    try:
        logger.info(f"Received request to delete data product ID: {product_id}")
        # Fires the on_delete workflows for the user's email
        deleted = manager.delete_product(
            product_id, user=current_user.username if current_user else None, db=db,
            workflow_user=current_user.email if current_user else None,
            background_tasks=background_tasks,
        )
        if not deleted:
            response_status_code = 404
            exc = HTTPException(status_code=response_status_code, detail="Data product not found")
            details_for_audit["exception"] = {"type": "HTTPException", "status_code": exc.status_code, "detail": exc.detail}
            logger.warning(f"Deletion failed: Data product not found with ID: {product_id}")
            raise exc

        success = True
        response_status_code = 204 # Standard for successful DELETE

        logger.info(f"Successfully deleted data product with ID: {product_id}")
        # No response body for 204, so no updated_product_response or response_preview
        return None

    except HTTPException as http_exc:
        success = False
        response_status_code = http_exc.status_code
        details_for_audit["exception"] = {"type": "HTTPException", "status_code": http_exc.status_code, "detail": http_exc.detail}
        raise
    except Exception as e:
        success = False
        response_status_code = 500
        error_msg = f"Unexpected error deleting data product {product_id}: {e!s}"
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        logger.exception(error_msg)
        raise HTTPException(status_code=response_status_code, detail=error_msg)
    finally:
        if "exception" not in details_for_audit:
             details_for_audit["response_status_code"] = response_status_code
        
        # For delete, we can confirm the ID of the resource that was targeted for deletion.
        details_for_audit["deleted_resource_id_attempted"] = product_id

        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action="DELETE",
            success=success,
            details=details_for_audit,
        )

@router.get('/data-products/{product_id}/my-access')
async def get_my_product_access(
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    # The feature check first: without data-products the answer is 403 whether
    # the id exists or not (no existence probe through the 404 of readable_product)
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    product: Any = Depends(readable_product),
) -> Dict[str, bool]:
    """What the caller may do with a product they can read (#1613).

    ``can_write``: data-products READ_WRITE plus the ownership rule of
    ``PUT /data-products/{id}`` (an app admin, a data-products admin, the draft
    owner, a member of the owning team or of the product's project). A reviewer who reads a
    product under review without owning it gets ``false``. A UI hint only: the
    write routes still check. Fails closed. A product the caller can't read
    answers 404, like the product page.
    """
    can_write = False
    try:
        if user_has_feature_level(
            auth_manager, current_user, DATA_PRODUCTS_FEATURE_ID,
            FeatureAccessLevel.READ_WRITE, request=request,
        ):
            # As update_product_with_auth: configured app admins pass the ownership rule
            from src.common.authorization import is_user_admin
            from src.common.config import get_settings

            can_write = is_user_admin(
                current_user.groups or [], get_settings(), user_email=current_user.email,
            ) or (
                _caller_owns_product_or_denies(request, db, current_user, product)
            )
    except Exception:
        logger.exception(
            "Access check failed for product %s; denying", getattr(product, "id", None),
        )
    return {"can_write": bool(can_write)}


@router.get('/data-products/{product_id}', response_model=Any)
async def get_data_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
) -> Any: # Return Any to allow returning a dict
    try:
        product = manager.get_product(product_id)
        if not product:
            raise HTTPException(status_code=404, detail="Data product not found")

        # Gate direct reads by the same ownership scope the listing uses. The
        # marketplace listing already hides unpublished products, but a direct
        # GET by id must not let a consumer read a draft/proposed product they
        # don't own (ONT-NEG-011). data-products admins see everything; other
        # callers only see products in their accessible set (published
        # products, plus drafts they own / their team or project owns). A miss
        # returns 404 (not 403) so the existence of the draft isn't disclosed.
        if not _caller_can_read_product(request, db, current_user, manager, product):
            raise HTTPException(status_code=404, detail="Data product not found")

        # Compliance values an import couldn't write: only for a values reader
        compliance_read = await compliance_template_exchange.read_access(
            request, user, auth_manager
        )
        return product.model_dump(
            by_alias=False, exclude={'created_at', 'updated_at'}, exclude_none=True,
            exclude_unset=True,
            context={SHOW_COMPLIANCE_UNMATCHED: compliance_read.values},
        )
    except ValueError as e:
        logger.error("Validation error fetching product %s: %s", product_id, e)
        raise HTTPException(status_code=404, detail="Data product not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Unexpected error fetching product {product_id}")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.post("/data-products/genie-space", status_code=202)
async def create_genie_space_from_products(
    request_body: GenieSpaceRequest,
    current_user: CurrentUserDep, # Moved up, no default value
    db: DBSessionDep, # Inject the database session
    manager: DataProductsManager = Depends(get_data_products_manager), # Has default
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)) # Has default
):
    if not request_body.product_ids:
        raise HTTPException(status_code=400, detail="No product IDs provided.")

    try:
        await manager.initiate_genie_space_creation(request_body, current_user, db=db)
        return {"message": "Genie Agent creation process initiated. You will be notified upon completion."}
    except RuntimeError as e:
        logger.error("Runtime error initiating Genie Agent creation", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to initiate Genie Agent creation")
    except Exception as e:
        logger.error(f"Unexpected error initiating Genie Agent creation: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to initiate Genie Agent creation.")

@router.get('/data-products/{product_id}/import-team-members', response_model=list)
async def get_team_members_for_import(
    product_id: str,
    team_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Get team members formatted for import into product ODPS team array.
    
    Route handler: parses parameters, audits request, delegates to manager, returns response.
    All business logic is in the manager.
    """
    success = False
    members = []
    try:
        # Delegate business logic to manager
        members = manager.get_team_members_for_import(
            product_id=product_id,
            team_id=team_id,
            current_user=current_user.username if current_user else None
        )
        
        success = True
        return members
        
    except ValueError as e:
        logger.error("Validation error fetching team members for product %s: %s", product_id, e)
        raise HTTPException(status_code=404, detail="Product or team not found")
    except Exception as e:
        logger.error("Error fetching team members for import for product %s", product_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch team members for import")
    finally:
        # Audit the action
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='GET_TEAM_MEMBERS_FOR_IMPORT',
            success=success,
            details={"product_id": product_id, "team_id": team_id, "member_count": len(members)}
        )

# ==================== Subscription Endpoints ====================

@router.post('/data-products/{product_id}/subscribe', response_model=SubscriptionResponse)
async def subscribe_to_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    subscription_data: Optional[SubscriptionCreate] = Body(default=None),
    manager: DataProductsManager = Depends(get_data_products_manager)
):
    """Subscribe the current user to a data product.
    
    Users can subscribe to active or certified products to receive notifications
    about status changes, compliance violations, and new versions.
    """
    success = False
    try:
        if not current_user or not current_user.username:
            raise HTTPException(status_code=401, detail="Authentication required")
        
        reason = subscription_data.reason if subscription_data else None
        on_behalf_of = subscription_data.on_behalf_of if subscription_data else None
        # Trigger firing for on_subscribe lives inside manager.subscribe()
        # (Option A refactor) so the wizard auto-subscribe path also fires
        # it. The route handler just calls the manager and returns.
        result = manager.subscribe(
            product_id=product_id,
            subscriber_email=current_user.username,
            reason=reason,
            on_behalf_of=on_behalf_of,
            db=db,
            subscriber_identities=_subscriber_identities(current_user),
        )

        success = True
        return result

    except ValueError as e:
        logger.error("Validation error subscribing to product %s: %s", product_id, e)
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Error subscribing to product %s: %s", product_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to subscribe to product")
    finally:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='SUBSCRIBE',
            success=success,
            details={"product_id": product_id}
        )


@router.delete('/data-products/{product_id}/subscribe', response_model=SubscriptionResponse)
async def unsubscribe_from_product(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager)
):
    """Unsubscribe the current user from a data product."""
    success = False
    try:
        if not current_user or not current_user.username:
            raise HTTPException(status_code=401, detail="Authentication required")
        
        result = manager.unsubscribe(
            product_id=product_id,
            subscriber_email=current_user.username,
            db=db,
            subscriber_identities=_subscriber_identities(current_user),
        )

        # (unsubscribe fires the on_unsubscribe workflows)
        success = True

        return result

    except Exception as e:
        logger.error("Error unsubscribing from product %s: %s", product_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to unsubscribe from product")
    finally:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='UNSUBSCRIBE',
            success=success,
            details={"product_id": product_id}
        )


@router.get('/data-products/{product_id}/subscription', response_model=SubscriptionResponse)
async def get_subscription_status(
    product_id: str,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager)
):
    """Check if the current user is subscribed to a data product."""
    if not current_user or not current_user.username:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    return manager.get_subscription_status(
        product_id=product_id,
        subscriber_email=current_user.username,
        db=db,
        subscriber_identities=_subscriber_identities(current_user),
    )


@router.get('/data-products/{product_id}/subscribers', response_model=SubscribersListResponse)
async def get_product_subscribers(
    product_id: str,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    skip: int = 0,
    limit: Optional[int] = None,
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
    _product: Any = Depends(readable_product),
):
    """Get all subscribers for a data product.
    
    Only product owners and administrators can view the full subscriber list.
    A product the caller can't read answers 404, as the product page
    (``readable_product``).
    """
    return manager.get_subscribers(
        product_id=product_id,
        skip=skip,
        limit=limit,
        db=db
    )


@router.get('/data-products/{product_id}/subscriber-count')
async def get_subscriber_count(
    product_id: str,
    db: DBSessionDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _product: Any = Depends(readable_product),
):
    """Get the number of subscribers for a data product.

    A product the caller can't read answers 404, as the product page
    (``readable_product``).
    """
    count = manager.get_subscriber_count(product_id=product_id, db=db)
    return {"product_id": product_id, "subscriber_count": count}


# ==================== Versioned Editing Endpoints ====================

@router.post(
    '/data-products/{product_id}/clone-for-editing',
    response_model=DataProduct,
    response_model_by_alias=False,
)
async def clone_product_for_editing(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Clone a product to create a personal draft for editing.
    
    Creates a copy of the product as a personal draft visible only to the owner.
    Use this when editing a product that is active or above status. A product the
    caller can't read, or that doesn't exist, answers 404 and nothing is cloned (#2003).
    A pending reviewer reads an unpublished product only to decide the review
    (``_caller_can_read_product``), so cloning it takes the published or ownership
    rule: a reviewer who is neither gets 403. A refusal is audited as a failed
    CLONE_FOR_EDITING.
    """
    try:
        # In the handler, not a dependency, so a refusal reaches the audit
        source = readable_product(product_id, request, db, current_user, manager)
        _require_published_or_owner(request, db, current_user, source, 'clone')
    except HTTPException as refused:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='CLONE_FOR_EDITING',
            success=False,
            details={'product_id': product_id, 'response_status_code': refused.status_code},
        )
        raise
    try:
        new_product = manager.clone_product_for_editing(
            db=db,
            product_id=product_id,
            current_user=current_user.username
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='CLONE_FOR_EDITING',
            success=True,
            details={'product_id': product_id, 'new_product_id': new_product.id}
        )
        return new_product
        
    except ValueError as e:
        logger.error(f"Error cloning product {product_id} for editing: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error cloning product {product_id} for editing: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to clone product for editing")


@router.get('/data-products/{product_id}/diff-from-parent', response_model=DiffFromParentResponse)
async def get_diff_from_parent(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    _product: Any = Depends(readable_product),
):
    """Compare a draft product to its parent and suggest a version bump.
    
    Returns diff analysis with suggested semantic version bump. A product the caller
    can't read, or that doesn't exist, answers 404 (#2003); so does one whose parent
    the caller can't read, as the diff shows the parent's content.
    """
    try:
        parent_id = getattr(_product, 'parent_product_id', None)
        parent = manager.get_product(parent_id) if parent_id else None
        if parent is not None and not _caller_can_read_product(
                request, db, current_user, manager, parent):
            raise HTTPException(status_code=404, detail="Data product not found")
        diff_data = manager.get_diff_from_parent(db=db, product_id=product_id)
        return diff_data
        
    except HTTPException:
        raise
    except ValueError as e:
        logger.error(f"Error getting diff for product {product_id}: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting diff for product {product_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get diff from parent")


@router.post('/data-products/{product_id}/commit', response_model=CommitDraftResponse)
async def commit_personal_draft(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: CommitDraftRequest = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Commit a personal draft as a new team-visible version.
    
    Promotes the personal draft from tier 1 (only owner) to tier 2 (team/project).
    The product is NOT published to the marketplace - that's a separate action.
    """
    try:
        committed_product = manager.commit_personal_draft(
            db=db,
            draft_id=product_id,
            new_version=payload.new_version,
            change_summary=payload.change_summary,
            current_user=current_user.username,
            caller_email=current_user.email,
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='COMMIT_DRAFT',
            success=True,
            details={'product_id': product_id, 'new_version': payload.new_version}
        )
        return CommitDraftResponse(
            id=committed_product.id,
            name=committed_product.name,
            version=committed_product.version,
            status=committed_product.status,
            draft_owner_id=committed_product.draft_owner_id
        )
        
    except ValueError as e:
        logger.error(f"Error committing draft {product_id}: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except PermissionError as e:
        logger.error(f"Permission error committing draft {product_id}: {e}")
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        logger.error(f"Error committing draft {product_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to commit draft")


@router.delete('/data-products/{product_id}/discard')
async def discard_personal_draft(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Discard (delete) a personal draft.
    
    Only the owner of the draft can discard it.
    """
    try:
        manager.discard_personal_draft(
            db=db,
            draft_id=product_id,
            current_user=current_user.username,
            caller_email=current_user.email,
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='DISCARD_DRAFT',
            success=True,
            details={'product_id': product_id}
        )
        return {"message": "Draft discarded successfully"}
        
    except ValueError as e:
        logger.error(f"Error discarding draft {product_id}: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        logger.error(f"Permission error discarding draft {product_id}: {e}")
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        logger.error(f"Error discarding draft {product_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to discard draft")


# ==================== Status Change Endpoints ====================

@router.post('/data-products/{product_id}/change-status')
async def change_product_status(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: ChangeStatusPayload = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Directly change product status (for admin/owner).
    
    Use this for direct status changes without approval workflow.
    """
    try:
        updated_product = manager.transition_status(
            product_id=product_id,
            new_status=payload.new_status,
            current_user=current_user.username,
            deprecation=payload.deprecation_details(),
        )
        
        audit_action, audit_details = product_status_audit(
            product_id, payload.new_status, payload.deprecation_details(),
            updated_product.status_category,
        )
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action=audit_action,
            success=True,
            details=audit_details,
        )
        return {"message": f"Status changed to {payload.new_status}", "product": updated_product}
        
    except ComplianceIncompleteError as e:
        # Re-activating a published product: refused like a publish (409, coded)
        logger.info("Refused status change for product %s: %s", product_id, e)
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        logger.error(f"Error changing status for product {product_id}: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error changing status for product {product_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to change status")


@router.post('/data-products/{product_id}/request-status-change')
async def request_status_change(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: RequestStatusChangePayload = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_ONLY))
):
    """Request a status change for a product (requires approval).
    
    Creates a request that admins can approve/deny.
    """
    try:
        result = manager.request_status_change(
            db=db,
            notifications_manager=notifications,
            product_id=product_id,
            target_status=payload.target_status,
            justification=payload.justification,
            requester_email=current_user.email or current_user.username,
            current_user=current_user.username,
            sunset_date=payload.sunset_date,
            replacement_id=payload.replacement_id,
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action='REQUEST_STATUS_CHANGE',
            success=True,
            details={'product_id': product_id, 'target_status': payload.target_status}
        )
        return result
        
    except CodedValueError as e:
        # The app's own refusal (e.g. a replacement that doesn't exist): its
        # code, never the 404 of a missing product
        logger.info("Refused status change request for product %s: %s", product_id, e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error(f"Request status change validation error for product {product_id}: {e}")
        error_status = 404 if "not found" in str(e).lower() else 400
        raise HTTPException(status_code=error_status, detail=str(e))
    except Exception as e:
        logger.error(f"Request status change failed for product {product_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to request status change")


@router.post('/data-products/{product_id}/handle-status-change')
async def handle_status_change_response(
    product_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: HandleStatusChangePayload = Body(...),
    manager: DataProductsManager = Depends(get_data_products_manager),
    _: bool = Depends(PermissionChecker(DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.READ_WRITE))
):
    """Handle a status change request decision (approve/deny/clarify).

    Only admins/owners can approve or deny status change requests. Deprecating
    a certified product this way needs Admin on data products (certified guard).
    """
    from src.controller.certified_deprecation_guard import (
        NO_PENDING_REQUEST,
        NOT_ADMIN,
        SELF_APPROVAL,
        TARGET_MISMATCH,
        approved_status_change,
        handle_decision_refusal,
        pending_request,
        record_decision,
    )
    by_admin = await has_feature_permission(
        DATA_PRODUCTS_FEATURE_ID, FeatureAccessLevel.ADMIN, current_user, request,
    )
    try:
        refusal = handle_decision_refusal(
            db, 'data_product', product_id, payload.target_status, by_admin,
            current_user.email, current_user.username,
        )
        status_request = pending_request(db, 'data_product', product_id)
    except Exception as e:
        logger.exception(
            "Failed to read pending status change request for product %s",
            product_id,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to read pending status change request",
        ) from e
    from src.db_models.data_products import DataProductDb

    product = db.get(DataProductDb, product_id)
    is_certified_deprecation_approval = (
        payload.decision.lower() == 'approve'
        and payload.target_status.lower() == 'deprecated'
        and product is not None
        and product.certification_level is not None
    )
    # Certified deprecation approvals keep the guard's established coded 400
    # refusals. Other direct decisions fail here before manager side effects.
    if refusal and not is_certified_deprecation_approval:
        refusal_responses = {
            NOT_ADMIN: (403, "Admin permission required"),
            NO_PENDING_REQUEST: (409, "No pending status change request"),
            TARGET_MISMATCH: (409, "Target status does not match the pending request"),
            SELF_APPROVAL: (403, "Requesters cannot decide their own status change request"),
        }
        status_code, detail = refusal_responses.get(
            refusal, (403, "Status change decision refused"),
        )
        raise HTTPException(status_code=status_code, detail=detail)

    requester = str((status_request or {}).get('requester_email') or '').strip()
    payload_requester = str(payload.requester_email or '').strip()
    if requester and payload_requester and requester.lower() != payload_requester.lower():
        logger.warning(
            "Ignoring requester mismatch for product status change %s; using stored requester",
            product_id,
        )
    request_id = (status_request or {}).get('request_id')
    try:
        with approved_status_change('data_product', product_id, refusal):
            result = manager.handle_status_change_response(
                db=db,
                notifications_manager=notifications,
                product_id=product_id,
                approver_email=current_user.username,
                decision=payload.decision,
                target_status=payload.target_status,
                message=payload.message,
                current_user=current_user.username,
            )
        # The decision ends the request it was about
        record_decision(
            db, 'data_product', product_id, request_id, payload.decision, current_user.username,
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS_FEATURE_ID,
            action=f'STATUS_CHANGE_{payload.decision.upper()}',
            success=True,
            details={'product_id': product_id, 'decision': payload.decision, 'target_status': payload.target_status}
        )
        return result
        
    except ComplianceIncompleteError as e:
        # An approved re-activation of a published product: refused like a publish (409, coded)
        logger.info("Refused status change decision for product %s: %s", product_id, e)
        raise HTTPException(status_code=409, detail=str(e)) from e
    except CodedValueError as e:
        # The app's own refusal (e.g. the requested replacement is gone): its
        # code, never the 404 of a missing product
        logger.info("Refused status change decision for product %s: %s", product_id, e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error(f"Handle status change validation error for product {product_id}: {e}")
        error_status = 404 if "not found" in str(e).lower() else 400
        raise HTTPException(status_code=error_status, detail=str(e))
    except Exception as e:
        logger.error(f"Handle status change failed for product {product_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to handle status change")


def register_routes(app):
    app.include_router(router)
    logger.info("Data product routes registered")
