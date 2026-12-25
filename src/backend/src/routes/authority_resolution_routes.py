"""API routes for the Authority Resolution feature (ARF).

Permission levels on ``authority-resolution`` (None / Read-only / Use /
Read-write / Admin):

* Read-only: view ARs, versions, decisions, DNA runs, criteria, review context
  and tracking; resolve only as themselves (the actor must be the caller).
* Use: resolve for anyone and record the decision, and see a person's fact
  details. No authoring, no DNA runs, no reviews or affirmations.
* Read-write: author drafts, new versions, compute the DNA-Coefficient, start
  and submit reviews and affirmations, test an AR, and activate a version. A
  Read-write user can't activate a version they authored (separation of duties),
  unless a workspace admin or an Ontos Admin waives it on the record.
* Admin: retire an AR, take an active version out of service, bring a retired
  one back, delete an AR, set or change the DNA ceiling, the recompute schedule
  or an ``app_sp`` MCP identity, recompute every AR.

The Admin-only rules for the fields of a definition and for status moves other
than activation live in the manager, which is the enforcement point; the routes
only pass the caller's level down.

Errors are coded (``{code, message, params}``). Exception text never goes to a
client: an unexpected failure is logged with an error id and answered with a
generic message that carries the id (see ``_failure``).
"""
import re
from functools import partial
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Body, Query, Request
from fastapi.responses import PlainTextResponse

from src.common.api_errors import CodedValueError, client_failure, coded_http_error
from src.common.authorization import (
    PermissionChecker, can_waive_separation_of_duties, get_user_details_from_sdk, user_has_feature_level,
)
from src.common.dependencies import DBSessionDep, AuditCurrentUserDep, DataAssetReviewManagerDep
from src.common.features import FeatureAccessLevel
from src.common.manager_dependencies import get_auth_manager
from src.common.authority_rule import UNCITED_POLICY_REF
from src.common import adm
from src.common import authority_resolution_dna as authority_dna
from src.controller.authority_adm_manager import AdmNonconformantError, AuthorityAdmManager
from src.controller import authority_settings as asettings
from src.models.authority_resolution import AuthoritySettingsUpdate, BasisExceptionInput
from src.controller.authority_resolution_manager import (
    AR_REVIEW_APPROVE,
    AuthorityPermissionError,
    DECISION_SOURCE_REST,
    AuthorityResolutionManager,
    CORRELATION_REQUESTER,
    canonical_identity_fields,
    may_see_fact_gaps,
    resolve_actor,
    withhold_fact_gaps,
)
from src.controller.authorization_manager import AuthorizationManager
from src.models.authority_resolution import (
    CORRELATION_FIELDS,
    CORRELATION_ID_MAX_LENGTH,
    AuthorityRelationCreate,
    AuthorityRelationUpdate,
    NewVersionRequest,
    StatusChangeRequest,
    AffirmRequest,
    ResolveRequest,
    FindAuthorityForConceptRequest,
    AdmSchemaUpdate,
    check_correlation_id,
)
from src.models.users import UserInfo

from src.common.logging import get_logger
logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Authority Resolution"])
manager = AuthorityResolutionManager()
adm_manager = AuthorityAdmManager()

FEATURE_ID = "authority-resolution"
COMPLIANCE_FEATURE_ID = "compliance"
READ_ONLY = FeatureAccessLevel.READ_ONLY
READ_WRITE = FeatureAccessLevel.READ_WRITE
ADMIN = FeatureAccessLevel.ADMIN
USE = FeatureAccessLevel.USE

AUTHORITY_FAILED_CODE = "authority_failed"
AUTHORITY_FAILED_MESSAGE = "The request failed (error id {errorId}). See the server log."
# The shared helper with this module's code and message.
_failure = partial(coded_http_error, failure_code=AUTHORITY_FAILED_CODE, message=AUTHORITY_FAILED_MESSAGE)
PERMISSION_DENIED_CODE = "authority_permission_denied"
PERMISSION_DENIED_MESSAGE = "Your Authority Resolution access level does not allow this."


def _may(request: Request, user: UserInfo, auth_manager: AuthorizationManager,
         feature_id: str, level: FeatureAccessLevel) -> bool:
    """The caller's level on a feature, resolved as the route guards resolve it. Fails closed."""
    return user_has_feature_level(auth_manager, user, feature_id, level, request)


def _denied(required_level: FeatureAccessLevel) -> HTTPException:
    return HTTPException(status_code=403, detail={
        "code": PERMISSION_DENIED_CODE,
        "message": PERMISSION_DENIED_MESSAGE,
        "params": {"required_level": required_level.value},
    })


def _actor_for(user: UserInfo, actor: Any, may_use: bool, tag: str) -> Optional[str]:
    """The actor a request acts for (#1294 round 2): see ``resolve_actor``. Refusals are 403s naming Use."""
    try:
        return resolve_actor(user, actor, may_use=may_use)
    except AuthorityPermissionError:
        raise _denied(USE)
    except CodedValueError as e:
        raise _failure(tag, e)


def _resolve_req_dict(req: ResolveRequest) -> dict:
    base = {
        "actor_identity": req.actor_identity,
        "action": req.action,
        "object_id": req.object_id,
        "value": req.value,
        "cosign_present": req.cosign_present,
        "escalated": req.escalated,
    }
    # The correlation ids are not decision inputs: they are read from the top level only and never reach
    # the rule's request (or the stored request_params), so a rule can't see or set them through params.
    base.update({k: v for k, v in (req.params or {}).items() if k not in CORRELATION_FIELDS})
    # Context adds keys; it never overrides a typed field the caller set.
    for k, v in (req.context or {}).items():
        if k not in CORRELATION_FIELDS and base.get(k) is None:
            base[k] = v
    return base


def _ws_factories(request: Request):
    """Lazy (obo, app_sp) WorkspaceClient factories for mcp_tool refs.

    The OBO factory is ``None`` when the caller carried no forwarded token, so
    an ``obo`` AR fails closed instead of silently running as the app SP.
    """
    from src.common.workspace_client import get_obo_workspace_client, get_workspace_client

    obo = None
    if request.headers.get("x-forwarded-access-token"):
        obo = lambda: get_obo_workspace_client(request)  # noqa: E731
    return obo, (lambda: get_workspace_client())


def _semantic_models_manager(request: Request):
    """Fish the SemanticModelsManager out of app.state when present.

    Resolve calls can enrich ``ontos_entity`` refs with a semantic-graph
    label when the manager has booted; absence is non-fatal — the resolver
    falls back to the raw IRI.
    """
    return getattr(request.app.state, "semantic_models_manager", None)


@router.get("/authority/relations")
async def list_relations(
    db: DBSessionDep,
    domain_ids: Optional[str] = Query(None, description="CSV of domain ids (any-of filter)"),
    include_history: bool = Query(False, description="Return every version instead of one row per family"),
    project_id: Optional[str] = Query(None, description="Only ARs in this project"),
    owner_team_id: Optional[str] = Query(None, description="Only ARs owned by this team"),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    ids = [d for d in domain_ids.split(",") if d] if domain_ids else None
    relations = manager.list_relations(
        db, domain_ids=ids, include_history=include_history,
        project_id=project_id, owner_team_id=owner_team_id,
    )
    prefetch = manager.prefetch_relations(db, relations)
    # The list view reads no DNA-current or basis-problem state per row; editable comes from the prefetch.
    return [manager.to_read_dict(db, r, include_state=False, prefetch=prefetch) for r in relations]


@router.post("/authority/relations")
async def create_relation(
    request: Request,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    payload: AuthorityRelationCreate = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    username = current_user.username if current_user else None
    is_admin = _may(request, user, auth_manager, FEATURE_ID, ADMIN)
    try:
        relation = manager.create_relation(db, payload, current_user=username, caller_is_admin=is_admin)
    except Exception as e:
        raise _failure("create_relation", e)
    return manager.to_read_dict(db, relation)


@router.get("/authority/relations/{relation_id}")
async def get_relation(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    # UUID pins the exact version (version navigation uses ids); a slug resolves
    # to the family's active version (the stable agent-facing @id).
    relation = manager.resolve_relation_ref(db, relation_id)
    if not relation:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return manager.to_read_dict(db, relation)


@router.put("/authority/relations/{relation_id}")
async def update_relation(
    relation_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    payload: AuthorityRelationUpdate = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    username = current_user.username if current_user else None
    is_admin = _may(request, user, auth_manager, FEATURE_ID, ADMIN)
    try:
        relation = manager.update_relation(
            db, relation_id, payload, current_user=username, caller_is_admin=is_admin,
        )
    except Exception as e:
        raise _failure("update_relation", e)
    if not relation:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return manager.to_read_dict(db, relation)


@router.delete("/authority/relations/{relation_id}")
async def delete_relation(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, ADMIN)),
):
    try:
        deleted = manager.delete_relation(db, relation_id)
    except Exception as e:
        raise _failure("delete_relation", e, coded_status=409)
    if not deleted:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return {"deleted": True, "id": relation_id}


@router.get("/authority/relations/{relation_id}/versions")
async def get_relation_versions(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Every version of an AR's family, newest first — the tight row shape the
    shared VersionSelector / VersionNavigator consumes (mirrors Data Products)."""
    try:
        rows = manager.get_relation_versions(db, relation_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return [
        {
            "id": r.id,
            "name": r.name,
            "version": r.version,
            "status": r.status,
            "versionFamilyId": r.version_family_id,
            "parentRelationId": getattr(r, "parent_relation_id", None),
            "baseName": getattr(r, "base_name", None),
            "changeSummary": getattr(r, "change_summary", None),
            "draftOwnerId": getattr(r, "draft_owner_id", None),
            "createdAt": r.created_at.isoformat() if r.created_at else None,
            "updatedAt": r.updated_at.isoformat() if r.updated_at else None,
        }
        for r in rows
    ]


@router.post("/authority/relations/{relation_id}/versions", status_code=201)
async def create_relation_version(
    relation_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    payload: NewVersionRequest = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    """Snapshot an AR into a new immutable version (deep-clones the definition)."""
    username = current_user.username if current_user else None
    try:
        relation = manager.create_new_version(
            db, relation_id, payload.new_version,
            change_summary=payload.change_summary, current_user=username,
        )
    except Exception as e:
        raise _failure("create_new_version", e)
    if relation is None:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return manager.to_read_dict(db, relation)


@router.post("/authority/relations/{relation_id}/compute-dnaco")
def compute_dnaco(
    relation_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    failure: Optional[HTTPException] = None
    requester = current_user.username if current_user else None
    try:
        run = manager.compute_dnaco(db, relation_id, requested_by=requester)
    except Exception as e:
        # Persist the failed run row before the error rolls the request back.
        db.commit()
        failure = _failure("compute_dnaco", e, coded_status=502, unexpected_status=502)
    if failure is not None:
        raise failure
    if not run:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return {
        "run_id": run.id, "status": run.status, "sampled_count": run.sampled_count,
        "divergent_count": run.divergent_count, "magnitude": run.magnitude,
        "position": run.position, "direction": run.direction,
        "instruments": list(authority_dna.DNA_INSTRUMENTS),
    }


@router.get("/authority/settings")
def get_authority_settings(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The app-wide Authority Resolution settings in effect, with their defaults."""
    return asettings.snapshot(db)


@router.put("/authority/settings")
def put_authority_settings(
    db: DBSessionDep,
    payload: AuthoritySettingsUpdate = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, ADMIN)),
):
    """Set the app-wide settings: the policy-basis gate, the three-function rule, the DNA maximum age. Admin only."""
    try:
        return asettings.update(
            db, caller_is_admin=True,
            basis_mode_value=payload.authority_basis_enforcement,
            three_functions=payload.authority_require_three_functions,
            dna_max_age=payload.authority_dna_max_age_days,
        )
    except Exception as e:
        raise _failure("put_authority_settings", e, coded_status=400)


@router.post("/authority/relations/{relation_id}/basis-exception")
def record_basis_exception(
    relation_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    payload: BasisExceptionInput = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, ADMIN)),
):
    """Accept the policy-basis problems of the AR's cited reference (fulfils ``confirm_basis_exception``). Admin only."""
    failure: Optional[HTTPException] = None
    recorder = current_user.username if current_user else None
    try:
        relation = manager.record_basis_exception(
            db, relation_id, caller_is_admin=True, recorded_by=recorder,
            notes=payload.notes,
        )
    except Exception as e:
        failure = _failure("record_basis_exception", e, coded_status=400)
    if failure is not None:
        raise failure
    if relation is None:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return {"relation_id": relation.id, "basis_exception": relation.basis_exception}


@router.delete("/authority/relations/{relation_id}/basis-exception")
def clear_basis_exception(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, ADMIN)),
):
    """Withdraw a recorded policy-basis exception. Admin only."""
    failure: Optional[HTTPException] = None
    try:
        relation = manager.clear_basis_exception(db, relation_id, caller_is_admin=True)
    except Exception as e:
        failure = _failure("clear_basis_exception", e, coded_status=400)
    if failure is not None:
        raise failure
    if relation is None:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return {"relation_id": relation.id, "basis_exception": None}


def is_sod_waiver(request: Request, user: Any) -> bool:
    """May the caller break the separation of duties on the record (#1776 rule, #859 review)?

    The shared check (``can_waive_separation_of_duties``): a workspace admin, or someone who
    holds an Ontos Admin app role directly, by group, email or username. Never through a team
    or applied-role override: those don't waive it.
    """
    try:
        return bool(can_waive_separation_of_duties(request, user))
    except Exception:  # pragma: no cover - auth backends vary per env
        logger.warning("Separation-of-duties waiver check failed, refusing the waiver.", exc_info=True)
        return False


@router.post("/authority/relations/{relation_id}/status")
def change_status(
    relation_id: str,
    request: Request,
    db: DBSessionDep,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    payload: StatusChangeRequest = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    is_admin = _may(request, user, auth_manager, FEATURE_ID, ADMIN)
    try:
        relation = manager.set_status(
            db, relation_id, payload.status, caller_is_admin=is_admin,
            # Both ids: created_by stores the username, which isn't always the email.
            caller=[getattr(user, "email", None), getattr(user, "username", None)],
            sod_waiver=is_sod_waiver(request, user),
        )
    except Exception as e:
        raise _failure("set_status", e, coded_status=400)
    if relation is None:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return manager.to_read_dict(db, relation)


@router.post("/authority/affirmations/{affirmation_id}/affirm")
async def affirm(
    affirmation_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    payload: AffirmRequest = Body(default=AffirmRequest()),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    username = current_user.username if current_user else "unknown"
    try:
        aff = manager.affirm(
            db, affirmation_id, affirmed_by=username, notes=payload.notes, user=current_user,
            sod_waiver=is_sod_waiver(request, current_user),
        )
    except PermissionError as e:
        raise _failure("affirm", e)
    if not aff:
        raise HTTPException(status_code=404, detail="Affirmation not found")
    return {"id": aff.id, "affirmed": aff.affirmed, "affirmed_by": aff.affirmed_by, "affirmed_at": aff.affirmed_at}


@router.post("/authority/relations/resolve-by-concept")
def resolve_by_concept(
    db: DBSessionDep,
    request: Request,
    payload: FindAuthorityForConceptRequest = Body(...),
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Find the AR governing a Business Concept in a given context. Returns ranked
    candidates and ``resolved`` (a family slug) only when exactly one survives.
    Records no decision."""
    obo, app_sp = _ws_factories(request)
    dry_run = dict(payload.request or {})
    dry_run["actor_identity"] = _actor_for(
        user, dry_run.get("actor_identity"), _may(request, user, auth_manager, FEATURE_ID, USE), "resolve_by_concept")
    canonical_identity_fields(dry_run, user)
    return manager.find_authority_for_concept(
        db, payload.concept_iri, payload.context, payload.domains, dry_run,
        semantic_models_manager=_semantic_models_manager(request),
        obo_ws_factory=obo, app_ws_factory=app_sp,
        caller_is_admin=_may(request, user, auth_manager, FEATURE_ID, ADMIN),
    )


@router.post("/authority/relations/{relation_id}/resolve")
def resolve(
    relation_id: str,
    db: DBSessionDep,
    request: Request,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    payload: ResolveRequest = Body(default=ResolveRequest()),
    record: Optional[bool] = Query(
        None, description="Record the decision. Default: recorded for a caller with Use, never for Read-only.",
    ),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Resolve a decision.

    A Use caller (Read-write includes Use) resolves for anyone. ``record`` defaults
    to the caller holding Use, the same rule the MCP tool applies: a Use caller's
    resolve writes a decision row, a Read-only caller's never does. A Use caller can
    pass ``record=false`` to get the verdict without a row. ``record=true`` from a
    caller without Use is refused with 403 naming the required level Use (S14).

    A Read-only caller resolves only as themselves: a blank ``actor_identity``
    becomes the caller, and any other actor is refused with 403 naming Use.
    """
    can_use = _may(request, user, auth_manager, FEATURE_ID, USE)
    req = _resolve_req_dict(payload)
    req["actor_identity"] = _actor_for(user, req.get("actor_identity"), can_use, "resolve")
    canonical_identity_fields(req, user)
    if record is None:
        record = can_use
    elif record and not can_use:
        raise _denied(USE)
    try:
        manager.require_admin_for_app_sp(
            db, relation_id, caller_is_admin=_may(request, user, auth_manager, FEATURE_ID, ADMIN))
    except AuthorityPermissionError as e:
        raise _failure("resolve", e)
    obo, app_sp = _ws_factories(request)
    try:
        return manager.resolve(
            db, relation_id, req, record=record, source=DECISION_SOURCE_REST,
            semantic_models_manager=_semantic_models_manager(request),
            obo_ws_factory=obo, app_ws_factory=app_sp,
            disclose_fact_gaps=may_see_fact_gaps(req.get("actor_identity"), user, can_use),
            # The requester is the caller who authenticated, never a field of the request.
            correlation={**payload.correlation(), CORRELATION_REQUESTER: user.email}, may_record=can_use,
        )
    except CodedValueError as e:
        raise _failure("resolve", e)


@router.post("/authority/relations/{relation_id}/test")
def test_resolve(
    relation_id: str,
    db: DBSessionDep,
    request: Request,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    payload: ResolveRequest = Body(default=ResolveRequest()),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Dry-run the resolution gate against this AR regardless of status, without
    recording the decision or touching the usage counters. Used by the detail-view
    Test dialog so authors can preview verdicts before activating.

    Needs Read-write, except that a Read-only caller may dry-run as themselves, the
    signer (#1780). An ``app_sp`` AR is dry-run only by an Admin (B2).
    """
    obo, app_sp = _ws_factories(request)
    req = canonical_identity_fields(_resolve_req_dict(payload), user)
    can_write = _may(request, user, auth_manager, FEATURE_ID, READ_WRITE)
    can_use = _may(request, user, auth_manager, FEATURE_ID, USE)
    caller_identity = user.email
    if not can_write:
        # Without Read-write a dry run is the caller as the signer (#1780). The signer is the caller's
        # canonical identity (the same rule as resolve); naming anyone else is refused as Read-write.
        try:
            req["actor_identity"] = resolve_actor(user, req.get("actor_identity"), may_use=False)
        except AuthorityPermissionError:
            raise _denied(READ_WRITE)
        except CodedValueError as e:
            raise _failure("test_relation", e)
        caller_identity = req["actor_identity"]
    try:
        return manager.test_relation(
            db, relation_id, req,
            caller_can_write=can_write,
            # A dry run is either Read-write (which includes Use) or the caller as the signer
            # (#1780), so the caller sees the fact details (#1659 review). Asked of the same
            # rule as resolve, not assumed, so a change to the guard above can't widen it.
            disclose_fact_gaps=may_see_fact_gaps(req.get("actor_identity"), user, can_write),
            caller_is_admin=_may(request, user, auth_manager, FEATURE_ID, ADMIN),
            caller_identity=caller_identity,
            semantic_models_manager=_semantic_models_manager(request),
            obo_ws_factory=obo, app_ws_factory=app_sp,
            # The ids are checked as a resolve checks them; a dry run writes nothing, so they only
            # look up the parent for a caller who may record.
            correlation=payload.correlation(), may_record=can_use,
        )
    except CodedValueError as e:
        raise _failure("test_relation", e)


def _decision_read(d, user, can_use: bool) -> dict:
    """A decision as the read routes show it: fact details only for a caller with Use or that person."""
    # What a fact read found about a person: only for a caller with Use or that person (#1659 review).
    record = {"reason": d.reason, "provenance": d.provenance}
    if not may_see_fact_gaps(d.actor_identity, user, can_use):
        record = withhold_fact_gaps(record)
    return {
        "id": d.id, "source": d.source, "verdict": d.verdict, "reason": record["reason"],
        "actor_identity": d.actor_identity, "action": d.action, "object_id": d.object_id,
        "relation_version": d.relation_version, "divergence_magnitude": d.divergence_magnitude,
        # The prerequisite chain, resolved refs, scope check and cited policy the verdict rested on.
        "provenance": record["provenance"],
        # The decision correlation: the case, the decision this one follows, and the trace and span.
        "case_id": d.case_id, "parent_decision_id": d.parent_decision_id,
        "trace_id": d.trace_id, "span_id": d.span_id,
        # Who linked the row into its case or under its parent (None on a row with neither).
        "requested_by": d.requested_by,
        "created_at": d.created_at,
    }


@router.get("/authority/relations/{relation_id}/decisions")
async def list_decisions(
    relation_id: str,
    db: DBSessionDep,
    request: Request,
    source: Optional[str] = Query(None),
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    from src.repositories.authority_resolution_repository import authority_decision_repo
    rows = authority_decision_repo.list_for_relation(db, relation_id=relation_id, source=source)
    can_use = _may(request, user, auth_manager, FEATURE_ID, USE)
    return [_decision_read(d, user, can_use) for d in rows]


@router.get("/authority/decisions")
async def list_case_decisions(
    db: DBSessionDep,
    request: Request,
    case_id: str = Query(..., max_length=CORRELATION_ID_MAX_LENGTH),
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The decisions of one case across Authority Relations, as a chain: each parent before its
    children, roots and siblings oldest first.

    Read-only, as the per-relation decision list is: any caller who can read decisions can read
    the chain. The parent of each row (``parent_decision_id``) gives the tree. ``total`` counts
    the whole case; ``has_more`` is true while ``offset + limit`` is short of it, so page on.
    """
    from src.repositories.authority_resolution_repository import authority_decision_repo
    try:
        case = check_correlation_id("case_id", case_id)
    except CodedValueError as e:
        raise _failure("list_case_decisions", e)
    if case is None:
        raise HTTPException(status_code=400, detail={
            "code": "authority_invalid", "message": "case_id is required", "params": {"field": "case_id"},
        })
    # The chain's order needs every row's parent, so the case's ids are read first (two columns each);
    # only the rows of this page are loaded in full.
    ids = authority_decision_repo.case_chain_ids(db, case_id=case)
    page_ids = ids[offset:offset + limit]
    page = authority_decision_repo.list_by_ids(db, ids=page_ids)
    can_use = _may(request, user, auth_manager, FEATURE_ID, USE)
    return {
        "decisions": [_decision_read(d, user, can_use) for d in page],
        "total": len(ids),
        "has_more": offset + len(page_ids) < len(ids),
    }


@router.get("/authority/relations/{relation_id}/dna-runs")
async def list_dna_runs(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    from src.repositories.authority_resolution_repository import authority_dna_run_repo
    runs = authority_dna_run_repo.list_for_relation(db, relation_id=relation_id)
    return [
        {
            "id": r.id, "status": r.status, "started_at": r.started_at, "finished_at": r.finished_at,
            "sampled_count": r.sampled_count, "divergent_count": r.divergent_count,
            "magnitude": r.magnitude, "direction": r.direction, "error_message": r.error_message,
            "instruments": list(authority_dna.DNA_INSTRUMENTS),
            "disclosure": (r.sample_basis or {}).get("disclosure") if isinstance(r.sample_basis, dict) else None,
            "structural": (r.sample_basis or {}).get("structural") if isinstance(r.sample_basis, dict) else None,
        }
        for r in runs
    ]


@router.post("/authority/relations/{relation_id}/start-review")
async def start_review(
    relation_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    reviews_manager: DataAssetReviewManagerDep,
    payload: dict = Body(default={}),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    owner = current_user.username if current_user else None
    message = payload.get("message") if isinstance(payload, dict) else None
    result = manager.start_review(db, relation_id, owner=owner, reviews_manager=reviews_manager, message=message)
    if result is None:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return result


@router.get("/authority/relation-slugs")
async def list_relation_slugs(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Family-level slugs the Requires picker consumes.

    One row per version family that carries a slug (slugs are per-row and
    unique, so each slug belongs to exactly one family). Shape stays tight:
    the picker only needs ``family_slug`` + a label.
    """
    return manager.list_family_slugs(db)


@router.get("/authority/relations/{relation_id}/prerequisites")
async def list_prerequisites(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The AR's declared prerequisite edges (each resolved to the active
    family version for display)."""
    relation = manager.resolve_relation_ref(db, relation_id)
    if not relation:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return manager.list_prerequisites(db, relation)


@router.get("/authority/relations/{relation_id}/resource-refs")
async def list_resource_refs(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The AR's declared typed resource refs with each row's last cached label.

    Does *not* re-materialise (so detail views stay cheap); the live
    walk happens inside ``POST /resolve`` and ``POST /test``.
    """
    relation = manager.resolve_relation_ref(db, relation_id)
    if not relation:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return manager.list_resource_refs(db, relation)


def _authoring_ws(request: Request):
    """(client, identity) for MCP discovery: the author's own token when forwarded,
    else the app SP (local dev) — reported so the picker can warn that obo ARs
    authored from this list may not be reachable for callers."""
    from src.common.workspace_client import get_obo_workspace_client, get_workspace_client

    if request.headers.get("x-forwarded-access-token"):
        return get_obo_workspace_client(request), "caller"
    return get_workspace_client(), "app_sp"


_SCHEMA_PARENT_RE = re.compile(r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+$")


@router.get("/authority/mcp-services")
def list_mcp_services(
    request: Request,
    schemas: Optional[str] = Query(None, description="CSV of catalog.schema to search besides system.ai"),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    """UC MCP services visible to the caller (built-ins under ``system.ai`` plus
    any listed ``catalog.schema``) for the author's MCP-ref picker."""
    from src.common import mcp_resolver

    ws, identity = _authoring_ws(request)
    parents = [mcp_resolver.BUILTIN_PARENT]
    for sch in (schemas or "").split(","):
        sch = sch.strip()
        if not sch:
            continue
        if not _SCHEMA_PARENT_RE.match(sch):
            raise HTTPException(status_code=400, detail={
                "code": "authority_invalid_schema",
                "message": "Each schema must be written as catalog.schema.",
                "params": {"schema": sch},
            })
        parents.append(f"schemas/{sch}")
    return {"identity": identity, "services": mcp_resolver.list_mcp_services(ws, parents)}


@router.get("/authority/mcp-services/tools")
def list_mcp_service_tools(
    request: Request,
    service_name: str = Query(..., description="Full service name, mcp-services/<catalog>.<schema>.<name>"),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    """Tools (name, description, input/output schema) exposed by one MCP service."""
    from src.common import mcp_resolver

    if not service_name.startswith(mcp_resolver.SERVICE_PREFIX):
        raise HTTPException(status_code=400, detail={
            "code": "authority_invalid_service",
            "message": "The MCP service name must start with 'mcp-services/'.",
            "params": {"prefix": mcp_resolver.SERVICE_PREFIX},
        })
    ws, identity = _authoring_ws(request)
    try:
        client = mcp_resolver.McpHttpClient(ws, service_name, timeout=10.0)
        return {"identity": identity, "tools": client.list_tools()}
    except mcp_resolver.McpResolverError as e:
        # The resolver's text can carry the service's own error: logged, answered by kind.
        status = 403 if e.kind == "permission" else 504 if e.kind == "timeout" else 502
        payload = client_failure(
            "list MCP service tools", e, code=f"authority_mcp_{e.kind}",
            message="The MCP service could not list its tools (error id {errorId}). See the server log.",
        )
        payload["params"]["kind"] = e.kind
        raise HTTPException(status_code=status, detail=payload)


@router.get("/authority/entity-ref-candidates")
async def entity_ref_candidates(
    request: Request,
    db: DBSessionDep,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    entity_type: str = Query(..., description="Ontos entity type to search in"),
    q: Optional[str] = Query(None, description="Case-insensitive label filter"),
    limit: int = Query(50, ge=1, le=200),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Picker feed for the ``ontos_entity`` ref type in the author dialog.

    One flat shape — ``{entity_type, entity_id, label, iri?}`` — regardless
    of the backing store, so the frontend can render a single list widget.
    Supported types:

    * ``business_concept`` — hits the semantic-models search endpoint
      (``entity_id`` *is* the concept IRI).
    * ``data_product`` — ``name``-prefix match over data products; needs
      Read-only on ``data-products``, else an empty list (S13).
    * ``data_domain`` — ``name``-prefix match over data domains; needs
      Read-only on ``data-domains``, else an empty list (S13).
    """
    needle = (q or "").strip().lower()
    out: List[dict] = []
    if entity_type == "business_concept":
        sm = _semantic_models_manager(request)
        if sm is None:
            return []
        try:
            # ``search_concepts`` already returns ``{value, label}`` pairs
            # (value = IRI); an empty needle is a plain limit-N listing.
            hits = sm.search_concepts(needle, limit=limit)
        except Exception:
            logger.warning("Concept search for the Authority Resolution picker failed", exc_info=True)
            return []
        for h in hits or []:
            iri = h.get("value") if isinstance(h, dict) else getattr(h, "value", None)
            label = h.get("label") if isinstance(h, dict) else getattr(h, "label", None)
            if not iri:
                continue
            out.append({
                "entity_type": "business_concept",
                "entity_id": iri,
                "label": label or iri,
                "iri": iri,
            })
    elif entity_type in ("data_product", "data_domain"):
        feature = "data-products" if entity_type == "data_product" else "data-domains"
        if not _may(request, user, auth_manager, feature, READ_ONLY):
            return []
        if entity_type == "data_product":
            from src.db_models.data_products import DataProductDb as model
        else:
            from src.db_models.data_domains import DataDomain as model
        query = db.query(model.id, model.name)
        if needle:
            escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            query = query.filter(model.name.ilike(f"%{escaped}%", escape="\\"))
        for row_id, row_name in query.order_by(model.name).limit(limit).all():
            out.append({
                "entity_type": entity_type,
                "entity_id": str(row_id),
                "label": row_name or str(row_id),
            })
    else:
        raise HTTPException(status_code=400, detail={
            "code": "authority_invalid_entity_type",
            "message": "The entity type must be business_concept, data_product or data_domain.",
            "params": {"expected": ["business_concept", "data_product", "data_domain"]},
        })
    out.sort(key=lambda x: (x.get("label") or "").lower())
    return out


@router.get("/authority/relations/{relation_id}/criteria")
async def list_criteria(
    relation_id: str,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The AR's author-configured decision criteria (Compliance Checks + facets)."""
    relation = manager.get_relation(db, relation_id)
    if not relation:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return manager.to_read_dict(db, relation).get("criteria", [])


@router.get("/authority/criteria/policies")
async def list_reusable_checks(
    request: Request,
    db: DBSessionDep,
    user: UserInfo = Depends(get_user_details_from_sdk),
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    category: Optional[str] = Query(None, description="Filter by compliance policy category"),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Reusable Compliance Checks for the criteria picker (authority-scoped so the
    builder isn't gated on the separate compliance permission).

    Only the ARF checks ("Authority Decision") are listed unless the caller also
    has Compliance read (S13).
    """
    can_read_compliance = _may(request, user, auth_manager, COMPLIANCE_FEATURE_ID, READ_ONLY)
    policies = manager.list_reusable_checks(
        db, category=category, caller_can_read_compliance=can_read_compliance,
    )
    return [
        {
            "id": p.id, "name": p.name, "rule": p.rule, "category": p.category,
            "failure_message": p.failure_message, "severity": p.severity,
        }
        for p in policies
    ]


@router.get("/authority/criteria/templates")
async def list_check_templates(
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The ARF check templates an author can add ("From ARF template"). Shipped with
    Ontos and defined in code, not as Compliance Checks."""
    from src.common.authority_check_templates import list_templates
    return [
        {
            "key": t.key, "name": t.name, "rule": t.rule, "failure_message": t.failure_message,
            "dimension": t.dimension, "direction": t.direction, "description": t.description,
        }
        for t in list_templates()
    ]


def _validation_policy_ref(db, payload: dict) -> dict:
    """The ``policy_ref`` a validator evaluates with (ARF 1.2.0).

    A stored AR (``relation_id`` in the body) uses its real reference, looked up now.
    A sample supplies ``policy_ref`` (``cited``, ``valid_from``, ``valid_to``,
    ``expired``) to try a validity check; without either, nothing is cited.
    """
    relation_id = payload.get("relation_id")
    if relation_id:
        relation = manager.resolve_relation_ref(db, str(relation_id))
        if relation is None:
            raise HTTPException(status_code=404, detail="Authority Relation not found")
        return manager._policy_ref_for_relation(db, relation)
    sample = payload.get("policy_ref")
    if not isinstance(sample, dict):
        return dict(UNCITED_POLICY_REF)

    def day(value):
        return value if isinstance(value, str) else None

    return {
        "cited": sample.get("cited") is True,
        "valid_from": day(sample.get("valid_from")),
        "valid_to": day(sample.get("valid_to")),
        "expired": sample.get("expired") is True,
    }


@router.post("/authority/criteria/validate")
async def validate_criterion(
    db: DBSessionDep,
    payload: dict = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """Live-validate a single criterion's DSL rule against a sample request object.

    Body: ``{rule, object, params?, context?, relation_id?, policy_ref?}``. The ``ASSERT``
    keyword is prepended if omitted. The rule sees ``object`` (plus ``context``) as
    ``obj.<field>`` / ``req.<key>``, ``params`` as ``ctx.<key>`` and the reference's
    validity as ``policy_ref.*``, as at resolve time, with the same strict semantics
    (an absent operand is not passed). ``relation_id`` uses that AR's real reference;
    otherwise ``policy_ref`` (a sample) is used. Returns ``{passed, message}``.
    """
    from src.common import authority_rule
    from src.common.compliance_dsl import evaluate_rule_strict
    rule = (payload.get("rule") or "").strip()
    if rule and not rule.upper().startswith("ASSERT"):
        rule = "ASSERT " + rule
    flat = {**(payload.get("object") or {}), **(payload.get("context") or {})}
    obj = authority_rule.evaluation_object(
        flat, payload.get("params") or {}, policy_ref=_validation_policy_ref(db, payload),
    )
    failure: Optional[HTTPException] = None
    try:
        outcome = evaluate_rule_strict(rule, obj)
        if outcome.passed is None:
            names = ", ".join(f"'{k}'" for _, k in outcome.missing)
            return {"passed": False, "message": f"The sample has no value for {names}, so the check cannot be decided."}
        return {"passed": outcome.passed, "message": outcome.message}
    except Exception as e:
        failure = _failure("validate_criterion", e, coded_status=400, unexpected_status=400)
    raise failure


@router.post("/authority/rule/validate")
async def validate_rule(
    db: DBSessionDep,
    payload: dict = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
):
    """Validate an AR's domain context and ODRL rule, and try them on a sample request.

    Body: ``{rule?, domain_context?, request?, relation_id?, policy_ref?}`` (``request``
    is the flat request plus its context, as ``POST /resolve`` builds it; ``relation_id``
    or ``policy_ref`` sets the reference the sample is judged against). Returns ``{valid, compiled:
    [{kind, name, rule}], scope?, verdict?, reason?, pending_duties?}``; the verdict
    covers the scope and the rule only (no checks, prerequisites or refs). A rule the
    author must fix is a 400 with the coded ``{code, message, params}`` shape.
    """
    from types import SimpleNamespace
    from src.common import authority_rule
    failure: Optional[HTTPException] = None
    try:
        domain_context = authority_rule.normalize_domain_context(payload.get("domain_context"), strict=True)
        compiled = authority_rule.compile_rule(payload.get("rule"))
    except ValueError as e:
        failure = _failure("validate_rule", e, coded_status=400, unexpected_status=400)
    if failure is not None:
        raise failure
    out = {
        "valid": True,
        "compiled": [{"kind": c.kind, "name": c.code, "rule": c.rule} for c in compiled],
    }
    req = payload.get("request")
    if isinstance(req, dict):
        in_scope, reason, results = authority_rule.check_scope(domain_context, req)
        out["scope"] = results
        if not in_scope:
            out.update({"verdict": "no_authority", "reason": reason, "pending_duties": []})
            return out
        probe = SimpleNamespace(id=None, rule=payload.get("rule"), domain_context=domain_context, criteria=[])
        verdict, reason, pending = manager._evaluate_decision(
            probe, req, None, None, _validation_policy_ref(db, payload),
        )
        out.update({"verdict": verdict, "reason": reason, "pending_duties": pending})
    return out


# The ADM endpoints are sync: the SQL polling blocks (up to its deadline), and FastAPI runs a
# sync route in the threadpool, so the event loop stays free.
@router.get("/authority/adm-schema")
def get_adm_schema(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The shared ADM schema and its last stored conformance result. Never queries the warehouse."""
    return adm_manager.state(db)


@router.post("/authority/adm-schema/check")
def check_adm_schema(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, ADMIN)),
):
    """Check the configured schema now (one warehouse read) and store the result. Admin only."""
    try:
        return adm_manager.check(db, caller_is_admin=True)
    except Exception as e:
        raise _failure("check_adm_schema", e, coded_status=400)


@router.put("/authority/adm-schema")
def put_adm_schema(
    db: DBSessionDep,
    payload: AdmSchemaUpdate = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, ADMIN)),
):
    """Set (or clear, with null) the shared ADM schema. Admin only; the schema must conform.

    A non-conformant schema is refused with its findings, so the Settings page can show
    what to fix.
    """
    try:
        return adm_manager.set_shared_schema(db, payload.adm_schema, caller_is_admin=True)
    except AdmNonconformantError as e:
        raise HTTPException(status_code=422, detail={
            "code": e.code, "message": e.message,
            "params": {"schema": e.params.get("schema"), "findings": (e.report or {}).get("findings", [])},
        })
    except Exception as e:
        raise _failure("put_adm_schema", e, coded_status=400)


@router.get("/authority/adm-schema/ddl")
async def get_adm_schema_ddl(
    schema: str = Query(..., max_length=255),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The DDL that creates the pinned ADM v0.4 subset in ``schema`` (idempotent, Delta)."""
    try:
        return PlainTextResponse(adm_manager.ddl(schema), media_type="text/plain")
    except adm.AdmError as e:
        raise _failure("adm_schema_ddl", e, coded_status=400)


@router.get("/authority/adm-schema/demo-seed")
def get_adm_schema_demo_seed(
    schema: str = Query(..., max_length=255),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    """The demo ADM dataset (fictitious, for demo and test schemas) rendered for ``schema``."""
    try:
        return PlainTextResponse(adm_manager.demo_seed(schema), media_type="text/plain")
    except adm.AdmError as e:
        raise _failure("adm_schema_demo_seed", e, coded_status=400)


@router.post("/authority/recompute-scheduled")
def recompute_scheduled(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, ADMIN)),
):
    """Manually trigger a DNAco recompute for every AR with a schedule set.

    The same routine the scheduled ``authority_dna_recompute`` job runs. Admin
    only: it recomputes every AR in the workspace.
    """
    return manager.recompute_scheduled(db)


@router.get("/authority/relations/{relation_id}/review-tracking")
async def review_tracking(
    relation_id: str,
    db: DBSessionDep,
    reviews_manager: DataAssetReviewManagerDep,
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    result = manager.get_review_tracking(db, relation_id, reviews_manager=reviews_manager)
    if result is None:
        raise HTTPException(status_code=404, detail="Authority Relation not found")
    return result


@router.get("/authority/relations/{relation_id}/review-context")
async def review_context(
    relation_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    reviewer: str = Query(..., description="Reviewer principal (email/group)"),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_ONLY)),
):
    try:
        ctx = manager.get_review_context(db, relation_id, reviewer, user=current_user)
    except PermissionError as e:
        raise _failure("review_context", e)
    if ctx is None:
        raise HTTPException(status_code=404, detail="No review found for this reviewer on this Authority Relation")
    return ctx


@router.post("/authority/participants/{participant_id}/submit-review")
async def submit_review(
    participant_id: str,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    reviews_manager: DataAssetReviewManagerDep,
    payload: dict = Body(...),
    _: bool = Depends(PermissionChecker(FEATURE_ID, READ_WRITE)),
):
    reviewer = current_user.username if current_user else None
    answers = payload.get("answers", payload) if isinstance(payload, dict) else {}
    outcome = payload.get("outcome", AR_REVIEW_APPROVE) if isinstance(payload, dict) else AR_REVIEW_APPROVE
    try:
        participant = manager.submit_review(
            db, participant_id, answers=answers, reviewer=reviewer, user=current_user,
            reviews_manager=reviews_manager, outcome=outcome,
        )
    except PermissionError as e:
        raise _failure("submit_review", e)
    if not participant:
        raise HTTPException(status_code=404, detail="Review participant not found")
    return {"id": participant.id, "review_status": participant.review_status}


def register_routes(app):
    """Register the Authority Resolution routes with the FastAPI app."""
    app.include_router(router)
