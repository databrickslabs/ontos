"""
API routes for process workflows.

Provides CRUD operations for workflow definitions and execution management.
"""

import json
import threading
from typing import Any, Callable, Collection, Dict, List, Optional, Union
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from src.common.database import create_dedicated_session_factory, get_db, get_session_factory
from src.common.dependencies import DBSessionDep, AuditManagerDep, AuditCurrentUserDep, get_notifications_manager
from src.common.api_errors import CodedValueError
from src.common.authorization import (
    PermissionChecker,
    enforce_feature_permission,
    get_user_details_from_sdk,
    can_waive_separation_of_duties,
    is_ontos_admin,
    user_has_feature_level,
)
from src.common.features import FeatureAccessLevel
from src.common.manager_dependencies import get_auth_manager
from src.controller import access_agreements
from src.controller.authorization_manager import AuthorizationManager
from src.models.users import UserInfo
from src.models.notifications import Notification
from src.common.workflow_approvals import (
    add_decided_by_users, execution_approvals, has_decided, is_handled, open_approval_ids,
    open_execution_approvals,
)
from src.common.logging import get_logger
from src.common.timestamps import utc_now
from src.controller.workflows_manager import WorkflowsManager
from src.controller.notifications_manager import NotificationsManager
from src.common.workflow_executor import (
    ClarifyNotSupportedError, WorkflowExecutor, public_result_data,
)
from src.repositories.process_workflows_repository import (
    WorkflowBusinessRoleMissingError,
    process_workflow_repo,
    workflow_execution_repo,
)
from src.controller.workflows_manager import is_maturity_step
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.notifications import NotificationDb
from src.db_models.process_workflows import WorkflowStepDb
from src.models.process_workflows import (
    ExecutionStatus,
    ProcessWorkflow,
    ProcessWorkflowCreate,
    ProcessWorkflowUpdate,
    WorkflowScope,
    WorkflowExecution,
    WorkflowListResponse,
    WorkflowExecutionListResponse,
    WorkflowValidationIssue,
    WorkflowValidationResult,
    StepTypeSchema,
    TemplateVarsResponse,
    TriggerContext,
    TriggerType,
    EntityType,
    WorkflowType,
)

logger = get_logger(__name__)

# A parameter the caller didn't pass: look it up (``None`` is a value there)
_LOOKUP = object()

router = APIRouter(prefix="/api/workflows", tags=["Process Workflows"])


def get_workflows_manager(db: Session = Depends(get_db)) -> WorkflowsManager:
    """Get WorkflowsManager instance.

    It gets the trigger/entity map, so saving a pair no code fires is refused.
    """
    return WorkflowsManager(db, trigger_entity_types=_TRIGGER_ENTITY_TYPES)


def get_workflow_executor(db: Session = Depends(get_db)) -> WorkflowExecutor:
    """Get WorkflowExecutor instance."""
    return WorkflowExecutor(db)


class MaturityStepPermissionError(CodedValueError):
    """Saving or starting a workflow with an evaluate_asset_maturity step needs Settings write."""
    code = 'workflow_step_requires_settings_write'


def _require_settings_write_for_maturity_steps(
    steps, auth_manager, current_user, request: Request,
) -> None:
    """An ``evaluate_asset_maturity`` step starts a bulk maturity run (#1414), which
    ``POST /api/maturity-evaluations/assets`` allows with Settings read/write only. So
    saving, activating, running or retrying a workflow with that step needs it too.

    Scheduled runs have no acting user; they run workflows saved by users who had
    that access.
    """
    if not any(is_maturity_step(step) for step in steps or []):
        return
    if user_has_feature_level(
        auth_manager, current_user, 'settings', FeatureAccessLevel.READ_WRITE, request,
    ):
        return
    error = MaturityStepPermissionError(
        "This workflow runs the asset maturity evaluation; saving, activating or running "
        "it requires write access to Settings",
        stepType='evaluate_asset_maturity', feature='settings',
    )
    raise HTTPException(status_code=403, detail=str(error)) from error


@router.get("", response_model=WorkflowListResponse)
async def list_workflows(
    request: Request,
    is_active: Optional[bool] = Query(None, description="Filter by active status"),
    workflow_type: Optional[str] = Query(None, description="Filter by workflow_type: process | approval"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> WorkflowListResponse:
    """List all process workflows (or approval workflows when workflow_type=approval).

    Admin-only enumeration (``settings:READ_ONLY``). End users MUST NOT
    use this endpoint — the full payload includes every step's ``config``
    which can carry webhook URLs, script content, internal recipient
    lists, and other implementation detail that shouldn't leak.

    For end-user wizard flows use:
      - ``GET /api/workflows/for-trigger/{trigger_type}`` — per-trigger
        dispatch via ``WIZARD_PERMISSION_DISPATCH`` (PR A).
      - ``GET /api/workflows/{workflow_id}`` — when the workflow is an
        approval workflow, dispatched on its trigger; otherwise still
        ``settings:READ_ONLY``.
    """
    wf_type = WorkflowType(workflow_type) if workflow_type in ('process', 'approval') else None
    workflows = manager.list_workflows(is_active=is_active, workflow_type=wf_type)
    return WorkflowListResponse(workflows=workflows, total=len(workflows))


@router.get("/step-types", response_model=List[StepTypeSchema])
async def get_step_types(
    request: Request,
    manager: WorkflowsManager = Depends(get_workflows_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> List[StepTypeSchema]:
    """Get schemas for all available step types."""
    return manager.get_step_type_schemas()


# ---------------------------------------------------------------------------
# Trigger-type catalog
# ---------------------------------------------------------------------------
#
# Returns a UI-friendly catalog of every TriggerType enum member so the
# workflow-authoring form can:
#   1. Render human-readable labels (no more raw enum values in the picker).
#   2. Group triggers (lifecycle / request_flow / validation_gates /
#      system_scheduled).
#   3. Show approval (for_*) vs process (on_* / before_* / scheduled / manual)
#      based on the workflow being authored.
#   4. Pre-populate the entity_types multiselect with the entity types each
#      trigger is wired for in the backend.
#
# Wire-format contract: every TriggerType member appears exactly once.
# `value` is the raw enum string (used as the FK in stored trigger configs).
# Labels here are the canonical source of truth; the FE getTriggerLabel()
# helper mirrors them so existing labels keep working if the endpoint is
# unavailable.
#
# entity_types mapping mirrors SUPPORTED_TRIGGER_ENTITY_MAP in the FE
# (src/frontend/src/lib/workflow-labels.ts) — keep them in sync. An empty
# list means "any entity type" (manual, scheduled, on_first_access).

_TRIGGER_LABELS: Dict[str, str] = {
    "for_subscribe": "When a user subscribes",
    "on_subscribe": "After a subscription is created",
    "for_request_access": "When a user requests access",
    "on_request_access": "After an access request is submitted",
    "for_request_review": "When a user requests review",
    "on_request_review": "After a review request is submitted",
    "for_request_publish": "When a user requests publish",
    "on_request_publish": "After a publish request is submitted",
    "on_request_deploy": "After a deploy request is submitted",
    "for_request_certify": "When a user requests certification",
    "on_request_certify": "After a certification request is submitted",
    "for_request_status_change": "When a user requests status change",
    "on_request_status_change": "After a status change request is submitted",
    "on_request_definition_change": "After a definition change request is submitted",
    "for_approval_response": "Approval response dialog",
    "before_create": "Before entity is created (validation)",
    "before_update": "Before entity is updated (validation)",
    "before_status_change": "Before status changes (validation)",
    "before_publish": "Before entity is published (gate)",
    "on_create": "After entity is created",
    "on_update": "After entity is updated",
    "on_delete": "After entity is deleted",
    "on_status_change": "After status changes",
    "on_publish": "After entity is published",
    "on_unpublish": "After entity is unpublished",
    "on_revoke": "After access is revoked",
    "on_expiring": "When access is about to expire",
    "on_first_access": "First time a user accesses (consent)",
    "on_unsubscribe": "After a user unsubscribes",
    "on_job_success": "After a background job succeeds",
    "on_job_failure": "After a background job fails",
    "scheduled": "On a schedule (cron)",
    # Fallbacks for enum members that are not part of the user-approved table.
    # These keep the catalog 1:1 with the enum without expanding the table.
    "manual": "Manually triggered",
    "on_certify": "After entity is certified",
    "on_decertify": "After entity is decertified",
}

# Group assignment per the design brief. Anything not listed falls back to
# "lifecycle" for process workflows.
_TRIGGER_GROUPS_REQUEST_FLOW = {
    "for_subscribe", "for_request_access", "for_request_review",
    "for_request_publish", "for_request_certify",
    "for_request_status_change", "for_approval_response",
    "on_subscribe", "on_unsubscribe",
    "on_request_access", "on_request_review", "on_request_publish", "on_request_deploy",
    "on_request_certify", "on_request_status_change", "on_request_definition_change",
    "on_revoke", "on_expiring", "on_first_access",
}
_TRIGGER_GROUPS_LIFECYCLE = {
    "on_create", "on_update", "on_delete", "on_status_change",
    "on_publish", "on_unpublish",
    # on_certify / on_decertify are lifecycle in spirit — they describe an
    # entity transitioning state, not a request flow.
    "on_certify", "on_decertify",
}
_TRIGGER_GROUPS_VALIDATION = {
    "before_create", "before_update", "before_status_change", "before_publish",
}
_TRIGGER_GROUPS_SYSTEM_SCHEDULED = {
    "on_job_success", "on_job_failure", "scheduled", "manual",
}

# Entity types each trigger CAN fire for, derived from the dispatch sites in
# src/backend/src/common/workflow_triggers.py and the existing FE map
# (SUPPORTED_TRIGGER_ENTITY_MAP). Empty list = "any entity" (no constraint).
_TRIGGER_ENTITY_TYPES: Dict[str, List[str]] = {
    # CRUD / lifecycle
    "on_create": ["catalog", "schema", "table", "data_contract", "data_product", "domain"],
    "on_update": ["data_contract", "data_product", "domain"],
    "on_delete": ["data_contract", "data_product", "domain"],
    "on_status_change": ["data_contract", "data_product", "data_asset_review", "ontology_concept"],
    "on_publish": ["data_contract", "data_product"],
    "on_unpublish": ["data_contract", "data_product"],
    "on_certify": ["data_contract", "data_product"],
    "on_decertify": ["data_contract", "data_product"],
    # maturity_evaluator; table, view and metric view assets fire as their UC type
    "on_maturity_change": ["data_contract", "data_product", "table", "view", "metric_view"],
    # Validation gates
    "before_create": ["catalog", "schema", "table"],
    "before_update": ["data_contract"],
    "before_status_change": ["data_contract", "data_product"],
    "before_publish": ["data_contract", "data_product"],
    # Request flow — process side
    "on_request_review": ["data_contract", "data_product", "data_asset_review", "metadata_generation_run", "access_policy", "authority_relation"],
    "on_request_access": ["access_grant", "project", "role"],
    "on_request_publish": ["data_contract", "data_product"],
    "on_request_deploy": ["data_contract"],
    "on_request_definition_change": ["metric_view"],
    "on_request_certify": ["data_contract", "data_product"],
    # Concept curation: ontology_concept = single-concept Request Revision / review
    # ping-pong (P2). concept_changeset (bulk RDF upload gate, P3) is intentionally
    # NOT selectable — Scenario D (2026-08-18) disabled the gate; all file uploads
    # land as Draft and follow per-concept review. Re-add if gating is re-opened.
    "on_request_status_change": ["data_product", "data_contract", "ontology_concept"],
    "on_subscribe": ["subscription", "data_product", "data_contract"],
    "on_unsubscribe": ["subscription", "data_product", "data_contract"],
    "on_revoke": ["access_grant"],
    "on_expiring": ["access_grant"],
    "on_first_access": ["user"],
    # Request flow — approval (for_*) side. These mirror the matching on_*
    # trigger's entity scope so the wizard targets the same kinds of objects.
    "for_subscribe": ["data_product", "data_contract"],
    "for_request_access": ["access_grant", "project", "role"],
    "for_request_review": ["data_contract", "data_product", "data_asset_review", "metadata_generation_run"],
    "for_request_publish": ["data_contract", "data_product"],
    "for_request_certify": ["data_contract", "data_product"],
    # concept_changeset dropped here too — Scenario D disabled the bulk-upload gate.
    "for_request_status_change": ["data_product", "ontology_concept"],
    "for_approval_response": [],  # system trigger — any entity
    # Background jobs
    "on_job_success": ["job"],
    "on_job_failure": ["job"],
    # Scheduled / manual — no entity binding
    "scheduled": [],
    "manual": [],
}


def _trigger_group(value: str) -> str:
    if value in _TRIGGER_GROUPS_REQUEST_FLOW:
        return "request_flow"
    if value in _TRIGGER_GROUPS_VALIDATION:
        return "validation_gates"
    if value in _TRIGGER_GROUPS_SYSTEM_SCHEDULED:
        return "system_scheduled"
    if value in _TRIGGER_GROUPS_LIFECYCLE:
        return "lifecycle"
    # Safe fallback — should never hit if mappings stay in sync with the enum.
    return "lifecycle"


@router.get("/trigger-types", response_model=List[Dict[str, Any]])
async def get_trigger_types(
    request: Request,
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> List[Dict[str, Any]]:
    """Get the UI catalog of all trigger types.

    Returns one entry per TriggerType enum member with the metadata the
    workflow-authoring picker needs (label, group, workflow_type,
    entity_types). See module-level comments for the contract.
    """
    out: List[Dict[str, Any]] = []
    for tt in TriggerType:
        value = tt.value
        workflow_type = "approval" if value.startswith("for_") else "process"
        out.append({
            "value": value,
            "label": _TRIGGER_LABELS.get(value, value.replace("_", " ").title()),
            "workflow_type": workflow_type,
            "entity_types": list(_TRIGGER_ENTITY_TYPES.get(value, [])),
            "group": _trigger_group(value),
        })
    return out


@router.get("/template-vars", response_model=TemplateVarsResponse)
async def get_template_vars(
    request: Request,
    trigger: TriggerType = Query(..., description="Trigger type the workflow listens for"),
    entity_type: EntityType = Query(..., description="Entity type the trigger targets"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    _: bool = Depends(PermissionChecker('settings', FeatureAccessLevel.READ_ONLY)),
) -> TemplateVarsResponse:
    """Return ``${...}`` variables available for a given (trigger, entity_type).

    Powers the workflow designer's webhook-template-variable inspector
    panel. Returns groups of descriptors (entity, flat) so the UI can
    render an organized side panel next to the body_template Textarea.
    Combinations without a curated registry entry return an empty
    ``groups`` list rather than 404 so the UI can show a friendly
    "no descriptors yet" state.
    """
    return manager.get_template_vars(trigger, entity_type)


def _execution_error_code(error_message: Optional[str], step_runs) -> Dict[str, Any]:
    """The code of an execution's error, when it is a failed step's coded error.

    The execution keeps only the English text; the failed step run with the
    same text that carries ``error_code`` / ``error_params`` in its result data
    gives the code, so the UI can show the error in the user's language.
    """
    if not error_message:
        return {}
    for run in reversed(list(step_runs or [])):
        if run.passed or run.error_message != error_message or not run.result_data:
            continue
        try:
            data = run.result_data
            if isinstance(data, str):
                data = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            continue
        code = data.get('error_code') if isinstance(data, dict) else None
        if isinstance(code, str):
            params = data.get('error_params')
            return {'error_code': code, 'error_params': params if isinstance(params, dict) else {}}
    return {}


@router.get("/executions", response_model=WorkflowExecutionListResponse)
async def list_executions(
    request: Request,
    db: DBSessionDep,
    workflow_id: Optional[str] = Query(None, description="Filter by workflow ID"),
    status: Optional[str] = Query(None, description="Filter by status"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> WorkflowExecutionListResponse:
    """List workflow executions."""
    if workflow_id:
        executions = workflow_execution_repo.list_for_workflow(
            db, workflow_id, limit=limit, offset=offset
        )
    else:
        executions = workflow_execution_repo.list_all(
            db, status=status, limit=limit, offset=offset
        )
    
    # Convert to response models
    result = []
    for exe in executions:
        workflow = exe.workflow
        workflow_name = workflow.name if workflow else None
        
        # Extract entity info from trigger_context
        entity_type = None
        entity_id = None
        entity_name = None
        if exe.trigger_context:
            try:
                tc = json.loads(exe.trigger_context) if isinstance(exe.trigger_context, str) else exe.trigger_context
                entity_type = tc.get('entity_type')
                entity_id = tc.get('entity_id')
                entity_name = tc.get('entity_name')
            except (json.JSONDecodeError, TypeError):
                pass
        
        # Resolve current step name from workflow definition
        current_step_name = None
        if exe.current_step_id and workflow and workflow.steps:
            try:
                # workflow.steps is a relationship to WorkflowStepDb objects
                # current_step_id stores the step_id (slug), not the UUID id
                for step in workflow.steps:
                    if step.step_id == exe.current_step_id:
                        current_step_name = step.name or exe.current_step_id
                        break
            except Exception:
                pass
        
        result.append(WorkflowExecution(
            id=exe.id,
            workflow_id=exe.workflow_id,
            status=exe.status,
            current_step_id=exe.current_step_id,
            current_step_name=current_step_name,
            success_count=exe.success_count,
            failure_count=exe.failure_count,
            error_message=exe.error_message,
            # step_executions are loaded with the executions
            **_execution_error_code(exe.error_message, exe.step_executions),
            started_at=exe.started_at,
            finished_at=exe.finished_at,
            triggered_by=exe.triggered_by,
            workflow_name=workflow_name,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
        ))
    
    return WorkflowExecutionListResponse(executions=result, total=len(result))


@router.get("/compliance-policies")
async def list_compliance_policies_for_workflows(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('compliance', FeatureAccessLevel.READ_ONLY)),
) -> List[Dict[str, Any]]:
    """List active compliance policies for workflow designer selection.
    
    Returns simplified policy objects for use in the policy_check step type selector.
    """
    policies = db.query(CompliancePolicyDb).filter(
        CompliancePolicyDb.is_active == True
    ).order_by(CompliancePolicyDb.name).all()
    
    return [
        {
            "id": p.id,
            "name": p.name,
            "slug": p.slug,
            "description": p.description,
            "category": p.category,
            "severity": p.severity,
        }
        for p in policies
    ]


@router.get("/roles")
async def list_roles_for_workflows(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> List[Dict[str, Any]]:
    """List roles available for workflow approver/recipient selection.

    Returns both app roles (RBAC) and business roles (governance) that are
    marked as approvers. Each role includes a 'source' field to distinguish
    between app and business roles.
    """
    from src.db_models.settings import AppRoleDb
    from src.db_models.business_roles import BusinessRoleDb

    # App roles (RBAC)
    app_roles = db.query(AppRoleDb).order_by(AppRoleDb.name).all()

    # Business roles marked as approvers
    business_roles = (
        db.query(BusinessRoleDb)
        .filter(BusinessRoleDb.is_approver.is_(True), BusinessRoleDb.status == "active")
        .order_by(BusinessRoleDb.name)
        .all()
    )

    result = []

    for r in app_roles:
        result.append({
            "id": str(r.id),
            "name": r.name,
            "description": r.description,
            "source": "app",
            "has_groups": bool(r.assigned_groups),
        })

    for r in business_roles:
        result.append({
            "id": f"business:{r.id}",
            "name": r.name,
            "description": r.description,
            "source": "business",
            "category": r.category,
        })

    return result


@router.get("/roles/{role_id}")
async def get_role_by_id(
    role_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> Dict[str, Any]:
    """Get a single role by UUID for display purposes."""
    from src.db_models.settings import AppRoleDb
    from src.db_models.business_roles import BusinessRoleDb

    # Check if it's a business role (prefixed with "business:")
    if role_id.startswith("business:"):
        br_id = role_id[len("business:"):]
        role = db.query(BusinessRoleDb).filter(BusinessRoleDb.id == br_id).first()
        if not role:
            raise HTTPException(status_code=404, detail="Business role not found")
        return {
            "id": f"business:{role.id}",
            "name": role.name,
            "description": role.description,
            "source": "business",
        }

    role = db.query(AppRoleDb).filter(AppRoleDb.id == role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    return {
        "id": str(role.id),
        "name": role.name,
        "description": role.description,
        "source": "app",
    }


# Plain ``def``: the SDK listing blocks, so FastAPI runs it in its threadpool instead of
# stalling the event loop (and every other request) for the duration of the UC call
@router.get("/http-connections")
def list_http_connections_for_workflows(
    request: Request,
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> List[Dict[str, Any]]:
    """List Unity Catalog HTTP connections for webhook step configuration.

    Returns HTTP-type connections that can be used with the webhook step type.
    These connections are pre-configured in Unity Catalog with credentials.
    """
    from src.common.workspace_client import get_obo_workspace_client
    from src.common.uc_connections import list_http_connections

    ws = get_obo_workspace_client(request)
    return list_http_connections(ws)


@router.get("/policy-usage/{policy_id}")
async def get_policy_workflow_usage(
    policy_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('compliance', FeatureAccessLevel.READ_ONLY)),
) -> Dict[str, Any]:
    """Get list of workflows that reference a specific compliance policy.
    
    Scans all workflow steps of type 'policy_check' that have this policy_id configured.
    """
    # Query workflow steps where step_type is 'policy_check' and config contains policy_id
    steps = db.query(WorkflowStepDb).filter(
        WorkflowStepDb.step_type == 'policy_check'
    ).all()
    
    # Filter steps that reference this policy
    workflow_ids = set()
    for step in steps:
        if step.config:
            try:
                config = json.loads(step.config) if isinstance(step.config, str) else step.config
                if config.get('policy_id') == policy_id:
                    workflow_ids.add(step.workflow_id)
            except (json.JSONDecodeError, TypeError):
                continue
    
    # Get workflow details
    workflows = []
    for wf_id in workflow_ids:
        wf = process_workflow_repo.get(db, wf_id)
        if wf:
            workflows.append({
                'id': wf.id,
                'name': wf.name,
                'is_active': wf.is_active,
            })
    
    return {
        'policy_id': policy_id,
        'workflow_count': len(workflows),
        'workflows': workflows,
    }


# App-known trigger types for GET /for-trigger/{trigger_type} (workflow looked up by trigger type, not name).
# All power the same ApprovalWizardDialog. 1:1 match with ON_* process triggers.
APP_ACTION_TRIGGER_TYPES = frozenset({
    TriggerType.FOR_APPROVAL_RESPONSE.value,
    TriggerType.FOR_SUBSCRIBE.value,
    TriggerType.FOR_REQUEST_REVIEW.value,
    TriggerType.FOR_REQUEST_ACCESS.value,
    TriggerType.FOR_REQUEST_PUBLISH.value,
    TriggerType.FOR_REQUEST_CERTIFY.value,
    TriggerType.FOR_REQUEST_STATUS_CHANGE.value,
})


# Per-trigger permission gate for wizard endpoints. Maps each app-action
# trigger to the FEATURE permission a user needs to interact with that
# wizard (look it up, start a session, advance steps).
#
# None = authenticated only (no feature permission required). Used for
# first-login onboarding screens that must work for users with zero
# feature permissions.
#
# Customers control who can run each wizard by adjusting role-feature
# permissions in the Settings UI — the same lever they already use for
# every other feature in Ontos. The mapping below describes the SEMANTIC
# IDENTITY of each wizard (which feature it belongs to), not customer
# policy.
#
# Background: previously every wizard endpoint required
# `settings:READ_ONLY` (or `data-contracts:READ_WRITE` on session POSTs),
# which gated wizards behind admin-style permissions even when the
# wizard's actual feature was something a Data Consumer could already
# touch (e.g. requesting access to a data product). Two customer incidents
# in May 2026 hit this: Data Consumers couldn't open the access-request
# wizard because they didn't have `settings` read.
WIZARD_PERMISSION_DISPATCH: Dict[str, Optional[tuple]] = {
    TriggerType.FOR_REQUEST_ACCESS.value:        ("access-grants",  FeatureAccessLevel.READ_ONLY),
    TriggerType.FOR_SUBSCRIBE.value:             ("data-products",  FeatureAccessLevel.READ_ONLY),
    TriggerType.FOR_REQUEST_REVIEW.value:        ("data-contracts", FeatureAccessLevel.READ_ONLY),
    TriggerType.FOR_REQUEST_PUBLISH.value:       ("data-products",  FeatureAccessLevel.READ_WRITE),
    TriggerType.FOR_REQUEST_CERTIFY.value:       ("data-contracts", FeatureAccessLevel.READ_WRITE),
    TriggerType.FOR_REQUEST_STATUS_CHANGE.value: ("data-products",  FeatureAccessLevel.READ_WRITE),
    TriggerType.ON_FIRST_ACCESS.value:           None,  # authenticated only — first-login welcome screen
    # `for_approval_response` — authenticated only (#971). The real
    # authorization is the per-execution check inside
    # `POST /api/workflows/handle-approval`
    # (`_assert_caller_authorized_for_execution`): the caller must be the
    # recipient (or role member) of the actual approval notification.
    # It used to require `notifications:READ_ONLY` (PR L), which can no
    # longer be granted since `notifications` became admin-only, and which
    # approvers holding only a business role never have anyway.
    TriggerType.FOR_APPROVAL_RESPONSE.value:     None,
}


# Entity-aware overrides for wizards whose "owning feature" depends on the
# entity being acted on, not just the trigger type. `for_request_status_change`
# is shared by data products (data-products feature) and ontology concepts
# (semantic-models feature) — a concept steward with semantic-models:READ_WRITE
# but no data-products write must not be 403'd when resolving/running the
# concept review wizard. Keyed on (trigger_type, entity_type); falls through to
# WIZARD_PERMISSION_DISPATCH when no override matches, so product behavior is
# unchanged.
_WIZARD_ENTITY_PERMISSION_OVERRIDES: Dict[tuple, tuple] = {
    (TriggerType.FOR_REQUEST_STATUS_CHANGE.value, "ontology_concept"):
        ("semantic-models", FeatureAccessLevel.READ_WRITE),
}


async def enforce_wizard_permission(
    trigger_type: str,
    user_details: UserInfo,
    request: Request,
    *,
    entity_type: Optional[str] = None,
    raise_on_unknown: bool = True,
) -> None:
    """Enforce the per-trigger permission gate from ``WIZARD_PERMISSION_DISPATCH``.

    Raises ``HTTPException(403)`` if the user lacks the required feature
    permission. No-op when the dispatch entry is ``None`` (authenticated-only
    triggers like ``on_first_access``).

    If ``trigger_type`` isn't in the dispatch and ``raise_on_unknown`` is True
    (default), raises 400. Set to False for callers that have already
    validated the trigger (e.g. session handlers reading a stored workflow).

    ``entity_type`` selects an entity-aware gate for triggers shared across
    entities (see ``_WIZARD_ENTITY_PERMISSION_OVERRIDES``). When no override
    matches, the per-trigger default from ``WIZARD_PERMISSION_DISPATCH`` is used.
    """
    override = _WIZARD_ENTITY_PERMISSION_OVERRIDES.get((trigger_type, entity_type))
    if override is not None:
        feature_id, required_level = override
        await enforce_feature_permission(feature_id, required_level, user_details, request)
        return
    if trigger_type not in WIZARD_PERMISSION_DISPATCH:
        if raise_on_unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown wizard trigger type: {trigger_type}",
            )
        return
    gate = WIZARD_PERMISSION_DISPATCH[trigger_type]
    if gate is None:
        # Authenticated-only trigger; no feature permission required.
        return
    feature_id, required_level = gate
    await enforce_feature_permission(feature_id, required_level, user_details, request)


@router.get("/for-trigger/{trigger_type}", response_model=Optional[ProcessWorkflow])
async def get_workflow_for_trigger(
    request: Request,
    trigger_type: str,
    entity_type: Optional[str] = Query(None, description="Optional entity type to match against workflow trigger entity_types"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
) -> Optional[ProcessWorkflow]:
    """Get the first active workflow that declares this trigger type.

    Answers ``200`` with a ``null`` body when no active workflow declares the
    trigger: "none configured, go direct" is a normal state, not an error, and
    a 404 here logged a failed request on every approval/draft page view (#1729).

    Trigger type is the stable contract; workflow names are for display only.
    Optionally pass ?entity_type= to narrow the match to workflows whose
    trigger.entity_types includes the value (or is empty, meaning "all").

    Permission gate is dispatched per trigger type via
    ``WIZARD_PERMISSION_DISPATCH`` — see the comment on that table for the
    rationale. Previously hard-coded to ``settings:READ_ONLY`` which gated
    e.g. the access-request wizard behind admin-style permissions.
    """
    if trigger_type not in APP_ACTION_TRIGGER_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid trigger_type. Allowed: {sorted(APP_ACTION_TRIGGER_TYPES)}",
        )
    # Per-trigger permission check — replaces the blanket settings:READ_ONLY gate.
    # entity_type selects the entity-aware gate for shared triggers (e.g.
    # for_request_status_change on ontology_concept -> semantic-models).
    await enforce_wizard_permission(trigger_type, user_details, request, entity_type=entity_type)
    return manager.get_workflow_by_trigger_type(trigger_type, entity_type=entity_type)


@router.get("/{workflow_id}", response_model=ProcessWorkflow)
async def get_workflow(
    request: Request,
    workflow_id: str,
    manager: WorkflowsManager = Depends(get_workflows_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
) -> ProcessWorkflow:
    """Get a specific workflow by ID.

    Permission model is dispatched on the workflow's shape:

      * **Approval workflows** (``workflow_type == 'approval'``) — gated
        via ``WIZARD_PERMISSION_DISPATCH[trigger.type]``. Mirrors
        ``/for-trigger/{type}`` so the approval-wizard-dialog can fetch
        a single workflow by id without the caller needing
        ``settings:READ_ONLY``. The wizard already obtained the id from
        ``/for-trigger/{type}`` (same dispatch), so this is symmetric.
      * **Process workflows** — gated by ``settings:READ_ONLY`` (admin
        configuration), unchanged.

    A workflow whose trigger isn't in the dispatch table falls back to
    ``settings:READ_ONLY`` (fail-closed).
    """
    workflow = manager.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")

    # Dispatch the permission check on the workflow's actual trigger.
    trigger_type = workflow.trigger.type.value if workflow.trigger and workflow.trigger.type else None
    is_approval = getattr(workflow, "workflow_type", None) == WorkflowType.APPROVAL
    if is_approval and trigger_type and trigger_type in WIZARD_PERMISSION_DISPATCH:
        # Reuse PR A's dispatch — None entries (e.g. on_first_access)
        # short-circuit to authenticated-only.
        # For entity-aware triggers, derive the workflow's own entity_type so a
        # concept-only approval workflow gets the semantic-models gate rather
        # than the data-products default. A concept-only workflow declares
        # 'ontology_concept' (and not 'data_product') in trigger.entity_types.
        entity_types = (workflow.trigger.entity_types or []) if workflow.trigger else []
        entity_types = [
            (et.value if hasattr(et, "value") else et) for et in entity_types
        ]
        wf_entity_type = (
            "ontology_concept"
            if "ontology_concept" in entity_types and "data_product" not in entity_types
            else None
        )
        await enforce_wizard_permission(
            trigger_type, user_details, request,
            entity_type=wf_entity_type, raise_on_unknown=False,
        )
    else:
        # Process workflows, or approval workflows whose trigger isn't in
        # the dispatch table — keep the original admin-config gate.
        await enforce_feature_permission(
            'settings', FeatureAccessLevel.READ_ONLY, user_details, request,
        )
    return workflow


def _with_policy_errors(
    manager: WorkflowsManager, validation: WorkflowValidationResult, steps, is_active: bool,
) -> WorkflowValidationResult:
    """The validation plus an error for each policy_check step with no existing policy.

    Only for an active workflow: it would fail on every event it handles.
    """
    errors = manager.policy_reference_errors(steps) if is_active else []
    if not errors:
        return validation
    # ``errors`` of an existing result are plain strings: pass ``issues`` too, or the
    # earlier errors would lose their codes
    added = WorkflowValidationResult(valid=False, errors=errors)
    return WorkflowValidationResult(
        valid=False, errors=[*validation.errors, *added.errors], warnings=validation.warnings,
        issues=[*validation.issues, *added.issues], warning_issues=validation.warning_issues,
    )


def _with_policy_warnings(
    manager: WorkflowsManager, validation: WorkflowValidationResult, steps,
) -> WorkflowValidationResult:
    """The validation plus a warning for each policy_check step with no existing policy.

    For an inactive workflow: it saves, but can't be activated until a policy is selected.
    """
    missing = manager.policy_reference_errors(steps)
    if not missing:
        return validation
    return WorkflowValidationResult(
        valid=validation.valid, errors=validation.errors, issues=validation.issues,
        warnings=[*validation.warnings, *(str(m) for m in missing)],
        warning_issues=[
            *validation.warning_issues,
            *(WorkflowValidationIssue(code=m.code, message=str(m), params=dict(m.params)) for m in missing),
        ],
    )


def _refuse_unrunnable_policy_steps(
    manager: WorkflowsManager, existing: ProcessWorkflow,
) -> None:
    """400 when a stored workflow has policy_check steps with no existing policy,
    validation steps whose rule uses LLM_CHECK, or script steps that can't run
    (Python, or SQL placeholders that can't be bound).

    Called before the overlap check: a workflow that can't run is refused outright
    instead of offering an "activate anyway" that would then fail.
    """
    rule_errors = [
        *manager.validation_rule_errors(existing.steps),
        *manager.script_step_errors(existing.steps),
    ]
    validation = _with_policy_errors(
        manager,
        WorkflowValidationResult(valid=not rule_errors, errors=rule_errors),
        existing.steps, True,
    )
    if not validation.valid:
        raise HTTPException(status_code=400, detail=_invalid_workflow_detail(validation))


def _invalid_workflow_detail(validation: WorkflowValidationResult) -> dict:
    """400 detail of a workflow that failed validation.

    ``errors`` keeps the English list older clients read; ``code`` and
    ``params.issues`` let the designer show each error in the user's language.
    """
    return {
        "code": "workflow_invalid",
        "message": "; ".join(validation.errors),
        "errors": validation.errors,
        "params": {"issues": [issue.model_dump() for issue in validation.issues]},
    }


def _activation_overlap_detail(conflicts: list[dict]) -> dict:
    return {
        'code': 'workflow_activation_overlap',
        'message': 'Another active workflow can match the same event.',
        'params': {'conflicts': conflicts},
        # Keep the top-level field for clients of the original toggle endpoint.
        'conflicts': conflicts,
    }


@router.post("", response_model=ProcessWorkflow)
async def create_workflow(
    request: Request,
    workflow: ProcessWorkflowCreate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    confirm_overlap: bool = Query(False, description="Confirm creation despite overlaps"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_WRITE)),
) -> ProcessWorkflow:
    """Create a new workflow."""
    user_email = current_user.email if current_user else None
    _require_settings_write_for_maturity_steps(workflow.steps, auth_manager, current_user, request)
    
    # Validate workflow
    validation = manager.validate_workflow(workflow)
    validation = _with_policy_errors(manager, validation, workflow.steps, workflow.is_active)
    if not validation.valid:
        raise HTTPException(status_code=400, detail=_invalid_workflow_detail(validation))
    # Before the overlap check: a confirmed overlap must not end in a refused trigger
    trigger_errors = manager.trigger_save_errors(workflow.trigger)
    if trigger_errors:
        raise HTTPException(status_code=400, detail=_invalid_workflow_detail(
            WorkflowValidationResult(valid=False, errors=trigger_errors)))

    conflicts = manager.activation_conflicts_for(
        workflow.trigger, workflow.scope or WorkflowScope(type='all'),
    ) if workflow.is_active else []
    if conflicts and not confirm_overlap:
        raise HTTPException(status_code=409, detail=_activation_overlap_detail(conflicts))
    
    try:
        result = manager.create_workflow(workflow, created_by=user_email)
    except WorkflowBusinessRoleMissingError as e:
        # A step's business role was deleted meanwhile: refused, the save is not written.
        # Only this one: any other error of the save is answered as before.
        raise HTTPException(status_code=409, detail=str(e)) from e
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='CREATE',
        success=True,
        details={
            'workflow_id': result.id,
            'workflow_name': result.name,
            'overlap_confirmed': bool(conflicts and confirm_overlap),
            'conflicting_workflow_ids': [item['id'] for item in conflicts],
        }
    )
    
    return result


@router.put("/{workflow_id}", response_model=ProcessWorkflow)
async def update_workflow(
    request: Request,
    workflow_id: str,
    workflow: ProcessWorkflowUpdate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    confirm_overlap: bool = Query(False, description="Confirm update despite overlaps"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_WRITE)),
) -> ProcessWorkflow:
    """Update an existing workflow."""
    user_email = current_user.email if current_user else None
    existing = manager.get_workflow(workflow_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Workflow not found")
    _require_settings_write_for_maturity_steps(
        workflow.steps if workflow.steps is not None else existing.steps,
        auth_manager, current_user, request,
    )
    if workflow.steps is None and workflow.is_active and not existing.is_active:
        # Activating without touching the steps: the stored steps must be able to run
        _refuse_unrunnable_policy_steps(manager, existing)
    
    # The designer leaves out schedule and timezone: keep the stored ones
    workflow.trigger = manager.with_stored_schedule(workflow.trigger, existing.trigger)
    # Validate if steps are being updated
    if workflow.steps is not None:
        # Create a full workflow for validation
        full_workflow = ProcessWorkflowCreate(
            name=workflow.name or existing.name,
            description=workflow.description or existing.description,
            trigger=workflow.trigger or existing.trigger,
            scope=workflow.scope or existing.scope,
            is_active=workflow.is_active if workflow.is_active is not None else existing.is_active,
            workflow_type=workflow.workflow_type or existing.workflow_type,
            steps=workflow.steps,
        )
        validation = manager.validate_workflow(full_workflow, stored_trigger=existing.trigger)
        validation = _with_policy_errors(
            manager, validation, full_workflow.steps, full_workflow.is_active,
        )
        if not validation.valid:
            raise HTTPException(status_code=400, detail=_invalid_workflow_detail(validation))
    # Only a changed trigger is checked: stored workflows keep working and can be edited.
    # Before the overlap check: a confirmed overlap must not end in a refused trigger.
    trigger_errors = manager.trigger_save_errors(workflow.trigger, existing.trigger)
    if workflow.trigger is not None and workflow.steps is None:
        # validate_workflow above checks the schedule only when steps are sent
        trigger_errors = [
            *trigger_errors,
            *manager.changed_schedule_errors(workflow.trigger, existing.trigger),
            *manager.maturity_step_trigger_errors(workflow.trigger, existing.steps),
        ]
    if trigger_errors:
        raise HTTPException(status_code=400, detail=_invalid_workflow_detail(
            WorkflowValidationResult(valid=False, errors=trigger_errors)))

    resulting_active = workflow.is_active if workflow.is_active is not None else existing.is_active
    resulting_trigger = workflow.trigger or existing.trigger
    resulting_scope = workflow.scope or existing.scope or WorkflowScope(type='all')
    # Only the fields the overlap check reads count: the designer omits `schedule`, and gate
    # settings (`on_error`, `disabled_for`) don't change which events a workflow matches.
    trigger_changed = workflow.trigger is not None and (
        manager.activation_trigger_key(workflow.trigger)
        != manager.activation_trigger_key(existing.trigger)
    )
    scope_was_sent = 'scope' in workflow.model_fields_set
    scope_changed = scope_was_sent and (
        (workflow.scope or WorkflowScope(type='all'))
        != (existing.scope or WorkflowScope(type='all'))
    )
    becoming_active = resulting_active and not existing.is_active
    check_overlap = resulting_active and (becoming_active or trigger_changed or scope_changed)
    conflicts = manager.activation_conflicts_for(
        resulting_trigger, resulting_scope, exclude_workflow_id=workflow_id,
    ) if check_overlap else []
    if conflicts and not confirm_overlap:
        raise HTTPException(status_code=409, detail=_activation_overlap_detail(conflicts))
    
    try:
        result = manager.update_workflow(workflow_id, workflow, updated_by=user_email)
    except WorkflowBusinessRoleMissingError as e:
        # A step's business role was deleted meanwhile: refused, the save is not written.
        # Only this one: any other error of the save is answered as before.
        raise HTTPException(status_code=409, detail=str(e)) from e
    if not result:
        raise HTTPException(status_code=404, detail="Workflow not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='UPDATE',
        success=True,
        details={
            'workflow_id': workflow_id,
            'workflow_name': result.name,
            'overlap_confirmed': bool(conflicts and confirm_overlap),
            'conflicting_workflow_ids': [item['id'] for item in conflicts],
        }
    )
    
    return result


# Declared before DELETE ``/{workflow_id}``, which also matches ``/executions``:
# the first matching route wins.
@router.delete("/executions")
async def delete_executions_bulk(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    older_than_days: Optional[int] = Query(None, description="Delete executions older than X days"),
    status: Optional[str] = Query(None, description="Filter by status (failed, succeeded, cancelled)"),
    workflow_id: Optional[str] = Query(None, description="Filter by workflow ID"),
    _: bool = Depends(PermissionChecker('process-workflows', FeatureAccessLevel.ADMIN)),
) -> Dict[str, Any]:
    """Bulk delete workflow executions matching criteria.
    
    Requires ADMIN permission. Running and paused executions are never deleted.
    At least one filter parameter is required.
    """
    if older_than_days is None and status is None and workflow_id is None:
        raise HTTPException(
            status_code=400,
            detail="At least one filter parameter is required (older_than_days, status, or workflow_id)"
        )
    
    # Validate status if provided
    valid_statuses = ['failed', 'succeeded', 'cancelled']
    if status and status not in valid_statuses:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status. Must be one of: {', '.join(valid_statuses)}"
        )
    
    count = workflow_execution_repo.delete_bulk(
        db,
        older_than_days=older_than_days,
        status=status,
        workflow_id=workflow_id,
    )
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='DELETE_EXECUTIONS_BULK',
        success=True,
        details={'count': count, 'older_than_days': older_than_days, 'status': status, 'workflow_id': workflow_id}
    )
    
    logger.info(f"Bulk delete: {count} executions deleted (older_than_days={older_than_days}, status={status}, workflow_id={workflow_id})")
    
    return {
        'message': f'{count} executions deleted',
        'count': count,
    }


@router.delete("/{workflow_id}")
async def delete_workflow(
    request: Request,
    workflow_id: str,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: WorkflowsManager = Depends(get_workflows_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.ADMIN)),
) -> dict:
    """Delete a workflow (non-default only)."""
    # Check if it's a default workflow
    workflow = manager.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")
    
    workflow_name = workflow.name
    
    if workflow.is_default:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete default workflows. Disable it instead."
        )
    
    if not manager.delete_workflow(workflow_id):
        raise HTTPException(status_code=500, detail="Failed to delete workflow")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='DELETE',
        success=True,
        details={'workflow_id': workflow_id, 'workflow_name': workflow_name}
    )
    
    return {"message": "Workflow deleted"}


@router.post("/{workflow_id}/toggle-active", response_model=ProcessWorkflow)
async def toggle_workflow_active(
    request: Request,
    workflow_id: str,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    is_active: bool = Query(..., description="New active status"),
    confirm_overlap: bool = Query(False, description="Confirm activation despite overlaps"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_WRITE)),
) -> ProcessWorkflow:
    """Toggle workflow active status."""
    user_email = current_user.email if current_user else None

    existing = manager.get_workflow(workflow_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Workflow not found")
    if is_active:
        _require_settings_write_for_maturity_steps(
            existing.steps, auth_manager, current_user, request,
        )
    if is_active and not existing.is_active:
        # A workflow whose policy_check steps point at missing policies would fail on every
        # event; checked only on a real inactive -> active change, like the overlap check
        _refuse_unrunnable_policy_steps(manager, existing)
    conflicts = manager.activation_conflicts(workflow_id) if is_active and not existing.is_active else []
    if conflicts and not confirm_overlap:
        raise HTTPException(status_code=409, detail=_activation_overlap_detail(conflicts))
    
    result = manager.toggle_active(workflow_id, is_active, updated_by=user_email)
    if not result:
        raise HTTPException(status_code=404, detail="Workflow not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='TOGGLE_ACTIVE',
        success=True,
        details={
            'workflow_id': workflow_id,
            'is_active': is_active,
            'overlap_confirmed': bool(conflicts and confirm_overlap),
            'conflicting_workflow_ids': [item['id'] for item in conflicts],
        }
    )
    
    return result


@router.post("/{workflow_id}/duplicate", response_model=ProcessWorkflow)
async def duplicate_workflow(
    request: Request,
    workflow_id: str,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    new_name: str = Query(..., description="Name for the duplicated workflow"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_WRITE)),
) -> ProcessWorkflow:
    """Duplicate an existing workflow."""
    user_email = current_user.email if current_user else None
    
    result = manager.duplicate_workflow(workflow_id, new_name, created_by=user_email)
    if not result:
        raise HTTPException(status_code=404, detail="Workflow not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='DUPLICATE',
        success=True,
        details={'source_workflow_id': workflow_id, 'new_workflow_id': result.id, 'new_name': new_name}
    )
    
    return result


# Manual runs started with wait=false (#1716): a few at a time, each on a
# connection of a small engine of its own, so a long run neither waits for nor
# holds the request pool (as the workflow scheduler, #941)
_MANUAL_RUN_WORKERS = 4
_manual_runs = ThreadPoolExecutor(max_workers=_MANUAL_RUN_WORKERS, thread_name_prefix='manual-run')
_manual_run_factory = None
_manual_run_factory_lock = threading.Lock()


def _submit_manual_run(fn, *args) -> None:
    """Start ``fn`` on the manual-run workers; the caller has already answered."""
    _manual_runs.submit(fn, *args)


def _manual_run_session_factory():
    """The session factory of the manual runs: a dedicated engine, or the app's in tests."""
    global _manual_run_factory
    # One engine for all workers: two runs starting together must not each build one
    with _manual_run_factory_lock:
        if _manual_run_factory is None:
            created = create_dedicated_session_factory(_MANUAL_RUN_WORKERS + 1, 'manual_workflow_runs')
            if created is None:
                return get_session_factory()
            _manual_run_factory = created[0]
        return _manual_run_factory


def _accepted(content: Dict[str, Any], execution_id: str) -> JSONResponse:
    """202 Accepted: the run carries on in the background; poll its execution (#1716)."""
    return JSONResponse(
        status_code=202,
        content=jsonable_encoder(content),
        headers={'Location': f'/api/workflows/executions/{execution_id}'},
    )


def _fail_stranded_execution(
    session: Session, execution_id: str,
    message: str = "The run stopped unexpectedly. See the server log.",
) -> None:
    """A background run that raised before it finished: mark its record failed, not running for ever."""
    try:
        session.rollback()
        stored = workflow_execution_repo.get(session, execution_id)
        if stored and stored.status in (ExecutionStatus.PENDING.value, ExecutionStatus.RUNNING.value):
            stored.status = ExecutionStatus.FAILED.value
            stored.error_message = message
            stored.finished_at = utc_now()
            session.commit()
    except Exception:
        logger.exception("Could not mark background execution %s failed", execution_id)


def _run_manual_execution_in_background(
    workflow, execution_id: str, entity: Dict[str, Any], entity_type: str, entity_id: str,
    entity_name: Optional[str], user_email: Optional[str], trigger_context: Optional[TriggerContext],
) -> None:
    """Run the steps of a manual execution recorded by the 202 answer, on its own session (#1716)."""
    session = _manual_run_session_factory()()
    try:
        WorkflowExecutor(session).execute_workflow(
            workflow=workflow, entity=entity, entity_type=entity_type, entity_id=entity_id,
            entity_name=entity_name, user_email=user_email, trigger_context=trigger_context,
            execution_id=execution_id,
        )
    except Exception:
        logger.exception("Background execution %s failed", execution_id)
        _fail_stranded_execution(session, execution_id)
    finally:
        session.close()


def _run_retry_in_background(
    workflow_id: str, execution_id: str, entity: Dict[str, Any], entity_type: str, entity_id: str,
    entity_name: Optional[str], user_email: Optional[str], trigger_context: Optional[TriggerContext],
) -> None:
    """Re-run a reset execution's steps on its own session (#1716)."""
    session = _manual_run_session_factory()()
    try:
        workflow = process_workflow_repo.get(session, workflow_id)
        if workflow is None:
            # Deleted after the retry was answered: say so rather than "stopped unexpectedly"
            logger.warning("Background retry of execution %s: workflow %s is gone", execution_id, workflow_id)
            _fail_stranded_execution(
                session, execution_id, "The workflow was deleted before the retry ran.",
            )
            return
        WorkflowExecutor(session).execute_workflow(
            workflow, entity, entity_type=entity_type, entity_id=entity_id,
            entity_name=entity_name, user_email=user_email, trigger_context=trigger_context,
            execution_id=execution_id,
        )
    except Exception:
        logger.exception("Background retry of execution %s failed", execution_id)
        _fail_stranded_execution(session, execution_id)
    finally:
        session.close()


def _resume_in_background(
    execution_id: str, approved: bool, message: Optional[str], reason: Optional[str],
    user_email: Optional[str], decided_step: Optional[str], open_before: Any,
) -> None:
    """Resume a paused execution and close its approval notices, on its own session (#1716)."""
    session = _manual_run_session_factory()()
    try:
        try:
            result = WorkflowExecutor(session).resume_workflow(
                execution_id=execution_id,
                step_result=approved,
                result_data={
                    'message': message,
                    'reason': reason,
                    'decision': 'approved' if approved else 'rejected',
                },
                user_email=user_email,
            )
        except Exception:
            logger.exception("Background resume of execution %s failed", execution_id)
            _fail_stranded_execution(session, execution_id)
            return
        if not result:
            # Answered 202 already: another decision took it first, or it's no
            # longer resumable. The execution keeps its state; say why in the log.
            logger.warning(
                "Background resume of execution %s did nothing: not paused any more, "
                "or its workflow or step is gone", execution_id,
            )
            return
        # The resume has committed its progress: a failure closing the notices
        # must not mark the advancing run failed
        try:
            _mark_step_notifications_handled(
                session, execution_id, decided_step, approved, user_email, only_ids=open_before,
            )
            session.commit()
        except Exception:
            session.rollback()
            logger.exception(
                "Background resume of execution %s: could not close its approval notices",
                execution_id,
            )
    finally:
        session.close()


@router.post("/{workflow_id}/execute", response_model=WorkflowExecution)
async def execute_workflow(
    request: Request,
    workflow_id: str,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    entity_type: EntityType = Query(..., description="Entity type"),
    entity_id: str = Query(..., description="Entity ID"),
    entity_name: Optional[str] = Query(None, description="Entity name"),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    executor: WorkflowExecutor = Depends(get_workflow_executor),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_WRITE)),
    wait: bool = Query(True, description="False: start the run in the background and answer 202 Accepted with the execution (poll GET /executions/{id})"),
) -> WorkflowExecution:
    """Manually execute a workflow.

    ``wait=true`` (the default) runs it and answers with the finished execution.
    ``wait=false`` records the run and answers ``202 Accepted`` with the
    execution as it is then (``running``); its steps carry on in the background,
    so a long run doesn't hold the request open (#1716).
    """
    workflow = manager.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")
    _require_settings_write_for_maturity_steps(workflow.steps, auth_manager, current_user, request)
    
    user_email = current_user.email if current_user else None
    
    # Build trigger context
    trigger_context = TriggerContext(
        entity_type=entity_type.value,
        entity_id=entity_id,
        entity_name=entity_name,
        trigger_type=TriggerType.MANUAL,
        user_email=user_email,
    )

    if not wait:
        pending = executor.start_execution_record(
            workflow, trigger_context=trigger_context, triggered_by=user_email,
        )
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='process-workflows',
            action='EXECUTE',
            success=True,
            details={'workflow_id': workflow_id, 'execution_id': pending.id, 'entity_type': entity_type.value, 'entity_id': entity_id, 'background': True}
        )
        # Last: a request that fails before here hasn't started a run its retry would repeat
        _submit_manual_run(
            _run_manual_execution_in_background,
            workflow, pending.id,
            {'id': entity_id, 'name': entity_name, 'type': entity_type.value},
            entity_type.value, entity_id, entity_name, user_email, trigger_context,
        )
        return _accepted(pending.model_dump(mode='json'), pending.id)
    
    # Off the event loop: a step can run for minutes (an evaluate_asset_maturity
    # step waits for its bulk run), and other requests must not wait for it
    execution = await run_in_threadpool(
        executor.execute_workflow,
        workflow=workflow,
        entity={'id': entity_id, 'name': entity_name, 'type': entity_type.value},
        entity_type=entity_type.value,
        entity_id=entity_id,
        entity_name=entity_name,
        user_email=user_email,
        trigger_context=trigger_context,
    )
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='EXECUTE',
        success=True,
        details={'workflow_id': workflow_id, 'execution_id': execution.id, 'entity_type': entity_type.value, 'entity_id': entity_id}
    )
    
    return execution


@router.post("/validate", response_model=WorkflowValidationResult)
async def validate_workflow(
    request: Request,
    workflow: ProcessWorkflowCreate,
    workflow_id: Optional[str] = Query(
        None, description="Check as an update of this stored workflow, as PUT would",
    ),
    manager: WorkflowsManager = Depends(get_workflows_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> WorkflowValidationResult:
    """Validate a workflow definition, its trigger/entity pairs too.

    Checked as a new workflow (POST), or with ``workflow_id`` as an update of that stored
    workflow (PUT): stored unknown types and pairs a changed trigger keeps are accepted.

    Applies the save rules: a ``policy_check`` step whose policy doesn't exist is an
    error for an active workflow (the save would be refused) and a warning for an
    inactive one (it saves, but can't be activated until a policy is selected).
    """
    stored_trigger = None
    if workflow_id:
        existing = manager.get_workflow(workflow_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Workflow not found")
        stored_trigger = existing.trigger
        workflow.trigger = manager.with_stored_schedule(workflow.trigger, stored_trigger)
    validation = manager.validate_workflow(workflow, stored_trigger=stored_trigger)
    trigger_errors = manager.trigger_save_errors(workflow.trigger, stored_trigger)
    if trigger_errors:
        # ``errors`` of a result are plain strings: pass ``issues`` too, keeping their codes
        added = WorkflowValidationResult(valid=False, errors=trigger_errors)
        validation = WorkflowValidationResult(
            valid=False, errors=[*validation.errors, *added.errors],
            warnings=validation.warnings, issues=[*validation.issues, *added.issues],
            warning_issues=validation.warning_issues,
        )
    if workflow.is_active:
        return _with_policy_errors(manager, validation, workflow.steps, True)
    return _with_policy_warnings(manager, validation, workflow.steps)


@router.post("/check-condition")
async def check_condition(
    request: Request,
    body: Dict[str, Any] = Body(...),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> Dict[str, Any]:
    """Check that a Conditional step's condition parses (used by the designer).

    Returns ``{valid, code, params, message}``; ``code`` and ``params`` are for
    the UI to translate, ``message`` is the English text.
    """
    from src.common.workflow_step_config import check_condition as _check_condition

    condition = body.get('condition')
    issue = _check_condition(condition if isinstance(condition, str) else None)
    if issue is None:
        return {'valid': True, 'code': None, 'params': {}, 'message': None}
    return {'valid': False, **issue}


@router.post("/load-defaults")
async def load_default_workflows(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    update_existing: bool = False,
    include_edited: bool = False,
    manager: WorkflowsManager = Depends(get_workflows_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.ADMIN)),
) -> dict:
    """Load default workflows from YAML (admin only).
    
    Query params:
        update_existing: If true, updates existing default workflows to match YAML definitions.
            Defaults a user edited are kept and listed in ``kept_edited_names``.
        include_edited: With update_existing, also reset the defaults a user edited.
    """
    result = manager.load_from_yaml(update_existing=update_existing, include_edited=include_edited)
    
    parts = []
    if result['created'] > 0:
        parts.append(f"created {result['created']}")
    if result['updated'] > 0:
        parts.append(f"updated {result['updated']}")
    if result['skipped'] > 0:
        parts.append(f"skipped {result['skipped']} (already exist)")
    if result['kept_edited'] > 0:
        parts.append(f"kept {result['kept_edited']} edited")
    
    message = "Workflows: " + ", ".join(parts) if parts else "No workflows to load"
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='LOAD_DEFAULTS',
        success=True,
        details={
            'created': result['created'], 'updated': result['updated'], 'skipped': result['skipped'],
            'kept_edited': result['kept_edited'], 'include_edited': include_edited,
        }
    )
    
    return {"message": message, **result}


@router.get("/{workflow_id}/referenced-policies")
async def get_workflow_referenced_policies(
    workflow_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('compliance', FeatureAccessLevel.READ_ONLY)),
) -> Dict[str, Any]:
    """Get list of compliance policies referenced by a workflow.
    
    Scans the workflow's steps for policy_check types and returns the referenced policies.
    """
    workflow = process_workflow_repo.get(db, workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")
    
    # Get all policy_check steps
    policy_ids = set()
    for step in workflow.steps:
        if step.step_type == 'policy_check' and step.config:
            try:
                config = json.loads(step.config) if isinstance(step.config, str) else step.config
                policy_id = config.get('policy_id')
                if policy_id:
                    policy_ids.add(policy_id)
            except (json.JSONDecodeError, TypeError):
                continue
    
    # Get policy details
    policies = []
    for pid in policy_ids:
        policy = db.get(CompliancePolicyDb, pid)
        if policy:
            policies.append({
                'id': policy.id,
                'name': policy.name,
                'slug': policy.slug,
                'category': policy.category,
                'severity': policy.severity,
                'is_active': policy.is_active,
            })
    
    return {
        'workflow_id': workflow_id,
        'workflow_name': workflow.name,
        'policy_count': len(policies),
        'policies': policies,
    }


# =========================================================================
# Workflow Approval/Resume Endpoints
# =========================================================================

@router.post("/executions/{execution_id}/resume")
async def resume_workflow_execution(
    execution_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    executor: WorkflowExecutor = Depends(get_workflow_executor),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_WRITE)),
    wait: bool = Query(True, description="False: resume in the background and answer 202 Accepted (poll GET /executions/{id})"),
) -> Dict[str, Any]:
    """Resume a paused workflow execution after approval decision.
    
    This endpoint is called when an approver responds to an approval request.
    The workflow will continue from where it left off, following the on_pass
    or on_fail branch based on the decision.
    
    Request body:
        - approved: bool - Whether the request was approved
        - message: Optional[str] - Message from the approver
        - reason: Optional[str] - Reason for the decision (especially for rejections)
    """
    try:
        body = await request.json()
        approved = body.get('approved', False)
        message = body.get('message')
        reason = body.get('reason')
        
        user_email = current_user.email if current_user else None

        # An access request is decided by its approvers through handle-approval, which
        # checks the requester, the terms and the request's state and records the grant
        if _access_request_of_execution(db, execution_id):
            raise HTTPException(
                status_code=403,
                # code: translated by the UI (workflows:view.messages.*)
                detail={
                    'code': 'access_request_resume_refused',
                    'message': "Access requests are decided by their approvers.",
                },
            )

        # require_all (#1119): only the step's approvers decide it, through
        # handle-approval; an admin may cancel the execution instead
        if executor.paused_at_required_approval(execution_id):
            raise HTTPException(
                status_code=403,
                # code: translated by the UI (workflows:view.messages.*)
                detail={
                    'code': 'approval_not_an_approver',
                    'message': "Only the approvers of this step can decide it.",
                },
            )

        # The step the resume decides, read before the resume moves on
        decided_step = _pending_step_id(db, execution_id)
        # Open before the resume: a loop-back into this step opens a new round
        open_before = open_approval_ids(db, execution_id)

        if not wait:
            stored = workflow_execution_repo.get(db, execution_id)
            if stored is None or stored.status != ExecutionStatus.PAUSED.value:
                raise HTTPException(
                    status_code=404,
                    detail="Execution not found or not in paused state"
                )
            audit_manager.log_action(
                db=db,
                username=current_user.username if current_user else 'unknown',
                ip_address=request.client.host if request.client else None,
                feature='process-workflows',
                action='RESUME_EXECUTION',
                success=True,
                details={'execution_id': execution_id, 'approved': approved, 'background': True}
            )
            _submit_manual_run(
                _resume_in_background, execution_id, approved, message, reason,
                user_email, decided_step, open_before,
            )
            return _accepted({
                'execution_id': execution_id,
                'status': ExecutionStatus.RUNNING.value,
                'message': 'Execution resume started',
            }, execution_id)

        # Resume the workflow, off the event loop (the steps after it can be long)
        result = await run_in_threadpool(
            executor.resume_workflow,
            execution_id=execution_id,
            step_result=approved,
            result_data={
                'message': message,
                'reason': reason,
                'decision': 'approved' if approved else 'rejected',
            },
            user_email=user_email,
        )

        if not result:
            raise HTTPException(
                status_code=404,
                detail="Execution not found or not in paused state"
            )

        # An approval resumed here (e.g. by an external system) is decided:
        # close its notifications so My actions stops offering it
        _mark_step_notifications_handled(
            db, execution_id, decided_step, approved, user_email, only_ids=open_before,
        )
        db.commit()

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='process-workflows',
            action='RESUME_EXECUTION',
            success=True,
            details={'execution_id': execution_id, 'approved': approved}
        )
        
        logger.info(
            f"Workflow execution {execution_id} resumed with decision: "
            f"{'approved' if approved else 'rejected'}"
        )
        
        return {
            'execution_id': result.id,
            'status': result.status.value,
            'success_count': result.success_count,
            'failure_count': result.failure_count,
            'message': f"Workflow {'approved and continued' if approved else 'rejected'}",
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error resuming workflow {execution_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to resume workflow")


@router.get("/executions/paused/by-entity")
async def get_paused_executions_for_entity(
    db: DBSessionDep,
    entity_type: str = Query(..., description="Entity type (e.g., 'data_contract', 'dataset')"),
    entity_id: str = Query(..., description="Entity ID"),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> Dict[str, Any]:
    """Find paused workflow executions for a specific entity.
    
    This is useful for finding which workflow(s) need to be resumed when
    handling an approval response for an entity.
    """
    # Query paused executions
    paused = workflow_execution_repo.list_all(db, status='paused', limit=100)
    
    # Filter by entity in trigger context
    matching = []
    for exe in paused:
        if exe.trigger_context:
            try:
                tc = json.loads(exe.trigger_context) if isinstance(exe.trigger_context, str) else exe.trigger_context
                if tc.get('entity_type') == entity_type and tc.get('entity_id') == entity_id:
                    matching.append({
                        'id': exe.id,
                        'workflow_id': exe.workflow_id,
                        'workflow_name': exe.workflow.name if exe.workflow else None,
                        'current_step_id': exe.current_step_id,
                        'triggered_by': exe.triggered_by,
                        'started_at': exe.started_at.isoformat() if exe.started_at else None,
                    })
            except (json.JSONDecodeError, TypeError):
                continue
    
    return {
        'entity_type': entity_type,
        'entity_id': entity_id,
        'paused_count': len(matching),
        'executions': matching,
    }


def _find_approval_notifications_for_execution(
    db: Session, execution_id: str, rows: Optional[List[NotificationDb]] = None,
) -> List[Notification]:
    """Return all `workflow_approval` notifications whose payload targets
    ``execution_id``.

    Returned objects are pydantic ``Notification`` models (validated from
    the DB rows) so they can be fed directly to
    ``NotificationsManager.can_user_access_notification``.

    We intentionally do NOT filter on ``read == False`` here — a previously
    auto-marked-read notification still encodes "this user/role was an
    authorized approver for this execution", which is exactly what we
    want when authorizing a fresh approval POST.

    ``rows``: the execution's approval notifications the caller already read
    (``execution_approvals``); otherwise they are read here, filtered in SQL on
    the execution id (#1341), the payload checked exactly below.
    """
    if rows is None:
        rows = execution_approvals(db, execution_id)
    matches: List[Notification] = []
    for row in rows:
        try:
            payload = row.action_payload
            if isinstance(payload, str):
                payload = json.loads(payload)
            if payload and payload.get('execution_id') == execution_id:
                matches.append(Notification.model_validate(row))
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    return matches


def _pending_step_id(db: Session, execution_id: str) -> Optional[str]:
    """Step the execution is paused at (``current_step_id``), if any."""
    from src.db_models.process_workflows import WorkflowExecutionDb
    row = db.query(WorkflowExecutionDb.current_step_id).filter(
        WorkflowExecutionDb.id == execution_id
    ).first()
    step_id = row[0] if row else None
    return step_id if isinstance(step_id, str) else None


def _is_for_step(
    notification: Union[Notification, NotificationDb], step_id: Optional[str]
) -> bool:
    """Whether an approval notification belongs to ``step_id``.

    Notifications created before approvals recorded their step have no
    ``step_id`` and still count, so approvals pending at upgrade time can
    be answered.
    """
    payload = notification.action_payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = None
    notified_step = (payload or {}).get('step_id') if isinstance(payload, dict) else None
    return step_id is None or notified_step is None or notified_step == step_id


def _is_own_owner_approval(
    db: Session, execution_id: str, step_id: Optional[str], user_info: UserInfo,
) -> bool:
    """Whether ``user_info`` requested the execution paused at an owner approval.

    Owner approvals ('DomainOwner' / 'ContractApprover') leave out the
    requester; when no other owner exists they go to the Data Stewards and
    admins, roles the requester may hold. Their own decision is refused there.
    """
    from src.common.workflow_executor import _OWNER_APPROVER_TOKENS
    from src.db_models.process_workflows import WorkflowExecutionDb

    execution = db.get(WorkflowExecutionDb, execution_id)
    if execution is None or not step_id or not execution.trigger_context:
        return False
    try:
        trigger = json.loads(execution.trigger_context) or {}
    except (TypeError, ValueError):
        return False
    requester = trigger.get('user_email') if isinstance(trigger, dict) else None
    caller = {(user_info.email or '').lower(), (user_info.username or '').lower()} - {''}
    if not requester or requester.lower() not in caller:
        return False
    # A 'reviewer' step with no reviewer picked falls back to the domain owners,
    # else the stewards and admins (#1783): an owner approval, so the requester
    # can't decide it
    entity_data = trigger.get('entity_data') if isinstance(trigger.get('entity_data'), dict) else {}
    reviewer_picked = bool((entity_data or {}).get('reviewer_email'))
    return any(
        t.lower().replace(' ', '').replace('_', '') in _OWNER_APPROVER_TOKENS
        # exactly 'reviewer', as the executor reads the token
        or (t == 'reviewer' and not reviewer_picked)
        for t in _step_approver_tokens(db, execution.workflow_id, step_id)
    )


def _is_own_review_request(
    db: Session, execution_id: str, step_id: Optional[str], user_info: UserInfo,
) -> bool:
    """Whether ``user_info`` requested the execution paused at a picked-reviewer step.

    A 'reviewer' step goes to the reviewer picked at submit
    (``entity_data.reviewer_email``): a user, a group or a role. Its requester
    never decides it (#1895 review), whether they picked themselves (the submit
    refuses that now, not reviews made before), a group or role they belong to,
    or someone else. Without a pick it's an owner approval
    (:func:`_is_own_owner_approval`). The requester is matched by username or
    email, trimmed and case-insensitive.
    """
    from src.common.principal_match import identity_keys, names_one_of
    from src.db_models.process_workflows import WorkflowExecutionDb

    execution = db.get(WorkflowExecutionDb, execution_id)
    if execution is None or not step_id or not execution.trigger_context:
        return False
    try:
        trigger = json.loads(execution.trigger_context) or {}
    except (TypeError, ValueError):
        return False
    if not isinstance(trigger, dict):
        return False
    if not names_one_of(trigger.get('user_email'), identity_keys(user_info.email, user_info.username)):
        return False
    entity_data = trigger.get('entity_data')
    if not (entity_data.get('reviewer_email') if isinstance(entity_data, dict) else None):
        return False
    return 'reviewer' in _step_approver_tokens(db, execution.workflow_id, step_id)


def _step_approver_tokens(db: Session, workflow_id: str, step_id: str) -> List[str]:
    """The comma-separated ``approvers`` of a step, stripped (as the executor reads them)."""
    from src.db_models.process_workflows import WorkflowStepDb

    step = db.query(WorkflowStepDb).filter(
        WorkflowStepDb.workflow_id == workflow_id,
        WorkflowStepDb.step_id == step_id,
    ).first()
    try:
        config = json.loads(step.config) if step and step.config else {}
    except (TypeError, ValueError):
        config = {}
    approvers = config.get('approvers') if isinstance(config, dict) else None
    return [t.strip() for t in str(approvers or '').split(',')]

def _is_own_definition_change_request(
    db: Session, execution_id: str, user_info: UserInfo,
) -> bool:
    """Whether ``user_info`` requested the metric view definition change under review.

    A definition change request (``on_request_definition_change``) is never
    decided by its requester, whoever the approvers are (#1124).
    """
    from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowExecutionDb

    execution = db.get(WorkflowExecutionDb, execution_id)
    if execution is None or not execution.trigger_context:
        return False
    workflow = db.get(ProcessWorkflowDb, execution.workflow_id)
    try:
        trigger = json.loads(workflow.trigger_config) if workflow else {}
        requester = (json.loads(execution.trigger_context) or {}).get('user_email')
    except (TypeError, ValueError):
        return False
    if (trigger or {}).get('type') != TriggerType.ON_REQUEST_DEFINITION_CHANGE.value:
        return False
    caller = {(user_info.email or '').lower(), (user_info.username or '').lower()} - {''}
    return bool(requester) and requester.lower() in caller


def _access_trigger(db: Session, execution_id: str) -> Optional[Dict[str, Any]]:
    """The trigger context of an execution started for an access request, if it is one.

    ``on_request_access`` runs on the proxy entity ``access_grant`` whose id is the request's.
    """
    from src.db_models.process_workflows import WorkflowExecutionDb

    execution = db.get(WorkflowExecutionDb, execution_id)
    if execution is None or not execution.trigger_context:
        return None
    try:
        context = json.loads(execution.trigger_context) or {}
    except (TypeError, ValueError):
        return None
    if not isinstance(context, dict):
        return None
    if str(context.get('entity_type') or '').lower() != EntityType.ACCESS_GRANT.value:
        return None
    return context


def _access_request_of_execution(db: Session, execution_id: str) -> Optional[str]:
    """The id of the access request an execution was started for, if any."""
    context = _access_trigger(db, execution_id)
    if context is None:
        return None
    request_id = (context.get('entity_data') or {}).get('request_id') or context.get('entity_id')
    return str(request_id) if request_id else None


def _is_own_access_request(db: Session, execution_id: str, user_info: UserInfo) -> bool:
    """Whether ``user_info`` made the access request the execution decides.

    A requester who isn't an admin never decides their own access request, whatever the
    approvers are (a role, group or email that includes them).
    """
    from src.controller.access_grants_manager import is_own_request

    context = _access_trigger(db, execution_id)
    return is_own_request(
        (context or {}).get('user_email'), (user_info.email, user_info.username),
    )


def _access_grants_manager(request: Request, notifications_manager: NotificationsManager):
    from src.controller.access_grants_manager import AccessGrantsManager

    return getattr(request.app.state, 'access_grants_manager', None) or (
        AccessGrantsManager(notifications_manager=notifications_manager)
    )


def _lock_pending_access_request(db: Session, manager: Any, request_id: str) -> Any:
    """The access request, locked until the route's commit; 409 when it was decided
    meanwhile (e.g. on the Access Grants page), before the workflow state changes.

    The lock is held by the route's session (``DBSessionDep``). The executor commits the
    workflow's steps on its own session (``get_workflow_executor``), and no step writes
    access requests, so those commits don't release it: it holds until the route commits
    the decision (or returns early, deciding nothing, in ``_respond_to_pending_approval``).
    """
    from src.db_models.access_grants import AccessGrantRequestStatus

    row = manager.lock_request(db, request_id)
    if row is None or row.status != AccessGrantRequestStatus.PENDING.value:
        raise HTTPException(
            status_code=409,
            # code: translated by the UI (workflows:approvalResponse.errors.*)
            detail={
                'code': 'access_request_already_decided',
                'message': 'This access request has already been decided.',
                'params': {'status': row.status if row is not None else None},
            },
        )
    return row


def _checked_access_terms(
    db: Session, manager: Any, row: Any, body: Dict[str, Any], admin: bool = False,
) -> tuple:
    """The approver's terms (days, level), checked: they may only narrow the request, an
    admin may go past it (``AccessGrantsManager.check_terms``).

    Coded 400 (``access_terms_*``) otherwise. Only for an approval: a rejection grants
    nothing, so its terms are ignored.
    """
    from src.controller.access_grants_manager import AccessTermsError

    try:
        return manager.check_terms(
            db, row, body.get('granted_duration_days'), body.get('permission_level'),
            admin=admin,
        )
    except AccessTermsError as e:
        raise HTTPException(
            status_code=400,
            detail={'code': e.code, 'message': str(e), 'params': e.params},
        )


def _override_details(overridden: List[str]) -> Dict[str, Any]:
    """An admin's override, for the audit entry: what the decision went past."""
    return {'override': True, 'overridden': list(overridden)} if overridden else {}


def _narrowest_terms(decisions: List[Dict[str, Any]], current: Optional[tuple]) -> Optional[tuple]:
    """The narrowest terms of a ``require_all`` step's approvals: the shortest duration and
    the lowest level any approver granted (each was checked when it was decided)."""
    from src.controller.access_grants_manager import PERMISSION_ORDER

    terms = [current] if current else []
    for decision in decisions:
        stored = decision.get('terms') if decision.get('decision') == 'approved' else None
        if isinstance(stored, dict) and stored.get('granted_duration_days') and (
            stored.get('permission_level') in PERMISSION_ORDER
        ):
            terms.append((int(stored['granted_duration_days']), stored['permission_level']))
    if not terms:
        return current
    return (
        min(days for days, _ in terms),
        min((level for _, level in terms), key=PERMISSION_ORDER.index),
    )


def _earlier_step_terms(db: Session, execution_id: str) -> List[Dict[str, Any]]:
    """The approved decisions earlier approval steps of an execution kept (their stored
    ``access_decision``), in the shape ``_narrowest_terms`` reads. A multi-step access
    workflow grants no more than its narrowest step allowed."""
    import json
    from src.controller.access_grants_manager import ACCESS_DECISION_KEY
    from src.db_models.process_workflows import WorkflowStepExecutionDb

    decisions: List[Dict[str, Any]] = []
    for step in db.query(WorkflowStepExecutionDb.result_data).filter(
        WorkflowStepExecutionDb.execution_id == execution_id,
        WorkflowStepExecutionDb.result_data.contains(f'"{ACCESS_DECISION_KEY}"'),
    ).all():
        try:
            kept = (json.loads(step.result_data or '{}') or {}).get(ACCESS_DECISION_KEY)
        except (TypeError, ValueError):
            continue
        if isinstance(kept, dict) and kept.get('approved') is True:
            decisions.append({'decision': 'approved', 'terms': kept.get('terms')})
    return decisions


def _access_decision_record(
    row: Any, approved: bool, decided_by: Optional[str], terms: Optional[tuple],
    message: Optional[str],
) -> Dict[str, Any]:
    """The decision an access workflow's approval step keeps in its result, so a decision
    that couldn't be recorded on the request is applied later
    (``AccessGrantsManager.reconcile_workflow_decisions``)."""
    from src.controller.access_grants_manager import terms_record

    return {
        'request_id': str(row.id), 'approved': bool(approved), 'decided_by': decided_by,
        'terms': terms_record(terms) if approved else None, 'message': message,
    }


ACCESS_DECISION_FAILED = 'access_decision_failed'
ACCESS_TERMS_NARROWED = 'access_terms_narrowed_by_earlier_step'


def _record_access_decision(
    db: Session, manager: Any, row: Any, approved: bool, status: Any,
    decided_by: Optional[str], terms: Optional[tuple], message: Optional[str],
    execution_id: Optional[str] = None, agreements: Optional[list] = None, self_approved: bool = False,
) -> tuple:
    """Carry an access workflow's outcome to its access request (#1615).

    ``AccessGrantsManager.record_workflow_outcome``, in the route's transaction, which
    holds the request's lock. The workflow's own step commits run in the executor's
    session first, so the two can't share one transaction: a failure rolls back only
    this part (a savepoint), is logged and returned, so the approver is told; the
    reconciliation applies the decision the step kept (``_access_decision_record``).
    Returns (the applied decision or None, whether recording it failed).
    """
    try:
        with db.begin_nested():
            return manager.record_workflow_outcome(
                db, row, approved=approved, status=status, decided_by=decided_by,
                terms=terms, message=message, execution_id=execution_id, agreements=agreements,
                self_approved=self_approved,
            ), False
    except Exception:
        logger.exception("Failed to record the workflow decision on access request %s", row.id)
        return None, True


def _assert_caller_authorized_for_execution(
    db: Session,
    notifications_manager: NotificationsManager,
    execution_id: str,
    user_info: UserInfo,
    *,
    for_read: bool = False,
    own_access_request_allowed: bool = False,
    rows: Optional[List[NotificationDb]] = None,
    pending_step: Any = _LOOKUP,
) -> List[Notification]:
    """Authorize ``user_info`` to act on the paused workflow execution.

    A caller is authorized iff there exists at least one
    ``workflow_approval`` notification for ``execution_id`` and for the step
    it is paused at (see ``_is_for_step``) that the caller
    can access under
    ``NotificationsManager.can_user_access_notification`` (direct
    recipient, role membership via ``recipient_role_id``, or admin).

    This is the only authorization on ``POST /handle-approval`` and the
    ``for_approval_response`` wizard (no feature-level gate, see #971). It
    prevents horizontal privilege escalation: a caller cannot approve an
    execution they were never notified about.

    Approval notifications without a recipient and without a role are
    ignored: ``can_user_access_notification`` treats them as broadcast
    (visible to everyone), which must never mean "anyone may approve". The
    access check is strict: roles that can't be read authorize nobody, and a
    role id that isn't an app role only the user the notification names (a
    business role's owner; a deleted role names nobody). The bell would show
    them to everyone.

    Raises 403 with a descriptive detail on failure. Returns the matching
    notifications on success so callers can avoid re-fetching them.

    ``for_read``: the check that lets a pending approver read the entity
    (``caller_is_pending_reviewer``, #1117). Notifications already handled
    (an approver who decided while the step waits for others) don't count,
    nor a shared role or group row whose ``decided_by_users`` names the caller
    (they decided the step through another target, #1552).

    ``own_access_request_allowed``: a workspace admin or a direct Ontos admin
    (``can_waive_separation_of_duties``) may decide their own access request (the
    override is audited by the caller); anyone else gets ``own_access_request_approval``.

    ``rows`` and ``pending_step``: what the caller already read (the execution's
    approval notifications, the step it waits at), so a caller checking many
    executions or doing more with one doesn't read them again (#1341).

    NOTE: name kept generic (``_assert_caller_authorized_for_execution``)
    so PR L can lift this for ``resume_workflow`` / similar.
    """
    if pending_step is _LOOKUP:
        pending_step = _pending_step_id(db, execution_id)
    candidates = [
        n for n in _find_approval_notifications_for_execution(db, execution_id, rows)
        if (n.recipient or n.recipient_role_id) and _is_for_step(n, pending_step)
        and not (for_read and (is_handled(n) or has_decided(n, user_info)))
    ]
    if not candidates:
        raise HTTPException(
            status_code=403,
            detail="You are not an authorized approver for this execution",
        )
    if _is_own_definition_change_request(db, execution_id, user_info):
        raise HTTPException(
            status_code=403,
            # code: translated by the UI (workflows:approvalResponse.errors.*)
            detail={
                'code': 'own_change_request_approval',
                'message': "You can't approve your own change request.",
            },
        )
    if not for_read and not own_access_request_allowed and _is_own_access_request(
        db, execution_id, user_info,
    ):
        raise HTTPException(
            status_code=403,
            # code: translated by the UI (workflows:approvalResponse.errors.*)
            detail={
                'code': 'own_access_request_approval',
                'message': "You can't decide your own access request.",
            },
        )
    if _is_own_review_request(db, execution_id, pending_step, user_info):
        raise HTTPException(
            status_code=403,
            # code: translated by the UI (workflows:approvalResponse.errors.*)
            detail={
                'code': 'own_review_approval',
                'message': "You can't approve your own review request.",
            },
        )
    if _is_own_owner_approval(db, execution_id, pending_step, user_info):
        raise HTTPException(
            status_code=403,
            # code: translated by the UI (workflows:approvalResponse.errors.*)
            detail={
                'code': 'own_owner_approval',
                'message': "This approval is for the owners; you can't approve your own request.",
            },
        )
    for notification in candidates:
        if notifications_manager.can_user_access_notification(
            db=db, notification=notification, user_info=user_info, strict=True,
        ):
            return candidates
    raise HTTPException(
        status_code=403,
        detail="You are not an authorized approver for this execution",
    )


def _mark_step_notifications_handled(
    db: Session,
    execution_id: str,
    step_id: Optional[str],
    approved: bool,
    user_email: Optional[str],
    decision: Optional[str] = None,
    only_ids: Optional[Collection[str]] = None,
    rows: Optional[List[NotificationDb]] = None,
) -> None:
    """Mark the approval notifications of ``step_id`` not yet handled as handled.

    Read ones too: an approver who opened the notification in the bell still
    sees it in My actions until it is handled. Notifications of later steps,
    created while the workflow resumed, stay open for their approvers.
    ``decision`` overrides approved / rejected (``cancelled`` when an admin
    cancels the step). ``only_ids`` limits the marking to the notifications
    open before a resume: a workflow that loops back into the same step opens
    a new round that must stay open. ``rows``: the execution's approval notifications,
    already read by the caller.
    """
    open_rows = (open_execution_approvals(db, execution_id) if rows is None
                 else [n for n in rows if not is_handled(n)])
    for notif in open_rows:
        if only_ids is not None and notif.id not in only_ids:
            continue
        try:
            payload = notif.action_payload
            if isinstance(payload, str):
                payload = json.loads(payload)
            if (
                payload
                and payload.get('execution_id') == execution_id
                and _is_for_step(notif, step_id)
            ):
                notif.read = True
                # Mark the action as handled with decision info
                payload['handled'] = True
                payload['decision'] = decision or ('approved' if approved else 'rejected')
                payload['handled_by'] = user_email
                payload['handled_at'] = utc_now().isoformat()
                notif.action_payload = json.dumps(payload)
                db.add(notif)
        except (json.JSONDecodeError, TypeError):
            continue


def _record_decider_on_shared_rows(
    db: Session,
    execution_id: str,
    step_id: Optional[str],
    decisions: List[Dict[str, Any]],
    *,
    decider: Optional[UserInfo],
    decides_for: Optional[Callable[[Optional[str], Optional[str]], bool]],
    open_ids: Collection[str],
    rows: Optional[List[NotificationDb]] = None,
) -> None:
    """Record ``decider`` in ``decided_by_users`` on the shared rows of this round they are in.

    One person decides once per step (#1552), so every group or role row of the round the
    decider is a member of (``decides_for``) leaves their lists, a row another member already
    filled included; not their own user row, nor the row they filled. The round's rows are
    those open before the decision (``open_ids``) and those a decision of this round handled
    (``handled_at`` is that decision's ``at``): an earlier round's rows, and those a loop-back
    opens, are left alone. Other approvers' own rows don't learn who decided.
    """
    from src.common.workflow_executor import approver_key

    # The identity the decision stored (``decided_by`` of the executor's record)
    decided_by = (getattr(decider, 'email', None) or getattr(decider, 'username', None))
    if not decided_by or decides_for is None:
        return
    own_names = {
        str(v).strip().lower() for v in (
            getattr(decider, 'email', None), getattr(decider, 'username', None),
        ) if v
    }
    if not any(str(d.get('decided_by') or '').strip().lower() in own_names for d in decisions):
        return  # the call ended the step on a stored rejection; this user decided nothing
    by_key = {approver_key(d.get('target') or '', d.get('role_id')): d for d in decisions}
    for notif in (execution_approvals(db, execution_id) if rows is None else rows):
        try:
            payload = json.loads(notif.action_payload or '{}')
        except (TypeError, ValueError):
            continue
        if payload.get('execution_id') != execution_id or not _is_for_step(notif, step_id):
            continue
        if (notif.recipient or '').strip().lower() in own_names:
            continue
        decision = by_key.get(approver_key(
            notif.recipient or notif.recipient_role_id or '', notif.recipient_role_id,
        ))
        filled_by = str((decision or {}).get('decided_by') or '').strip().lower()
        if filled_by in own_names:
            continue
        this_round = notif.id in open_ids or (
            decision is not None and is_handled(notif)
            and payload.get('handled_at') == decision.get('at')
        )
        if not this_round or not decides_for(notif.recipient, notif.recipient_role_id):
            continue
        if add_decided_by_users(payload, [decided_by]):
            notif.action_payload = json.dumps(payload)
            db.add(notif)


def _mark_decided_approver_notifications(
    db: Session,
    execution_id: str,
    step_id: Optional[str],
    decisions: List[Dict[str, Any]],
    *,
    decider: Optional[UserInfo] = None,
    decides_for: Optional[Callable[[Optional[str], Optional[str]], bool]] = None,
    rows: Optional[List[NotificationDb]] = None,
) -> None:
    """Mark handled the approval notifications of the targets that decided.

    For a require_all step still waiting for others (#1119): the notification
    of each decided target (a user, a group, a role) is handled, the others
    stay open. The shared rows of the round ``decider`` is a member of then
    record that they decided the step (``_record_decider_on_shared_rows``).
    """
    from src.common.workflow_executor import approver_key

    by_key = {approver_key(d.get('target') or '', d.get('role_id')): d for d in decisions}
    open_rows = (open_execution_approvals(db, execution_id) if rows is None
                 else [n for n in rows if not is_handled(n)])
    for notif in open_rows:
        try:
            payload = json.loads(notif.action_payload or '{}')
        except (TypeError, ValueError):
            continue
        if payload.get('execution_id') != execution_id or not _is_for_step(notif, step_id):
            continue
        decision = by_key.get(approver_key(
            notif.recipient or notif.recipient_role_id or '', notif.recipient_role_id,
        ))
        if decision is None:
            continue
        notif.read = True
        payload.update({
            'handled': True,
            'decision': decision.get('decision'),
            'handled_by': decision.get('decided_by'),
            'handled_at': decision.get('at'),
        })
        notif.action_payload = json.dumps(payload)
        db.add(notif)
    _record_decider_on_shared_rows(
        db, execution_id, step_id, decisions, decider=decider, decides_for=decides_for,
        open_ids={n.id for n in open_rows}, rows=rows,
    )


def _no_longer_pending() -> HTTPException:
    """409 for a decision on an approval that is no longer pending (#1119)."""
    return HTTPException(
        status_code=409,
        # code: translated by the UI (workflows:approvalResponse.errors.*)
        detail={
            'code': 'approval_no_longer_pending',
            'message': "This approval has already been decided.",
        },
    )


def _assert_approval_still_pending(
    db: Session,
    notifications_manager: NotificationsManager,
    execution_id: str,
    step_id: Optional[str],
    user_info: UserInfo,
    rows: Optional[List[NotificationDb]] = None,
) -> None:
    """Refuse with 409 a decision on an approval step that has ended (#1119).

    The step ended when the execution is no longer paused (every approver
    approved, someone rejected, or it was cancelled), or, when the caller
    names the step (``step_id``, from the notification), when the execution
    has moved on to another step. Only callers who were approvers of that
    step get the 409; anyone else gets the 403 of the per-execution check
    (a decision for an ended step never applies to the current one).
    """
    from src.db_models.process_workflows import WorkflowExecutionDb

    execution = db.get(WorkflowExecutionDb, execution_id)
    if execution is None:
        return
    if execution.status == 'paused' and (not step_id or step_id == execution.current_step_id):
        return
    for notification in _find_approval_notifications_for_execution(db, execution_id, rows):
        if not (notification.recipient or notification.recipient_role_id):
            continue
        if step_id and not _is_for_step(notification, step_id):
            continue
        if notifications_manager.can_user_access_notification(
            db=db, notification=notification, user_info=user_info,
        ):
            raise _no_longer_pending()
    raise HTTPException(
        status_code=403,
        detail="You are not an authorized approver for this execution",
    )


def _respond_to_pending_approval(
    db: Session,
    request: Request,
    audit_manager: Any,
    current_user: Optional[UserInfo],
    execution_id: str,
    approved: bool,
    required: Dict[str, Any],
    decides_for: Optional[Callable[[Optional[str], Optional[str]], bool]] = None,
    audit_details: Optional[Dict[str, Any]] = None,
    rows: Optional[List[NotificationDb]] = None,
) -> Dict[str, Any]:
    """Answer a require_all decision that doesn't end the step (#1119).

    ``decides_for``: the caller's recipient check, to tell the shared rows they
    are a member of (see ``_mark_decided_approver_notifications``). ``audit_details``:
    more for the audit entry (an admin's override).
    """
    if required['outcome'] == 'not_an_approver':
        raise HTTPException(
            status_code=403,
            # code: translated by the UI (workflows:approvalResponse.errors.*)
            detail={
                'code': 'approval_not_an_approver',
                'message': "Only the approvers of this step can decide it.",
            },
        )
    if required['outcome'] == 'already_decided':
        raise HTTPException(
            status_code=409,
            # code: translated by the UI (workflows:approvalResponse.errors.*)
            detail={
                'code': 'approval_already_decided',
                'message': "You have already decided this approval.",
            },
        )
    if required['outcome'] == 'no_longer_pending':
        raise _no_longer_pending()
    _mark_decided_approver_notifications(
        db, execution_id, _pending_step_id(db, execution_id), required['decisions'],
        decider=current_user, decides_for=decides_for, rows=rows,
    )
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='HANDLE_APPROVAL',
        success=True,
        details={
            'execution_id': execution_id, 'approved': approved,
            'pending_approvers': required['pending_approvers'],
            **(audit_details or {}),
        },
    )
    db.commit()
    return {
        'execution_id': execution_id,
        'status': 'paused',
        'pending_approvers': required['pending_approvers'],
        'message': "Decision recorded; waiting for the other approvers",
    }


@router.post("/handle-approval")
async def handle_workflow_approval(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    executor: WorkflowExecutor = Depends(get_workflow_executor),
    notifications_manager: NotificationsManager = Depends(get_notifications_manager),
    # No feature-level gate: authenticated callers only. Authorization is
    # the per-execution check below (`_assert_caller_authorized_for_execution`):
    # the caller must be a recipient / role member of this execution's
    # approval notification (admins may act on any approval).
    #
    # History: `settings:READ_WRITE` (pre-PR-K), `notifications:READ_WRITE`
    # (PR K), `notifications:READ_ONLY` (PR L). Since the RBAC refactor
    # (55af9736) `notifications` is admin-only ("end users see their own
    # notifications without this permission"), so READ_ONLY can no longer be
    # granted and the outer gate rejected every non-admin approver (#971).
    # Approvers who hold only a business role have no app role at all, so
    # any feature-level gate would still reject them.
) -> Dict[str, Any]:
    """Handle a workflow approval from a notification action.

    This is the endpoint called when a user responds to an approval notification
    with action_type='workflow_approval'. It finds the execution from the
    action_payload and resumes it.

    Request body:
        - execution_id: str - ID of the paused execution
        - approved: bool - Whether the request was approved
        - message: Optional[str] - Message/reason from the approver (e.g. from default approval response workflow)
        - reason: Optional[str] - Reason for the decision (alias for message)
    """
    # The caller's app roles: read once for every check of the decision (#1341)
    with notifications_manager.roles_read_once():
        return await _handle_workflow_approval(
            request, db, audit_manager, current_user, executor, notifications_manager,
        )


async def _handle_workflow_approval(
    request: Request,
    db: Session,
    audit_manager: Any,
    current_user: Optional[UserInfo],
    executor: WorkflowExecutor,
    notifications_manager: NotificationsManager,
) -> Dict[str, Any]:
    """``POST /handle-approval`` (see ``handle_workflow_approval``)."""
    try:
        body = await request.json()
        execution_id = body.get('execution_id')
        approved = body.get('approved', False)
        message = body.get('message') or body.get('reason')
        # The step the caller decides, from the notification (optional)
        step_id = body.get('step_id') if isinstance(body.get('step_id'), str) else None
        # Request clarification: neither approved nor rejected; the step's
        # on_clarify branch runs, with the approver's message
        clarify = body.get('clarify') is True

        if not execution_id:
            raise HTTPException(status_code=400, detail="execution_id is required")
        if clarify:
            approved = False
            if not str(message or '').strip():
                raise HTTPException(status_code=400, detail={
                    'code': 'clarification_message_required',
                    'message': 'A clarification needs the message for the requester',
                    'params': {},
                })
            refusal = executor.clarify_refusal(execution_id)
            if refusal:
                raise HTTPException(status_code=400, detail={
                    'code': refusal,
                    'message': 'This approval step does not take a clarification',
                    'params': {},
                })

        # The execution's approval notifications, read once for the checks (#1341).
        # The bookkeeping reads them once more, after the decision is serialized
        # (``decided_rows`` below), so it doesn't write from rows a concurrent
        # decision changed meanwhile. (The roles: see the caller.)
        approval_rows = execution_approvals(db, execution_id)

        # A late decision, on a step that has ended: 409, not 404 (#1119)
        _assert_approval_still_pending(
            db, notifications_manager, execution_id, step_id, current_user,
            rows=approval_rows,
        )

        # An access request: a workspace admin or a direct Ontos admin may decide their
        # own (can_waive_separation_of_duties), an Ontos admin may grant more than was
        # requested (the rules of the Access Grants page too); audited as overrides
        access_request_id = _access_request_of_execution(db, execution_id)
        access_admin = bool(access_request_id) and is_ontos_admin(request, current_user)
        access_waiver = bool(access_request_id) and can_waive_separation_of_duties(
            request, current_user,
        )

        # Per-execution authorization (PR K). Raises 403 if the caller
        # isn't a recipient/role-member of any approval notification for
        # this execution. Must run BEFORE resume_workflow side effects.
        _assert_caller_authorized_for_execution(
            db=db,
            notifications_manager=notifications_manager,
            execution_id=execution_id,
            user_info=current_user,
            own_access_request_allowed=access_waiver,
            rows=approval_rows,
        )

        # An access request: still pending (locked until the commit) and, to approve it,
        # terms that only narrow it (an admin's may go past it); checked before the
        # workflow state changes
        access_manager = access_row = access_terms = None
        overridden: List[str] = []
        narrowed_from: Optional[tuple] = None
        if access_request_id:
            from src.controller.access_grants_manager import (
                ACCESS_DECISION_KEY, OVERRIDE_SELF_APPROVAL, OVERRIDE_TERMS,
                terms_exceed_request, terms_record,
            )

            access_manager = _access_grants_manager(request, notifications_manager)
            access_row = _lock_pending_access_request(db, access_manager, access_request_id)
            if access_waiver and _is_own_access_request(db, execution_id, current_user):
                overridden.append(OVERRIDE_SELF_APPROVAL)
            if approved:
                access_terms = _checked_access_terms(
                    db, access_manager, access_row, body, admin=access_admin,
                )
                if terms_exceed_request(access_row, access_terms):
                    overridden.append(OVERRIDE_TERMS)

        # require_all (#1119): each resolved approver decides once (a user for
        # themselves, any one member for a group or role). The execution stays
        # paused until all have approved; any rejection resumes it as rejected.
        decides_for = notifications_manager.recipient_matcher(current_user)
        required = None if clarify else executor.record_required_approval(
            execution_id,
            bool(approved),
            decides_for=decides_for,
            user_email=current_user.email if current_user else None,
            username=current_user.username if current_user else None,
            reason=message,
        )
        # Read again, now that the decision holds the execution's lock (taken by
        # record_required_approval; a clarification takes it in resume_workflow, and
        # its bookkeeping reads the rows after the resume, below): the copies read for
        # the checks are expired first, so another decision's changes to these rows
        # aren't overwritten. Flushed first: expiring drops changes not yet flushed.
        db.flush()
        for row in approval_rows:
            db.expire(row)
        decided_rows = execution_approvals(db, execution_id)
        if access_terms and required is not None and required['outcome'] in (
            'pending', 'approved',
        ):
            # Kept with the decision: the step grants the narrowest of every approver's
            executor.record_decision_terms(
                execution_id, (current_user.email or current_user.username) if current_user
                else None, terms_record(access_terms),
            )
        if required is not None and required['outcome'] in (
            'pending', 'already_decided', 'no_longer_pending', 'not_an_approver',
        ):
            return _respond_to_pending_approval(
                db, request, audit_manager, current_user, execution_id, bool(approved),
                required, decides_for, audit_details=_override_details(overridden),
                rows=decided_rows,
            )

        user_email = current_user.email if current_user else None
        # require_all: the step's outcome follows every stored decision, so a
        # rejection stored earlier fails it even if this decision approves
        rejection = (required or {}).get('rejection')
        if required is not None:
            approved = required['outcome'] == 'approved'
            if rejection:
                user_email = rejection.get('decided_by') or user_email
                message = rejection.get('reason')
            if approved and access_row is not None:
                # Every approver's checked terms count: the narrowest of them is granted
                access_terms = _narrowest_terms(required['decisions'], access_terms)
        if approved and access_row is not None:
            # An earlier approval step's narrowing holds (read before this step's own
            # result is stored; the reconciliation reads the last step's record)
            sent_terms = access_terms
            access_terms = _narrowest_terms(
                _earlier_step_terms(db, execution_id), access_terms,
            )
            if access_terms != sent_terms:
                narrowed_from = sent_terms
            # The override is what is granted: terms an earlier step cut are no override
            from src.controller.access_grants_manager import OVERRIDE_TERMS as _TERMS
            overridden = [o for o in overridden if o != _TERMS]
            if terms_exceed_request(access_row, access_terms):
                overridden.append(_TERMS)
        # Resuming may pause at the next approval step and notify its
        # approvers; only the notifications of the step decided now are marked.
        decided_step = _pending_step_id(db, execution_id)
        open_before = {n.id for n in decided_rows if not is_handled(n)}

        # Resume the workflow. The caller passed the per-execution check, so
        # the decision counts as the approval step's (e.g. for the certified
        # deprecation guard); a plain resume doesn't.
        from src.controller.certified_deprecation_guard import eligible_approver
        with eligible_approver(
            current_user.email if current_user else None,
            current_user.username if current_user else None,
        ):
            # Off the event loop (the steps after it can be long); the thread
            # sees eligible_approver's context variable
            try:
                result = await run_in_threadpool(
                    executor.resume_workflow,
                    execution_id=execution_id,
                    step_result=approved,
                    result_data={
                        'message': message,
                        'reason': message,
                        'decision': (
                            'clarify' if clarify else ('approved' if approved else 'rejected')
                        ),
                        # Kept with the step: applied later if recording it below fails
                        **({ACCESS_DECISION_KEY: _access_decision_record(
                            access_row, bool(approved), user_email, access_terms, message,
                        )} if access_row is not None else {}),
                    },
                    user_email=user_email,
                    clarify=clarify,
                )
            except ClarifyNotSupportedError as e:
                raise HTTPException(status_code=400, detail={
                    'code': e.code, 'message': str(e), 'params': {},
                }) from e

        if not result:
            # Another decision ended the step meanwhile: 409, as above
            _assert_approval_still_pending(
                db, notifications_manager, execution_id, step_id, current_user,
            )
            raise HTTPException(
                status_code=404,
                detail="Execution not found or not in paused state"
            )

        # Read again after the resume: it committed (the lock is released, the rows
        # read before it are expired, one may have been deleted meanwhile). Those it
        # creates (the next step's) are left out by only_ids / open_ids
        resumed_rows = execution_approvals(db, execution_id)
        _mark_step_notifications_handled(
            db, execution_id, decided_step, approved, user_email, only_ids=open_before,
            decision='clarify' if clarify else None, rows=resumed_rows,
        )
        if required is not None:
            # A decision that ends a require_all step: the shared rows of its round too
            _record_decider_on_shared_rows(
                db, execution_id, decided_step, required['decisions'],
                decider=current_user, decides_for=decides_for, open_ids=open_before,
                rows=resumed_rows,
            )

        access_decision, access_failed = None, False
        agreements: list = []
        if access_row is not None:
            access_decision, access_failed = _record_access_decision(
                db, access_manager, access_row, bool(approved), result.status,
                user_email, access_terms, message, execution_id=execution_id, agreements=agreements,
                self_approved=OVERRIDE_SELF_APPROVAL in overridden,
            )

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='process-workflows',
            action='HANDLE_APPROVAL',
            success=True,
            details={
                'execution_id': execution_id, 'approved': approved, 'clarify': clarify,
                **({'access_grant': access_decision} if access_decision else {}),
                **({ACCESS_DECISION_FAILED: True} if access_failed else {}),
                **({'narrowed_by_earlier_step': True} if narrowed_from else {}),
                **_override_details(overridden),
            },
        )

        db.commit()
        # Agreements recorded by the decision: delivered after the commit, as on the page path (#1772).
        access_agreements.deliver_after_commit(db, agreements, user_email, revoke=False)
        if access_decision:
            try:
                access_manager.mark_request_notifications_handled(db, access_row.id)
            except Exception:
                logger.warning("Could not mark the access request's notifications handled",
                               exc_info=True)

        outcome = 'clarification requested' if clarify else ('approved' if approved else 'rejected')
        logger.info(f"Workflow approval handled for execution {execution_id}: {outcome}")
        
        response = {
            'execution_id': result.id,
            'status': result.status.value,
            'message': (
                'Clarification requested successfully' if clarify
                else f"Request {'approved' if approved else 'rejected'} successfully"
            ),
        }
        if access_failed:
            # The workflow has the decision; the request gets it on a later pass
            # code: translated by the UI (workflows:approvalResponse.accessDecision.*)
            response['warning'] = {
                'code': ACCESS_DECISION_FAILED,
                'message': (
                    "The decision was recorded, but the access request could not be "
                    "updated yet. It is retried automatically."
                ),
                'params': {'access_request': str(access_row.id)},
            }
        if narrowed_from and access_terms:
            # code: translated by the UI (workflows:approvalResponse.accessDecision.*)
            response.setdefault('warning', {
                'code': ACCESS_TERMS_NARROWED,
                'message': "An earlier approval step granted less than you chose.",
                'params': {
                    'sent_days': narrowed_from[0], 'sent_level': narrowed_from[1],
                    'granted_days': access_terms[0], 'granted_level': access_terms[1],
                },
            })
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error handling workflow approval: {e}")
        raise HTTPException(status_code=500, detail="Failed to handle approval")


# ============================================================================
# Execution Administration Endpoints
# ============================================================================

def _cancel_paused_approval(
    db: Session,
    request: Request,
    audit_manager: Any,
    current_user: Optional[UserInfo],
    executor: WorkflowExecutor,
    execution_id: str,
) -> Optional[Dict[str, Any]]:
    """Cancel an execution paused at an approval step: an admin override (#1119).

    Admins may cancel a waiting approval, never decide it for the approvers:
    the step ends as failed with reason ``cancelled_by_admin``, the workflow
    follows its ``on_fail`` (so the requester is told when the workflow does
    so), the step's open approval notifications are handled as ``cancelled``
    and the cancel is audited as an override. A later decision gets 409.
    Returns None when the execution isn't paused at an approval step.
    """
    cancelled_by = (current_user.email or current_user.username) if current_user else None
    step_id = _pending_step_id(db, execution_id)
    # An on_fail back into the same step opens a new round, which stays open
    open_before = open_approval_ids(db, execution_id)
    result = executor.cancel_paused_approval(execution_id, cancelled_by=cancelled_by)
    if result is None:
        return None
    _mark_step_notifications_handled(
        db, execution_id, step_id, False, cancelled_by, decision='cancelled',
        only_ids=open_before,
    )
    db.commit()
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='CANCEL_EXECUTION',
        success=True,
        details={
            'execution_id': execution_id, 'override': True,
            'reason': 'cancelled_by_admin', 'step_id': step_id,
            'status': result.status.value,
        },
    )
    logger.info(
        "Approval step %s of execution %s cancelled by %s, now %s",
        step_id, execution_id, cancelled_by, result.status.value,
    )
    return {
        'execution_id': result.id,
        'status': result.status.value,
        # code: translated by the UI (workflows:view.messages.*)
        'code': 'cancelled_by_admin',
        'params': {'status': result.status.value},
        'message': "Approval cancelled; the workflow followed its failure path",
    }


@router.post("/executions/{execution_id}/cancel")
async def cancel_execution(
    execution_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    executor: WorkflowExecutor = Depends(get_workflow_executor),
    _: bool = Depends(PermissionChecker('process-workflows', FeatureAccessLevel.ADMIN)),
) -> Dict[str, Any]:
    """Cancel a running or paused workflow execution.
    
    Requires ADMIN permission. Running and paused executions can be cancelled.
    An execution paused at an approval step isn't just stopped: the step fails
    with reason ``cancelled_by_admin`` and the workflow follows its ``on_fail``
    (#1119), see ``_cancel_paused_approval``.
    """
    user_email = current_user.email if current_user else None

    cancelled = _cancel_paused_approval(
        db, request, audit_manager, current_user, executor, execution_id,
    )
    if cancelled is not None:
        return cancelled

    result = workflow_execution_repo.cancel(db, execution_id, cancelled_by=user_email)
    
    if not result:
        raise HTTPException(
            status_code=404,
            detail="Execution not found or cannot be cancelled (must be running or paused)"
        )
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='CANCEL_EXECUTION',
        success=True,
        details={'execution_id': execution_id}
    )
    
    logger.info(f"Execution {execution_id} cancelled by {user_email}")
    
    return {
        'execution_id': result.id,
        'status': result.status,
        'message': 'Execution cancelled successfully',
    }


@router.post("/executions/{execution_id}/retry")
async def retry_execution(
    execution_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    executor: WorkflowExecutor = Depends(get_workflow_executor),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker('process-workflows', FeatureAccessLevel.ADMIN)),
    wait: bool = Query(True, description="False: re-run in the background and answer 202 Accepted (poll GET /executions/{id})"),
) -> Dict[str, Any]:
    """Retry a failed workflow execution from the beginning.
    
    Requires ADMIN permission. Only failed executions can be retried.
    Resets the execution state and re-runs all steps.
    """
    stored = workflow_execution_repo.get(db, execution_id)
    if getattr(stored, "gate_key", None) is not None:
        # A before_publish gate run (#996) is for one entity version and gate definition,
        # and one may be open per version: publishing again starts the new run
        raise HTTPException(status_code=409, detail={
            'code': 'publish_gate_run_retry',
            'message': "A before_publish gate run isn't retried: publish the entity again "
                       "to start a new run.",
        })
    stored_workflow = process_workflow_repo.get(db, stored.workflow_id) if stored else None
    if stored_workflow is not None:
        _require_settings_write_for_maturity_steps(
            stored_workflow.steps, auth_manager, current_user, request,
        )
    # Reset the execution
    reset_result = workflow_execution_repo.reset_for_retry(db, execution_id)
    
    if not reset_result:
        raise HTTPException(
            status_code=404,
            detail="Execution not found or cannot be retried (must be failed)"
        )
    
    # Re-execute the workflow
    try:
        workflow = process_workflow_repo.get(db, reset_result.workflow_id)
        if not workflow:
            raise HTTPException(status_code=404, detail="Associated workflow not found")
        
        # Rebuild the trigger context as resume_workflow does: the steps need
        # its trigger type too (an on_delete entity is gone, a before_create
        # one isn't stored yet), not only its entity fields.
        trigger_context = None
        if reset_result.trigger_context:
            try:
                trigger_context = TriggerContext(**json.loads(reset_result.trigger_context))
            except (ValueError, TypeError):
                pass
        trigger_data = trigger_context.model_dump() if trigger_context else {}

        # Get entity data from trigger context
        entity_data = trigger_data.get('entity_data', {}) or {}

        if not wait:
            audit_manager.log_action(
                db=db,
                username=current_user.username if current_user else 'unknown',
                ip_address=request.client.host if request.client else None,
                feature='process-workflows',
                action='RETRY_EXECUTION',
                success=True,
                details={'execution_id': execution_id, 'background': True}
            )
            _submit_manual_run(
                _run_retry_in_background, workflow.id, execution_id, entity_data,
                trigger_data.get('entity_type', 'unknown'), trigger_data.get('entity_id', ''),
                trigger_data.get('entity_name'), trigger_data.get('user_email'), trigger_context,
            )
            return _accepted({
                'execution_id': execution_id,
                'status': ExecutionStatus.RUNNING.value,
                'message': 'Execution retry started',
            }, execution_id)

        # Off the event loop, as a manual run (execute_workflow route)
        result = await run_in_threadpool(
            executor.execute_workflow,
            workflow,
            entity_data,  # positional argument
            entity_type=trigger_data.get('entity_type', 'unknown'),
            entity_id=trigger_data.get('entity_id', ''),
            entity_name=trigger_data.get('entity_name'),
            user_email=trigger_data.get('user_email'),
            trigger_context=trigger_context,
            execution_id=execution_id,  # Reuse the same execution record
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='process-workflows',
            action='RETRY_EXECUTION',
            success=True,
            details={'execution_id': execution_id}
        )
        
        logger.info(f"Execution {execution_id} retried, new status: {result.status}")
        
        return {
            'execution_id': result.id,
            'status': result.status.value,
            'message': 'Execution retry initiated',
        }
    except Exception as e:
        logger.exception(f"Error retrying execution {execution_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to retry execution: {str(e)}")


@router.delete("/executions/{execution_id}")
async def delete_execution(
    execution_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker('process-workflows', FeatureAccessLevel.ADMIN)),
) -> Dict[str, Any]:
    """Delete a workflow execution.
    
    Requires ADMIN permission. Running and paused executions should be
    cancelled before deletion.
    """
    # Check if execution exists and its status
    execution = workflow_execution_repo.get(db, execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")
    
    if execution.status in ('running', 'paused'):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete {execution.status} execution. Cancel it first."
        )
    
    success = workflow_execution_repo.delete(db, execution_id)
    
    if not success:
        raise HTTPException(status_code=500, detail="Failed to delete execution")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature='process-workflows',
        action='DELETE_EXECUTION',
        success=True,
        details={'execution_id': execution_id}
    )
    
    logger.info(f"Execution {execution_id} deleted")
    
    return {
        'message': 'Execution deleted successfully',
        'execution_id': execution_id,
    }


@router.get("/executions/{execution_id}")
async def get_execution(
    execution_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
) -> Dict[str, Any]:
    """Get detailed information about a workflow execution.
    
    Returns the execution with all step execution details. Gated like the
    executions list (the Workflows settings page, its only caller): the
    details carry the trigger context and the steps' raw errors, which every
    role's ``process-workflows`` read access must not open.
    """
    execution = workflow_execution_repo.get(db, execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")
    
    # Get workflow for additional context
    workflow = process_workflow_repo.get(db, execution.workflow_id) if execution.workflow_id else None
    
    # Parse trigger context
    trigger_context = {}
    if execution.trigger_context:
        try:
            trigger_context = json.loads(execution.trigger_context)
        except json.JSONDecodeError:
            pass
    
    # Get current step name
    current_step_name = None
    if execution.current_step_id and workflow and workflow.steps:
        for step in workflow.steps:
            if step.step_id == execution.current_step_id:
                current_step_name = step.name or execution.current_step_id
                break
    
    # Build step executions list
    step_executions = []
    for se in (execution.step_executions or []):
        step_executions.append({
            'id': se.id,
            'step_id': se.step_id,
            'step_key': se.step_key,
            'step_name': se.step_name,
            'status': se.status,
            'passed': se.passed,
            'result_data': public_result_data(se.result_data),
            'error_message': se.error_message,
            'message': se.message,
            'duration_ms': se.duration_ms,
            'started_at': se.started_at.isoformat() if se.started_at else None,
            'finished_at': se.finished_at.isoformat() if se.finished_at else None,
        })
    
    return {
        'id': execution.id,
        'workflow_id': execution.workflow_id,
        'workflow_name': workflow.name if workflow else None,
        'status': execution.status,
        'current_step_id': execution.current_step_id,
        'current_step_name': current_step_name,
        'success_count': execution.success_count,
        'failure_count': execution.failure_count,
        'error_message': execution.error_message,
        **_execution_error_code(execution.error_message, execution.step_executions),
        'triggered_by': execution.triggered_by,
        'started_at': execution.started_at.isoformat() if execution.started_at else None,
        'finished_at': execution.finished_at.isoformat() if execution.finished_at else None,
        'entity_type': trigger_context.get('entity_type'),
        'entity_id': trigger_context.get('entity_id'),
        'entity_name': trigger_context.get('entity_name'),
        'step_executions': step_executions,
        'workflow_steps': [
            {
                'step_id': s.step_id,
                'name': s.name,
                'step_type': s.step_type,
                'order': s.order,
            }
            for s in (workflow.steps if workflow else [])
        ],
    }


def register_routes(app):
    """Register workflow routes with the FastAPI app."""
    app.include_router(router)
    logger.info("Workflow routes registered with prefix /api/workflows")

