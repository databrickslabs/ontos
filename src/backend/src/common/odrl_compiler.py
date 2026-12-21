"""Compile active ODRL Access Policies into a platform-neutral Entitlement IR.

Pure module (no DB, no I/O), like :mod:`src.common.odrl`. The manager resolves
stored policies / Audiences / Asset Collections and hands plain dicts in; target
adapters (``src.common.uc_policy_adapter``) turn the IR into platform artifacts.

What the IR can express is deliberately narrow — static, unconditional (or
time-bound) grants of an action on a concrete securable to a concrete principal.
Everything else is never silently widened into a grant:

* **Gated** permissions — duties, workflow operands (``purpose``), action
  refinements, ABAC-only operands, refined asset collections — are not compiled
  into grants. They are listed in :attr:`EntitlementPlan.gated` with the reason;
  Agreements (Phase 3) or ABAC adapters pick them up.
* **Prohibitions** subtract from permissions (any deny wins across policies; a
  policy's own conflict strategy decides within it). Targets platforms have no
  DENY, so a prohibition that only *partially* overlaps a grant (narrower
  securable, narrower action, user vs. group) can't be enforced by removing the
  grant — that is a blocking ``error`` the author must resolve.
* **Inexact** party/asset sets (unresolvable references, refinements that need a
  directory or asset metadata) shrink permissions and block releases when they
  appear in prohibitions (fail closed).
* **Refined party sets with a missing attribute**: a prohibition still denies the
  member (reported as ``prohibition_missing_operand``, naming the attributes); a
  permission never grants it. A refinement-only prohibition is decided for every user
  and SP the grants could reach, not only the directory's members; a group grant it
  overlaps stays inexact (blocking).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from src.common import odrl

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

GATE_WORKFLOW = "workflow"
GATE_ABAC = "abac"
GATE_UNSUPPORTED = "unsupported"

EVERYONE = "everyone"

# Party operands a static RBAC compile can resolve itself (groups) vs. via the
# principal directory (per-principal attributes).
_GROUP_OPERAND = "ontos:group"
_GROUP_OPERATORS = ("eq", "isAnyOf")

# Why a rule with no assignee resolves to nobody. The compiler reports it under its own codes
# (assignee_missing, prohibition_no_assignee), not as an inexact party.
NO_ASSIGNEE = "no assignee"


@dataclass(frozen=True)
class RuleRef:
    """Where an IR element came from."""
    policy_uid: str
    policy_id: Optional[str]
    policy_name: str
    policy_version: Optional[str]
    rule_kind: str
    rule_index: int
    rule_uid: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}

    def label(self) -> str:
        return f"{self.policy_name} {self.rule_kind} #{self.rule_index + 1}"


@dataclass
class CompileIssue:
    severity: str
    code: str
    message: str  # English fallback; clients translate ``code`` with ``params``
    source: Optional[RuleRef] = None
    params: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"severity": self.severity, "code": self.code, "message": self.message,
                               "params": dict(self.params)}
        if self.source:
            out["source"] = self.source.to_dict()
        return out


@dataclass
class Entitlement:
    """One atomic grant: ``principal`` may perform ``action`` on ``securable``."""
    principal: str  # typed: user:<email> | group:<name> | sp:<id> | everyone
    action: str
    securable: str  # target-native ref, e.g. uc:main.sales.orders
    expires_at: Optional[str] = None  # ISO 8601 (from dateTime lt/lteq)
    advisories: List[str] = field(default_factory=list)
    source: Optional[RuleRef] = None
    # Region a row filter restricts this grant to (spatial permission under the ABAC strategy).
    row_filter: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"principal": self.principal, "action": self.action, "securable": self.securable,
                               "expires_at": self.expires_at, "enforcement": odrl.ENFORCEMENT_PLATFORM}
        if self.advisories:
            out["advisories"] = list(self.advisories)
        if self.source:
            out["source"] = self.source.to_dict()
        return out


@dataclass
class GatedRule:
    """A permission that is not compiled into grants, and why."""
    source: RuleRef
    gate: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {"source": self.source.to_dict(), "gate": self.gate, "reason": self.reason}


@dataclass(frozen=True)
class AbacConfig:
    """Which attribute-based constructs the target can enforce (UC ABAC row filters / column masks).

    A strategy is enabled only when its UDF is configured: the function's signature and return
    types depend on the customer's columns, so Ontos never guesses one.
    """
    mask_function: Optional[str] = None  # catalog.schema.fn(col) -> masked value
    row_filter_function: Optional[str] = None  # catalog.schema.fn(col, value) -> BOOLEAN
    spatial_tag: str = "region"  # governed column tag carrying the region for ``spatial``
    # table full name -> True if it has a column carrying ``spatial_tag`` (None = can't tell).
    # A row filter only restricts tables with such a column, so without a confirmed column the
    # permission stays gated (fail closed) instead of becoming an unfiltered grant.
    has_tagged_column: Optional[Callable[[str, str], Optional[bool]]] = field(default=None, compare=False)


@dataclass
class AbacRule:
    """A content restriction the platform enforces at query time."""
    kind: str  # column_mask | row_filter
    principals: List[str]  # typed principals the policy applies TO
    securables: List[str]  # uc refs the policy is attached ON
    tag_key: str
    tag_value: Optional[str] = None
    value: Optional[str] = None  # row filter: the allowed value (e.g. the region)
    source: Optional[RuleRef] = None
    conflict: str = "prohibit"  # the source policy's conflict strategy

    def to_dict(self) -> Dict[str, Any]:
        out = {"kind": self.kind, "principals": list(self.principals), "securables": list(self.securables),
               "tag_key": self.tag_key, "tag_value": self.tag_value, "value": self.value,
               "enforcement": odrl.ENFORCEMENT_PLATFORM}
        if self.source:
            out["source"] = self.source.to_dict()
        return out


@dataclass
class EntitlementPlan:
    entitlements: List[Entitlement] = field(default_factory=list)
    abac: List[AbacRule] = field(default_factory=list)
    gated: List[GatedRule] = field(default_factory=list)
    obligations: List[Dict[str, Any]] = field(default_factory=list)
    issues: List[CompileIssue] = field(default_factory=list)
    # Securables of other platforms this compile skipped (see ``compile_policies(owns=...)``).
    elsewhere: Set[str] = field(default_factory=set)
    compiled_at: str = ""

    @property
    def has_errors(self) -> bool:
        return any(i.severity == SEVERITY_ERROR for i in self.issues)

    def issue(self, severity: str, code: str, message: str, source: Optional[RuleRef] = None, *,
              params: Optional[Dict[str, Any]] = None) -> None:
        self.issues.append(CompileIssue(severity, code, message, source, dict(params or {})))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "compiled_at": self.compiled_at,
            "entitlements": [e.to_dict() for e in self.entitlements],
            "abac": [a.to_dict() for a in self.abac],
            "gated": [g.to_dict() for g in self.gated],
            "obligations": list(self.obligations),
            "issues": [i.to_dict() for i in self.issues],
        }


@dataclass
class PolicyInput:
    """An active policy, inheritance already resolved by the caller."""
    doc: Dict[str, Any]
    id: Optional[str] = None
    name: str = ""
    version: Optional[str] = None
    # Policy-level duty actions recorded as fulfilled on this policy (Agreements): admin duties.
    fulfilled_duties: Set[str] = field(default_factory=set)
    # Party-keyed fulfilments: (action, "user:<email>") for acknowledgeTerms, attribute, inform (#1195).
    fulfilled_parties: Set[Tuple[str, str]] = field(default_factory=set)


# A principal directory enumerates known principals with their attributes, for
# Audiences refined by principal attributes (v1: Ontos Business Roles).
PrincipalDirectory = Callable[[], Iterable[Tuple[str, Dict[str, List[str]]]]]


# --------------------------------------------------------------- party sets

# Why a rule with no assignee resolves to nobody (#1085 review). The compiler reports it under its own
# codes (assignee_missing, prohibition_no_assignee), not as an inexact party.
NO_ASSIGNEE = "no assignee"


@dataclass
class PartySet:
    principals: Set[str] = field(default_factory=set)
    everyone: bool = False
    # Why the set is not exact (only a subset could be determined); None = exact.
    inexact: Optional[str] = None
    # Principal refs with a blank name (group:): an error, never a grant to an empty role.
    malformed: Set[str] = field(default_factory=set)
    # Principal -> refinement attributes with no usable value, for members a prohibition includes anyway (fail closed).
    missing: Dict[str, Set[str]] = field(default_factory=dict)
    # Refinement constraints of a prohibition with no explicit members: decided per principal in compile_policies,
    # against every principal a grant could reach (directory members and directly granted users / SPs).
    pending: List[Dict[str, Any]] = field(default_factory=list)


def typed_principal(ref: str) -> str:
    """``user:``/``mailto:``/``sp:``/``group:`` refs keep their kind; bare refs are users if they look like an email.

    User emails are lower-cased; group / SP names keep their case for display."""
    s = (ref or "").strip()
    low = s.lower()
    if low.startswith("mailto:"):
        return "user:" + low[len("mailto:"):]
    if low.startswith("user:"):
        return low  # Emails are case-insensitive.
    for prefix in ("sp:", "group:"):
        if low.startswith(prefix):
            return prefix + s[len(prefix):]
    return ("user:" + low) if "@" in s else ("group:" + s)


def principal_key(typed: str) -> str:
    """Comparison key: principals match case-insensitively (UC resolves them that way)."""
    return typed.lower()


def _split_party_refinement(refinement: List[Dict[str, Any]]) -> Tuple[Optional[Set[str]], List[Dict[str, Any]], bool]:
    """→ (groups required by ``ontos:group eq/isAnyOf``, other constraints, has_unsupported_group_constraint)."""
    groups: Optional[Set[str]] = None
    others: List[Dict[str, Any]] = []
    unsupported = False
    for c in refinement or []:
        if not c.get("logical") and c.get("leftOperand") == _GROUP_OPERAND:
            if c.get("operator") in _GROUP_OPERATORS:
                vals = {str(v) for v in odrl._as_list(c.get("rightOperand")) if str(v).strip()}
                if not vals:
                    # A blank operand is unknown, not "no groups": can't be expanded, so it fails closed.
                    unsupported = True
                    continue
                groups = vals if groups is None else groups & vals
            else:
                unsupported = True
        else:
            others.append(c)
    return groups, others, unsupported


class _Parties:
    def __init__(self, audiences: Dict[str, odrl.CollectionDef], directory: Optional[PrincipalDirectory]):
        self.audiences = audiences
        self._directory = directory
        self._dir_cache: Optional[List[Tuple[str, Dict[str, List[str]]]]] = None

    def directory(self) -> List[Tuple[str, Dict[str, List[str]]]]:
        if self._dir_cache is None:
            self._dir_cache = list(self._directory()) if self._directory else []
        return self._dir_cache

    def resolve(self, ref: Any, depth: int = 0, missing_matches: bool = False) -> PartySet:
        """``missing_matches`` (prohibitions): a refinement attribute with no usable value counts as matching,
        so the member stays in the deny. Permissions (False) never grant a member whose attribute is missing."""
        if isinstance(ref, str) and ref.strip().lower() == odrl.EVERYONE_REF:
            return PartySet(everyone=True)
        if ref is None:
            # No assignee is not "everyone": name the party, or say everyone explicitly (#1085 review).
            return PartySet(inexact=NO_ASSIGNEE)
        if depth > 8:
            return PartySet(inexact="collection nesting too deep")
        if isinstance(ref, dict):
            source = ref.get("source") or ref.get("uid")
            if source:
                base = self.resolve(source, depth + 1, missing_matches)
                return self._refine(base, ref.get("refinement") or [], missing_matches=missing_matches) if ref.get("refinement") else base
            return self._collection(list(ref.get("members") or []), list(ref.get("refinement") or []), "inline collection",
                                    missing_matches)
        if not isinstance(ref, str):
            return PartySet(inexact=f"unsupported party reference {ref!r}")
        if ref.strip().lower() == EVERYONE:
            return PartySet(everyone=True)  # Explicit everyone: the only way to grant to everyone (#1085 review).
        if ref in self.audiences:
            aud = self.audiences[ref]
            return self._collection(list(aud.members), list(aud.refinement), f"audience '{aud.name}'", missing_matches)
        if ref.startswith(odrl.AUDIENCE_IRI_PREFIX):
            return PartySet(inexact=f"audience {ref} has no active version")
        if odrl.blank_name_ref(ref):
            return PartySet(inexact=f"'{ref}' names no principal", malformed={ref})
        return PartySet(principals={typed_principal(ref)})

    def _collection(self, members: List[str], refinement: List[Dict[str, Any]], label: str,
                    missing_matches: bool = False) -> PartySet:
        if not members and not refinement:
            return PartySet()  # Empty collection = nobody.
        if members:
            base = PartySet(principals={typed_principal(m) for m in members})
            return self._refine(base, refinement, label, missing_matches) if refinement else base
        groups, others, unsupported = _split_party_refinement(refinement)
        if unsupported:
            return PartySet(inexact=f"{label}: group constraint can't be expanded (needs a directory, or has no usable group value)")
        if groups is not None and not others:
            return PartySet(principals={f"group:{g}" for g in groups})
        if groups is not None:
            return PartySet(inexact=f"{label}: combines group membership with principal attributes "
                                    "(needs directory group expansion or ABAC)")
        if missing_matches:
            return PartySet(pending=list(others))
        out = PartySet()
        for principal, attrs in self.directory():
            res = odrl.evaluate_constraints(others, attrs, missing_matches=missing_matches)
            if res.satisfied:
                key = typed_principal(principal)
                out.principals.add(key)
                if res.unknown:
                    out.missing[key] = set(res.unknown)
        return out

    def _refine(self, base: PartySet, refinement: List[Dict[str, Any]], label: str = "collection",
                missing_matches: bool = False) -> PartySet:
        if base.everyone:
            return self._collection([], refinement, label, missing_matches)
        groups, others, unsupported = _split_party_refinement(refinement)
        if unsupported:
            return PartySet(inexact=f"{label}: group constraint can't be expanded (needs a directory, or has no usable group value)")
        if base.pending:
            if groups is not None:
                return PartySet(inexact=f"{label}: group refinement can't be combined with principal attributes")
            return PartySet(pending=base.pending + others, inexact=base.inexact)
        attrs_by_user = {principal_key(typed_principal(p)): a for p, a in self.directory()} if others else {}
        out = PartySet(inexact=base.inexact)

        def keep(p: str, unknown: Iterable[str] = ()) -> None:
            out.principals.add(p)
            carried = base.missing.get(p, set()) | set(unknown)
            if carried:
                out.missing[p] = carried

        for p in base.principals:
            kind = p.split(":", 1)[0]
            if kind == "group":
                if others or (groups is not None and p.split(":", 1)[1] not in groups):
                    if others:
                        out.inexact = f"{label}: principal-attribute refinement can't be applied to {p}"
                    continue
                keep(p)
                continue
            if groups is not None:
                out.inexact = f"{label}: group refinement can't be checked for {p} without a directory"
                continue
            if not others:
                keep(p)
                continue
            res = odrl.evaluate_constraints(others, attrs_by_user.get(principal_key(p), {}), missing_matches=missing_matches)
            if res.satisfied:
                keep(p, res.unknown)
        return out


# --------------------------------------------------------------- asset sets

@dataclass
class AssetSet:
    securables: Set[str] = field(default_factory=set)
    # Refs no target can compile (not a hierarchical securable IRI).
    foreign: Set[str] = field(default_factory=set)
    # Securable refs with a blank name part (uc:db..t): an error, never widened to the parent.
    malformed: Set[str] = field(default_factory=set)
    # Securables of another platform than the one being compiled.
    elsewhere: Set[str] = field(default_factory=set)
    wildcards: Set[str] = field(default_factory=set)
    inexact: Optional[str] = None


def canonical_securable(ref: str) -> Optional[str]:
    """``uc:Main.Sales.*`` → ``uc:main.sales`` (same for ``snowflake:``); other refs → None (incl. blank parts)."""
    prefix = odrl.securable_prefix(ref)
    if prefix is None or odrl.blank_name_ref(ref):
        return None
    name = ref[len(prefix):].strip()
    if name.endswith(".*"):
        name = name[:-2]
    parts = [p for p in name.split(".") if p]
    if not parts or len(parts) > 3 or any("*" in p for p in parts):
        return None
    return prefix + ".".join(p.lower() for p in parts)


def securable_covers(outer: str, inner: str) -> bool:
    """Container semantics: a grant on ``outer`` reaches ``inner`` (same platform only)."""
    prefix = odrl.securable_prefix(outer)
    if prefix is None or not inner.startswith(prefix):
        return False
    o = outer[len(prefix):].split(".")
    i = inner[len(prefix):].split(".")
    return len(o) <= len(i) and i[: len(o)] == o


class _Assets:
    def __init__(self, collections: Dict[str, odrl.CollectionDef], owns: Optional[Callable[[str], bool]] = None):
        self.collections = collections
        self.owns = owns

    def only_elsewhere(self, ref: Any, plan: "EntitlementPlan") -> bool:
        """The rule targets only another platform's securables: not this compile's business."""
        a = self.resolve(ref)
        plan.elsewhere |= a.elsewhere
        return bool(a.elsewhere) and not (a.securables or a.foreign or a.inexact)

    def resolve(self, ref: Any, depth: int = 0) -> AssetSet:
        if ref is None:
            return AssetSet(inexact="rule has no target")
        if depth > 8:
            return AssetSet(inexact="collection nesting too deep")
        if isinstance(ref, dict):
            source = ref.get("source") or ref.get("uid")
            if source:
                base = self.resolve(source, depth + 1)
            else:
                base = self._members(list(ref.get("members") or []))
            if ref.get("refinement"):
                base.inexact = base.inexact or "inline asset collection refinement needs asset metadata (ABAC)"
            return base
        if not isinstance(ref, str):
            return AssetSet(inexact=f"unsupported asset reference {ref!r}")
        if ref in self.collections:
            col = self.collections[ref]
            out = self._members(list(col.members))
            if col.refinement:
                out.inexact = f"asset collection '{col.name}' is refined by asset attributes (needs ABAC)"
            return out
        if ref.startswith(odrl.ASSET_COLLECTION_IRI_PREFIX):
            return AssetSet(inexact=f"asset collection {ref} has no active version")
        return self._members([ref])

    def _members(self, members: List[str]) -> AssetSet:
        out = AssetSet()
        for m in members:
            c = canonical_securable(m)
            if c and self.owns is not None and not self.owns(c):
                out.elsewhere.add(c)
            elif c:
                out.securables.add(c)
            elif m.startswith(odrl.UC_PREFIX) and "*" in m:
                out.wildcards.add(m)
            elif odrl.blank_name_ref(m):
                out.malformed.add(m)
            else:
                out.foreign.add(m)
        return out


# --------------------------------------------------------------- constraints

def _time_window(constraints: List[Dict[str, Any]]) -> Tuple[Optional[datetime], Optional[datetime], List[Dict[str, Any]]]:
    """Pull ``dateTime`` bounds out of a conjunction → (not_before, expires_at, remaining)."""
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    rest: List[Dict[str, Any]] = []
    for c in constraints or []:
        if c.get("logical") or c.get("leftOperand") != "dateTime" or c.get("operator") not in ("lt", "lteq", "gt", "gteq"):
            rest.append(c)
            continue
        value = odrl._to_comparable(c.get("rightOperand"))
        if not isinstance(value, datetime):
            rest.append(c)
            continue
        if c["operator"] in ("lt", "lteq"):
            end = value if end is None else min(end, value)
        else:
            start = value if start is None else max(start, value)
    return start, end, rest


def _classify(constraints: List[Dict[str, Any]]) -> Tuple[List[str], Optional[Tuple[str, str]]]:
    """→ (advisory notes, first blocking gate as (gate, reason)) for non-time constraints."""
    advisories: List[str] = []
    for c in constraints:
        if c.get("logical"):
            return advisories, (GATE_ABAC, f"logical constraint ({c['logical']}) can't be expressed as a static grant")
        lo = c.get("leftOperand")
        spec = odrl.LEFT_OPERANDS.get(lo or "")
        if spec and spec.enforcement == odrl.ENFORCEMENT_ADVISORY:
            advisories.append(f"{spec.label}: {odrl._as_list(c.get('rightOperand'))}")
            continue
        if spec and spec.enforcement == odrl.ENFORCEMENT_WORKFLOW:
            return advisories, (GATE_WORKFLOW, f"'{spec.label}' is attested via workflow — granted through an Agreement")
        label = spec.label if spec else (lo or "?")
        return advisories, (GATE_ABAC, f"'{label}' constraint needs attribute-based enforcement (ABAC)")
    return advisories, None


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if d else None


# --------------------------------------------------------------- compile

@dataclass
class _Prohibition:
    parties: PartySet
    action: str
    securables: Set[str]
    source: RuleRef
    conflict: str
    # A prohibition that only takes effect later: overlapping grants get it as their expiry.
    starts_at: Optional[datetime] = None
    # An unbound term of a product's Offer: it binds every Agreement (whatever it snapshotted), not the
    # grants of other Set policies (#1194 review).
    agreements_only: bool = False


def compile_policies(
    policies: List[PolicyInput],
    audiences: Optional[Dict[str, odrl.CollectionDef]] = None,
    asset_collections: Optional[Dict[str, odrl.CollectionDef]] = None,
    directory: Optional[PrincipalDirectory] = None,
    now: Optional[datetime] = None,
    abac: Optional[AbacConfig] = None,
    owns: Optional[Callable[[str], bool]] = None,
) -> EntitlementPlan:
    """Active policies → :class:`EntitlementPlan` (see the module docstring for the semantics).

    ``owns`` limits the compile to one platform's securables: rules that only target another
    platform are skipped entirely, so their issues never block this platform's release.
    """
    now = now or datetime.now(timezone.utc)
    plan = EntitlementPlan(compiled_at=_iso(now) or "")
    parties = _Parties(audiences or {}, directory)
    assets = _Assets(asset_collections or {}, owns)

    candidates: List[Entitlement] = []
    prohibitions: List[_Prohibition] = []
    invalid_policies: Set[str] = set()
    policy_types: Dict[str, str] = {}

    for p in policies:
        norm = odrl.normalize_policy(p.doc)
        uid = norm.get("uid") or p.id or "?"
        conflict = norm.get("conflict") or odrl.SPEC_DEFAULT_CONFLICT
        policy_types[uid] = norm.get("type") or "Set"

        is_offer = norm.get("type") == "Offer"
        for i, rule in enumerate(norm.get("permission") or []):
            src = _rule_ref(p, uid, "permission", i, rule)
            if owns is not None and assets.only_elsewhere(rule.get("target"), plan):
                continue
            if is_offer:
                # Offered terms entitle nobody; access comes from the Agreement concluded on them.
                plan.gated.append(GatedRule(src, GATE_WORKFLOW, "offered — granted through an Agreement"))
                continue
            candidates.extend(_compile_permission(rule, src, parties, assets, now, plan, p.fulfilled_duties, abac,
                                                  p.fulfilled_parties))
        for i, rule in enumerate(norm.get("prohibition") or []):
            src = _rule_ref(p, uid, "prohibition", i, rule)
            if owns is not None and assets.only_elsewhere(rule.get("target"), plan):
                continue
            scoped = is_offer and rule.get("assignee") is None and bool(p.doc.get(odrl.SUBJECT_KEY))
            if scoped:
                # A product's terms bind its consumers: every Agreement — also one concluded before this Offer
                # version, or on one of the product's tables directly — but not other Set policies' grants.
                # An Offer without a subject binds everyone (#1194 review).
                plan.issue(SEVERITY_INFO, "offer_term", f"{src.label()} binds consumers via their Agreements", src, params={"rule": src.label()})
            if is_offer and rule.get("assignee") is None:
                rule = {**rule, "assignee": EVERYONE}  # An Offer's unbound term: everyone the Offer binds.
            pro = _compile_prohibition(rule, src, conflict, parties, assets, now, plan, abac)
            if pro:
                pro.agreements_only = scoped
                prohibitions.append(pro)
        for i, rule in enumerate(norm.get("obligation") or []):
            src = _rule_ref(p, uid, "obligation", i, rule)
            plan.obligations.append({"source": src.to_dict(), "action": rule.get("action"),
                                     "enforcement": odrl.ENFORCEMENT_WORKFLOW})

    prohibitions = _decide_pending_prohibitions(prohibitions, candidates, parties, plan)

    # Pass 1 — a policy under the 'invalid' strategy whose own permission and prohibition conflict
    # is void: its permissions are dropped, its prohibitions still deny (fail closed).
    for pro in prohibitions:
        if pro.conflict != "invalid" or pro.source.policy_uid in invalid_policies:
            continue
        clash = next((e for e in candidates
                      if e.source and e.source.policy_uid == pro.source.policy_uid and _overlap(e, pro) is not None),
                     None)
        if clash is not None:
            invalid_policies.add(pro.source.policy_uid)
            plan.issue(SEVERITY_ERROR, "policy_conflict_invalid",
                       f"{pro.source.policy_name}: permission and prohibition conflict under the 'invalid' "
                       "strategy — the policy is void: its permissions are dropped", pro.source, params={"policy": pro.source.policy_name})
            plan.issue(SEVERITY_WARNING, "policy_void",
                       f"{pro.source.policy_name} is void: its permission {clash.principal} {clash.action} "
                       f"{clash.securable} clashes with its prohibition {pro.source.label()} under the 'invalid' "
                       "strategy — its permissions are dropped, its prohibitions still apply", pro.source,
                       params={"policy": pro.source.policy_name, "principal": clash.principal, "action": clash.action,
                               "securable": clash.securable, "rule": pro.source.label()})
    candidates = [e for e in candidates if not (e.source and e.source.policy_uid in invalid_policies)]

    # Pass 2 — prohibitions subtract from permissions (any deny wins across policies).
    kept: List[Entitlement] = []
    for e in candidates:
        denied = False
        for pro in prohibitions:
            verdict = _overlap(e, pro)
            if verdict is None:
                continue
            if pro.agreements_only and e.source is not None and policy_types.get(e.source.policy_uid) != "Agreement":
                continue
            same_policy = e.source is not None and e.source.policy_uid == pro.source.policy_uid
            if same_policy and pro.conflict == "perm":
                continue  # Within a perm-strategy policy, permissions override its prohibitions.
            if verdict == "full" and pro.starts_at is not None:
                # Scheduled deny: end the grant when the prohibition starts (the expiry sweep revokes it).
                cap = pro.starts_at
                cur = odrl._to_comparable(e.expires_at) if e.expires_at else None
                if not isinstance(cur, datetime) or cap < cur:
                    e.expires_at = _iso(cap)
                    plan.issue(SEVERITY_INFO, "expires_at_prohibition",
                               f"{e.principal} {e.action} {e.securable} expires at {_iso(cap)} when "
                               f"{pro.source.label()} takes effect", e.source, params={"principal": e.principal, "action": e.action, "securable": e.securable, "at": _iso(cap), "rule": pro.source.label()})
                continue
            if verdict == "full":
                plan.issue(SEVERITY_INFO, "denied_by_prohibition",
                           f"{e.principal} {e.action} {e.securable} removed by {pro.source.label()}", e.source, params={"principal": e.principal, "action": e.action, "securable": e.securable, "rule": pro.source.label()})
            else:
                prohibited = "everyone" if pro.parties.everyone else (", ".join(sorted(pro.parties.principals)) or "?")
                plan.issue(SEVERITY_ERROR, "prohibition_unenforceable",
                           f"{pro.source.label()} only partly overlaps the grant {e.principal} {e.action} "
                           f"{e.securable} ({verdict}); the platform has no DENY — narrow the permission or "
                           "the prohibition", pro.source,
                           params={"rule": pro.source.label(), "grant": e.source.label() if e.source else "",
                                   "principal": e.principal, "prohibited": prohibited, "action": e.action,
                                   "securable": e.securable, "overlap": verdict})
            denied = True
            break
        if not denied:
            kept.append(e)
    plan.entitlements = _apply_abac_semantics(plan, kept, candidates, invalid_policies)
    return plan


def _apply_abac_semantics(plan: EntitlementPlan, kept: List[Entitlement], candidates: List[Entitlement],
                          invalid: Set[str]) -> List[Entitlement]:
    """Give ABAC rules the semantics the rules they come from have.

    * Masks of void policies vanish; under ``perm`` a policy's own permission overrides its mask.
    * Row filters exist only for grants that survived the prohibition pass. ODRL permissions add
      up: an unconditional permission for the same principal on the same (or a parent) securable
      makes the filter moot. Several regions for one principal on one table can't be expressed by
      a single-value filter — those grants are withheld (fail closed), never left unfiltered.
    """
    masks: List[AbacRule] = []
    for rule in plan.abac:
        if rule.kind != "column_mask" or (rule.source and rule.source.policy_uid in invalid):
            continue
        if rule.conflict == "perm" and rule.source:
            own = [e for e in candidates if e.source and e.source.policy_uid == rule.source.policy_uid]
            # The policy's own permissions override its mask only where they reach: every principal on every securable
            # of the mask. A mask on main.sales also covers tables other policies grant (any deny wins across
            # policies), so a permission on one table never drops it (#1196 review).
            if own and all(any(principal_key(e.principal) == principal_key(p) and securable_covers(e.securable, s)
                               for e in own) for p in rule.principals for s in rule.securables):
                plan.issue(SEVERITY_INFO, "mask_overridden",
                           f"{rule.source.label()}: the policy's own permission overrides the mask (conflict=perm)", rule.source, params={"rule": rule.source.label()})
                continue
        masks.append(rule)

    unconditional = [e for e in kept if e.row_filter is None]
    by_cell: Dict[Tuple[str, str], List[Entitlement]] = {}
    for e in kept:
        if e.row_filter is not None:
            by_cell.setdefault((principal_key(e.principal), e.securable), []).append(e)
    out = list(unconditional)
    filters: List[AbacRule] = []
    for (pkey, securable), cell in sorted(by_cell.items()):
        # Decided per action: an unconditional grant of 'read' moots the filter for read only, never for 'modify'
        # in the same cell (Isaac review). Only the rest of the cell keeps the filter.
        def covered(e: Entitlement) -> bool:
            # The unconditional grant must also last as long: one that expires first doesn't make the filter moot,
            # or the merged grant would outlive it with no filter at all (#1196 review).
            return any(principal_key(u.principal) == pkey and securable_covers(u.securable, securable) and
                       odrl.action_covers(u.action, e.action) and _lasts_as_long(u.expires_at, e.expires_at)
                       for u in unconditional)
        for e in cell:
            if covered(e):
                out.append(Entitlement(e.principal, e.action, e.securable, e.expires_at, e.advisories, e.source))
        items = [e for e in cell if not covered(e)]
        if not items:
            continue  # Unfiltered access already granted: no filter (permissions add up).
        # A row filter is applied TO its grantee and narrows whoever holds that grantee's access. Another
        # principal's unconditional grant on the same table (``everyone`` included) would be narrowed too:
        # gate the filtered rule rather than filter away access others hold unconditionally.
        holders = sorted({u.principal for u in unconditional if principal_key(u.principal) != pkey and
                          securable_covers(u.securable, securable) and odrl.action_covers(u.action, items[0].action)})
        if holders:
            for e in items:
                if e.source:
                    plan.gated.append(GatedRule(e.source, GATE_ABAC, f"a row filter for {e.principal} on {e.securable} "
                                                f"would also narrow {', '.join(holders)} (unconditional access)"))
            continue  # Withheld: never an unfiltered grant, never a filter that over-narrows.
        regions = sorted({e.row_filter for e in items})
        if len(regions) > 1:
            for e in items:
                if e.source:
                    plan.gated.append(GatedRule(e.source, GATE_ABAC, f"several regions ({', '.join(regions)}) for "
                                                f"{e.principal} on {e.securable} can't be one row filter"))
            continue  # Withheld: never an unfiltered grant.
        out.extend(items)
        first = items[0]
        filters.append(AbacRule("row_filter", [first.principal], [securable], "", None, regions[0], first.source))
    plan.abac = masks + filters
    return out


def _lasts_as_long(cover: Optional[str], filtered: Optional[str]) -> bool:
    """Does a grant expiring at ``cover`` last at least as long as one expiring at ``filtered`` (None = never)?"""
    if cover is None:
        return True
    if filtered is None:
        return False
    a, b = odrl._to_comparable(cover), odrl._to_comparable(filtered)
    return isinstance(a, datetime) and isinstance(b, datetime) and a >= b


def _rule_ref(p: PolicyInput, uid: str, kind: str, i: int, rule: Dict[str, Any]) -> RuleRef:
    return RuleRef(uid, p.id, p.name or uid, p.version, kind, i, rule.get("uid"))


def _compile_permission(rule: Dict[str, Any], src: RuleRef, parties: _Parties, assets: _Assets,
                        now: datetime, plan: EntitlementPlan,
                        fulfilled: Optional[Set[str]] = None,
                        abac: Optional[AbacConfig] = None,
                        fulfilled_parties: Optional[Set[Tuple[str, str]]] = None) -> List[Entitlement]:
    action = rule.get("action")
    if not action:
        plan.gated.append(GatedRule(src, GATE_UNSUPPORTED, "rule has no action"))
        return []
    # A party-keyed duty is fulfilled only for the permission's own user assignee; anything else stays open.
    party = odrl.duty_party(rule.get("assignee"))

    def satisfied(duty_action: Any) -> bool:
        if duty_action in odrl.ASSIGNEE_DUTIES:
            if party is None:
                # A group / SP permission: only the grandfathered admin duties count, as the reader does (odrl.py).
                return duty_action in odrl.LEGACY_ADMIN_DUTIES and duty_action in (fulfilled or set())
            return (duty_action, party) in (fulfilled_parties or set())
        return duty_action in (fulfilled or set())
    open_duties = [d.get("action") or "?" for d in rule.get("duty") or [] if not satisfied(d.get("action"))]
    if open_duties:
        plan.gated.append(GatedRule(src, GATE_WORKFLOW,
                                    f"conditional on duties ({', '.join(open_duties)}) — granted once fulfilled"))
        return []
    if rule.get("action_refinement"):
        plan.gated.append(GatedRule(src, GATE_ABAC, "action refinement can't be expressed as a static grant"))
        return []
    start, end, rest = _time_window(rule.get("constraint") or [])
    # A row filter only filters what a query reads: it can't check what an INSERT / UPDATE writes. Only 'read' takes
    # this path; any other action with a region stays gated (#1196 review).
    region = (_single_eq(rest, "spatial") if abac and abac.row_filter_function and odrl.term_key(action) == "read"
              else None)
    if region is not None:
        problem = _row_filter_problem(assets.resolve(rule.get("target")), abac)
        if problem:
            plan.gated.append(GatedRule(src, GATE_ABAC, problem))
            return []
        rest = []  # Enforced by a row filter on the granted table (below).
    advisories, gate = _classify(rest)
    if gate:
        plan.gated.append(GatedRule(src, gate[0], gate[1]))
        return []
    if end is not None and end <= now:
        plan.issue(SEVERITY_INFO, "expired", f"{src.label()} expired at {_iso(end)} — not granted", src, params={"rule": src.label(), "at": _iso(end)})
        return []
    if start is not None and start > now:
        plan.issue(SEVERITY_INFO, "not_yet_active", f"{src.label()} starts at {_iso(start)} — not granted yet", src, params={"rule": src.label(), "at": _iso(start)})
        return []

    party = parties.resolve(rule.get("assignee"))
    if party.inexact == NO_ASSIGNEE:
        plan.issue(SEVERITY_WARNING, "assignee_missing",
                   f"{src.label()}: no assignee, so nothing is granted — name the party, or write '{odrl.EVERYONE_REF}'",
                   src, params={"rule": src.label(), "everyone": odrl.EVERYONE_REF})
    elif party.inexact:
        plan.issue(SEVERITY_WARNING, "assignee_inexact",
                   f"{src.label()}: {party.inexact} — only the resolvable principals are granted", src, params={"rule": src.label(), "reason": party.inexact})
    asset = assets.resolve(rule.get("target"))
    for m in sorted(party.malformed):
        plan.issue(SEVERITY_ERROR, "malformed_assignee", f"{src.label()}: '{m}' names no principal — name the user or group", src,
                   params={"rule": src.label(), "principal": m})
    for m in sorted(asset.malformed):
        plan.issue(SEVERITY_ERROR, "malformed_target", f"{src.label()}: '{m}' names no securable — name each part in full", src,
                   params={"rule": src.label(), "target": m})
    if asset.inexact:
        plan.gated.append(GatedRule(src, GATE_ABAC, asset.inexact))
        return []
    for w in sorted(asset.wildcards):
        plan.issue(SEVERITY_ERROR, "wildcard_target",
                   f"{src.label()}: {w} — wildcards are not supported; name each securable", src,
                   params={"rule": src.label(), "target": w})
    for f in sorted(asset.foreign):
        plan.issue(SEVERITY_WARNING, "foreign_target", f"{src.label()}: {f} is not a Unity Catalog or Snowflake securable — skipped", src, params={"rule": src.label(), "target": f})

    principals = [EVERYONE] if party.everyone else sorted(party.principals)
    if not principals and not party.inexact:
        plan.issue(SEVERITY_INFO, "no_principals", f"{src.label()}: the assignee resolves to nobody", src, params={"rule": src.label()})
    out: List[Entitlement] = []
    for principal in principals:
        for securable in sorted(asset.securables):
            out.append(Entitlement(principal, action, securable, _iso(end), list(advisories), src,
                                   str(region) if region is not None else None))
    return out


def _row_filter_problem(asset: "AssetSet", abac: AbacConfig) -> Optional[str]:
    """Why a spatial permission can't become grant + row filter (None if it can)."""
    if asset.inexact or asset.foreign or not asset.securables:
        return "a row filter needs concrete Unity Catalog tables"
    if any(not s.startswith(odrl.UC_PREFIX) for s in asset.securables):
        return "row filters are only supported on Unity Catalog tables"
    for s in asset.securables:
        name = s[len(odrl.UC_PREFIX):]
        if len(name.split(".")) != 3:
            return f"a row filter needs table targets ({name} is a catalog/schema)"
        verdict = abac.has_tagged_column(name, abac.spatial_tag) if abac.has_tagged_column else None
        if verdict is not True:
            return (f"{name} has no column tagged '{abac.spatial_tag}'" if verdict is False else
                    f"can't verify that {name} has a column tagged '{abac.spatial_tag}'") + " — kept gated"
    return None


def _single_eq(constraints: List[Dict[str, Any]], operand: str) -> Optional[Any]:
    """The value if ``constraints`` is exactly one ``operand eq value`` constraint, else None."""
    if len(constraints) != 1:
        return None
    c = constraints[0]
    if c.get("logical") or c.get("leftOperand") != operand or c.get("operator") != "eq":
        return None
    value = c.get("rightOperand")
    return value if isinstance(value, (str, int, float)) and str(value).strip() else None


def _no_prohibition_assignee(plan: EntitlementPlan, src: RuleRef) -> None:
    plan.issue(SEVERITY_ERROR, "prohibition_no_assignee",
               f"{src.label()}: a prohibition needs an assignee — name the party, or write '{odrl.EVERYONE_REF}' to deny every party",
               src, params={"rule": src.label(), "everyone": odrl.EVERYONE_REF})


def _compile_prohibition(rule: Dict[str, Any], src: RuleRef, conflict: str, parties: _Parties, assets: _Assets,
                         now: datetime, plan: EntitlementPlan,
                         abac: Optional[AbacConfig] = None) -> Optional[_Prohibition]:
    action = rule.get("action")
    if not action:
        return None
    start, end, rest = _time_window(rule.get("constraint") or [])
    if end is not None and end <= now:
        plan.issue(SEVERITY_INFO, "prohibition_inactive", f"{src.label()} ended at {_iso(end)}", src, params={"rule": src.label(), "at": _iso(end)})
        return None
    scheduled = start if start is not None and start > now else None
    if scheduled is not None:
        plan.issue(SEVERITY_INFO, "prohibition_scheduled",
                   f"{src.label()} takes effect at {_iso(scheduled)} — overlapping grants expire then", src, params={"rule": src.label(), "at": _iso(scheduled)})
    column_tag = _single_eq(rest, "ontos:columnTag") if abac and abac.mask_function else None
    if column_tag is not None and not str(column_tag).partition("=")[0].strip():
        # "=ssn" names no tag: no mask can match it. Keep the deny (fail closed, #1196 review).
        column_tag = None
    # Only an exact read prohibition becomes a mask: a broader one (``use``) still denies the other
    # actions it covers, so it keeps the fail-closed treatment below.
    if column_tag is not None and not rule.get("action_refinement") and action == "read":
        party = parties.resolve(rule.get("assignee"))
        asset = assets.resolve(rule.get("target"))
        if party.inexact == NO_ASSIGNEE:
            _no_prohibition_assignee(plan, src)
            return None
        if party.inexact or asset.inexact or asset.malformed or party.everyone:
            reason = party.inexact or asset.inexact or (
                f"'{sorted(asset.malformed)[0]}' names no securable" if asset.malformed
                else "a column mask for everyone needs explicit principals")
            plan.issue(SEVERITY_ERROR, "prohibition_inexact",
                       f"{src.label()}: {reason}; a column mask must name its principals and securables", src, params={"rule": src.label(), "reason": reason})
            return None
        if not asset.securables:
            # Fail closed: a mask that matches no securable (non-platform or wildcard target) protects nothing.
            what = ", ".join(sorted(asset.foreign)) or "its target"
            plan.issue(SEVERITY_ERROR, "prohibition_matches_nothing",
                       f"{src.label()}: {what} names no Unity Catalog securable — the column mask would apply to nothing", src,
                       params={"rule": src.label(), "targets": what})
            return None
        key, _, value = str(column_tag).partition("=")
        plan.abac.append(AbacRule("column_mask", sorted(party.principals), sorted(asset.securables),
                                  key.strip(), value.strip() or None, None, src, conflict))
        scheduled = start if start is not None and start > now else None
        plan.issue(SEVERITY_INFO, "column_mask_now" if scheduled else "column_mask",
                   f"{src.label()} is enforced as a column mask"
                   + (f" (applied now — a mask can't wait for its start at {_iso(scheduled)})" if scheduled else ""), src, params={"rule": src.label(), "at": _iso(scheduled) if scheduled else None})
        return None  # Masks the matching columns instead of denying the whole securable.
    if rest or rule.get("action_refinement"):
        # Fail closed: an unenforceable condition never lets a prohibition lapse.
        plan.issue(SEVERITY_WARNING, "prohibition_unconditional",
                   f"{src.label()}: its constraints can't be enforced statically — applied unconditionally", src, params={"rule": src.label()})
    party = parties.resolve(rule.get("assignee"), missing_matches=True)
    if party.inexact == NO_ASSIGNEE:
        _no_prohibition_assignee(plan, src)
        return None
    asset = assets.resolve(rule.get("target"))
    # A target the platform can't match exactly (a wildcard left in the name, a non-UC reference) would deny
    # nothing: refuse it, never let it lapse silently (#1085 review).
    for w in sorted(asset.wildcards):
        plan.issue(SEVERITY_ERROR, "wildcard_target",
                   f"{src.label()}: {w} — wildcards are not supported; name each securable", src,
                   params={"rule": src.label(), "target": w})
    loose = sorted(asset.foreign) + sorted(asset.wildcards) + sorted(x for x in asset.securables if "*" in x)
    if loose:
        plan.issue(SEVERITY_ERROR, "prohibition_target_unenforceable",
                   f"{src.label()}: {', '.join(loose)} can't be matched exactly — name the catalog, schema or object",
                   src, params={"rule": src.label(), "targets": ", ".join(loose)})
        return None
    for m in sorted(asset.malformed):
        plan.issue(SEVERITY_ERROR, "malformed_target", f"{src.label()}: '{m}' names no securable — name each part in full", src,
                   params={"rule": src.label(), "target": m})
    for what, reason in (("assignee", party.inexact), ("target", asset.inexact)):
        if what == "assignee" and reason == NO_ASSIGNEE:
            _no_prohibition_assignee(plan, src)
        elif reason:
            plan.issue(SEVERITY_ERROR, "prohibition_inexact_assignee" if what == "assignee" else "prohibition_inexact_target",
                       f"{src.label()}: {what} — {reason}; a prohibition must be exact to be enforced", src, params={"rule": src.label(), "reason": reason})
    if party.inexact or asset.inexact or asset.wildcards or asset.malformed:
        return None
    if not asset.securables:
        # An empty collection protects nothing but over-grants nothing: warn, don't block the release.
        plan.issue(SEVERITY_WARNING, "prohibition_empty_target",
                   f"{src.label()}: the target has no members — the prohibition denies nothing until it has some", src, params={"rule": src.label()})
        return None
    if party.missing:
        # Fail closed: these members are denied although their refinement attribute has no value. Say which one.
        attrs = sorted({a for names in party.missing.values() for a in names})
        who = sorted(party.missing)
        plan.issue(SEVERITY_WARNING, "prohibition_missing_operand",
                   f"{src.label()}: missing {', '.join(attrs)} for {', '.join(who)} — "
                   "denied, because a prohibition can't be decided without it", src,
                   params={"rule": src.label(), "attributes": ", ".join(attrs), "principals": ", ".join(who)})
    return _Prohibition(party, action, set(asset.securables), src, conflict, scheduled)


def _decide_pending_prohibitions(prohibitions: List[_Prohibition], candidates: List[Entitlement],
                                 parties: _Parties, plan: EntitlementPlan) -> List[_Prohibition]:
    """Decide refinement-only prohibitions per principal, then report members with a missing attribute.

    The principals are every user / SP the compiled permissions could grant plus the directory's members, so a
    directly granted user with no business role is denied too (missing counts as matching), as check_access does.
    A group grant overlapping such a prohibition can't be decided per member: it stays inexact and blocks the release."""
    kept: List[_Prohibition] = []
    universe: Dict[str, str] = {}
    attrs_by_key: Dict[str, Dict[str, List[str]]] = {}
    for pro in prohibitions:
        if pro.parties.pending:
            if not attrs_by_key and not universe:
                # Only now: the directory (attribute sources) is read when a refinement needs it.
                for e in candidates:
                    if e.principal.split(":", 1)[0] in ("user", "sp"):
                        universe.setdefault(principal_key(e.principal), e.principal)
                for principal, attrs in parties.directory():
                    typed = typed_principal(principal)
                    attrs_by_key[principal_key(typed)] = attrs
                    universe.setdefault(principal_key(typed), typed)
            for key, typed in sorted(universe.items()):
                res = odrl.evaluate_constraints(pro.parties.pending, attrs_by_key.get(key, {}), missing_matches=True)
                if res.satisfied:
                    pro.parties.principals.add(typed)
                    if res.unknown:
                        pro.parties.missing[typed] = set(res.unknown)
            pro.parties.pending = []
            blocked = next((e for e in candidates
                            if e.principal.split(":", 1)[0] not in ("user", "sp") and _scope_overlaps(e, pro)), None)
            if blocked is not None:
                reason = (f"principal-attribute refinement can't be applied to {blocked.principal} "
                          "(its members are not known)")
                plan.issue(SEVERITY_ERROR, "prohibition_inexact",
                           f"{pro.source.label()}: {reason}; a prohibition or column mask must name exact principals and securables",
                           pro.source, params={"rule": pro.source.label(), "reason": reason})
                continue
        if pro.parties.missing:
            # Fail closed: these members are denied although their refinement attribute has no value. Say which ones.
            attrs = sorted({a for names in pro.parties.missing.values() for a in names})
            who = sorted(pro.parties.missing)
            plan.issue(SEVERITY_WARNING, "prohibition_missing_operand",
                       f"{pro.source.label()}: missing {', '.join(attrs)} for {', '.join(who)} — "
                       "denied, because a prohibition can't be decided without it", pro.source,
                       params={"rule": pro.source.label(), "attributes": ", ".join(attrs), "principals": ", ".join(who)})
        kept.append(pro)
    return kept


def _scope_overlaps(e: Entitlement, pro: _Prohibition) -> bool:
    """Action and securable overlap, ignoring the principals."""
    action_ok = odrl.action_covers(pro.action, e.action) or odrl.action_covers(e.action, pro.action)
    return action_ok and any(securable_covers(s, e.securable) or securable_covers(e.securable, s) for s in pro.securables)


def _overlap(e: Entitlement, pro: _Prohibition) -> Optional[str]:
    """None = no overlap; 'full' = the grant is entirely denied; otherwise why it's only partial."""
    if odrl.action_covers(pro.action, e.action):
        action_full = True
    elif odrl.action_covers(e.action, pro.action):
        action_full = False
    else:
        return None

    if pro.parties.everyone or principal_key(e.principal) in {principal_key(p) for p in pro.parties.principals}:
        party_full = True
    elif not pro.parties.principals:
        return None
    else:
        # A user prohibition vs. a group/everyone grant (or vice versa): membership is unknown here.
        g_kind = e.principal.split(":", 1)[0]
        p_kinds = {p.split(":", 1)[0] for p in pro.parties.principals}
        if g_kind == "user" and p_kinds <= {"user", "sp"}:
            return None
        if g_kind == "sp" and p_kinds <= {"user", "sp"}:
            return None
        party_full = False

    securable_full = any(securable_covers(s, e.securable) for s in pro.securables)
    securable_partial = not securable_full and any(securable_covers(e.securable, s) for s in pro.securables)
    if not securable_full and not securable_partial:
        return None

    if action_full and party_full and securable_full:
        return "full"
    reasons = []
    if not securable_full:
        reasons.append("prohibition targets a narrower securable")
    if not action_full:
        reasons.append("prohibition covers a narrower action")
    if not party_full:
        reasons.append("prohibited principal may be a member of the granted group")
    return "; ".join(reasons)
