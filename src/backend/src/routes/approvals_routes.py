from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from src.common.dependencies import DBSessionDep, CurrentUserDep
from src.common.authorization import (
    PermissionChecker,
    get_user_details_from_sdk,
    resolve_effective_permissions,
)
from src.common.features import FeatureAccessLevel
from src.controller.approvals_manager import ApprovalsManager
from src.controller.agreement_wizard_manager import AgreementWizardManager
from src.controller.workflows_manager import WorkflowsManager
from src.models.data_products import OnBehalfOf
from src.models.users import UserInfo
from src.repositories.agreement_wizard_sessions_repository import agreement_wizard_sessions_repo
from src.common.database import get_db
from src.routes.workflows_routes import enforce_wizard_permission
from src.common.logging import get_logger


logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Approvals"])


def get_approvals_manager(request: Request) -> ApprovalsManager:
    """Dependency provider for ApprovalsManager."""
    manager = getattr(request.app.state, 'approvals_manager', None)
    if not manager:
        # Create on-demand if not in app.state
        logger.warning("ApprovalsManager not found in app.state, creating new instance")
        manager = ApprovalsManager()
    return manager


def get_agreement_wizard_manager(
    db: DBSessionDep,
    request: Request,
) -> AgreementWizardManager:
    """Get AgreementWizardManager with optional PDF storage path and notifications from app.state."""
    storage_base_path = getattr(request.app.state, 'agreement_pdf_volume_path', None)
    notifications_manager = getattr(request.app.state, 'notifications_manager', None)
    return AgreementWizardManager(
        db,
        storage_base_path=storage_base_path,
        notifications_manager=notifications_manager,
    )


def _resolve_trigger_type_for_workflow(db, workflow_id: str) -> Optional[str]:
    """Look up the trigger type for a workflow_id without instantiating heavy
    state. Returns ``None`` if the workflow is missing — callers fall back to
    a 404 from the underlying manager call.
    """
    if not workflow_id:
        return None
    workflow = WorkflowsManager(db).get_workflow(workflow_id)
    if not workflow:
        return None
    try:
        return workflow.trigger.type.value if workflow.trigger and workflow.trigger.type else None
    except AttributeError:
        return None


def _resolve_trigger_type_for_session(db, session_id: str) -> Optional[str]:
    """Look up the workflow trigger type for an existing wizard session."""
    session = agreement_wizard_sessions_repo.get(db, session_id)
    if not session:
        return None
    return _resolve_trigger_type_for_workflow(db, session.workflow_id)


def _resolve_entity_type_for_session(db, session_id: str) -> Optional[str]:
    """Look up the entity_type recorded on an existing wizard session so the
    permission gate can pick the entity-aware feature (e.g.
    for_request_status_change on ontology_concept -> semantic-models)."""
    session = agreement_wizard_sessions_repo.get(db, session_id)
    if not session:
        return None
    return getattr(session, "entity_type", None)


# Wizard sessions hold the requester's answers. Callers see their own
# sessions; reading other users' sessions needs the same level as reading
# their agreements (GET /approvals/agreements), aborting them needs admin.
SESSIONS_FEATURE_ID = 'settings-workflows'


async def _has_feature_level(
    feature_id: str,
    required_level: FeatureAccessLevel,
    user_details: UserInfo,
    request: Request,
) -> bool:
    """True when the user holds ``required_level`` on ``feature_id``.

    Same resolution as ``enforce_feature_permission``, without raising or
    logging a denial: here a missing level only narrows what the caller sees.
    """
    auth_manager = getattr(request.app.state, "authorization_manager", None)
    if not auth_manager or (not user_details.groups and not user_details.email):
        return False
    effective_permissions = await resolve_effective_permissions(
        user_details.email, user_details.groups, request, user_username=user_details.username,
    )
    return auth_manager.has_permission(effective_permissions, feature_id, required_level)


def _is_session_owner(session: Any, current_user: Optional[UserInfo]) -> bool:
    caller = (current_user.email if current_user else None) or ''
    owner = getattr(session, 'created_by', None) or ''
    return bool(caller) and caller.lower() == owner.lower()


async def _ensure_session_access(
    db,
    session_id: str,
    current_user: Optional[UserInfo],
    user_details: UserInfo,
    request: Request,
    *,
    others_level: Optional[FeatureAccessLevel],
) -> None:
    """404 unless the caller owns the session or holds ``others_level``.

    ``others_level=None`` restricts the action to the owner. A missing session
    passes through so the handler keeps its own not-found response. Non-owners
    get the same 404 as a missing session, so session ids can't be probed.
    """
    session = agreement_wizard_sessions_repo.get(db, session_id)
    if not session or _is_session_owner(session, current_user):
        return
    if others_level is not None and await _has_feature_level(
        SESSIONS_FEATURE_ID, others_level, user_details, request
    ):
        return
    raise HTTPException(status_code=404, detail="Session not found or not in progress")


@router.get('/approvals/sessions')
async def list_approval_sessions(
    request: Request,
    current_user: CurrentUserDep,
    limit: int = Query(50, ge=1, le=100),
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
):
    """List recent approval wizard sessions.

    Open to any authenticated user — reading the list of sessions you created
    should not require a separate feature permission. Callers with read access
    to workflow settings (``settings-workflows`` READ_ONLY, the level that
    reads agreements) see everyone's sessions; everyone else sees their own.
    """
    if await _has_feature_level(
        SESSIONS_FEATURE_ID, FeatureAccessLevel.READ_ONLY, user_details, request
    ):
        return wizard_manager.list_sessions(limit=limit)
    caller = current_user.email if current_user else None
    if not caller:
        return {"sessions": [], "total": 0}
    return wizard_manager.list_sessions(limit=limit, created_by=caller)


@router.get('/approvals/queue')
async def get_approvals_queue(
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager: ApprovalsManager = Depends(get_approvals_manager),
):
    """Items awaiting approval (contracts, products) that the caller may open (#1117).

    Open to callers with data-contracts **or** data-products read; each item
    type is filtered by its own read permission, so a 403 means the caller can
    read neither.

    Each entry links to the entity's page, so it is listed only when that page
    would show it: the queue must not disclose a draft whose page answers 404.

    * A product: the caller has data-products read and may read the product by
      id (``_caller_can_read_product``: published, data-products admin, owner,
      or pending reviewer of an open review or approval).
    * A contract: the caller has data-contracts read and may read the contract
      by id (``readable_contract``: published, data-contracts admin, or elevated
      for its version family as draft owner or owning-team member).
    """
    from src.common.authorization import has_feature_permission
    from src.routes.data_contracts_routes import contract_read_scope, get_data_contracts_manager
    from src.common.product_read_rule import is_product_read_admin
    from src.common.search_entity_visibility import readable_products
    from src.routes.data_product_routes import _caller_can_read_product

    # A failing check (5xx) propagates: it must not read as "no access" (403).
    read = FeatureAccessLevel.READ_ONLY
    reads_contracts = await has_feature_permission('data-contracts', read, current_user, request)
    reads_products = await has_feature_permission('data-products', read, current_user, request)
    if not (reads_contracts or reads_products):
        raise HTTPException(
            status_code=403,
            detail="Insufficient permissions: the approvals queue needs data-contracts "
                   "or data-products read.",
        )

    def can_see_product(product) -> bool:
        return reads_products and _caller_can_read_product(
            request, db, current_user, None, product,
        )

    # The same read rule as GET /api/data-contracts/{id}, so a listed contract opens.
    contract_scope = await contract_read_scope(request, db, current_user) if reads_contracts else None
    contracts_manager = get_data_contracts_manager(request) if reads_contracts else None

    def can_see_contract(contract) -> bool:
        return reads_contracts and contracts_manager.can_read_contract(db, contract, **contract_scope)

    # The same rules for all the rows at once, the caller's facts resolved once
    # per request (#1341): admin, teams and projects, the reviews and approvals
    # they can decide, and the app roles.
    try:
        products_admin = reads_products and is_product_read_admin(request, current_user)
    except Exception:
        # As the per-product gate: an admin check that fails denies (fail closed)
        logger.exception("Approvals queue: admin check failed; checking each product")
        products_admin = False
    notifications_manager = getattr(request.app.state, 'notifications_manager', None)

    def visible_products(rows) -> set:
        if not reads_products:
            return set()
        if products_admin:
            return {str(p.id) for p in rows}
        # A failing batch check raises, so the queue checks each row on its own
        # (``_visible_ids``) and hides only the rows whose check fails
        return readable_products(db, rows, current_user, notifications_manager,
                                 raise_errors=True)

    def visible_contracts(rows) -> set:
        if not reads_contracts:
            return set()
        return {str(c.id) for c in contracts_manager.readable_contracts(db, rows, **contract_scope)}

    try:
        return manager.get_approvals_queue(
            db,
            can_see_contract=can_see_contract,
            can_see_product=can_see_product,
            visible_contracts=visible_contracts,
            visible_products=visible_products,
        )
    except Exception:
        logger.exception("Failed to build approvals queue")
        raise HTTPException(status_code=500, detail="Failed to build approvals queue")


# --- Agreement wizard (approval workflows) ---

class CreateSessionBody(BaseModel):
    """Body for POST /api/approvals/sessions."""
    workflow_id: str = Field(..., description="Approval workflow ID")
    entity_type: str = Field(..., description="Entity type (e.g. data_contract, data_product, dataset)")
    entity_id: str = Field(..., description="Entity ID")
    completion_action: Optional[str] = Field(None, description="Action after complete, e.g. 'subscribe'")
    # when completion_action='subscribe', this OBO
    # is persisted on the session row and forwarded to dp.subscribe() when the
    # wizard completes — so wizard-completed subscriptions match the direct
    # /api/data-products/{id}/subscribe path.
    on_behalf_of: Optional[OnBehalfOf] = Field(
        None,
        description="Optional: subscribe on behalf of a group/SP (validated against workspace SCIM at subscribe time)",
    )


class SubmitStepBody(BaseModel):
    """Body for POST /api/approvals/sessions/{id}/steps."""
    step_id: str = Field(..., description="Step ID being submitted")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Step payload (e.g. reason, acceptances)")


@router.post('/approvals/sessions')
async def create_approval_session(
    request: Request,
    db: DBSessionDep,
    body: CreateSessionBody,
    current_user: CurrentUserDep,
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
) -> Dict[str, Any]:
    """Create a new agreement wizard session; returns session_id and first step.

    Permission gate is per-trigger via ``WIZARD_PERMISSION_DISPATCH`` —
    e.g. a Data Consumer with ``access-grants:READ_ONLY`` can start a
    ``for_request_access`` session even without ``data-contracts:READ_WRITE``.
    """
    trigger_type = _resolve_trigger_type_for_workflow(db, body.workflow_id)
    # 'subscribe' subscribes the caller to the entity when the session
    # completes. Only the subscription wizard, whose gate is data-products
    # access, may do that: other wizards (e.g. for_approval_response, which
    # any authenticated user may open) would otherwise subscribe users who
    # can't subscribe.
    if body.completion_action == 'subscribe' and trigger_type != 'for_subscribe':
        raise HTTPException(
            status_code=400,
            detail="completion_action 'subscribe' is only allowed for subscription workflows",
        )
    if trigger_type:
        # Skip the unknown-trigger 400: missing workflow falls through to the
        # manager call below, which surfaces a better 400/404 from the
        # underlying ValueError. raise_on_unknown=False keeps that contract.
        # entity_type (from the request body) selects the entity-aware gate for
        # shared triggers (e.g. for_request_status_change on ontology_concept).
        await enforce_wizard_permission(
            trigger_type, user_details, request,
            entity_type=body.entity_type, raise_on_unknown=False,
        )
    try:
        created_by = current_user.email if current_user else None
        return wizard_manager.create_session(
            workflow_id=body.workflow_id,
            entity_type=body.entity_type,
            entity_id=body.entity_id,
            completion_action=body.completion_action,
            created_by=created_by,
            on_behalf_of=body.on_behalf_of,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get('/approvals/sessions/{session_id}')
async def get_approval_session(
    request: Request,
    session_id: str,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
) -> Dict[str, Any]:
    """Get current step and step_results (for Back/refresh).

    Reading a session you created needs no separate feature permission.
    Other users' sessions need ``settings-workflows`` READ_ONLY (same as the
    sibling list endpoint); otherwise they answer 404.
    """
    await _ensure_session_access(
        db, session_id, current_user, user_details, request,
        others_level=FeatureAccessLevel.READ_ONLY,
    )
    data = wizard_manager.get_session(session_id)
    if not data:
        raise HTTPException(status_code=404, detail="Session not found or not in progress")
    return data


@router.post('/approvals/sessions/{session_id}/steps')
async def submit_approval_step(
    request: Request,
    session_id: str,
    db: DBSessionDep,
    body: SubmitStepBody,
    current_user: CurrentUserDep,
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
) -> Dict[str, Any]:
    """Submit step payload; returns next step or { complete: true, agreement_id, pdf_storage_path? }.

    Permission gate is per-trigger via the dispatch table (same lookup as
    session creation, resolved here from the persisted session row). Only
    the user who started the session may submit its steps: the answers and
    the completion action (e.g. subscribe) are theirs.
    """
    await _ensure_session_access(
        db, session_id, current_user, user_details, request, others_level=None,
    )
    trigger_type = _resolve_trigger_type_for_session(db, session_id)
    if trigger_type:
        entity_type = _resolve_entity_type_for_session(db, session_id)
        await enforce_wizard_permission(
            trigger_type, user_details, request,
            entity_type=entity_type, raise_on_unknown=False,
        )
    try:
        created_by = current_user.email if current_user else None
        return wizard_manager.submit_step(
            session_id=session_id,
            step_id=body.step_id,
            payload=body.payload,
            created_by=created_by,
            caller_username=current_user.username if current_user else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post('/approvals/sessions/{session_id}/abort')
async def abort_approval_session(
    request: Request,
    session_id: str,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    user_details: UserInfo = Depends(get_user_details_from_sdk),
) -> Dict[str, Any]:
    """Mark session as abandoned.

    Permission gate is per-trigger via the dispatch table — a user who was
    allowed to start the session is allowed to abort it. Other users'
    sessions can only be aborted with ``settings-workflows`` ADMIN.
    """
    await _ensure_session_access(
        db, session_id, current_user, user_details, request,
        others_level=FeatureAccessLevel.ADMIN,
    )
    trigger_type = _resolve_trigger_type_for_session(db, session_id)
    if trigger_type:
        entity_type = _resolve_entity_type_for_session(db, session_id)
        await enforce_wizard_permission(
            trigger_type, user_details, request,
            entity_type=entity_type, raise_on_unknown=False,
        )
    ok = wizard_manager.abort_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Session not found or not in progress")
    return {"session_id": session_id, "status": "abandoned"}


# --- Agreements ---

@router.get('/approvals/agreements')
async def list_agreements(
    entity_type: Optional[str] = Query(None),
    entity_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
):
    """List agreements, optionally filtered by entity type/id."""
    return wizard_manager.list_agreements(
        entity_type=entity_type, entity_id=entity_id, limit=limit
    )


@router.get('/approvals/agreements/{agreement_id}')
async def get_agreement(
    agreement_id: str,
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
):
    """Get a single agreement by ID."""
    result = wizard_manager.get_agreement(agreement_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Agreement not found")
    return result


@router.get('/approvals/agreements/{agreement_id}/pdf')
async def download_agreement_pdf(
    agreement_id: str,
    wizard_manager: AgreementWizardManager = Depends(get_agreement_wizard_manager),
    _: bool = Depends(PermissionChecker('settings-workflows', FeatureAccessLevel.READ_ONLY)),
):
    """Download the agreement as a PDF document.

    Resolution + generation logic lives in
    :py:meth:`AgreementWizardManager.get_agreement_pdf`; the route maps the
    manager's discriminated-result onto the appropriate ``Response`` type.
    """
    result = wizard_manager.get_agreement_pdf(agreement_id)
    kind = result.get("kind")
    if kind == "not_found":
        raise HTTPException(status_code=404, detail="Agreement not found")
    if kind == "no_pdf_step":
        raise HTTPException(
            status_code=404,
            detail="This agreement does not have PDF generation enabled",
        )
    headers = {"Content-Disposition": f'attachment; filename="{result["filename"]}"'}
    if kind == "pdf":
        return Response(content=result["content"], media_type="application/pdf", headers=headers)
    if kind == "html":
        return HTMLResponse(content=result["content"], headers=headers)
    raise HTTPException(status_code=500, detail=f"Unexpected agreement-pdf result: {kind}")


def register_routes(app):
    app.include_router(router)
    logger.info("Approvals routes registered")


