"""API routes for Access Policies (W3C ODRL 2.2): policies, audiences, asset collections, targets."""
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from src.common import odrl
from src.common.odrl_shacl import shapes_turtle, validate_jsonld
from src.common import policy_targets as pt
from src.common.authorization import (
    PermissionChecker,
    applied_role_for,
    enforce_feature_permission,
    is_user_admin,
    is_user_feature_admin,
)
from src.common.config import get_settings
from src.common.dependencies import AuditCurrentUserDep, DBSessionDep
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.common.manager_dependencies import get_delivery_service
from src.controller.access_policies_manager import (
    KIND_ASSET_COLLECTION,
    KIND_AUDIENCE,
    KIND_POLICY,
    KIND_TARGET,
    AccessPoliciesManager,
    AccessPolicyError,
    is_author,
    separation_of_duties,
)
from src.controller.access_policy_releases_manager import (
    DELIVERABLE_STATUSES,
    R_DELIVERED,
    PolicyReleaseManager,
    uc_object_kind_resolver,
)
from src.models.access_policies import (
    AccessPolicyCreate,
    AccessPolicyUpdate,
    CheckAccessRequest,
    CollectionCreate,
    CollectionUpdate,
    DutyFulfillRequest,
    NewVersionRequest,
    PolicyImportRequest,
    PolicyValidateRequest,
    ReleaseConfirmRequest,
    ReleaseCreateRequest,
    ReleaseDeliverRequest,
    ReleasePreviewRequest,
    RevokeExpiredRequest,
    StatusChangeRequest,
    TargetCreate,
    TargetUpdate,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api/access-policies", tags=["Access Policies"])
manager = AccessPoliciesManager()
releases = PolicyReleaseManager(manager)

FEATURE_ID = "access-policies"
_READ = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY))
_WRITE = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE))
# Delivering grants to a platform is an administrative action.
_ADMIN = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.ADMIN))

def _email(user: Any) -> Optional[str]:
    return (getattr(user, "email", None) or getattr(user, "username", None)) if user else None


def _http(e: AccessPolicyError) -> HTTPException:
    """``detail: {code, message, params[, problems, problem_details]}`` — clients translate the code."""
    detail: Dict[str, Any] = {"code": getattr(e, "code", "access_policy_error"), "message": str(e),
                              "params": getattr(e, "params", {}) or {}}
    if e.details:
        detail["problems"] = [str(p) for p in e.details] if isinstance(e.details, list) else e.details
        if isinstance(e.details, list):
            detail["problem_details"] = odrl.problem_dicts(e.details)
    return HTTPException(status_code=e.status_code, detail=detail)


async def _is_sod_waiver(request: Request, user: Any) -> bool:
    """May the caller waive separation of duties (approve or activate their own version, on the record)?
    A workspace admin, or a direct Ontos Admin, and not while acting as an applied role (the role
    switcher: the applied role replaces the caller's own roles). Never through a team role override (#1776)."""
    email = _email(user)
    if not email:
        return False
    try:
        applied = applied_role_for(user, request.app.state.settings_manager)
        if applied is not None and not applied.is_admin:
            return False
        groups = list(getattr(user, "groups", None) or [])
        if is_user_admin(groups, get_settings()):
            return True
        manager_auth = getattr(request.app.state, "authorization_manager", None)
        return bool(manager_auth is not None and manager_auth.is_user_ontos_admin(groups, email))
    except Exception as e:  # pragma: no cover - auth backends vary per env
        logger.warning("Separation-of-duties waiver check failed, refusing the waiver: %s", e)
        return False


async def _is_admin(request: Request, user: Any) -> bool:
    email = _email(user)
    if not email:
        return False
    try:
        # Acting as a lower applied role (role switcher): not an Access Policies admin, even for a workspace admin.
        applied = applied_role_for(user, request.app.state.settings_manager)
        if applied is not None and not applied.is_admin:
            return False
        # Development resolves the caller's groups once, on the identity (AuditCurrentUserDep).
        groups = list(getattr(user, "groups", None) or [])
        return await is_user_feature_admin(email, groups, FEATURE_ID, request)
    except Exception as e:  # pragma: no cover - auth backends vary per env
        logger.warning("Access Policies admin check failed, treating the caller as not admin: %s", e)
        return False


async def _subject_guard(request: Request, db: Any, user: Any) -> Any:
    """Who may make an Offer the terms of a Data Product: an Access Policies admin, or the
    product's owners — a member of its owner team or of its project (membership-based, no
    substring-admin shortcut). A deleted product (``None``) is for admins only.

    The caller's team memberships are looked up once per request, on first use, and reused by every
    check the returned callable makes (an update can check both the old and the new product).
    """
    from src.common.config import get_settings
    from src.controller.projects_manager import projects_manager
    from src.controller.teams_manager import teams_manager
    email = _email(user)
    is_admin = await _is_admin(request, user)
    try:
        groups = list(getattr(user, "groups", None) or []) if email else []
    except Exception:  # pragma: no cover - auth backends vary per env
        groups = []
    team_ids: Optional[set] = None
    project_member: dict = {}

    def can_manage(product: Any) -> bool:
        nonlocal team_ids
        if is_admin:
            return True
        if product is None or not email:
            return False
        try:
            if team_ids is None:
                team_ids = {str(t.id) for t in teams_manager.get_teams_for_user(db, email, groups)}
            if product.owner_team_id and str(product.owner_team_id) in team_ids:
                return True
            if product.project_id:
                pid = str(product.project_id)
                if pid not in project_member:
                    project_member[pid] = bool(projects_manager.is_user_project_member(
                        db=db, user_identifier=email, user_groups=groups or [],
                        project_id=pid, settings=get_settings()))
                return project_member[pid]
        except Exception:  # pragma: no cover - fail closed
            logger.exception("Ownership check for Offer subject failed")
        return False
    return can_manage


# ------------------------------------------------------------------ profile

@router.get("/profile")
async def get_profile(_: bool = _READ):
    """The Ontos ODRL profile vocabulary (actions, left operands, operators)."""
    return odrl.profile_vocabulary()


@router.get("/profile/shacl")
async def get_profile_shacl(_: bool = _READ):
    """SHACL shapes (Turtle) that validate ODRL policies against the Ontos profile in any SHACL engine."""
    return Response(shapes_turtle(), media_type="text/turtle",
                    headers={"Content-Disposition": 'attachment; filename="ontos-odrl-shapes.ttl"'})


@router.post("/validate")
async def validate_policy(db: DBSessionDep, payload: PolicyValidateRequest = Body(...), _: bool = _READ):
    issues = manager.validate_body(db, payload.policy_type, payload.conflict, payload.inherit_from, payload.rules)
    return {"valid": not any(i["severity"] == "error" for i in issues), "issues": issues}


@router.post("/check-access")
async def check_access(request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                       payload: CheckAccessRequest = Body(...), _: bool = _READ):
    """Evaluate "can principal do action on asset?" against active policies (or a what-if set)."""
    return manager.check_access(db, payload, viewer=_email(current_user), is_admin=await _is_admin(request, current_user))


@router.post("/policies/import", status_code=201)
async def import_policy(db: DBSessionDep, current_user: AuditCurrentUserDep,
                        payload: PolicyImportRequest = Body(...), _: bool = _WRITE):
    try:
        row = manager.import_jsonld(db, payload, _email(current_user))
    except AccessPolicyError as e:
        raise _http(e)
    return manager.to_read_dict(db, KIND_POLICY, row)


@router.get("/policies/{entity_id}/jsonld")
async def export_policy(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                        _: bool = _READ):
    try:
        row = manager.require_visible(db, KIND_POLICY, entity_id, _email(current_user), await _is_admin(request, current_user))
    except AccessPolicyError as e:
        raise _http(e)
    return manager.to_jsonld(db, row)


@router.get("/policies/{entity_id}/shacl")
async def validate_policy_shacl(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                                _: bool = _READ):
    """The policy's JSON-LD export validated against the Ontos ODRL SHACL shapes (pySHACL, offline)."""
    try:
        row = manager.require_visible(db, KIND_POLICY, entity_id, _email(current_user), await _is_admin(request, current_user))
    except AccessPolicyError as e:
        raise _http(e)
    doc = manager.to_jsonld(db, row)
    try:
        return await run_in_threadpool(validate_jsonld, doc)
    except Exception as e:  # pragma: no cover - malformed stored body
        logger.warning("SHACL validation failed for policy %s: %s", row.id, type(e).__name__)
        raise _http(AccessPolicyError("The policy could not be validated against the SHACL shapes", 422,
                                      code="shacl_validation_failed", params={}))


@router.get("/policies/{entity_id}/validation")
async def policy_validation(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            _: bool = _READ):
    try:
        row = manager.require_visible(db, KIND_POLICY, entity_id, _email(current_user), await _is_admin(request, current_user))
    except AccessPolicyError as e:
        raise _http(e)
    issues = manager.validate_body(db, row.policy_type, row.conflict, row.inherit_from or [], row.body or {})
    problems = manager.activation_problems(db, KIND_POLICY, row)
    return {
        "valid": not any(i["severity"] == "error" for i in issues),
        "issues": issues,
        "activation_problems": problems,
        "activation_problem_details": odrl.problem_dicts(problems),
    }


@router.get("/agreements/{entity_id}")
async def agreement_for_party(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep):
    """An Agreement as its party sees it: what it grants, the terms it binds, and the open duties."""
    from src.controller import access_agreements
    is_admin = await _is_admin(request, current_user)
    row = await _agreement_for_party(request, db, current_user, entity_id, is_admin)

    def view() -> Dict[str, Any]:
        # The terms as compiled: inherited rules bind the party too. Computed once, for the duties too.
        body, _ = manager._terms_doc(db, row)

        def brief(rules: List[Any]) -> List[Any]:
            return [{"action": r.get("action"), "label": access_agreements._duty_label(r.get("action")),
                     "target": r.get("target"), "constraint": r.get("constraint") or []}
                    for r in rules or [] if isinstance(r, dict)]
        return {
            "id": row.id, "name": row.name, "description": row.description, "status": row.status,
            "policy_type": row.policy_type, "access_grant_id": row.access_grant_id, "version": row.version,
            # The grant's facts for the terms page header, without raw ids (#1778).
            "access": access_agreements.agreement_access_summary(db, row),
            "permissions": brief(body.get("permission")), "prohibitions": brief(body.get("prohibition")),
            "obligations": brief(body.get("obligation")),
            "duties": access_agreements.duty_status(db, row, _email(current_user), is_admin, body),
        }
    return await run_in_threadpool(view)


@router.get("/policies/{entity_id}/duties")
async def agreement_duties(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep):
    """Duties on an Agreement: which are fulfilled, and which the caller may fulfil.

    Readable by the Agreement's own assignee (consumers usually lack the Access Policies feature)
    or with Access Policies read access."""
    from src.controller import access_agreements
    is_admin = await _is_admin(request, current_user)
    row = await _agreement_for_party(request, db, current_user, entity_id, is_admin)
    return access_agreements.duty_status(db, row, _email(current_user), is_admin,
                                                 access_agreements._terms(db, row))


# An Agreement's party sees it once its terms have been in force: an edited or unapproved version isn't the deal yet.
_PARTY_VISIBLE_STATUSES = ("active", "needs_review", "deprecated", "retired")


async def _agreement_for_party(request: Request, db: Any, user: Any, entity_id: str, is_admin: bool) -> Any:
    """The Agreement if the caller may see it; 404 otherwise.

    Its assignee sees it without the Access Policies feature once it's active (or was: deprecated, retired),
    and earlier only as its author or with Access Policies Read/Write. Anyone else needs Access Policies read
    access (and the usual personal-draft visibility)."""
    from src.controller import access_agreements
    from src.db_models.access_policies import AccessPolicyDb
    row = db.get(AccessPolicyDb, entity_id)
    email = (_email(user) or "").lower()
    needed = FeatureAccessLevel.READ_ONLY
    if row is not None and row.policy_type == "Agreement" and email in access_agreements._assignee_emails(row):
        if row.status in _PARTY_VISIBLE_STATUSES or email == (row.created_by or "").lower():
            return row
        needed = FeatureAccessLevel.READ_WRITE
    try:
        await enforce_feature_permission(FEATURE_ID, needed, user, request)
    except HTTPException:
        raise HTTPException(status_code=404, detail="Access Policy not found") from None
    try:
        return manager.require_visible(db, KIND_POLICY, entity_id, _email(user), is_admin)
    except AccessPolicyError as e:
        raise _http(e) from None


@router.post("/policies/{entity_id}/duties/fulfill")
async def fulfill_agreement_duty(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                                 payload: DutyFulfillRequest = Body(...)):
    """Fulfil a duty: the grantee accepts the terms (read access is enough — it's their own deal);
    other duties need an Access Policies admin. With auto-delivery on, now-unconditional grants ship."""
    from src.controller import access_agreements
    is_admin = await _is_admin(request, current_user)
    try:
        row = await _agreement_for_party(request, db, current_user, entity_id, is_admin)
        unlocked_before = access_agreements.unlocked_permissions(db, row)
        row = access_agreements.fulfill_duty(db, row, payload.action, _email(current_user), is_admin, payload.note)
        db.commit()
    except AccessPolicyError as e:
        raise _http(e)
    # Duties are per party: one party's acceptance can unlock its own permissions while others stay gated.
    # auto_deliver holds a self-approved Agreement back (it ships with the next reviewed policy release)
    if access_agreements.unlocked_permissions(db, row) > unlocked_before or not access_agreements.open_duties(db, row):
        access_agreements.auto_deliver(db, [row], _email(current_user), revoke=False)
    return access_agreements.duty_status(db, row, _email(current_user), is_admin,
                                                 access_agreements._terms(db, row))


@router.get("/offers")
async def offers_for_entity(request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            entity_type: str = Query(..., description="data_product"),
                            entity_id: str = Query(...),
                            include_inactive: bool = Query(False), _: bool = _READ):
    """Offers (terms of use) stated for an entity, e.g. a Data Product's access terms."""
    is_admin = await _is_admin(request, current_user)
    rows = [r for r in manager.offers_for(db, entity_type, entity_id, active_only=not include_inactive)
            if manager._visible(r, _email(current_user), is_admin)]
    manager.prefetch_subject_names(db, rows)
    return [manager.to_read_dict(db, KIND_POLICY, r) for r in rows]


# ------------------------------------------------- releases & ledger (Phase 2)

def _grant_manager(delivery_service: Any) -> Any:
    gm = delivery_service.grant_manager if delivery_service else None
    if gm is None:
        try:
            from src.controller.grant_manager import get_grant_manager
            gm = get_grant_manager()
        except RuntimeError:
            return None
    return gm


def _kind_resolver(delivery_service: Any, db: Any = None) -> Any:
    """Object kinds of 3-part UC names: the products' output ports first, then Unity Catalog — the same resolution
    as agreement releases, so a volume is a volume in every release (#1193 review)."""
    gm = _grant_manager(delivery_service)
    ws = getattr(gm, "workspace_client", None) if gm else None
    if db is not None:
        from src.controller.access_agreements import object_kind_resolver
        return object_kind_resolver(db, SimpleNamespace(grant_manager=gm))
    return uc_object_kind_resolver(ws) if ws else None


@router.get("/compile-targets")
async def list_compile_targets(db: DBSessionDep, delivery_service: Any = Depends(get_delivery_service),
                               _: bool = _READ):
    """Targets releases can compile for, the available adapters, and the Delivery Modes enabled in Settings."""
    modes = [m.value for m in delivery_service.get_active_modes()] if delivery_service else []
    return {"targets": [t.to_dict() for t in releases.targets(db)],
            "systems": [a.describe() for a in pt.adapters() if pt.adapter_enabled(a.system)], "delivery_modes": modes}


# Endpoints below that call the Databricks SDK (grants, object-kind lookups) are plain ``def``
# so FastAPI runs them in the threadpool instead of blocking the event loop.
@router.post("/releases/preview")
def preview_release(db: DBSessionDep, payload: ReleasePreviewRequest = Body(...),
                          delivery_service: Any = Depends(get_delivery_service), _: bool = _READ):
    """Compile active policies for a target and diff against the Grant Ledger, without saving."""
    try:
        return releases.compile(db, payload.target, resolve_object_kind=_kind_resolver(delivery_service, db))
    except AccessPolicyError as e:
        raise _http(e)


@router.get("/releases")
async def list_releases(db: DBSessionDep, target: Optional[str] = Query(None), status: Optional[str] = Query(None),
                        _: bool = _READ):
    return [releases.to_read_dict(r) for r in releases.list(db, target, status)]


@router.post("/releases", status_code=201)
def create_release(db: DBSessionDep, current_user: AuditCurrentUserDep,
                         payload: ReleaseCreateRequest = Body(...),
                         delivery_service: Any = Depends(get_delivery_service), _: bool = _WRITE):
    try:
        row = releases.create_release(db, payload.target, _email(current_user), payload.notes,
                                      resolve_object_kind=_kind_resolver(delivery_service, db))
    except AccessPolicyError as e:
        raise _http(e)
    return releases.to_read_dict(row)


async def _release_for_caller(request: Request, db: Any, current_user: Any, row: Any) -> Dict[str, Any]:
    """A release as the caller sees it. The author, submitter or last recompiler can't deliver it by hand unless
    they are a workspace admin (#1775, rule 8), so every route that returns a release carries that flag, not just
    the detail view."""
    me = _email(current_user)
    may_waive = await _is_sod_waiver(request, current_user)

    def view() -> Dict[str, Any]:  # sync ORM work: off the event loop
        out = releases.to_read_dict(row)
        # A revocation-only release (it only takes access away) is exempt: whoever ran the expiry sweep may
        # re-deliver or confirm it (#1775).
        exempt = releases.is_revocation_only(row)
        out["delivery_blocked_by_sod"] = is_author(me, releases.release_authors(db, row)) and not may_waive and not exempt
        # Whoever approved or submitted it can't confirm it applied either, unless they may waive (#1775).
        out["confirm_blocked_by_sod"] = releases.is_approver_or_submitter(row, me) and not may_waive and not exempt
        return out
    return await run_in_threadpool(view)


def _revocation_sod_exempt(db: Any, row: Any, user: Optional[str], authors: Any) -> bool:
    """Revocation-only releases skip separation of duties (#1775). True when the release is exempt; if the
    caller is one of ``authors`` (the rule would have applied), the timeline records it."""
    if not (user or "").strip() or not releases.is_revocation_only(row):
        return False  # no signed-in user: separation_of_duties() refuses it
    if is_author(user, authors):
        releases._log_timeline(db, row, "SoD not applied: revocation only", user)
    return True


@router.get("/releases/{release_id}")
async def get_release(release_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                      _: bool = _READ):
    try:
        return await _release_for_caller(request, db, current_user, releases.require(db, release_id))
    except AccessPolicyError as e:
        raise _http(e)


@router.post("/releases/{release_id}/recompile")
async def recompile_release(release_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            delivery_service: Any = Depends(get_delivery_service), _: bool = _WRITE):
    try:
        # Sync DB and UC work: off the event loop (the route is async only to build the caller's view).
        row = await run_in_threadpool(lambda: releases.recompile(
            db, release_id, _email(current_user), resolve_object_kind=_kind_resolver(delivery_service, db)))
    except AccessPolicyError as e:
        raise _http(e)
    return await _release_for_caller(request, db, current_user, row)


@router.post("/releases/{release_id}/status")
async def change_release_status(release_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                                payload: StatusChangeRequest = Body(...),
                                delivery_service: Any = Depends(get_delivery_service), _: bool = _WRITE):
    may_waive = await _is_sod_waiver(request, current_user)
    try:
        row = await run_in_threadpool(lambda: releases.change_status(
            db, release_id, payload.status, _email(current_user), payload.comment, may_waive_sod=may_waive,
            resolve_object_kind=_kind_resolver(delivery_service, db)))
    except AccessPolicyError as e:
        raise _http(e)
    return await _release_for_caller(request, db, current_user, row)


@router.post("/releases/{release_id}/deliver")
async def deliver_release(release_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                          payload: ReleaseDeliverRequest = Body(default_factory=ReleaseDeliverRequest),
                          delivery_service: Any = Depends(get_delivery_service), _: bool = _WRITE):
    """Ship an approved release through the chosen Delivery Modes. Any Read/Write user may deliver, except its
    author, submitter or last recompiler (separation of duties, #1775, rule 8); a workspace admin may break the
    glass, on the record. Revocation-only releases are exempt (whoever ran the expiry sweep may re-deliver them)."""
    user = _email(current_user)
    may_waive = await _is_sod_waiver(request, current_user)

    def run() -> Any:
        row = releases.require(db, release_id)
        # Only a deliverable release gets the SoD check: anything else gets deliver's own status error.
        authors = releases.release_authors(db, row)
        if row.status in DELIVERABLE_STATUSES and not _revocation_sod_exempt(db, row, user, authors) \
                and separation_of_duties(
                    user, authors, may_waive=may_waive,
                    message="Separation of duties: the author, submitter or whoever last recompiled it can't deliver this release",
                    no_user_message="A release can't be delivered without a signed-in user.",
                    code="release_deliver_separation_of_duties"):
            releases._log_timeline(db, row, "Separation of duties waived: delivered by a workspace admin or Ontos Admin "
                                            "(break-glass) as author, submitter or whoever last recompiled it", user)
        return releases.deliver(db, release_id, user, delivery_service, payload.modes,
                                resolve_object_kind=_kind_resolver(delivery_service, db))
    try:
        # SDK grants, Git pushes and the sync session: off the event loop.
        row = await run_in_threadpool(run)
    except (AccessPolicyError, ValueError) as e:
        raise _http(e if isinstance(e, AccessPolicyError) else AccessPolicyError(
            str(e), code="delivery_failed", params={"reason": str(e)}))
    return await _release_for_caller(request, db, current_user, row)


@router.post("/releases/{release_id}/confirm-applied")
async def confirm_release_applied(release_id: str, request: Request, db: DBSessionDep,
                                  current_user: AuditCurrentUserDep,
                                  payload: ReleaseConfirmRequest = Body(default_factory=ReleaseConfirmRequest),
                                  _: bool = _WRITE):
    """Confirm an Indirect / Manual release was applied on the target; updates the Grant Ledger. Any Read/Write
    user may confirm, except whoever approved or submitted the release (separation of duties, #1775); a workspace
    admin or direct Ontos Admin may waive it, on the record. Revocation-only releases are exempt; whoever
    delivered a release may confirm it."""
    user = _email(current_user)
    may_waive = await _is_sod_waiver(request, current_user)

    def run() -> Any:
        row = releases.require(db, release_id)
        # Only a delivered release gets the SoD check: anything else gets confirm_applied's own status error.
        authors = (row.approved_by, row.submitted_by)
        if row.status == R_DELIVERED and not _revocation_sod_exempt(db, row, user, authors) \
                and separation_of_duties(
                    user, authors, may_waive=may_waive,
                    message="Separation of duties: whoever approved or submitted this release can't confirm it applied",
                    no_user_message="A release can't be confirmed as applied without a signed-in user.",
                    code="release_confirm_separation_of_duties"):
            releases._log_timeline(db, row, "Separation of duties waived: confirmed applied by a workspace admin or "
                                            "Ontos Admin (break-glass) as approver or submitter", user)
        return releases.confirm_applied(db, release_id, user, payload.comment)
    try:
        row = await run_in_threadpool(run)
    except AccessPolicyError as e:
        raise _http(e)
    return await _release_for_caller(request, db, current_user, row)


@router.post("/releases/{release_id}/live-diff")
def release_live_diff(release_id: str, db: DBSessionDep,
                            delivery_service: Any = Depends(get_delivery_service), _: bool = _WRITE):
    """Compare the release's desired grants with live Unity Catalog grants (report-only)."""
    gm = _grant_manager(delivery_service)
    if gm is None:
        raise HTTPException(status_code=503, detail="Grant manager is not configured")
    try:
        return releases.live_diff(db, release_id, gm.get_grants, gm.get_abac_policies)
    except AccessPolicyError as e:
        raise _http(e)


@router.get("/ledger")
async def get_ledger(db: DBSessionDep, target: Optional[str] = Query(None),
                     status: Optional[str] = Query("active", description="active | revoked; empty for all"),
                     principal: Optional[str] = Query(None), _: bool = _READ):
    """Grants Ontos has applied and tracks (including expiry for time-bound access)."""
    return releases.ledger(db, target, status or None, principal)


@router.post("/ledger/revoke-expired")
def revoke_expired(db: DBSessionDep, current_user: AuditCurrentUserDep,
                         payload: RevokeExpiredRequest = Body(default_factory=RevokeExpiredRequest),
                         delivery_service: Any = Depends(get_delivery_service), _: bool = _ADMIN):
    """Create and deliver a revocation release for every expired ledger grant (schedule this as a job)."""
    try:
        row = releases.revoke_expired(db, payload.target, _email(current_user), delivery_service)
    except AccessPolicyError as e:
        raise _http(e)
    return {"release": releases.to_read_dict(row) if row else None,
            "revoked": (row.changes or {}).get("remove", []) if row else []}


# ------------------------------------------------- drift (report only, Phase 4)

@router.get("/drift-reports")
async def list_drift_reports(db: DBSessionDep, target: Optional[str] = Query(None),
                             limit: int = Query(50, ge=1, le=500), _: bool = _READ):
    return [releases.drift_to_dict(r) for r in releases.drift_reports(db, target, limit)]


@router.get("/drift-reports/{report_id}")
async def get_drift_report(report_id: str, db: DBSessionDep, _: bool = _READ):
    try:
        return releases.drift_to_dict(releases.drift_report(db, report_id), full=True)
    except AccessPolicyError as e:
        raise _http(e)


@router.post("/drift-reports", status_code=201)
def reconcile_target(db: DBSessionDep, current_user: AuditCurrentUserDep,
                     payload: RevokeExpiredRequest = Body(default_factory=RevokeExpiredRequest),
                     delivery_service: Any = Depends(get_delivery_service), _: bool = _ADMIN):
    """Read live grants for a target's ledger and store a drift report (changes nothing)."""
    try:
        # The target's adapter picks the reader (UC: the GrantManager) — never UC for another platform.
        row = releases.reconcile(db, payload.target, _grant_manager(delivery_service), _email(current_user))
    except AccessPolicyError as e:
        raise _http(e)
    return releases.drift_to_dict(row, full=True)


# ------------------------------------------------- generic per-kind CRUD

def _register_kind(segment: str, kind: str, create_model: Any, update_model: Any, write: Any = _WRITE) -> None:
    """Register list/get/create/update/delete/versions/status for one entity kind (``write`` guards changes)."""

    async def _visible_row(request: Request, db: Any, current_user: Any, entity_id: str) -> Any:
        return manager.require_visible(db, kind, entity_id, _email(current_user), await _is_admin(request, current_user))

    async def list_entities(
        request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
        include_history: bool = Query(False, description="Return every version instead of one per family"),
        status: Optional[str] = Query(None),
        _: bool = _READ,
    ):
        is_admin = await _is_admin(request, current_user)
        rows = manager.list(db, kind, include_history=include_history, status=status,
                            viewer=_email(current_user), is_admin=is_admin)
        if kind == KIND_POLICY:
            manager.prefetch_subject_names(db, rows)
        elif kind == KIND_TARGET:
            counts = manager.tracked_counts(db)
            for r in rows:
                r._tracked_grants = counts.get(r.key, 0)
        return [manager.to_read_dict(db, kind, r) for r in rows]

    async def get_entity(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                         _: bool = _READ):
        try:
            row = await _visible_row(request, db, current_user, entity_id)
        except AccessPolicyError as e:
            raise _http(e)
        return manager.to_read_dict(db, kind, row)

    async def create_entity(request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            payload: create_model = Body(...), _: bool = write):  # type: ignore[valid-type]
        try:
            guard = await _subject_guard(request, db, current_user) if kind == KIND_POLICY else None
            row = manager.create(db, kind, payload, _email(current_user), can_manage_subject=guard)
        except AccessPolicyError as e:
            raise _http(e)
        return manager.to_read_dict(db, kind, row)

    async def update_entity(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            payload: update_model = Body(...), _: bool = write):  # type: ignore[valid-type]
        try:
            await _visible_row(request, db, current_user, entity_id)
            guard = await _subject_guard(request, db, current_user) if kind == KIND_POLICY else None
            row = manager.update(db, kind, entity_id, payload, _email(current_user), can_manage_subject=guard)
        except AccessPolicyError as e:
            raise _http(e)
        return manager.to_read_dict(db, kind, row)

    async def delete_entity(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            _: bool = write):
        try:
            await _visible_row(request, db, current_user, entity_id)
            manager.delete(db, kind, entity_id, _email(current_user))
        except AccessPolicyError as e:
            raise _http(e)
        return {"deleted": entity_id}

    async def list_versions(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            _: bool = _READ):
        try:
            await _visible_row(request, db, current_user, entity_id)
            is_admin = await _is_admin(request, current_user)
            rows = [r for r in manager.versions(db, kind, entity_id)
                    if manager._visible(r, _email(current_user), is_admin)]
        except AccessPolicyError as e:
            raise _http(e)
        return [
            {"id": r.id, "name": r.name, "version": r.version, "status": r.status,
             "parent_id": r.parent_id, "change_summary": r.change_summary,
             "created_at": r.created_at, "created_by": r.created_by,
             # camelCase twins for the shared VersionSelector (EntityVersionRow).
             "versionFamilyId": r.version_family_id, "changeSummary": r.change_summary,
             "draftOwnerId": r.draft_owner_id, "createdAt": r.created_at}
            for r in rows
        ]

    async def new_version(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                          payload: NewVersionRequest = Body(...), _: bool = write):
        try:
            await _visible_row(request, db, current_user, entity_id)
            guard = await _subject_guard(request, db, current_user) if kind == KIND_POLICY else None
            row = manager.create_new_version(db, kind, entity_id, payload.new_version,
                                             payload.change_summary, _email(current_user), can_manage_subject=guard)
        except AccessPolicyError as e:
            raise _http(e)
        return manager.to_read_dict(db, kind, row)

    async def change_status(entity_id: str, request: Request, db: DBSessionDep, current_user: AuditCurrentUserDep,
                            payload: StatusChangeRequest = Body(...), _: bool = write):
        try:
            await _visible_row(request, db, current_user, entity_id)
            row = manager.change_status(db, kind, entity_id, payload.status, _email(current_user), payload.comment,
                                        may_waive_sod=await _is_sod_waiver(request, current_user))
        except AccessPolicyError as e:
            raise _http(e)
        return manager.to_read_dict(db, kind, row)

    base = f"/{segment}"
    label = manager.spec(kind).label
    routes: List[tuple] = [
        ("GET", base, list_entities, None),
        ("POST", base, create_entity, 201),
        ("GET", base + "/{entity_id}", get_entity, None),
        ("PUT", base + "/{entity_id}", update_entity, None),
        ("DELETE", base + "/{entity_id}", delete_entity, None),
        ("GET", base + "/{entity_id}/versions", list_versions, None),
        ("POST", base + "/{entity_id}/versions", new_version, 201),
        ("POST", base + "/{entity_id}/status", change_status, None),
    ]
    for method, path, fn, code in routes:
        fn.__name__ = f"{fn.__name__}_{kind}"
        kwargs: dict = {"methods": [method], "name": f"{fn.__name__}", "summary": f"{fn.__name__.split('_' + kind)[0].replace('_', ' ').capitalize()} ({label})"}
        if code:
            kwargs["status_code"] = code
        router.add_api_route(path, fn, **kwargs)


_register_kind("policies", KIND_POLICY, AccessPolicyCreate, AccessPolicyUpdate)
_register_kind("audiences", KIND_AUDIENCE, CollectionCreate, CollectionUpdate)
_register_kind("asset-collections", KIND_ASSET_COLLECTION, CollectionCreate, CollectionUpdate)
# Where grants get pushed is an administrative decision.
_register_kind("targets", KIND_TARGET, TargetCreate, TargetUpdate, write=_ADMIN)


def register_routes(app):
    """Register routes with the app"""
    app.include_router(router)
    logger.info("Access Policies routes registered")
