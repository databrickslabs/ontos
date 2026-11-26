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
from typing import Any, Dict, List, Optional

from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from src.common import odrl
from src.common import policy_targets as pt
from src.common import uc_policy_adapter as uc
from src.common.config import get_settings
from src.common.logging import get_logger
from src.common.policy_targets import inside
from src.controller.access_policies_manager import (
    KIND_POLICY,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    AccessPoliciesManager,
)
from src.db_models.access_policies import AccessPolicyDb, AccessPolicyReleaseDb

logger = get_logger(__name__)

KIND_AGREEMENT_RELEASE = "agreement"

# Access Grant permission level → profile actions. Levels are cumulative: write implies read.
PERMISSION_ACTIONS = {"READ": ("read",), "WRITE": ("read", "modify"), "MANAGE": ("read", "modify", "ontos:manage")}
_ACTIVE_PORT_STATUSES = {"active", "published", "certified"}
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


def entity_targets(db: Session, entity_type: str, entity_id: str) -> List[str]:
    """UC securable refs an Access Grant on this entity covers (empty if none are known).

    Strict on purpose: a wrong guess (a topic name read as a catalog) would over-grant.
    """
    entity_type = (entity_type or "").lower()
    if entity_type == "data_product":
        from src.db_models.data_products import OutputPortDb

        refs: List[str] = []
        for port in db.query(OutputPortDb).filter(OutputPortDb.product_id == entity_id).all():
            if (port.status or "active").lower() not in _ACTIVE_PORT_STATUSES:
                continue  # draft / proposed / deprecated ports aren't something to grant on yet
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
                         approved_by: Optional[str]) -> AccessPolicyDb:
        """Record an approved Access Grant as an active ``odrl:Agreement``."""
        targets = entity_targets(db, grant.entity_type, grant.entity_id)
        if not targets:
            # Keep the deal on record; the compiler reports the non-UC target and grants nothing.
            targets = [f"urn:ontos:{grant.entity_type}:{grant.entity_id}"]
        actions = PERMISSION_ACTIONS.get(str(grant.permission_level).upper(), ("read",))
        expires = grant.expires_at.isoformat().replace("+00:00", "Z") if grant.expires_at else None
        constraint = [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": expires}] if expires else []
        rules = {"permission": [
            {"target": t, "action": a, "assignee": f"user:{grant.grantee_email}",
             **({"assigner": f"user:{approved_by}"} if approved_by else {}), "constraint": constraint}
            for t in targets for a in actions
        ]}
        label = grant.entity_name or grant.entity_id
        # The product's terms (its active Offers) bind this consumer. An Agreement records the deal as
        # concluded, so the terms are snapshotted (ODRL inheritance resolved once, Offer-aware: the
        # Offers' prohibitions / obligations bound to the grantee, never their permissions) — a later
        # Offer change or retirement doesn't silently rewrite existing Agreements.
        offers = self.policies.offers_for(db, grant.entity_type, grant.entity_id)
        body = self.policies._normalize_rules("Agreement", odrl.DEFAULT_AUTHORED_CONFLICT, [], rules)
        conflict = odrl.DEFAULT_AUTHORED_CONFLICT
        notes: List[str] = []
        if offers:
            # Each Offer as compiled (its own inheritFrom resolved), so inherited baseline terms count too.
            by_uid: Dict[str, Dict[str, Any]] = {}
            for o in offers:
                doc, errs = self.policies._policy_doc(db, o)
                notes.extend(f"{o.name}: {e}" for e in errs)
                by_uid[o.uid] = {**doc, "type": "Offer", "inheritFrom": []}
            merged, errors = odrl.resolve_inheritance(
                {"uid": "urn:ontos:policy:new", "type": "Agreement", "conflict": None,
                 "profile": [odrl.ONTOS_PROFILE], "inheritFrom": list(by_uid), **body}, by_uid.get)
            notes.extend(errors)
            # Keep the terms' meaning: the Offers' conflict strategy (spec rules for differing ones).
            conflict = merged.get("conflict") or odrl.DEFAULT_AUTHORED_CONFLICT
            body = {k: merged.get(k) or [] for k in odrl.RULE_KINDS}
            for perm in body["permission"]:
                # The access-request approval is the approval the terms ask for.
                if any(d.get("action") == "ontos:obtainApproval" for d in perm.get("duty") or []):
                    perm["duty"] = [d for d in perm["duty"] if d.get("action") != "ontos:obtainApproval"]
                    notes.append("ontos:obtainApproval fulfilled by the Access Grant approval")
            if any(p.get("duty") for p in body["permission"]):
                notes.append("open duties from the product's terms — access is granted once they are fulfilled")
        terms = "; terms from " + ", ".join(f"{o.name} v{o.version}" for o in offers) if offers else ""
        row = AccessPolicyDb(
            name=f"Agreement: {grant.grantee_email} → {label}",
            description=f"Access Grant {grant.id}: {grant.permission_level} on {grant.entity_type} '{label}'"
                        + (f" until {expires}" if expires else "") + terms,
            status=STATUS_ACTIVE, policy_type="Agreement", conflict=conflict,
            inherit_from=[], body=body,
            access_grant_id=str(grant.id),
            created_by=approved_by, submitted_by=requested_by, approved_by=approved_by,
        )
        db.add(row)
        db.flush()
        self.policies._rebuild_index(db, row)
        self.policies._log_timeline(db, KIND_POLICY, row.id,
                                    f"Agreement recorded from approved Access Grant {grant.id}"
                                    + (" — " + "; ".join(dict.fromkeys(notes)) if notes else ""), approved_by)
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
        self._discard_open_provisioning(db, retired, user)
        db.flush()
        return retired

    def _discard_open_provisioning(self, db: Session, ended: List[AccessPolicyDb], user: Optional[str]) -> None:
        """Provisioning releases of ended Agreements must never ship (or be confirmed) afterwards."""
        from src.controller.access_policy_releases_manager import (
            R_APPROVED,
            R_DELIVERED,
            R_DISCARDED,
            R_FAILED,
            PolicyReleaseManager,
        )

        ids = {a.id for a in ended}
        if not ids:
            return
        rm = PolicyReleaseManager(self.policies)
        for rel in (db.query(AccessPolicyReleaseDb)
                    .filter(AccessPolicyReleaseDb.release_kind == KIND_AGREEMENT_RELEASE,
                            AccessPolicyReleaseDb.status.in_((R_APPROVED, R_FAILED, R_DELIVERED))).all()):
            if not (rel.changes or {}).get("add") or not ids & {s.get("id") for s in rel.source_policies or []}:
                continue
            was = rel.status
            rel.status = R_DISCARDED
            rm._log_timeline(db, rel, "Discarded: its Agreement ended"
                             + (" — if the runbook was already applied, revoke those grants by hand"
                                if was == R_DELIVERED else ""), user)

    # ------------------------------------------------------------ delivery

    def prepare_releases(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *,
                         revoke: bool = False, resolve_object_kind: Any = None) -> List[AccessPolicyReleaseDb]:
        """Auto-approved releases with only these Agreements' changes — one per target their assets fall in.

        Uses the regular compile-vs-ledger diff and keeps the entries whose provenance includes one
        of the Agreements: grants to add (or expiry updates, e.g. a renewal) when provisioning; grants
        to revoke / stop tracking when revoking. Revocations also go through deprecated targets:
        they still track (and must revoke) what they granted.
        """
        from src.controller.access_policy_releases_manager import PolicyReleaseManager

        uids = {a.uid for a in agreements}
        if not uids:
            return []
        rm = PolicyReleaseManager(self.policies)
        refs = list(dict.fromkeys(
            t for a in agreements for r in (a.body or {}).get("permission") or []
            for t in [r.get("target")] if isinstance(t, str) and odrl.securable_prefix(t)))
        targets: Dict[str, Any] = {}
        uncovered = []
        for ref in refs:
            adapter = pt.adapter_for_ref(ref)
            target = rm.target_for(db, adapter.system, adapter.native_name(ref).lower(),
                                   include_deprecated=revoke) if adapter else None
            if target is None:
                uncovered.append(ref)
            else:
                targets.setdefault(target.key, target)
        if uncovered:
            logger.warning("No target covers %s — not delivered", ", ".join(uncovered))
        rows = []
        for target in targets.values():
            row = self._prepare_for(db, rm, target, agreements, uids, user, revoke, resolve_object_kind)
            if row is not None:
                rows.append(row)
        return rows

    def prepare_release(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *,
                        revoke: bool = False, resolve_object_kind: Any = None) -> Optional[AccessPolicyReleaseDb]:
        """The first of :meth:`prepare_releases` (single-target callers / tests)."""
        rows = self.prepare_releases(db, agreements, user, revoke=revoke, resolve_object_kind=resolve_object_kind)
        return rows[0] if rows else None

    def _prepare_for(self, db: Session, rm: Any, target: Any, agreements: List[AccessPolicyDb], uids: set,
                     user: Optional[str], revoke: bool,
                     resolve_object_kind: Any = None) -> Optional[AccessPolicyReleaseDb]:
        from src.controller.access_policy_releases_manager import R_APPROVED

        # The object-kind resolver reads Unity Catalog: only for UC names.
        compiled = rm.compile(db, target.key, include_deprecated=revoke,
                              resolve_object_kind=resolve_object_kind if target.adapter.system == uc.TARGET_UC else None)
        changes = compiled["changes"]
        # What the ledger says each tracked grant came from (the compile only knows the new sources).
        tracked = {tuple(g.key): g.sources or [] for g in (uc.UCGrant.from_dict(r) for r in rm.ledger(db, target.key))}

        def mine(cat: str, *, ledger_side: bool = False) -> List[uc.UCGrant]:
            def ours(g: uc.UCGrant) -> bool:
                sources = list(g.sources or []) + (list(tracked.get(tuple(g.key)) or []) if ledger_side else [])
                return any(s.get("policy_uid") in uids for s in sources)
            return [g for g in (uc.UCGrant.from_dict(d) for d in changes.get(cat) or []) if ours(g)]

        if revoke:
            # Removed grants no longer carry the (retired) Agreement in the compile: match on the ledger's
            # provenance. A grant another source still wants shows up as an update (its expiry shrinks to
            # that source's) — ship it too, or the ended Agreement's expiry would live on in the ledger.
            scoped = uc.GrantDiff(remove=mine("remove", ledger_side=True), untrack=mine("untrack", ledger_side=True),
                                  update=mine("update", ledger_side=True))
        else:
            adds = mine("add")
            # A grant may rely on a restriction (a mask / row filter) another policy's release would
            # create: ship the pending ABAC policies on its securables with it, never the grant alone.
            names = {g.securable_name.lower() for g in adds}
            restrictions = [g for g in (uc.UCGrant.from_dict(d) for d in changes.get("add") or [])
                            if g.securable_type == uc.ABAC_POLICY and g not in adds and any(
                                inside(n, on := uc.abac_ref(g)["on_securable_fullname"].lower()) or inside(on, n) for n in names)]
            scoped = uc.GrantDiff(add=restrictions + adds, update=mine("update"))
        if scoped.empty:
            return None
        out = scoped.to_dict()
        out["sql"] = target.adapter.render_sql(scoped, target)
        names = ", ".join(a.name for a in agreements)
        row = rm._insert(db, AccessPolicyReleaseDb(
            target=target.key, release_kind=KIND_AGREEMENT_RELEASE, status=R_APPROVED,
            notes=f"{'Revocation of' if revoke else 'Provisioning'} {names}",
            plan={"compiled_at": compiled["plan"]["compiled_at"]},
            changes=out, issues=[], ledger_fingerprint=compiled["ledger_fingerprint"],
            source_policies=[{"id": a.id, "uid": a.uid, "name": a.name, "version": a.version} for a in agreements],
            created_by=user, submitted_by=agreements[0].submitted_by, approved_by=agreements[0].approved_by,
        ))
        rm._log_timeline(db, row, f"Release #{row.sequence} created for {names}", user)
        return row

    def deliver(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str], delivery_service: Any, *,
                revoke: bool = False) -> Optional[AccessPolicyReleaseDb]:
        """Prepare and deliver in one transaction (tests / callers that own the commit); returns the first release."""
        from src.controller.access_policy_releases_manager import (
            PolicyReleaseManager,
            kind_resolver_for,
        )

        rm = PolicyReleaseManager(self.policies)
        delivered = [rm.deliver(db, row.id, user, delivery_service)
                     for row in self.prepare_releases(db, agreements, user, revoke=revoke,
                                                      resolve_object_kind=kind_resolver_for(delivery_service))]
        return delivered[0] if delivered else None


# ---------------------------------------------------------------- duties

# Duties only the Agreement's assignee can fulfil (a consumer's own acceptance).
ASSIGNEE_DUTIES = {"ontos:acknowledgeTerms"}


def _assignee_emails(agreement: AccessPolicyDb, *, as_stored: bool = False) -> List[str]:
    """The Agreement's user assignees — lower-cased for comparison, or as stored (for delivery)."""
    out = []
    for r in (agreement.body or {}).get("permission") or []:
        a = r.get("assignee")
        if isinstance(a, str) and a.lower().startswith(("user:", "mailto:")):
            email = a.split(":", 1)[1]
            email = email if as_stored else email.lower()
            if email not in out:
                out.append(email)
    return out


def _duty_label(action: str) -> str:
    spec = odrl.ACTIONS.get(action)
    return spec.label if spec else action


def fulfilled_party(record: Dict[str, Any]) -> Optional[str]:
    """Whose fulfilment a record is: an assignee duty (accepting the terms) is personal — its party, or,
    for records written before parties were kept, whoever fulfilled it. Admin duties: None (the deal's)."""
    if record.get("action") not in ASSIGNEE_DUTIES:
        return None
    return (record.get("party") or record.get("fulfilled_by") or "").lower() or None


def _duty_permissions(db: Optional[Session], agreement: AccessPolicyDb) -> List[Dict[str, Any]]:
    """The permissions whose duties gate access: inheritance resolved, as the compiler sees them."""
    if db is not None:
        try:
            doc, _ = AccessPoliciesManager()._policy_doc(db, agreement)
            return list(doc.get("permission") or [])
        except Exception:  # pragma: no cover - fall back to the stored body
            logger.warning("Could not resolve the inheritance of Agreement %s", agreement.id, exc_info=True)
    return list((agreement.body or {}).get("permission") or [])


def duty_status(agreement: AccessPolicyDb, viewer: Optional[str], is_admin: bool,
                db: Optional[Session] = None) -> List[Dict[str, Any]]:
    """Every duty action on the Agreement's permissions, whether it's fulfilled, and if ``viewer`` may fulfil it.

    An assignee duty is fulfilled per party: with several assignees, one's acceptance doesn't count
    for the others (``viewer``'s own record when they are an assignee, else anyone's).
    """
    me = (viewer or "").lower()
    is_assignee = bool(me) and me in _assignee_emails(agreement)
    records = list(agreement.fulfilled_duties or [])
    actions: List[str] = []
    for r in _duty_permissions(db, agreement):
        for d in r.get("duty") or []:
            if d.get("action") and d["action"] not in actions:
                actions.append(d["action"])
    out = []
    for a in actions:
        mine = [x for x in records if x.get("action") == a and (not is_assignee or a not in ASSIGNEE_DUTIES
                                                                  or fulfilled_party(x) == me)]
        rec = mine[0] if mine else None
        # Separation of duties: an admin can't fulfil the admin-only duties of their own Agreement.
        can = rec is None and agreement.status == STATUS_ACTIVE and (
            is_assignee if a in ASSIGNEE_DUTIES else (is_admin and not is_assignee))
        out.append({"action": a, "label": _duty_label(a), "fulfilled": rec is not None, "fulfilled_by": (rec or {}).get("fulfilled_by"),
                    "fulfilled_at": (rec or {}).get("fulfilled_at"), "note": (rec or {}).get("note"),
                    "can_fulfill": can, "fulfilled_by_assignee_only": a in ASSIGNEE_DUTIES})
    return out


def fulfill_duty(db: Session, agreement: AccessPolicyDb, action: str, user: Optional[str], is_admin: bool,
                 note: Optional[str] = None) -> AccessPolicyDb:
    """Record a fulfilled duty: terms are accepted by the grantee themself; other duties by an admin."""
    from datetime import datetime, timezone

    from src.controller.access_policies_manager import AccessPolicyError

    if agreement.policy_type != "Agreement":
        raise AccessPolicyError("Duties are fulfilled on Agreements (a concrete party's deal)", 409, code="duty_not_agreement")
    action = odrl.term_key(action) or action
    if action not in odrl.ACTIONS and f"ontos:{action}" in odrl.ACTIONS:
        action = f"ontos:{action}"
    # Lock the row: concurrent fulfilments must not overwrite each other's JSON list.
    agreement = (db.query(AccessPolicyDb).filter(AccessPolicyDb.id == agreement.id)
                 .with_for_update().populate_existing().one())
    status = {d["action"]: d for d in duty_status(agreement, user, is_admin, db)}
    if action not in status:
        raise AccessPolicyError(f"'{action}' is not a duty of this Agreement", 404, code="not_a_duty", params={"action": action})
    if status[action]["fulfilled"]:
        raise AccessPolicyError(f"'{action}' is already fulfilled", 409, code="duty_fulfilled", params={"action": action})
    if not status[action]["can_fulfill"]:
        who = ("the Agreement's assignee" if action in ASSIGNEE_DUTIES
               else "an Access Policies admin other than the Agreement's assignee")
        raise AccessPolicyError(f"Only {who} can fulfil '{action}'", 403,
                                code="duty_assignee_only" if action in ASSIGNEE_DUTIES else "duty_admin_only",
                                params={"action": action})
    agreement.fulfilled_duties = list(agreement.fulfilled_duties or []) + [{
        "action": action, "fulfilled_by": user, "note": note,
        # Accepting the terms is personal: recorded for this party only.
        **({"party": (user or "").lower()} if action in ASSIGNEE_DUTIES else {}),
        "fulfilled_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }]
    db.flush()
    AgreementService().policies._log_timeline(db, KIND_POLICY, agreement.id,
                                              f"Duty fulfilled: {action}" + (f" — {note}" if note else ""), user)
    return agreement


def _notify_open_duties(db: Session, agreement: AccessPolicyDb) -> None:
    """Tell the grantee which terms to accept before the access becomes live. Best-effort."""
    try:
        open_assignee = [d["action"] for d in duty_status(agreement, None, False, db)
                         if not d["fulfilled"] and d["fulfilled_by_assignee_only"]]
        if not open_assignee:
            return
        import uuid

        from src.common.timestamps import utc_now
        from src.models.notifications import Notification, NotificationType
        from src.repositories.notification_repository import notification_repo
        # As stored: the bell matches the recipient against the login email exactly.
        for email in _assignee_emails(agreement, as_stored=True):
            with db.begin_nested():
                notification_repo.create(db, obj_in=Notification(
                    id=str(uuid.uuid4()), type=NotificationType.ACTION_REQUIRED,
                    title="Accept the terms of use to activate your access",
                    description=f"{agreement.name}: your access is granted once you accept the product's terms.",
                    link=f"/access-terms/{agreement.id}", recipient=email,
                    created_at=utc_now(), read=False, can_delete=True,
                ))
    except Exception as e:  # pragma: no cover - notification is best-effort
        logger.warning("Could not notify about open duties on %s: %s", agreement.name, e)


# ---------------------------------------------------------------- Access Grants hooks

def _delivery_service() -> Any:
    try:
        from src.controller.delivery_service import get_delivery_service
        return get_delivery_service()
    except RuntimeError:
        return None


def on_grant_approved(db: Session, grant: Any, requested_by: Optional[str], approved_by: Optional[str]) -> Optional[AccessPolicyDb]:
    """Called inside the approval transaction. Never raises."""
    try:
        with db.begin_nested():
            agreement = AgreementService().create_for_grant(db, grant, requested_by=requested_by,
                                                            approved_by=approved_by)
    except Exception as e:
        logger.error("Could not record Agreement for Access Grant %s: %s", getattr(grant, 'id', '?'), e, exc_info=True)
        return None
    _notify_open_duties(db, agreement)  # never raises
    return agreement


def on_grant_ended(db: Session, grant_id: Any, user: Optional[str], reason: str) -> List[AccessPolicyDb]:
    """Called inside the revoke / expiry transaction. Never raises."""
    try:
        with db.begin_nested():
            return AgreementService().retire_for_grant(db, grant_id, user, reason)
    except Exception as e:
        logger.error("Could not retire Agreement for Access Grant %s: %s", grant_id, e, exc_info=True)
        return []


_QUEUE = "access_agreements_to_deliver"
_LISTENING = "access_agreements_listening"


def hold_self_approved(db: Session, agreement: Optional[AccessPolicyDb], requester: Optional[str],
                       approver: Optional[str]) -> bool:
    """An admin approved their own request (an override): the Agreement is recorded, but it reaches the
    platform only through a policy release someone else reviews. True when held."""
    if agreement is None or not requester or (requester or "").lower() != (approver or "").lower():
        return False
    AgreementService().policies._log_timeline(
        db, KIND_POLICY, agreement.id, "Self-approved Access Grant — not delivered automatically; it ships with "
        "the next reviewed policy release", approver)
    return True


def queue_delivery(db: Session, agreements: List[Optional[AccessPolicyDb]], user: Optional[str], *,
                   revoke: bool) -> None:
    """Deliver ``agreements`` once the caller's transaction commits (``auto_deliver``).

    Access requests are decided on several paths (the handle route, an approval workflow's step,
    the workflow reconciliation, revoke and expiry), and each commits in its own place. The
    queue lives on the session: delivered in a fresh session after a commit, dropped when the
    outer transaction rolls back.
    """
    ids = [a.id for a in agreements if a is not None]
    if not ids:
        return
    db.info.setdefault(_QUEUE, []).append((ids, user, revoke))
    if not db.info.get(_LISTENING):
        db.info[_LISTENING] = True
        event.listen(db, "after_commit", _deliver_queued)
        event.listen(db, "after_soft_rollback", _drop_queued)


def _drop_queued(session: Session, previous_transaction: Any) -> None:
    if not previous_transaction.nested:
        session.info.pop(_QUEUE, None)


def _deliver_queued(session: Session) -> None:
    queued = session.info.pop(_QUEUE, None)
    if not queued:
        return
    # The committed session can't emit SQL inside this event: a fresh one on the same engine.
    with sessionmaker(bind=session.get_bind())() as fresh:
        for ids, user, revoke in queued:
            rows = fresh.query(AccessPolicyDb).filter(AccessPolicyDb.id.in_(ids)).all()
            auto_deliver(fresh, rows, user, revoke=revoke)


def auto_deliver(db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *, revoke: bool) -> None:
    """After the grant transaction committed: ship one agreement-scoped release if enabled. Never raises.

    The release row is committed *before* anything reaches the platform: if delivery then fails
    halfway, the release is kept as ``failed`` (re-deliverable; GRANT / REVOKE are idempotent)
    instead of being rolled back while some grants may already be live.
    """
    settings = get_settings()
    enabled = settings.ACCESS_AGREEMENTS_AUTO_REVOKE if revoke else settings.ACCESS_AGREEMENTS_AUTO_DELIVER
    if not agreements or not enabled:
        return
    from src.controller.access_policy_releases_manager import kind_resolver_for

    service = _delivery_service()
    if service is None or not service.get_active_modes():
        what = "revocation" if revoke else "provisioning"
        for a in agreements:
            AgreementService().policies._log_timeline(
                db, KIND_POLICY, a.id, f"No Delivery Mode is enabled — the {what} needs a policy release", user)
        db.commit()
        logger.warning("Agreement %s not delivered: no Delivery Mode available — a policy release is needed", what)
        return
    try:
        release_ids = [r.id for r in AgreementService().prepare_releases(
            db, agreements, user, revoke=revoke, resolve_object_kind=kind_resolver_for(service))]
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("Could not prepare the agreement release: %s", e, exc_info=True)
        return
    for release_id in release_ids:
        _deliver_one(db, release_id, user, service)


def _deliver_one(db: Session, release_id: str, user: Optional[str], service: Any) -> None:
    from src.controller.access_policy_releases_manager import R_FAILED, PolicyReleaseManager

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


def open_duties(agreement: AccessPolicyDb, db: Optional[Session] = None) -> List[str]:
    return [d["action"] for d in duty_status(agreement, None, False, db) if not d["fulfilled"]]
