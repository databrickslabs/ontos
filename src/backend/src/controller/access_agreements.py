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
from typing import Any, Dict, List, Optional, Set

from sqlalchemy.orm import Session

from src.common import odrl
from src.common import policy_targets as pt
from src.common import uc_policy_adapter as uc
from src.common.config import get_settings
from src.common.logging import get_logger
from src.controller.access_policies_manager import (
    KIND_ASSET_COLLECTION,
    KIND_POLICY,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    AccessPoliciesManager,
    AccessPolicyError,
)
from src.controller.access_policy_releases_manager import mark_in_flight, unmark_in_flight
from src.db_models.access_grants import AccessGrantStatus
from src.db_models.access_grants import AccessGrantDb
from src.db_models.access_policies import AccessPolicyDb, AccessPolicyReleaseDb
from src.db_models.data_products import DataProductDb
from src.repositories.access_grants_repository import access_grant_repo

logger = get_logger(__name__)

KIND_AGREEMENT_RELEASE = "agreement"
PURPOSE_PROVISION, PURPOSE_REVOKE = "provisioning", "revocation"


def is_provisioning(release: Any) -> bool:
    """An agreement release that grants access (not one that ends it). Rows from before the purpose was stored:
    any grant to add makes it provisioning."""
    if getattr(release, "release_kind", None) != KIND_AGREEMENT_RELEASE:
        return False
    purpose = (release.plan or {}).get("purpose")
    return purpose == PURPOSE_PROVISION if purpose else bool((release.changes or {}).get("add"))


def release_agreements(db: Session, release: Any) -> List[AccessPolicyDb]:
    ids = [s.get("id") for s in release.source_policies or [] if isinstance(s, dict) and s.get("id")]
    return db.query(AccessPolicyDb).filter(AccessPolicyDb.id.in_(ids)).all() if ids else []


def discard_provisioning(db: Session, agreements: List[AccessPolicyDb], user: Optional[str]) -> List[Any]:
    """The Agreements ended: their provisioning releases that never went out (approved, failed) are discarded, so
    nothing grants access for an ended deal (#1193 review). One awaiting confirmation (delivered) stays: if it was
    applied, confirming it records the grants and queues their revocation (see ``after_confirm``)."""
    from src.controller.access_policy_releases_manager import (
        R_APPROVED,
        R_DELIVERED,
        R_DISCARDED,
        R_FAILED,
        PolicyReleaseManager,
    )

    ids = {a.id for a in agreements}
    if not ids:
        return []
    rm = PolicyReleaseManager()
    out = []
    for rel in (db.query(AccessPolicyReleaseDb)
                .filter(AccessPolicyReleaseDb.release_kind == KIND_AGREEMENT_RELEASE,
                        AccessPolicyReleaseDb.status.in_((R_APPROVED, R_FAILED, R_DELIVERED))).all()):
        ended = [a for a in release_agreements(db, rel) if a.id in ids]
        if not (is_provisioning(rel) and ended):
            continue
        if rel.status == R_DELIVERED:
            # Awaiting confirmation: the runbook may already have applied it. It stays open; confirming it records
            # and revokes those grants (confirm_applied), otherwise an admin discards it.
            rm._log_timeline(db, rel, "The Agreement ended while this delivery awaits confirmation. If the runbook "
                                      "was applied, confirming it records and revokes those grants; otherwise discard it", user)
            continue
        # A failed delivery may have reached the platform part-way. Ontos doesn't revoke what it doesn't track
        # (a grant might have existed before), so the cleanup is left to an admin, on the record (#1193).
        untracked = _untracked_grants(db, rm, rel) if rel.status == R_FAILED else []
        rel.status = R_DISCARDED
        rm._log_timeline(db, rel, "Discarded: the Agreement ended before it was delivered", user)
        if untracked:
            _flag_cleanup(db, rel, ended, untracked, user)
        out.append(rel)
    db.flush()
    return out


def _untracked_grants(db: Session, rm: Any, rel: AccessPolicyReleaseDb) -> List[uc.UCGrant]:
    """The release's grants Ontos doesn't track (not in the Grant Ledger) and didn't find on the platform before
    delivering: what a failed delivery may have left behind."""
    adds, _, _ = rm._remaining(db, rel)
    preexisting = {p for r in rel.delivery_results or [] for p in r.get("preexisting") or []}
    return [g for g in adds if "|".join(g.key) not in preexisting]


def _grant_line(g: uc.UCGrant) -> str:
    if g.securable_type == uc.ABAC_POLICY:
        return f"ABAC policy {g.securable_name} ({g.privilege}) for {g.principal}"
    return f"{g.privilege} on {g.securable_type} {g.securable_name} to {g.principal}"


def _flag_cleanup(db: Session, rel: AccessPolicyReleaseDb, agreements: List[AccessPolicyDb],
                  grants: List[uc.UCGrant], user: Optional[str]) -> None:
    """Put the grants a failed provisioning may have applied on each ended Agreement's timeline, and tell the
    admins: they check the platform and revoke what's there (#1193 decision: no automatic revoke)."""
    import uuid
    from datetime import datetime, timezone

    from src.models.notifications import Notification, NotificationType
    from src.repositories.notification_repository import notification_repo

    lines = sorted({_grant_line(g) for g in grants})
    detail = "; ".join(lines)
    policies = AccessPoliciesManager(attribute_sources=[])
    for a in agreements:
        policies._log_timeline(
            db, KIND_POLICY, a.id,
            f"Cleanup needed: release #{rel.sequence} ({rel.target}) failed part-way and was discarded when the "
            f"Agreement ended. These grants may have been applied and are not tracked by Ontos, so they were not "
            f"revoked — check {rel.target} and revoke any that are there: {detail}", user)
        try:
            with db.begin_nested():
                notification_repo.create(db, obj_in=Notification(
                    id=str(uuid.uuid4()), type=NotificationType.ACTION_REQUIRED,
                    title=f"Access cleanup needed: {a.name}",
                    description=(f"A failed delivery for this ended Agreement may have left {len(lines)} grant(s) on "
                                 f"{rel.target}. Ontos didn't revoke them; see the Agreement's timeline for the list."),
                    link=f"/access-policies/policies/{a.id}", recipient="Admin",
                    created_at=datetime.now(timezone.utc).replace(tzinfo=None), read=False, can_delete=True,
                ))
        except Exception as e:  # pragma: no cover - notification is best-effort
            logger.warning("Could not notify about the cleanup for %s: %s", a.name, e)

# Body key recording an admin's override of self-approval (explicit, so it never depends on string matching).
SELF_APPROVED_KEY = "selfApproved"
# Target the grant flow records when the entity has no UC securable: it grants nothing by design.
FALLBACK_TARGET_PREFIX = "urn:ontos:"

# Access Grant permission level → profile actions. Levels are cumulative: write implies read.
PERMISSION_ACTIONS = {"READ": ("read",), "WRITE": ("read", "modify"), "MANAGE": ("read", "modify", "ontos:manage")}
_INACTIVE_PORT_STATUSES = {"deprecated", "retired", "inactive"}
# Only a live port is a grant target (#1193 decision, fail closed): a draft or proposed port, or one without a
# status, gets no grants until it's published (see resource_product_agreements).
GRANTABLE_PORT_STATUSES = {"active", "published"}


def port_is_grantable(port: Any) -> bool:
    return (getattr(port, "status", None) or "").strip().lower() in GRANTABLE_PORT_STATUSES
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
            if not port_is_grantable(port):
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


def products_with_assets_in(db: Session, refs: List[str]) -> List[str]:
    """Data Products with a UC output port inside one of ``refs`` (a direct grant on a catalog, schema or table
    of a product): their terms bind that grant too (#1194 review). Draft and proposed ports count here: binding
    more terms is the safe side, unlike granting."""
    from src.db_models.data_products import OutputPortDb

    uc_refs = [r for r in refs if odrl.securable_prefix(r)]
    if not uc_refs:
        return []
    out: List[str] = []
    for port in db.query(OutputPortDb).all():
        if (port.status or "").lower() in _INACTIVE_PORT_STATUSES:
            continue
        if port.asset_type and port.asset_type.lower() not in _UC_OBJECT_TYPES:
            continue
        name = _uc_name(port.asset_identifier, 3)
        if name and port.product_id not in out and any(
                odrl._asset_ref_matches(r.lower(), (odrl.UC_PREFIX + name).lower()) for r in uc_refs):
            out.append(port.product_id)
    return out


_PORT_KINDS = {"volume": uc.KIND_VOLUME, "uc_volume": uc.KIND_VOLUME, "function": uc.KIND_FUNCTION,
               "uc_function": uc.KIND_FUNCTION, "model": uc.KIND_MODEL, "uc_model": uc.KIND_MODEL}


def object_kind_resolver(db: Session, delivery_service: Any = None) -> Any:
    """What a 3-part UC name is (table / volume / function / model) for an agreement release (#1193 review):
    the product's output port says it (``asset_type``); otherwise Unity Catalog, through the delivery service's
    workspace client when there is one. Unknown stays a table, as in every compile."""
    from src.controller.access_policy_releases_manager import uc_object_kind_resolver
    from src.db_models.data_products import OutputPortDb

    ports: Dict[str, str] = {}
    for ident, kind in db.query(OutputPortDb.asset_identifier, OutputPortDb.asset_type).all():
        name = _uc_name(ident, 3)
        if name and (kind or "").lower() in _PORT_KINDS:
            ports[name.lower()] = _PORT_KINDS[(kind or "").lower()]
    ws = getattr(getattr(delivery_service, "grant_manager", None), "workspace_client", None)
    live = uc_object_kind_resolver(ws) if ws is not None else None

    def resolve(name: str) -> Optional[str]:
        return ports.get(name.lower()) or (live(name) if live else None)
    return resolve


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
        # The product's terms (its active Offers) bind this consumer. An Agreement records the deal as
        # concluded, so the terms are snapshotted (ODRL inheritance resolved once, Offer-aware: the
        # Offers' prohibitions / obligations bound to the grantee, never their permissions) — a later
        # Offer change or retirement doesn't silently rewrite existing Agreements.
        if (grant.entity_type or "").lower() == "data_product":
            offers = self.policies.offers_for(db, grant.entity_type, grant.entity_id)
        else:
            # A grant on a product's table (schema, catalog) directly is bound by that product's terms.
            offers = list({o.id: o for pid in products_with_assets_in(db, targets)
                           for o in self.policies.offers_for(db, "data_product", pid)}.values())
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
                 "profile": [odrl.ONTOS_PROFILE], "inheritFrom": list(by_uid), **body}, by_uid.get,
                self.policies._collection_defs(db, KIND_ASSET_COLLECTION))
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
        body[SELF_APPROVED_KEY] = bool(self_approved)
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
        if requested_by and approved_by and requested_by.strip().lower() == approved_by.strip().lower():
            # Only an Ontos Admin gets past the Access Grants self-decision check (#1776 rule): on the record.
            self.policies._log_timeline(db, KIND_POLICY, row.id,
                                        "Separation of duties waived: the requester approved their own Access Grant "
                                        "(Ontos Admin, break-glass)", approved_by)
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
        # The retirement stands even if the cleanup fails (the grant is gone, so the deal ends): the cleanup runs in
        # its own savepoint, and a failure is logged and noted on the timeline (#1193 review).
        try:
            with db.begin_nested():
                discard_provisioning(db, retired, user)
        except Exception as e:
            logger.error("Could not discard the provisioning of the ended Agreements: %s", e, exc_info=True)
            for row in retired:
                self.policies._log_timeline(
                    db, KIND_POLICY, row.id, "Cleanup failed when the Agreement ended (details in the server log): its "
                    "unsent releases can't be delivered while it is retired — check its releases", user)
            db.flush()
        return retired

    def resource_product_agreements(self, db: Session, product_id: str, user: Optional[str]) -> List[AccessPolicyDb]:
        """A product's grantable ports changed (a draft port was published, a live port added): each active
        Agreement on the product gets the same permissions on the new targets, so the next release grants them
        (#1193 decision). The deal is the same, so fulfilled duties stay fulfilled: their records move to the
        extended terms. Ports that stop being live are left alone here. Returns the Agreements it extended."""
        from src.db_models.access_grants import AccessGrantDb

        targets = entity_targets(db, "data_product", product_id)
        if not targets:
            return []
        grant_ids = [str(g.id) for g in db.query(AccessGrantDb.id).filter(
            AccessGrantDb.entity_type == "data_product", AccessGrantDb.entity_id == str(product_id)).all()]
        if not grant_ids:
            return []
        placeholder = f"urn:ontos:data_product:{product_id}"
        out = []
        for row in (db.query(AccessPolicyDb).filter(AccessPolicyDb.policy_type == "Agreement",
                                                    AccessPolicyDb.access_grant_id.in_(grant_ids),
                                                    AccessPolicyDb.status == STATUS_ACTIVE).all()):
            perms = [p for p in (row.body or {}).get("permission") or [] if isinstance(p, dict)]
            have = [p.get("target") for p in perms]
            new = [t for t in targets if t not in have]
            if not perms or not new:
                continue
            # The grant's own permissions for one target (one per action, with its duties) are the template.
            first = next((t for t in have if t != placeholder), have[0])
            template = [p for p in perms if p.get("target") == first]
            old_hash = odrl.terms_hash(_terms(db, row))
            kept = [p for p in perms if p.get("target") != placeholder]  # the "no UC asset yet" stand-in goes
            row.body = {**(row.body or {}), "permission": kept + [{**p, "target": t} for t in new for p in template]}
            new_hash = odrl.terms_hash(_terms(db, row))
            row.fulfilled_duties = [{**d, "terms_hash": new_hash} if d.get("terms_hash") == old_hash else d
                                    for d in row.fulfilled_duties or []]
            row.updated_by = user
            self.policies._log_timeline(
                db, KIND_POLICY, row.id, "Agreement extended to the product's newly published output port(s): "
                + ", ".join(new) + " — the next release grants them", user)
            out.append(row)
        db.flush()
        return out

    # ------------------------------------------------------------ delivery

    def prepare_releases(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *,
                         revoke: bool = False, delivery_service: Any = None) -> List[AccessPolicyReleaseDb]:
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
        if revoke:
            # A revocation follows the ledger's provenance, not the Agreement's current targets: a retired or moved
            # Agreement still has grants on the targets they were delivered to.
            targets = {t.key: t for t in PolicyReleaseManager.targets(db, include_deprecated=True)}
        kinds = object_kind_resolver(db, delivery_service)
        rows = []
        for target in targets.values():
            row = self._prepare_for(db, rm, target, agreements, uids, user, revoke, kinds)
            if row is not None:
                rows.append(row)
        if revoke and not rows:
            # Nothing shipped, but an Agreement may name targets the compile can't resolve: say so on the record.
            self._note_unresolved(db, agreements, user)
        return rows

    def prepare_release(self, db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *,
                        revoke: bool = False, delivery_service: Any = None) -> Optional[AccessPolicyReleaseDb]:
        """The first of :meth:`prepare_releases` (single-target callers / tests)."""
        rows = self.prepare_releases(db, agreements, user, revoke=revoke, delivery_service=delivery_service)
        return rows[0] if rows else None

    def _prepare_for(self, db: Session, rm: Any, target: Any, agreements: List[AccessPolicyDb], uids: set,
                     user: Optional[str], revoke: bool, kinds: Any = None) -> Optional[AccessPolicyReleaseDb]:
        from src.controller.access_policy_releases_manager import R_APPROVED

        # A provision compiles only these Agreements' entitlements (after every prohibition): never another source's
        # wider or no expiry, never a grant that only an unreleased policy gives (#1193 review).
        compiled = rm.compile(db, target.key, include_deprecated=revoke, resolve_object_kind=kinds,
                              only_policies=None if revoke else uids)
        changes = compiled["changes"]
        if compiled["has_errors"] and not revoke:
            # A prohibition the compile can't enforce exactly is dropped from it, so a provision could ship a grant the
            # policies deny: nothing ships, and the reason is on record (#1193 review). A revocation always ships.
            codes = sorted({i["code"] for i in compiled["issues"] if i.get("severity") == "error"})
            for a in agreements:
                self.policies._log_timeline(
                    db, KIND_POLICY, a.id, f"Provisioning not shipped: the policies have compile errors "
                    f"({', '.join(codes)}) — the grant waits for a reviewed policy release", user)
            db.flush()
            return None
        if not revoke and not pt.adapter_enabled(target.adapter.system):
            # A switched-off target withholds its new grants, and the diff below would still store them with their SQL:
            # no release at all, with the reason on the record (#1247 review). Revocations still ship.
            reason = pt.disabled_reason(target.adapter.system) or f"{target.adapter.label} targets are off"
            for a in agreements:
                self.policies._log_timeline(db, KIND_POLICY, a.id, f"Provisioning not shipped: {reason}", user)
            db.flush()
            return None

        def mine(cat: str) -> List[uc.UCGrant]:
            return [g for g in (uc.UCGrant.from_dict(d) for d in changes.get(cat) or [])
                    if any(s.get("policy_uid") in uids for s in g.sources or [])]

        if revoke:
            # Removed grants no longer carry the (retired) Agreement in the compile: match on the ledger's provenance.
            # A grant another policy or Agreement still wants stays, but the ledger must stop crediting the ended
            # Agreement: its expiry and provenance move to what still wants it (#1193 review) — otherwise the
            # other side's expiry or revocation would never find it, and the ended Agreement's longer expiry lived on.
            removed = mine("remove") + mine("untrack")
            resourced = self._revocation_resource(db, rm, target.key, uids,
                                                  [uc.UCGrant.from_dict(d) for d in compiled["plan"].get("grants") or []],
                                                  removed)
            scoped = uc.GrantDiff(remove=mine("remove"), untrack=mine("untrack"), update=resourced)
        else:
            scoped = self._provision_diff(db, rm, compiled)
            # Pending restrictions (masks, row filters) of other policies on the securables this Agreement grants ship
            # with it — first, and a failed create withholds the grants — never after it (#1196 review). Creating a
            # restriction early is the safe direction; dropping one still needs a reviewed policy release. They come
            # from the full compile: the Agreement's own subset never carries another policy's restriction.
            granted = {g.securable_name.lower() for g in (uc.UCGrant.from_dict(d) for d in compiled["plan"]["grants"])
                       if g.securable_type != uc.ABAC_POLICY}
            have = {g.key for g in scoped.add}

            def restricts(g: uc.UCGrant) -> bool:
                on = str((g.spec or {}).get("on_securable_fullname") or "").lower()
                return g.securable_type == uc.ABAC_POLICY and bool(on) and any(
                    n == on or n.startswith(on + ".") or on.startswith(n + ".") for n in granted)
            full = rm.compile(db, target.key, resolve_object_kind=kinds)["changes"].get("add") or []
            pending = [g for g in (uc.UCGrant.from_dict(d) for d in full) if g.key not in have and restricts(g)]
            scoped = uc.GrantDiff(add=sorted(scoped.add + pending, key=lambda g: g.key), update=scoped.update)
        if scoped.empty or (not revoke and not any(g.securable_type != uc.ABAC_POLICY for g in scoped.add)
                            and not scoped.update):
            if not revoke and any(i.get("code") == "adds_withheld" for i in compiled.get("issues") or []):
                logger.warning("Agreement grant(s) for %s withheld (target switched off): %s", target.key,
                               ", ".join(a.name for a in agreements))
            return None
        out = scoped.to_dict()
        out["sql"] = target.adapter.render_sql(scoped, target)
        names = ", ".join(a.name for a in agreements)
        row = rm._insert(db, AccessPolicyReleaseDb(
            target=target.key, release_kind=KIND_AGREEMENT_RELEASE, status=R_APPROVED,
            notes=f"{'Revocation of' if revoke else 'Provisioning'} {names}",
            # The direction is explicit: a renewal (update-only) is a provision, not a revocation.
            plan={"compiled_at": compiled["plan"]["compiled_at"], "purpose": PURPOSE_REVOKE if revoke else PURPOSE_PROVISION},
            changes=out, issues=compiled["issues"], ledger_fingerprint=compiled["ledger_fingerprint"],
            source_policies=[{"id": a.id, "uid": a.uid, "name": a.name, "version": a.version} for a in agreements],
            created_by=user, submitted_by=agreements[0].submitted_by, approved_by=agreements[0].approved_by,
        ))
        rm._log_timeline(db, row, f"Release #{row.sequence} created for {names}", user)
        return row

    @staticmethod
    def _revocation_resource(db: Session, rm: Any, target_key: str, uids: Set[str], wanted: List[uc.UCGrant],
                             removed: List[uc.UCGrant]) -> List[uc.UCGrant]:
        """The updates a revocation ships: grants the ended Agreements were credited with that something else still
        wants, moved to its expiry and provenance — only when that is shorter (fail closed: an extension waits for
        the next reviewed policy release).

        Keyed as the ledger keys it, on both sides: a Snowflake membership carries the NAME it was rendered to, so the
        raw key missed legacy rows and the longer expiry stayed (#1247 review).
        """
        from src.controller.access_policy_releases_manager import _ledger_grant, _settled

        resolved = rm.resolve(db, target_key, include_deprecated=True)
        ledger = {_settled(resolved, _ledger_grant(r)).key: r for r in rm.active_ledger(db, target_key)}
        gone = {_settled(resolved, g).key for g in removed}
        out = []
        for g in wanted:
            key = _settled(resolved, g).key
            r = ledger.get(key)
            if key in gone or r is None:
                continue
            if not any(isinstance(x, dict) and x.get("policy_uid") in uids for x in r.sources or []):
                continue  # not credited to the ended Agreements
            if any(x.get("policy_uid") in uids for x in g.sources or []):
                continue  # still wanted by the ended Agreements themselves: nothing moves
            if _is_shortening(g.expires_at, r.expires_at):
                out.append(g)
        return out

    @staticmethod
    def _provision_diff(db: Session, rm: Any, compiled: Dict[str, Any]) -> uc.GrantDiff:
        """What an Agreement provision may ship, given the compile of the Agreement's own entitlements.

        A new grant is added with the Agreement's own expiry. A grant the ledger already holds is only ever
        extended, never shortened (mirrors the revocation's shrink-only rule, inverted): a reviewed source's longer
        or no expiry stays. An extension keeps the ledger's reviewed sources and adds this Agreement.
        """
        from src.controller.access_policy_releases_manager import _ledger_grant, _settled

        # Keyed as the ledger keys it: a Snowflake membership carries the NAME it was rendered to (#1247 review).
        resolved = rm.resolve(db, compiled["target"], include_deprecated=True)
        held = {_settled(resolved, _ledger_grant(r)).key: r for r in rm.active_ledger(db, compiled["target"])}
        out = uc.GrantDiff()
        for g in (uc.UCGrant.from_dict(d) for d in compiled["plan"]["grants"]):
            row = held.get(_settled(resolved, g).key)
            if row is None:
                out.add.append(g)
            elif row.expires_at != g.expires_at and not _is_shortening(g.expires_at, row.expires_at):
                known = list(row.sources or [])
                g.sources = known + [s for s in g.sources if s not in known]
                out.update.append(g)
        return out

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
        """Prepare and deliver in one transaction (tests / callers that own the commit); returns the first release."""
        from src.controller.access_policy_releases_manager import PolicyReleaseManager

        rm = PolicyReleaseManager(self.policies)
        delivered = [rm.deliver(db, row.id, user, delivery_service)
                     for row in self.prepare_releases(db, agreements, user, revoke=revoke,
                                                      delivery_service=delivery_service)]
        return delivered[0] if delivered else None


# ---------------------------------------------------------------- duties

# Duties only the Agreement's assignee can fulfil (a consumer's own acceptance).
ASSIGNEE_DUTIES = odrl.ASSIGNEE_DUTIES


def _assignee_only(action: str) -> bool:
    return (odrl.term_key(action) or action) in ASSIGNEE_DUTIES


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


def _grant_of(db: Session, agreement: AccessPolicyDb) -> Optional[AccessGrantDb]:
    """The Access Grant the Agreement is for; None when it has no grant, its reference isn't a UUID, or none exists."""
    if not agreement.access_grant_id:
        return None
    try:
        grant_id = uuid.UUID(str(agreement.access_grant_id))
    except ValueError:
        return None
    return access_grant_repo.get_by_id(db, grant_id)


def _grant_is_live(db: Session, agreement: AccessPolicyDb) -> bool:
    """False only when the Agreement's grant has ended; an Agreement without a grant has nothing to end."""
    grant = _grant_of(db, agreement)
    return grant is None or grant.is_active


def _duty_label(action: str) -> str:
    spec = odrl.ACTIONS.get(action)
    return spec.label if spec else action


def _terms(db: Session, agreement: AccessPolicyDb) -> Dict[str, Any]:
    """The Agreement's terms as compiled: inheritance resolved (inherited duties count too)."""
    doc, _ = AccessPoliciesManager(attribute_sources=[])._terms_doc(db, agreement)
    return doc


def _party_label(assignee: Any) -> str:
    return assignee if isinstance(assignee, str) and assignee else "?"


def duty_status(db: Session, agreement: AccessPolicyDb, viewer: Optional[str], is_admin: bool,
                doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every duty action on the Agreement's permissions (inherited ones included), whether it's fulfilled,
    and if ``viewer`` may fulfil it.

    Party-keyed duties (the consumer's acceptance) are tracked per party: ``parties`` lists each assignee
    that has to fulfil it, and ``fulfilled`` is the viewer's own state when the viewer is one of them,
    otherwise whether every party has. A group or other non-user assignee can never fulfil one, so it
    stays open. Only fulfilments recorded against the current terms count (#1195)."""
    records = odrl.valid_fulfilments(agreement.fulfilled_duties, odrl.terms_hash(doc))
    perms = [r for r in doc.get("permission") or [] if isinstance(r, dict)]
    actions: List[str] = []
    for r in perms:
        for d in r.get("duty") or []:
            if isinstance(d, dict) and d.get("action") and d["action"] not in actions:
                actions.append(d["action"])
    me = (viewer or "").strip().lower()
    my_party = f"user:{me}" if me else ""
    is_assignee = bool(me) and (my_party in odrl.user_assignees(doc) or me in _assignee_emails(agreement))
    # Once the grant has ended (expired or revoked, even before the expiry job runs) its duties are closed.
    active = agreement.status == STATUS_ACTIVE and _grant_is_live(db, agreement)
    out = []
    for a in actions:
        mine = [r for r in perms if any(isinstance(d, dict) and d.get("action") == a for d in r.get("duty") or [])]
        recs = [rec for rec in records if (odrl.term_key(rec["action"]) or rec["action"]) == a]
        parties: List[Dict[str, Any]] = []
        if _assignee_only(a):
            by_party = {}
            for rec in recs:
                by_party.setdefault(odrl.fulfilment_party(rec), rec)
            # A legacy admin fulfilment counts for the permissions a user doesn't hold (see odrl.LEGACY_ADMIN_DUTIES).
            legacy = next((rec for rec in recs if not odrl.fulfilment_party(rec)), None) if a in odrl.LEGACY_ADMIN_DUTIES else None
            seen: List[str] = []
            for r in mine:
                party = odrl.duty_party(r.get("assignee"))
                key = party or _party_label(r.get("assignee"))
                if key in seen:
                    continue
                seen.append(key)
                rec = by_party.get(party) if party else legacy
                parties.append({"party": key, "fulfilled": rec is not None, "can_be_fulfilled": party is not None,
                                "fulfilled_by": (rec or {}).get("fulfilled_by"),
                                "fulfilled_at": (rec or {}).get("fulfilled_at")})
            own = next((p for p in parties if p["party"] == my_party), None)
            if own is not None:
                rec = by_party.get(my_party)
                fulfilled = rec is not None
            else:
                fulfilled = bool(parties) and all(p["fulfilled"] for p in parties)
                rec = recs[0] if fulfilled and len(parties) == 1 else None
            can = active and own is not None and not own["fulfilled"]
        else:
            rec = recs[0] if recs else None
            fulfilled = rec is not None
            # Separation of duties: an admin can't fulfil the admin-only duties of their own Agreement.
            can = not fulfilled and active and is_admin and not is_assignee
        out.append({"action": a, "label": _duty_label(a), "fulfilled": fulfilled,
                    "fulfilled_by": (rec or {}).get("fulfilled_by"),
                    "fulfilled_at": (rec or {}).get("fulfilled_at"), "note": (rec or {}).get("note"),
                    "can_fulfill": can, "fulfilled_by_assignee_only": _assignee_only(a), "parties": parties})
    return out


def agreement_access_summary(db: Session, agreement: AccessPolicyDb) -> Optional[Dict[str, Any]]:
    """The Access Grant an Agreement is for, as its party's terms page shows it (#1778): the product name, the
    access level, the end date and the state (active, expired or revoked). None when the Agreement has no grant
    or its reference isn't one."""
    grant = _grant_of(db, agreement)
    if grant is None:
        return None
    if grant.is_active:
        state = AccessGrantStatus.ACTIVE.value
    else:
        state = AccessGrantStatus.REVOKED.value if grant.status == AccessGrantStatus.REVOKED.value else AccessGrantStatus.EXPIRED.value
    return {"entity_name": _product_name(db, grant), "entity_type": grant.entity_type,
            "permission_level": grant.permission_level, "status": state, "expires_at": grant.expires_utc.isoformat()}


def _product_name(db: Session, grant: AccessGrantDb) -> str:
    """The product's name as the request named it; never the requester's (agreement) name or a raw id."""
    if grant.entity_name:
        return grant.entity_name
    product = db.get(DataProductDb, grant.entity_id) if grant.entity_type == "data_product" else None
    return product.name if product is not None else "Data product"


def unlocked_permissions(db: Session, agreement: AccessPolicyDb) -> int:
    """How many of the Agreement's permissions have every duty fulfilled — for their own party (the
    compiler's and the evaluator's rule)."""
    doc, _ = AccessPoliciesManager(attribute_sources=[])._policy_doc(db, agreement)
    n = 0
    for r in doc.get("permission") or []:
        duties = {d.get("action") for d in r.get("duty") or [] if isinstance(d, dict) and d.get("action")}
        if duties and duties <= odrl._duties_done_for(r, doc):
            n += 1
    return n


def fulfill_duty(db: Session, agreement: AccessPolicyDb, action: str, user: Optional[str], is_admin: bool,
                 note: Optional[str] = None) -> AccessPolicyDb:
    """Record a fulfilled duty: terms are accepted by the grantee themself; other duties by an admin.

    The record carries the digest of the terms it was made against: an edit to the rules or duties
    (here or in an inherited policy) voids it, and the party has to fulfil it again (#1195)."""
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
    doc = _terms(db, agreement)
    status = {d["action"]: d for d in duty_status(db, agreement, user, is_admin, doc)}
    if action not in status:
        raise AccessPolicyError(f"'{action}' is not a duty of this Agreement", 404, code="not_a_duty", params={"action": action})
    if status[action]["fulfilled"]:
        raise AccessPolicyError(f"'{action}' is already fulfilled", 409, code="duty_fulfilled", params={"action": action})
    if not status[action]["fulfilled"] and not _grant_is_live(db, agreement):
        raise AccessPolicyError("The access has ended, so its duties can't be fulfilled", 409, code="duty_grant_ended")
    if not status[action]["can_fulfill"]:
        who = ("the Agreement's assignee" if _assignee_only(action)
               else "an Access Policies admin other than the Agreement's assignee")
        raise AccessPolicyError(f"Only {who} can fulfil '{action}'", 403,
                                code="duty_assignee_only" if _assignee_only(action) else "duty_admin_only",
                                params={"action": action})
    # Party-keyed for an assignee-only duty: it unlocks the fulfilling assignee's permissions only (#1195).
    party = f"user:{(user or '').strip().lower()}" if action in ASSIGNEE_DUTIES else ""
    agreement.fulfilled_duties = list(agreement.fulfilled_duties or []) + [{
        "action": action, "fulfilled_by": user, "party": party, "note": note,
        "fulfilled_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "terms_hash": odrl.terms_hash(doc), "terms_version": agreement.version,
    }]
    db.flush()
    AgreementService().policies._log_timeline(db, KIND_POLICY, agreement.id,
                                              f"Duty fulfilled: {action}" + (f" — {note}" if note else ""), user)
    return agreement


def _notify_open_duties(db: Session, agreement: AccessPolicyDb) -> None:
    """Tell the grantee which terms to accept before the access becomes live. Best-effort."""
    try:
        # The parties that still have to accept (per party: one who accepted isn't asked again).
        waiting = {p["party"] for d in duty_status(db, agreement, None, False, _terms(db, agreement))
                   if d["fulfilled_by_assignee_only"]
                   for p in d["parties"] if not p["fulfilled"] and p["can_be_fulfilled"]}
        if not waiting:
            return
        import uuid
        from datetime import datetime, timezone

        from src.models.notifications import Notification, NotificationType
        from src.repositories.notification_repository import notification_repo
        # As stored: the bell matches the recipient against the login email exactly.
        for email in _assignee_emails(agreement, as_stored=True):
            if f"user:{email.lower()}" not in waiting:
                continue
            with db.begin_nested():
                notification_repo.create(db, obj_in=Notification(
                    id=str(uuid.uuid4()), type=NotificationType.ACTION_REQUIRED,
                    title="Accept the terms of use to activate your access",
                    description=f"{agreement.name}: your access is granted once you accept the product's terms.",
                    link=f"/access-terms/{agreement.id}", recipient=email,
                    created_at=datetime.now(timezone.utc), read=False, can_delete=True,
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


def on_grant_approved(db: Session, grant: Any, requested_by: Optional[str], approved_by: Optional[str], *,
                      self_approved: bool = False) -> Optional[AccessPolicyDb]:
    """Called inside the approval transaction. Never raises."""
    try:
        with db.begin_nested():
            agreement = AgreementService().create_for_grant(db, grant, requested_by=requested_by,
                                                            approved_by=approved_by, self_approved=self_approved)
    except Exception as e:
        logger.error("Could not record Agreement for Access Grant %s: %s", getattr(grant, "id", "?"), e, exc_info=True)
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


def retire_ended_agreements(db: Session, user: Optional[str]) -> List[AccessPolicyDb]:
    """The sweep's catch-up for a retirement that failed (#1193 review): an active Agreement whose Access Grant has ended
    (revoked or expired) is retired now, with a timeline note. The grant's own revoke is never aborted for this (that
    would keep the access): the grant stays ended, and the sweep revokes the grants its Agreement left behind."""
    import uuid

    from src.db_models.access_grants import AccessGrantDb, AccessGrantStatus

    # Bounded by the live Agreements, not by the grant history: the IN list holds only their grants (#1193 note).
    live = {a.access_grant_id for a in db.query(AccessPolicyDb).filter(
        AccessPolicyDb.policy_type == "Agreement", AccessPolicyDb.status == STATUS_ACTIVE).all() if a.access_grant_id}
    live_ids = []
    for gid in live:
        try:
            live_ids.append(uuid.UUID(gid))
        except ValueError:
            logger.warning("Agreement names an unreadable Access Grant id %s: not retired by the sweep", gid)
    if not live_ids:
        return []
    grant_ids = sorted(str(g) for (g,) in db.query(AccessGrantDb.id).filter(
        AccessGrantDb.id.in_(live_ids), AccessGrantDb.status.in_(
            (AccessGrantStatus.REVOKED.value, AccessGrantStatus.EXPIRED.value))).all())
    out: List[AccessPolicyDb] = []
    for grant_id in grant_ids:
        try:
            with db.begin_nested():
                out += AgreementService().retire_for_grant(db, grant_id, user, "Access Grant ended (retired by the sweep)")
        except Exception as e:
            logger.error("Could not retire the Agreement of Access Grant %s: %s", grant_id, e, exc_info=True)
    return out


def on_product_ports_changed(db: Session, product_id: Any, user: Optional[str]) -> List[AccessPolicyDb]:
    """Called inside a product update. Never raises: a failure leaves the Agreements as they were (fail closed)."""
    try:
        with db.begin_nested():
            return AgreementService().resource_product_agreements(db, str(product_id), user)
    except Exception as e:
        logger.error("Could not extend the Agreements of data product %s: %s", product_id, e, exc_info=True)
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
            try:
                agreements = _hold_self_approved(db, agreements, user)
            except Exception as e:
                # Fail closed: if the hold cannot be recorded, nothing is provisioned.
                db.rollback()
                logger.error("Could not hold self-approved agreements; skipping provisioning: %s", e, exc_info=True)
                return
        if not agreements:
            return
        _ship_agreement_release(db, agreements, user, revoke=revoke)
    except Exception as e:
        logger.error("Agreement auto-delivery failed: %s", e, exc_info=True)
        with contextlib.suppress(Exception):
            db.rollback()


def _attempt_in_memory(db: Session, release_id: str) -> Optional[List[Dict[str, Any]]]:
    """The release's delivery record as this session holds it, unflushed changes included (None if unreadable)."""
    with contextlib.suppress(Exception):
        row = db.get(AccessPolicyReleaseDb, release_id)
        if row is not None and row.delivery_results:
            return list(row.delivery_results)
    return None


def _ship_agreement_release(db: Session, agreements: List[AccessPolicyDb], user: Optional[str], *, revoke: bool) -> None:
    service = _delivery_service()
    if service is None or not service.get_active_modes():
        what = "revocation" if revoke else "provisioning"
        for a in agreements:
            AgreementService().policies._log_timeline(
                db, KIND_POLICY, a.id, f"No Delivery Mode is enabled — the {what} needs a policy release", user)
        db.commit()
        logger.warning("Agreement %s not delivered: no Delivery Mode available — a policy release is needed", what)
        return
    release_ids: List[str] = []
    try:
        try:
            rows = AgreementService().prepare_releases(db, agreements, user, revoke=revoke,
                                                        delivery_service=service)
            # Marked in flight before the rows are committed (one per target), so the sweep never re-delivers them.
            release_ids = [r.id for r in rows]
            for release_id in release_ids:
                mark_in_flight(release_id)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error("Could not prepare the agreement release: %s", e, exc_info=True)
            return
        for release_id in release_ids:
            _deliver_one(db, release_id, user, service)
    finally:
        for release_id in release_ids:
            unmark_in_flight(release_id)


def _deliver_one(db: Session, release_id: str, user: Optional[str], service: Any) -> None:
    from src.controller.access_policy_releases_manager import (
        R_DISCARDED,
        R_FAILED,
        PolicyReleaseManager,
        ProvisionOutOfDateError,
    )

    try:
        PolicyReleaseManager().deliver(db, release_id, user, service)
        db.commit()
    except AccessPolicyError as e:
        # Refused before anything reached the platform. An out-of-date provision never clears, so it is discarded on
        # the record. Anything else (a refused revocation, a compile error) is failed: the sweep retries it, and a
        # revocation left unshipped would keep its grant active (#1247 review).
        discard = isinstance(e, ProvisionOutOfDateError)
        db.rollback()
        logger.warning("Agreement release %s refused at delivery: %s", release_id, e)
        with contextlib.suppress(Exception):
            refused = db.get(AccessPolicyReleaseDb, release_id)
            if refused is not None:
                refused.status = R_DISCARDED if discard else R_FAILED
                PolicyReleaseManager()._log_timeline(db, refused, f"Not shipped: {e}", user)
                db.commit()
    except Exception as e:
        # The attempt's record (its pre-existing set, what the platform answered) is only in memory until the
        # rollback drops it. Kept on the failed row, so a retry reads the original pre-existing set and never
        # counts our own grants as pre-existing, which would leave them untracked, not revoked (#1193 review).
        attempt = _attempt_in_memory(db, release_id)
        db.rollback()
        logger.error("Agreement release %s failed during delivery: %s", release_id, e, exc_info=True)
        try:
            failed = db.get(AccessPolicyReleaseDb, release_id)
            if failed is not None:
                if attempt is not None:
                    failed.delivery_results = attempt
                failed.status = R_FAILED
                PolicyReleaseManager()._log_timeline(
                    db, failed, "Delivery failed partway — re-deliver it, then check the live state", user)
                db.commit()
        except Exception:  # pragma: no cover - best-effort bookkeeping
            db.rollback()


def open_duties(db: Session, agreement: AccessPolicyDb) -> List[str]:
    """Duty actions some party (or the admin side) still has to fulfil."""
    return [d["action"] for d in duty_status(db, agreement, None, False, _terms(db, agreement)) if not d["fulfilled"]]
