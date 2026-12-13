"""Access Grants as ODRL Agreements (Phase 3).

An approved Access Grant is a concrete deal between the approving admin
(``assigner``) and the requester (``assignee``) — an ``odrl:Agreement``. Recording
it as an Access Policy makes it part of the one permission model:

* it is **active** right away — the access-request approval *is* its review
  (``submitted_by`` = requester, ``approved_by`` = approver, separation of duties held);
* its permissions target the entity's UC assets (Data Product → output ports'
  ``asset_identifier``) with action from the permission level and
  ``dateTime lteq expires_at``, so compiled grants carry the expiry and the Grant
  Ledger sweep revokes them on time;
* every normal release includes it; with ``ACCESS_AGREEMENTS_AUTO_DELIVER`` (off by
  default) it is also shipped immediately as an **agreement-scoped release** (only
  this Agreement's grants, expiry updates included — unrelated pending policy
  changes never ride along);
* revoking or expiring the grant retires the Agreement and, with
  ``ACCESS_AGREEMENTS_AUTO_REVOKE`` (on by default), ships the matching revocation
  right away. That can only ever remove grants Ontos applied (Grant Ledger), so it
  is safe on installs that never delivered Agreements.

Everything here is best-effort from the Access Grants flow's point of view: a
failure is logged and never blocks approving or revoking a grant.
"""
import contextlib
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, List, Optional

from sqlalchemy.orm import Session

from src.common import odrl
from src.common import uc_policy_adapter as uc
from src.common.config import get_settings
from src.common.logging import get_logger
from src.controller.access_policies_manager import (
    KIND_POLICY,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    AccessPoliciesManager,
)
from src.controller.access_policy_releases_manager import mark_in_flight, unmark_in_flight
from src.db_models.access_policies import AccessPolicyDb, AccessPolicyReleaseDb

logger = get_logger(__name__)

KIND_AGREEMENT_RELEASE = "agreement"
# Body key recording an admin's override of self-approval (explicit, so it never depends on string matching).
SELF_APPROVED_KEY = "selfApproved"
# Target the grant flow records when the entity has no UC securable: it grants nothing by design.
FALLBACK_TARGET_PREFIX = "urn:ontos:"

# Access Grant permission level → profile actions. Levels are cumulative: write implies read.
PERMISSION_ACTIONS = {"READ": ("read",), "WRITE": ("read", "modify"), "MANAGE": ("read", "modify", "ontos:manage")}
_INACTIVE_PORT_STATUSES = {"deprecated", "retired", "inactive"}
# Output-port asset types that are UC objects (catalog.schema.object).
_UC_OBJECT_TYPES = {"table", "view", "materialized_view", "streaming_table", "volume", "function", "model",
                    "uc_table", "uc_view", "uc_volume", "uc_function", "uc_model"}
# Entity types an Access Grant may name directly, with the UC name depth they require.
_DIRECT_ENTITY_DEPTH = {"catalog": 1, "schema": 2, "table": 3, "view": 3, "volume": 3,
                        "asset": 3, "uc_asset": 3, "dataset": 3}


def _uc_name(value: Optional[str], depth: int) -> Optional[str]:
    """A dotted UC name with exactly ``depth`` non-empty parts (no wildcards), else None."""
    parts = (value or "").strip().split(".")
    if len(parts) != depth or not all(p.strip() and "*" not in p and " " not in p.strip() for p in parts):
        return None
    return ".".join(p.strip() for p in parts)


def _is_fallback_target(target: Any) -> bool:
    """The ``urn:ontos:<entity-type>:<id>`` placeholder (asset collections have their own IRI prefix)."""
    return (isinstance(target, str) and target.startswith(FALLBACK_TARGET_PREFIX)
            and not target.startswith(odrl.ASSET_COLLECTION_IRI_PREFIX))


def _target_kind(target: Any) -> str:
    if isinstance(target, dict):
        return "inline collection"
    if isinstance(target, str) and target.startswith(odrl.ASSET_COLLECTION_IRI_PREFIX):
        return "asset collection"
    return "unsupported target"


def _is_shortening(new_expires: Optional[str], ledger_expires: Optional[str]) -> bool:
    """Whether a compiled expiry ends the grant earlier than the ledger does (no expiry = forever)."""
    new = uc.parse_iso(new_expires)
    if new is None:
        return False
    old = uc.parse_iso(ledger_expires)
    return old is None or new < old


def _utc_iso(value: Optional[datetime]) -> Optional[str]:
    """An aware UTC ISO-8601 value ('Z'). A naive datetime is UTC (the database stores UTC)."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def entity_targets(db: Session, entity_type: str, entity_id: str) -> List[str]:
    """UC securable refs an Access Grant on this entity covers (empty if none are known).

    Strict on purpose: a wrong guess (a topic name read as a catalog) would over-grant.
    """
    entity_type = (entity_type or "").lower()
    if entity_type == "data_product":
        from src.db_models.data_products import OutputPortDb

        refs: List[str] = []
        for port in db.query(OutputPortDb).filter(OutputPortDb.product_id == entity_id).all():
            if (port.status or "").lower() in _INACTIVE_PORT_STATUSES:
                continue
            if port.asset_type and port.asset_type.lower() not in _UC_OBJECT_TYPES:
                continue
            name = _uc_name(port.asset_identifier, 3)
            if name and odrl.UC_PREFIX + name not in refs:
                refs.append(odrl.UC_PREFIX + name)
        return refs
    depth = _DIRECT_ENTITY_DEPTH.get(entity_type)
    name = _uc_name(str(entity_id), depth) if depth else None
    return [odrl.UC_PREFIX + name] if name else []


class AgreementService:
    def __init__(self, policies: Optional[AccessPoliciesManager] = None):
        self.policies = policies or AccessPoliciesManager()

    # ------------------------------------------------------------ lifecycle

    def for_grant(self, db: Session, grant_id: Any) -> List[AccessPolicyDb]:
        return db.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant_id)).all()

    def create_for_grant(self, db: Session, grant: Any, *, requested_by: Optional[str],
                         approved_by: Optional[str], self_approved: bool = False) -> AccessPolicyDb:
        """Record an approved Access Grant as an active ``odrl:Agreement``."""
        targets = entity_targets(db, grant.entity_type, grant.entity_id)
        if not targets:
            # Keep the deal on record; the compiler reports the non-UC target and grants nothing.
            targets = [f"{FALLBACK_TARGET_PREFIX}{grant.entity_type}:{grant.entity_id}"]
        actions = PERMISSION_ACTIONS.get(str(grant.permission_level).upper(), ("read",))
        expires = _utc_iso(grant.expires_at)
        constraint = [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": expires}] if expires else []
        rules = {"permission": [
            {"target": t, "action": a, "assignee": f"user:{grant.grantee_email}",
             **({"assigner": f"user:{approved_by}"} if approved_by else {}), "constraint": constraint}
            for t in targets for a in actions
        ]}
        label = grant.entity_name or grant.entity_id
        body = self.policies._normalize_rules("Agreement", odrl.DEFAULT_AUTHORED_CONFLICT, [], rules)
        body[SELF_APPROVED_KEY] = bool(self_approved)
        row = AccessPolicyDb(
            name=f"Agreement: {grant.grantee_email} → {label}",
            description=f"Access Grant {grant.id}: {grant.permission_level} on {grant.entity_type} '{label}'"
                        + (f" until {expires}" if expires else ""),
            status=STATUS_ACTIVE, policy_type="Agreement", conflict=odrl.DEFAULT_AUTHORED_CONFLICT,
            inherit_from=[], body=body,
            access_grant_id=str(grant.id),
            created_by=approved_by, submitted_by=requested_by, approved_by=approved_by,
        )
        db.add(row)
        db.flush()
        self.policies._rebuild_index(db, row)
        self.policies._log_timeline(db, KIND_POLICY, row.id,
                                    f"Agreement recorded from approved Access Grant {grant.id}", approved_by)
        return row

    def retire_for_grant(self, db: Session, grant_id: Any, user: Optional[str], reason: str) -> List[AccessPolicyDb]:
        """The grant was revoked or expired: retire its Agreement(s) (system transition)."""
        retired = []
        for row in self.for_grant(db, grant_id):
            if row.status == STATUS_RETIRED:
                continue
            row.status, row.updated_by = STATUS_RETIRED, user
            self.policies._log_timeline(db, KIND_POLICY, row.id, f"Agreement retired: {reason}", user)
            retired.append(row)
        db.flush()
        return retired

    # ------------------------------------------------------------ delivery

    def prepare_release(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *,
                        revoke: bool = False, release_id: Optional[str] = None) -> Optional[AccessPolicyReleaseDb]:
        """An auto-approved release with only these Agreements' changes (None if there is nothing to ship).

        Uses the regular compile-vs-ledger diff and keeps the entries whose provenance includes one
        of the Agreements: grants to add (or expiry updates, e.g. a renewal) when provisioning; grants
        to revoke / stop tracking when revoking.
        """
        from src.controller.access_policy_releases_manager import R_APPROVED, PolicyReleaseManager

        uids = {a.uid for a in agreements}
        if not uids:
            return None
        rm = PolicyReleaseManager(self.policies)
        compiled = rm.compile(db, uc.TARGET_UC)
        changes = compiled["changes"]

        def mine(cat: str) -> List[uc.UCGrant]:
            return [g for g in (uc.UCGrant.from_dict(d) for d in changes.get(cat) or [])
                    if any(s.get("policy_uid") in uids for s in g.sources or [])]

        if revoke:
            # A retired Agreement is gone from the compile: match removals on the ledger's provenance, and the
            # expiry shrink of a grant another source still wants the same way (its compiled sources lack us).
            held = {(r.principal, r.securable_type, r.securable_name, r.privilege): r.expires_at
                    for r in rm.active_ledger(db, uc.TARGET_UC)
                    if any(s.get("policy_uid") in uids for s in r.sources or [])}
            # Only a shorter expiry ships (fail closed): an extension or a source-only change would carry
            # unreleased policy edits along, so those wait for the next reviewed policy release.
            shrink = [g for g in (uc.UCGrant.from_dict(d) for d in changes.get("update") or [])
                      if g.key in held and _is_shortening(g.expires_at, held[g.key])]
            scoped = uc.GrantDiff(remove=mine("remove"), untrack=mine("untrack"), update=shrink)
        else:
            scoped = uc.GrantDiff(add=mine("add"), update=mine("update"))
        if scoped.empty:
            if revoke:
                self._note_unresolved(db, agreements, user)
            return None
        out = scoped.to_dict()
        out["sql"] = uc.render_sql(scoped)
        names = ", ".join(a.name for a in agreements)
        row = rm._insert(db, AccessPolicyReleaseDb(
            **({"id": release_id} if release_id else {}),
            target=uc.TARGET_UC, release_kind=KIND_AGREEMENT_RELEASE, status=R_APPROVED,
            notes=f"{'Revocation of' if revoke else 'Provisioning'} {names}",
            # The direction is explicit: a renewal (update-only) is a provision, not a revocation.
            plan={"compiled_at": compiled["plan"]["compiled_at"], "direction": "revoke" if revoke else "provision"},
            changes=out, issues=[], ledger_fingerprint=compiled["ledger_fingerprint"],
            source_policies=[{"id": a.id, "uid": a.uid, "name": a.name, "version": a.version} for a in agreements],
            created_by=user, submitted_by=agreements[0].submitted_by, approved_by=agreements[0].approved_by,
        ))
        rm._log_timeline(db, row, f"Release #{row.sequence} created for {names}", user)
        return row

    def _note_unresolved(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str]) -> None:
        """A revocation found nothing to ship, but an Agreement names targets the compile can't resolve.

        A retired Agreement is not compiled at all, so look at its own targets. Its grants may be
        unknown to the ledger match, so say so on the record (fail closed: nothing is silently skipped).
        """
        for a in agreements:
            # The deliberate urn:ontos fallback grants nothing by design: it is not an unresolved target.
            reasons = sorted({_target_kind(r.get("target")) for r in (a.body or {}).get("permission") or []
                              if not (isinstance(r.get("target"), str) and r["target"].startswith(odrl.UC_PREFIX))
                              and not _is_fallback_target(r.get("target"))})
            if not reasons:
                continue
            msg = (f"Revocation not shipped: the targets could not be resolved to UC securables "
                   f"({'; '.join(reasons)}) — check the Grant Ledger and the next policy release")
            logger.warning("Agreement %s: %s", a.id, msg)
            self.policies._log_timeline(db, KIND_POLICY, a.id, msg, user)
        db.flush()

    def deliver(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str], delivery_service: Any, *,
                revoke: bool = False) -> Optional[AccessPolicyReleaseDb]:
        """Prepare and deliver in one transaction (tests / callers that own the commit)."""
        from src.controller.access_policy_releases_manager import PolicyReleaseManager

        row = self.prepare_release(db, agreements, user, revoke=revoke)
        return PolicyReleaseManager(self.policies).deliver(db, row.id, user, delivery_service) if row else None


# ---------------------------------------------------------------- Access Grants hooks

def _delivery_service() -> Any:
    try:
        from src.controller.delivery_service import get_delivery_service
        return get_delivery_service()
    except RuntimeError:
        return None


def on_grant_approved(db: Session, grant: Any, requested_by: Optional[str], approved_by: Optional[str], *,
                      self_approved: bool = False) -> Optional[AccessPolicyDb]:
    """Called inside the approval transaction. Never raises."""
    try:
        with db.begin_nested():
            return AgreementService().create_for_grant(db, grant, requested_by=requested_by, approved_by=approved_by,
                                                       self_approved=self_approved)
    except Exception as e:
        logger.error("Could not record Agreement for Access Grant %s: %s", getattr(grant, "id", "?"), e, exc_info=True)
        return None


def on_grant_ended(db: Session, grant_id: Any, user: Optional[str], reason: str) -> List[AccessPolicyDb]:
    """Called inside the revoke / expiry transaction. Never raises."""
    try:
        with db.begin_nested():
            return AgreementService().retire_for_grant(db, grant_id, user, reason)
    except Exception as e:
        logger.error("Could not retire Agreement for Access Grant %s: %s", grant_id, e, exc_info=True)
        return []


# Off by default in tests (set in conftest): the request's Agreement delivery then runs inline and deterministically.
_inline_delivery = False
# One worker serialises every agreement delivery (no thread per decision, no pile-up of pooled sessions).
_executor: Optional[ThreadPoolExecutor] = None
_executor_lock = threading.Lock()


def set_inline_delivery(inline: bool) -> None:
    global _inline_delivery
    _inline_delivery = inline


def is_self_approved(agreement: AccessPolicyDb) -> bool:
    """An admin's override of self-approval: the requester approved their own request.

    The explicit flag written at creation wins. Rows without it fall back to the requester / approver
    identity check (stripped, case-insensitive).
    """
    flag = (agreement.body or {}).get(SELF_APPROVED_KEY)
    if flag is not None:
        return bool(flag)
    from src.controller.access_grants_manager import is_own_request

    return is_own_request(agreement.submitted_by, [agreement.approved_by])


def deliver_after_commit(db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *, revoke: bool) -> None:
    """Ship the Agreements' release off the request's commit path (a daemon thread with its own session).

    Call after the grant transaction committed. The platform calls can be slow and must not hold up the
    request; a failure is logged, never raised.
    """
    if not agreements:
        return
    if _inline_delivery:
        auto_deliver(db, agreements, user, revoke=revoke)
        return
    try:
        ids = [a.id for a in agreements]
        global _executor
        with _executor_lock:
            if _executor is None:
                _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agreement-delivery")
            _executor.submit(_deliver_in_background, ids, user, revoke)
    except Exception as e:
        logger.error("Could not start the agreement delivery in the background: %s", e, exc_info=True)


def _deliver_in_background(agreement_ids: List[Any], user: Optional[str], revoke: bool) -> None:
    """Thread body: a fresh session, the Agreements reloaded by id. Never raises."""
    db = None
    try:
        from src.common.database import get_session_factory

        db = get_session_factory()()
        rows = db.query(AccessPolicyDb).filter(AccessPolicyDb.id.in_(agreement_ids)).all()
        auto_deliver(db, rows, user, revoke=revoke)
    except Exception as e:
        logger.error("Background agreement delivery failed: %s", e, exc_info=True)
    finally:
        if db is not None:
            with contextlib.suppress(Exception):
                db.close()


def _hold_self_approved(db: Session, agreements: List[AccessPolicyDb], user: Optional[str]) -> List[AccessPolicyDb]:
    """A self-approved grant is recorded but ships with the next reviewed policy release, not on its own."""
    held = [a for a in agreements if is_self_approved(a)]
    if not held:
        return agreements
    for a in held:
        AgreementService().policies._log_timeline(
            db, KIND_POLICY, a.id,
            "Self-approved (admin override of self-approval): not delivered automatically — "
            "it ships with the next reviewed policy release", user)
    db.commit()
    return [a for a in agreements if not is_self_approved(a)]


def auto_deliver(db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *, revoke: bool) -> None:
    """After the grant transaction committed: ship one agreement-scoped release if enabled. Never raises.

    The release row is committed *before* anything reaches the platform: if delivery then fails
    halfway, the release is kept as ``failed`` (re-deliverable; GRANT / REVOKE are idempotent)
    instead of being rolled back while some grants may already be live. A self-approved grant is
    held back (provisioning only: revocations always ship).
    """
    try:
        if not agreements:
            return
        settings = get_settings()
        enabled = settings.ACCESS_AGREEMENTS_AUTO_REVOKE if revoke else settings.ACCESS_AGREEMENTS_AUTO_DELIVER
        if not enabled:
            return
        if not revoke:
            agreements = _hold_self_approved(db, agreements, user)
        if not agreements:
            return
        _ship_agreement_release(db, agreements, user, revoke=revoke)
    except Exception as e:
        logger.error("Agreement auto-delivery failed: %s", e, exc_info=True)
        with contextlib.suppress(Exception):
            db.rollback()


def _ship_agreement_release(db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *, revoke: bool) -> None:
    from src.controller.access_policy_releases_manager import R_FAILED, PolicyReleaseManager

    service = _delivery_service()
    if service is None or not service.get_active_modes():
        what = "revocation" if revoke else "provisioning"
        for a in agreements:
            AgreementService().policies._log_timeline(
                db, KIND_POLICY, a.id, f"No Delivery Mode is enabled — the {what} needs a policy release", user)
        db.commit()
        logger.warning("Agreement %s not delivered: no Delivery Mode available — a policy release is needed", what)
        return
    # Marked in flight before the row is committed, so the sweep never re-delivers it while this runs.
    release_id = str(uuid.uuid4())
    mark_in_flight(release_id)
    try:
        try:
            row = AgreementService().prepare_release(db, agreements, user, revoke=revoke, release_id=release_id)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error("Could not prepare the agreement release: %s", e, exc_info=True)
            return
        if row is None:
            return
        try:
            PolicyReleaseManager().deliver(db, release_id, user, service)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error("Agreement release %s failed during delivery: %s", release_id, e, exc_info=True)
            try:
                failed = db.get(AccessPolicyReleaseDb, release_id)
                if failed is not None:
                    failed.status = R_FAILED
                    PolicyReleaseManager()._log_timeline(
                        db, failed, "Delivery failed partway — re-deliver it, then check the live state", user)
                    db.commit()
            except Exception:  # pragma: no cover - best-effort bookkeeping
                db.rollback()
    finally:
        unmark_in_flight(release_id)
