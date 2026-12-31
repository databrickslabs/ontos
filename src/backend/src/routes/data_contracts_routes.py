import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, List, Set, Any
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, Depends, Request, Body, Query, BackgroundTasks
from fastapi.responses import JSONResponse

from src.controller.data_contracts_manager import (
    DataContractsManager,
    DeployRequestAlreadyDecidedError,
    DeployRequestOwnRequestError,
    ContractNotFoundError,
    InvalidVersionFormatError,
    OVERRIDE_SELF_APPROVAL,
)
from src.common.dependencies import (
    DBSessionDep,
    AuditManagerDep,
    CurrentUserDep,
    AuditCurrentUserDep,
    NotificationsManagerDep,
)
from src.repositories.data_contracts_repository import data_contract_repo
from src.db_models.data_contracts import (
    DataContractDb,
    DataContractCommentDb,
    DataContractTagDb,
    DataContractRoleDb,
    SchemaObjectDb,
    SchemaPropertyDb,
    DataContractTeamDb,
    DataContractSupportDb,
    DataContractCustomPropertyDb,
    DataContractSlaPropertyDb,
    DataQualityCheckDb,
    DataContractServerDb,
    DataContractServerPropertyDb,
    DataContractAuthoritativeDefinitionDb,
    SchemaObjectAuthoritativeDefinitionDb,
    SchemaObjectCustomPropertyDb,
    DataContractPricingDb,
    DataContractRolePropertyDb,
    DataProfilingRunDb,
    SuggestedQualityCheckDb,
    SchemaObjectRelationshipDb,
    SchemaPropertyRelationshipDb,
    DataContractTeamMetadataDb,
)
from src.models.data_contracts_api import (
    DataContractCreate,
    DataContractUpdate,
    DataContractRead,
    DataContractSummary,
    DataContractCommentCreate,
    DataContractCommentRead,
)
from src.common.api_errors import CodedValueError, InvalidStatusTransitionError, PersonalDraftNotInDraftError
from src.common.odcs_validation import validate_odcs_contract, ODCSValidationError
from src.controller import contract_compliance_exchange
from src.controller.compliance_templates_manager import (
    ComplianceIncompleteError, compliance_templates_manager,
)
from src.common.authorization import PermissionChecker, ApprovalChecker, user_has_feature_level, user_can_adopt_entity_ids_for
from src.common.authorization import has_feature_permission, can_waive_separation_of_duties
from src.common.manager_dependencies import get_auth_manager
from src.controller.authorization_manager import AuthorizationManager
from src.common.api_errors import CodedValueError
from src.common.features import FeatureAccessLevel
from src.common.lifecycle_status import check_status_unchanged
from src.controller.lifecycle_fields import contract_status_audit, LifecycleFieldError
from src.common.file_security import sanitize_filename, sanitize_filename_for_header
from src.models.import_results import BatchImportResult, ImportItemResult
from src.models.data_products import DeprecationPayload
from src.common.upload_limits import read_uploads_capped
from src.models.notifications import NotificationType, Notification
from src.models.data_asset_reviews import AssetType, ReviewedAssetStatus
from src.common.deployment_dependencies import get_deployment_policy_manager
from src.controller.deployment_policy_manager import DeploymentPolicyManager
from pydantic import BaseModel, Field
import uuid
import yaml

# Configure logging
from src.common.logging import get_logger
logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Data Contracts"])

def get_data_contracts_manager(request: Request) -> DataContractsManager:
    """Retrieves the DataContractsManager singleton from app.state."""
    manager = getattr(request.app.state, 'data_contracts_manager', None)
    if manager is None:
        logger.critical("DataContractsManager instance not found in app.state!")
        raise HTTPException(status_code=500, detail="Data Contracts service is not available.")
    if not isinstance(manager, DataContractsManager):
        logger.critical(f"Object found at app.state.data_contracts_manager is not a DataContractsManager instance (Type: {type(manager)})!")
        raise HTTPException(status_code=500, detail="Data Contracts service configuration error.")
    return manager

def get_jobs_manager(request: Request):
    """Retrieves the JobsManager instance from app.state."""
    return getattr(request.app.state, 'jobs_manager', None)


COMPLIANCE_VALUES_FEATURE_ID = "compliance-template-values"


async def _may_read_compliance_values(request: Request, current_user) -> bool:
    """Whether the caller may read compliance template values (read-only on the values feature)."""
    return bool(current_user) and await has_feature_permission(
        COMPLIANCE_VALUES_FEATURE_ID, FeatureAccessLevel.READ_ONLY, current_user, request
    )


async def _compliance_import(
    request: Request, current_user
) -> "contract_compliance_exchange.ComplianceImport":
    """The importer's rights over compliance template values: read/write on the values feature."""
    can_write = bool(current_user) and await has_feature_permission(
        COMPLIANCE_VALUES_FEATURE_ID, FeatureAccessLevel.READ_WRITE, current_user, request
    )
    return contract_compliance_exchange.ComplianceImport(
        user_email=(current_user.email or current_user.username) if current_user else None,
        can_write_values=can_write,
    )



async def contract_read_scope(
    request: Request, db: DBSessionDep, current_user: CurrentUserDep
) -> dict:
    """The caller's inputs to the contract read rule (PRD #442).

    Admin comes from the role-aware check, not just workspace-group membership:
    a user whose admin rights come from an Ontos role sees every contract, as
    in the data-products listing. The owning teams are resolved for everyone
    else so the manager can tell whether the caller is elevated for a family.
    """
    from src.common.authorization import is_user_feature_admin

    user_groups = current_user.groups if current_user else []
    caller_email = current_user.email if current_user else None
    is_admin = await is_user_feature_admin(
        user_email=caller_email,
        user_groups=user_groups,
        feature_id='data-contracts',
        request=request,
        user_username=current_user.username if current_user else None,
    )
    caller_team_ids: Set[str] = set()
    if not is_admin and current_user:
        try:
            from src.controller.teams_manager import teams_manager
            user_teams = teams_manager.get_teams_for_user(db, caller_email, user_groups)
            caller_team_ids = {t.id for t in user_teams if getattr(t, "id", None)}
        except Exception:
            # Best-effort: a failed team lookup downgrades the caller to
            # consumer visibility, which is the safe fail-closed default.
            logger.exception(
                "Failed to resolve teams for %s; falling back to consumer visibility",
                caller_email,
            )
    return {
        "is_admin": is_admin,
        "caller_email": caller_email,
        "caller_team_ids": caller_team_ids,
        # With the email, matched against ``created_by`` (the creator rule)
        "caller_username": getattr(current_user, "username", None) if current_user else None,
    }


async def readable_contract(
    contract_id: str,
    db: DBSessionDep,
    scope: dict = Depends(contract_read_scope),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
) -> DataContractDb:
    """The path's contract, when the caller may read it (the same rule as the list).

    A contract the caller can't read answers the same 404 as a missing one.
    """
    contract = data_contract_repo.get(db, id=contract_id)
    if contract is None or not manager.can_read_contract(db, contract, **scope):
        raise HTTPException(status_code=404, detail="Contract not found")
    return contract

 

@router.get('/data-contracts', response_model=list[DataContractSummary])
async def get_contracts(
    request: Request,
    db: DBSessionDep,
    domain_id: Optional[str] = None,
    domain_ids: Optional[str] = None,
    project_id: Optional[str] = None,
    status: Optional[str] = None,
    include_history: bool = False,
    current_user: CurrentUserDep = None,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY))
):
    """Get all data contracts with basic ODCS structure and optional project filtering.

    ``include_history`` (PRD #442): when False (default) the response contains
    one row per ``version_family_id`` — the newest visible version of each
    family, plus a ``versionCount`` field. When True, every visible version
    is returned (used by the "Show all versions" toggle in the UI).

    ``status`` optionally narrows the result to a single lifecycle status
    (e.g. ``draft``, ``proposed``, ``active``). The filter is applied *after*
    the role-aware visibility filter, so it can only narrow the set a caller
    is already permitted to see.
    """
    try:
        # Role-aware admin and the caller's owning teams: the same read scope
        # as the single-contract routes (see ``contract_read_scope``).
        scope = await contract_read_scope(request, db, current_user)

        logger.info(
            "User %s fetching contracts (project_id: %s, domain_id: %s, is_admin: %s, "
            "include_history: %s)",
            current_user.email if current_user else 'unknown',
            project_id, domain_id, scope['is_admin'], include_history,
        )

        domain_ids_list = [d.strip() for d in domain_ids.split(",") if d.strip()] if domain_ids else None
        result = manager.list_contracts_from_db(
            db,
            domain_id=domain_id,
            domain_ids=domain_ids_list,
            project_id=project_id,
            status=status,
            include_history=include_history,
            **scope,
        )
        return result
    except Exception as e:
        error_msg = f"Error retrieving data contracts: {e!s}"
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

@router.get('/data-contracts/count')
async def get_contracts_count(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY))
):
    """Get total count of data contracts without loading any relationships."""
    count = db.query(DataContractDb).count()
    return {"count": count}


@router.get('/data-contracts/my-drafts', response_model=List[dict])
async def get_my_personal_drafts(
    request: Request,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY))
):
    """Get all personal drafts owned by the current user.

    Registered before ``GET /data-contracts/{contract_id}``: FastAPI matches
    routes in registration order, and that route would take ``my-drafts`` as
    a contract id and answer 404 (#2065).
    """
    try:
        from src.models.data_contracts_api import DataContractRead
        
        drafts = data_contract_repo.get_user_personal_drafts(
            db=db,
            current_user=current_user.username if current_user else None,
            skip=skip,
            limit=limit,
            caller_email=current_user.email if current_user else None,
        )
        
        return [DataContractRead.model_validate(d, from_attributes=True).model_dump() for d in drafts]
        
    except Exception as e:
        logger.error("Error fetching personal drafts", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch personal drafts")


@router.get('/data-contracts/{contract_id}', response_model=DataContractRead)
async def get_contract(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get a specific data contract with full ODCS structure"""
    contract = data_contract_repo.get_with_all(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    return manager._build_contract_api_model(
        db, contract,
        show_compliance_entries=await _may_read_compliance_values(request, current_user),
    )


# --- Lifecycle Transition Endpoints (minimal) ---

def _decide_waiting_review_workflows(
    db, contract_id: str, approved: bool, user_email: Optional[str],
) -> int:
    """Pass a review decided on the contract page on to its review workflows.

    A review request starts the contract's ``on_request_review`` workflows,
    which pause at an approval step. Approving or rejecting the contract on
    its page decides the same review, so those executions are resumed with
    that decision (their remaining steps, e.g. telling the requester, run)
    and their approval notifications are marked handled. Otherwise they stay
    paused and keep asking for an approval that was already given (#963).

    Returns the number of executions resumed. A failure is logged and does
    not undo the status change.
    """
    from src.common.workflow_executor import WorkflowExecutor
    from src.db_models.process_workflows import WorkflowExecutionDb, WorkflowStepDb
    from src.models.process_workflows import TriggerType
    from src.routes.workflows_routes import _mark_step_notifications_handled

    # The text filters (quoted values, so another id that contains this one
    # doesn't match) and the join on the current approval step narrow the
    # candidates in SQL; the JSON checks below are the exact ones.
    paused = db.query(WorkflowExecutionDb).join(
        WorkflowStepDb,
        (WorkflowStepDb.workflow_id == WorkflowExecutionDb.workflow_id)
        & (WorkflowStepDb.step_id == WorkflowExecutionDb.current_step_id),
    ).filter(
        WorkflowExecutionDb.status == 'paused',
        WorkflowStepDb.step_type == 'approval',
        WorkflowExecutionDb.trigger_context.contains(json.dumps(contract_id)),
        WorkflowExecutionDb.trigger_context.contains(
            json.dumps(TriggerType.ON_REQUEST_REVIEW.value)
        ),
    ).all()
    waiting = []
    for execution in paused:
        try:
            context = json.loads(execution.trigger_context or '{}')
        except ValueError:
            continue
        if (
            context.get('entity_type') == 'data_contract'
            and context.get('entity_id') == contract_id
            and context.get('trigger_type') == TriggerType.ON_REQUEST_REVIEW.value
        ):
            waiting.append((execution.id, execution.current_step_id))

    resumed = 0
    decision = 'approved' if approved else 'rejected'
    for execution_id, step_id in waiting:
        try:
            WorkflowExecutor(db).resume_workflow(
                execution_id=execution_id,
                step_result=approved,
                # `decided_on` is the stable code; the message is the English
                # fallback shown where no translation exists.
                result_data={
                    'decision': decision,
                    'decided_on': 'contract_page',
                    'message': f'Review {decision} on the contract page',
                    'reason': f'Review {decision} on the contract page',
                },
                user_email=user_email,
            )
            _mark_step_notifications_handled(db, execution_id, step_id, approved, user_email)
            db.commit()
            resumed += 1
        except Exception:
            # The status change is already committed; only this resume is undone.
            db.rollback()
            logger.exception(
                "Could not resume review workflow execution %s of contract %s",
                execution_id, contract_id,
            )
    return resumed


class InvalidReviewDecisionError(CodedValueError):
    """A contract approved or rejected while its status no longer allows it.

    The message is the one these routes always answered with; the code and the
    statuses let the UI say it in the user's language.
    """

    code = 'invalid_status_transition'

    def __init__(self, from_status: Optional[str], to_status: str):
        super().__init__(
            f"Invalid transition from {from_status} to {to_status.upper()}",
            fromStatus=(from_status or '').lower(),
            toStatus=to_status,
        )


@router.post('/data-contracts/{contract_id}/approve')
async def approve_contract(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(ApprovalChecker('CONTRACTS')),
):
    """Approve a contract (PROPOSED/UNDER_REVIEW → APPROVED)."""
    try:
        # Check valid source status
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise HTTPException(status_code=404, detail="Contract not found")
        from_status = (contract.status or '').lower()
        # A review decision: from a review-category stage, to the stage the
        # named action resolves in the contract's lifecycle (409 when none)
        from src.controller.lifecycle_service import lifecycle_service
        if not lifecycle_service.awaits_review_decision(db, 'data_contract', contract):
            raise InvalidReviewDecisionError(contract.status, 'approved')
        try:
            target_status = lifecycle_service.resolve_action(
                db, 'data_contract', contract, 'approve'
            )
        except InvalidStatusTransitionError:
            raise InvalidReviewDecisionError(contract.status, 'approved')
        
        # Business logic now in manager
        updated = manager.transition_status(
            db=db,
            contract_id=contract_id,
            new_status=target_status,
            current_user=current_user.username if current_user else None
        )
        _decide_waiting_review_workflows(
            db, contract_id, True, current_user.email if current_user else None,
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='APPROVE',
            success=True,
            details={'contract_id': contract_id, 'from': from_status, 'to': updated.status}
        )
        return {'status': updated.status}
    except HTTPException:
        raise
    except ValueError as e:
        # Invalid lifecycle transition (or missing contract) is a client error,
        # not a server fault — surface it as 409 instead of an opaque 500.
        logger.warning("Approve contract rejected for contract_id=%s: %s", contract_id, e)
        raise HTTPException(status_code=409, detail=str(e))
    except Exception:
        logger.exception("Approve contract failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to approve contract")


@router.post('/data-contracts/{contract_id}/reject')
async def reject_contract(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(ApprovalChecker('CONTRACTS')),
):
    """Reject a contract (PROPOSED/UNDER_REVIEW → DRAFT for revisions)."""
    try:
        # Check valid source status
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise HTTPException(status_code=404, detail="Contract not found")
        from_status = (contract.status or '').lower()
        # A review decision: from a review-category stage, to the stage the
        # named action resolves in the contract's lifecycle (409 when none)
        from src.controller.lifecycle_service import lifecycle_service
        if not lifecycle_service.awaits_review_decision(db, 'data_contract', contract):
            raise InvalidReviewDecisionError(contract.status, 'draft')
        try:
            target_status = lifecycle_service.resolve_action(
                db, 'data_contract', contract, 'reject'
            )
        except InvalidStatusTransitionError:
            raise InvalidReviewDecisionError(contract.status, 'draft')
        
        # Business logic now in manager (ODCS: rejected contracts return to draft)
        updated = manager.transition_status(
            db=db,
            contract_id=contract_id,
            new_status=target_status,
            current_user=current_user.username if current_user else None
        )
        _decide_waiting_review_workflows(
            db, contract_id, False, current_user.email if current_user else None,
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='REJECT',
            success=True,
            details={'contract_id': contract_id, 'from': from_status, 'to': updated.status}
        )
        return {'status': updated.status}
    except HTTPException:
        raise
    except ValueError as e:
        logger.warning("Reject contract rejected for contract_id=%s: %s", contract_id, e)
        raise HTTPException(status_code=409, detail=str(e))
    except Exception:
        logger.exception("Reject contract failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to reject contract")


class ChangeStatusPayload(DeprecationPayload):
    """Target status; the deprecation fields are used when it is ``deprecated``."""
    new_status: str


@router.post('/data-contracts/{contract_id}/change-status')
async def change_contract_status(
    contract_id: str,
    payload: ChangeStatusPayload,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """
    Change contract status. Validates transition is allowed per ODCS lifecycle.
    
    Valid transitions: the contract's lifecycle stage group (``lifecycle_service``).
    Certification is a separate field (``/certify``), not a status.
    """
    try:
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise HTTPException(status_code=404, detail="Contract not found")
        from_status = (contract.status or 'draft').lower()
        new_status = payload.new_status.lower()
        
        # Use manager's transition_status which validates the transition
        updated = manager.transition_status(
            db=db,
            contract_id=contract_id,
            new_status=new_status,
            current_user=current_user.username if current_user else None,
            deprecation=payload.deprecation_details(),
        )
        
        # Audit
        audit_action, audit_details = contract_status_audit(
            updated, contract_id, from_status, new_status
        )
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action=audit_action,
            success=True,
            details=audit_details,
        )
        return {'status': updated.status, 'from': from_status, 'to': updated.status}
    except ComplianceIncompleteError as e:
        # Re-activating a published contract: refused like a publish (409, coded)
        logger.info("Refused status change for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Change status failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to change contract status")


# --- Request Endpoints (for review, publish, deploy) ---

class RequestReviewPayload(BaseModel):
    message: Optional[str] = None

class RequestPublishPayload(BaseModel):
    justification: Optional[str] = None
    scope: str = "organization"

class RequestDeployPayload(BaseModel):
    catalog: Optional[str] = None
    database_schema: Optional[str] = Field(None, alias="schema")
    message: Optional[str] = None
    
    class Config:
        populate_by_name = True


class RequestStatusChangePayload(BaseModel):
    target_status: str
    justification: str
    current_status: Optional[str] = None
    # Requested deprecation: sunset date (YYYY-MM-DD, UTC) and replacement contract
    sunset_date: Optional[str] = None
    replacement_id: Optional[str] = None


class HandleStatusChangePayload(BaseModel):
    decision: str  # 'approve' | 'deny' | 'clarify'
    target_status: str
    requester_email: str
    message: Optional[str] = None


@router.post('/data-contracts/{contract_id}/request-review')
async def request_steward_review(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: RequestReviewPayload = Body(default=RequestReviewPayload()),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Request a data steward review for a contract."""
    try:
        # Business logic now in manager
        result = manager.request_steward_review(
            db=db,
            notifications_manager=notifications,
            contract_id=contract_id,
            requester_email=current_user.email,
            message=payload.message,
            current_user=current_user.username if current_user else None
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='REQUEST_REVIEW',
            success=True,
            details={'contract_id': contract_id, 'status': result.get('status')}
        )
        
        return result
        
    except ValueError as e:
        logger.error("Request review validation error for contract_id=%s: %s", contract_id, e)
        if "not found" in str(e).lower():
            raise HTTPException(status_code=404, detail="Contract not found")
        # Surface the validation reason (e.g. "schema required before review")
        # so the UI can explain why the request was blocked.
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Request review failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to request review")


@router.post('/data-contracts/{contract_id}/request-publish')
async def request_publish_to_marketplace(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: RequestPublishPayload = Body(default=RequestPublishPayload()),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Request to publish an APPROVED contract to the marketplace."""
    try:
        # Business logic now in manager
        result = manager.request_publish(
            db=db,
            notifications_manager=notifications,
            contract_id=contract_id,
            requester_email=current_user.email,
            justification=payload.justification,
            current_user=current_user.username if current_user else None,
            requested_scope=payload.scope,
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='REQUEST_PUBLISH',
            success=True,
            details={'contract_id': contract_id}
        )
        
        return result
        
    except ValueError as e:
        logger.error("Request publish validation error for contract_id=%s: %s", contract_id, e)
        error_status = 404 if "not found" in str(e).lower() else 409
        raise HTTPException(status_code=error_status, detail="Invalid publish request")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Request publish failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to request publish")


@router.post('/data-contracts/{contract_id}/request-deploy')
async def request_deploy_to_catalog(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    deployment_manager: DeploymentPolicyManager = Depends(get_deployment_policy_manager),
    payload: RequestDeployPayload = Body(default=RequestDeployPayload()),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Request approval to deploy a contract to Unity Catalog."""
    try:
        # Business logic now in manager
        result = manager.request_deploy(
            db=db,
            notifications_manager=notifications,
            deployment_manager=deployment_manager,
            current_user_obj=current_user,
            contract_id=contract_id,
            requester_email=current_user.email,
            catalog=payload.catalog,
            database_schema=payload.database_schema,
            message=payload.message,
            current_user=current_user.username if current_user else None
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='REQUEST_DEPLOY',
            success=True,
            details={'contract_id': contract_id, 'catalog': payload.catalog, 'schema': payload.database_schema}
        )
        
        return result
        
    except ValueError as e:
        logger.error("Request deploy validation error for contract_id=%s: %s", contract_id, e)
        error_status = 404 if "not found" in str(e).lower() else (403 if "denied" in str(e).lower() or "permission" in str(e).lower() else 409)
        raise HTTPException(status_code=error_status, detail="Invalid deploy request")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Request deploy failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to request deploy")


@router.post('/data-contracts/{contract_id}/request-status-change')
async def request_status_change(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: RequestStatusChangePayload = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
):
    """Request approval to change the status of a contract."""
    try:
        result = manager.request_status_change(
            db=db,
            notifications_manager=notifications,
            contract_id=contract_id,
            target_status=payload.target_status,
            justification=payload.justification,
            requester_email=current_user.email if current_user else None,
            current_user=current_user.username if current_user else None,
            sunset_date=payload.sunset_date,
            replacement_id=payload.replacement_id,
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='REQUEST_STATUS_CHANGE',
            success=True,
            details={
                'contract_id': contract_id,
                'target_status': payload.target_status,
                'current_status': payload.current_status
            }
        )
        
        return result
        
    except CodedValueError as e:
        # The app's own refusal (e.g. a replacement that doesn't exist): its
        # code, never the 404 of a missing contract
        logger.info("Refused status change request for contract_id=%s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Request status change validation error for contract_id=%s: %s", contract_id, e)
        error_status = 404 if "not found" in str(e).lower() else (403 if "denied" in str(e).lower() or "permission" in str(e).lower() else 409)
        raise HTTPException(status_code=error_status, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Request status change failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to request status change")


# --- Handle Request Endpoints (for approvers to respond) ---

class HandleReviewPayload(BaseModel):
    decision: str  # 'approve', 'reject', 'clarify'
    message: Optional[str] = None

class HandlePublishPayload(BaseModel):
    decision: str  # 'approve', 'deny'
    message: Optional[str] = None

class HandleDeployPayload(BaseModel):
    decision: str  # 'approve', 'deny'
    message: Optional[str] = None
    execute_deployment: bool = Field(
        False,
        description=(
            "Ignored. Approving a deployment request records the decision and doesn't "
            "deploy anything; when true, the response has a 'deployment_not_available' "
            "warning."
        ),
    )


@router.post('/data-contracts/{contract_id}/handle-review')
async def handle_steward_review_response(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: HandleReviewPayload = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-asset-reviews', FeatureAccessLevel.READ_WRITE)),
):
    """Handle a steward's review decision (approve/reject/clarify)."""
    try:
        # Business logic now in manager
        result = manager.handle_review_response(
            db=db,
            notifications_manager=notifications,
            contract_id=contract_id,
            reviewer_email=current_user.email,
            decision=payload.decision,
            message=payload.message,
            current_user=current_user.username if current_user else None
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action=f'REVIEW_{payload.decision.upper()}',
            success=True,
            details={'contract_id': contract_id, 'decision': payload.decision}
        )
        
        return result
        
    except ValueError as e:
        logger.error("Handle review validation error for contract_id=%s: %s", contract_id, e)
        if isinstance(e, CodedValueError):
            # e.g. a before_status_change gate refused the decision: send its
            # code and parameters so the UI can explain it
            raise HTTPException(status_code=409, detail=str(e))
        error_status = 404 if "not found" in str(e).lower() else (400 if "must be" in str(e).lower() else 409)
        raise HTTPException(status_code=error_status, detail="Invalid review response")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Handle review failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to handle review")


@router.post('/data-contracts/{contract_id}/handle-publish')
async def handle_publish_request_response(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: HandlePublishPayload = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(ApprovalChecker('CONTRACTS')),
):
    """Handle a publish request decision (approve/deny)."""
    try:
        # Business logic now in manager
        result = manager.handle_publish_response(
            db=db,
            notifications_manager=notifications,
            contract_id=contract_id,
            approver_email=current_user.email,
            decision=payload.decision,
            message=payload.message,
            current_user=current_user.username if current_user else None
        )
        
        # Get contract for audit / response
        contract = data_contract_repo.get(db, id=contract_id)
        publication_scope = contract.publication_scope if contract else None

        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action=f'PUBLISH_{payload.decision.upper()}',
            success=True,
            details={
                'contract_id': contract_id,
                'decision': payload.decision,
                'publication_scope': publication_scope,
            }
        )

        result["publication_scope"] = publication_scope
        return result
        
    except ComplianceIncompleteError as e:
        # An approval of a publish with mandatory compliance fields unset (409, coded)
        logger.info("Refused publish approval for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        logger.error("Handle publish validation error for contract_id=%s: %s", contract_id, e)
        from src.common.workflow_triggers import PublishBlockedError, PublishGateEvaluationError
        if isinstance(e, (PublishBlockedError, PublishGateEvaluationError)):
            # A before_publish gate refused it (#996): say why
            raise HTTPException(status_code=409, detail=str(e)) from e
        error_status = 404 if "not found" in str(e).lower() else (400 if "must be" in str(e).lower() else 409)
        raise HTTPException(status_code=error_status, detail="Invalid publish response")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Handle publish failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to handle publish")


@router.post('/data-contracts/{contract_id}/request-certify')
async def request_contract_certification(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Request certification for a data contract (workflow trigger)."""
    try:
        certification_level = body.get("certification_level")
        if certification_level is None or not isinstance(certification_level, int):
            raise HTTPException(
                status_code=400,
                detail="certification_level is required and must be an integer",
            )
        message = body.get("message")
        contract_db = data_contract_repo.get(db, id=contract_id)
        if not contract_db:
            raise HTTPException(status_code=404, detail="Contract not found")

        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType

        get_trigger_registry(db).on_request_certify(
            EntityType.DATA_CONTRACT,
            contract_id,
            entity_name=contract_db.name,
            entity_data={
                "requested_certification_level": certification_level,
                "message": message,
                "requester": current_user.username if current_user else None,
            },
            user_email=current_user.username if current_user else None,
            blocking=True,
        )

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='REQUEST_CERTIFY',
            success=True,
            details={'contract_id': contract_id, 'certification_level': certification_level},
        )

        return JSONResponse(
            status_code=202,
            content={"status": "requested", "message": "Certification request submitted"},
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Request certify failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to request certification")


@router.post('/data-contracts/{contract_id}/handle-certify')
async def handle_contract_certification(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(ApprovalChecker('CONTRACTS')),
):
    """Approve or deny a data contract certification request."""
    try:
        approved = body.get("approved")
        if not isinstance(approved, bool):
            raise HTTPException(status_code=400, detail="approved must be a boolean")

        if not approved:
            audit_manager.log_action(
                db=db,
                username=current_user.username if current_user else 'anonymous',
                ip_address=request.client.host if request.client else None,
                feature='data-contracts',
                action='CERTIFY_DENIED',
                success=True,
                details={'contract_id': contract_id},
            )
            return {"status": "denied"}

        certification_level = body.get("certification_level")
        if certification_level is not None and not isinstance(certification_level, int):
            raise HTTPException(status_code=400, detail="certification_level must be an integer")
        if certification_level is None:
            raise HTTPException(
                status_code=400,
                detail="certification_level is required when approving",
            )
        notes = body.get("notes")

        contract_db = data_contract_repo.get(db, id=contract_id)
        if not contract_db:
            raise HTTPException(status_code=404, detail="Contract not found")

        now = datetime.now(timezone.utc)
        contract_db.certification_level = certification_level
        contract_db.certified_at = now
        contract_db.certified_by = current_user.email if current_user else None
        contract_db.certification_notes = notes
        db.add(contract_db)
        db.commit()
        db.refresh(contract_db)

        # As the direct certify route: entities downstream inherit the level
        from src.controller.certification_propagator import propagate_certification
        propagate_certification(db, "DataContract", contract_id)
        db.commit()

        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_certify",
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            entity_name=contract_db.name,
            entity_data={
                "certification_level": certification_level,
                "certification_notes": notes,
                "certified_by": contract_db.certified_by,
            },
            user_email=current_user.email if current_user else None,
        )

        manager._update_search_index(contract_db, db)

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='CERTIFY_APPROVED',
            success=True,
            details={
                'contract_id': contract_id,
                'certification_level': certification_level,
            },
        )

        return {
            "status": "approved",
            "certification_level": certification_level,
            "message": "Contract certified",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Handle certify failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to handle certification")


@router.post('/data-contracts/{contract_id}/certify')
async def certify_contract_direct(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(ApprovalChecker('CONTRACTS')),
):
    """Certify a data contract at a specific level (direct). Contract must be active."""
    certification_level = body.get("certification_level")
    if certification_level is None:
        raise HTTPException(status_code=422, detail="certification_level is required")

    try:
        contract_db = data_contract_repo.get(db, id=contract_id)
        if not contract_db:
            raise HTTPException(status_code=404, detail="Contract not found")

        from src.controller.lifecycle_service import lifecycle_service
        if lifecycle_service.category_of(db, 'data_contract', contract_db) != 'active':
            raise HTTPException(
                status_code=409,
                detail=f"Contract must be active to certify. Current status: {contract_db.status}",
            )

        from src.repositories.certification_levels_repository import certification_levels_repo

        level = certification_levels_repo.get_by_order(db, certification_level)
        if not level:
            raise HTTPException(status_code=404, detail=f"Certification level {certification_level} not found")

        now = datetime.now(timezone.utc)
        contract_db.certification_level = certification_level
        contract_db.certified_at = now
        contract_db.certified_by = current_user.username if current_user else None
        contract_db.certification_notes = body.get("notes")
        db.add(contract_db)
        db.commit()
        db.refresh(contract_db)

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="CERTIFY",
            success=True,
            details={"contract_id": contract_id, "certification_level": certification_level},
        )

        from src.controller.certification_propagator import propagate_certification

        propagate_certification(db, "DataContract", contract_id)
        db.commit()

        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_certify",
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            entity_name=contract_db.name,
            entity_data={"certification_level": contract_db.certification_level},
            user_email=current_user.username if current_user else None,
        )

        manager._update_search_index(contract_db, db)

        return {
            "certification_level": contract_db.certification_level,
            "certified_at": str(contract_db.certified_at) if contract_db.certified_at else None,
            "certified_by": contract_db.certified_by,
            "certification_notes": contract_db.certification_notes,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Certify contract failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to certify contract")


@router.post('/data-contracts/{contract_id}/decertify')
async def decertify_contract(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(ApprovalChecker('CONTRACTS')),
):
    """Remove certification from a data contract."""
    try:
        contract_db = data_contract_repo.get(db, id=contract_id)
        if not contract_db:
            raise HTTPException(status_code=404, detail="Contract not found")

        old_level = contract_db.certification_level
        contract_db.certification_level = None
        contract_db.certified_at = None
        contract_db.certified_by = None
        contract_db.certification_expires_at = None
        contract_db.certification_notes = None
        db.add(contract_db)
        db.commit()

        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_decertify",
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            entity_name=contract_db.name,
            user_email=current_user.username,
        )

        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action='DECERTIFY',
            success=True,
            details={'contract_id': contract_id, 'previous_level': old_level},
        )

        manager._update_search_index(contract_db, db)

        return {'certification_level': None}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Decertify contract failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to decertify contract")


@router.post('/data-contracts/{contract_id}/set-publication-scope')
async def set_contract_publication_scope(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker("data-contracts", FeatureAccessLevel.READ_WRITE)),
):
    """Set publication scope. Contract must be active or approved to publish.

    Fires on_publish when the contract gets published and on_unpublish when it
    is unpublished.
    """
    scope = body.get("scope", "none")
    valid_scopes = ["none", "domain", "organization", "external"]
    if scope not in valid_scopes:
        raise HTTPException(status_code=422, detail=f"Invalid scope. Must be one of: {valid_scopes}")

    try:
        if not data_contract_repo.get(db, id=contract_id):
            raise HTTPException(status_code=404, detail="Contract not found")

        try:
            contract_db = manager.set_publication_scope(
                db, contract_id, scope, current_user.username if current_user else None
            )
        except ValueError as e:
            # A coded refusal (mandatory compliance fields unset) keeps its code
            raise HTTPException(status_code=409, detail=str(e)) from e

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="SET_PUBLICATION_SCOPE",
            success=True,
            details={"contract_id": contract_id, "scope": scope},
        )

        manager._update_search_index(contract_db, db)

        return {
            "publication_scope": contract_db.publication_scope,
            "published_at": str(contract_db.published_at) if contract_db.published_at else None,
            "published_by": contract_db.published_by,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Set publication scope failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to set publication scope")


def _deploy_request_already_decided() -> HTTPException:
    return HTTPException(
        status_code=409,
        # code: translated by the UI (data-contracts:deployRequest.errors.*)
        detail={
            'code': DeployRequestAlreadyDecidedError.code,
            'message': "This deployment request has already been decided.",
        },
    )


def _deploy_request_own_request() -> HTTPException:
    return HTTPException(
        status_code=403,
        # code: translated by the UI (data-contracts:deployRequest.errors.*)
        detail={
            'code': DeployRequestOwnRequestError.code,
            'message': "You can't decide your own deployment request.",
        },
    )


@router.post('/data-contracts/{contract_id}/handle-deploy')
async def handle_deploy_request_response(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: HandleDeployPayload = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Record a deployment request decision (approve/deny).

    Only an approver of the contract's deployment request (a recipient of its
    notification, e.g. the Admin role) decides it, once; others get 403, a
    second decision 409. Its requester may not, unless they are a workspace
    admin or a direct Ontos admin (``can_waive_separation_of_duties``): the
    audit entry and the change log then record ``override: true``. The manager re-checks both
    under a row lock (two decisions at the same time, or a request re-requested in between),
    and the audit entry follows its result. A request an
    ``on_request_deploy`` workflow handles has no such notification: its
    approval step decides it (``POST /api/workflows/handle-approval``), so it
    is refused here for everyone. Nothing is deployed. ``execute_deployment`` is accepted and
    ignored with a warning in the response.
    """
    access = manager.deploy_request_access(db, notifications, contract_id, current_user)
    if access == 'decided':
        raise _deploy_request_already_decided()
    if access != 'pending':
        raise HTTPException(
            status_code=403,
            # code: translated by the UI (data-contracts:deployRequest.errors.*)
            detail={
                'code': 'deploy_request_not_an_approver',
                'message': "Only the approvers of this deployment request can decide it.",
            },
        )
    may_waive = can_waive_separation_of_duties(request, current_user)
    if manager.is_own_deploy_request(db, contract_id, current_user) and not may_waive:
        raise _deploy_request_own_request()
    try:
        result = manager.handle_deploy_response(
            db=db,
            notifications_manager=notifications,
            contract_id=contract_id,
            approver_email=current_user.email,
            decision=payload.decision,
            execute_deployment=payload.execute_deployment,
            message=payload.message,
            current_user=current_user.username if current_user else None,
            approver=current_user,
            may_waive_self_approval=may_waive,
        )
        # Own request or not, as read under the manager's row lock
        self_approval = result.pop('self_approval_override', False)
        
        # Audit
        details = {
            'contract_id': contract_id, 'decision': payload.decision, 'deployed': False,
            'execute_deployment_ignored': payload.execute_deployment,
        }
        if self_approval:
            # An admin decided their own request: separation of duties waived
            details.update({'override': True, 'overridden': [OVERRIDE_SELF_APPROVAL]})
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action=f'DEPLOY_{payload.decision.upper()}',
            success=True,
            details=details,
        )
        
        return result
        
    except DeployRequestAlreadyDecidedError:
        # Another decision took it between the check above and the row lock
        raise _deploy_request_already_decided()
    except DeployRequestOwnRequestError:
        # Re-requested by this user between the check above and the row lock
        raise _deploy_request_own_request()
    except ValueError as e:
        logger.error("Handle deploy validation error for contract_id=%s: %s", contract_id, e)
        error_status = 404 if "not found" in str(e).lower() else (400 if "must be" in str(e).lower() else 409)
        raise HTTPException(status_code=error_status, detail="Invalid deploy response")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Handle deploy failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to handle deploy")


@router.post('/data-contracts/{contract_id}/handle-status-change')
async def handle_status_change_response(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    notifications: NotificationsManagerDep,
    payload: HandleStatusChangePayload = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Handle a status change request decision (approve/deny/clarify).

    Deprecating a certified contract this way needs Admin on data contracts
    (certified guard).
    """
    from src.controller.certified_deprecation_guard import (
        approved_status_change, handle_decision_refusal, pending_request_id, record_decision,
    )
    by_admin = await has_feature_permission(
        'data-contracts', FeatureAccessLevel.ADMIN, current_user, request,
    )
    # Counts for the certified guard only as an admin's approval of a pending
    # request made by someone else
    refusal = handle_decision_refusal(
        db, 'data_contract', contract_id, payload.target_status, by_admin,
        current_user.email if current_user else None,
        current_user.username if current_user else None,
    )
    request_id = pending_request_id(db, 'data_contract', contract_id)
    try:
        with approved_status_change('data_contract', contract_id, refusal):
            result = manager.handle_status_change_response(
                db=db,
                notifications_manager=notifications,
                contract_id=contract_id,
                approver_email=current_user.email if current_user else None,
                decision=payload.decision,
                target_status=payload.target_status,
                requester_email=payload.requester_email,
                message=payload.message,
                current_user=current_user.username if current_user else None
            )
        # The decision ends the request it was about
        record_decision(
            db, 'data_contract', contract_id, request_id, payload.decision,
            current_user.username if current_user else None,
        )
        
        # Audit
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action=f'STATUS_CHANGE_{payload.decision.upper()}',
            success=True,
            details={
                'contract_id': contract_id,
                'decision': payload.decision,
                'target_status': payload.target_status
            }
        )
        
        return result
        
    except ComplianceIncompleteError as e:
        # An approved re-activation of a published contract: refused like a publish (409, coded)
        logger.info("Refused status change decision for contract_id=%s: %s", contract_id, e)
        raise HTTPException(status_code=409, detail=str(e)) from e
    except LifecycleFieldError as e:
        # The requested deprecation no longer holds (e.g. its replacement is
        # gone): 400 with the code, never the 404 of a missing contract
        logger.info("Refused status change decision for contract_id=%s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Handle status change validation error for contract_id=%s: %s", contract_id, e)
        error_status = 404 if "not found" in str(e).lower() else (400 if "must be" in str(e).lower() else 409)
        from src.controller.certified_deprecation_guard import guard_refusal_status
        error_status = guard_refusal_status(e, error_status)
        raise HTTPException(status_code=error_status, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Handle status change failed for contract_id=%s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to handle status change")


@router.post('/data-contracts', response_model=DataContractRead)
async def create_contract(
    request: Request,
    db: DBSessionDep,
    background_tasks: BackgroundTasks,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    contract_data: DataContractCreate = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Create a new data contract with normalized ODCS structure"""
    success = False
    details_for_audit = {
        "params": {"contract_name": contract_data.name if contract_data.name else "N/A"},
    }
    created_contract_id = None

    try:
        # Validate project access if project_id is provided
        if contract_data.project_id:
            from src.controller.projects_manager import projects_manager
            from src.common.config import get_settings
            user_groups = current_user.groups or []
            settings = get_settings()
            is_member = projects_manager.is_user_project_member(
                db=db,
                user_identifier=current_user.email,
                user_groups=user_groups,
                project_id=contract_data.project_id,
                settings=settings
            )
            if not is_member:
                raise HTTPException(
                    status_code=403, 
                    detail="You must be a member of the project to create a contract in it"
                )
        
        # Business logic now in manager (delivery handled via DeliveryMixin)
        created = manager.create_contract_with_relations(
            db=db,
            contract_data=contract_data,
            current_user=current_user.username if current_user else None,
            background_tasks=background_tasks,
        )
        
        success = True
        created_contract_id = created.id

        # Fire on_create workflow trigger (shared with the assistant tools)
        manager.fire_create_trigger(db, created, current_user.email if current_user else None)

        # Load with relationships for response
        created_with_relations = data_contract_repo.get_with_all(db, id=created.id)
        return manager._build_contract_api_model(db, created_with_relations)

    except CodedValueError as e:
        # A status that isn't a lifecycle status (src.common.lifecycle_status)
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Validation error creating contract: %s", e)
        details_for_audit["exception"] = {"type": "ValueError", "message": str(e)}
        raise HTTPException(status_code=400, detail="Invalid contract data")
    except HTTPException as http_exc:
        details_for_audit["exception"] = {"type": "HTTPException", "status_code": http_exc.status_code, "detail": http_exc.detail}
        raise
    except Exception as e:
        logger.exception("Failed to create contract")
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail="Failed to create contract")
    finally:
        if created_contract_id:
            details_for_audit["created_resource_id"] = created_contract_id
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="CREATE",
            success=success,
            details=details_for_audit
        )

@router.put('/data-contracts/{contract_id}', response_model=DataContractRead)
async def update_contract(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    background_tasks: BackgroundTasks,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    contract_data: DataContractUpdate = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a data contract"""
    logger.info(f"[DEBUG UPDATE] Received update for contract {contract_id}")
    logger.info(f"[DEBUG UPDATE] contract_data.owner_team_id = {contract_data.owner_team_id}")
    logger.info(f"[DEBUG UPDATE] contract_data dict = {contract_data.model_dump(exclude_unset=True)}")
    success = False
    details_for_audit = {
        "params": {"contract_id": contract_id},
    }

    try:
        # Check project membership if contract belongs to a project
        db_obj = data_contract_repo.get(db, id=contract_id)
        if not db_obj:
            raise HTTPException(status_code=404, detail="Contract not found")

        # Before the before_update workflows run: a status change goes through
        # change-status (the manager checks it again for the other callers).
        check_status_unchanged(db_obj.status, contract_data.status)
            
        if db_obj.project_id:
            from src.controller.projects_manager import projects_manager
            from src.common.config import get_settings
            user_groups = current_user.groups or []
            settings = get_settings()
            is_member = projects_manager.is_user_project_member(
                db=db,
                user_identifier=current_user.email,
                user_groups=user_groups,
                project_id=db_obj.project_id,
                settings=settings
            )
            if not is_member:
                raise HTTPException(
                    status_code=403, 
                    detail="You must be a member of the project to edit this contract"
                )

        # Check if versioning is required for non-draft contracts
        # A contract that isn't edited in place (past draft and the review awaiting
        # its decision) is versioned
        from src.controller.lifecycle_service import lifecycle_service
        if db_obj.status and \
                not lifecycle_service.editable_in_place(db, 'data_contract', db_obj):
            # Check if caller explicitly forced the update
            force_update = request.headers.get('X-Force-Update') == 'true'
            
            if not force_update:
                # Analyze the impact of proposed changes
                proposed_changes_dict = contract_data.model_dump(by_alias=True, exclude_unset=True)
                impact_analysis = manager.analyze_update_impact(
                    contract_id=contract_id,
                    proposed_changes=proposed_changes_dict,
                    db=db
                )
                
                # Check if user is admin
                from src.common.authorization import is_user_admin
                from src.common.config import get_settings
                settings = get_settings()
                user_is_admin = is_user_admin(current_user.groups, settings, user_email=current_user.email)
                
                if impact_analysis['requires_versioning']:
                    # If breaking changes and not admin, force new version
                    if not user_is_admin:
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "message": "Breaking changes detected - new version required",
                                "requires_versioning": True,
                                "change_analysis": impact_analysis['change_analysis'],
                                "user_can_override": False,
                                "recommended_action": "clone"
                            }
                        )
                    else:
                        # Admin can override - log warning but allow update
                        logger.warning(
                            f"Admin {current_user.username if current_user else 'unknown'} is updating contract "
                            f"{contract_id} with breaking changes: {impact_analysis['change_analysis'].get('summary', 'N/A')}"
                        )
                        # Continue with update - admin override in effect

        # Run before_update workflow validation (shared with the assistant tools)
        pre_passed, pre_executions = manager.run_update_gates(
            db, db_obj, contract_data.model_dump(exclude_unset=True),
            current_user.email if current_user else None,
        )
        if not pre_passed:
            from src.common.workflow_triggers import UpdateBlockedError
            blocked = UpdateBlockedError(
                pre_executions,
                workflows=[{'workflow_name': exe.workflow_name, 'status': exe.status.value} for exe in pre_executions],
            )
            raise HTTPException(status_code=400, detail=str(blocked)) from blocked

        # Business logic now in manager (delivery handled via DeliveryMixin)
        updated = manager.update_contract_with_relations(
            db=db,
            contract_id=contract_id,
            contract_data=contract_data,
            current_user=current_user.username if current_user else None,
            background_tasks=background_tasks,
            # The gates' tag steps write their changes with the update
            gate_executions=pre_executions,
            # Only a custom properties edit needs it (keep_unmatched)
            may_read_compliance_values=(
                'customProperties' in contract_data.model_fields_set
                and await _may_read_compliance_values(request, current_user)
            ),
        )

        success = True

        # Compliance template values (#2157): materialize defaults for fields without rows, as
        # a product update does. A failure is logged and never breaks the update.
        compliance_templates_manager.reconcile_entity(
            db, entity_type="data_contract", entity_id=contract_id,
            user_email=current_user.email if current_user else None,
        )

        # Fire on_update workflow trigger (shared with the assistant tools)
        manager.fire_update_trigger(
            db, contract_id, updated, contract_data.model_dump(exclude_unset=True),
            current_user.email if current_user else None,
        )

        # Load with relationships for full response
        updated_with_relations = data_contract_repo.get_with_all(db, id=contract_id)
        return manager._build_contract_api_model(
            db, updated_with_relations,
            show_compliance_entries=await _may_read_compliance_values(request, current_user),
        )

    except CodedValueError as e:
        # A status change sent with the update (src.common.lifecycle_status)
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Validation error updating contract %s: %s", contract_id, e)
        details_for_audit["exception"] = {"type": "ValueError", "message": str(e)}
        raise HTTPException(status_code=400, detail="Invalid contract data")
    except HTTPException as http_exc:
        details_for_audit["exception"] = {"type": "HTTPException", "status_code": http_exc.status_code, "detail": http_exc.detail}
        raise
    except Exception as e:
        error_msg = f"Error updating data contract {contract_id}: {e!s}"
        logger.error(error_msg)
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail=error_msg)
    finally:
        if success:
            details_for_audit["updated_resource_id"] = contract_id
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="UPDATE",
            success=success,
            details=details_for_audit
        )

@router.delete('/data-contracts/{contract_id}', status_code=204)
async def delete_contract(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    background_tasks: BackgroundTasks,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a data contract"""
    success = False
    response_status_code = 500
    details_for_audit = {
        "params": {"contract_id": contract_id}
    }
    try:
        # Use manager method which handles deletion and change logging
        manager.delete_contract_from_db(
            db=db,
            contract_id=contract_id,
            current_user=current_user.username if current_user else None,
            background_tasks=background_tasks,
        )
        
        db.commit()
        success = True
        response_status_code = 204

        # Fire on_delete workflow trigger (shared with the assistant tools)
        manager.fire_delete_trigger(db, contract_id, current_user.email if current_user else None)

        return None
    except ValueError as e:
        response_status_code = 404
        exc = HTTPException(status_code=response_status_code, detail=str(e))
        details_for_audit["exception"] = {"type": "HTTPException", "status_code": exc.status_code, "detail": exc.detail}
        raise exc
    except HTTPException:
        raise
    except Exception as e:
        success = False
        response_status_code = 500
        error_msg = f"Error deleting data contract {contract_id}: {e!s}"
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)
    finally:
        if "exception" not in details_for_audit:
            details_for_audit["response_status_code"] = response_status_code
        details_for_audit["deleted_resource_id_attempted"] = contract_id
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="DELETE",
            success=success,
            details=details_for_audit,
        )

def _owner_restorer(request, audit_manager, auth_manager, current_user):
    """Business owners an Ontos export wrote (ontosOwners) are assigned on import
    only with the permission and the audit of POST /api/business-owners."""
    from src.utils.contract_owners import OwnerRestorer

    def audit(details):
        audit_manager.log_action(
            db=None, username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="business-owners", action="ASSIGN_OWNER", success=True, details=details,
        )

    allowed = user_has_feature_level(
        auth_manager, current_user, 'business-owners', FeatureAccessLevel.READ_WRITE, request)
    return OwnerRestorer(allowed=allowed, audit=audit)


@router.post('/data-contracts/upload', response_model=BatchImportResult)
async def upload_contract(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    files: List[UploadFile] = File(...),
    create_missing_domains: bool = Form(False),
    adopt_ids: bool = Form(False),
    on_duplicate: str = Form("skip"),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Upload one or more contract files (each single-entity or an ODCS array).

    Every file may hold a single ODCS object or a top-level array of them; all
    entities across all files are imported in one operation and reported via a
    truthful `BatchImportResult` summary. A single bad entity is recorded as a
    failed item and never aborts the batch.

    `create_missing_domains` is the opt-in "Create missing domains" toggle (#851),
    applied per-upload to every entity in the batch (default off).
    """
    success = False
    details_for_audit = {
        "params": {"filenames": [sanitize_filename(f.filename or "uploaded_contract", default="uploaded_contract") for f in files]},
    }

    try:
        # The "create missing domains" toggle creates top-level domains, so it
        # requires data-domains write on top of the contract-write permission —
        # otherwise a contract-writer could create domains they cannot manage (#851 review).
        if create_missing_domains and not user_has_feature_level(
            auth_manager, current_user, 'data-domains', FeatureAccessLevel.READ_WRITE, request
        ):
            raise HTTPException(
                status_code=403,
                detail="Creating missing domains on import requires 'data-domains' write permission. "
                       "Re-run with the toggle off, or ask an administrator.",
            )
        # Validate on_duplicate at the route (#853 review item 3): a typo in a bare
        # form string must not silently fall through to the "new" branch.
        if on_duplicate not in ("skip", "new"):
            raise HTTPException(
                status_code=400,
                detail=f"on_duplicate must be 'skip' or 'new' (got {on_duplicate!r}).",
            )
        # ID adoption is gated on the new 'Adopt entity IDs on import' app-role
        # privilege (OR feature-Admin). Non-privileged callers silently fall back to
        # a generated UUID + ontosOriginalId provenance (#853 review item 1).
        effective_adopt_ids = adopt_ids and user_can_adopt_entity_ids_for(
            auth_manager, current_user, 'data-contracts'
        )
        details_for_audit["adopt_ids"] = {"requested": adopt_ids, "effective": effective_adopt_ids}
        # Feature-admins may see the existing row's id/name on a skipped duplicate;
        # others get a generic skip so the response isn't an existence oracle.
        reveal_dup_detail = user_has_feature_level(
            auth_manager, current_user, 'data-contracts', FeatureAccessLevel.ADMIN, request
        )

        capped = await read_uploads_capped(
            files,
            sanitize=lambda n: sanitize_filename(n or "uploaded_contract", default="uploaded_contract"),
        )
        # Decode per file (not up front): a single non-UTF-8 file is recorded as a
        # failed item and never aborts the batch, mirroring the per-entity policy.
        file_inputs: List[tuple] = []
        decode_failures: List[str] = []
        for safe_filename, raw, content_type in capped:
            try:
                contract_text = raw.decode('utf-8')
            except UnicodeDecodeError:
                decode_failures.append(safe_filename)
                continue
            file_inputs.append((safe_filename, contract_text, content_type or 'application/json'))

        compliance_import = await _compliance_import(request, current_user)
        result = manager.create_contracts_from_files(
            db=db,
            files=file_inputs,
            current_user=current_user.username if current_user else None,
            create_missing_domains=create_missing_domains,
            adopt_ids=effective_adopt_ids,
            on_duplicate=on_duplicate,
            reveal_dup_detail=reveal_dup_detail,
            owner_restorer=_owner_restorer(request, audit_manager, auth_manager, current_user),
            compliance_import=compliance_import,
        )
        for safe_filename in decode_failures:
            result.add(ImportItemResult(
                index=result.total, source_file=safe_filename, status="failed",
                message="File is not valid UTF-8 text (expected an ODCS .yaml, .yml or .json file).",
                code="file_not_utf8",
            ))

        # Success = at least one entity created (partial success still 200 with detail).
        success = result.created > 0
        details_for_audit["summary"] = {"created": result.created, "skipped": result.skipped, "failed": result.failed}
        if result.created_ids:
            details_for_audit["created_resource_ids"] = result.created_ids
        if compliance_import.written:
            details_for_audit["compliance_values_written"] = compliance_import.written
        return result

    except HTTPException as http_exc:
        details_for_audit["exception"] = {"type": "HTTPException", "status_code": http_exc.status_code, "detail": http_exc.detail}
        raise
    except Exception as e:
        logger.exception("Upload failed")
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        # Do not echo raw exception text to the client — it can leak SQL/internal
        # detail. The full traceback is in the server logs above.
        raise HTTPException(status_code=500, detail={
            "message": "Upload failed. See server logs for details.",
        })
    finally:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="UPLOAD",
            success=success,
            details=details_for_audit
        )

# Old document-based export removed - use /data-contracts/{contract_id}/odcs/export instead


@router.get('/data-contracts/schema/odcs')
async def get_odcs_schema(_perm: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY))):
    try:
        from pathlib import Path
        schema_path = Path(__file__).parent.parent / 'schemas' / 'odcs-json-schema-v3.1.0.json'
        with open(schema_path, 'r') as f:
            data = json.load(f)
        return data
    except Exception as e:
        logger.exception("Failed to load schema file")
        raise HTTPException(status_code=500, detail="Failed to load schema file")


@router.post('/data-contracts/odcs/import', response_model=BatchImportResult)
async def import_odcs_json(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: Any = Body(...),
    create_missing_domains: bool = Query(False),
    adopt_ids: bool = Query(False),
    on_duplicate: str = Query("skip"),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Import ODCS contract(s) from a pasted JSON object or array."""
    success = False
    details_for_audit: dict = {"params": {"source": "paste"}}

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
            auth_manager, current_user, 'data-contracts'
        )
        details_for_audit["adopt_ids"] = {"requested": adopt_ids, "effective": effective_adopt_ids}
        reveal_dup_detail = user_has_feature_level(
            auth_manager, current_user, 'data-contracts', FeatureAccessLevel.ADMIN, request
        )
        contract_text = json.dumps(body)
        compliance_import = await _compliance_import(request, current_user)
        result = manager.create_contracts_from_files(
            db=db,
            files=[("paste.json", contract_text, "application/json")],
            current_user=current_user.username if current_user else None,
            create_missing_domains=create_missing_domains,
            adopt_ids=effective_adopt_ids,
            on_duplicate=on_duplicate,
            reveal_dup_detail=reveal_dup_detail,
            owner_restorer=_owner_restorer(request, audit_manager, auth_manager, current_user),
            compliance_import=compliance_import,
        )

        success = result.created > 0
        details_for_audit["summary"] = {"created": result.created, "skipped": result.skipped, "failed": result.failed}
        if result.created_ids:
            details_for_audit["created_resource_ids"] = result.created_ids
        if compliance_import.written:
            details_for_audit["compliance_values_written"] = compliance_import.written
        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("ODCS JSON import failed")
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail={
            "message": "Import failed. See server logs for details.",
        })
    finally:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="IMPORT_ODCS_JSON",
            success=success,
            details=details_for_audit,
        )


# --- Lazy Schema / Properties Endpoints ---

@router.get('/data-contracts/{contract_id}/schemas')
async def get_contract_schemas(
    contract_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """List schema objects for a contract (names + property counts, no properties loaded)."""
    from sqlalchemy import func as sa_func
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    rows = (
        db.query(
            SchemaObjectDb.id,
            SchemaObjectDb.name,
            SchemaObjectDb.physical_name,
            SchemaObjectDb.business_name,
            SchemaObjectDb.physical_type,
            SchemaObjectDb.description,
            sa_func.count(SchemaPropertyDb.id).label("property_count")
        )
        .outerjoin(SchemaPropertyDb, SchemaPropertyDb.object_id == SchemaObjectDb.id)
        .filter(SchemaObjectDb.contract_id == contract_id)
        .group_by(SchemaObjectDb.id)
        .order_by(SchemaObjectDb.name)
        .all()
    )
    return [
        {
            "id": r.id,
            "name": r.name,
            "physicalName": r.physical_name,
            "businessName": r.business_name,
            "physicalType": r.physical_type,
            "description": r.description,
            "propertyCount": r.property_count,
        }
        for r in rows
    ]


@router.post('/data-contracts/{contract_id}/schemas', status_code=201)
async def add_contract_schema(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    schema_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Append a single schema (with properties) to a contract without touching existing schemas."""
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        manager._create_schema_objects(db, contract_id, [schema_data], current_user)
        db.commit()
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='ADD_SCHEMA',
            success=True,
            details={'contract_id': contract_id, 'schema_name': schema_data.get("name")}
        )
        return {"status": "ok", "schema_name": schema_data.get("name")}
    except Exception as e:
        db.rollback()
        logger.error("Failed to add schema to contract %s: %s", contract_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to add schema")


@router.delete('/data-contracts/{contract_id}/schemas/{schema_name}', status_code=204)
async def delete_contract_schema(
    contract_id: str,
    schema_name: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a single schema by name, leaving other schemas untouched."""
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    schema_obj = (
        db.query(SchemaObjectDb)
        .filter(SchemaObjectDb.contract_id == contract_id, SchemaObjectDb.name == schema_name)
        .first()
    )
    if not schema_obj:
        raise HTTPException(status_code=404, detail=f"Schema '{schema_name}' not found")

    try:
        db.query(SchemaObjectDb).filter(SchemaObjectDb.id == schema_obj.id).delete()
        db.commit()
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='DELETE_SCHEMA',
            success=True,
            details={'contract_id': contract_id, 'schema_name': schema_name}
        )
    except Exception as e:
        db.rollback()
        logger.error("Failed to delete schema '%s' from contract %s: %s", schema_name, contract_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete schema")


@router.get('/data-contracts/{contract_id}/schemas/{schema_name}/properties')
async def get_schema_properties(
    contract_id: str,
    schema_name: str,
    db: DBSessionDep,
    skip: int = 0,
    limit: int = 50,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get paginated properties for a specific schema object.

    Use limit=0 to return all properties without pagination (e.g. for the edit dialog).
    """
    from sqlalchemy import func as sa_func
    from src.utils.property_custom_properties import SCHEMA_PROPERTY_ORDER

    schema_obj = (
        db.query(SchemaObjectDb)
        .filter(SchemaObjectDb.contract_id == contract_id, SchemaObjectDb.name == schema_name)
        .first()
    )
    if not schema_obj:
        raise HTTPException(status_code=404, detail=f"Schema '{schema_name}' not found")

    total = db.query(sa_func.count(SchemaPropertyDb.id)).filter(SchemaPropertyDb.object_id == schema_obj.id).scalar()

    query = (
        db.query(SchemaPropertyDb)
        .filter(SchemaPropertyDb.object_id == schema_obj.id)
        .order_by(*SCHEMA_PROPERTY_ORDER)  # the contract's column order
    )
    if limit > 0:
        query = query.offset(skip).limit(limit)
    props = query.all()
    from src.utils.property_custom_properties import custom_properties_by_property, decode_value
    custom_props = custom_properties_by_property(db, [p.id for p in props])

    items = []
    for p in props:
        options = {}
        if p.logical_type_options_json:
            try:
                options = json.loads(p.logical_type_options_json)
            except Exception:
                pass
        item = {
            "name": p.name,
            "stableId": p.stable_id,
            "logicalType": p.logical_type or "string",
            "physicalType": p.physical_type,
            "required": p.required,
            "unique": p.unique,
            # Rows stored before `primary_key` was set only have the position
            "primaryKey": bool(p.primary_key) or (p.primary_key_position is not None and p.primary_key_position >= 0),
            "primaryKeyPosition": p.primary_key_position,
            "partitioned": p.partitioned,
            "partitionKeyPosition": p.partition_key_position,
            "classification": p.classification,
            "description": p.description,
            "physicalName": p.physical_name,
            "businessName": p.business_name,
            "criticalDataElement": p.critical_data_element,
            "examples": p.examples,
            "transformLogic": p.transform_logic,
            "transformSourceObjects": p.transform_source_objects,
            "transformDescription": p.transform_description,
            "tags": decode_value(p.tags) if p.tags else None,
            "encryptedName": p.encrypted_name,
            # ODCS v3.2.0 semanticType (column|measure|dimension)
            "semanticType": p.semantic_type,
            "customProperties": custom_props.get(p.id, {}),
        }
        # Keep flat option keys (existing string/number/date constraint editors
        # read them at the top level) AND expose the nested logicalTypeOptions
        # object (the v3.2.0 vector/map editors read prop.logicalTypeOptions.*).
        item.update(options)
        if options:
            item["logicalTypeOptions"] = options
        items.append(item)

    return {"items": items, "total": total, "skip": skip, "limit": limit}


@router.get('/data-contracts/{contract_id}/odcs/export')
async def export_odcs(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    try:
        from fastapi.responses import Response

        db_obj = data_contract_repo.get_with_all(db, id=contract_id)
        if not db_obj:
            raise HTTPException(status_code=404, detail="Contract not found")
        odcs = manager.build_odcs_from_db(db_obj, db, for_export=True)
        # The compliance template values, only for a user who may read them (#2157)
        contract_compliance_exchange.apply_contract_export(
            db, odcs, contract_id=contract_id,
            readable=await _may_read_compliance_values(request, current_user),
        )

        # Convert to YAML format for ODCS compliance
        yaml_content = yaml.dump(odcs, default_flow_style=False, allow_unicode=True, sort_keys=False)
        
        # SECURITY: Sanitize filename for header to prevent injection
        raw_filename = f"{(db_obj.name or 'contract').lower().replace(' ', '_')}-odcs.yaml"
        safe_filename = sanitize_filename_for_header(raw_filename, default="contract-odcs.yaml")

        return Response(
            content=yaml_content,
            media_type='application/x-yaml',
            headers={
                'Content-Disposition': f'attachment; filename="{safe_filename}"',
                'Content-Type': 'application/x-yaml; charset=utf-8'
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to export contract %s as ODCS", contract_id)
        raise HTTPException(status_code=500, detail="Failed to export the contract")

@router.post('/data-contracts/{contract_id}/link-assets', response_model=dict)
async def auto_link_contract_schema_to_assets(
    contract_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
):
    """Auto-link contract schema objects to matching Table/View assets.

    Creates implementsContract relationships from assets to this contract,
    and governedBy relationships from parent datasets.
    """
    try:
        username = current_user.username if hasattr(current_user, 'username') else str(current_user)
        result = manager.auto_link_schema_to_assets(db, contract_id, username)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to auto-link schema to assets for contract %s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to auto-link schema to assets")


@router.get('/data-contracts/{contract_id}/entity-relationships', response_model=dict)
async def get_contract_entity_relationships(
    contract_id: str,
    db: DBSessionDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get entity relationships involving this contract (incoming governedBy, etc.)."""
    try:
        db_obj = data_contract_repo.get(db, id=contract_id)
        if not db_obj:
            raise HTTPException(status_code=404, detail="Contract not found")
        return manager.get_contract_entity_relationships(db, contract_id)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to get entity relationships for contract %s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to get entity relationships")


@router.post('/data-contracts/{contract_id}/comments', response_model=dict)
async def add_comment(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: DataContractCommentCreate = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    success = False
    response_status_code = 500
    details_for_audit = {
        "params": {"contract_id": contract_id},
    }
    try:
        if not data_contract_repo.get(db, id=contract_id):
            response_status_code = 404
            exc = HTTPException(status_code=response_status_code, detail="Contract not found")
            details_for_audit["exception"] = {"type": "HTTPException", "status_code": exc.status_code, "detail": exc.detail}
            raise exc
        message = payload.message
        if not message:
            response_status_code = 400
            exc = HTTPException(status_code=response_status_code, detail="message is required")
            details_for_audit["exception"] = {"type": "HTTPException", "status_code": exc.status_code, "detail": exc.detail}
            raise exc
        db.add(DataContractCommentDb(contract_id=contract_id, author=current_user.username if current_user else 'anonymous', message=message))
        db.commit()
        success = True
        response_status_code = 200
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        success = False
        response_status_code = 500
        logger.exception("Failed to add comment to contract %s", contract_id)
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail="Failed to add comment")
    finally:
        if "exception" not in details_for_audit:
            details_for_audit["response_status_code"] = response_status_code
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="COMMENT",
            success=success,
            details=details_for_audit,
        )


@router.get('/data-contracts/{contract_id}/comments', response_model=list[DataContractCommentRead])
async def list_comments(
    contract_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    try:
        comments = db.query(DataContractCommentDb).filter(DataContractCommentDb.contract_id == contract_id).order_by(DataContractCommentDb.created_at.asc()).all()
        return [
            DataContractCommentRead(
                id=c.id,
                author=c.author,
                message=c.message,
                created_at=c.created_at.isoformat() if c.created_at else None,
            )
            for c in comments
        ]
    except Exception as e:
        logger.exception("Failed to list comments for contract %s", contract_id)
        raise HTTPException(status_code=500, detail="Failed to list comments")


@router.post('/data-contracts/{contract_id}/versions')
async def create_version(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
    scope: dict = Depends(contract_read_scope),
):
    """Create a new version of a contract (lightweight, metadata only).

    The parent passes the read gate of ``GET /data-contracts/{id}``: one the caller
    can't read answers the same 404 as a missing one, and nothing is created (#2003).
    """
    success = False
    response_status_code = 500
    details_for_audit = {"params": {"contract_id": contract_id}}
    
    try:
        parent = data_contract_repo.get(db, id=contract_id)
        if parent is None or not manager.can_read_contract(db, parent, **scope):
            response_status_code = 404
            raise HTTPException(status_code=404, detail="Contract not found")

        new_version = payload.get('new_version')
        if not new_version:
            response_status_code = 400
            raise HTTPException(status_code=400, detail="new_version is required")
        
        # Business logic now in manager
        clone = manager.create_new_version(
            db=db,
            contract_id=contract_id,
            new_version=new_version,
            current_user=current_user.username if current_user else None
        )
        
        success = True
        response_status_code = 201
        return {
            "id": clone.id,
            "name": clone.name,
            "version": clone.version,
            "status": clone.status,
            "owner_team_id": clone.owner_team_id
        }
    except ValueError as e:
        response_status_code = 404 if "not found" in str(e).lower() else 400
        logger.error("Validation error creating version for contract %s: %s", contract_id, e)
        details_for_audit["exception"] = {"type": "ValueError", "message": str(e)}
        raise HTTPException(status_code=response_status_code, detail="Invalid version data")
    except HTTPException:
        raise
    except Exception as e:
        response_status_code = 500
        logger.exception("Failed to create version for contract %s", contract_id)
        details_for_audit["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail="Failed to create version")
    finally:
        if "exception" not in details_for_audit:
            details_for_audit["response_status_code"] = response_status_code
        if success:
            details_for_audit["created_version_for_contract_id"] = contract_id
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="VERSION",
            success=success,
            details=details_for_audit,
        )

# DQX Profiling endpoints

@router.post('/data-contracts/{contract_id}/profile')
async def start_profiling(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    jobs_manager = Depends(get_jobs_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Start DQX profiling for selected schemas in a contract."""
    try:
        result = manager.start_profiling(
            db=db,
            contract_id=contract_id,
            schema_names=payload.get('schema_names', []),
            triggered_by=current_user.username if current_user else 'unknown',
            jobs_manager=jobs_manager
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='START_PROFILING',
            success=True,
            details={'contract_id': contract_id, 'schema_names': payload.get('schema_names', [])}
        )
        
        return result
    except HTTPException:
        # Includes ConflictError raised when the DQX background job is not enabled;
        # its message is actionable, so let it reach the client unchanged.
        raise
    except ValueError as e:
        logger.error("Validation error starting profiling for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid profiling request")
    except Exception as e:
        logger.error("Failed to start profiling for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to start profiling")


@router.get('/data-contracts/{contract_id}/profile-runs')
async def get_profile_runs(
    contract_id: str,
    db: DBSessionDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    jobs_manager = Depends(get_jobs_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get profiling runs for a contract with suggestion counts."""
    try:
        result = manager.get_profile_runs(
            db=db,
            contract_id=contract_id,
            jobs_manager=jobs_manager
        )
        return result
    except ValueError as e:
        logger.error("Validation error getting profile runs for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=404, detail="Contract not found")
    except Exception as e:
        logger.error("Failed to get profile runs for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get profile runs")


@router.get('/data-contracts/{contract_id}/profile-runs/{run_id}/suggestions')
async def get_suggestions(
    contract_id: str,
    run_id: str,
    db: DBSessionDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get quality check suggestions for a profiling run."""
    try:
        result = manager.get_profile_suggestions(
            db=db,
            contract_id=contract_id,
            run_id=run_id
        )
        return result
    except ValueError as e:
        logger.error("Validation error getting suggestions for contract %s run %s: %s", contract_id, run_id, e)
        raise HTTPException(status_code=404, detail="Profile run not found")
    except Exception as e:
        logger.error("Failed to get suggestions for contract %s run %s", contract_id, run_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get suggestions")


@router.post('/data-contracts/{contract_id}/suggestions/accept')
async def accept_suggestions(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Accept quality check suggestions and add them to the contract."""
    try:
        result = manager.accept_suggestions(
            db=db,
            contract_id=contract_id,
            suggestion_ids=payload.get('suggestion_ids', []),
            bump_version=payload.get('bump_version'),
            current_user=current_user.username if current_user else 'anonymous',
            audit_manager=audit_manager
        )
        
        # Update audit log with IP address (manager doesn't have access to request)
        if audit_manager and request.client:
            # The audit log was already created in the manager, just noting this for future reference
            pass
        
        return result
    except ValueError as e:
        logger.error("Validation error accepting suggestions for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid suggestion request")
    except Exception as e:
        logger.error("Failed to accept suggestions for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to accept suggestions")


@router.put('/data-contracts/{contract_id}/suggestions/{suggestion_id}')
async def update_suggestion(
    contract_id: str,
    suggestion_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a quality check suggestion (for editing before acceptance)."""
    try:
        result = manager.update_suggestion(
            db=db,
            contract_id=contract_id,
            suggestion_id=suggestion_id,
            updates=payload
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='UPDATE_SUGGESTION',
            success=True,
            details={'contract_id': contract_id, 'suggestion_id': suggestion_id}
        )
        
        return result
    except ValueError as e:
        logger.error("Validation error updating suggestion %s for contract %s: %s", suggestion_id, contract_id, e)
        raise HTTPException(status_code=404, detail="Suggestion not found")
    except Exception as e:
        logger.error("Failed to update suggestion %s for contract %s", suggestion_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update suggestion")


@router.post('/data-contracts/{contract_id}/suggestions/reject')
async def reject_suggestions(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    payload: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Reject quality check suggestions."""
    try:
        result = manager.reject_suggestions(
            db=db,
            contract_id=contract_id,
            suggestion_ids=payload.get('suggestion_ids', []),
            current_user=current_user.username if current_user else 'anonymous',
            audit_manager=audit_manager
        )
        return result
    except ValueError as e:
        logger.error("Validation error rejecting suggestions for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid rejection request")
    except Exception as e:
        logger.error("Failed to reject suggestions for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to reject suggestions")


# ===== Custom Properties CRUD Endpoints =====

@router.get('/data-contracts/{contract_id}/custom-properties', response_model=List[dict])
async def get_custom_properties(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get all custom properties for a contract."""
    from src.repositories.data_contracts_repository import custom_property_repo
    from src.models.data_contracts_api import CustomPropertyRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        properties = custom_property_repo.get_by_contract(db=db, contract_id=contract_id)
        shown = await _may_read_compliance_values(request, current_user)
        return [
            CustomPropertyRead.model_validate(prop).model_dump() for prop in properties
            if shown or not contract_compliance_exchange.is_entry_property(prop.property)
        ]
    except Exception as e:
        logger.error("Error fetching custom properties for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch custom properties")


@router.post('/data-contracts/{contract_id}/custom-properties', response_model=dict, status_code=201)
async def create_custom_property(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    prop_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Create a custom property."""
    from src.models.data_contracts_api import CustomPropertyCreate, CustomPropertyRead

    try:
        prop_create = CustomPropertyCreate(**prop_data)
        
        # Business logic now in manager
        new_prop = manager.create_custom_property(
            db=db,
            contract_id=contract_id,
            property_data={"property": prop_create.property, "value": prop_create.value}
        )

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="CREATE_CUSTOM_PROPERTY",
            success=True,
            details={"contract_id": contract_id, "property": prop_create.property}
        )

        return CustomPropertyRead.model_validate(new_prop).model_dump()
    except contract_compliance_exchange.ReservedCustomPropertyError as e:
        # A compliance values entry: written by an ODCS import only (400, coded)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Validation error creating custom property for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=404, detail="Contract not found")
    except Exception as e:
        logger.error("Error creating custom property for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create custom property")


@router.put('/data-contracts/{contract_id}/custom-properties/{property_id}', response_model=dict)
async def update_custom_property(
    contract_id: str,
    property_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    prop_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a custom property."""
    from src.models.data_contracts_api import CustomPropertyRead

    try:
        # Business logic now in manager
        updated_prop = manager.update_custom_property(
            db=db,
            contract_id=contract_id,
            property_id=property_id,
            property_data=prop_data
        )

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="UPDATE_CUSTOM_PROPERTY",
            success=True,
            details={"contract_id": contract_id, "property_id": property_id}
        )

        return CustomPropertyRead.model_validate(updated_prop).model_dump()
    except contract_compliance_exchange.ReservedCustomPropertyError as e:
        # A compliance values entry: written by an ODCS import only (400, coded)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Validation error updating custom property %s for contract %s: %s", property_id, contract_id, e)
        raise HTTPException(status_code=404, detail="Property not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error updating custom property %s for contract %s", property_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update custom property")


@router.delete('/data-contracts/{contract_id}/custom-properties/{property_id}', status_code=204)
async def delete_custom_property(
    contract_id: str,
    property_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a custom property."""
    try:
        # A compliance values entry is deleted only by a caller who may read the values
        # (it's hidden from the others); the lookup runs only for such an entry
        prop = db.get(DataContractCustomPropertyDb, property_id)
        may_read_values = bool(
            prop is not None and prop.contract_id == contract_id
            and contract_compliance_exchange.is_entry_property(prop.property)
        ) and await _may_read_compliance_values(request, current_user)
        # Business logic now in manager
        manager.delete_custom_property(
            db=db,
            contract_id=contract_id,
            property_id=property_id,
            may_read_compliance_values=may_read_values,
        )

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="DELETE_CUSTOM_PROPERTY",
            success=True,
            details={"contract_id": contract_id, "property_id": property_id}
        )

        return None
    except ValueError as e:
        logger.error("Validation error deleting custom property %s for contract %s: %s", property_id, contract_id, e)
        raise HTTPException(status_code=404, detail="Property not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error deleting custom property %s for contract %s", property_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete custom property")


# ===== Support Channels CRUD Endpoints (ODCS support[]) =====

@router.get('/data-contracts/{contract_id}/support', response_model=List[dict])
async def get_support_channels(
    contract_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get all support channels for a contract."""
    from src.repositories.data_contracts_repository import support_channel_repo
    from src.models.data_contracts_api import SupportChannelRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        channels = support_channel_repo.get_by_contract(db=db, contract_id=contract_id)
        return [SupportChannelRead.model_validate(ch).model_dump() for ch in channels]
    except Exception as e:
        logger.error("Error fetching support channels for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch support channels")


@router.post('/data-contracts/{contract_id}/support', response_model=dict, status_code=201)
async def create_support_channel(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    channel_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Create a new support channel for a contract."""
    from src.models.data_contracts_api import SupportChannelRead

    try:
        # Business logic now in manager
        new_channel = manager.create_support_channel(
            db=db,
            contract_id=contract_id,
            channel_data=channel_data
        )

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='CREATE_SUPPORT_CHANNEL',
            success=True,
            details={"contract_id": contract_id, "channel_id": new_channel.id, "channel": new_channel.channel}
        )

        return SupportChannelRead.model_validate(new_channel).model_dump()
    except ValueError as e:
        logger.error("Validation error creating support channel for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=404, detail="Contract not found or invalid data")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error creating support channel for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create support channel")


@router.put('/data-contracts/{contract_id}/support/{channel_id}', response_model=dict)
async def update_support_channel(
    contract_id: str,
    channel_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    channel_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a support channel."""
    from src.models.data_contracts_api import SupportChannelRead

    try:
        # Business logic now in manager
        updated_channel = manager.update_support_channel(
            db=db,
            contract_id=contract_id,
            channel_id=channel_id,
            channel_data=channel_data
        )

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='UPDATE_SUPPORT_CHANNEL',
            success=True,
            details={"contract_id": contract_id, "channel_id": channel_id}
        )

        return SupportChannelRead.model_validate(updated_channel).model_dump()
    except ValueError as e:
        logger.error("Validation error updating support channel %s for contract %s: %s", channel_id, contract_id, e)
        raise HTTPException(status_code=404, detail="Contract or channel not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error updating support channel %s for contract %s", channel_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update support channel")


@router.delete('/data-contracts/{contract_id}/support/{channel_id}', status_code=204)
async def delete_support_channel(
    contract_id: str,
    channel_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a support channel."""
    try:
        # Business logic now in manager
        manager.delete_support_channel(
            db=db,
            contract_id=contract_id,
            channel_id=channel_id
        )

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='DELETE_SUPPORT_CHANNEL',
            success=True,
            details={"contract_id": contract_id, "channel_id": channel_id}
        )

        return None
    except ValueError as e:
        logger.error("Validation error deleting support channel %s for contract %s: %s", channel_id, contract_id, e)
        raise HTTPException(status_code=404, detail="Contract or channel not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error deleting support channel %s for contract %s", channel_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete support channel")


# ===== Pricing Endpoints (ODCS price) - Singleton Pattern =====

@router.get('/data-contracts/{contract_id}/pricing', response_model=dict)
async def get_pricing(
    contract_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get pricing for a contract (returns empty object if not set)."""
    from src.repositories.data_contracts_repository import pricing_repo
    from src.models.data_contracts_api import PricingRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        pricing = pricing_repo.get_pricing(db=db, contract_id=contract_id)
        if pricing:
            return PricingRead.model_validate(pricing).model_dump()
        else:
            # Return empty pricing structure
            return {
                "id": None,
                "contract_id": contract_id,
                "price_amount": None,
                "price_currency": None,
                "price_unit": None
            }
    except Exception as e:
        logger.error("Error fetching pricing for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch pricing")


@router.put('/data-contracts/{contract_id}/pricing', response_model=dict)
async def update_pricing(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    pricing_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update pricing for a contract (creates if not exists - singleton pattern)."""
    from src.models.data_contracts_api import PricingRead

    try:
        # Business logic now in manager
        updated_pricing = manager.update_pricing(
            db=db,
            contract_id=contract_id,
            pricing_data=pricing_data
        )

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='UPDATE_PRICING',
            success=True,
            details={
                "contract_id": contract_id,
                "price_amount": pricing_data.get("price_amount"),
                "price_currency": pricing_data.get("price_currency"),
                "price_unit": pricing_data.get("price_unit")
            }
        )

        return PricingRead.model_validate(updated_pricing).model_dump()
    except ValueError as e:
        logger.error("Validation error updating pricing for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=404, detail="Contract not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error updating pricing for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update pricing")


# ===== Roles CRUD Endpoints (ODCS roles[]) - With Nested Properties =====

@router.get('/data-contracts/{contract_id}/roles', response_model=List[dict])
async def get_roles(
    contract_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get all roles for a contract (with nested properties)."""
    from src.repositories.data_contracts_repository import role_repo
    from src.models.data_contracts_api import RoleRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        roles = role_repo.get_by_contract(db=db, contract_id=contract_id)
        return [RoleRead.model_validate(r).model_dump() for r in roles]
    except Exception as e:
        logger.error("Error fetching roles for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch roles")


@router.post('/data-contracts/{contract_id}/roles', response_model=dict, status_code=201)
async def create_role(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    role_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Create a new role for a contract (with optional nested properties)."""
    from src.repositories.data_contracts_repository import role_repo
    from src.models.data_contracts_api import RoleCreate, RoleRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        # Validate input
        role_create = RoleCreate(**role_data)

        # Convert nested properties to dict format
        custom_props = None
        if role_create.custom_properties:
            custom_props = [prop.model_dump() for prop in role_create.custom_properties]

        # Create role with nested properties
        new_role = role_repo.create_role(
            db=db,
            contract_id=contract_id,
            role=role_create.role,
            description=role_create.description,
            access=role_create.access,
            first_level_approvers=role_create.first_level_approvers,
            second_level_approvers=role_create.second_level_approvers,
            custom_properties=custom_props
        )

        db.commit()

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='CREATE_ROLE',
            success=True,
            details={"contract_id": contract_id, "role_id": new_role.id, "role": new_role.role}
        )

        return RoleRead.model_validate(new_role).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error creating role for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid role data")
    except Exception as e:
        db.rollback()
        logger.error("Error creating role for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create role")


@router.put('/data-contracts/{contract_id}/roles/{role_id}', response_model=dict)
async def update_role(
    contract_id: str,
    role_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    role_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a role (replaces nested properties if provided)."""
    from src.repositories.data_contracts_repository import role_repo
    from src.models.data_contracts_api import RoleUpdate, RoleRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        # Validate input
        role_update = RoleUpdate(**role_data)

        # Convert nested properties to dict format
        custom_props = None
        if role_update.custom_properties is not None:
            custom_props = [prop.model_dump() for prop in role_update.custom_properties]

        # Update role
        updated_role = role_repo.update_role(
            db=db,
            role_id=role_id,
            role=role_update.role,
            description=role_update.description,
            access=role_update.access,
            first_level_approvers=role_update.first_level_approvers,
            second_level_approvers=role_update.second_level_approvers,
            custom_properties=custom_props
        )

        if not updated_role:
            raise HTTPException(status_code=404, detail="Role not found")

        db.commit()

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='UPDATE_ROLE',
            success=True,
            details={"contract_id": contract_id, "role_id": role_id}
        )

        return RoleRead.model_validate(updated_role).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error updating role %s for contract %s: %s", role_id, contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid role data")
    except Exception as e:
        db.rollback()
        logger.error("Error updating role %s for contract %s", role_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update role")


@router.delete('/data-contracts/{contract_id}/roles/{role_id}', status_code=204)
async def delete_role(
    contract_id: str,
    role_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a role (cascade deletes nested properties)."""
    from src.repositories.data_contracts_repository import role_repo

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        deleted = role_repo.delete_role(db=db, role_id=role_id)

        if not deleted:
            raise HTTPException(status_code=404, detail="Role not found")

        db.commit()

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='DELETE_ROLE',
            success=True,
            details={"contract_id": contract_id, "role_id": role_id}
        )

        return None
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error("Error deleting role %s for contract %s", role_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete role")


# ===== Contract-Level Authoritative Definitions CRUD (ODCS authoritativeDefinitions[]) =====

@router.get('/data-contracts/{contract_id}/authoritative-definitions', response_model=List[dict])
async def get_contract_authoritative_definitions(
    contract_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get all authoritative definitions for a contract."""
    from src.repositories.data_contracts_repository import contract_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        definitions = contract_authoritative_definition_repo.get_by_contract(db=db, contract_id=contract_id)
        return [AuthoritativeDefinitionRead.model_validate(d).model_dump() for d in definitions]
    except Exception as e:
        logger.error("Error fetching contract authoritative definitions for %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch authoritative definitions")


@router.post('/data-contracts/{contract_id}/authoritative-definitions', response_model=dict, status_code=201)
async def create_contract_authoritative_definition(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    definition_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Create an authoritative definition for a contract."""
    from src.repositories.data_contracts_repository import contract_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionCreate, AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        definition_create = AuthoritativeDefinitionCreate(**definition_data)
        new_definition = contract_authoritative_definition_repo.create_definition(
            db=db, contract_id=contract_id, url=definition_create.url, type=definition_create.type
        )
        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='CREATE_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "definition_id": new_definition.id, "url": new_definition.url}
        )

        return AuthoritativeDefinitionRead.model_validate(new_definition).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error creating authoritative definition for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid definition data")
    except Exception as e:
        db.rollback()
        logger.error("Error creating contract authoritative definition for %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create authoritative definition")


@router.put('/data-contracts/{contract_id}/authoritative-definitions/{definition_id}', response_model=dict)
async def update_contract_authoritative_definition(
    contract_id: str,
    definition_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    definition_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update an authoritative definition."""
    from src.repositories.data_contracts_repository import contract_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionUpdate, AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        definition_update = AuthoritativeDefinitionUpdate(**definition_data)
        updated_definition = contract_authoritative_definition_repo.update_definition(
            db=db, definition_id=definition_id, url=definition_update.url, type=definition_update.type
        )

        if not updated_definition:
            raise HTTPException(status_code=404, detail="Authoritative definition not found")

        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='UPDATE_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "definition_id": definition_id}
        )

        return AuthoritativeDefinitionRead.model_validate(updated_definition).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error updating authoritative definition %s for contract %s: %s", definition_id, contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid definition data")
    except Exception as e:
        db.rollback()
        logger.error("Error updating contract authoritative definition %s for %s", definition_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update authoritative definition")


@router.delete('/data-contracts/{contract_id}/authoritative-definitions/{definition_id}', status_code=204)
async def delete_contract_authoritative_definition(
    contract_id: str,
    definition_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete an authoritative definition."""
    from src.repositories.data_contracts_repository import contract_authoritative_definition_repo

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        deleted = contract_authoritative_definition_repo.delete_definition(db=db, definition_id=definition_id)

        if not deleted:
            raise HTTPException(status_code=404, detail="Authoritative definition not found")

        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='DELETE_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "definition_id": definition_id}
        )

        return None
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error("Error deleting contract authoritative definition %s for %s", definition_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete authoritative definition")


# ===== Schema-Level Authoritative Definitions CRUD =====

@router.get('/data-contracts/{contract_id}/schemas/{schema_id}/authoritative-definitions', response_model=List[dict])
async def get_schema_authoritative_definitions(
    contract_id: str,
    schema_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get all authoritative definitions for a schema object.
    
    The schema_id can be either the schema UUID or the schema name.
    """
    from src.repositories.data_contracts_repository import schema_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionRead
    from src.db_models.data_contracts import SchemaObjectDb
    import re

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        # Check if schema_id is a UUID or a name
        uuid_pattern = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
        by_id = bool(uuid_pattern.match(schema_id))
        # Either way the schema must belong to this contract
        schema_obj = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.contract_id == contract_id,
            (SchemaObjectDb.id if by_id else SchemaObjectDb.name) == schema_id,
        ).first()
        if not schema_obj:
            raise HTTPException(status_code=404, detail=f"Schema '{schema_id}' not found")
        actual_schema_id = schema_obj.id

        definitions = schema_authoritative_definition_repo.get_by_schema(db=db, schema_id=actual_schema_id)
        return [AuthoritativeDefinitionRead.model_validate(d).model_dump() for d in definitions]
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error fetching schema authoritative definitions for schema %s", schema_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch schema authoritative definitions")


@router.post('/data-contracts/{contract_id}/schemas/{schema_id}/authoritative-definitions', response_model=dict, status_code=201)
async def create_schema_authoritative_definition(
    contract_id: str,
    schema_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    definition_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Create an authoritative definition for a schema object."""
    from src.repositories.data_contracts_repository import schema_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionCreate, AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        definition_create = AuthoritativeDefinitionCreate(**definition_data)
        new_definition = schema_authoritative_definition_repo.create_definition(
            db=db, schema_id=schema_id, url=definition_create.url, type=definition_create.type
        )
        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='CREATE_SCHEMA_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "schema_id": schema_id, "definition_id": new_definition.id}
        )

        return AuthoritativeDefinitionRead.model_validate(new_definition).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error creating schema authoritative definition for schema %s: %s", schema_id, e)
        raise HTTPException(status_code=400, detail="Invalid definition data")
    except Exception as e:
        db.rollback()
        logger.error("Error creating schema authoritative definition for schema %s", schema_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create schema authoritative definition")


@router.put('/data-contracts/{contract_id}/schemas/{schema_id}/authoritative-definitions/{definition_id}', response_model=dict)
async def update_schema_authoritative_definition(
    contract_id: str,
    schema_id: str,
    definition_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    definition_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a schema-level authoritative definition."""
    from src.repositories.data_contracts_repository import schema_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionUpdate, AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        definition_update = AuthoritativeDefinitionUpdate(**definition_data)
        updated_definition = schema_authoritative_definition_repo.update_definition(
            db=db, definition_id=definition_id, url=definition_update.url, type=definition_update.type
        )

        if not updated_definition:
            raise HTTPException(status_code=404, detail="Authoritative definition not found")

        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='UPDATE_SCHEMA_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "schema_id": schema_id, "definition_id": definition_id}
        )

        return AuthoritativeDefinitionRead.model_validate(updated_definition).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error updating schema authoritative definition %s for schema %s: %s", definition_id, schema_id, e)
        raise HTTPException(status_code=400, detail="Invalid definition data")
    except Exception as e:
        db.rollback()
        logger.error("Error updating schema authoritative definition %s for schema %s", definition_id, schema_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update schema authoritative definition")


@router.delete('/data-contracts/{contract_id}/schemas/{schema_id}/authoritative-definitions/{definition_id}', status_code=204)
async def delete_schema_authoritative_definition(
    contract_id: str,
    schema_id: str,
    definition_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a schema-level authoritative definition."""
    from src.repositories.data_contracts_repository import schema_authoritative_definition_repo

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        deleted = schema_authoritative_definition_repo.delete_definition(db=db, definition_id=definition_id)

        if not deleted:
            raise HTTPException(status_code=404, detail="Authoritative definition not found")

        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='DELETE_SCHEMA_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "schema_id": schema_id, "definition_id": definition_id}
        )

        return None
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error("Error deleting schema authoritative definition %s for schema %s", definition_id, schema_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete schema authoritative definition")


# ===== Property-Level Authoritative Definitions CRUD =====

@router.get('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{property_id}/authoritative-definitions', response_model=List[dict])
async def get_property_authoritative_definitions(
    contract_id: str,
    schema_id: str,
    property_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get all authoritative definitions for a schema property."""
    from src.repositories.data_contracts_repository import property_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    # The property must belong to one of this contract's schema objects
    owned = db.query(SchemaPropertyDb.id).join(
        SchemaObjectDb, SchemaPropertyDb.object_id == SchemaObjectDb.id
    ).filter(
        SchemaPropertyDb.id == property_id, SchemaObjectDb.contract_id == contract_id
    ).first()
    if not owned:
        raise HTTPException(status_code=404, detail="Property not found")

    try:
        definitions = property_authoritative_definition_repo.get_by_property(db=db, property_id=property_id)
        return [AuthoritativeDefinitionRead.model_validate(d).model_dump() for d in definitions]
    except Exception as e:
        logger.error("Error fetching property authoritative definitions for property %s", property_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch property authoritative definitions")


@router.post('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{property_id}/authoritative-definitions', response_model=dict, status_code=201)
async def create_property_authoritative_definition(
    contract_id: str,
    schema_id: str,
    property_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    definition_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Create an authoritative definition for a schema property."""
    from src.repositories.data_contracts_repository import property_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionCreate, AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        definition_create = AuthoritativeDefinitionCreate(**definition_data)
        new_definition = property_authoritative_definition_repo.create_definition(
            db=db, property_id=property_id, url=definition_create.url, type=definition_create.type
        )
        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='CREATE_PROPERTY_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "property_id": property_id, "definition_id": new_definition.id}
        )

        return AuthoritativeDefinitionRead.model_validate(new_definition).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error creating property authoritative definition for property %s: %s", property_id, e)
        raise HTTPException(status_code=400, detail="Invalid definition data")
    except Exception as e:
        db.rollback()
        logger.error("Error creating property authoritative definition for property %s", property_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create property authoritative definition")


@router.put('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{property_id}/authoritative-definitions/{definition_id}', response_model=dict)
async def update_property_authoritative_definition(
    contract_id: str,
    schema_id: str,
    property_id: str,
    definition_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    definition_data: dict = Body(...),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a property-level authoritative definition."""
    from src.repositories.data_contracts_repository import property_authoritative_definition_repo
    from src.models.data_contracts_api import AuthoritativeDefinitionUpdate, AuthoritativeDefinitionRead

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        definition_update = AuthoritativeDefinitionUpdate(**definition_data)
        updated_definition = property_authoritative_definition_repo.update_definition(
            db=db, definition_id=definition_id, url=definition_update.url, type=definition_update.type
        )

        if not updated_definition:
            raise HTTPException(status_code=404, detail="Authoritative definition not found")

        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='UPDATE_PROPERTY_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "property_id": property_id, "definition_id": definition_id}
        )

        return AuthoritativeDefinitionRead.model_validate(updated_definition).model_dump()
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Validation error updating property authoritative definition %s for property %s: %s", definition_id, property_id, e)
        raise HTTPException(status_code=400, detail="Invalid definition data")
    except Exception as e:
        db.rollback()
        logger.error("Error updating property authoritative definition %s for property %s", definition_id, property_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update property authoritative definition")


@router.delete('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{property_id}/authoritative-definitions/{definition_id}', status_code=204)
async def delete_property_authoritative_definition(
    contract_id: str,
    schema_id: str,
    property_id: str,
    definition_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a property-level authoritative definition."""
    from src.repositories.data_contracts_repository import property_authoritative_definition_repo

    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        deleted = property_authoritative_definition_repo.delete_definition(db=db, definition_id=definition_id)

        if not deleted:
            raise HTTPException(status_code=404, detail="Authoritative definition not found")

        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='DELETE_PROPERTY_AUTHORITATIVE_DEFINITION',
            success=True,
            details={"contract_id": contract_id, "property_id": property_id, "definition_id": definition_id}
        )

        return None
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error("Error deleting property authoritative definition %s for property %s", definition_id, property_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete property authoritative definition")


# ===== Contract Tags CRUD Endpoints =====

@router.get('/data-contracts/{contract_id}/tags', response_model=List[dict])
async def get_contract_tags(
    contract_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Get all tags for a specific contract."""
    from src.repositories.data_contracts_repository import contract_tag_repo
    from src.models.data_contracts_api import ContractTagRead

    # Verify contract exists
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        tags = contract_tag_repo.get_by_contract(db=db, contract_id=contract_id)
        return [ContractTagRead.model_validate(tag).model_dump() for tag in tags]
    except Exception as e:
        logger.error("Error fetching tags for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch contract tags")


@router.post('/data-contracts/{contract_id}/tags', response_model=dict, status_code=201)
async def create_contract_tag(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    tag_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Create a new tag for a contract."""
    from src.repositories.data_contracts_repository import contract_tag_repo
    from src.models.data_contracts_api import ContractTagCreate, ContractTagRead

    # Verify contract exists
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        # Validate input
        tag_create = ContractTagCreate(**tag_data)

        # Create tag
        new_tag = contract_tag_repo.create_tag(db=db, contract_id=contract_id, name=tag_create.name)
        # Shown on the page and exported through the tag assignments (#1484)
        manager.add_odcs_tag_assignment(
            db, contract_id, tag_create.name, current_user.username if current_user else None,
        )
        db.commit()

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="CREATE_TAG",
            success=True,
            details={"contract_id": contract_id, "tag_name": tag_create.name}
        )

        return ContractTagRead.model_validate(new_tag).model_dump()

    except ValueError as e:
        logger.error("Validation error creating tag for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid tag data")
    except Exception as e:
        db.rollback()
        logger.error("Error creating tag for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create contract tag")


@router.put('/data-contracts/{contract_id}/tags/{tag_id}', response_model=dict)
async def update_contract_tag(
    contract_id: str,
    tag_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    tag_data: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Update a contract tag."""
    from src.repositories.data_contracts_repository import contract_tag_repo
    from src.models.data_contracts_api import ContractTagUpdate, ContractTagRead

    # Verify contract exists
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        # Validate input
        tag_update = ContractTagUpdate(**tag_data)

        if tag_update.name is None:
            raise HTTPException(status_code=400, detail="Tag name is required for update")

        existing_tag = db.query(DataContractTagDb).filter(DataContractTagDb.id == tag_id).first()
        old_name = existing_tag.name if existing_tag else None

        # Update tag
        updated_tag = contract_tag_repo.update_tag(db=db, tag_id=tag_id, name=tag_update.name)
        if not updated_tag:
            raise HTTPException(status_code=404, detail="Tag not found")

        # Verify tag belongs to the contract
        if updated_tag.contract_id != contract_id:
            raise HTTPException(status_code=400, detail="Tag does not belong to this contract")

        # Move the tag assignment with the rename (#1484)
        if old_name != tag_update.name:
            manager.remove_odcs_tag_assignment(db, contract_id, old_name)
            manager.add_odcs_tag_assignment(
                db, contract_id, tag_update.name, current_user.username if current_user else None,
            )

        db.commit()

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="UPDATE_TAG",
            success=True,
            details={"contract_id": contract_id, "tag_id": tag_id, "new_name": tag_update.name}
        )

        return ContractTagRead.model_validate(updated_tag).model_dump()

    except ValueError as e:
        logger.error("Validation error updating tag %s for contract %s: %s", tag_id, contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid tag data")
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error("Error updating tag %s for contract %s", tag_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update contract tag")


@router.delete('/data-contracts/{contract_id}/tags/{tag_id}', status_code=204)
async def delete_contract_tag(
    contract_id: str,
    tag_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Delete a contract tag."""
    from src.repositories.data_contracts_repository import contract_tag_repo

    # Verify contract exists
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")

    try:
        # Get tag first to verify it belongs to this contract
        tag = db.query(DataContractTagDb).filter(DataContractTagDb.id == tag_id).first()
        if not tag:
            raise HTTPException(status_code=404, detail="Tag not found")

        if tag.contract_id != contract_id:
            raise HTTPException(status_code=400, detail="Tag does not belong to this contract")

        tag_name = tag.name

        # Delete tag
        success = contract_tag_repo.delete_tag(db=db, tag_id=tag_id)
        if not success:
            raise HTTPException(status_code=404, detail="Tag not found")

        manager.remove_odcs_tag_assignment(db, contract_id, tag_name)  # #1484
        db.commit()

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="DELETE_TAG",
            success=True,
            details={"contract_id": contract_id, "tag_id": tag_id}
        )

        return None

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error("Error deleting tag %s for contract %s", tag_id, contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete contract tag")


# ===== Semantic Versioning Endpoints =====

@router.get('/data-contracts/{contract_id}/versions', response_model=List[dict])
async def get_contract_versions(
    contract_id: str,
    db: DBSessionDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
    scope: dict = Depends(contract_read_scope),
):
    """Get every version of a contract's family the caller may read, newest first.

    Grouped by ``version_family_id`` (PRD #442): one indexed equality
    lookup returns every member, regardless of which clone path produced
    them. Each version is filtered by the same read rule as the list.
    """
    try:
        contracts = manager.get_contract_versions(
            db=db,
            contract_id=contract_id,
            user_email=scope["caller_email"],
            is_admin=scope["is_admin"],
            user_username=scope["caller_username"],
        )
        contracts = manager.readable_contracts(db, contracts, **scope)

        # Map directly to a shape matching the frontend VersionSelector's
        # ContractVersion type — keeps the response tight and skips the
        # heavy eager-loads that DataContractRead would need.
        return [
            {
                "id": c.id,
                "name": c.name,
                "version": c.version,
                "status": c.status,
                "versionFamilyId": c.version_family_id,
                "parentContractId": c.parent_contract_id,
                "baseName": c.base_name,
                "changeSummary": c.change_summary,
                "draftOwnerId": DataContractsManager.personal_draft_owner(c),
                "publicationScope": getattr(c, "publication_scope", None) or "none",
                "createdAt": c.created_at.isoformat() if c.created_at else None,
                "updatedAt": c.updated_at.isoformat() if c.updated_at else None,
            }
            for c in contracts
        ]
    except ValueError as e:
        logger.error("Validation error fetching contract versions for %s: %s", contract_id, e)
        raise HTTPException(status_code=404, detail="Contract not found")
    except Exception as e:
        logger.error("Error fetching contract versions for %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch contract versions")


@router.get('/data-contracts/families/{family_id}/latest', response_model=dict)
async def get_contract_family_latest(
    family_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    scope: dict = Depends(contract_read_scope),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
):
    """Resolve a family-follow-latest reference to a concrete contract row.

    Returns the "latest" version of the family per the role-aware rank in
    :mod:`src.common.version_visibility`, among the versions the caller may
    read by id (the same read rule as ``GET /data-contracts/{id}``, #1372).
    Used by the EntityVersionPicker and any backend read path that stores a
    ``contract_family_id`` reference. See PRD #442.
    """
    c = manager.latest_readable_version(db, family_id, **scope)
    if c is None:
        # Missing, empty, or nothing in it the caller may read: one answer
        raise HTTPException(status_code=404, detail="No visible version in family")

    return {
        "id": c.id,
        "name": c.name,
        "version": c.version,
        "status": c.status,
        "versionFamilyId": c.version_family_id,
        "parentContractId": c.parent_contract_id,
        "changeSummary": c.change_summary,
        "draftOwnerId": DataContractsManager.personal_draft_owner(c),
        "publicationScope": getattr(c, "publication_scope", None) or "none",
        "createdAt": c.created_at.isoformat() if c.created_at else None,
        "updatedAt": c.updated_at.isoformat() if c.updated_at else None,
    }


@router.post('/data-contracts/{contract_id}/clone', response_model=dict, status_code=201)
async def clone_contract_for_new_version(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
    scope: dict = Depends(contract_read_scope),
):
    """Clone a contract to create a new version with all nested entities.

    The parent passes the read gate of ``GET /data-contracts/{id}``: one the caller
    can't read answers the same 404 as a missing one, and nothing is cloned (#2003).
    The refused attempt is audited as a failed clone.
    """
    def _audit_refusal(status_code: int) -> None:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="CLONE_VERSION",
            success=False,
            details={"source_contract_id": contract_id, "response_status_code": status_code},
        )

    try:
        parent = data_contract_repo.get(db, id=contract_id)
        readable = parent is not None and manager.can_read_contract(db, parent, **scope)
    except Exception:
        # The route's 500, audited, as a failure inside the clone below
        logger.error("Error reading the parent of clone %s", contract_id, exc_info=True)
        _audit_refusal(500)
        raise HTTPException(status_code=500, detail="Failed to clone contract")
    if not readable:
        _audit_refusal(404)
        raise HTTPException(status_code=404, detail="Contract not found")

    new_version = body.get('new_version')
    change_summary = body.get('change_summary')

    if not new_version:
        raise HTTPException(status_code=400, detail="new_version is required")

    try:
        # Business logic now in manager
        new_contract = manager.clone_contract_for_new_version(
            db=db,
            contract_id=contract_id,
            new_version=new_version,
            change_summary=change_summary,
            current_user=current_user.username if current_user else None
        )

        # Audit log
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="CLONE_VERSION",
            success=True,
            details={
                "source_contract_id": contract_id,
                "new_contract_id": new_contract.id,
                "new_version": new_version,
                "change_summary": change_summary
            }
        )

        # Return new contract. `from_attributes=True` propagates through nested
        # validation (e.g. servers, schema, team) so Pydantic v2 accepts ORM rows
        # for any populated relationship. Without it the clone succeeds in the DB
        # but the response serialization fails (see issue #455).
        from src.models.data_contracts_api import DataContractRead
        return DataContractRead.model_validate(new_contract, from_attributes=True).model_dump()

    except InvalidVersionFormatError as e:
        # Sent with its code and the version, so the page can say it in the user's language
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        logger.error("Validation error cloning contract %s: %s", contract_id, e)
        raise HTTPException(status_code=400, detail="Invalid contract data")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error cloning contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to clone contract")


@router.get('/data-contracts/meta/odcs-versions', response_model=dict)
async def get_odcs_versions(
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY))
):
    """List supported ODCS apiVersions plus the latest/default (for the UI)."""
    from src.common import odcs_versions
    return {
        "supported": odcs_versions.SUPPORTED_ODCS_VERSIONS,
        "latest": odcs_versions.LATEST_ODCS_VERSION,
        "default": odcs_versions.DEFAULT_ODCS_VERSION,
    }


@router.post('/data-contracts/{contract_id}/upgrade', response_model=dict, status_code=201)
async def upgrade_contract_version(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
    scope: dict = Depends(contract_read_scope),
):
    """Upgrade a contract to a newer ODCS apiVersion as a new draft version.

    The source passes the read gate of ``GET /data-contracts/{id}``: one the
    caller can't read is answered as a missing one (``contract_not_found``, 404).

    Body: {targetApiVersion (required), changeSummary?, versionBump? (major|minor|patch),
    newVersion?}. The new draft enters the normal review lifecycle.

    The answer is the new draft plus ``upgradeWarnings``: coded warnings
    (``{code, message, params}``), e.g. ``odcs_upgrade_preexisting_errors`` when
    the source's document already had schema errors the draft keeps. Errors the
    upgrade would introduce refuse it (``odcs_upgrade_invalid``).
    """
    target_api_version = body.get('targetApiVersion') or body.get('target_api_version')
    if not target_api_version:
        raise HTTPException(status_code=400, detail={
            'code': 'odcs_upgrade_target_required',
            'message': "targetApiVersion is required", 'params': {},
        })
    change_summary = body.get('changeSummary') or body.get('change_summary')
    version_bump = body.get('versionBump') or body.get('version_bump') or 'minor'
    new_version = body.get('newVersion') or body.get('new_version')

    # Coded warnings of the upgrade (the source's own schema errors, kept)
    warnings: list = []
    try:
        source = data_contract_repo.get(db, id=contract_id)
        if source is None or not manager.can_read_contract(db, source, **scope):
            raise ContractNotFoundError(contract_id)
        new_contract = manager.upgrade_contract_version(
            db=db,
            contract_id=contract_id,
            target_api_version=target_api_version,
            change_summary=change_summary,
            current_user=current_user.username if current_user else None,
            version_bump=version_bump,
            new_version=new_version,
            warnings=warnings,
        )

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="data-contracts",
            action="UPGRADE_ODCS_VERSION",
            success=True,
            details={
                "source_contract_id": contract_id,
                "new_contract_id": new_contract.id,
                "target_api_version": target_api_version,
                "new_version": new_contract.version,
                "warnings": [w['code'] for w in warnings],
            }
        )

        from src.models.data_contracts_api import DataContractRead
        result = DataContractRead.model_validate(new_contract, from_attributes=True).model_dump()
        result['upgradeWarnings'] = warnings
        return result

    except CodedValueError as e:
        # Its code and parameters, so the dialog says it in the user's language
        logger.info("Refused upgrade of contract %s: %s", contract_id, e)
        status = 404 if isinstance(e, ContractNotFoundError) else 400
        raise HTTPException(status_code=status, detail={
            'code': e.code, 'message': str(e), 'params': e.params,
        }) from e
    except ValueError:
        # Any other refusal: logged, never sent (its text may hold stored data)
        logger.warning("Validation error upgrading contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=400, detail="Failed to upgrade contract")
    except HTTPException:
        raise
    except Exception:
        logger.error("Error upgrading contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to upgrade contract")


@router.post('/data-contracts/compare', response_model=dict)
async def compare_contract_versions(
    body: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY))
):
    """Analyze changes between two contract versions and recommend version bump."""
    old_contract = body.get('old_contract')
    new_contract = body.get('new_contract')

    if not old_contract or not new_contract:
        raise HTTPException(status_code=400, detail="Both old_contract and new_contract are required")

    try:
        # Business logic now in manager
        return manager.compare_contracts(
            old_contract=old_contract,
            new_contract=new_contract
        )
    except ValueError as e:
        logger.error("Validation error comparing contracts: %s", e)
        raise HTTPException(status_code=400, detail="Invalid contract data for comparison")
    except Exception as e:
        logger.error("Error comparing contracts", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to compare contracts")


@router.get('/data-contracts/{contract_id}/version-history', response_model=dict)
async def get_contract_version_history(
    contract_id: str,
    db: DBSessionDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
    scope: dict = Depends(contract_read_scope),
):
    """Get version history lineage for a contract with parent-child relationships.

    The parent, children and siblings follow the same read rule as the list.
    """
    try:
        from src.models.data_contracts_api import DataContractRead

        # Business logic now in manager
        history = manager.get_version_history(db=db, contract_id=contract_id)
        parent = history["parent"]
        if parent is not None and not manager.can_read_contract(db, parent, **scope):
            history["parent"] = None
        for key in ("children", "siblings"):
            history[key] = manager.readable_contracts(db, history[key], **scope)

        # Convert database objects to API models. `from_attributes=True` is required
        # so Pydantic v2 propagates ORM-attribute validation into nested config models
        # (servers, schema, team, etc.); without it the response serialization fails
        # for any populated nested relationship (see issue #455).
        return {
            "current": DataContractRead.model_validate(history["current"], from_attributes=True).model_dump(),
            "parent": DataContractRead.model_validate(history["parent"], from_attributes=True).model_dump() if history["parent"] else None,
            "children": [DataContractRead.model_validate(c, from_attributes=True).model_dump() for c in history["children"]],
            "siblings": [DataContractRead.model_validate(s, from_attributes=True).model_dump() for s in history["siblings"]]
        }
    except ValueError as e:
        logger.error("Validation error fetching version history for %s: %s", contract_id, e)
        raise HTTPException(status_code=404, detail="Contract not found")
    except Exception as e:
        logger.error("Error fetching version history for %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch version history")


@router.get('/data-contracts/{contract_id}/import-team-members', response_model=list)
async def get_team_members_for_import(
    contract_id: str,
    team_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Get team members formatted for import into contract ODCS team array.
    
    Route handler: parses parameters, audits request, delegates to manager, returns response.
    All business logic is in the manager.
    """
    success = False
    members = []
    try:
        # Delegate business logic to manager
        members = manager.get_team_members_for_import(
            db=db,
            contract_id=contract_id,
            team_id=team_id,
            current_user=current_user.username if current_user else None
        )
        
        success = True
        return members
        
    except ValueError as e:
        logger.error("Validation error fetching team members for contract %s: %s", contract_id, e)
        raise HTTPException(status_code=404, detail="Contract or team not found")
    except Exception as e:
        logger.error("Error fetching team members for import for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch team members for import")
    finally:
        # Audit the action
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='GET_TEAM_MEMBERS_FOR_IMPORT',
            success=success,
            details={"contract_id": contract_id, "team_id": team_id, "member_count": len(members)}
        )


# ===== Personal Draft Endpoints =====

@router.post('/data-contracts/{contract_id}/clone-for-editing', response_model=dict, status_code=201)
async def clone_contract_for_editing(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE)),
    scope: dict = Depends(contract_read_scope),
):
    """Clone a contract to create a personal draft for editing.
    
    The parent passes the read gate of ``GET /data-contracts/{id}``: one the caller
    can't read answers the same 404 as a missing one, and nothing is cloned (#2003).
    The refused attempt is audited as a failed clone.
    Creates a personal draft that is only visible to the owner.
    The draft version is set to "{parent_version}-draft" as a placeholder.
    The user can edit the draft and then commit it with a final version.
    """
    success = False
    response_status_code = 201
    
    try:
        # The parent, through the read gate of the contract's GET (readable_contract)
        parent = data_contract_repo.get(db, id=contract_id)
        if parent is None or not manager.can_read_contract(db, parent, **scope):
            raise HTTPException(status_code=404, detail="Contract not found")
        
        # Create personal draft with placeholder version
        placeholder_version = f"{parent.version}-draft"
        
        new_contract = manager.clone_contract_for_new_version(
            db=db,
            contract_id=contract_id,
            new_version=placeholder_version,
            change_summary=None,
            current_user=current_user.username if current_user else None,
            as_personal_draft=True
        )
        
        success = True
        return {
            "id": new_contract.id,
            "name": new_contract.name,
            "version": new_contract.version,
            "status": new_contract.status,
            "draft_owner_id": new_contract.draft_owner_id,
            "parent_contract_id": new_contract.parent_contract_id,
            "message": "Personal draft created. Edit and commit when ready."
        }
        
    except HTTPException as e:
        response_status_code = e.status_code
        raise
    except ValueError as e:
        response_status_code = 400
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        response_status_code = 500
        logger.error("Error creating personal draft from contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create personal draft")
    finally:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='CLONE_FOR_EDITING',
            success=success,
            details={"contract_id": contract_id}
        )


@router.get('/data-contracts/{contract_id}/diff-from-parent', response_model=dict)
async def get_diff_from_parent(
    contract_id: str,
    db: DBSessionDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    scope: dict = Depends(contract_read_scope),
    _contract: DataContractDb = Depends(readable_contract),
):
    """Compare a contract to its parent and get version suggestion.
    
    Returns the diff analysis and a suggested version bump based on
    the changes detected between the contract and its parent. A parent the
    caller can't read answers the same 404 as an unreadable contract, as the
    diff shows the parent's content (#2003).
    """
    try:
        parent_id = getattr(_contract, 'parent_contract_id', None)
        parent = data_contract_repo.get(db, id=parent_id) if parent_id else None
        if parent is not None and not manager.can_read_contract(db, parent, **scope):
            raise HTTPException(status_code=404, detail="Contract not found")
        result = manager.get_diff_from_parent(db=db, contract_id=contract_id)
        return result

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Error getting diff from parent for contract %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get diff from parent")


@router.post('/data-contracts/{contract_id}/commit', response_model=dict)
async def commit_personal_draft(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    body: dict = Body(...),
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Commit a personal draft to team/project visibility.
    
    This promotes a personal draft from tier 1 (only owner can see) to
    tier 2 (team/project members can see).
    
    Request body:
    - new_version: Final semantic version (e.g., "1.1.0")
    - change_summary: Summary of changes in this version
    """
    success = False
    
    try:
        new_version = body.get('new_version')
        change_summary = body.get('change_summary')
        
        # Coded 400s the dialog translates (#1984)
        if not isinstance(new_version, str) or not new_version.strip():
            raise HTTPException(status_code=400, detail={
                "code": "new_version_required",
                "message": "new_version is required",
            })
        if not isinstance(change_summary, str) or not change_summary.strip():
            raise HTTPException(status_code=400, detail={
                "code": "change_summary_required",
                "message": "change_summary is required",
            })
        
        result = manager.commit_personal_draft(
            db=db,
            draft_id=contract_id,
            new_version=new_version,
            change_summary=change_summary,
            current_user=current_user.username if current_user else None,
            caller_email=current_user.email if current_user else None,
        )

        success = True
        return {
            "id": result.id,
            "name": result.name,
            "version": result.version,
            "status": result.status,
            "message": "Draft committed successfully. Now visible to team."
        }
        
    except HTTPException:
        raise
    except PersonalDraftNotInDraftError as e:
        # A stamped contract that left draft (#2002): coded, nothing changed
        raise HTTPException(status_code=409, detail=str(e)) from e
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Error committing personal draft %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to commit draft")
    finally:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='COMMIT_PERSONAL_DRAFT',
            success=success,
            details={"contract_id": contract_id, "new_version": body.get('new_version')}
        )


@router.delete('/data-contracts/{contract_id}/discard', response_model=dict)
async def discard_personal_draft(
    contract_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: DataContractsManager = Depends(get_data_contracts_manager),
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    """Discard a personal draft (delete it and all child entities).
    
    Only the draft owner can discard their personal draft.
    """
    success = False
    
    try:
        manager.discard_personal_draft(
            db=db,
            draft_id=contract_id,
            current_user=current_user.username if current_user else None,
            caller_email=current_user.email if current_user else None,
        )

        success = True
        return {"message": "Personal draft discarded successfully"}
        
    except PersonalDraftNotInDraftError as e:
        # A stamped contract that left draft (#2002): coded, nothing changed
        raise HTTPException(status_code=409, detail=str(e)) from e
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Error discarding personal draft %s", contract_id, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to discard draft")
    finally:
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'anonymous',
            ip_address=request.client.host if request.client else None,
            feature='data-contracts',
            action='DISCARD_PERSONAL_DRAFT',
            success=success,
            details={"contract_id": contract_id}
        )


# ===== ODCS v3.1.0: Schema-Level Relationship CRUD =====

def _relationship_db_to_dict(rel) -> dict:
    """Convert a relationship DB row to an API-friendly dict."""
    to_val = rel.to_value
    try:
        to_val = json.loads(rel.to_value)
    except (json.JSONDecodeError, TypeError):
        pass
    result = {
        'id': rel.id,
        'stableId': rel.stable_id,  # the ODCS id (v3.2.0); `id` is the row id
        'type': rel.relationship_type,
        'to': to_val,
    }
    if hasattr(rel, 'from_value'):
        from_val = rel.from_value
        try:
            from_val = json.loads(rel.from_value)
        except (json.JSONDecodeError, TypeError):
            pass
        result['from'] = from_val
    if hasattr(rel, 'schema_object_id'):
        result['schema_object_id'] = rel.schema_object_id
    if hasattr(rel, 'property_id'):
        result['property_id'] = rel.property_id
    if rel.custom_properties_json:
        try:
            result['customProperties'] = json.loads(rel.custom_properties_json)
        except (json.JSONDecodeError, TypeError):
            pass
    return result


@router.get('/data-contracts/{contract_id}/schemas/{schema_id}/relationships', response_model=List[dict])
async def list_schema_relationships(
    contract_id: str,
    schema_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    schema_obj = db.query(SchemaObjectDb).filter(
        SchemaObjectDb.id == schema_id,
        SchemaObjectDb.contract_id == contract_id
    ).first()
    if not schema_obj:
        raise HTTPException(404, "Schema object not found")
    rels = db.query(SchemaObjectRelationshipDb).filter(
        SchemaObjectRelationshipDb.schema_object_id == schema_id
    ).all()
    return [_relationship_db_to_dict(r) for r in rels]


@router.post('/data-contracts/{contract_id}/schemas/{schema_id}/relationships', response_model=dict, status_code=201)
async def create_schema_relationship(
    contract_id: str,
    schema_id: str,
    body: dict = Body(...),
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    schema_obj = db.query(SchemaObjectDb).filter(
        SchemaObjectDb.id == schema_id,
        SchemaObjectDb.contract_id == contract_id
    ).first()
    if not schema_obj:
        raise HTTPException(404, "Schema object not found")

    from_val = body.get('from', '')
    to_val = body.get('to', '')
    rel = SchemaObjectRelationshipDb(
        id=str(uuid4()),
        schema_object_id=schema_id,
        relationship_type=body.get('type', 'foreignKey'),
        from_value=json.dumps(from_val) if isinstance(from_val, list) else str(from_val),
        to_value=json.dumps(to_val) if isinstance(to_val, list) else str(to_val),
        custom_properties_json=json.dumps(body['customProperties']) if body.get('customProperties') else None,
    )
    db.add(rel)
    db.commit()
    db.refresh(rel)
    return _relationship_db_to_dict(rel)


@router.put('/data-contracts/{contract_id}/schemas/{schema_id}/relationships/{rel_id}', response_model=dict)
async def update_schema_relationship(
    contract_id: str,
    schema_id: str,
    rel_id: str,
    body: dict = Body(...),
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    rel = db.query(SchemaObjectRelationshipDb).filter(
        SchemaObjectRelationshipDb.id == rel_id,
        SchemaObjectRelationshipDb.schema_object_id == schema_id
    ).first()
    if not rel:
        raise HTTPException(404, "Relationship not found")

    if 'type' in body:
        rel.relationship_type = body['type']
    if 'from' in body:
        from_val = body['from']
        rel.from_value = json.dumps(from_val) if isinstance(from_val, list) else str(from_val)
    if 'to' in body:
        to_val = body['to']
        rel.to_value = json.dumps(to_val) if isinstance(to_val, list) else str(to_val)
    if 'customProperties' in body:
        rel.custom_properties_json = json.dumps(body['customProperties']) if body['customProperties'] else None

    db.commit()
    db.refresh(rel)
    return _relationship_db_to_dict(rel)


@router.delete('/data-contracts/{contract_id}/schemas/{schema_id}/relationships/{rel_id}', status_code=204)
async def delete_schema_relationship(
    contract_id: str,
    schema_id: str,
    rel_id: str,
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    deleted = db.query(SchemaObjectRelationshipDb).filter(
        SchemaObjectRelationshipDb.id == rel_id,
        SchemaObjectRelationshipDb.schema_object_id == schema_id
    ).delete()
    if not deleted:
        raise HTTPException(404, "Relationship not found")
    db.commit()


# ===== ODCS v3.1.0: Property-Level Relationship CRUD =====

@router.get('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{prop_id}/relationships', response_model=List[dict])
async def list_property_relationships(
    contract_id: str,
    schema_id: str,
    prop_id: str,
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    prop = db.query(SchemaPropertyDb).join(
        SchemaObjectDb, SchemaPropertyDb.object_id == SchemaObjectDb.id
    ).filter(
        SchemaPropertyDb.id == prop_id,
        SchemaPropertyDb.object_id == schema_id,
        SchemaObjectDb.contract_id == contract_id,
    ).first()
    if not prop:
        raise HTTPException(404, "Property not found")
    rels = db.query(SchemaPropertyRelationshipDb).filter(
        SchemaPropertyRelationshipDb.property_id == prop_id
    ).all()
    return [_relationship_db_to_dict(r) for r in rels]


@router.post('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{prop_id}/relationships', response_model=dict, status_code=201)
async def create_property_relationship(
    contract_id: str,
    schema_id: str,
    prop_id: str,
    body: dict = Body(...),
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    prop = db.query(SchemaPropertyDb).filter(
        SchemaPropertyDb.id == prop_id,
        SchemaPropertyDb.object_id == schema_id
    ).first()
    if not prop:
        raise HTTPException(404, "Property not found")

    to_val = body.get('to', '')
    rel = SchemaPropertyRelationshipDb(
        id=str(uuid4()),
        property_id=prop_id,
        relationship_type=body.get('type', 'foreignKey'),
        to_value=json.dumps(to_val) if isinstance(to_val, list) else str(to_val),
        custom_properties_json=json.dumps(body['customProperties']) if body.get('customProperties') else None,
    )
    db.add(rel)
    db.commit()
    db.refresh(rel)
    return _relationship_db_to_dict(rel)


@router.put('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{prop_id}/relationships/{rel_id}', response_model=dict)
async def update_property_relationship(
    contract_id: str,
    schema_id: str,
    prop_id: str,
    rel_id: str,
    body: dict = Body(...),
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    rel = db.query(SchemaPropertyRelationshipDb).filter(
        SchemaPropertyRelationshipDb.id == rel_id,
        SchemaPropertyRelationshipDb.property_id == prop_id
    ).first()
    if not rel:
        raise HTTPException(404, "Relationship not found")

    if 'type' in body:
        rel.relationship_type = body['type']
    if 'to' in body:
        to_val = body['to']
        rel.to_value = json.dumps(to_val) if isinstance(to_val, list) else str(to_val)
    if 'customProperties' in body:
        rel.custom_properties_json = json.dumps(body['customProperties']) if body['customProperties'] else None

    db.commit()
    db.refresh(rel)
    return _relationship_db_to_dict(rel)


@router.delete('/data-contracts/{contract_id}/schemas/{schema_id}/properties/{prop_id}/relationships/{rel_id}', status_code=204)
async def delete_property_relationship(
    contract_id: str,
    schema_id: str,
    prop_id: str,
    rel_id: str,
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    deleted = db.query(SchemaPropertyRelationshipDb).filter(
        SchemaPropertyRelationshipDb.id == rel_id,
        SchemaPropertyRelationshipDb.property_id == prop_id
    ).delete()
    if not deleted:
        raise HTTPException(404, "Relationship not found")
    db.commit()


# ===== ODCS v3.1.0: Team Metadata =====

@router.get('/data-contracts/{contract_id}/team-metadata', response_model=dict)
async def get_team_metadata(
    contract_id: str,
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_ONLY)),
    _contract: DataContractDb = Depends(readable_contract),
):
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(404, "Contract not found")

    meta = db.query(DataContractTeamMetadataDb).filter(
        DataContractTeamMetadataDb.contract_id == contract_id
    ).first()
    if not meta:
        return {'contract_id': contract_id, 'name': None, 'description': None}

    result = {
        'id': meta.id,
        'contract_id': meta.contract_id,
        'stable_id': meta.stable_id,
        'name': meta.name,
        'description': meta.description,
    }
    if meta.tags_json:
        try:
            result['tags'] = json.loads(meta.tags_json)
        except (json.JSONDecodeError, TypeError):
            result['tags'] = None
    if meta.custom_properties_json:
        try:
            result['customProperties'] = json.loads(meta.custom_properties_json)
        except (json.JSONDecodeError, TypeError):
            result['customProperties'] = None
    if meta.authoritative_definitions_json:
        try:
            result['authoritativeDefinitions'] = json.loads(meta.authoritative_definitions_json)
        except (json.JSONDecodeError, TypeError):
            result['authoritativeDefinitions'] = None
    return result


@router.put('/data-contracts/{contract_id}/team-metadata', response_model=dict)
async def update_team_metadata(
    contract_id: str,
    body: dict = Body(...),
    db: DBSessionDep = None,
    _: bool = Depends(PermissionChecker('data-contracts', FeatureAccessLevel.READ_WRITE))
):
    contract = data_contract_repo.get(db, id=contract_id)
    if not contract:
        raise HTTPException(404, "Contract not found")

    meta = db.query(DataContractTeamMetadataDb).filter(
        DataContractTeamMetadataDb.contract_id == contract_id
    ).first()
    if not meta:
        meta = DataContractTeamMetadataDb(
            id=str(uuid4()),
            contract_id=contract_id,
        )
        db.add(meta)

    if 'name' in body:
        meta.name = body['name']
    if 'description' in body:
        meta.description = body['description']
    if 'tags' in body:
        meta.tags_json = json.dumps(body['tags']) if body['tags'] else None
    if 'customProperties' in body:
        meta.custom_properties_json = json.dumps(body['customProperties']) if body['customProperties'] else None
    if 'authoritativeDefinitions' in body:
        meta.authoritative_definitions_json = json.dumps(body['authoritativeDefinitions']) if body['authoritativeDefinitions'] else None

    db.commit()
    db.refresh(meta)

    result = {
        'id': meta.id,
        'contract_id': meta.contract_id,
        'stable_id': meta.stable_id,
        'name': meta.name,
        'description': meta.description,
    }
    if meta.tags_json:
        try:
            result['tags'] = json.loads(meta.tags_json)
        except (json.JSONDecodeError, TypeError):
            pass
    if meta.custom_properties_json:
        try:
            result['customProperties'] = json.loads(meta.custom_properties_json)
        except (json.JSONDecodeError, TypeError):
            pass
    if meta.authoritative_definitions_json:
        try:
            result['authoritativeDefinitions'] = json.loads(meta.authoritative_definitions_json)
        except (json.JSONDecodeError, TypeError):
            pass
    return result


def register_routes(app):
    """Register routes with the app"""
    app.include_router(router)
    logger.info("Data contract routes registered")
