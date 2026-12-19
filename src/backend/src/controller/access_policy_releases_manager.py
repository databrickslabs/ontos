"""Access Policy releases: compile → review → deliver → track (Phase 2).

A release is the compiled desired state of *all active* Access Policies for one
target, plus its diff against the Grant Ledger. It is reviewed like any other
governed artifact (separation of duties on approval), then shipped through the
Ontos Delivery Modes the admin picks:

* **Direct** — ``GrantManager`` applies GRANT/REVOKE via the SDK; per-item
  success is written to the ledger and a fully applied release is ``applied``.
* **Indirect** — Ontos YAML in the Git repo (``AccessPolicyReleaseFileModel``).
* **Manual** — an admin notification with a SQL runbook.

Indirect / Manual releases stay ``delivered`` until a Read/Write user (not their approver or
submitter) confirms they were applied; only then does the ledger change. *Applying* grants and *tracking*
them are separate: the ledger is what drives time-bound (GDPR) revocation —
:meth:`PolicyReleaseManager.revoke_expired` ships expired grants as a revocation
release through the same Delivery Modes.
"""
import hashlib
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.common import odrl
from src.common import policy_targets as pt
from src.common import uc_policy_adapter as uc
from src.common.logging import get_logger
from src.common.odrl_compiler import SEVERITY_ERROR, SEVERITY_WARNING, PolicyInput, compile_policies
from src.controller.access_policies_manager import (
    KIND_ASSET_COLLECTION,
    KIND_AUDIENCE,
    KIND_POLICY,
    KIND_TARGET,
    STATUS_ACTIVE,
    STATUS_DEPRECATED,
    STATUS_NEEDS_REVIEW,
    LIVE_POLICY_STATUSES,
    STATUS_RETIRED,
    AccessPoliciesManager,
    AccessPolicyError,
    is_author,
    log_timeline,
    separation_of_duties,
)
from src.db_models.access_policies import (
    ENTITY_TYPE_RELEASE,
    AccessDriftReportDb,
    AccessGrantLedgerDb,
    AccessPolicyDb,
    AccessPolicyReleaseDb,
)
from src.file_models.access_policies import GIT_SNAPSHOT_KEY, git_snapshot_entry, release_snapshot
from src.repositories.access_policies_repository import repo_for

logger = get_logger(__name__)

# Default target while no Unity Catalog Access Target is configured.
TARGETS = (pt.BUILTIN_UC.key,)

KIND_POLICY_RELEASE = "policy"
KIND_REVOCATION = "revocation"
KIND_AGREEMENT = "agreement"

R_DRAFT = "draft"
R_UNDER_REVIEW = "under_review"
R_APPROVED = "approved"
R_DELIVERED = "delivered"
R_APPLIED = "applied"
R_FAILED = "failed"
R_SUPERSEDED = "superseded"
R_DISCARDED = "discarded"

# Transitions reachable through change_status; delivered/applied/failed are set by deliver()/confirm_applied().
RELEASE_TRANSITIONS: Dict[str, Tuple[str, ...]] = {
    R_DRAFT: (R_UNDER_REVIEW, R_DISCARDED),
    R_UNDER_REVIEW: (R_APPROVED, R_DRAFT),
    R_APPROVED: (R_DRAFT, R_DISCARDED),
    # A delivered release that was never applied (CI didn't run, runbook rejected) can be discarded.
    R_DELIVERED: (R_DISCARDED,),
    R_FAILED: (R_DISCARDED,),
    R_APPLIED: (),
    R_SUPERSEDED: (),
    R_DISCARDED: (),
}
OPEN_STATUSES = (R_DRAFT, R_UNDER_REVIEW, R_APPROVED, R_DELIVERED, R_FAILED)
# Applying a release makes these stale (they were diffed against an older ledger). Delivered
# releases are not among them: their artifact may still be applied (CI, runbook) and must stay
# confirmable so the ledger learns about it.
SUPERSEDABLE_STATUSES = (R_DRAFT, R_UNDER_REVIEW, R_APPROVED, R_FAILED)
DELIVERABLE_STATUSES = (R_APPROVED, R_DELIVERED, R_FAILED)

LEDGER_ACTIVE = "active"
LEDGER_REVOKED = "revoked"
# Pre-existing platform grant no longer desired: Ontos stops tracking it but never revokes it.
LEDGER_RELEASED = "released"

LIVE_DIFF_MAX_SECURABLES = 200
# The scheduled reconcile isn't interactive: it may read many more securables.
RECONCILE_MAX_SECURABLES = 2000
# Sweep work per run: open revocations retried plus stuck agreement provisions re-delivered (oldest first).
SWEEP_RETRY_LIMIT = 10
# An agreement provision still R_APPROVED / R_FAILED after this long was not finished by its worker (redeploy).
STUCK_AFTER = timedelta(minutes=5)

# Release ids this process is shipping right now (the sweep must not re-deliver them).
_in_flight: set = set()
_in_flight_lock = threading.Lock()


def mark_in_flight(release_id: str) -> None:
    with _in_flight_lock:
        _in_flight.add(release_id)


def unmark_in_flight(release_id: str) -> None:
    with _in_flight_lock:
        _in_flight.discard(release_id)


def is_in_flight(release_id: str) -> bool:
    with _in_flight_lock:
        return release_id in _in_flight

# Timeline prefix of a recompile: the timeline row's author is the last content editor of a draft.
RECOMPILED_PREFIX = "Recompiled:"


_CHANGE_CATS = ("add", "remove", "update", "untrack")


def _change_keys(changes: Dict[str, Any]) -> Dict[str, set]:
    """Each change category as comparable keys: what is granted / revoked, with the expiry, the implied flag and
    the ABAC spec where they decide what ships (an add with a later expiry is a different change)."""
    out: Dict[str, set] = {}
    for cat in _CHANGE_CATS:
        keys = set()
        for g in changes.get(cat) or []:
            base = (g.get("principal"), g.get("securable_type"), g.get("securable_name"), g.get("privilege"))
            if cat in ("add", "update"):
                base += (g.get("expires_at"), bool(g.get("implied")),
                         json.dumps(g.get("spec"), sort_keys=True, default=str) if g.get("spec") else None)
            keys.add(base)
        out[cat] = keys
    return out


def _within(changes: Dict[str, Any], approved: Dict[str, Any]) -> bool:
    have, ok = _change_keys(changes), _change_keys(approved)
    return all(have[c] <= ok[c] for c in _CHANGE_CATS)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ledger_grant(row: AccessGrantLedgerDb) -> uc.UCGrant:
    return uc.UCGrant(row.principal, row.securable_type, row.securable_name, row.privilege,
                      row.expires_at, bool(row.implied), list(row.sources or []), bool(row.preexisting),
                      row.spec)


def _settled(resolved: Any, grant: uc.UCGrant) -> uc.UCGrant:
    """The grant with the identity its target stamps on it (a Snowflake membership's rendered NAME)."""
    return resolved.adapter.settle(grant, resolved)


def abac_config() -> Any:
    """UC ABAC strategies enabled by configuration (off unless the UDFs are configured)."""
    from src.common.config import get_settings
    from src.common.odrl_compiler import AbacConfig

    st = get_settings()
    row_filter = getattr(st, "ACCESS_POLICIES_ABAC_ROW_FILTER_FUNCTION", None) or None
    return AbacConfig(mask_function=getattr(st, "ACCESS_POLICIES_ABAC_MASK_FUNCTION", None) or None,
                      row_filter_function=row_filter,
                      spatial_tag=getattr(st, "ACCESS_POLICIES_SPATIAL_COLUMN_TAG", None) or "region",
                      has_tagged_column=column_tag_checker(st) if row_filter else None)


# (table, tag) -> (monotonic time, verdict). Shared by every compile in the process: the tag check is a
# warehouse query, and compiles run on each release, ledger read and live diff. Unknown verdicts aren't cached.
COLUMN_TAG_CACHE_TTL_SECONDS = 60.0  # short: a removed tag must stop counting before a row filter is emitted
_column_tag_cache: Dict[Tuple[str, str], Tuple[float, bool]] = {}


def column_tag_checker(settings: Any) -> Any:
    """table -> has a column with the tag? via information_schema on the configured warehouse.

    None (can't tell) when no workspace client / warehouse is available, when the statement doesn't
    succeed, or when it errors; callers fail closed. Verdicts are cached for COLUMN_TAG_CACHE_TTL_SECONDS.
    """

    def check(table: str, tag: str) -> Optional[bool]:
        key = (table, tag, getattr(settings, "DATABRICKS_WAREHOUSE_ID", None))
        hit = _column_tag_cache.get(key)
        if hit and time.monotonic() - hit[0] < COLUMN_TAG_CACHE_TTL_SECONDS:
            return hit[1]
        verdict: Optional[bool] = None
        try:
            from databricks.sdk.service.sql import StatementParameterListItem, StatementState

            from src.controller.grant_manager import get_grant_manager
            ws = get_grant_manager().workspace_client
            warehouse = getattr(settings, "DATABRICKS_WAREHOUSE_ID", None)
            if ws and warehouse:
                catalog, schema, name = table.split(".")
                res = ws.statement_execution.execute_statement(
                    statement=(f"SELECT count(*) FROM `{catalog.replace('`', '``')}`.information_schema.column_tags "
                               "WHERE schema_name = :s AND table_name = :t AND tag_name = :g"),
                    warehouse_id=warehouse, wait_timeout="30s",
                    parameters=[StatementParameterListItem(name="s", value=schema),
                                StatementParameterListItem(name="t", value=name),
                                StatementParameterListItem(name="g", value=tag)])
                state = getattr(getattr(res, "status", None), "state", None)
                rows = (res.result.data_array if res and res.result else None) or []
                if state == StatementState.SUCCEEDED and rows:
                    verdict = int(rows[0][0]) > 0
                else:
                    # Pending, failed or cancelled: we don't know whether a column is tagged.
                    logger.warning("Column tag check for %s ended in state %s", table, getattr(state, "value", state))
        except Exception as e:  # can't tell → fail closed upstream
            logger.warning("Column tag check for %s failed: %s", table, e)
        if verdict is not None:
            _column_tag_cache[key] = (time.monotonic(), verdict)
        return verdict
    return check


def _is_revocation(row: AccessPolicyReleaseDb) -> bool:
    """A revocation release, or an Agreement release whose direction is revoke.

    The purpose (or, on older rows, the direction) is stored when the release is prepared. Rows without
    either fall back to the shape:
    an Agreement release that only removes / stops tracking / shrinks grants.
    """
    if row.release_kind == KIND_REVOCATION:
        return True
    if row.release_kind != KIND_AGREEMENT:
        return False
    plan = row.plan or {}
    # Agreement releases store their purpose (access_agreements.PURPOSE_*); older rows a direction
    direction = {"revocation": "revoke", "provisioning": "provision"}.get(plan.get("purpose"), plan.get("direction"))
    if direction in ("revoke", "provision"):
        return direction == "revoke"
    ch = row.changes or {}
    return not ch.get("add") and bool(ch.get("remove") or ch.get("untrack") or ch.get("update"))


class ProvisionOutOfDateError(AccessPolicyError):
    """A provision whose grants changed since it was prepared: it can't clear, so it is discarded, not retried."""


class PolicyReleaseManager:
    def __init__(self, policies: Optional[AccessPoliciesManager] = None):
        self.policies = policies or AccessPoliciesManager()

    # ------------------------------------------------------------ helpers

    @staticmethod
    def targets(db: Session, *, include_deprecated: bool = False) -> List[pt.ResolvedTarget]:
        """Configured targets (active Access Targets) plus the built-in UC one while no UC target is active.

        ``include_deprecated`` adds targets whose families are only deprecated: they take no new
        compiles but must still deliver pending releases and revoke what they track.
        """
        live = (STATUS_ACTIVE, STATUS_NEEDS_REVIEW)
        rows = [t for t in repo_for(KIND_TARGET).list_all(db) if t.status in live + (STATUS_DEPRECATED,)]
        by_key: Dict[str, Any] = {}
        for t in rows:
            if t.status in live or include_deprecated:
                cur = by_key.get(t.key)
                if cur is None or (cur.status not in live and t.status in live):
                    by_key[t.key] = t
        out: List[pt.ResolvedTarget] = []
        for key in sorted(by_key):
            t = by_key[key]
            adapter = pt.get_adapter(t.system)
            if adapter is None:
                logger.warning("Access target %s uses unknown system %s — skipped", key, t.system)
                continue
            out.append(pt.ResolvedTarget(
                key=key, label=t.name, adapter=adapter, scope=list(t.scope or []),
                delivery_modes=list(t.delivery_modes or []), reconcile_schedule=t.reconcile_schedule,
                drift_policy=t.drift_policy or pt.DRIFT_REPORT, entity_id=t.id, connection=dict(t.connection or {})))
        # The unscoped built-in only stands in while no UC target exists at all: a deprecated one
        # still owns its securables, and bringing back "everything, any mode" would bypass it.
        if not any(t.system == pt.BUILTIN_UC.adapter.system for t in rows):
            out.insert(0, pt.BUILTIN_UC)
        return out

    def resolve(self, db: Session, key: str, *, include_deprecated: bool = False) -> pt.ResolvedTarget:
        options = self.targets(db, include_deprecated=include_deprecated)
        found = next((t for t in options if t.key == key), None)
        if found is None:
            raise AccessPolicyError(f"Unknown target '{key}'. Available: {', '.join(t.key for t in options)}", 400,
                                    code="unknown_target", params={"key": key, "available": ", ".join(t.key for t in options)})
        return found

    def target_for(self, db: Session, system: str, name: str, *,
                   include_deprecated: bool = False) -> Optional[pt.ResolvedTarget]:
        """The target of ``system`` whose scope covers ``name`` (a native securable name)."""
        for t in self.targets(db, include_deprecated=include_deprecated):
            if t.adapter.system == system and (not t.scope or any(pt.inside(name, s) for s in t.scope)):
                return t
        return None

    def require(self, db: Session, release_id: str) -> AccessPolicyReleaseDb:
        row = db.get(AccessPolicyReleaseDb, release_id)
        if not row:
            raise AccessPolicyError("Release not found", 404, code="release_not_found")
        return row

    def _log_timeline(self, db: Session, row: AccessPolicyReleaseDb, message: str, user: Optional[str]) -> None:
        # Via the repository (flush only) inside a savepoint: CommentsManager.create_comment commits,
        # which would make a half-done request (e.g. a release created before delivery fails) permanent.
        log_timeline(db, ENTITY_TYPE_RELEASE, row.id, message, user)

    def active_ledger(self, db: Session, target: str) -> List[AccessGrantLedgerDb]:
        return (db.query(AccessGrantLedgerDb)
                .filter(AccessGrantLedgerDb.target == target, AccessGrantLedgerDb.status == LEDGER_ACTIVE)
                .all())

    def _fingerprint(self, db: Session, target: str) -> str:
        keys = sorted(f"{r.principal}|{r.securable_type}|{r.securable_name}|{r.privilege}|{r.expires_at or ''}"
                      for r in self.active_ledger(db, target))
        # A changed platform mapping (Snowflake user_names) makes releases compiled before it stale too.
        connection = self.resolve(db, target, include_deprecated=True).connection
        if connection:
            keys.append("connection|" + json.dumps(connection, sort_keys=True, default=str))
        return hashlib.sha256("\n".join(keys).encode()).hexdigest()

    # ------------------------------------------------------------ compile

    def _active_policy_inputs(self, db: Session) -> Tuple[List[PolicyInput], List[Dict[str, Any]], List[str]]:
        inputs: List[PolicyInput] = []
        sources: List[Dict[str, Any]] = []
        warnings: List[str] = []
        for p in repo_for(KIND_POLICY).list_all(db):
            if p.status not in LIVE_POLICY_STATUSES:
                continue
            doc, errs = self.policies._own_doc(db, p)
            warnings.extend(f"{p.name}: {e}" for e in errs)
            # One source for fulfilled duties: the policy doc the evaluator reads too.
            inputs.append(PolicyInput(doc=doc, id=p.id, name=p.name, version=p.version,
                                      fulfilled_duties=set(doc.get("fulfilledDuties") or []),
                                      fulfilled_parties={(x["action"], x["party"]) for x in doc.get("fulfilledParties") or []}))
            sources.append({"id": p.id, "uid": p.uid, "name": p.name, "version": p.version})
        return inputs, sources, warnings

    def compile(self, db: Session, target: str, *,
                resolve_object_kind: Optional[uc.ObjectKindResolver] = None,
                now: Optional[datetime] = None, include_deprecated: bool = False,
                only_policies: Optional[Set[str]] = None) -> Dict[str, Any]:
        """Compile active policies for ``target`` and diff against the ledger (no writes).

        Only the target's scope is compiled; tracked grants that fell out of scope (the scope
        was narrowed) are released from tracking, never revoked — another target or nobody owns
        them now. Time-bound ones stay tracked until they expire, so the expiry sweep still revokes them.
        ``include_deprecated``: re-base / revoke on a deprecated target (no new policy releases).
        ``only_policies`` (policy uids) keeps the entitlements of those policies only, after every prohibition
        has been applied. The grants are then that subset's own, each with its own expiry; the diff is partial
        and only meaningful to a caller that reads the grants (an Agreement's provisioning).
        """
        resolved = self.resolve(db, target, include_deprecated=include_deprecated)
        adapter = resolved.adapter
        abac = abac_config()
        inputs, sources, warnings = self._active_policy_inputs(db)
        failed_sources: List[str] = []
        plan = compile_policies(
            inputs,
            audiences=self.policies._collection_defs(db, KIND_AUDIENCE),
            asset_collections=self.policies._collection_defs(db, KIND_ASSET_COLLECTION),
            directory=lambda: self.policies.known_principals(db, failed_sources),
            now=now,
            abac=abac,
            owns=adapter.owns,
        )
        if only_policies is not None:
            plan.entitlements = [e for e in plan.entitlements if e.source and e.source.policy_uid in only_policies]
        for w in warnings:
            plan.issue("error", "inheritance", w, params={"detail": w})
        if failed_sources:
            # The directory is partial, so refinement-only prohibitions can't be decided for every principal.
            plan.issue("error", "attribute_source_failed",
                       f"principal attribute source failed: {'; '.join(failed_sources)} — "
                       "the release is blocked until the principals it knows can be read",
                       params={"sources": "; ".join(failed_sources)})
        self._note_untargeted(db, plan)
        pt.restrict(plan, resolved)
        # The object-kind resolver reads Unity Catalog: only meaningful for UC names.
        grants = adapter.build(plan, abac, resolve_object_kind if adapter.system == pt.BUILTIN_UC.adapter.system
                               else None, target=resolved)
        tracked = [_settled(resolved, _ledger_grant(r)) for r in self.active_ledger(db, target)]
        desired = {g.key for g in grants}
        outside = [g for g in tracked if not adapter.grant_in_scope(g, resolved.scope)]
        # A parent USE grant that an out-of-scope grant of the same principal still needs isn't
        # revoked either — unless the in-scope compile wants it anyway (then it stays tracked).
        below = {(g.principal, g.securable_name) for g in outside}
        outside += [g for g in tracked if g.privilege in adapter.implied_privileges and g.key not in desired
                    and adapter.grant_in_scope(g, resolved.scope)
                    and any(p == g.principal and pt.inside(n, g.securable_name) for p, n in below)]
        expiring = [g for g in outside if g.expires_at]
        untrack = [g for g in outside if not g.expires_at]
        skip = {g.key for g in outside}
        diff = uc.diff_grants(grants, [g for g in tracked if g.key not in skip])
        withheld: List[uc.UCGrant] = []
        if not pt.adapter_enabled(adapter.system):
            # Switched-off experimental target: new grants are withheld, but removals and untracks ship as usual
            # (a deprecated policy or ended Agreement must still revoke what is live on the platform).
            withheld, diff.add = diff.add, []
        if untrack:
            diff.untrack = sorted(diff.untrack + untrack, key=lambda g: g.key)
            plan.issue("warning", "untracked_outside_scope",
                       f"{len(untrack)} tracked grant(s) are outside the target's scope and will no longer be "
                       "tracked (they stay on the platform)", params={"count": len(untrack)})
        if expiring:
            plan.issue("warning", "expiring_outside_scope",
                       f"{len(expiring)} time-bound grant(s) are outside the target's scope; they stay tracked "
                       "here until they expire and are revoked", params={"count": len(expiring)})
        if withheld:
            names = ", ".join(g.securable_name for g in withheld[:5]) + (" …" if len(withheld) > 5 else "")
            plan.issue("warning", "adds_withheld",
                       f"{pt.disabled_reason(adapter.system)}; {len(withheld)} new grant(s) withheld, not shipped: {names}",
                       params={"system": adapter.system, "count": len(withheld), "names": names})
        changes = diff.to_dict()
        changes["sql"] = adapter.render_sql(diff)
        ir = plan.to_dict()
        return {
            "target": target,
            "plan": {"grants": [g.to_dict() for g in grants], "entitlements": ir["entitlements"], "abac": ir["abac"],
                     "gated": ir["gated"], "obligations": ir["obligations"], "compiled_at": ir["compiled_at"]},
            "changes": changes,
            "issues": ir["issues"],
            "has_errors": plan.has_errors,
            "source_policies": sources,
            "ledger_fingerprint": self._fingerprint(db, target),
        }

    def _note_untargeted(self, db: Session, plan: Any) -> None:
        """Warn when policies target a platform no active target compiles for (nothing would ship them)."""
        covered = {t.adapter.system for t in self.targets(db) if pt.adapter_enabled(t.adapter.system)}
        lost = sorted(ref for ref in plan.elsewhere
                      if (a := pt.adapter_for_ref(ref)) is None or a.system not in covered)
        off = sorted({a.system for ref in lost if (a := pt.adapter_for_ref(ref)) and pt.disabled_reason(a.system)})
        if off:
            reason = pt.disabled_reason(off[0])
            refs = [r for r in lost if (a := pt.adapter_for_ref(r)) and a.system in off]
            plan.issue("warning", "target_disabled",
                       f"{reason}; not compiled: {', '.join(refs[:5])}{' …' if len(refs) > 5 else ''}",
                       params={"system": off[0], "refs": ", ".join(refs[:5]) + (" …" if len(refs) > 5 else "")})
        rest = [r for r in lost if not ((a := pt.adapter_for_ref(r)) and a.system in off)]
        if rest:
            plan.issue("warning", "no_target_more" if len(rest) > 5 else "no_target",
                       f"No active target compiles {', '.join(rest[:5])}{' …' if len(rest) > 5 else ''} — "
                       "configure an Access Target for that platform",
                       params={"refs": ", ".join(rest[:5]), "more": max(0, len(rest) - 5)})

    @staticmethod
    def _insert(db: Session, row: AccessPolicyReleaseDb, attempts: int = 5) -> AccessPolicyReleaseDb:
        """Insert with the next per-target sequence number; retries if a concurrent insert took it."""
        for _ in range(attempts):
            row.sequence = (db.query(func.max(AccessPolicyReleaseDb.sequence))
                            .filter(AccessPolicyReleaseDb.target == row.target).scalar() or 0) + 1
            try:
                with db.begin_nested():
                    db.add(row)
                    db.flush()
                return row
            except IntegrityError:
                continue
        raise AccessPolicyError("Could not allocate a release number — please retry", 409, code="release_number")

    def create_release(self, db: Session, target: str, user: Optional[str], notes: Optional[str] = None, *,
                       resolve_object_kind: Optional[uc.ObjectKindResolver] = None) -> AccessPolicyReleaseDb:
        compiled = self.compile(db, target, resolve_object_kind=resolve_object_kind)
        row = self._insert(db, AccessPolicyReleaseDb(
            target=target, release_kind=KIND_POLICY_RELEASE, status=R_DRAFT, notes=notes,
            plan=compiled["plan"], changes=compiled["changes"], issues=compiled["issues"],
            source_policies=compiled["source_policies"], ledger_fingerprint=compiled["ledger_fingerprint"],
            created_by=user,
        ))
        self._log_timeline(db, row, f"Release #{row.sequence} compiled from {len(compiled['source_policies'])} active "
                                    f"policies: {self._summary(row)}", user)
        return row

    def recompile(self, db: Session, release_id: str, user: Optional[str], *,
                  resolve_object_kind: Optional[uc.ObjectKindResolver] = None) -> AccessPolicyReleaseDb:
        row = self.require(db, release_id)
        if row.status != R_DRAFT or row.release_kind != KIND_POLICY_RELEASE:
            raise AccessPolicyError("Only draft policy releases can be recompiled", 409, code="recompile_draft_only")
        compiled = self.compile(db, row.target, resolve_object_kind=resolve_object_kind)
        # The last recompiler is stored in the system-written plan (not in editable timeline comments).
        row.plan = {**compiled["plan"], "recompiled_by": user}
        row.changes, row.issues = compiled["changes"], compiled["issues"]
        row.source_policies, row.ledger_fingerprint = compiled["source_policies"], compiled["ledger_fingerprint"]
        db.flush()
        self._log_timeline(db, row, f"{RECOMPILED_PREFIX} {self._summary(row)}", user)
        return row

    @staticmethod
    def _last_recompiler(db: Session, row: AccessPolicyReleaseDb) -> Optional[str]:
        """Fallback for drafts recompiled before the recompiler was stored in the plan (timeline is the record)."""
        from src.db_models.comments import CommentDb
        last = (db.query(CommentDb)
                .filter(CommentDb.entity_type == ENTITY_TYPE_RELEASE, CommentDb.entity_id == row.id,
                        CommentDb.comment.startswith(RECOMPILED_PREFIX))
                .order_by(CommentDb.created_at.desc()).first())
        return last.created_by if last else None

    @staticmethod
    def _stale_sources(db: Session, row: AccessPolicyReleaseDb) -> List[str]:
        """Source policies of a policy release that are no longer in force (deprecated, retired or deleted)."""
        sources = row.source_policies or []
        ids = [s.get("id") for s in sources if s.get("id")]
        status = {p.id: p.status for p in db.query(AccessPolicyDb).filter(AccessPolicyDb.id.in_(ids)).all()} if ids else {}
        return [s.get("name") or s.get("id") for s in sources if status.get(s.get("id")) not in LIVE_POLICY_STATUSES]

    def _refuse_stale_sources(self, db: Session, row: AccessPolicyReleaseDb) -> None:
        """A reviewed policy release must not ship once one of its source policies is out of force."""
        if row.release_kind != KIND_POLICY_RELEASE:
            return
        stale = self._stale_sources(db, row)
        if stale:
            raise AccessPolicyError("Source policies are no longer active (" + ", ".join(map(str, stale[:5]))
                                    + ") — create a new release instead of using this one", 409,
                                    code="release_stale_sources", params={"sources": ", ".join(map(str, stale[:5]))})

    @staticmethod
    def _newer_applied(db: Session, row: AccessPolicyReleaseDb) -> Optional[int]:
        """Sequence of the newest applied POLICY release after ``row``. Revocations never count: they can't roll a plan back."""
        return (db.query(func.max(AccessPolicyReleaseDb.sequence))
                .filter(AccessPolicyReleaseDb.target == row.target, AccessPolicyReleaseDb.sequence > row.sequence,
                        AccessPolicyReleaseDb.release_kind == KIND_POLICY_RELEASE,
                        AccessPolicyReleaseDb.status == R_APPLIED).scalar())

    def _refuse_if_superseded(self, db: Session, row: AccessPolicyReleaseDb) -> None:
        """Delivering or confirming an older release after a newer policy release was applied would roll the ledger back."""
        newer = self._newer_applied(db, row)
        if newer is not None:
            raise AccessPolicyError(f"Release #{newer} was applied after this one — this release is stale "
                                    "and would roll the Grant Ledger back. Discard it and create a new release", 409,
                                    code="release_superseded", params={"sequence": newer})

    @staticmethod
    def _desired_pair(db: Session, fresh_plan: Optional[Dict[str, Any]],
                      reviewed_plan: Optional[Dict[str, Any]]) -> Tuple[List[Tuple[Tuple[str, ...], str]], List[Tuple[Tuple[str, ...], str]]]:
        """The desired grants of the fresh compile and of the reviewed plan, without those only an Agreement justifies.

        An Agreement is approved on its own (and retired with its grant), so its grant appearing or going must not make
        a reviewed policy release out of date (#1193). Only the FRESH plan decides what is Agreement-only, and a reviewed
        grant is exempt only when the fresh plan has the same grant with the same expiry as Agreement-only. A reviewed
        Agreement grant that is gone (a prohibition, an expired dateTime) or re-dated therefore counts as a change.
        A grant a policy also wants still counts."""
        agreements = {uid for (uid,) in db.query(AccessPolicyDb.uid).filter(AccessPolicyDb.policy_type == "Agreement")}

        def agreement_only(g: uc.UCGrant) -> bool:
            return bool(g.sources) and all(s.get("policy_uid") in agreements for s in g.sources)

        fresh = [uc.UCGrant.from_dict(d) for d in (fresh_plan or {}).get("grants") or []]
        fresh_agreement_only = {(g.key, g.expires_at or ""): agreement_only(g) for g in fresh}
        reviewed = [uc.UCGrant.from_dict(d) for d in (reviewed_plan or {}).get("grants") or []]
        fresh_side = sorted((g.key, g.expires_at or "") for g in fresh if not agreement_only(g))
        reviewed_side = sorted((g.key, g.expires_at or "") for g in reviewed
                               if not fresh_agreement_only.get((g.key, g.expires_at or ""), False))
        return fresh_side, reviewed_side

    @staticmethod
    def _is_revocation_only(row: AccessPolicyReleaseDb) -> bool:
        """Removing or untracking access is always safe, so such a release may ship past compile errors."""
        ch = row.changes or {}
        return not (ch.get("add") or ch.get("update"))

    @staticmethod
    def _without_agreement_only(db: Session, changes: Dict[str, Any]) -> Dict[str, Any]:
        """The changes minus the access only an Agreement adds (#1193): an Agreement ships its own grants, so such an
        add or update neither makes a reviewed policy release out of date nor ships with it. A grant a policy also
        wants still counts, and revokes are never left out."""
        agreements = {uid for (uid,) in db.query(AccessPolicyDb.uid).filter(AccessPolicyDb.policy_type == "Agreement")}

        def own(g: Dict[str, Any]) -> bool:
            return not (g.get("sources") and all(s.get("policy_uid") in agreements for s in g["sources"]))
        # Only access an Agreement alone adds is left out. A revoke or untrack always stays: dropping one would keep
        # access live, so an unreviewed one makes the re-base fail instead (fail closed).
        return {k: [g for g in v if own(g)] if k in ("add", "update") else v for k, v in changes.items()}

    def _refuse_if_provision_stale(self, db: Session, row: AccessPolicyReleaseDb,
                                   resolve_object_kind: Optional[uc.ObjectKindResolver] = None) -> None:
        """An Agreement provision ships only what its own Agreements still justify when it is delivered (#1193 review).

        Re-compiled with its source Agreements only: a compile error, a prohibition that arrived since, an expiry that
        passed, or a changed expiry refuses it (fail closed). A revocation is always safe and is not checked.
        """
        from src.controller import access_agreements

        if not access_agreements.is_provisioning(row):
            return
        uids = {s.get("uid") for s in row.source_policies or [] if s.get("uid")}
        fresh = self.compile(db, row.target, resolve_object_kind=resolve_object_kind, only_policies=uids)
        if fresh["has_errors"]:
            raise AccessPolicyError("This provision can't ship: its policies now compile with errors — discard it "
                                    "and create a new release", 409,
                                    [i["message"] for i in fresh["issues"] if i.get("severity") == "error"],
                                    code="provision_compile_error", params={})
        justified = {g.key: g.expires_at or "" for g in (uc.UCGrant.from_dict(d) for d in fresh["plan"]["grants"])}
        ch = row.changes or {}
        for d in (ch.get("add") or []) + (ch.get("update") or []):
            g = uc.UCGrant.from_dict(d)
            if justified.get(g.key) != (g.expires_at or ""):
                raise ProvisionOutOfDateError("This provision is out of date: a grant it holds changed since it was prepared "
                                              "(a prohibition, an expired dateTime or a new expiry). Discard it and create a "
                                              "new release", 409, code="provision_out_of_date", params={})

    def _refuse_if_out_of_date(self, db: Session, row: AccessPolicyReleaseDb,
                               resolve_object_kind: Optional[uc.ObjectKindResolver] = None) -> None:
        """A new version of a referenced Audience or Asset Collection changes the desired grants without
        touching any source status: recompile and refuse if the reviewed plan no longer matches. A fresh
        compile with errors (e.g. a prohibition that can't be decided exactly) blocks any release that adds
        or widens access, since the reviewed plan can't be trusted to be complete."""
        if row.release_kind != KIND_POLICY_RELEASE:
            return
        fresh = self.compile(db, row.target, resolve_object_kind=resolve_object_kind, include_deprecated=True)
        fresh_side, reviewed_side = self._desired_pair(db, fresh["plan"], row.plan)
        if fresh_side != reviewed_side:
            raise AccessPolicyError("Policy release is out of date — its desired grants changed since it was "
                                    "compiled. Recompile it", 409, code="release_out_of_date")
        errors = [i for i in fresh["issues"] if i.get("severity") == "error"]
        if errors and not self._is_revocation_only(row):
            codes = sorted({i.get("code") or "error" for i in errors})
            raise AccessPolicyError("Policy release can't ship: the policies now compile with errors ("
                                    + ", ".join(codes) + "). Fix them and recompile", 409,
                                    [odrl.Problem(i["message"], i.get("code") or "message", i.get("params"))
                                     for i in errors],
                                    code="release_compile_errors", params={"codes": ", ".join(codes)})

    # ------------------------------------------------------------ lifecycle

    def change_status(self, db: Session, release_id: str, new_status: str, user: Optional[str],
                      comment: Optional[str] = None, *, may_waive_sod: bool = False,
                      resolve_object_kind: Optional[uc.ObjectKindResolver] = None) -> AccessPolicyReleaseDb:
        row = self.require(db, release_id)
        if new_status not in RELEASE_TRANSITIONS.get(row.status, ()):
            raise AccessPolicyError(f"Cannot move a release from '{row.status}' to '{new_status}'", 409,
                                    code="release_transition", params={"from": row.status, "to": new_status})
        if new_status == R_UNDER_REVIEW:
            if any(i.get("severity") == "error" for i in row.issues or []):
                raise AccessPolicyError("Release has compile errors — fix the policies and recompile", 409,
                                        [odrl.Problem(i["message"], i.get("code") or "message", i.get("params"))
                                         for i in row.issues if i.get("severity") == "error"],
                                        code="release_has_errors")
            if self._is_empty(row):
                raise AccessPolicyError("Release has no changes to deliver", 409, code="release_empty")
            row.submitted_by = user
        waived_sod = False
        if new_status == R_APPROVED:
            # The last recompiler produced the content, so they are treated like the author.
            waived_sod = separation_of_duties(
                user, self.release_authors(db, row), may_waive=may_waive_sod,
                message="Separation of duties: the author, submitter or whoever last recompiled it can't approve this release",
                no_user_message="Separation of duties: a release can't be approved without an identifiable user",
                code="release_separation_of_duties")
            if row.release_kind == KIND_POLICY_RELEASE:
                # What the approver approves is what they reviewed: later re-bases may only ship a subset of it.
                row.approved_changes = {k: v for k, v in (row.changes or {}).items() if k in _CHANGE_CATS}
            self._refuse_stale_sources(db, row)
            self._refuse_if_out_of_date(db, row, resolve_object_kind)
            self._rebase_if_stale(db, row, user, resolve_object_kind)
            self._refuse_if_superseded(db, row)
            row.approved_by = user
        if new_status == R_DRAFT:
            row.approved_by = None
            row.approved_changes = None
        row.status = new_status
        db.flush()
        self._log_timeline(db, row, f"Status → {new_status}" + (f": {comment}" if comment else ""), user)
        if waived_sod:
            self._log_timeline(db, row, f"Separation of duties waived: approved by {user} "
                                        "(break-glass: workspace or Ontos admin, as author, submitter or whoever last recompiled it).", user)
        return row

    @staticmethod
    def release_authors(db: Session, row: AccessPolicyReleaseDb) -> Tuple[Optional[str], ...]:
        """Separation of duties (#1775, rule 8): who produced a release, so who may not approve or deliver it by
        hand. Its author, its submitter and its last recompiler (the plan records it; a draft recompiled before the
        plan carried it falls back to the timeline). Approve and deliver share this list."""
        recompiler = (row.plan or {}).get("recompiled_by") or PolicyReleaseManager._last_recompiler(db, row)
        return (row.created_by, row.submitted_by, recompiler)

    @staticmethod
    def is_approver_or_submitter(row: AccessPolicyReleaseDb, user: Optional[str]) -> bool:
        """Separation of duties: the user who approved or submitted a release may not confirm it applied (#1775)."""
        return is_author(user, (row.approved_by, row.submitted_by))

    @staticmethod
    def is_revocation_only(row: AccessPolicyReleaseDb) -> bool:
        """A release that only takes access away is exempt from separation of duties when it's delivered or
        confirmed (#1775): whoever ran the expiry sweep may re-deliver or confirm it. Only the automatic kinds
        qualify (an expiry revocation, or an agreement release ending a grant), and only with nothing to add.
        Their ``update`` entries move the ledger to what still grants a kept grant. A policy release never
        qualifies: it's re-based on delivery and refreshes the ledger from its plan, so what it ships isn't
        fixed until then."""
        if row.release_kind not in (KIND_REVOCATION, KIND_AGREEMENT):
            return False
        return PolicyReleaseManager._revokes_only(row)

    @staticmethod
    def _is_empty(row: AccessPolicyReleaseDb) -> bool:
        ch = row.changes or {}
        return not (ch.get("add") or ch.get("remove") or ch.get("update") or ch.get("untrack"))

    @staticmethod
    def _summary(row: AccessPolicyReleaseDb) -> str:
        ch = row.changes or {}

        def n(cat: str, abac: bool) -> int:
            return sum(1 for g in ch.get(cat) or [] if (g.get("securable_type") == uc.ABAC_POLICY) == abac)
        out = (f"{n('add', False)} to grant, {n('remove', False)} to revoke, "
               f"{len(ch.get('update') or [])} expiry updates")
        if n("add", True) or n("remove", True):
            out += f", {n('add', True)} ABAC policies to create, {n('remove', True)} to drop"
        return out

    # ------------------------------------------------------------ delivery

    def _remaining(self, db: Session, row: AccessPolicyReleaseDb) -> Tuple[List[uc.UCGrant], List[uc.UCGrant], List[uc.UCGrant]]:
        """Changes not yet reflected in the ledger (all of them on first delivery; the rest on re-delivery)."""
        resolved = self.resolve(db, row.target, include_deprecated=True)
        # Ledger rows are settled like the release's entries (a legacy membership row gets its stamped NAME).
        have = {_settled(resolved, _ledger_grant(r)).key for r in self.active_ledger(db, row.target)}
        ch = row.changes or {}
        # A release compiled while the target was on can outlive the switch-off: its new grants stay withheld here too.
        enabled = pt.adapter_enabled(self.resolve(db, row.target, include_deprecated=True).adapter.system)
        adds = [] if not enabled else [g for g in (uc.UCGrant.from_dict(d) for d in ch.get("add") or []) if g.key not in have]
        removes = [g for g in (uc.UCGrant.from_dict(d) for d in ch.get("remove") or []) if g.key in have]
        untracks = [g for g in (uc.UCGrant.from_dict(d) for d in ch.get("untrack") or []) if g.key in have]
        return adds, removes, untracks

    @staticmethod
    def _preexisting(adds: List[uc.UCGrant], get_grants: Optional[Callable[[str, str], Dict[str, Any]]],
                     adapter: Optional[pt.TargetAdapter] = None) -> Tuple[List[str], bool]:
        """Which grants to add already exist on the platform (→ never revoked by Ontos later).

        Securables whose live grants can't be read fall back to the conservative rule: implied
        ``USE CATALOG`` / ``USE SCHEMA`` count as pre-existing (they are commonly granted outside
        Ontos, e.g. to ``account users``), explicit privileges as Ontos-made.
        """
        live: Dict[Tuple[str, str], Optional[set]] = {}
        securables = sorted({(g.securable_type, g.securable_name) for g in adds if g.securable_type != uc.ABAC_POLICY})
        # Every securable, not the first 200: an unread one falls back to "Ontos-made", and a later release would
        # revoke a grant that existed before Ontos (#1085 review). The cap is for the report-only live diff.
        results = uc.read_live_grants(securables, get_grants) if get_grants else {}
        for (stype, sname), res in results.items():
            if res.get("success"):
                live[(stype, sname)] = {(row.get("principal") or "").lower() + "|" + str(p).upper().replace(" ", "_")
                                        for row in res.get("grants") or [] for p in row.get("privileges") or []}
        out: List[str] = []
        for g in adds:
            granted = live.get((g.securable_type, g.securable_name))
            known = granted is not None
            assumed = adapter.assume_preexisting(g) if adapter is not None else g.implied
            if (known and f"{g.principal.lower()}|{g.privilege}" in granted) or (not known and assumed):
                out.append("|".join(g.key))
        return out, bool(live) and len(live) == len(securables)

    @staticmethod
    def _delivery_modes(delivery_service: Any, modes: Optional[List[str]],
                        allowed: Optional[List[str]] = None, adapter: Optional[pt.TargetAdapter] = None) -> List[Any]:
        from src.controller.delivery_service import DeliveryMode

        if delivery_service is None:
            raise AccessPolicyError("Delivery service is not configured", 503, code="delivery_not_configured")
        active = delivery_service.get_active_modes()
        if adapter is not None and pt.CAP_APPLY_GRANTS not in adapter.capabilities:
            # Direct applies through the Databricks SDK: never for a platform it can't reach.
            if modes and DeliveryMode.DIRECT.value in modes:
                raise AccessPolicyError(f"{adapter.label} targets can't be delivered directly — use Indirect or Manual", 400,
                                        code="direct_unsupported", params={"system": adapter.label})
            active = [m for m in active if m != DeliveryMode.DIRECT]
        if allowed:
            # The target restricts how its releases may ship (e.g. Indirect only: Git + CI apply).
            if modes and (bad := [m for m in modes if m not in allowed]):
                raise AccessPolicyError(f"Delivery mode(s) not allowed for this target: {', '.join(bad)}", 400,
                                        code="modes_not_allowed", params={"modes": ", ".join(bad)})
            active = [m for m in active if m.value in allowed]
        if modes:
            try:
                chosen = [DeliveryMode(m) for m in modes]
            except ValueError as e:
                logger.warning("Refused delivery modes %s: %s", modes, e)  # the enum's text stays server-side (#1247)
                raise AccessPolicyError("Unknown delivery mode", 400, code="unknown_delivery_modes",
                                        params={"modes": ", ".join(modes)}) from e
            not_enabled = [m.value for m in chosen if m not in active]
            if not_enabled:
                raise AccessPolicyError(f"Delivery mode(s) not enabled in Settings: {', '.join(not_enabled)}", 400,
                                    code="modes_not_enabled", params={"modes": ", ".join(not_enabled)})
        else:
            chosen = active
        if not chosen:
            raise AccessPolicyError("No delivery mode is enabled in Settings → Delivery", 409, code="no_delivery_mode")
        return chosen

    def deliver(self, db: Session, release_id: str, user: Optional[str], delivery_service: Any,
                modes: Optional[List[str]] = None,
                get_grants: Optional[Callable[[str, str], Dict[str, Any]]] = None,
                resolve_object_kind: Optional[uc.ObjectKindResolver] = None) -> AccessPolicyReleaseDb:
        from src.controller.delivery_service import (
            DeliveryChangeType,
            DeliveryMode,
            DeliveryPayload,
        )

        row = self.require(db, release_id)
        if row.status not in DELIVERABLE_STATUSES:
            raise AccessPolicyError(f"Only approved, delivered or failed releases can be delivered; this one is '{row.status}'", 409,
                                    code="deliver_status", params={"status": row.status})
        self._require_live_agreements(db, row)
        if resolve_object_kind is None:
            # The same object kinds as an agreement release: the output ports first, then Unity Catalog (#1193).
            from src.controller.access_agreements import object_kind_resolver
            resolve_object_kind = object_kind_resolver(db, delivery_service)
        self._refuse_if_provision_stale(db, row, resolve_object_kind)
        # Revocation / agreement releases are computed against the ledger at delivery time
        # (``_remaining``), so a moved ledger never makes them stale; policy releases are re-based.
        resolved = self.resolve(db, row.target, include_deprecated=True)
        # A failed release is re-based below instead: what was since retired is dropped, never re-shipped.
        if row.status != R_FAILED:
            self._refuse_stale_sources(db, row)
            self._refuse_if_out_of_date(db, row, resolve_object_kind)
        if row.status in (R_APPROVED, R_DELIVERED, R_FAILED):
            # A failed or delivered release is re-shipped from its stored diff: re-base it too, so what was
            # since retired or revoked is never pushed again (Isaac review).
            if resolve_object_kind is None:
                from src.controller.access_agreements import object_kind_resolver
                resolve_object_kind = object_kind_resolver(db, delivery_service)
            self._rebase_if_stale(db, row, user, resolve_object_kind)
        self._refuse_if_superseded(db, row)
        chosen = self._delivery_modes(delivery_service, modes, resolved.delivery_modes, resolved.adapter)
        if pt.CAP_READ_GRANTS not in resolved.adapter.capabilities:
            get_grants = None  # live grants are only readable from Unity Catalog
        elif get_grants is None:
            get_grants = getattr(getattr(delivery_service, "grant_manager", None), "get_grants", None)

        adds, removes, untracks = self._remaining(db, row)
        # The first attempt's read is the baseline. A later attempt sees grants that an earlier one shipped
        # (e.g. CI applying Indirect YAML), which are Ontos-made, not pre-existing.
        if row.delivery_results:
            prior = row.delivery_results[0]
            preexisting, live_checked = list(prior.get("preexisting") or []), bool(prior.get("live_checked"))
        else:
            preexisting, live_checked = self._preexisting(adds, get_grants, resolved.adapter)
        diff = uc.GrantDiff(add=adds, remove=removes, untrack=untracks)
        changes = diff.to_dict()
        changes["sql"] = resolved.adapter.render_sql(diff)
        # Indirect mode serializes this snapshot, so the Git artifact matches what Direct/Manual ship.
        entity = release_snapshot(row, changes, row.updated_at)
        payload = DeliveryPayload(
            change_type=DeliveryChangeType.POLICY_RELEASE,
            entity_type="AccessPolicyRelease",
            entity_id=row.id,
            data={
                "entity": entity,
                "target": row.target,
                "sequence": row.sequence,
                "summary": f"Access Policy release #{row.sequence} for {row.target}: "
                           f"{len(adds)} to grant, {len(removes)} to revoke.",
                "grant": uc.group_for_apply(adds),
                "revoke": uc.group_for_apply(removes),
                "abac_create": [{**g.spec, "ledger_key": list(g.key)} for g in adds
                                if g.securable_type == uc.ABAC_POLICY and g.spec],
                "abac_drop": [{**uc.abac_ref(g), "ledger_key": list(g.key)} for g in removes
                              if g.securable_type == uc.ABAC_POLICY],
                "sql": changes["sql"],
                "link": f"/access-policies/releases/{row.id}",
            },
            user=user,
            db=db,
        )
        results = delivery_service.deliver(payload, chosen)
        result_dicts = [r.to_dict() for r in results.results]
        row.delivery_modes = [m.value for m in chosen]
        entry = {"at": _now().isoformat(), "by": user, "results": result_dicts,
                 "preexisting": preexisting, "live_checked": live_checked}
        if any(r.mode == DeliveryMode.INDIRECT and r.success for r in results.results):
            # What went to Git, so Git Sync All writes the same file again (releases are immutable)
            entry[GIT_SNAPSHOT_KEY] = git_snapshot_entry(entity)
        row.delivery_results = (row.delivery_results or []) + [entry]
        row.delivered_by, row.delivered_at = user, _now()

        direct = next((r for r in results.results if r.mode == DeliveryMode.DIRECT), None)
        applied_directly = direct is not None and not direct.details.get("dry_run") and not direct.details.get("skipped")
        if applied_directly:
            ok_add, ok_remove = self._succeeded_items(direct.details.get("items") or [], adds, removes)
            self._apply_to_ledger(db, row, ok_add, ok_remove, untracks, set(preexisting))
            if len(ok_add) == len(adds) and len(ok_remove) == len(removes):
                self._mark_applied(db, row, user, "applied directly via the Databricks SDK")
            else:
                row.status = R_FAILED
                self._log_timeline(db, row, f"Direct delivery partially failed: {len(ok_add)}/{len(adds)} grants, "
                                            f"{len(ok_remove)}/{len(removes)} revokes applied", user)
        elif direct is not None and direct.details.get("dry_run") and len(results.results) == 1:
            # A dry run applies nothing: the attempt stays on record, the release stays approved, the ledger is untouched.
            row.status = R_APPROVED
            self._log_timeline(db, row, f"Direct dry run (DELIVERY_DIRECT_DRY_RUN): {len(adds)} grant(s) and "
                                        f"{len(removes)} revoke(s) simulated, nothing applied", user)
        else:
            failed = [r for r in results.results if not r.success]
            row.status = R_FAILED if failed and len(failed) == len(results.results) else R_DELIVERED
            self._log_timeline(db, row, f"Delivered via {', '.join(m.value for m in chosen)} — "
                                        + ("awaiting confirmation that it was applied" if row.status == R_DELIVERED
                                           else "; ".join(r.error or "failed" for r in failed)), user)
        db.flush()
        return row

    @staticmethod
    def _succeeded_items(items: List[Dict[str, Any]], adds: List[uc.UCGrant],
                         removes: List[uc.UCGrant]) -> Tuple[List[uc.UCGrant], List[uc.UCGrant]]:
        ok: Dict[str, set] = {"grant": set(), "revoke": set()}
        for it in items:
            if not it.get("success"):
                continue
            if it["op"] in ("abac_create", "abac_drop"):
                ok["grant" if it["op"] == "abac_create" else "revoke"].add(tuple(it.get("ledger_key") or ()))
                continue
            for priv in it.get("privileges") or []:
                ok[it["op"]].add((it["principal"], it["securable_type"], it["securable_name"], priv))
        return [g for g in adds if g.key in ok["grant"]], [g for g in removes if g.key in ok["revoke"]]

    def confirm_applied(self, db: Session, release_id: str, user: Optional[str],
                        comment: Optional[str] = None) -> AccessPolicyReleaseDb:
        """A Read/Write user confirms an Indirect / Manual release was applied on the target → update the ledger.
        The route checks separation of duties first (not whoever approved or submitted it, #1775)."""
        row = self.require(db, release_id)
        if row.status != R_DELIVERED:
            raise AccessPolicyError("Only delivered releases can be confirmed as applied", 409, code="confirm_status")
        self._require_recorded_agreements(row)
        # An overtaken release still applies its adds/removes (its artifact may be live in UC), but its stale
        # plan snapshot must not refresh expiry/sources/implied: that refresh is the rollback vector.
        overtaken = self._newer_applied(db, row) is not None
        adds, removes, untracks = self._remaining(db, row)
        last = (row.delivery_results or [{}])[-1]
        self._apply_to_ledger(db, row, adds, removes, untracks, set(last.get("preexisting") or []),
                              refresh=not overtaken)
        self._mark_applied(db, row, user, "confirmed applied" + (f": {comment}" if comment else ""))
        db.flush()
        self._revoke_if_ended(db, row, user)
        return row

    def _require_recorded_agreements(self, row: AccessPolicyReleaseDb) -> None:
        """A provision must name the Agreements it ships for (#1193 review): one that records none is refused."""
        from src.controller import access_agreements

        if access_agreements.is_provisioning(row) and not row.source_policies:
            raise AccessPolicyError("This release provisions an Agreement, but records no source Agreement — discard it",
                                    409, code="agreement_not_recorded", params={"release": str(row.sequence)})

    def _require_live_agreements(self, db: Session, row: AccessPolicyReleaseDb) -> None:
        """An agreement release that grants access ships only while every Agreement it provisions is active
        (#1193 review): a retired or deprecated deal never gets (re-)delivered."""
        from src.controller import access_agreements

        if not access_agreements.is_provisioning(row):
            return
        self._require_recorded_agreements(row)
        found = access_agreements.release_agreements(db, row)
        ended = [a.name for a in found if a.status != STATUS_ACTIVE]
        if ended or len(found) < len(row.source_policies):
            raise AccessPolicyError("This release provisions an Agreement that is no longer active — discard it", 409,
                                    code="agreement_not_active", params={"names": ", ".join(ended)})

    def _revoke_if_ended(self, db: Session, row: AccessPolicyReleaseDb, user: Optional[str]) -> None:
        """A runbook confirmed after its Agreement ended: the grants are live now and tracked, so their revocation
        is queued right away (auto-approved; the next expiry sweep ships it). Access never outlives the deal."""
        from src.controller import access_agreements
        if not access_agreements.is_provisioning(row):
            return
        ended = [a for a in access_agreements.release_agreements(db, row) if a.status != STATUS_ACTIVE]
        if not ended:
            return
        queued = access_agreements.AgreementService(self.policies).prepare_releases(db, ended, user, revoke=True)
        self._log_timeline(db, row, "Confirmed after the Agreement ended — revocation queued"
                                    + (f" (release #{', #'.join(str(r.sequence) for r in queued)})" if queued else ""), user)

    def _rebase_if_stale(self, db: Session, row: AccessPolicyReleaseDb, user: Optional[str],
                         resolve_object_kind: Optional[uc.ObjectKindResolver] = None) -> None:
        """Deliver only what was approved (#1085, #1193 review).

        A policy release is recompiled against the current policies and Grant Ledger every time it's
        approved or delivered (re-delivery of a failed or delivered one included). The fresh changes ship
        only if every one of them, with its expiry, implied flag and ABAC spec, was approved; the release is
        re-based onto them. Otherwise — a source policy was deprecated or edited, the ledger moved in a way
        the approval didn't cover, the fresh compile has errors, or the stored changes no longer match the
        approval — delivery is refused: send it back to draft and recompile.
        """
        if row.release_kind != KIND_POLICY_RELEASE:
            return
        approved = row.approved_changes if row.status != R_UNDER_REVIEW else row.changes
        if approved is None:
            raise AccessPolicyError("This release has no record of what was approved — send it back to draft, "
                                    "recompile and review it again", 409, code="release_not_approved")
        if not _within(row.changes or {}, approved):
            raise AccessPolicyError("This release changed after it was approved — send it back to draft, "
                                    "recompile and review it again", 409, code="release_changed")
        # The same object-kind resolution as the reviewed compile, so a volume stays a volume.
        compiled = self.compile(db, row.target, include_deprecated=True, resolve_object_kind=resolve_object_kind)
        errors = [i for i in compiled["issues"] if i.get("severity") == "error"]
        if errors and not self._is_revocation_only(row):
            raise AccessPolicyError("The policies now compile with errors — send this release back to draft and "
                                    "recompile", 409,
                                    [odrl.Problem(i["message"], i.get("code") or "message", i.get("params")) for i in errors],
                                    code="release_has_errors")
        new = self._without_agreement_only(db, compiled["changes"])
        if not _within(new, approved):
            raise AccessPolicyError("The policies or the Grant Ledger changed since this release was approved and it "
                                    "would now ship unapproved changes — send it back to draft and recompile", 409,
                                    code="ledger_changed")
        if _change_keys(new) == _change_keys(row.changes or {}) and row.ledger_fingerprint == compiled["ledger_fingerprint"]:
            return
        # The re-base doesn't recompile: whoever last recompiled the draft stays on record (separation of duties).
        recompiler = (row.plan or {}).get("recompiled_by")
        row.plan = {**compiled["plan"], **({"recompiled_by": recompiler} if recompiler else {})}
        row.changes = new
        row.issues, row.source_policies = compiled["issues"], compiled["source_policies"]
        row.ledger_fingerprint = compiled["ledger_fingerprint"]
        self._log_timeline(db, row, f"Re-based onto the current policies and Grant Ledger (a subset of the approved "
                                    f"changes): {self._summary(row)}", user)

    def _mark_applied(self, db: Session, row: AccessPolicyReleaseDb, user: Optional[str], how: str) -> None:
        row.status, row.applied_by, row.applied_at = R_APPLIED, user, _now()
        # Only a full policy release replaces other open ones; agreement / revocation releases
        # ship their own changes and leave reviewed policy releases alone.
        supersedes = row.release_kind == KIND_POLICY_RELEASE
        for other in [] if not supersedes else (db.query(AccessPolicyReleaseDb)
                      .filter(AccessPolicyReleaseDb.target == row.target, AccessPolicyReleaseDb.id != row.id,
                              AccessPolicyReleaseDb.release_kind == KIND_POLICY_RELEASE,
                              AccessPolicyReleaseDb.status.in_(SUPERSEDABLE_STATUSES)).all()):
            other.status = R_SUPERSEDED
            self._log_timeline(db, other, f"Superseded by release #{row.sequence}", user)
        self._log_timeline(db, row, f"Release {how}", user)

    def _apply_to_ledger(self, db: Session, row: AccessPolicyReleaseDb, adds: List[uc.UCGrant],
                         removes: List[uc.UCGrant], untracks: List[uc.UCGrant], preexisting: set,
                         refresh: bool = True) -> None:
        resolved = self.resolve(db, row.target, include_deprecated=True)
        active: Dict[uc.GrantKey, AccessGrantLedgerDb] = {}
        for r in self.active_ledger(db, row.target):
            stamped = _settled(resolved, _ledger_grant(r))
            if stamped.spec != r.spec:
                r.spec = stamped.spec  # rows kept before a membership carried its NAME get it on first write
            active[stamped.key] = r
        adds = [_settled(resolved, g) for g in adds]
        removes = [_settled(resolved, g) for g in removes]
        untracks = [_settled(resolved, g) for g in untracks]
        now = _now()
        for status, grants in ((LEDGER_REVOKED, removes), (LEDGER_RELEASED, untracks)):
            for g in grants:
                r = active.pop(g.key, None)
                if r:
                    r.status, r.revoked_at, r.revoked_release_id = status, now, row.id
        for g in adds:
            if g.key in active:
                continue
            entry = AccessGrantLedgerDb(target=row.target, principal=g.principal, securable_type=g.securable_type,
                                        securable_name=g.securable_name, privilege=g.privilege, implied=g.implied,
                                        expires_at=g.expires_at, sources=g.sources, status=LEDGER_ACTIVE,
                                        preexisting="|".join(g.key) in preexisting, spec=g.spec,
                                        granted_release_id=row.id)
            db.add(entry)
            active[g.key] = entry
        if not refresh:
            refresh_items: List[Any] = []
        elif row.release_kind == KIND_POLICY_RELEASE:
            # Ledger-only refresh (expiry, provenance) for every desired grant of the reviewed state.
            refresh_items = (row.plan or {}).get("grants") or []
        else:
            # Scoped releases only touch their own expiry updates — never unreleased policy edits.
            refresh_items = (row.changes or {}).get("update") or []
        for d in refresh_items:
            g = _settled(resolved, uc.UCGrant.from_dict(d))
            r = active.get(g.key)
            if r is not None:
                r.expires_at, r.sources, r.implied = g.expires_at, g.sources, g.implied
        db.flush()

    # ------------------------------------------------------------ expiry (GDPR)

    def expired_grants(self, db: Session, target: str, now: Optional[datetime] = None) -> List[AccessGrantLedgerDb]:
        now = now or _now()
        return [r for r in self.active_ledger(db, target)
                if (exp := uc.parse_iso(r.expires_at)) is not None and exp <= now]

    @staticmethod
    def _revokes_only(row: AccessPolicyReleaseDb) -> bool:
        """A release that only takes access away (a revocation, or an agreement release ending a grant)."""
        ch = row.changes or {}
        return bool(ch.get("remove") or ch.get("untrack")) and not ch.get("add")

    def _deliver_isolated(self, db: Session, release_id: str, user: Optional[str],
                          delivery_service: Any) -> Optional[AccessPolicyReleaseDb]:
        """Deliver one revocation in its own savepoint: if it raises, it's recorded as ``failed`` (its grants stay
        active in the ledger, so the next sweep retries them) and the sweep carries on with the others."""
        try:
            with db.begin_nested():
                return self.deliver(db, release_id, user, delivery_service)
        except Exception as e:
            logger.error("Revocation release %s failed: %s", release_id, e, exc_info=True)
            row = db.get(AccessPolicyReleaseDb, release_id)
            if row is not None:
                row.status = R_FAILED
                self._log_timeline(db, row, "Revocation failed — its grants stay tracked as active and the next "
                                            "expiry sweep retries it", user)
                db.flush()
            return row

    def _orphaned_grants(self, db: Session, target: str, delivery_service: Any = None) -> List[AccessGrantLedgerDb]:
        """Ledger grants that only retired Agreements justify, that no live policy wants and that no open revocation
        covers: what a lost revocation task (or a crash) left behind (#1193 review). A grant a policy also wants is left
        alone: the fresh compile decides that, and a grant the ledger can't tie to a live source is only ever revoked
        when nothing compiles it."""
        retired = {uid for (uid,) in db.query(AccessPolicyDb.uid).filter(
            AccessPolicyDb.policy_type == "Agreement", AccessPolicyDb.status == STATUS_RETIRED)}
        if not retired:
            return []
        candidates = [r for r in self.active_ledger(db, target)
                      if r.sources and all(s.get("policy_uid") in retired for s in r.sources)]
        if not candidates:
            return []
        from src.controller.access_agreements import object_kind_resolver
        resolved = self.resolve(db, target, include_deprecated=True)
        # Without the resolver a volume is keyed as a table here, never matches its ledger row, and gets revoked.
        wanted = {_settled(resolved, uc.UCGrant.from_dict(d)).key for d in self.compile(
            db, target, include_deprecated=True,
            resolve_object_kind=object_kind_resolver(db, delivery_service))["plan"]["grants"]}
        return [r for r in candidates if _settled(resolved, _ledger_grant(r)).key not in wanted]

    def _due_revocations(self, db: Session, target: str, now: datetime,
                         delivery_service: Any = None) -> List[AccessGrantLedgerDb]:
        """Ledger grants to revoke: expired ones, and the orphans of ended Agreements (each grant once)."""
        resolved = self.resolve(db, target, include_deprecated=True)
        due = self.expired_grants(db, target, now)
        seen = {_settled(resolved, _ledger_grant(r)).key for r in due}
        try:
            orphans = self._orphaned_grants(db, target, delivery_service)
        except Exception:  # #1193 review: a failing orphan check must never skip the expiry revocations
            logger.exception("Orphan check failed for target %s: skipping its orphans, expired grants still ship", target)
            orphans = []
        return due + [r for r in orphans if _settled(resolved, _ledger_grant(r)).key not in seen]

    def revoke_expired(self, db: Session, target: str, user: Optional[str], delivery_service: Any,
                       now: Optional[datetime] = None) -> Optional[AccessPolicyReleaseDb]:
        """Ship a revocation release for every expired ledger grant, and for every grant an ended Agreement left behind
        (auto-approved: revocation is mandatory).

        Also, each sweep: retries every open revocation (oldest first, failures isolated, capped) and
        re-delivers agreement provisions stuck in approved / failed (not in flight, Agreement still active).
        Never returns early: newly expired grants always get their own release.
        """
        resolved = self.resolve(db, target, include_deprecated=True)
        now = now or _now()
        open_revocations = (db.query(AccessPolicyReleaseDb)
                            .filter(AccessPolicyReleaseDb.target == target,
                                    # Agreement revocations awaiting confirmation cover grants too.
                                    AccessPolicyReleaseDb.release_kind.in_((KIND_REVOCATION, KIND_AGREEMENT)),
                                    AccessPolicyReleaseDb.status.in_((R_APPROVED, R_DELIVERED, R_FAILED)))
                            .order_by(AccessPolicyReleaseDb.sequence.asc()).all())
        # A revocation a newer applied policy release overtook is stale: never retried, and its still-expired
        # grants ship in a fresh revocation below.
        open_revocations = [r for r in open_revocations if self._newer_applied(db, r) is None]
        # A failed or undelivered revocation is retried even when nothing new expired (a revoked Agreement's
        # grant never expires); an update-only agreement revocation counts too (gap C5).
        retries = [r for r in open_revocations
                   if _is_revocation(r) and r.status in (R_APPROVED, R_FAILED) and not is_in_flight(r.id)]
        # Each budget is its own: failing revocations must not starve stuck provision recovery.
        stuck = self._stuck_provisions(db, target, now)
        retries, stuck = retries[:SWEEP_RETRY_LIMIT], stuck[:SWEEP_RETRY_LIMIT]
        # An Agreement whose grant ended but whose retirement failed is retired first: its grants are orphans below.
        from src.controller.access_agreements import retire_ended_agreements
        retire_ended_agreements(db, user)
        due = self._due_revocations(db, target, now, delivery_service)
        if not (retries or stuck or due):
            return None
        # Validate delivery before writing anything, so a misconfiguration leaves no orphaned release.
        self._delivery_modes(delivery_service, None, resolved.delivery_modes, resolved.adapter)
        last: Optional[AccessPolicyReleaseDb] = None
        for r in retries:
            last = self._attempt(db, r.id, user, delivery_service) or last
        for r in stuck:
            last = self._recover_provision(db, r, user, delivery_service) or last
        due = self._due_revocations(db, target, now, delivery_service)
        if not due:
            return last
        # Grants already in a delivered revocation awaiting confirmation aren't shipped twice,
        # but grants that expired since get a release of their own.
        pending = {_settled(resolved, uc.UCGrant.from_dict(g)).key
                   for r in open_revocations
                   for g in (r.changes or {}).get("remove", []) + (r.changes or {}).get("untrack", [])}
        due = [r for r in due if _settled(resolved, _ledger_grant(r)).key not in pending]
        if not due:
            return last or (open_revocations[-1] if open_revocations else None)
        tracked = [_settled(resolved, _ledger_grant(r)) for r in self.active_ledger(db, target)]
        due_keys = {_settled(resolved, _ledger_grant(r)).key for r in due}
        remaining = [g for g in tracked if g.key not in due_keys]
        gone = sorted((g for g in tracked if g.key in due_keys), key=lambda g: g.key)
        diff = uc.GrantDiff(remove=[g for g in gone if not g.preexisting], untrack=[g for g in gone if g.preexisting])
        changes = diff.to_dict()
        changes["sql"] = resolved.adapter.render_sql(diff)
        row = AccessPolicyReleaseDb(
            target=target, release_kind=KIND_REVOCATION, status=R_APPROVED,
            notes=f"Automatic revocation of {len(due)} grant(s): expired, or left behind by an ended Agreement",
            plan={"grants": [g.to_dict() for g in remaining]}, changes=changes, issues=[],
            source_policies=[], ledger_fingerprint=self._fingerprint(db, target),
            created_by=user, submitted_by=user, approved_by=user,
        )
        self._insert(db, row)
        self._log_timeline(db, row, f"Revocation release #{row.sequence} created for {len(due)} grant(s) "
                                    "(expired, or left behind by an ended Agreement)", user)
        return self._deliver_isolated(db, row.id, user, delivery_service)

    def _attempt(self, db: Session, release_id: str, user: Optional[str], delivery_service: Any) -> Optional[AccessPolicyReleaseDb]:
        """Deliver one release in a savepoint: a failure is logged and isolated from the rest of the sweep."""
        try:
            with db.begin_nested():
                return self.deliver(db, release_id, user, delivery_service)
        except ProvisionOutOfDateError as e:
            # Out of date never clears on a retry: discarded, so it stops holding one of the sweep's retry slots (#1193).
            logger.warning("Sweep discarded out-of-date release %s: %s", release_id, e)
            row = db.get(AccessPolicyReleaseDb, release_id)
            if row is not None and row.status in DELIVERABLE_STATUSES:
                row.status = R_DISCARDED
                self._log_timeline(db, row, f"Discarded: {e}", user)
                db.flush()
            return None
        except Exception as e:
            logger.warning("Sweep could not deliver release %s: %s", release_id, e)
            return None

    def _stuck_provisions(self, db: Session, target: str, now: datetime) -> List[AccessPolicyReleaseDb]:
        cutoff = now - STUCK_AFTER
        rows = (db.query(AccessPolicyReleaseDb)
                .filter(AccessPolicyReleaseDb.target == target,
                        AccessPolicyReleaseDb.release_kind == KIND_AGREEMENT,
                        AccessPolicyReleaseDb.status.in_((R_APPROVED, R_FAILED)))
                .order_by(AccessPolicyReleaseDb.sequence.asc()).all())
        out = []
        for r in rows:
            created = r.created_at if r.created_at is None or r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)
            if not _is_revocation(r) and not is_in_flight(r.id) and (created is None or created <= cutoff):
                out.append(r)
        return out

    def _recover_provision(self, db: Session, row: AccessPolicyReleaseDb, user: Optional[str],
                           delivery_service: Any) -> Optional[AccessPolicyReleaseDb]:
        """Re-deliver a provision whose worker never finished (redeploy). Discard it once its Agreement ended."""
        from src.controller.access_policies_manager import STATUS_ACTIVE
        agreements = [db.get(AccessPolicyDb, s.get("id")) for s in row.source_policies or []]
        if not agreements or any(a is None or a.status != STATUS_ACTIVE for a in agreements):
            row.status = R_DISCARDED
            self._log_timeline(db, row, "Discarded: its Agreement has ended — the grant is retired and its "
                                        "revocation ships on its own", user)
            db.flush()
            return None
        logger.info("Sweep re-delivering stuck agreement provision release %s", row.id)
        return self._attempt(db, row.id, user, delivery_service)

    # ------------------------------------------------------------ live state

    def live_diff(self, db: Session, release_id: str, get_grants: Callable[[str, str], Dict[str, Any]],
                  get_policies: Optional[Callable[[str, str], Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Report-only comparison of the release's desired grants with live UC grants.

        ``get_policies`` (ABAC) lists the live policies per securable; an ABAC ledger row with no live
        policy of that name is drift (``abac_missing``). A changed policy body isn't compared.
        """
        row = self.require(db, release_id)
        adapter = self.resolve(db, row.target, include_deprecated=True).adapter
        if pt.CAP_READ_GRANTS not in adapter.capabilities:
            raise AccessPolicyError(f"Live grants can't be read from {adapter.label} yet", 409,
                                    code="live_grants_unreadable", params={"system": adapter.label})
        desired = [uc.UCGrant.from_dict(d) for d in (row.plan or {}).get("grants") or []]
        managed = [_ledger_grant(r) for r in self.active_ledger(db, row.target)]
        securables = sorted({(g.securable_type, g.securable_name) for g in desired + managed
                             if g.securable_type != uc.ABAC_POLICY})
        truncated = len(securables) > LIVE_DIFF_MAX_SECURABLES
        live: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        errors: List[str] = []
        for (stype, sname), res in uc.read_live_grants(securables[:LIVE_DIFF_MAX_SECURABLES], get_grants).items():
            if res.get("success"):
                live[(stype, sname)] = res.get("grants") or []
            else:
                errors.append(f"{stype} {sname}: {res.get('error') or 'unreadable'}")
        checked = set(live)
        report = uc.live_diff([g for g in managed if (g.securable_type, g.securable_name) in checked],
                              [g for g in desired if (g.securable_type, g.securable_name) in checked], live)
        abac = sum(1 for g in desired + managed if g.securable_type == uc.ABAC_POLICY)
        abac_missing: List[Dict[str, str]] = []
        abac_unknown = 0  # ABAC rows not verified (unreadable or beyond the cap): the release isn't in sync
        if get_policies:
            abac_specs = [g.spec for g in managed if g.securable_type == uc.ABAC_POLICY and g.spec]
            targets = sorted({(sp["on_securable_type"], sp["on_securable_fullname"]) for sp in abac_specs})
            truncated = truncated or len(targets) > LIVE_DIFF_MAX_SECURABLES
            live_policies = uc.read_live_grants(targets[:LIVE_DIFF_MAX_SECURABLES], get_policies)
            for (stype, sname), res in live_policies.items():
                if not res.get("success"):
                    errors.append(f"{stype} {sname}: ABAC policies {res.get('error') or 'unreadable'}")
            for sp in abac_specs:
                key = (sp["on_securable_type"], sp["on_securable_fullname"])
                res = live_policies.get(key)
                if res is None or not res.get("success"):
                    abac_unknown += 1
                elif sp["name"] not in set(res.get("policies") or []):
                    abac_missing.append({"name": sp["name"], "on_securable_type": sp["on_securable_type"],
                                         "on_securable_fullname": sp["on_securable_fullname"]})
        report["abac_missing"] = abac_missing
        report["abac_unverified"] = abac_unknown
        report["in_sync"] = report["in_sync"] and not abac_missing and not abac_unknown
        report.update({"checked_at": _now().isoformat(), "securables_checked": len(checked),
                       "truncated": truncated, "errors": errors[:50], "error_count": len(errors),
                       "abac_unchecked": abac})
        # What wasn't read (an error, past the cap, or ABAC policies, which live grants don't show) isn't known to be
        # in sync: never report it as such (Isaac review).
        report["partial"] = bool(errors) or truncated or bool(abac)
        if report["partial"]:
            report["in_sync"] = False
        row.live_diff = report
        db.flush()
        return report

    # ------------------------------------------------------------ drift (report only)

    def reconcile(self, db: Session, target: str, grant_manager: Any, user: Optional[str], *,
                  max_securables: int = RECONCILE_MAX_SECURABLES) -> AccessDriftReportDb:
        """Compare the target's Grant Ledger with live grants and store a drift report. Changes nothing.

        Drift is reported, never fixed (Lars, 2026-10-17): a missing grant may have been revoked on
        purpose, an unmanaged one granted by another process. Admins are notified when it changes.

        * ``missing`` — tracked by Ontos, not on the platform.
        * ``unmanaged`` — on a securable Ontos grants on explicitly, for a principal Ontos doesn't
          track there. Parents that only carry implied USE / USAGE grants are skipped: shared
          catalogs and schemas always have grants of their own.
        * ``partial`` — some securables couldn't be read (or the check was truncated): never "in sync".
        """
        resolved = self.resolve(db, target, include_deprecated=True)
        reader = resolved.adapter.grant_reader(grant_manager)
        if pt.CAP_READ_GRANTS not in resolved.adapter.capabilities or reader is None:
            raise AccessPolicyError(f"Live grants can't be read from {resolved.adapter.label} yet", 409,
                                    code="live_grants_unreadable", params={"system": resolved.adapter.label})
        ledger = self.active_ledger(db, target)
        managed = [_ledger_grant(r) for r in ledger if r.securable_type != uc.ABAC_POLICY]
        # ABAC rows aren't read back, so they are unchecked: never reported as in sync (#1247 review).
        unchecked = len(ledger) - len(managed)
        securables = sorted({(g.securable_type, g.securable_name) for g in managed})
        live: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        errors: List[str] = []
        for (stype, sname), res in uc.read_live_grants(securables[:max_securables], reader).items():
            if res.get("success"):
                live[(stype, sname)] = res.get("grants") or []
            else:
                errors.append(f"{stype} {sname}: {res.get('error') or 'unreadable'}")
        checked = [g for g in managed if (g.securable_type, g.securable_name) in live]
        diff = uc.live_diff(checked, checked, live)
        leaves = {(g.securable_type, g.securable_name) for g in checked if not g.implied}
        unmanaged = [u for u in diff["unmanaged"] if (u["securable_type"], u["securable_name"]) in leaves]
        truncated = len(securables) > max_securables
        report = {"missing": diff["missing"], "unmanaged": unmanaged, "securables_checked": len(live),
                  "securables_tracked": len(securables), "truncated": truncated, "errors": errors[:50],
                  "unchecked": unchecked}
        report["fingerprint"] = hashlib.sha256(json.dumps(
            [diff["missing"], unmanaged], sort_keys=True).encode()).hexdigest()
        counts = {"missing": len(diff["missing"]), "unmanaged": len(unmanaged), "tracked": len(managed),
                  "errors": len(errors), "unchecked": unchecked}
        if errors and not live:
            status = "error"
        elif counts["missing"] or counts["unmanaged"]:
            status = "drift"
        elif errors or truncated or unchecked:
            status = "partial"
        else:
            status = "in_sync"
        previous = (db.query(AccessDriftReportDb).filter(AccessDriftReportDb.target == target)
                    .order_by(AccessDriftReportDb.checked_at.desc()).first())
        row = AccessDriftReportDb(target=target, status=status, checked_by=user, counts=counts, report=report,
                                  checked_at=_now())
        db.add(row)
        db.flush()
        # Notify on what changed — the drift itself (fingerprint) or the status — not on ledger growth.
        changed = previous is None or previous.status != status or \
            (previous.report or {}).get("fingerprint") != report["fingerprint"]
        if status != "in_sync" and changed:
            self._notify_drift(db, resolved, row)
        return row

    @staticmethod
    def _notify_drift(db: Session, target: pt.ResolvedTarget, row: AccessDriftReportDb) -> None:
        """Best-effort admin notification (savepoint: never touches the caller's transaction)."""
        try:
            import uuid

            from src.models.notifications import Notification, NotificationType
            from src.repositories.notification_repository import notification_repo
            c = row.counts or {}
            what = {
                "drift": f"{c.get('missing', 0)} tracked grant(s) missing, {c.get('unmanaged', 0)} unmanaged",
                "partial": f"only partly checked ({c.get('errors', 0)} securables unreadable)",
            }.get(row.status, f"live grants could not be read ({c.get('errors', 0)} errors)")
            with db.begin_nested():
                notification_repo.create(db, obj_in=Notification(
                    id=str(uuid.uuid4()), type=NotificationType.WARNING,
                    title=f"Access drift on {target.label}",
                    description=f"Target '{target.key}': {what}. Report only — nothing was changed.",
                    link="/access-policies?tab=targets", recipient="Admin",
                    created_at=_now().replace(tzinfo=None), read=False, can_delete=True,
                ))
        except Exception as e:  # pragma: no cover - notification is best-effort
            logger.warning("Could not notify about drift on %s: %s", target.key, e)

    def drift_reports(self, db: Session, target: Optional[str] = None, limit: int = 50) -> List[AccessDriftReportDb]:
        q = db.query(AccessDriftReportDb)
        if target:
            q = q.filter(AccessDriftReportDb.target == target)
        return q.order_by(AccessDriftReportDb.checked_at.desc()).limit(limit).all()

    @staticmethod
    def drift_report(db: Session, report_id: str) -> AccessDriftReportDb:
        row = db.get(AccessDriftReportDb, report_id)
        if row is None:
            raise AccessPolicyError("Drift report not found", 404, code="drift_not_found")
        return row

    @staticmethod
    def drift_to_dict(row: AccessDriftReportDb, *, full: bool = False) -> Dict[str, Any]:
        out = {"id": row.id, "target": row.target, "status": row.status, "checked_at": row.checked_at,
               "checked_by": row.checked_by, "counts": row.counts or {}}
        if full:
            out["report"] = row.report or {}
        return out

    def due_targets(self, db: Session, keys: Optional[List[str]] = None,
                    now: Optional[datetime] = None) -> List[pt.ResolvedTarget]:
        """Readable targets to reconcile now: the named ones, or those whose cron fired since their last report."""
        now = now or _now()
        out = []
        for t in self.targets(db, include_deprecated=True):
            if pt.CAP_READ_GRANTS not in t.adapter.capabilities:
                continue
            if keys:
                if t.key in keys:
                    out.append(t)
                continue
            if not t.reconcile_schedule or pt.cron_problem(t.reconcile_schedule):
                continue
            last = self.drift_reports(db, t.key, 1)
            if pt.cron_due(t.reconcile_schedule, last[0].checked_at if last else None, now):
                out.append(t)
        return out

    def reconcile_scheduled(self, db: Session, grant_manager: Any, user: Optional[str],
                            keys: Optional[List[str]] = None, now: Optional[datetime] = None) -> List[AccessDriftReportDb]:
        """The job's entry point. Each target is isolated: one failing never loses the others' reports."""
        out = []
        for t in self.due_targets(db, keys, now):
            try:
                with db.begin_nested():
                    out.append(self.reconcile(db, t.key, grant_manager, user))
            except Exception as e:
                logger.error("Drift reconcile of %s failed: %s", t.key, e, exc_info=True)
                row = AccessDriftReportDb(target=t.key, status="error", checked_by=user, checked_at=_now(),
                                          counts={"errors": 1}, report={"errors": [type(e).__name__]})
                db.add(row)
                db.flush()
                out.append(row)
        return out

    # ------------------------------------------------------------ read model

    def list(self, db: Session, target: Optional[str] = None, status: Optional[str] = None) -> List[AccessPolicyReleaseDb]:
        q = db.query(AccessPolicyReleaseDb)
        if target:
            q = q.filter(AccessPolicyReleaseDb.target == target)
        if status:
            q = q.filter(AccessPolicyReleaseDb.status == status)
        return q.order_by(AccessPolicyReleaseDb.target, AccessPolicyReleaseDb.sequence.desc()).all()

    def ledger(self, db: Session, target: Optional[str] = None, status: Optional[str] = LEDGER_ACTIVE,
               principal: Optional[str] = None) -> List[Dict[str, Any]]:
        q = db.query(AccessGrantLedgerDb)
        if target:
            q = q.filter(AccessGrantLedgerDb.target == target)
        if status:
            q = q.filter(AccessGrantLedgerDb.status == status)
        if principal:
            q = q.filter(func.lower(AccessGrantLedgerDb.principal) == principal.strip().lower())
        now = _now()
        out = []
        for r in q.order_by(AccessGrantLedgerDb.securable_name, AccessGrantLedgerDb.principal,
                            AccessGrantLedgerDb.privilege).all():
            exp = uc.parse_iso(r.expires_at)
            out.append({
                "id": r.id, "target": r.target, "principal": r.principal, "securable_type": r.securable_type,
                "securable_name": r.securable_name, "privilege": r.privilege, "implied": bool(r.implied),
                "expires_at": r.expires_at, "expired": bool(exp and exp <= now), "sources": r.sources or [],
                "preexisting": bool(r.preexisting),
                "legal_basis": r.legal_basis, "status": r.status,
                "granted_release_id": r.granted_release_id, "revoked_release_id": r.revoked_release_id,
                "granted_at": r.granted_at, "revoked_at": r.revoked_at,
            })
        return out

    def to_read_dict(self, row: AccessPolicyReleaseDb) -> Dict[str, Any]:
        ch = row.changes or {}
        issues = row.issues or []
        return {
            "id": row.id, "entity_type": ENTITY_TYPE_RELEASE, "target": row.target, "sequence": row.sequence,
            "name": f"{row.target.upper()} release #{row.sequence}",
            "release_kind": row.release_kind, "status": row.status, "notes": row.notes,
            "allowed_transitions": list(RELEASE_TRANSITIONS.get(row.status, ())),
            "deliverable": row.status in DELIVERABLE_STATUSES,
            "confirmable": row.status == R_DELIVERED,
            "counts": {"add": len(ch.get("add") or []), "remove": len(ch.get("remove") or []),
                       "update": len(ch.get("update") or []), "untrack": len(ch.get("untrack") or []),
                       "unchanged": ch.get("unchanged", 0),
                       "grants": len((row.plan or {}).get("grants") or []),
                       "gated": len((row.plan or {}).get("gated") or []),
                       "errors": sum(1 for i in issues if i.get("severity") == "error"),
                       "warnings": sum(1 for i in issues if i.get("severity") == "warning")},
            "plan": row.plan or {}, "changes": ch, "issues": issues,
            "source_policies": row.source_policies or [],
            "delivery_modes": row.delivery_modes or [], "delivery_results": row.delivery_results or [],
            "live_diff": row.live_diff,
            "created_by": row.created_by, "submitted_by": row.submitted_by, "approved_by": row.approved_by,
            "delivered_by": row.delivered_by, "delivered_at": row.delivered_at,
            "applied_by": row.applied_by, "applied_at": row.applied_at,
            "created_at": row.created_at, "updated_at": row.updated_at,
        }


def _is_not_found(exc: Exception) -> bool:
    if any(c.__name__ == "NotFound" for c in type(exc).__mro__):
        return True
    msg = str(exc)
    return "RESOURCE_DOES_NOT_EXIST" in msg or "does not exist" in msg


class UCSecurableResolver:
    """Workspace-backed UC lookups for one compile: name → object kind, plus existence checks.

    Callable as the ``ObjectKindResolver`` (3-part names → table / volume / function / model,
    defaulting to table). ``check(name)`` returns ``(severity, message, params)`` when a catalog,
    schema or object can't be confirmed to exist, else None. Results are cached per instance.
    """

    def __init__(self, ws: Any):
        self._ws = ws
        self._kinds: Dict[str, Optional[str]] = {}
        self._problems: Dict[str, Optional[Tuple[str, str, Dict[str, Any]]]] = {}

    def __call__(self, name: str) -> Optional[str]:
        if name not in self._kinds:
            self._probe_object(name)
        return self._kinds[name]

    def check(self, name: str) -> Optional[Tuple[str, str, Dict[str, Any]]]:
        if name not in self._problems:
            depth = len(name.split("."))
            if depth == 1:
                self._probe_container(name, uc.KIND_CATALOG, lambda: self._ws.catalogs.get(name))
            elif depth == 2:
                self._probe_container(name, uc.KIND_SCHEMA, lambda: self._ws.schemas.get(name))
            else:
                self._probe_object(name)
        return self._problems[name]

    def _probe_container(self, name: str, kind: str, fetch: Callable[[], Any]) -> None:
        try:
            fetch()
            self._problems[name] = None
        except Exception as e:
            self._problems[name] = _securable_problem(kind, name, [e])

    def _probe_object(self, name: str) -> None:
        ws = self._ws
        kind: Optional[str] = None
        errors: List[Exception] = []
        for k, fn in ((uc.KIND_TABLE, lambda: ws.tables.get(name)),
                      (uc.KIND_VOLUME, lambda: ws.volumes.read(name)),
                      (uc.KIND_FUNCTION, lambda: ws.functions.get(name)),
                      (uc.KIND_MODEL, lambda: ws.registered_models.get(name))):
            try:
                fn()
                kind = k
                break
            except Exception as e:
                errors.append(e)
        self._kinds[name] = kind
        self._problems[name] = None if kind else _securable_problem("object", name, errors)


def _securable_problem(kind: str, name: str, errors: List[Exception]) -> Tuple[str, str, Dict[str, Any]]:
    if all(_is_not_found(e) for e in errors):
        return (SEVERITY_ERROR, f"{kind} {name} does not exist in Unity Catalog", {"kind": kind, "name": name})
    cause = next(type(e).__name__ for e in errors if not _is_not_found(e))
    return (SEVERITY_WARNING, f"could not verify that {kind} {name} exists ({cause})",
            {"kind": kind, "name": name, "cause": cause})


def uc_object_kind_resolver(ws: Any) -> uc.ObjectKindResolver:
    """Resolve 3-part UC names to table / volume / function / model via the SDK (cached; defaults to table)."""
    return UCSecurableResolver(ws)

