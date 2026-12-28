"""Authority Resolution manager (ARF).

Owns the Authority Relation lifecycle, evidence-bound DNA-Coefficient
computation, the N-functional affirmation gate, and the deterministic runtime
resolution used by both the MCP tool and Ontos-native flows.

Design notes:
* The manager is a stateless singleton (mirrors ``ComplianceManager``); the DB
  session is passed per call.
* The DNAco scoring itself is a pure function in ``src.common.authority_resolution_dna`` so
  it is unit-testable without a DB or a warehouse. Evidence is read from the
  shared ADM schema (ARF 1.2.0 slice 4) in ``_collect_evidence``; no other table is read.
* Runtime resolution is deterministic — it evaluates request parameters against
  the AR's ODRL ``rule`` and its checks and never (re)computes the DNAco. The
  DNAco is an *activation-time* gate only.
"""
import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError, client_failure
from src.common.features import FeatureAccessLevel
from src.common.review_access import AUTHORITY_RELATION_FQN_PREFIX, authority_relation_fqn
from src.common.timestamps import utc_now
from src.common.logging import get_logger
from src.models.tags import AssignedTagCreate
from src.models.authority_resolution import CORRELATION_FIELDS
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
from src.common import authority_definition as definition
from src.common import authority_resolution_dna as authority_dna
from src.common.authority_resolution_dna import Criterion, DIR_NONE
from src.common.authority_check_templates import get_template
from src.common.compliance_dsl import evaluate_rule_strict
from src.common import authority_rule as arule
from src.common import mcp_resolver
from src.common import adm
from src.common.adm_sql import ADM_QUERY_TIMEOUT, ADM_RESULT_TRUNCATED, AdmQueryError, run_query
from src.controller import authority_adm_manager as adm_manager
from src.controller.authority_adm_manager import AuthorityAdmManager, AdmNonconformantError, workspace_and_warehouse
from src.controller import authority_policy_manager as apol
from src.controller import authority_settings as asettings
from src.common.mcp_resolver import Deadline, McpHttpClient, McpResolverError
from src.db_models.authority_policy import AuthorityPolicyDb
from src.db_models.authority_resolution import (
    AuthorityRelationDb,
    AuthorityAffirmationDb,
    AuthorityDecisionDb,
    AuthorityDnaRunDb,
)
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.metadata import LinkMetadataDb, RichTextMetadataDb
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.projects import ProjectDb
from src.db_models.teams import TeamDb
from src.repositories.authority_resolution_repository import (
    authority_relation_repo,
    authority_affirmation_repo,
    authority_criterion_repo,
    authority_dna_run_repo,
    authority_decision_repo,
    authority_prerequisite_repo,
    authority_resource_ref_repo,
)
from src.repositories.entity_domain_association_repository import entity_domain_repo
from src.repositories.authority_policy_repository import authority_policy_repo

logger = get_logger(__name__)


class AuthorityInvalidError(CodedValueError):
    """An Authority Relation definition the author must fix; the message says what."""

    code = "authority_invalid"


class AuthorityPermissionError(CodedValueError, PermissionError):
    """The caller's Authority Resolution level, or their named role, does not allow this.

    Also a ``PermissionError``, so callers that catch the built-in keep working.
    """

    http_status = 403

    code = "authority_permission_denied"


class AuthorityNotNamedError(AuthorityPermissionError):
    """The caller is not the principal the participant row names."""

    code = "authority_not_named_participant"


class AuthorityReviewerNotApproverError(AuthorityPermissionError):
    """An affirmation was sent for a reviewer row, which only reviews."""

    code = "authority_reviewer_not_approver"


class AuthorityReviewOutcomeError(CodedValueError):
    """A review outcome other than approve or needs clarification."""

    code = "authority_invalid_review_outcome"


class AuthorityNotAReviewerError(AuthorityPermissionError):
    """A review was submitted for a participant that is not a reviewer."""

    code = "authority_not_a_reviewer"


class AuthorityImmutableError(CodedValueError):
    """An edit to an active, retired or earlier version. Create a New Version instead (B6)."""

    code = "authority_immutable"
    http_status = 409


class AuthorityStatusError(CodedValueError):
    """A status change the lifecycle refuses; ``params.reason`` says which gate failed (S3, B5, B6)."""

    code = "authority_status_conflict"
    http_status = 409


class AuthorityInvalidVersionError(AuthorityInvalidError):
    """A version string that is not X.Y.Z."""

    code = "authority_invalid_version"


class AuthorityDuplicateVersionError(CodedValueError):
    """A version string the family already has (N6)."""

    code = "authority_duplicate_version"
    http_status = 409


class AuthorityHasHistoryError(CodedValueError):
    """A delete refused because the version has decisions or DNA runs (S1). Retire it instead."""

    code = "authority_has_history"
    http_status = 409


class AuthorityPolicyAuthorError(AuthorityPermissionError):
    """The signed-in user created the Authority Policy this relation cites, so can't affirm it (#1294)."""

    code = "authority_policy_author_sod"


class AuthorityActivationAuthorError(AuthorityPermissionError):
    """The author of an Authority Relation version can't activate it (#1776 rule, #859 review)."""

    code = "authority_author_activation_sod"


class AuthoritySelfAffirmationError(AuthorityPermissionError):
    """The signed-in user created, or last changed, the definition they would affirm (B4)."""

    code = "authority_self_affirmation"


class AuthorityDuplicateAffirmerError(AuthorityPermissionError):
    """The signed-in user already affirmed another participant row of this definition (#1827 review)."""

    code = "authority_duplicate_affirmer"


def client_failure_text(tag: str, exc: BaseException) -> str:
    """The text a client may see for a failed run.

    Our own validation messages go out as they are. Anything else (SQL, warehouse
    or workspace errors) is logged once with an error id and answered with a
    generic message, so the exception text never reaches a user, an MCP client or
    the ``error_message`` column read back by the DNA run list. The id is kept on
    the exception, so the route that re-raises it reports the same id.
    """
    if isinstance(exc, CodedValueError):
        return str(exc)
    payload = client_failure(
        tag, exc, code="",
        message="The " + tag + " failed (error id {errorId}); see the server log.",
    )
    return payload["message"]


ENTITY_TYPE = "authority_relation"
# A version string is MAJOR.MINOR.PATCH (N6).
_SEMVER_RE = re.compile(r"\d+\.\d+\.\d+")
FEATURE_ID = "authority-resolution"  # search feature filter (common/features.py)

# The channel a recorded decision came through (AuthorityDecisionDb.source). The MCP tool and
# the REST route both resolve through ``resolve``, which takes the channel as ``source``.
DECISION_SOURCE_MCP = "mcp"
DECISION_SOURCE_REST = "rest"
DECISION_SOURCE_PREREQUISITE = "prerequisite"   # a prerequisite walked under a recorded decision
DECISION_SOURCE_EVIDENCE = "evidence"           # a DNA measurement's evidence row, not a resolve
# The caller who linked a decision into a case or under a parent; the boundary sets it, never the request.
CORRELATION_REQUESTER = "requested_by"

# Verdicts returned by the runtime gate.
VERDICT_APPROVED = "approved"
VERDICT_DENIED = "denied"
VERDICT_NO_AUTHORITY = "no_authority"
VERDICT_CONFLICT = "conflict"
# Permitted, with duties still to fulfil (e.g. a pending co-approval).
VERDICT_CONDITIONAL = "conditional"
# Not approved, and not refused either: a request field the rule reads is absent, so the
# rule can't be decided yet. The caller supplies the fields (or escalates) and asks again.
VERDICT_INDETERMINATE = "indeterminate"

# The policy-basis gate (ARF 1.2.0 beta, #1294 author feedback A1). What an expired,
# not-yet-valid or superseded policy reference, or no reference at all, does to a decision
# is the app setting ``authority_basis_enforcement`` (or the AR's own override).
BASIS_UNCITED = "uncited"
BASIS_NOT_YET_VALID = "not_yet_valid"
BASIS_EXPIRED = "expired"
BASIS_SUPERSEDED = "superseded"
BASIS_PROBLEM_TEXT = {
    BASIS_UNCITED: "the Authority Relation cites no policy reference",
    BASIS_NOT_YET_VALID: "the cited policy reference is not valid yet",
    BASIS_EXPIRED: "the cited policy reference has expired",
    BASIS_SUPERSEDED: "the cited policy reference has been superseded by a newer version",
}
# Coded reasons for a refusal from the basis gate (``reason_code``): ``basis_<problem>``.
REASON_BASIS_PREFIX = "basis_"
# The duty an approval on a bad basis becomes under ``conditional``; a recorded exception fulfils it.
DUTY_CONFIRM_BASIS_EXCEPTION = "confirm_basis_exception"
# The duty an approval on an AR that cites no reference becomes under ``conditional``.
DUTY_CITE_OR_CONFIRM_BASIS = "cite_or_confirm_basis"
# The duty an approval on a stale DNA-Coefficient becomes: a re-measurement fulfils it (A5).
DUTY_REMEASURE_DNA = "remeasure_dna"

# AR lifecycle statuses.
STATUS_DRAFT = "draft"
STATUS_ACTIVE = "active"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_RETIRED = "retired"

# Allowed status changes (S3), in one place. A status not listed is refused.
# Leaving needs_review for draft is refused once the version was activated (it would
# make a published snapshot editable). Retiring clears the affirmations, so a
# retired version comes back only with fresh ones.
_ALLOWED_TRANSITIONS = {
    STATUS_DRAFT: {STATUS_NEEDS_REVIEW, STATUS_ACTIVE, STATUS_RETIRED},
    STATUS_NEEDS_REVIEW: {STATUS_DRAFT, STATUS_ACTIVE, STATUS_RETIRED},
    STATUS_ACTIVE: {STATUS_NEEDS_REVIEW, STATUS_RETIRED},
    STATUS_RETIRED: {STATUS_ACTIVE},
}

# Reason code and message when an AR has no enabled decision check (B5).
REASON_NO_ENABLED_CHECKS = "no_enabled_checks"
REASON_MISSING_OPERAND = "missing_operand"      # a request value a rule reads is absent (denied)
REASON_MISSING_PARAMETER = "missing_parameter"  # an AR parameter a rule reads is absent (conflict)
NO_ENABLED_CHECKS_MESSAGE = "This Authority Relation has no enabled decision checks."

# Controlled vocabulary for the Action element (ARF §3.2 business domain).
ACTION_VOCAB = {"approve", "escalate", "override", "delegate", "veto"}

_MODEL_COLUMNS = {c.name for c in AuthorityRelationDb.__table__.columns}

RESOLVER_AUTH_OBO = "obo"
RESOLVER_AUTH_APP_SP = "app_sp"
_RESOLVER_AUTH_VALUES = (RESOLVER_AUTH_OBO, RESOLVER_AUTH_APP_SP)
RESOLVE_BUDGET_S = 10.0
# Poll interval for the ADM fact reads inside a resolve (they share its budget).
RESOLVE_ADM_POLL_S = 0.2
# The budget of a resolve's ADM fact reads, apart from the MCP calls' RESOLVE_BUDGET_S.
RESOLVE_FACTS_BUDGET_S = 10.0
# Criteria see each materialised ref as ``obj.ref_<field_path>``; callers may
# not supply keys in this namespace.
REF_KEY_PREFIX = "ref_"
_UNSET = object()  # "not passed" for optional kwargs whose None is meaningful


def ref_key(field_path: str) -> str:
    return REF_KEY_PREFIX + re.sub(r"[^A-Za-z0-9_]", "_", field_path)


DEFAULT_DNA_CEILING = 0.3
# Compliance category of reusable checks written in Compliance for Authority Resolution.
ARF_CHECK_CATEGORY = "Authority Decision"
_ALLOWED_STATUSES = ("draft", "active", "needs_review", "retired")

def _slice_canonical(value: Any) -> Optional[Dict[str, Any]]:
    """A stored evidence slice in canonical form. It never raises: the definition hash and every
    read go through it, so a value that no longer validates must not break the AR (validation is
    on write, in :func:`_slice_dict`; invalid codes are flagged when the sample is read)."""
    if value is None:
        return None
    d = value if isinstance(value, dict) else value.dict()

    def number(v: Any, default: int) -> int:
        try:
            return int(v) if v else default
        except (TypeError, ValueError):
            return default

    refs = list(dict.fromkeys(str(r).strip() for r in (d.get("object_refs") or []) if str(r).strip()))
    return {
        "action_codes": [str(c).strip() for c in (d.get("action_codes") or [])],
        "object_refs": refs,
        "domain_scope": bool(d.get("domain_scope", True)),
        "window_days": number(d.get("window_days"), 90),
        "sample_size": number(d.get("sample_size"), 500),
    }


def _slice_dict(value: Any) -> Optional[Dict[str, Any]]:
    """An evidence slice as written: validated (every action code must match the grammar)."""
    canonical = _slice_canonical(value)
    if canonical is None:
        return None
    codes = adm.validated_action_codes(canonical["action_codes"])
    if not codes:
        raise AuthorityInvalidError("The evidence slice needs at least one action code.")
    canonical["action_codes"] = codes
    return canonical


def _row_direction(signed: int) -> Optional[str]:
    """The direction of one row's weighted position (the per-row decision's direction)."""
    if signed > 0:
        return authority_dna.DIR_ACTUAL_EXCEEDS
    if signed < 0:
        return authority_dna.DIR_DOCUMENTED_EXCEEDS
    return None


@dataclass
class FactsRead:
    """The resolve-time facts a verdict read, and why any were missing (kept in provenance)."""
    values: Dict[str, Any]
    gaps: List[str]


@dataclass
class _AdmSample:
    """The rows read from the ADM schema for one DNA run, and how they were read."""
    rows: List[Dict[str, Any]]
    basis: Dict[str, Any]


def _without_clause(c: Any) -> Any:
    if hasattr(c, "policy_clause_ref"):
        c.policy_clause_ref = None
        return c
    return {**dict(c), "policy_clause_ref": None}


def _strip_rule_clauses(rule: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The rule without its items' ``clause`` citations."""
    if not isinstance(rule, dict):
        return rule
    perm = rule.get("permission") or {}
    drop = lambda items: [{k: v for k, v in i.items() if k != "clause"} for i in items or []]  # noqa: E731
    out = {"permission": {"constraint": drop(perm.get("constraint")), "duty": drop(perm.get("duty"))}}
    if rule.get("prohibition"):
        out["prohibition"] = drop(rule["prohibition"])
    return out


def _cite(reason: str, clause: Optional[str], policy_label: Optional[str]) -> str:
    """A denial reason naming the policy clause it enforces, if any."""
    if not clause:
        return reason
    return f"{reason} [{policy_label} {clause}]" if policy_label else f"{reason} [{clause}]"


# The two outcomes of an AR review (#859 review, decided 2026-11-22)
AR_REVIEW_APPROVE = "approve"
AR_REVIEW_NEEDS_CLARIFICATION = "needs_clarification"
AR_REVIEW_OUTCOMES = (AR_REVIEW_APPROVE, AR_REVIEW_NEEDS_CLARIFICATION)


def principal_matches(principal: Optional[str], principal_type: Optional[str], user: Any) -> bool:
    """Is ``user`` (UserInfo-like: email/username/user/groups) the participant?"""
    if not principal or user is None:
        return False
    want = principal.strip().casefold()
    if (principal_type or "user") == "group":
        return any(str(g).strip().casefold() == want for g in (getattr(user, "groups", None) or []))
    ids = {getattr(user, k, None) for k in ("email", "username", "user")}
    return any(i and str(i).strip().casefold() == want for i in ids)


def affirmer_id(user: Any, fallback: Optional[str] = None) -> Optional[str]:
    """One id per person for an affirmation: the email, else the username (casefolded).

    A user can match participant rows named by their email, their username or a group
    (:func:`principal_matches`); the affirmation stores this id, so they count once.
    """
    for value in (getattr(user, "email", None), getattr(user, "username", None),
                  getattr(user, "user", None), fallback):
        if value and str(value).strip():
            return str(value).strip().casefold()
    return None


def may_see_fact_gaps(actor_identity: Optional[str], user: Any, caller_can_use: bool) -> bool:
    """Whether a caller may see why a person's facts couldn't be read, and what they were (#1659 review).

    The gap codes, the reason a fact check gave and the facts digest tell whether that person
    has a verified identity link and a current entitlement. A caller with Use sees them (Use
    resolves and records for others, so it needs the facts behind a verdict), and so does the
    person the request names; anyone else gets them withheld (:func:`withhold_fact_gaps`).
    """
    return bool(caller_can_use) or principal_matches(actor_identity, "user", user)


# The gap codes that are about the person resolved. no_schema and read_failed are about the
# AR's setup and stay visible, so an agent can still tell a misconfigured AR from a denial.
PERSON_FACT_GAPS = frozenset({"no_identity", "identity_unverified", "no_entitlement", "no_role"})
# With one of these nobody's facts were read, so the reason says nothing about the person.
SETUP_FACT_GAPS = frozenset({"no_schema", "read_failed"})
FACTS_WITHHELD_REASON = (
    "This decision read a person's facts; the details are shown only to a caller with Use "
    "or to the person resolved."
)


def read_person_facts(facts: Optional["FactsRead"]) -> bool:
    """Whether a resolve read the person's facts (not when the schema is missing or the read failed)."""
    return facts is not None and not (set(facts.gaps) & SETUP_FACT_GAPS)


def _reads_facts(value: Dict[str, Any]) -> bool:
    """A result, hop or stored decision whose reason may rest on a person's facts."""
    if value.get("reads_facts"):
        return True
    provenance = value.get("provenance") if isinstance(value.get("provenance"), dict) else {}
    facts = provenance.get("facts")
    if isinstance(facts, dict) and not (set(facts.get("gaps") or []) & SETUP_FACT_GAPS):
        return True
    hops = list(value.get("prerequisite_chain") or []) + list(provenance.get("chain") or [])
    return any(isinstance(h, dict) and h.get("reads_facts") for h in hops)


def withhold_fact_gaps(value: Any) -> Any:
    """``value`` (a resolve result, or a stored decision's reason and provenance) without what
    a caller who isn't the person, and has only Read-only, may not see about that person's facts.

    The person codes go from ``fact_gaps`` and ``facts.gaps``, ``facts.values_digest`` goes
    (with no identity the values are all empty, so the digest would be a known constant),
    ``fact.*`` names go from ``missing_fields``, and every reason that may rest on a fact read
    becomes :data:`FACTS_WITHHELD_REASON`. The verdict stays: it is what a resolve answers.
    """
    if isinstance(value, list):
        return [withhold_fact_gaps(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: Dict[str, Any] = {}
    for key, item in value.items():
        if key == "fact_gaps" and isinstance(item, list):
            out[key] = [g for g in item if g not in PERSON_FACT_GAPS]
        elif key == "facts" and isinstance(item, dict):
            facts = {k: v for k, v in item.items() if k != "values_digest"}
            if "gaps" in item:
                facts["gaps"] = [g for g in item.get("gaps") or [] if g not in PERSON_FACT_GAPS]
            out[key] = facts
        elif key == "missing_fields" and isinstance(item, list):
            out[key] = [f for f in item if not str(f).startswith(f"{arule.NS_FACT}.")]
        else:
            out[key] = withhold_fact_gaps(item)
    if "reason" in out and _reads_facts(value):
        out["reason"] = FACTS_WITHHELD_REASON
    return out


def caller_identity(caller: Any) -> Optional[str]:
    """The identity a caller acts under: the email, else the username, else the user name."""
    for key in ("email", "username", "user"):
        value = getattr(caller, key, None)
        if value and str(value).strip():
            return str(value).strip()
    return None


# Request fields that name a person. They are trimmed, and one that names the caller (email or
# username, any case) becomes the caller's identity, so a rule comparing two of them (the
# no_self_grant template) sees the same person as the same value (#859 follow-up).
IDENTITY_FIELDS = ("actor_identity", "grantee")


def canonical_identity_fields(req: Dict[str, Any], caller: Any) -> Dict[str, Any]:
    """``req`` with its identity fields trimmed, and the caller's own names made canonical.

    Another person's username can't be mapped to their email without a directory, so only
    the caller's names are mapped; a rule compares the rest as given (case-insensitively in
    the shipped template).
    """
    me = caller_identity(caller) if caller is not None else None
    for field_name in IDENTITY_FIELDS:
        value = req.get(field_name)
        if not isinstance(value, str):
            continue
        value = value.strip()
        if me and value and principal_matches(value, "user", caller):
            value = me
        req[field_name] = value
    return req


def resolve_actor(caller: Any, actor: Any, *, may_use: bool) -> Optional[str]:
    """The actor a resolve, test or concept lookup acts for (#1294 round 2).

    A non-text actor is refused (coded). A caller with Use may name anyone and a blank actor
    stays as given. Any other caller resolves only as themselves: a blank actor becomes the
    caller's identity (email, else username), and a named actor must be the caller, matched
    case-insensitively on email or username; the canonical identity comes back. Naming anyone
    else raises AuthorityPermissionError naming the level Use.
    """
    if actor is not None and not isinstance(actor, str):
        raise AuthorityInvalidError("The actor identity must be text.", field="actor_identity")
    if may_use:
        return actor
    me = caller_identity(caller)
    if me is None:
        raise AuthorityPermissionError(
            "Resolving as a caller needs an identity, or the Use level on Authority Resolution; "
            "this caller has neither.",
            required_level=FeatureAccessLevel.USE.value,
        )
    named = (actor or "").strip()
    if named and not principal_matches(named, "user", caller):
        raise AuthorityPermissionError(
            "Resolving for someone else needs the Use level on Authority Resolution.",
            required_level=FeatureAccessLevel.USE.value,
        )
    return me


@dataclass
class _ResolveCtx:
    semantic_models_manager: Optional[Any] = None
    obo_ws_factory: Optional[Callable[[], Any]] = None
    app_ws_factory: Optional[Callable[[], Any]] = None
    mcp_client_factory: Callable[..., Any] = McpHttpClient
    deadline: Optional[Deadline] = None
    # Only recorded (production) resolves refresh cached_label.
    write_cache: bool = False
    # The channel the decision is recorded under (DECISION_SOURCE_*).
    decision_source: str = DECISION_SOURCE_REST
    # Read once per resolve: the clock, the app settings and each cited reference's state.
    now: Optional[datetime] = None
    settings: Optional[Dict[str, Any]] = None
    policies: Dict[str, Any] = field(default_factory=dict)
    # Concept-label equivalents per context value, shared by every hop of one
    # resolve (each lookup reads the semantic graph).
    equivalents: Dict[str, set] = field(default_factory=dict)
    # The ADM fact reads have their own budget, apart from the MCP calls' (#1659 review),
    # one clock time so every hop reads the same facts, and a cache: the hops of a chain
    # read the same identity links and delegations for the same actor.
    facts_deadline: Optional[Deadline] = None
    facts_now: Optional[datetime] = None
    adm_cache: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    # The caller's correlation ids (case, parent, trace, span), written on a recorded decision.
    correlation: Dict[str, Optional[str]] = field(default_factory=dict)
    # The caller's identity for the prerequisite rows of a recorded walk (None when not recording).
    requester: Optional[str] = None
    # Where the prerequisites walked now go: the children of the resolve in progress (None at the top).
    walk_nodes: Optional[List[Dict[str, Any]]] = None


class _ListPrefetch:
    """What ``to_read_dict`` reads per row of a list, loaded once for the list (#1294).

    Each table maps a relation id (or a team, project or policy id) to what the row reads.
    ``prefetch_relations`` gives every listed row an entry, so the reads it covers don't run
    per row. Absent entries fall back to the per-row read.
    """

    def __init__(self) -> None:
        self.affs: Dict[str, list] = {}
        self.criteria: Dict[str, list] = {}
        self.prerequisites: Dict[str, list] = {}
        self.refs: Dict[str, list] = {}
        self.domains: Dict[str, list] = {}
        self.tags: Dict[str, list] = {}
        self.family_slugs: Dict[str, Optional[str]] = {}
        self.teams: Dict[str, Optional[str]] = {}
        self.projects: Dict[str, Optional[str]] = {}
        self.runs: Dict[str, Any] = {}
        self.policies: Dict[str, Any] = {}
        self.prereq_targets: Dict[str, Any] = {}
        self.editable: Dict[str, bool] = {}
        self.shared_schema: Any = _UNSET


class AuthorityResolutionManager(SearchableAsset):
    _adm = AuthorityAdmManager()

    # ------------------------------------------------------- search index
    # One index entry per version family (the representative row the list
    # view shows), keyed by family id so new versions don't duplicate hits.

    @staticmethod
    def _search_id(family_id: str) -> str:
        return f"authority-relation::{family_id}"

    def _build_search_index_item(self, db: Session, relation: AuthorityRelationDb) -> Optional[SearchIndexItem]:
        if not getattr(relation, "id", None) or not getattr(relation, "name", None):
            return None
        family_id = getattr(relation, "version_family_id", None) or relation.id
        tags: List[str] = []
        try:
            from src.controller.tags_manager import TagsManager
            tags = [t.fully_qualified_name for t in TagsManager().list_assigned_tags(
                db, entity_id=relation.id, entity_type=ENTITY_TYPE) if getattr(t, "fully_qualified_name", None)]
        except Exception:  # pragma: no cover - tags are best-effort for search
            pass
        domains = entity_domain_repo.get_domains_for_entity(db, entity_type=ENTITY_TYPE, entity_id=relation.id)
        primary = next((d for d in domains if getattr(d, "is_primary", False)), domains[0] if domains else None)
        return SearchIndexItem(
            id=self._search_id(family_id),
            type="authority-relation",
            feature_id=FEATURE_ID,
            title=relation.name,
            description=relation.description or "",
            link=f"/authority-resolution/{relation.id}",
            tags=tags,
            extra_data={
                "status": relation.status,
                "version": relation.version,
                "slug": relation.slug,
                "domain": getattr(primary, "domain_name", None) if primary else None,
                "owner": self._name_of(db, TeamDb, getattr(relation, "owner_team_id", None)),
                "project": self._name_of(db, ProjectDb, getattr(relation, "project_id", None)),
            },
        )

    def _reindex_family(self, db: Session, family_id: str) -> None:
        """Upsert the family's representative row, or drop the entry if the family is gone."""
        try:
            from src.common.version_visibility import collapse_by_family
            rows = authority_relation_repo.get_family_versions(db, family_id=family_id)
            rows = collapse_by_family(rows, elevated_family_ids=set(), is_admin=True)
            item = self._build_search_index_item(db, rows[0]) if rows else None
            if item:
                self._notify_index_upsert(item)
            else:
                self._notify_index_remove(self._search_id(family_id))
        except Exception as e:  # pragma: no cover - index refresh is best-effort
            logger.debug(f"Failed to refresh search entry for AR family {family_id}: {e}")

    def _reindex(self, db: Session, relation: Optional[AuthorityRelationDb]) -> None:
        if relation is not None:
            self._reindex_family(db, getattr(relation, "version_family_id", None) or relation.id)

    def get_search_index_items(self) -> List[SearchIndexItem]:
        from src.common.database import get_session_factory
        session_factory = get_session_factory()
        if not session_factory:
            return []
        items: List[SearchIndexItem] = []
        try:
            with session_factory() as db:
                for relation in self.list_relations(db):
                    item = self._build_search_index_item(db, relation)
                    if item:
                        items.append(item)
        except Exception as e:
            logger.error(f"Error preparing Authority Relations for search: {e}", exc_info=True)
        return items

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _now() -> datetime:
        return datetime.utcnow()

    # ------------------------------------------------ definition and hash (B6)

    @staticmethod
    def _version_tuple(version: Any) -> Tuple[int, ...]:
        parts = [int(p) for p in str(version or "").split(".") if p.isdigit()]
        return tuple(parts) or (0,)

    def _latest_version(self, db: Session, relation: AuthorityRelationDb) -> Optional[AuthorityRelationDb]:
        """The family's highest version string (ties go to the newest row)."""
        family_id = getattr(relation, "version_family_id", None) or relation.id
        best: Optional[AuthorityRelationDb] = None
        for v in authority_relation_repo.get_family_versions(db, family_id=family_id):
            if best is None or self._version_tuple(v.version) > self._version_tuple(best.version):
                best = v
        return best

    def is_editable(self, db: Session, relation: AuthorityRelationDb) -> bool:
        """Only a draft that was never activated, and is the family's latest version, can be edited.

        Active, retired and needs_review versions, and every older version, are
        immutable: a change goes through New Version (B6).
        """
        if relation.status != STATUS_DRAFT or getattr(relation, "activated_at", None) is not None:
            return False
        latest = self._latest_version(db, relation)
        return latest is None or latest.id == relation.id

    @staticmethod
    def _normal_scalars(scalars: Dict[str, Any]) -> Dict[str, Any]:
        """Run the nested evidence values through their models, so a payload that leaves a
        default out and a stored row that holds it are the same definition (review #2)."""
        out = dict(scalars)
        # Scope/params and the rule are hashed in their normalised form, so a re-sent
        # unchanged definition (or a legacy flat blob) is the same definition.
        if out.get("domain_context") is not None:
            out["domain_context"] = arule.normalize_domain_context(out["domain_context"])
        if out.get("rule") is not None:
            out["rule"] = arule.normalize_rule(out["rule"])
        if out.get("evidence_slice") is not None:
            out["evidence_slice"] = _slice_canonical(out["evidence_slice"])
        return out

    @staticmethod
    def _criterion_dict(c: Any) -> Dict[str, Any]:
        return {
            "name": c.name, "rule": c.rule, "failure_message": c.failure_message,
            "direction": c.direction, "weight": c.weight, "dimension": c.dimension,
            "display_order": c.display_order, "enabled": c.enabled,
            "policy_clause_ref": getattr(c, "policy_clause_ref", None),
        }

    @staticmethod
    def _rows(prefetch: Optional["_ListPrefetch"], attr: str, key: str, load: Callable[[], Any]) -> Any:
        """The rows ``load`` reads, or the list prefetch's entry for ``key`` when it has one."""
        if prefetch is not None:
            table = getattr(prefetch, attr)
            if key in table:
                return table[key]
        return load()

    def _stored_view(self, db: Session, relation: AuthorityRelationDb,
                     prefetch: Optional["_ListPrefetch"] = None) -> Dict[str, Any]:
        """The definition as it is stored (see ``authority_definition`` for what it covers)."""
        criteria = [self._criterion_dict(c) for c in self._rows(
            prefetch, "criteria", relation.id,
            lambda: authority_criterion_repo.list_for_relation(db, relation_id=relation.id))]
        prerequisites = [
            {"prerequisite_family_slug": e.prerequisite_family_slug,
             "required": e.required, "display_order": e.display_order}
            for e in self._rows(prefetch, "prerequisites", relation.id,
                                lambda: authority_prerequisite_repo.list_for_relation(db, relation_id=relation.id))
        ]
        refs = [
            {**{k: getattr(r, k) for k in definition.RESOURCE_REF_KEYS},
             "mcp_result_pointer": r.mcp_result_pointer or "$"}
            for r in self._rows(prefetch, "refs", relation.id,
                                lambda: authority_resource_ref_repo.list_for_relation(db, relation_id=relation.id))
        ]
        participants = [
            {k: getattr(a, k, None) for k in definition.PARTICIPANT_KEYS}
            for a in self._rows(prefetch, "affs", relation.id,
                                lambda: authority_affirmation_repo.list_for_relation(db, relation_id=relation.id))
        ]
        scalars = self._normal_scalars({k: getattr(relation, k, None) for k in ("name", *definition.DEFINITION_FIELDS)})
        return definition.definition_view(scalars, criteria, prerequisites, refs, participants)

    def definition_hash(self, db: Session, relation: AuthorityRelationDb,
                        prefetch: Optional["_ListPrefetch"] = None) -> str:
        """The hash of the AR's current definition. Runs and affirmations store it."""
        return definition.definition_hash(self._stored_view(db, relation, prefetch=prefetch))

    def _incoming_view(
        self, db: Session, relation: AuthorityRelationDb, data: Dict[str, Any],
        criteria_rows: Optional[List[Dict[str, Any]]], affirmations: Optional[List[Any]],
        prerequisites: Optional[List[Any]], resource_refs: Optional[List[Any]],
    ) -> Dict[str, Any]:
        """The definition a PUT would produce, in the same canonical form as the stored one.

        A list the PUT doesn't carry is taken from the stored definition.
        """
        stored = self._stored_view(db, relation)
        scalars = self._normal_scalars({k: (data[k] if k in data else getattr(relation, k, None))
                                        for k in ("name", *definition.DEFINITION_FIELDS)})
        if "resolver_auth" in data:
            scalars["resolver_auth"] = data["resolver_auth"] or RESOLVER_AUTH_OBO
        if "dna_max_threshold" in data and data["dna_max_threshold"] is None:
            scalars["dna_max_threshold"] = DEFAULT_DNA_CEILING
        crit = stored["criteria"] if criteria_rows is None else criteria_rows
        prereqs = stored["prerequisites"] if prerequisites is None else list(
            self._prerequisite_rows(prerequisites).values())
        refs = stored["resource_refs"] if resource_refs is None else self._resource_ref_rows(resource_refs)
        parts = stored["participants"] if affirmations is None else [
            self._participant_row(a) for a in affirmations]
        return definition.definition_view(scalars, crit, prereqs, refs, parts)

    @staticmethod
    def _participant_row(item: Any) -> Dict[str, Any]:
        a = item.dict() if hasattr(item, "dict") else dict(item)
        return {
            "principal": a.get("principal"), "principal_type": a.get("principal_type") or "user",
            "role": a.get("role"), "business_role_id": a.get("business_role_id"),
            "role_category": a.get("role_category"),
            "is_approver": a.get("is_approver", True), "is_reviewer": a.get("is_reviewer", False),
            "required": a.get("required", True),
        }

    @staticmethod
    def _prerequisite_rows(prerequisites: List[Any]) -> Dict[str, Dict[str, Any]]:
        """Prerequisite edges as they will be stored: one per slug, the last one wins."""
        rows: Dict[str, Dict[str, Any]] = {}
        for idx, item in enumerate(prerequisites):
            p = item.dict() if hasattr(item, "dict") else dict(item)
            slug = (p.get("prerequisite_family_slug") or "").strip()
            if not slug:
                continue
            rows[slug] = {
                "prerequisite_family_slug": slug,
                "required": bool(p.get("required", True)),
                "display_order": int(p.get("display_order", idx)),
            }
        return rows

    @staticmethod
    def _resource_ref_rows(refs: List[Any]) -> List[Dict[str, Any]]:
        rows: Dict[str, Dict[str, Any]] = {}
        for item in refs:
            r = item.dict() if hasattr(item, "dict") else dict(item)
            field_path = (r.get("field_path") or "").strip()
            if not field_path:
                continue
            rows[field_path] = {
                **{k: r.get(k) for k in definition.RESOURCE_REF_KEYS},
                "field_path": field_path,
                "mcp_result_pointer": r.get("mcp_result_pointer") or "$",
            }
        return list(rows.values())

    def _load_criteria(self, relation: AuthorityRelationDb) -> List[Criterion]:
        """The AR's enabled decision checks as engine ``Criterion`` objects.

        Each check is owned by this AR version (ARF 1.2.0): its DSL ``ASSERT`` rule is
        the condition, and ``direction``/``weight``/``dimension`` are the ARF divergence
        facets. Drives both the runtime gate and the DNA-Coefficient engine.
        """
        out: List[Criterion] = []
        for c in sorted(relation.criteria or [], key=lambda x: (x.display_order or 0)):
            if not getattr(c, "enabled", True):
                continue
            out.append(Criterion(
                # Human-readable label (name) preferred so DNAco divergence reasons
                # and the timeline read cleanly; falls back to the row id.
                code=(c.name or c.id),
                rule=c.rule,
                direction=c.direction or "neutral",
                weight=c.weight if c.weight is not None else 1.0,
                dimension=getattr(c, "dimension", None) or "people",
                message=c.failure_message or None,
                clause=getattr(c, "policy_clause_ref", None) or None,
            ))
        return out

    # Essential elements an AR definition should carry; each missing one raises the
    # 'structural' DNAco dimension. Extensible — add checks here.
    def structural_breakdown(self, relation: AuthorityRelationDb) -> Dict[str, Any]:
        """The AR *definition's* completeness, item by item (A7). ``score`` is 0.0 when complete and
        rises with each essential missing. It is display-only: it never gates a decision or an
        activation. The ``structural`` DNAco dimension is this score, evaluated on the AR itself,
        not on evidence rows."""
        checks = {
            "justification": self._has_justification(relation),                        # documented basis
            "object": bool(relation.object_id),                                        # governs a concrete object
            "evidence_slice": bool((relation.evidence_slice or {}).get("action_codes")),  # evidence slice declared
            "decision_check": any(getattr(c, "enabled", True) for c in (relation.criteria or [])) or arule.has_rule(getattr(relation, "rule", None)),  # an enabled check or rule
            "approver": any(getattr(a, "is_approver", True) for a in (relation.affirmations or [])),  # has an approver
        }
        missing = [key for key, ok in checks.items() if not ok]
        return {
            "score": round(len(missing) / len(checks), 4),
            "items": [{"key": key, "present": ok} for key, ok in checks.items()],
            "missing": missing,
            "display_only": True,
        }

    def _structural_score(self, relation: AuthorityRelationDb) -> float:
        return self.structural_breakdown(relation)["score"]

    @staticmethod
    def _has_justification(relation: AuthorityRelationDb) -> bool:
        """A cited policy reference is the documented basis. Its validity doesn't
        change this (ARF 1.2.0: references are metadata); without a reference the
        legacy free-form justification chain counts."""
        if getattr(relation, "authority_policy_id", None):
            return True
        return bool(relation.justification_chain)

    def _validate_citation(
        self, db: Session, policy_id: Optional[str], clause_refs: Optional[List[str]],
        criteria: Optional[List[Any]], rule: Optional[Dict[str, Any]],
    ) -> Optional[List[str]]:
        """Check an AR's policy reference; returns the cleaned clause labels.

        The reference must exist. Its validity is not checked: a reference is
        metadata (ARF 1.2.0), and a check can enforce validity if the author adds
        one. Clause labels are free text, checked against nothing; they need a
        reference to be cited against.
        """
        refs = [str(r).strip() for r in clause_refs or [] if str(r).strip()]
        cited = list(refs)
        cited += [str((c.dict() if hasattr(c, "dict") else c).get("policy_clause_ref") or "").strip()
                  for c in criteria or []]
        cited += apol._rule_clauses(rule)
        if not policy_id:
            if any(cited):
                raise AuthorityInvalidError("Cite a policy reference before citing its clauses.")
            return refs or None
        if authority_policy_repo.get(db, policy_id) is None:
            raise AuthorityInvalidError(f"Policy reference '{policy_id}' not found.")
        return list(dict.fromkeys(refs)) or None

    # ------------------------------------------------------------------ CRUD

    def create_relation(
        self, db: Session, payload, current_user: Optional[str] = None, caller_is_admin: bool = False,
    ) -> AuthorityRelationDb:
        data = payload.dict() if hasattr(payload, "dict") else dict(payload)
        self._refuse_admin_only_changes(data, None, caller_is_admin)
        self._check_version_format(data.get("version") or "1.0.0")
        self._validate_ceiling(data.get("dna_max_threshold", 0.3))
        self._validate_business_roles(db, data.get("affirmations") or [])
        rel_id = str(uuid.uuid4())

        evidence_slice = _slice_dict(data.get("evidence_slice"))
        schema_override = self._check_schema_override(data.get("adm_schema_override"), None, caller_is_admin)
        self._validate_scoping(db, data)

        domain_context = arule.normalize_domain_context(data.get("domain_context"), strict=True)
        rule = arule.normalize_rule(data.get("rule"))
        # A new AR has no stored checks: its rows are computed once, without a query for its id.
        criteria_rows = self._criteria_rows(db, rel_id, data.get("criteria") or [], existing=[])
        self._check_parameter_references(
            db, rel_id, domain_context=domain_context, rule=rule,
            criteria_rows=criteria_rows, resource_refs=data.get("resource_refs") or [],
        )

        fields = {
            "id": rel_id,
            "slug": data.get("slug"),
            "name": data["name"],
            "description": data.get("description"),
            "status": STATUS_DRAFT,
            "version": data.get("version") or "1.0.0",
            "version_family_id": rel_id,
            "base_name": data.get("name"),
            "actor_role": data.get("actor_role"),
            "actor_identity": data.get("actor_identity"),
            "actor_since": data.get("actor_since"),
            "action": data.get("action"),
            "object_type": data.get("object_type"),
            "object_id": data.get("object_id"),
            "object_resolves_to": data.get("object_resolves_to"),
            "domain_context": domain_context,
            "rule": rule,
            "justification_chain": data.get("justification_chain"),
            "authority_policy_id": data.get("authority_policy_id") or None,
            "policy_clause_refs": self._validate_citation(
                db, data.get("authority_policy_id") or None, data.get("policy_clause_refs"),
                data.get("criteria"), arule.normalize_rule(data.get("rule")),
            ),
            "evidence_slice": evidence_slice,
            "adm_schema_override": schema_override,
            "dna_max_threshold": data.get("dna_max_threshold", 0.3),
            "authority_basis_enforcement": data.get("authority_basis_enforcement") or None,
            "dna_max_age_days": data.get("dna_max_age_days") or None,
            "dna_scoring_config": data.get("dna_scoring_config"),
            "schedule_cron": self._validate_schedule(data.get("schedule_cron")),
            "decision_logic": data.get("decision_logic"),
            "resolver_auth": self._validate_resolver_auth(data.get("resolver_auth")),
            "owner_team_id": data.get("owner_team_id") or None,
            "project_id": data.get("project_id") or None,
            "created_by": current_user,
            "definition_edited_by": current_user,
        }

        relation = authority_relation_repo.create(db, obj_in={k: v for k, v in fields.items() if k in _MODEL_COLUMNS})

        # Domains (multi-domain, mirrors contracts/products/teams).
        domain_ids = data.get("domain_ids") or []
        if domain_ids:
            entity_domain_repo.set_domains_for_entity(
                db, entity_type=ENTITY_TYPE, entity_id=rel_id,
                domain_ids=domain_ids, primary_domain_id=data.get("primary_domain_id"),
                assigned_by=current_user,
            )

        # N-functional affirmation stakeholders.
        self._replace_affirmations(db, rel_id, data.get("affirmations") or [])
        # Author-configurable decision criteria (Compliance Checks).
        self._replace_criteria(db, rel_id, criteria_rows)
        # Prerequisite chain (per-family-slug edges).
        prereqs = data.get("prerequisites")
        if prereqs is not None:
            self._replace_prerequisites(db, relation, prereqs)
        # Typed resource refs (where canonical fields' values come from).
        refs = data.get("resource_refs")
        if refs is not None:
            self._replace_resource_refs(db, rel_id, refs)
        # Polymorphic tags.
        self._set_tags(db, rel_id, getattr(payload, "tags", None), current_user)
        # The collections were loaded (empty) when the row was created; reload
        # them so a resolve in the same session sees the criteria just written.
        db.flush()
        db.expire(relation, ["criteria", "affirmations", "resource_refs"])
        self._reindex(db, relation)
        return relation

    def _set_tags(self, db: Session, relation_id: str, tags: Optional[List[Any]], user_email: Optional[str]) -> None:
        """Best-effort: replace the AR's assigned tags (generic polymorphic tags)."""
        if tags is None:
            return
        try:
            from src.controller.tags_manager import TagsManager
            TagsManager().set_tags_for_entity(
                db, entity_id=relation_id, entity_type=ENTITY_TYPE, tags=list(tags), user_email=user_email,
            )
        except Exception as e:  # pragma: no cover - tag write is best-effort
            logger.warning(f"Could not set tags for AR {relation_id}: {e}")

    def get_relation(self, db: Session, relation_id: str) -> Optional[AuthorityRelationDb]:
        return authority_relation_repo.get(db, relation_id)

    def get_relation_by_slug(self, db: Session, slug: str) -> Optional[AuthorityRelationDb]:
        return authority_relation_repo.get_by_slug(db, slug)

    def _family_active_version(
        self, db: Session, anchor: AuthorityRelationDb
    ) -> Optional[AuthorityRelationDb]:
        """The newest ``active`` version in the anchor's version family, or None."""
        family_id = getattr(anchor, "version_family_id", None) or anchor.id
        versions = authority_relation_repo.get_family_versions(db, family_id=family_id)
        # get_family_versions is created_at desc, so the first active is the newest.
        for v in versions:
            if v.status == STATUS_ACTIVE:
                return v
        return None

    def _family_slug_of(
        self, db: Session, relation: AuthorityRelationDb
    ) -> Optional[str]:
        """The family-level slug for this AR.

        The slug is the stable, family-level ``@id`` an agent uses, but it
        physically lives on one version row (new versions start with no slug
        of their own). Scan sibling versions when the current row has none
        so prerequisite walks, concept lookups and read-dict output stay
        consistent across version bumps.
        """
        if relation.slug:
            return relation.slug
        fam_id = getattr(relation, "version_family_id", None) or relation.id
        for v in authority_relation_repo.get_family_versions(db, family_id=fam_id):
            if v.slug:
                return v.slug
        return None

    @staticmethod
    def _validate_scoping(db: Session, data: Dict[str, Any]) -> None:
        """Normalise ``""`` to ``None`` (the dialogs' "none" choice) and reject
        unknown team/project ids with a ValueError (400) instead of an FK error."""
        for key, model, label in (("owner_team_id", TeamDb, "Team"), ("project_id", ProjectDb, "Project")):
            if key not in data:
                continue
            value = data[key] or None
            data[key] = value
            if value and db.get(model, value) is None:
                raise AuthorityInvalidError(f"{label} '{value}' not found")

    @staticmethod
    def _name_of(db: Session, model, entity_id: Optional[str]) -> Optional[str]:
        if not entity_id:
            return None
        row = db.get(model, entity_id)
        return getattr(row, "name", None) if row else None

    # Settings only an Admin may set or change (permission matrix, ARF 1.2.0):
    # the MCP identity, the DNA ceiling and the recompute schedule.
    _ADMIN_ONLY_FIELDS = ("resolver_auth", "dna_max_threshold", "schedule_cron", "adm_schema_override",
                          "authority_basis_enforcement", "dna_max_age_days")

    @staticmethod
    def _refuse_admin_only_changes(
        data: Dict[str, Any], current: Optional[AuthorityRelationDb], caller_is_admin: bool,
    ) -> None:
        """Refuse a change to an Admin-only setting by a non-Admin.

        ``current`` is None on create, so the baseline is the column default. A
        value that is merely re-sent unchanged is not a change, which keeps an
        Admin's settings editable by a Read-write author.
        """
        if caller_is_admin:
            return

        def normal(field: str, value: Any) -> Any:
            if field == "resolver_auth":
                return value or RESOLVER_AUTH_OBO
            if field == "dna_max_threshold":
                return DEFAULT_DNA_CEILING if value is None else float(value)
            return value or None

        for admin_field in AuthorityResolutionManager._ADMIN_ONLY_FIELDS:
            if admin_field not in data:
                continue
            old = getattr(current, admin_field, None) if current is not None else None
            if normal(admin_field, data[admin_field]) == normal(admin_field, old):
                continue
            raise AuthorityPermissionError(
                f"Only an Admin can change '{admin_field}' on an Authority Relation.",
                field=admin_field, required_level="Admin",
            )

    @staticmethod
    def _check_version_format(version: Any) -> str:
        text = str(version or "")
        if not _SEMVER_RE.fullmatch(text):
            raise AuthorityInvalidVersionError(
                f"Version '{text}' must look like 1.0.0 (major.minor.patch).", version=text,
            )
        return text

    @staticmethod
    def _validate_ceiling(value: Any) -> None:
        """The DNA ceiling is a fraction in [0, 1]; NaN and infinities are refused (B4)."""
        if value is None:
            return
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise AuthorityInvalidError("The DNA-Coefficient (decision-log only) ceiling must be a number between 0 and 1.")
        if not math.isfinite(number) or number < 0 or number > 1:
            raise AuthorityInvalidError(
                "The DNA-Coefficient (decision-log only) ceiling must be between 0 and 1.", value=number,
            )

    @staticmethod
    def _validate_business_roles(db: Session, affirmations: List[Any]) -> None:
        """Each participant's Business Role must exist in Settings (B4)."""
        for item in affirmations or []:
            a = item.dict() if hasattr(item, "dict") else dict(item)
            role_id = a.get("business_role_id")
            if not role_id:
                continue
            try:
                parsed = uuid.UUID(str(role_id))
            except (TypeError, ValueError):
                raise AuthorityInvalidError(f"Business role '{role_id}' does not exist.", role=str(role_id))
            if db.get(BusinessRoleDb, parsed) is None:
                raise AuthorityInvalidError(f"Business role '{role_id}' does not exist.", role=str(role_id))

    @staticmethod
    def _validate_resolver_auth(value: Optional[str]) -> str:
        value = value or RESOLVER_AUTH_OBO
        if value not in _RESOLVER_AUTH_VALUES:
            raise AuthorityInvalidError(
                f"resolver_auth must be one of {_RESOLVER_AUTH_VALUES}, got '{value}'."
            )
        return value

    def list_reusable_checks(
        self, db: Session, category: Optional[str] = None, caller_can_read_compliance: bool = False,
    ) -> List[CompliancePolicyDb]:
        """Active Compliance Checks an author can reuse as criteria (S13).

        Without Compliance read only the ARF checks ("Authority Decision") are
        listed; the Compliance library is not exposed to Authority Resolution.
        """
        q = db.query(CompliancePolicyDb).filter(CompliancePolicyDb.is_active == True)  # noqa: E712
        if not caller_can_read_compliance:
            q = q.filter(CompliancePolicyDb.category == ARF_CHECK_CATEGORY)
        if category:
            q = q.filter(CompliancePolicyDb.category == category)
        return q.order_by(CompliancePolicyDb.name.asc()).all()

    def list_family_slugs(self, db: Session) -> List[Dict[str, Any]]:
        """One ``{family_slug, name, status, version}`` row per slug-carrying
        family, sorted by name. Feeds the Requires picker."""
        slug_by_family: Dict[str, str] = {}
        for r in authority_relation_repo.list_all(db):
            fid = getattr(r, "version_family_id", None) or r.id
            if r.slug and fid not in slug_by_family:
                slug_by_family[fid] = r.slug
        out: List[Dict[str, Any]] = []
        for r in self.list_relations(db):
            fid = getattr(r, "version_family_id", None) or r.id
            family_slug = slug_by_family.get(fid)
            if family_slug:
                out.append({
                    "family_slug": family_slug, "name": r.name,
                    "status": r.status, "version": r.version,
                })
        out.sort(key=lambda x: x["name"].lower())
        return out

    def resolve_relation_ref(
        self, db: Session, ref: str, *, prefer_active: bool = True
    ) -> Optional[AuthorityRelationDb]:
        """Resolve an AR reference the way agents address it.

        * A **UUID** pins an exact version (agents that want a specific revision).
        * A **slug** is the stable, family-level ``@id``: it resolves to the
          family's newest **active** version (``prefer_active``), so an agent
          calling ``ar-promo-emea-north`` always hits the current active rule
          regardless of which version row physically carries the slug. Falls
          back to the anchor row when the family has no active version.
        """
        by_id = authority_relation_repo.get(db, ref)
        if by_id is not None:
            return by_id
        anchor = authority_relation_repo.get_by_slug(db, ref)
        if anchor is None:
            return None
        if prefer_active:
            return self._family_active_version(db, anchor) or anchor
        return anchor

    def list_relations(
        self,
        db: Session,
        domain_ids: Optional[List[str]] = None,
        include_history: bool = False,
        project_id: Optional[str] = None,
        owner_team_id: Optional[str] = None,
    ) -> List[AuthorityRelationDb]:
        """List Authority Relations. By default one representative row per version
        family (latest/best-ranked); ``include_history`` returns every version.

        Each returned row carries a transient ``_version_count`` attribute (the
        number of versions in its family) so ``to_read_dict`` can surface the
        version-count badge without a per-row query.
        """
        if domain_ids:
            ids = entity_domain_repo.find_entity_ids_by_domains(
                db, domain_ids=domain_ids, entity_type=ENTITY_TYPE
            )
            rows = authority_relation_repo.list_by_ids(db, ids)
        else:
            rows = authority_relation_repo.list_all(db)
        if project_id:
            rows = [r for r in rows if r.project_id == project_id]
        if owner_team_id:
            rows = [r for r in rows if r.owner_team_id == owner_team_id]

        from src.common.version_visibility import collapse_by_family, family_counts
        counts = family_counts(rows)
        if not include_history:
            # Governance authoring surface: everyone sees every family member,
            # so collapse with elevated (admin) semantics — draft-first, newest.
            rows = collapse_by_family(rows, elevated_family_ids=set(), is_admin=True)
        for r in rows:
            fid = getattr(r, "version_family_id", None) or r.id
            setattr(r, "_version_count", counts.get(fid, 1))
        return rows

    def update_relation(
        self, db: Session, relation_id: str, payload, current_user: Optional[str] = None,
        caller_is_admin: bool = False,
    ) -> Optional[AuthorityRelationDb]:
        """Edit an AR. Only a draft's definition can change (B6).

        A change to the definition of an active, retired, needs-review or older
        version is refused with ``authority_immutable`` (409): create a New Version.
        Metadata (description, owner, project, domains, tags) can change on any
        version. On a draft, a change to the behaviour hash clears the DNA
        measurement; the affirmations of the earlier definition stop counting
        because their hash no longer matches.
        """
        relation = authority_relation_repo.get(db, relation_id)
        if not relation:
            return None
        data = payload.dict(exclude_unset=True) if hasattr(payload, "dict") else dict(payload)
        self._refuse_admin_only_changes(data, relation, caller_is_admin)
        if "dna_max_threshold" in data:
            self._validate_ceiling(data["dna_max_threshold"])
        if data.get("affirmations") is not None:
            self._validate_business_roles(db, data["affirmations"])

        domain_ids = data.pop("domain_ids", None)
        primary_domain_id = data.pop("primary_domain_id", None)
        affirmations = data.pop("affirmations", None)
        criteria = data.pop("criteria", None)
        prerequisites = data.pop("prerequisites", None)
        resource_refs = data.pop("resource_refs", None)

        if "evidence_slice" in data:
            data["evidence_slice"] = _slice_dict(data["evidence_slice"])
        if "adm_schema_override" in data:
            data["adm_schema_override"] = self._check_schema_override(
                data["adm_schema_override"], relation.adm_schema_override, caller_is_admin)

        self._validate_scoping(db, data)
        if "resolver_auth" in data:
            data["resolver_auth"] = self._validate_resolver_auth(data["resolver_auth"])
        if "schedule_cron" in data:
            # Validate only a schedule that changes: a stored value re-sent as it is is left alone
            # (no rewrite, no definition-hash change, and no refusal of a value stored before validation).
            if (data["schedule_cron"] or "").strip() == (relation.schedule_cron or "").strip():
                data.pop("schedule_cron")
            else:
                data["schedule_cron"] = self._validate_schedule(data["schedule_cron"])
        if "domain_context" in data:
            # Each part sent (scope / params) replaces that part; the other stays.
            data["domain_context"] = arule.merge_domain_context(relation.domain_context, data["domain_context"])
        if "rule" in data:
            data["rule"] = arule.normalize_rule(data["rule"])
        if {"authority_policy_id", "policy_clause_refs", "rule"} & data.keys() or criteria is not None:
            if "authority_policy_id" in data:
                data["authority_policy_id"] = data["authority_policy_id"] or None
            policy_id = data.get("authority_policy_id", relation.authority_policy_id)
            # Dropping the policy drops every clause citation with it: the AR's,
            # its rule items' and its checks'.
            refs = data.get("policy_clause_refs", relation.policy_clause_refs if policy_id else None)
            if not policy_id:
                refs = None
                data["rule"] = _strip_rule_clauses(data["rule"] if "rule" in data else relation.rule)
                if criteria is not None:
                    criteria = [_without_clause(c) for c in criteria]
                else:
                    for c in relation.criteria or []:
                        c.policy_clause_ref = None
            existing_criteria = [{"policy_clause_ref": c.policy_clause_ref} for c in relation.criteria or []]
            data["policy_clause_refs"] = self._validate_citation(
                db, policy_id, refs,
                criteria if criteria is not None else existing_criteria,
                data["rule"] if "rule" in data else relation.rule,
            )

        before = self._stored_view(db, relation)
        criteria_rows = None if criteria is None else self._criteria_rows(db, relation_id, criteria)
        incoming = self._incoming_view(db, relation, data, criteria_rows, affirmations, prerequisites, resource_refs)
        definition_changes = definition.definition_fingerprint(before) != definition.definition_fingerprint(incoming)
        editable = self.is_editable(db, relation)
        if editable and definition_changes:
            self._check_parameter_references(
                db, relation_id,
                domain_context=data.get("domain_context", relation.domain_context),
                rule=data["rule"] if "rule" in data else getattr(relation, "rule", None),
                criteria_rows=criteria_rows, resource_refs=resource_refs,
            )
        if not editable:
            if definition_changes:
                raise AuthorityImmutableError(
                    "Only a draft can be edited. Create a New Version to change this Authority Relation.",
                    status=relation.status, version=relation.version,
                )
            # Metadata only: the definition is unchanged, so nothing in it is written.
            for key in ("name", *definition.DEFINITION_FIELDS):
                data.pop(key, None)
            criteria = criteria_rows = affirmations = prerequisites = resource_refs = None

        update_data = {k: v for k, v in data.items() if k in _MODEL_COLUMNS}
        # Keep base_name in step with a renamed AR so the family label stays right.
        if "name" in update_data:
            update_data.setdefault("base_name", update_data["name"])
        if editable and definition_changes:
            update_data["definition_edited_by"] = current_user
        relation = authority_relation_repo.update(db, db_obj=relation, obj_in=update_data)

        if domain_ids is not None:
            entity_domain_repo.set_domains_for_entity(
                db, entity_type=ENTITY_TYPE, entity_id=relation_id,
                domain_ids=domain_ids, primary_domain_id=primary_domain_id,
                assigned_by=current_user,
            )
        if affirmations is not None:
            self._replace_affirmations(db, relation_id, affirmations)
        if criteria_rows is not None:
            self._replace_criteria(db, relation_id, criteria_rows)
        if prerequisites is not None:
            self._replace_prerequisites(db, relation, prerequisites)
        if resource_refs is not None:
            self._replace_resource_refs(db, relation_id, resource_refs)
        # Polymorphic tags (only when the caller supplied the field).
        self._set_tags(db, relation_id, getattr(payload, "tags", None), current_user)

        # Replace helpers bulk-delete without session sync; drop the stale
        # selectin-loaded collections before comparing the stored definition again.
        db.flush()
        db.expire(relation, ["criteria", "affirmations"])
        if editable and definition_changes:
            after = self._stored_view(db, relation)
            if definition.definition_hash(after) != definition.definition_hash(before):
                relation = authority_relation_repo.update(db, db_obj=relation, obj_in={
                    "dna_magnitude": None, "dna_direction": None,
                    "dna_dimensions": None, "dna_measured_at": None,
                })
                self._log_timeline(
                    db, relation_id,
                    "Definition changed: the DNA-Coefficient (decision-log only) and the affirmations of the earlier "
                    "definition no longer count. Measure and affirm this draft again.",
                )
        self._reindex(db, relation)
        return relation

    def delete_relation(self, db: Session, relation_id: str) -> bool:
        """Delete one AR version without breaking its family's identity.

        The family anchor (``id == version_family_id``) can only go once it is the
        last version, because semantic links key on it. A slug on a deleted
        non-anchor row moves to the newest remaining version. Deleting the last
        version also removes its prerequisite edges and concept links, and is
        refused while other ARs still require its slug. Raises ``ValueError``.
        """
        relation = authority_relation_repo.get(db, relation_id)
        if not relation:
            return False
        # Recorded decisions (resolves made with record=true, through MCP or REST) and any activation
        # are history. A DNA measurement's evidence rows are not: an abandoned draft can be deleted,
        # and its runs and evidence rows go with it (review #8).
        # A prerequisite row is this version's verdict in another decision, so it is history too.
        recorded = db.query(AuthorityDecisionDb).filter(
            AuthorityDecisionDb.relation_id == relation_id,
            AuthorityDecisionDb.source.in_(
                (DECISION_SOURCE_MCP, DECISION_SOURCE_REST, DECISION_SOURCE_PREREQUISITE)),
        ).count()
        # activated_at is set on the first activation; a version retired straight from draft
        # was never activated and stays deletable.
        ever_active = getattr(relation, "activated_at", None) is not None or relation.status == STATUS_ACTIVE
        if recorded or ever_active:
            raise AuthorityHasHistoryError(
                "This version has recorded decisions or was activated, so it cannot be deleted. "
                "Retire it instead, so its history is kept.",
                decisions=recorded, activated=ever_active,
            )
        for row in db.query(AuthorityDecisionDb).filter(AuthorityDecisionDb.relation_id == relation_id).all():
            db.delete(row)
        for row in db.query(AuthorityDnaRunDb).filter(AuthorityDnaRunDb.relation_id == relation_id).all():
            db.delete(row)
        db.flush()
        family_id = getattr(relation, "version_family_id", None) or relation.id
        others = [v for v in authority_relation_repo.get_family_versions(db, family_id=family_id)
                  if v.id != relation.id]
        if others:
            if relation.id == family_id:
                raise AuthorityInvalidError(
                    "This is the first version of its family; delete the newer versions first."
                )
            if relation.slug:
                slug = relation.slug
                relation.slug = None
                db.flush()
                others[0].slug = slug
                db.flush()
        else:
            slug = self._family_slug_of(db, relation)
            if slug:
                dependents = sorted({
                    self._family_slug_of(db, owner)
                    for owner in (authority_relation_repo.get(db, e.relation_id)
                                  for e in authority_prerequisite_repo.list_dependents(
                                      db, prerequisite_family_slug=slug))
                    if owner is not None and owner.id != relation.id
                } - {None})
                if dependents:
                    raise AuthorityInvalidError(
                        f"Authority Relation '{slug}' is a prerequisite of {', '.join(dependents)}; "
                        "remove those edges first."
                    )
            from src.db_models.semantic_links import EntitySemanticLinkDb
            db.query(EntitySemanticLinkDb).filter(
                EntitySemanticLinkDb.entity_type == ENTITY_TYPE,
                EntitySemanticLinkDb.entity_id == family_id,
            ).delete(synchronize_session=False)
        authority_prerequisite_repo.delete_for_relation(db, relation_id=relation_id)
        entity_domain_repo.remove_all_for_entity(db, entity_type=ENTITY_TYPE, entity_id=relation_id)
        authority_relation_repo.remove(db, id=relation_id)
        db.flush()
        self._reindex_family(db, family_id)
        return True

    # --------------------------------------------------------- versioning

    # Definition fields carried onto a new version snapshot (everything that
    # describes the *rule*, not its measured/observed state). DNAco results,
    # usage counters, maturity cache and lifecycle status are deliberately
    # reset so the new draft starts unmeasured.
    _VERSION_COPY_FIELDS = (
        "actor_role", "actor_identity", "actor_since", "action",
        "object_type", "object_id", "object_resolves_to",
        "domain_context", "rule", "justification_chain", "authority_policy_id", "policy_clause_refs",
        "decision_logic",
        "evidence_slice", "adm_schema_override",
        "dna_max_threshold", "dna_scoring_config", "schedule_cron",
        "authority_basis_enforcement", "dna_max_age_days",
        "resolver_auth", "owner_team_id", "project_id",
    )

    def get_relation_versions(self, db: Session, relation_id: str) -> List[AuthorityRelationDb]:
        """Every version in the AR's family, newest first (mirrors get_product_versions)."""
        source = authority_relation_repo.get(db, relation_id)
        if not source:
            raise AuthorityInvalidError("Authority Relation not found")
        family_id = getattr(source, "version_family_id", None) or source.id
        return authority_relation_repo.get_family_versions(db, family_id=family_id)

    def create_new_version(
        self,
        db: Session,
        relation_id: str,
        new_version: str,
        change_summary: Optional[str] = None,
        current_user: Optional[str] = None,
    ) -> Optional[AuthorityRelationDb]:
        """Snapshot an AR into a new immutable version (DP/DC parity).

        Deep-clones the definition into a fresh row in the same version family:
        the ARF tuple + evidence + config fields, plus the criteria, affirmations,
        domains and tags. DNAco results, usage counters and maturity cache are
        reset and the new version starts as a ``draft``. The source row is left
        untouched. Returns ``None`` if the source AR does not exist.
        """
        source = authority_relation_repo.get(db, relation_id)
        if not source:
            return None
        new_version = self._check_version_format(new_version)
        family_id = getattr(source, "version_family_id", None) or source.id
        if any(v.version == new_version for v in authority_relation_repo.get_family_versions(db, family_id=family_id)):
            raise AuthorityDuplicateVersionError(
                f"Version {new_version} already exists in this family.", version=new_version,
            )

        new_id = str(uuid.uuid4())
        base_name = getattr(source, "base_name", None) or source.name

        fields = {
            "id": new_id,
            "slug": None,  # slug is unique; a new version gets its own (author can set later)
            "name": source.name,
            "description": source.description,
            "status": STATUS_DRAFT,
            "version": new_version,
            "version_family_id": family_id,
            "parent_relation_id": source.id,
            "base_name": base_name,
            "change_summary": change_summary,
            "created_by": current_user,
            "definition_edited_by": current_user,
        }
        for f in self._VERSION_COPY_FIELDS:
            fields[f] = getattr(source, f, None)

        relation = authority_relation_repo.create(
            db, obj_in={k: v for k, v in fields.items() if k in _MODEL_COLUMNS}
        )

        # Carry the source's domain assignments onto the new version (primary flag kept).
        domains = entity_domain_repo.get_domains_for_entity(db, entity_type=ENTITY_TYPE, entity_id=source.id)
        if domains:
            entity_domain_repo.set_domains_for_entity(
                db, entity_type=ENTITY_TYPE, entity_id=new_id,
                domain_ids=[d.domain_id for d in domains],
                primary_domain_id=next((d.domain_id for d in domains if d.is_primary), None),
                assigned_by=current_user,
            )

        # Carry the source's tags onto the new version (#859 review: they were dropped). The tag
        # repository takes AssignedTagCreate objects, by tag id, so the values are kept as assigned.
        try:
            from src.controller.tags_manager import TagsManager
            from src.models.tags import AssignedTagCreate
            assigned = TagsManager().list_assigned_tags(db, entity_id=source.id, entity_type=ENTITY_TYPE)
            if assigned:
                TagsManager().set_tags_for_entity(
                    db, entity_id=new_id, entity_type=ENTITY_TYPE,
                    tags=[AssignedTagCreate(tag_id=t.tag_id, assigned_value=t.assigned_value) for t in assigned],
                    user_email=current_user, commit=False,
                )
        except Exception as e:  # pragma: no cover - tag copy is best-effort, like the read
            logger.warning(f"Could not copy tags from AR {source.id} to {new_id}: {e}")

        # Clone the version's own decision checks (each version owns its copy).
        for c in authority_criterion_repo.list_for_relation(db, relation_id=source.id):
            authority_criterion_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": new_id,
                "name": c.name,
                "rule": c.rule,
                "failure_message": c.failure_message,
                "direction": c.direction,
                "weight": c.weight,
                "dimension": getattr(c, "dimension", "people"),
                "display_order": c.display_order,
                "enabled": c.enabled,
                "copied_from": c.copied_from,
                "policy_clause_ref": getattr(c, "policy_clause_ref", None),
            })

        # Clone affirmation participants, resetting their affirmed/review state.
        src_affs = authority_affirmation_repo.list_for_relation(db, relation_id=source.id)
        for a in src_affs:
            is_reviewer = getattr(a, "is_reviewer", False)
            authority_affirmation_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": new_id,
                "role": a.role,
                "business_role_id": getattr(a, "business_role_id", None),
                "role_category": getattr(a, "role_category", None),
                "principal": a.principal,
                "principal_type": a.principal_type,
                "is_approver": getattr(a, "is_approver", True),
                "is_reviewer": is_reviewer,
                "required": a.required,
                "affirmed": False,
                "review_status": "pending" if is_reviewer else "na",
                "sort_order": a.sort_order,
            })

        # Clone typed resource refs (definition, not cache).
        for r in authority_resource_ref_repo.list_for_relation(db, relation_id=source.id):
            authority_resource_ref_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": new_id,
                "field_path": r.field_path,
                "ref_type": r.ref_type,
                "literal_value": r.literal_value,
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
                "mcp_service_name": r.mcp_service_name,
                "mcp_tool_name": r.mcp_tool_name,
                "mcp_params": r.mcp_params,
                "mcp_result_pointer": r.mcp_result_pointer or "$",
            })

        # Clone the tags with their values. A failed copy fails the new version: a version
        # without the tags its source had would be a different snapshot.
        from src.controller.tags_manager import TagsManager
        tm = TagsManager()
        tags_payload = [
            AssignedTagCreate(tag_fqn=t.fully_qualified_name, assigned_value=t.assigned_value)
            for t in tm.list_assigned_tags(db, entity_id=source.id, entity_type=ENTITY_TYPE)
            if getattr(t, "fully_qualified_name", None)
        ]
        if tags_payload:
            tm.set_tags_for_entity(db, entity_id=new_id, entity_type=ENTITY_TYPE, tags=tags_payload,
                                   user_email=current_user, commit=False)

        # Owners and metadata (rich text and links; documents stay with their source).
        for owner in db.query(BusinessOwnerDb).filter(
            BusinessOwnerDb.object_type == ENTITY_TYPE,
            BusinessOwnerDb.object_id == source.id,
            BusinessOwnerDb.is_active.is_(True),
        ).all():
            db.add(BusinessOwnerDb(
                id=uuid.uuid4(), object_type=ENTITY_TYPE, object_id=new_id,
                user_email=owner.user_email, user_name=owner.user_name,
                role_id=owner.role_id, is_active=True,
            ))
        for row in db.query(RichTextMetadataDb).filter(
            RichTextMetadataDb.entity_type == ENTITY_TYPE,
            RichTextMetadataDb.entity_id == source.id,
            RichTextMetadataDb.is_shared.is_(False),
        ).all():
            db.add(RichTextMetadataDb(
                id=uuid.uuid4(), entity_id=new_id, entity_type=ENTITY_TYPE, title=row.title,
                short_description=row.short_description, content_markdown=row.content_markdown,
                is_shared=False, level=row.level, inheritable=row.inheritable,
                created_by=current_user, updated_by=current_user,
            ))
        for row in db.query(LinkMetadataDb).filter(
            LinkMetadataDb.entity_type == ENTITY_TYPE,
            LinkMetadataDb.entity_id == source.id,
            LinkMetadataDb.is_shared.is_(False),
        ).all():
            db.add(LinkMetadataDb(
                id=uuid.uuid4(), entity_id=new_id, entity_type=ENTITY_TYPE, title=row.title,
                short_description=row.short_description, url=row.url, is_shared=False,
                level=row.level, inheritable=row.inheritable,
                created_by=current_user, updated_by=current_user,
            ))
        db.flush()

        # The prerequisite edges this version declares are copied; the copy is its own.
        for edge in authority_prerequisite_repo.list_for_relation(db, relation_id=source.id):
            authority_prerequisite_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": new_id,
                "prerequisite_family_slug": edge.prerequisite_family_slug,
                "prerequisite_version_id": edge.prerequisite_version_id,
                "required": edge.required,
                "display_order": edge.display_order,
                "notes": edge.notes,
            })

        self._log_timeline(
            db, new_id,
            f"Version {new_version} created from {source.version} (family {family_id}).",
        )
        self._reindex(db, relation)
        return relation

    # ------------------------------------------------------- affirmations

    @staticmethod
    def _participant_key(principal: Any, principal_type: Any, role_id: Any, role: Any,
                         is_approver: Any, is_reviewer: Any) -> Tuple:
        return (str(principal or "").strip().casefold(), principal_type or "user",
                role_id or role, bool(is_approver), bool(is_reviewer))

    def _replace_affirmations(self, db: Session, relation_id: str, affirmations: List[Any]) -> None:
        """Replace participants, carrying affirmation/review state over for any
        participant that is unchanged (same principal, type, role and duties), so
        re-saving an AR doesn't wipe its sign-offs."""
        prior = {}
        for old in authority_affirmation_repo.list_for_relation(db, relation_id=relation_id):
            prior[self._participant_key(
                old.principal, old.principal_type, getattr(old, "business_role_id", None), old.role,
                getattr(old, "is_approver", True), getattr(old, "is_reviewer", False),
            )] = old
        carried = {
            k: {f: getattr(o, f, None) for f in (
                "affirmed", "affirmed_by", "affirmed_at", "notes", "definition_hash",
                "review_status", "review_answers", "review_request_id",
            )}
            for k, o in prior.items()
        }
        authority_affirmation_repo.delete_for_relation(db, relation_id=relation_id)
        for idx, aff in enumerate(affirmations):
            a = aff.dict() if hasattr(aff, "dict") else dict(aff)
            is_reviewer = a.get("is_reviewer", False)
            keep = carried.get(self._participant_key(
                a["principal"], a.get("principal_type", "user"), a.get("business_role_id"), a["role"],
                a.get("is_approver", True), is_reviewer,
            )) or {}
            authority_affirmation_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": relation_id,
                "role": a["role"],
                "business_role_id": a.get("business_role_id"),
                "role_category": a.get("role_category"),
                "principal": a["principal"],
                "principal_type": a.get("principal_type", "user"),
                "is_approver": a.get("is_approver", True),
                "is_reviewer": is_reviewer,
                "required": a.get("required", True),
                "affirmed": bool(keep.get("affirmed")),
                "affirmed_by": keep.get("affirmed_by"),
                "affirmed_at": keep.get("affirmed_at"),
                "definition_hash": keep.get("definition_hash"),
                "notes": keep.get("notes"),
                "review_status": keep.get("review_status") or ("pending" if is_reviewer else "na"),
                "review_answers": keep.get("review_answers"),
                "review_request_id": keep.get("review_request_id"),
                "sort_order": a.get("sort_order", idx),
            })

    # ------------------------------------------------------- decision criteria

    # Direction values the DNA engine signs; anything else is refused on save.
    _CRITERION_DIRECTIONS = ("actual-exceeds-documented", "documented-exceeds-actual", "neutral")
    # Provenance kinds the system writes: copied from Compliance, from an ARF template, or
    # migrated from a Compliance link by ak6 (the UI echoes that one back).
    _COPIED_KINDS = ("compliance", "template", "migrated")

    @staticmethod
    def _checked_weight(value: Any) -> float:
        """A check weight, validated by the rule module's weight check (N5, #1491-5). 0 stays 0; None is 1.0."""
        if value is None:
            return 1.0
        try:
            return arule.checked_weight(value, "A check")
        except arule.RuleInvalidError as e:
            raise AuthorityInvalidError(str(e)) from e

    @classmethod
    @classmethod
    def _copied_from(cls, value: Any) -> Optional[Dict[str, str]]:
        """Provenance for a copied check: ``{kind, label, id?, key?}``. Stored, never linked.

        Every kind the system writes is accepted (compliance, template, and migrated from
        ak6, which the UI echoes back). A matched existing check keeps its stored value
        (see ``_normalise_criterion``).
        """
        if not value:
            return None
        kind = str(value.get("kind") or "")
        if kind not in cls._COPIED_KINDS:
            raise AuthorityInvalidError(f"Unknown check provenance '{kind}'.")
        out = {"kind": kind, "label": str(value.get("label") or "")[:200]}
        if value.get("id"):
            out["id"] = str(value["id"])[:64]
        if value.get("key"):
            out["key"] = str(value["key"])[:64]
        return out
    def _normalise_criterion(self, item: Any, idx: int, existing: Optional[Any] = None) -> Dict[str, Any]:
        """One check as the row it is stored as. Validates it; raises AuthorityInvalidError.

        ``existing`` is the stored row this input matches, if any. For an ARF template the
        rule and failure message come from the registry only when the check is first added;
        a saved check keeps its stored rule (review #6: the template key is provenance).
        A matched check also keeps its stored provenance. ``order`` defaults to the position.
        """
        c = item.dict() if hasattr(item, "dict") else dict(item)
        template = None
        if c.get("template_key"):
            template = get_template(c["template_key"])
            if template is None:
                raise AuthorityInvalidError(f"Unknown ARF check template '{c['template_key']}'.")
        stored_provenance = dict(existing.copied_from) if existing is not None and existing.copied_from else None
        if template is not None:
            # A saved row of this template keeps its stored rule, message, dimension and provenance.
            kept = existing is not None and bool(stored_provenance) and stored_provenance.get("key") == template.key
            rule = existing.rule if kept else template.rule
            failure_message = existing.failure_message if kept else template.failure_message
            copied_from: Optional[Dict[str, str]] = stored_provenance if kept else {
                "kind": "template", "label": template.name, "key": template.key}
            direction = c.get("direction") or (existing.direction if kept else template.direction)
            dimension = c.get("dimension") or (existing.dimension if kept else template.dimension)
            name = (c.get("name") or "").strip() or template.name
        else:
            rule = (c.get("rule") or "").strip()
            failure_message = c.get("failure_message") or None
            copied_from = stored_provenance or self._copied_from(c.get("copied_from"))
            direction = c.get("direction") or "neutral"
            dimension = c.get("dimension") or "people"
            name = (c.get("name") or "").strip() or f"Check {idx + 1}"
        if not rule:
            raise AuthorityInvalidError(f"Check {idx + 1} needs a rule.")
        if not authority_dna.has_assert_clause(rule):
            rule = "ASSERT " + rule
        parse_error = authority_dna.rule_parse_error(rule)
        if parse_error:
            raise AuthorityInvalidError(f"Check rule {rule!r} does not parse: {parse_error}")
        if direction not in self._CRITERION_DIRECTIONS:
            raise AuthorityInvalidError(f"Check direction '{direction}' is not one of {self._CRITERION_DIRECTIONS}.")
        order = c.get("order")
        return {
            "name": name[:200],
            "rule": rule,
            "failure_message": failure_message,
            "direction": direction,
            "weight": self._checked_weight(c.get("weight")),
            "dimension": dimension,
            "display_order": idx if order is None else int(order),
            "enabled": bool(c.get("enabled", True)),
            "copied_from": copied_from,
            "policy_clause_ref": (c.get("policy_clause_ref") or "").strip() or None,
        }

    def _criteria_rows(
        self, db: Session, relation_id: str, criteria: List[Any], existing: Optional[List[Any]] = None,
    ) -> List[Dict[str, Any]]:
        """The stored form of each input check, matched to the AR's existing checks.

        A check matches by its ``id``, or for a template by its template key (the first
        unmatched one). The save computes these rows once and uses them for the
        definition hash, the parameter check and the write. ``existing`` is None to read
        the stored checks; a new AR passes ``[]`` and reads nothing.
        """
        if existing is None:
            existing = list(authority_criterion_repo.list_for_relation(db, relation_id=relation_id))
        by_id = {e.id: e for e in existing}
        used: set = set()
        rows: List[Dict[str, Any]] = []
        for idx, item in enumerate(criteria):
            c = item.dict() if hasattr(item, "dict") else dict(item)
            match = None
            if c.get("id") and c["id"] in by_id and c["id"] not in used:
                match = by_id[c["id"]]
            elif c.get("template_key"):
                match = next((e for e in existing if e.id not in used
                              and (e.copied_from or {}).get("kind") == "template"
                              and (e.copied_from or {}).get("key") == c["template_key"]), None)
            if match is not None:
                used.add(match.id)
            rows.append(self._normalise_criterion(item, idx, existing=match))
        return rows

    def _check_parameter_references(
        self, db: Session, relation_id: str, *, domain_context: Any, rule: Any,
        criteria_rows: Optional[List[Dict[str, Any]]], resource_refs: Optional[List[Any]],
    ) -> None:
        """Refuse a ``ctx.<name>`` in the rule or a check that the AR doesn't define (#1491-1).

        Defined: a domain-context parameter, or a ``domain_context.<name>`` resource ref
        (both are ``ctx.<name>`` at resolve time). ``criteria_rows`` (the save's rows) and
        ``resource_refs`` (the input) are the new state; ``None`` reads the stored ones.
        """
        normalized = arule.normalize_domain_context(domain_context)
        known = set(normalized["params"])
        if resource_refs is None:
            fields = [r.field_path for r in authority_resource_ref_repo.list_for_relation(db, relation_id=relation_id)]
        else:
            fields = [(item.dict() if hasattr(item, "dict") else dict(item)).get("field_path") for item in resource_refs]
        known.update(k for k in (arule.ref_param_key(f) for f in fields) if k)
        texts = [c.rule for c in arule.compile_rule(rule)]
        if criteria_rows is None:
            texts += [row.rule for row in authority_criterion_repo.list_for_relation(db, relation_id=relation_id)]
        else:
            texts += [row["rule"] for row in criteria_rows]
        request_fields = [
            arule.scope_key(s["leftOperand"]) for s in normalized["scope"]
            if isinstance(s, dict) and s.get("leftOperand")
        ]
        arule.check_parameter_references(texts, known, request_fields)
        unknown_facts = adm.unknown_fact_references(texts)
        if unknown_facts:
            raise AuthorityInvalidError(
                f"The rule reads {', '.join('fact.' + n for n in unknown_facts)}, which is not a resolve-time fact.",
                parameters=unknown_facts,
            )

    def _replace_criteria(self, db: Session, relation_id: str, rows: List[Dict[str, Any]]) -> None:
        """Replace the AR version's own decision checks with the save's rows (ARF 1.2.0, B7 / S12).

        Each check is stored on this version's row, so no Compliance Check is created
        or linked: saving the AR never duplicates checks, and a Compliance edit can't
        change it. ``rows`` come from :meth:`_criteria_rows`, already validated.
        """
        authority_criterion_repo.delete_for_relation(db, relation_id=relation_id)
        for row in rows:
            authority_criterion_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": relation_id,
                **row,
            })

    def _cycle_would_close(
        self, db: Session, head_slug: str, candidate_prereq_slug: str,
    ) -> bool:
        """Would adding (``head_slug`` → ``candidate_prereq_slug``) close a cycle?

        Walks the candidate upstream family's own edges, through each family's
        active version; if ``head_slug`` appears in that closure the new edge
        would form a cycle. Called on save so authors never land an edge the
        resolve-time detector would have to abort on.
        """
        if head_slug == candidate_prereq_slug:
            return True
        seen = {candidate_prereq_slug}
        stack = [candidate_prereq_slug]
        while stack:
            slug = stack.pop()
            upstream = self.resolve_relation_ref(db, slug)
            if upstream is None:
                continue
            for e in authority_prerequisite_repo.list_for_relation(db, relation_id=upstream.id):
                if e.prerequisite_family_slug == head_slug:
                    return True
                if e.prerequisite_family_slug not in seen:
                    seen.add(e.prerequisite_family_slug)
                    stack.append(e.prerequisite_family_slug)
        return False

    def _replace_prerequisites(
        self, db: Session, relation: AuthorityRelationDb, prerequisites: List[Any],
    ) -> None:
        """Replace the prerequisite edges this AR version declares (B7).

        Each edge is owned by ``relation``, so another version's edges are never
        touched. The target is a family slug, resolved to its active version at
        eval time; ``prerequisite_version_id`` records the version seen at save.
        Rejects self-loops and any edge whose upstream family already depends on
        this one through its own prerequisites. The AR needs a family slug first,
        since other ARs name it by that slug.
        """
        head_slug = self._family_slug_of(db, relation)
        if head_slug is None:
            if prerequisites:
                raise AuthorityInvalidError(
                    "Authority Relation needs a slug before prerequisites can be set "
                    "— other Authority Relations name it by that stable family-level @id."
                )
            return
        normalised: Dict[str, Dict[str, Any]] = {}
        for idx, item in enumerate(prerequisites):
            p = item.dict() if hasattr(item, "dict") else dict(item)
            slug = (p.get("prerequisite_family_slug") or "").strip()
            if not slug:
                continue
            if slug == head_slug:
                raise AuthorityInvalidError(
                    f"An Authority Relation cannot require itself ({slug})."
                )
            target = authority_relation_repo.get_by_slug(db, slug)
            if target is None:
                raise AuthorityInvalidError(
                    f"Prerequisite '{slug}' does not match any Authority Relation slug."
                )
            if self._cycle_would_close(db, head_slug, slug):
                raise AuthorityInvalidError(
                    f"Adding '{slug}' as a prerequisite of '{head_slug}' would close a cycle."
                )
            upstream = self.resolve_relation_ref(db, slug)
            normalised[slug] = {
                "required": bool(p.get("required", True)),
                "display_order": int(p.get("display_order", idx)),
                "notes": p.get("notes"),
                "prerequisite_version_id": upstream.id if upstream is not None else None,
            }
        authority_prerequisite_repo.delete_for_relation(db, relation_id=relation.id)
        for slug, cfg in normalised.items():
            authority_prerequisite_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": relation.id,
                "prerequisite_family_slug": slug,
                **cfg,
            })

    def list_prerequisites(
        self, db: Session, relation: AuthorityRelationDb, prefetch: Optional["_ListPrefetch"] = None,
    ) -> List[Dict[str, Any]]:
        """The AR's declared prerequisites with each upstream slug resolved
        for display (name + status of the active family version)."""
        edges = self._rows(prefetch, "prerequisites", relation.id,
                           lambda: authority_prerequisite_repo.list_for_relation(db, relation_id=relation.id))
        out: List[Dict[str, Any]] = []
        for e in edges:
            if prefetch is not None and e.prerequisite_family_slug in prefetch.prereq_targets:
                target = prefetch.prereq_targets[e.prerequisite_family_slug]
            else:
                target = self.resolve_relation_ref(db, e.prerequisite_family_slug)
            out.append({
                "prerequisite_family_slug": e.prerequisite_family_slug,
                "required": e.required,
                "display_order": e.display_order,
                "notes": e.notes,
                "name": target.name if target else None,
                "status": target.status if target else None,
                "version": target.version if target else None,
                "resolved_id": target.id if target else None,
            })
        return out

    # --------------------------------------------------------- resource refs

    # Author-selectable ref types; ``mcp_tool`` is accepted but stays a
    # no-op resolve until the MCP resolver lands (ARF v2 commit 4).
    _REF_TYPES = ("literal", "ontos_entity", "mcp_tool")
    # Ontos entity types we know how to resolve against today. The dispatch
    # in :meth:`_resolve_ontos_entity` is a thin table so adding another
    # type later is a two-line change.
    _ONTOS_ENTITY_TYPES = ("business_concept", "data_product", "data_domain")

    def _replace_resource_refs(
        self, db: Session, relation_id: str, refs: List[Any],
    ) -> None:
        """Replace the AR's typed resource refs (delete + recreate).

        Mirrors ``_replace_criteria`` / ``_replace_prerequisites``:
        validates each row, dedupes by ``field_path`` (last writer wins),
        and persists. The AR's own scalar columns stay untouched — ref
        rows record *where* a value came from, not *what* it currently is.
        Call sites: ``create_relation`` and ``update_relation``.
        """
        normalised: Dict[str, Dict[str, Any]] = {}
        for item in refs:
            r = item.dict() if hasattr(item, "dict") else dict(item)
            field_path = (r.get("field_path") or "").strip()
            ref_type = (r.get("ref_type") or "").strip()
            if not field_path:
                continue
            if field_path.startswith("domain_context.") and arule.ref_param_key(field_path) is None:
                raise AuthorityInvalidError(
                    f"Resource ref '{field_path}' must name one parameter: domain_context.<name>.")
            if ref_type not in self._REF_TYPES:
                raise AuthorityInvalidError(
                    f"Resource ref for '{field_path}' has unknown ref_type "
                    f"'{ref_type}' — expected one of {self._REF_TYPES}."
                )
            if ref_type == "literal":
                # literal_value may legitimately be an empty string, but
                # ``None`` is treated as "no ref row" by the resolver, so
                # catch that at the write boundary.
                if r.get("literal_value") is None:
                    raise AuthorityInvalidError(
                        f"Literal resource ref for '{field_path}' is missing literal_value."
                    )
            elif ref_type == "ontos_entity":
                entity_type = (r.get("entity_type") or "").strip()
                entity_id = (r.get("entity_id") or "").strip()
                if not entity_type or not entity_id:
                    raise AuthorityInvalidError(
                        f"Ontos-entity resource ref for '{field_path}' needs both "
                        "entity_type and entity_id."
                    )
                if entity_type not in self._ONTOS_ENTITY_TYPES:
                    raise AuthorityInvalidError(
                        f"Ontos-entity resource ref for '{field_path}' has unsupported "
                        f"entity_type '{entity_type}' — expected one of {self._ONTOS_ENTITY_TYPES}."
                    )
            elif ref_type == "mcp_tool":
                service = (r.get("mcp_service_name") or "").strip()
                tool = (r.get("mcp_tool_name") or "").strip()
                if not service.startswith(mcp_resolver.SERVICE_PREFIX) or not tool:
                    raise AuthorityInvalidError(
                        f"MCP resource ref for '{field_path}' needs mcp_service_name "
                        f"('{mcp_resolver.SERVICE_PREFIX}…') and mcp_tool_name."
                    )
                if r.get("mcp_params") is not None and not isinstance(r["mcp_params"], dict):
                    raise AuthorityInvalidError(f"MCP resource ref for '{field_path}': mcp_params must be an object.")
                pointer = (r.get("mcp_result_pointer") or "$").strip()
                if not pointer.startswith("$"):
                    raise AuthorityInvalidError(
                        f"MCP resource ref for '{field_path}': mcp_result_pointer must start with '$'."
                    )
            normalised[field_path] = r
        # Validate everything before touching existing rows.
        authority_resource_ref_repo.delete_for_relation(db, relation_id=relation_id)
        for field_path, r in normalised.items():
            authority_resource_ref_repo.create(db, obj_in={
                "id": str(uuid.uuid4()),
                "relation_id": relation_id,
                "field_path": field_path,
                "ref_type": r["ref_type"],
                "literal_value": r.get("literal_value"),
                "entity_type": r.get("entity_type"),
                "entity_id": r.get("entity_id"),
                "mcp_service_name": r.get("mcp_service_name"),
                "mcp_tool_name": r.get("mcp_tool_name"),
                "mcp_params": r.get("mcp_params"),
                "mcp_result_pointer": r.get("mcp_result_pointer") or "$",
            })

    def _resolve_ontos_entity(
        self,
        db: Session,
        *,
        entity_type: str,
        entity_id: str,
        semantic_models_manager: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Look up an Ontos entity by (type, id) and return ``{value, iri?}``.

        * ``business_concept`` — ``entity_id`` *is* the concept IRI; its label
          is read from the semantic graph when a manager is available, and
          the raw IRI is returned verbatim as both the value *and* the IRI
          when it isn't (unit tests, cold-start resolve).
        * ``data_product`` / ``data_domain`` — a direct repo read; the
          entity's ``name`` becomes the value.

        Any lookup failure returns ``{value: None, iri: None, error: '…'}``
        so the caller can decide between fallback and surfacing. Nothing
        here raises; a dangling ref row must never crash a resolve.
        """
        if entity_type == "business_concept":
            # The IRI itself is both the id and the semantic key; a label
            # from the graph is a nice-to-have.
            if semantic_models_manager is not None:
                try:
                    concept = semantic_models_manager.get_concept_details(entity_id)
                    label = getattr(concept, "label", None) if concept else None
                    if label:
                        return {"value": label, "iri": entity_id}
                except Exception as e:  # pragma: no cover - RDF read is best-effort
                    logger.warning(f"Concept lookup failed for {entity_id}: {e}")
            return {"value": entity_id, "iri": entity_id}
        if entity_type == "data_product":
            try:
                from src.repositories.data_products_repository import data_product_repo
                dp = data_product_repo.get(db, entity_id)
                if dp is not None:
                    return {"value": getattr(dp, "name", None) or entity_id, "iri": None}
            except Exception as e:  # pragma: no cover - optional dep
                logger.warning(f"Data product lookup failed for {entity_id}: {e}")
            return {"value": None, "iri": None, "error": "data_product not found"}
        if entity_type == "data_domain":
            try:
                from src.repositories.data_domain_repository import data_domain_repo
                dd = data_domain_repo.get(db, entity_id)
                if dd is not None:
                    return {"value": getattr(dd, "name", None) or entity_id, "iri": None}
            except Exception as e:  # pragma: no cover - optional dep
                logger.warning(f"Data domain lookup failed for {entity_id}: {e}")
            return {"value": None, "iri": None, "error": "data_domain not found"}
        return {
            "value": None, "iri": None,
            "error": f"unsupported entity_type '{entity_type}'",
        }

    def _materialise_refs(
        self,
        db: Session,
        relation: AuthorityRelationDb,
        req: Dict[str, Any],
        rctx: "_ResolveCtx",
    ) -> List[Dict[str, Any]]:
        """Walk the AR's resource refs and resolve each to a concrete value.

        Returns one entry per ref row shaped
        ``{field_path, ref_type, value, iri?, source, error?}``. The row's
        ``cached_label`` / ``cached_at`` are updated so a later cold read
        (list view, provenance audit) can show the last-known resolved
        value without re-walking the graph.

        ``mcp_tool`` refs are invoked live (see :meth:`_resolve_mcp_ref`); a
        failure leaves ``value=None`` and sets ``error`` + ``error_kind`` so the
        caller can turn it into a ``no_authority`` verdict.
        """
        rows = authority_resource_ref_repo.list_for_relation(db, relation_id=relation.id)
        resolved: List[Dict[str, Any]] = []
        for row in rows:
            entry: Dict[str, Any] = {
                "field_path": row.field_path,
                "ref_type": row.ref_type,
            }
            value: Optional[str] = None
            iri: Optional[str] = None
            source = row.ref_type
            if row.ref_type == "literal":
                value = row.literal_value
            elif row.ref_type == "ontos_entity":
                lookup = self._resolve_ontos_entity(
                    db,
                    entity_type=row.entity_type or "",
                    entity_id=row.entity_id or "",
                    semantic_models_manager=rctx.semantic_models_manager,
                )
                value = lookup.get("value")
                iri = lookup.get("iri")
                if lookup.get("error"):
                    entry["error"] = lookup["error"]
            elif row.ref_type == "mcp_tool":
                try:
                    value = self._resolve_mcp_ref(relation, row, req, rctx)
                except McpResolverError as e:
                    entry["error"] = str(e)
                    entry["error_kind"] = e.kind
            entry["value"] = value
            if iri is not None:
                entry["iri"] = iri
            entry["source"] = source
            resolved.append(entry)
            # Rows are session-attached; the decision write flushes this too.
            # OBO MCP results are caller-scoped data, so they are never cached
            # where other users (or other callers' concept lookups) could see them.
            caller_scoped = row.ref_type == "mcp_tool" and (
                getattr(relation, "resolver_auth", None) or RESOLVER_AUTH_OBO
            ) == RESOLVER_AUTH_OBO
            if rctx.write_cache and value is not None and not caller_scoped:
                row.cached_label = value
                row.cached_at = self._now()
        return resolved

    def _resolve_mcp_ref(
        self,
        relation: AuthorityRelationDb,
        row: Any,
        req: Dict[str, Any],
        rctx: "_ResolveCtx",
    ) -> Optional[str]:
        """Invoke the ref's MCP tool and return the pointer-selected value as a string.

        Credentials follow the AR's ``resolver_auth``: ``obo`` uses the caller's
        token and never silently falls back to the app SP (a missing caller
        token is a permission failure); ``app_sp`` uses the Ontos app's SP.
        """
        auth = getattr(relation, "resolver_auth", None) or RESOLVER_AUTH_OBO
        factory = rctx.app_ws_factory if auth == RESOLVER_AUTH_APP_SP else rctx.obo_ws_factory
        if factory is None:
            raise McpResolverError(
                "no caller (OBO) credentials available for an obo-authenticated MCP ref"
                if auth == RESOLVER_AUTH_OBO else "app service principal client unavailable",
                kind="permission",
            )
        try:
            ws = factory()
        except Exception as e:
            raise McpResolverError(f"could not build workspace client: {e}", kind="permission")
        if ws is None:
            raise McpResolverError(f"no workspace client for resolver_auth={auth}", kind="permission")
        deadline = rctx.deadline or Deadline(RESOLVE_BUDGET_S)
        ar_values = {
            "slug": relation.slug,
            "actor_role": relation.actor_role,
            "actor_identity": relation.actor_identity,
            "action": relation.action,
            "object_type": relation.object_type,
            "object_id": relation.object_id,
            # Flat view (params plus scope values by key), so templates such
            # as ``{{ ar.domain_context.market }}`` keep working.
            "domain_context": self._flat_domain_context(relation),
            "params": arule.normalize_domain_context(relation.domain_context)["params"],
        }
        if auth == RESOLVER_AUTH_APP_SP:
            # An app_sp call runs with the app's own rights, so only values the
            # author defined reach its params (B2): the AR fields and its scope
            # parameters, never the caller's request.
            template_ctx = {"ar": ar_values, "ctx": ar_values["params"]}
        else:
            template_ctx = {**req, "request": req, "ar": ar_values}
        arguments = mcp_resolver.render_params(row.mcp_params or {}, template_ctx)
        try:
            client = rctx.mcp_client_factory(ws, row.mcp_service_name, deadline=deadline)
            raw = client.call_tool(row.mcp_tool_name, arguments)
        except McpResolverError:
            raise
        except Exception as e:
            raise McpResolverError(f"MCP call failed: {e}")
        return mcp_resolver.stringify(
            mcp_resolver.apply_result_pointer(raw, row.mcp_result_pointer),
        )

    def list_resource_refs(
        self, db: Session, relation: AuthorityRelationDb, prefetch: Optional["_ListPrefetch"] = None,
    ) -> List[Dict[str, Any]]:
        """Flat read of the AR's declared refs for ``to_read_dict``.

        Does *not* re-resolve — detail views show what the author configured
        plus the last cached label. A live re-materialise happens inside
        :meth:`_resolve_internal` on every ``resolve`` call.
        """
        rows = self._rows(prefetch, "refs", relation.id,
                          lambda: authority_resource_ref_repo.list_for_relation(db, relation_id=relation.id))
        return [
            {
                "id": r.id,
                "field_path": r.field_path,
                "ref_type": r.ref_type,
                "literal_value": r.literal_value,
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
                "mcp_service_name": r.mcp_service_name,
                "mcp_tool_name": r.mcp_tool_name,
                "mcp_params": r.mcp_params,
                "mcp_result_pointer": r.mcp_result_pointer,
                "cached_label": r.cached_label,
                "cached_at": r.cached_at,
            }
            for r in rows
        ]

    def affirm(
        self, db: Session, affirmation_id: str, affirmed_by: str,
        notes: Optional[str] = None, user: Any = None, sod_waiver: bool = False,
    ) -> Optional[AuthorityAffirmationDb]:
        """Record an affirmation. Only the participant's own principal (or a
        member of its group) may affirm; raises ``PermissionError`` otherwise.

        ``sod_waiver``: the caller may break the separation of duties on the record (a
        workspace admin, or an Ontos Admin held directly; see the routes). It waives only
        the cited-policy author check, and the waiver is written to the AR timeline.
        """
        aff = authority_affirmation_repo.get(db, affirmation_id)
        if not aff:
            return None
        if not getattr(aff, "is_approver", True):
            raise AuthorityReviewerNotApproverError("This participant is a reviewer, not an approver.")
        if not principal_matches(aff.principal, aff.principal_type, user):
            raise AuthorityNotNamedError("Only the named participant can record this affirmation.")
        relation = authority_relation_repo.get(db, aff.relation_id)
        who = [getattr(user, "email", None), getattr(user, "username", None), affirmed_by]
        if relation is not None and self._is_definition_author(relation, who):
            raise AuthoritySelfAffirmationError(
                "The creator or last editor of this definition cannot affirm it.",
            )
        if relation is not None and self._is_cited_policy_author(db, relation, who):
            if not sod_waiver:
                raise AuthorityPolicyAuthorError(
                    "Separation of duties: you created the Authority Policy this relation cites, so you "
                    "cannot affirm it. A workspace admin or an Ontos Admin can waive this on the record.",
                )
            self._log_timeline(
                db, relation.id,
                f"Separation of duties waived: {affirmed_by} affirmed as the author of the cited "
                "Authority Policy (break-glass).",
            )
        affirmer = affirmer_id(user, affirmed_by)
        current = self.definition_hash(db, relation) if relation is not None else None
        # One person, one affirmation of a definition: a user named on several rows (by email,
        # username or a group) can't affirm a second one, or one person could cover two functions.
        other = next((a for a in self._approvers(db, aff.relation_id)
                      if a.id != aff.id and a.affirmed and a.definition_hash == current
                      and (a.affirmed_by or "").strip().casefold() == affirmer), None)
        if affirmer and other is not None:
            raise AuthorityDuplicateAffirmerError(
                "You already affirmed this definition as another participant "
                f"({other.role or other.role_category or other.principal}); another person must affirm this one.",
            )
        return authority_affirmation_repo.update(db, db_obj=aff, obj_in={
            "affirmed": True, "affirmed_by": affirmer or affirmed_by, "affirmed_at": self._now(), "notes": notes,
            "definition_hash": current,
        })

    @staticmethod
    def _is_cited_policy_author(
        db: Session, relation: AuthorityRelationDb, user: Union[str, Sequence[Optional[str]], None],
    ) -> bool:
        """True when ``user`` (one id, or the email and username of one person) created the
        Authority Policy the relation cites (#1294, option b)."""
        policy_id = getattr(relation, "authority_policy_id", None)
        ids = [user] if isinstance(user, str) else list(user or ())
        who = {i.strip().casefold() for i in ids if i and i.strip()}
        if not who or not policy_id:
            return False
        policy = authority_policy_repo.get(db, policy_id)
        if policy is None or not policy.created_by:
            return False
        return policy.created_by.strip().casefold() in who

    @staticmethod
    def _is_definition_author(
        relation: AuthorityRelationDb, user: Union[str, Sequence[Optional[str]], None],
    ) -> bool:
        """True when ``user`` created this AR version or last changed its definition (B4).

        ``user`` is one identifier or several for the same person (email and username):
        ``created_by`` stores the username, which isn't always the email.
        """
        ids = [user] if isinstance(user, str) else list(user or ())
        who = {i.strip().casefold() for i in ids if i and i.strip()}
        return bool(who & {
            (value or "").strip().casefold()
            for value in (getattr(relation, "created_by", None), getattr(relation, "definition_edited_by", None))
            if value
        })

    @staticmethod
    def _approvers(db: Session, relation_id: str,
                   prefetch: Optional["_ListPrefetch"] = None) -> List[AuthorityAffirmationDb]:
        """Only APPROVER participants count toward the affirmation gate; pure
        reviewers/interviewees do not. (is_approver defaults True for rows
        created before the reviewer/approver split.)"""
        affs = AuthorityResolutionManager._rows(
            prefetch, "affs", relation_id,
            lambda: authority_affirmation_repo.list_for_relation(db, relation_id=relation_id))
        return [a for a in affs if a.required and getattr(a, "is_approver", True)]

    @staticmethod
    def _latest_succeeded_run(db: Session, relation_id: str) -> Optional[AuthorityDnaRunDb]:
        """The newest successful DNA run of a version (the one the activation gate and the read model use)."""
        return next(
            (r for r in authority_dna_run_repo.list_for_relation(db, relation_id=relation_id, limit=50)
             if r.status == "succeeded"),
            None,
        )

    def _dna_is_current(self, db: Session, relation: AuthorityRelationDb, current_hash: Optional[str] = None,
                        prefetch: Optional["_ListPrefetch"] = None) -> bool:
        """True when the version is measured and its latest successful run is on the current definition."""
        if relation.dna_magnitude is None:
            return False
        if prefetch is not None and relation.id in prefetch.runs:
            run = prefetch.runs[relation.id]
        else:
            run = self._latest_succeeded_run(db, relation.id)
        expected = current_hash if current_hash is not None else self.definition_hash(db, relation, prefetch=prefetch)
        return run is not None and run.definition_hash == expected

    def approval_state(self, db: Session, relation_id: str, current_hash: Optional[str] = None,
                       prefetch: Optional["_ListPrefetch"] = None,
                       relation: Optional[AuthorityRelationDb] = None) -> Tuple[bool, List[str]]:
        """``(fully_affirmed, affirmation_functions)`` from one read of the affirmations.

        ``fully_affirmed``: every required approver has affirmed the current definition (the
        approval gate, used for activation too). ``affirmation_functions``: the functions
        (business, technical, governance) with an affirmer of the current definition, each
        affirmer's function being their affirmation's ``role_category``.
        """
        if relation is None:
            relation = authority_relation_repo.get(db, relation_id)
        if relation is None:
            return False, []
        approvers = self._approvers(db, relation_id, prefetch=prefetch)
        current = current_hash if current_hash is not None else self.definition_hash(db, relation, prefetch=prefetch)
        affirmed = [a for a in approvers if a.affirmed and a.definition_hash == current]
        fully = bool(approvers) and len(affirmed) == len(approvers)
        return fully, self._distinct_functions(affirmed)

    @staticmethod
    def _distinct_functions(affirmed: List[AuthorityAffirmationDb]) -> List[str]:
        """The functions the affirmers cover, each by a different person (#1827 review).

        People are told apart by who affirmed (``affirmed_by``, the :func:`affirmer_id`), not
        by the row's principal: one user can match rows named by their email, their username
        and a group. One person covers one function, however many rows they affirmed: a
        maximum matching between the functions and the people who affirmed as them
        (augmenting paths). Tri-functional needs three different people.
        """
        functions = list(authority_dna.AFFIRMATION_FUNCTIONS)

        def person(a: Any) -> str:
            return (getattr(a, "affirmed_by", None) or a.principal or "").strip().casefold()

        options: Dict[str, List[str]] = {
            f: sorted({person(a) for a in affirmed if a.role_category == f and person(a)})
            for f in functions
        }
        function_of: Dict[str, str] = {}

        def place(function: str, tried: set) -> bool:
            for person in options[function]:
                if person in tried:
                    continue
                tried.add(person)
                if person not in function_of or place(function_of[person], tried):
                    function_of[person] = function
                    return True
            return False

        for function in functions:
            place(function, set())
        matched = set(function_of.values())
        return [f for f in functions if f in matched]

    def affirmed_functions(self, db: Session, relation_id: str, current_hash: Optional[str] = None) -> List[str]:
        return self.approval_state(db, relation_id, current_hash=current_hash)[1]

    def is_fully_affirmed(self, db: Session, relation_id: str, current_hash: Optional[str] = None) -> bool:
        """Every required approver has affirmed the AR's *current* definition (B6).

        An affirmation of an earlier draft does not count.
        """
        relation = authority_relation_repo.get(db, relation_id)
        if relation is None:
            return False
        approvers = self._approvers(db, relation_id)
        # A caller that already has the hash passes it in, so it is computed once per read.
        current = current_hash if current_hash is not None else self.definition_hash(db, relation)
        return bool(approvers) and all(a.affirmed and a.definition_hash == current for a in approvers)

    def tri_functional(self, db: Session, relation_id: str, current_hash: Optional[str] = None) -> bool:
        """An affirmer of each function (business, technical, governance) has affirmed the current
        definition. Reported on every resolve; activation requires it unless the app setting
        ``authority_require_three_functions`` is relaxed (A3)."""
        covered = set(self.affirmed_functions(db, relation_id, current_hash=current_hash))
        return set(authority_dna.AFFIRMATION_FUNCTIONS) <= covered

    # ------------------------------------------------------- review process

    # Default structured-elicitation questionnaire per reviewer role. Business /
    # interviewee reviewers answer these; technical reviewers instead inspect the
    # AR details (evidence + decision logic); governance confirms proportionality.
    _QUESTIONNAIRE: Dict[str, List[str]] = {
        "business": [
            "Who is actually consulted before this decision is made?",
            "Does the documented policy match how the decision is really made in practice?",
            "Does someone other than the documented approver effectively drive this decision?",
            "What informal factors influence this decision?",
        ],
        "interviewee": [
            "Who is actually consulted before this decision is made?",
            "Does the documented policy match how the decision is really made in practice?",
            "What informal factors influence this decision?",
        ],
        "technical": [
            "Is the bound evidence complete and unaltered?",
            "Does the compiled decision logic faithfully represent the rule?",
        ],
        "governance": [
            "Is the intended use of this Authority Relation proportionate to the stakes?",
            "Does activating it create any new, unreviewed concentration of authority?",
        ],
    }

    def _questionnaire_for(self, role: str, category: Optional[str] = None) -> List[Dict[str, str]]:
        """Pick the role-specific questionnaire. Prefer the Business Role's
        ``category`` (governance|technical|business|operational); fall back to the
        role name, then to the business questionnaire. ``operational`` maps to the
        business questionnaire (no distinct set yet)."""
        key = (category or role or "").lower()
        if key == "operational":
            key = "business"
        questions = self._QUESTIONNAIRE.get(key, self._QUESTIONNAIRE["business"])
        return [{"id": f"q{i+1}", "text": q} for i, q in enumerate(questions)]

    def start_review(
        self,
        db: Session,
        relation_id: str,
        owner: Optional[str] = None,
        reviews_manager: Optional[Any] = None,
        message: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Start the review process.

        For each reviewer participant we (a) pre-create a per-reviewer Asset Review
        targeting that principal (its ``asset_fqn`` is ``authority-relation://{id}``, so
        the reviewer's task opens the role-specific AR review editor), and (b) mark the
        participant ``in_review`` and store the Asset Review's id so the owner can track
        it. The per-reviewer Asset Reviews fire no trigger of their own.

        Then the AR-level ``on_request_review`` trigger fires once, with the AR's id,
        asset FQN and the reviewers in ``entity_data``. The
        ``authority-relation-review-request`` default workflow notifies those reviewers
        (one notification each, no DataSteward approval, #859 review B10, S8). When no
        workflow runs, each reviewer gets a direct notification. Side effects are
        best-effort. Returns None if the AR does not exist.
        """
        relation = authority_relation_repo.get(db, relation_id)
        if not relation:
            return None
        affs = authority_affirmation_repo.list_for_relation(db, relation_id=relation_id)
        reviewers = [a for a in affs if getattr(a, "is_reviewer", False)]
        # The Asset Review requester must be an email (EmailStr). The AR owner is
        # typically an email, but in local/dev it can be a bare username — fall
        # back to the reviewer principal (always an email/group id) in that case.
        requester_email = owner if (owner and "@" in owner) else None
        reviews_created = 0
        for a in reviewers:
            review_request_id: Optional[str] = None
            if reviews_manager is not None:
                try:
                    from src.models.data_asset_reviews import DataAssetReviewRequestCreate
                    req = reviews_manager.create_review_request(
                        DataAssetReviewRequestCreate(
                            requester_email=requester_email or a.principal,
                            reviewer_email=a.principal,
                            asset_fqns=[authority_relation_fqn(relation_id)],
                            title=f"Authority Relation review: {relation.name}",
                            notes=(
                                f"Confirm whether this Authority Relation reflects reality (reviewer role: {a.role})."
                                + (f"\n\nOwner note: {message.strip()}" if message and message.strip() else "")
                            ),
                        ),
                        db=db,
                    )
                    review_request_id = getattr(req, "id", None)
                    reviews_created += 1
                except Exception as e:  # pragma: no cover - env/validation dependent
                    logger.warning(f"Could not create Asset Review for reviewer {a.principal} on AR {relation_id}: {e}")
            authority_affirmation_repo.update(db, db_obj=a, obj_in={
                "review_status": "in_review",
                "review_request_id": review_request_id or f"{AUTHORITY_RELATION_FQN_PREFIX}{relation_id}#{a.id}",
            })
        reviewer_refs = [{"principal": a.principal, "role": a.role} for a in reviewers]
        notified = self._notify_reviewers(db, relation, reviewer_refs, owner)
        return {
            "relation_id": relation_id,
            "reviewers_notified": len(reviewers),
            "reviews_created": reviews_created,
            "notifications_sent": notified,
        }

    @staticmethod
    def _notify_reviewers(db: Session, relation: Any, reviewers: List[Dict[str, Any]], owner: Optional[str]) -> int:
        """Fire the AR-level review trigger once; direct notifications when no workflow runs.

        Returns the number of reviewers notified directly (0 when the workflow notified them).
        Best-effort: a failure is logged and the review still starts.
        """
        relation_id = relation.id
        executions: List[Any] = []
        try:
            from src.common.workflow_triggers import get_trigger_registry
            from src.models.process_workflows import EntityType
            executions = get_trigger_registry(db).on_request_review(
                entity_type=EntityType.AUTHORITY_RELATION,
                entity_id=relation_id,
                entity_name=relation.name,
                entity_data={
                    "id": relation_id,
                    "asset_fqn": authority_relation_fqn(relation_id),
                    "reviewers": reviewers,
                    "status": relation.status,
                },
                user_email=owner,
                blocking=False,
            )
        except Exception as e:  # pragma: no cover - trigger is environment-dependent
            logger.warning(f"on_request_review trigger failed for AR {relation_id}: {e}")
        if executions:
            return 0
        direct = 0
        from src.models.notifications import Notification, NotificationType
        from src.repositories.notification_repository import notification_repo
        for reviewer in reviewers:
            try:
                notification_repo.create(db=db, obj_in=Notification(
                    id=str(uuid.uuid4()),
                    type=NotificationType.INFO,
                    title=f"Review requested: {relation.name}",
                    description=f"You have been asked to review Authority Relation '{relation.name}'.",
                    recipient=reviewer["principal"],
                    link=f"/authority-resolution/{relation_id}",
                    created_at=utc_now(),
                    read=False,
                    can_delete=True,
                ))
                direct += 1
            except Exception as e:  # pragma: no cover - best-effort
                logger.warning(f"Could not notify reviewer {reviewer['principal']} for AR {relation_id}: {e}")
        return direct

    def get_review_context(
        self, db: Session, relation_id: str, reviewer: str, user: Any = None,
    ) -> Optional[Dict[str, Any]]:
        """Build the role-specific review context for a reviewer of this AR.
        Raises ``PermissionError`` unless ``user`` is that reviewer."""
        relation = authority_relation_repo.get(db, relation_id)
        if not relation:
            return None
        affs = authority_affirmation_repo.list_for_relation(db, relation_id=relation_id)
        participant = next((a for a in affs if a.principal == reviewer and getattr(a, "is_reviewer", False)), None)
        if participant is None:
            return None
        if not principal_matches(participant.principal, participant.principal_type, user):
            raise AuthorityNotNamedError("Only the named reviewer can open this review.")
        role = participant.role
        ctx: Dict[str, Any] = {
            "participant_id": participant.id,
            "role": role,
            "review_status": getattr(participant, "review_status", "na"),
            "questionnaire": self._questionnaire_for(role, getattr(participant, "role_category", None)),
            "existing_answers": getattr(participant, "review_answers", None),
            "ar_name": relation.name,
        }
        # Technical/governance reviewers inspect the compiled rule + evidence.
        if (role or "").lower() in ("technical", "governance"):
            ctx["details"] = {
                "actor_identity": relation.actor_identity,
                "action": relation.action,
                "domain_context": arule.normalize_domain_context(relation.domain_context),
                "rule": getattr(relation, "rule", None),
                "criteria": [
                    {
                        "name": c.name,
                        "rule": c.rule,
                        "direction": c.direction, "weight": c.weight, "enabled": c.enabled,
                    }
                    for c in sorted(relation.criteria or [], key=lambda x: (x.display_order or 0))
                ],
                "evidence_slice": relation.evidence_slice,
                "adm_schema": self.effective_schema(db, relation),
                "justification_chain": relation.justification_chain,
            }
        return ctx

    def submit_review(
        self, db: Session, participant_id: str, answers: Dict[str, Any],
        reviewer: Optional[str] = None, user: Any = None,
        reviews_manager: Optional[Any] = None, outcome: str = AR_REVIEW_APPROVE,
    ) -> Optional[AuthorityAffirmationDb]:
        """Persist a reviewer's answers and their outcome, and close their Asset Review.

        ``outcome`` is ``approve`` (the default) or ``needs_clarification`` (the AR does
        not match practice). The Asset Review's ReviewedAsset takes that status and the
        request closes with it (#859 review B10). Ordering: the Asset Review is closed
        first, so a failure there raises before the answers are recorded and the
        reviewer can retry. The close is idempotent. Raises ``PermissionError`` unless
        ``user`` is that reviewer.
        """
        participant = authority_affirmation_repo.get(db, participant_id)
        if not participant:
            return None
        if not getattr(participant, "is_reviewer", False):
            raise AuthorityNotAReviewerError("This participant is not a reviewer.")
        if not principal_matches(participant.principal, participant.principal_type, user):
            raise AuthorityNotNamedError("Only the named reviewer can submit this review.")
        if outcome not in AR_REVIEW_OUTCOMES:
            raise AuthorityReviewOutcomeError(
                f"Unknown review outcome '{outcome}'; use approve or needs_clarification.",
                outcome=outcome,
            )
        self._close_asset_review(
            db, participant.review_request_id, participant.relation_id, outcome, reviews_manager,
        )
        return authority_affirmation_repo.update(db, db_obj=participant, obj_in={
            "review_answers": {**(answers or {}), "outcome": outcome},
            "review_status": "completed",
        })

    @staticmethod
    def _close_asset_review(
        db: Session, request_id: Optional[str], relation_id: str, outcome: str, reviews_manager: Optional[Any],
    ) -> None:
        """Set the AR's ReviewedAsset in a per-reviewer Asset Review to the outcome, and close the request.

        Runs on the request's session (``db``): the review repositories only flush, so the
        Asset Review writes and the affirmation write below commit or roll back together
        with the request. Nothing is swallowed: a failure propagates, so the answers are
        not recorded without the Asset Review closed. A synthetic request id (no Asset
        Review was created) or no manager is a no-op.
        """
        if reviews_manager is None or not request_id or str(request_id).startswith(AUTHORITY_RELATION_FQN_PREFIX):
            return
        from src.models.data_asset_reviews import (
            DataAssetReviewRequestUpdateStatus,
            ReviewedAssetStatus,
            ReviewedAssetUpdate,
            ReviewRequestStatus,
        )
        approved = outcome == AR_REVIEW_APPROVE
        asset_status = ReviewedAssetStatus.APPROVED if approved else ReviewedAssetStatus.NEEDS_CLARIFICATION
        request_status = ReviewRequestStatus.APPROVED if approved else ReviewRequestStatus.NEEDS_REVIEW
        request = reviews_manager.get_review_request(request_id, db=db)
        if request is None:
            return
        fqn = authority_relation_fqn(relation_id)
        for asset in request.assets:
            if asset.asset_fqn == fqn and asset.status != asset_status:
                reviews_manager.update_reviewed_asset_status(
                    request_id, asset.id, ReviewedAssetUpdate(status=asset_status), db=db,
                )
        if request.status != request_status:
            reviews_manager.update_review_request_status(
                request_id, DataAssetReviewRequestUpdateStatus(status=request_status), db=db,
            )

    def get_review_tracking(self, db: Session, relation_id: str, reviews_manager: Optional[Any] = None) -> Optional[Dict[str, Any]]:
        """Owner-facing tracking for an AR's review process: per-reviewer Asset
        Review status (+ the review id to link to) and the workflow execution(s)
        recording the process (the AR-level ``authority-relation-review-request``
        run plus each per-reviewer data-asset-review run). Returns None if the AR
        does not exist. All external lookups are best-effort.
        """
        relation = authority_relation_repo.get(db, relation_id)
        if not relation:
            return None
        affs = authority_affirmation_repo.list_for_relation(db, relation_id=relation_id)
        reviewers = [a for a in affs if getattr(a, "is_reviewer", False)]
        review_ids: set = set()
        reviews: List[Dict[str, Any]] = []
        for a in reviewers:
            rid = getattr(a, "review_request_id", None)
            # Only real Asset Review ids are linkable; the synthetic fallback
            # marker (used when no Asset Review could be created) is not.
            linkable = bool(rid) and not str(rid).startswith(AUTHORITY_RELATION_FQN_PREFIX)
            request_status = None
            request_title = None
            if linkable:
                review_ids.add(rid)
                if reviews_manager is not None:
                    try:
                        req = reviews_manager.get_review_request(rid)
                        if req is not None:
                            request_status = req.status.value if hasattr(req.status, "value") else str(req.status)
                            request_title = req.title
                    except Exception as e:  # pragma: no cover - env dependent
                        logger.warning(f"Could not load Asset Review {rid} for AR {relation_id}: {e}")
            reviews.append({
                "participant_id": a.id,
                "principal": a.principal,
                "role": a.role,
                "review_status": getattr(a, "review_status", "na"),
                "review_request_id": rid if linkable else None,
                "request_status": request_status,
                "request_title": request_title,
            })
        # Workflow executions recording the process: match the AR itself or any
        # of the per-reviewer Asset Reviews by their trigger-context entity id.
        workflows: List[Dict[str, Any]] = []
        try:
            import json as _json
            from src.repositories.process_workflows_repository import workflow_execution_repo
            target_ids = {relation_id} | review_ids
            # Filtered in SQL by the ids (S10); the exact entity_id check below stays
            for exe in workflow_execution_repo.list_for_entity_ids(db, sorted(target_ids)):
                entity_id = None
                tc = getattr(exe, "trigger_context", None)
                if tc:
                    try:
                        tcd = _json.loads(tc) if isinstance(tc, str) else tc
                        entity_id = tcd.get("entity_id")
                    except Exception:
                        entity_id = None
                if entity_id in target_ids:
                    wf = getattr(exe, "workflow", None)
                    workflows.append({
                        "execution_id": exe.id,
                        "workflow_id": exe.workflow_id,
                        "workflow_name": wf.name if wf else None,
                        "status": exe.status,
                        "current_step": getattr(exe, "current_step_id", None),
                        "entity_id": entity_id,
                        "started_at": exe.started_at,
                    })
        except Exception as e:  # pragma: no cover - env dependent
            logger.warning(f"Could not load workflow executions for AR {relation_id}: {e}")
        # Always surface the governing AR-review workflow *definition* so the owner
        # can open the process even when no execution row has been materialized.
        try:
            from src.repositories.process_workflows_repository import process_workflow_repo
            gov = process_workflow_repo.get_by_trigger_type(
                db, "on_request_review", entity_type="authority_relation", active_only=True,
            )
            if gov is not None and not any(w.get("workflow_id") == gov.id for w in workflows):
                workflows.append({
                    "execution_id": None,
                    "workflow_id": gov.id,
                    "workflow_name": gov.name,
                    "status": "defined",
                    "current_step": None,
                    "entity_id": relation_id,
                    "started_at": None,
                })
        except Exception as e:  # pragma: no cover - env dependent
            logger.warning(f"Could not load governing workflow for AR {relation_id}: {e}")
        all_reviewed = bool(reviewers) and all(
            getattr(a, "review_status", None) == "completed" for a in reviewers
        )
        return {
            "relation_id": relation_id,
            "reviews": reviews,
            "workflows": workflows,
            "all_reviewed": all_reviewed,
        }

    # ------------------------------------------------------- DNA-Coefficient

    def _log_timeline(self, db: Session, relation_id: str, message: str) -> None:
        """Best-effort: append a system comment to the AR's Comments timeline.

        The Comments subsystem is the entity timeline; DNAco runs and automated
        status changes are recorded here so the history is visible on the detail
        view. Never breaks the caller.
        """
        try:
            from src.controller.comments_manager import CommentsManager
            from src.models.comments import CommentCreate
            CommentsManager().create_comment(
                db,
                data=CommentCreate(entity_type=ENTITY_TYPE, entity_id=relation_id, comment=message),
                user_email="system@ontos",
                is_admin=True,
            )
        except Exception as e:  # pragma: no cover - timeline logging is best-effort
            logger.warning(f"Could not write AR timeline comment for {relation_id}: {e}")

    def compute_dnaco(
        self, db: Session, relation_id: str, rows: Optional[List[Dict[str, Any]]] = None,
        *, requested_by: Optional[str] = None,
    ) -> Optional[AuthorityDnaRunDb]:
        """Compute the DNA-Coefficient (decision-log only) over the AR's ADM evidence (ARF 1.2.0, #1294 slice 4).

        ``rows`` may be supplied directly (tests); otherwise the sample is read from the
        shared ADM schema (or the AR's override) as the app service principal. The run
        records how it was read (``sample_basis``), including who asked for it, and keeps
        one decision row per sampled observation.
        """
        relation = authority_relation_repo.get(db, relation_id)
        if not relation:
            return None

        run = authority_dna_run_repo.create(db, obj_in={
            "id": str(uuid.uuid4()),
            "relation_id": relation_id,
            "status": "running",
            "started_at": self._now(),
            "definition_hash": self.definition_hash(db, relation),
        })

        try:
            basis: Dict[str, Any] = {
                "requested_by": requested_by,
                "reader": RESOLVER_AUTH_APP_SP,
                "adm_version": adm.ADM_VERSION,
                "method_version": adm.DNA_METHOD_VERSION,
            }
            if rows is None:
                sample = self._collect_evidence(db, relation, run)
                rows = sample.rows
                basis.update(sample.basis)
            else:
                basis["source"] = "supplied"
            if not rows:
                raise AuthorityInvalidError("No evidence rows were read; the DNA-Coefficient (decision-log only) cannot be measured.")
            # The ODRL rule and the checks, evaluated per row: every failure
            # (a constraint, a prohibition, an unfulfilled duty, a check) diverges.
            criteria = self._rule_criteria(relation) + self._load_criteria(relation)
            broken = [c.code for c in criteria if authority_dna.rule_parse_error(c.rule)]
            if broken:
                raise AuthorityInvalidError(f"Criteria with malformed rules: {', '.join(broken)}; fix them before measuring.")
            # A ctx.<param> the checks read must exist for the run (#1491-1): a configuration
            # fault fails the run, it is not a divergence on every row.
            ctx = self._run_ctx(db, relation)
            absent = sorted(arule.context_references(c.rule for c in criteria) - {k for k, v in ctx.items() if v is not None})
            if absent:
                raise AuthorityInvalidError(
                    f"The checks read {', '.join('ctx.' + k for k in absent)}, which the Authority Relation "
                    "does not define (no parameter or domain-context ref). Fix the configuration, then measure again.",
                    parameters=absent,
                )
            # The reference's validity at measurement time, the same for every row (no per-event history).
            policy_ref = self._policy_ref_for_relation(db, relation)
            rows, out_of_scope = self._scoped_evidence(relation, rows, ctx, policy_ref)
            if not rows:
                raise AuthorityInvalidError(
                    f"All {out_of_scope} evidence rows are outside the Authority Relation's scope; "
                    "the DNA-Coefficient (decision-log only) cannot be measured."
                )
            result = authority_dna.compute_dnaco(criteria, rows)
            if result.sampled_count == 0:
                raise AuthorityInvalidError(
                    f"No evidence row carries the operands the rule and checks read ({result.skipped_count} skipped); "
                    "the DNA-Coefficient (decision-log only) cannot be measured."
                )

            # Per-dimension {position, magnitude, weight}, and the definition-based 'structural'
            # completeness, which is shown but doesn't gate (the ceiling gates the magnitude).
            dimensions: Dict[str, Dict[str, Any]] = {
                d: {"position": s.position, "magnitude": s.magnitude, "weight": s.weight}
                for d, s in result.dimensions.items()
            }
            structural = self.structural_breakdown(relation)
            dimensions["structural"] = {"position": 0.0, "magnitude": structural["score"], "weight": 0.0, "kind": "definition"}

            # One decision row per sampled observation (ARF 1.2.0 S5/N3): divergent or not.
            for rd in result.rows:
                authority_decision_repo.create(db, obj_in={
                    "id": str(uuid.uuid4()),
                    "relation_id": relation_id,
                    "relation_version": relation.version,
                    "source": DECISION_SOURCE_EVIDENCE,
                    "dna_run_id": run.id,
                    "actor_identity": rd.actor_identity,
                    "action": rd.action,
                    "object_id": rd.object_id,
                    "verdict": None,
                    "reason": ", ".join(rd.reasons) or None,
                    "divergence_magnitude": 1.0 if rd.diverged else 0.0,
                    "direction": _row_direction(rd.signed),
                    "provenance": {"observation_id": rd.ref, "signed": rd.signed, "diverged": rd.diverged},
                })

            basis.update({
                "sampled": result.sampled_count,
                "divergent": result.divergent_count,
                "skipped": result.skipped_count,
                "out_of_scope": out_of_scope,
            })
            # The structural score and its breakdown, kept with the run (A7). Display only.
            basis["structural"] = structural
            # Disclosure (A6): what the sample holds and what was left out, by reason. Behaviour is unchanged.
            # ``excluded`` holds only the rows that were not measured. ``skipped_by_checks`` holds the rows
            # a check could not read: ``missing_operand`` is the skip count (not added to anything);
            # the unknown-actor and fact-gap rows are context for it and may overlap it.
            basis["disclosure"] = {
                "sampled": result.sampled_count,
                "observation_status": basis.get("observation_status"),
                "excluded": {
                    "not_contributing": basis.get("not_contributing"),
                    "out_of_scope": out_of_scope,
                },
                "skipped_by_checks": {
                    "missing_operand": result.skipped_count,
                    "unknown_actor_rows": basis.get("identity_unknown", 0),
                    "fact_gap_rows": sum((basis.get("fact_gaps") or {}).values()),
                },
            }
            run = authority_dna_run_repo.update(db, db_obj=run, obj_in={
                "status": "succeeded",
                "finished_at": self._now(),
                "sampled_count": result.sampled_count,
                "divergent_count": result.divergent_count,
                "magnitude": result.magnitude,
                "position": result.position,
                "direction": result.direction,
                "per_dimension_scores": dimensions,
                "sample_basis": basis,
            })

            # Roll the run up onto the Definition's aggregate DNAco.
            agg = {
                "dna_magnitude": result.magnitude,
                "dna_position": result.position,
                "dna_direction": result.direction,
                "dna_dimensions": dimensions,
                "dna_measured_at": self._now(),
                "dna_stale": False,
            }
            # An active AR whose magnitude exceeded its ceiling is auto-flagged.
            auto_flagged = False
            if relation.status == STATUS_ACTIVE and result.magnitude > self._ceiling(relation):
                agg["status"] = STATUS_NEEDS_REVIEW
                auto_flagged = True
                # Coming back to active needs fresh affirmations (S3).
                self._clear_affirmations(db, relation_id)
            authority_relation_repo.update(db, db_obj=relation, obj_in=agg)

            # Record the run on the entity timeline (Comments).
            dims_str = ", ".join(
                f"{k} {v['position']:+.2f}" for k, v in sorted(dimensions.items()) if v.get("kind") != "definition"
            )
            msg = (
                f"DNA-Coefficient (decision-log only) computed: magnitude {result.magnitude:.2f} "
                f"({result.divergent_count}/{result.sampled_count} sampled decisions diverge), "
                f"position {result.position:+.2f} ({dims_str})."
            )
            if out_of_scope:
                msg += f" {out_of_scope} evidence rows outside the scope were skipped."
            if result.skipped_count:
                msg += f" {result.skipped_count} evidence rows missing an operand the checks read were skipped."
            if auto_flagged:
                msg += f" Exceeded the ceiling ({relation.dna_max_threshold}); status auto-changed to needs_review."
                self._reindex(db, relation)
            self._log_timeline(db, relation_id, msg)
            return run
        except Exception as e:
            authority_dna_run_repo.update(db, db_obj=run, obj_in={
                "status": "failed", "finished_at": self._now(),
                "error_message": client_failure_text("DNA-Coefficient (decision-log only) computation", e),
            })
            raise

    def _run_ctx(self, db: Session, relation: AuthorityRelationDb) -> Dict[str, Any]:
        """The ``ctx`` of an evidence run: the AR's parameters plus its domain-context refs,
        resolved once for the run (as a resolve resolves them)."""
        params = arule.normalize_domain_context(relation.domain_context)["params"]
        resolved = self._materialise_refs(db, relation, {}, _ResolveCtx())
        return {**params, **self._ref_ctx(resolved)}

    def _scoped_evidence(
        self, relation: AuthorityRelationDb, rows: List[Dict[str, Any]], ctx: Dict[str, Any],
        policy_ref: Dict[str, Any],
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Evidence rows as rules see them, and how many fell outside the scope.

        A row is skipped when it carries a scope key with a value outside the
        scope; a row without that column is kept (it can't be placed). The scope
        applies only when the AR's slice asks for ``domain_scope``. Each kept
        row is the rules' evaluation object: the row is both ``obj`` and
        ``req``, and ``ctx`` is the run's parameters (:meth:`_run_ctx`).
        """
        dc = arule.normalize_domain_context(relation.domain_context)
        scoped = (relation.evidence_slice or {}).get("domain_scope", True)
        by_key = [(arule.scope_key(c["leftOperand"]), c) for c in dc["scope"]] if scoped else []
        kept: List[Dict[str, Any]] = []
        skipped = 0
        for row in rows:
            norm = authority_dna.normalize_row(row)
            if any(
                norm.get(key) not in (None, "")
                and not arule.compare_value(norm[key], c["operator"], c["rightOperand"])
                for key, c in by_key
            ):
                skipped += 1
                continue
            # The row's own facts (as of its event) are its fact namespace; no row carries another's.
            kept.append(arule.evaluation_object(norm, ctx, policy_ref=policy_ref, facts=norm.get("fact")))
        return kept, skipped

    def recompute_scheduled(self, db: Session) -> Dict[str, Any]:
        """Recompute the DNA-Coefficient (decision-log only) for every AR whose own ``schedule_cron`` is due.

        Invoked by the scheduled ``authority_dna_recompute`` Databricks workflow (which
        runs on its own cadence) and by the Admin trigger endpoint. An AR is due when its
        cron's latest fire time is after its last measurement. Retired ARs are skipped, and
        so is an AR whose cron doesn't parse. Each recompute is isolated; one failure does
        not abort the batch. An active AR that drifts past its ceiling is auto-flagged.
        """
        now = self._now()
        relations = authority_relation_repo.list_all(db)
        scheduled = [r for r in relations if getattr(r, "schedule_cron", None)]
        results: List[Dict[str, Any]] = []
        for r in scheduled:
            if r.status == STATUS_RETIRED:
                results.append({"relation_id": r.id, "status": "skipped", "reason": "retired"})
                continue
            try:
                due = self._is_due(r, now)
            except CodedValueError as exc:
                # Visible, not silent: the log and the job's summary both name the AR and the code.
                logger.warning("Authority Relation %s has an invalid schedule (%s); it was not recomputed", r.id, exc.code)
                results.append({"relation_id": r.id, "status": "skipped", "reason": "invalid_schedule", "code": exc.code})
                continue
            if not due:
                results.append({"relation_id": r.id, "status": "skipped", "reason": "not_due"})
                continue
            try:
                # A savepoint per AR: a failed compute rolls back its own writes only (#859 review).
                with db.begin_nested():
                    run = self.compute_dnaco(db, r.id, requested_by="scheduled")
                results.append({
                    "relation_id": r.id,
                    "run_id": run.id if run else None,
                    "status": run.status if run else "skipped",
                    "magnitude": run.magnitude if run else None,
                })
            except Exception as e:
                results.append({
                    "relation_id": r.id, "status": "failed",
                    "error": client_failure_text("scheduled DNA-Coefficient (decision-log only) recompute", e),
                })
        return {"scheduled": len(scheduled), "results": results}

    @staticmethod
    def _validate_schedule(value: Any) -> Optional[str]:
        """A recompute schedule as the scheduler reads it: the Quartz in-app subset (the same parser
        the recompute uses). An empty value clears the schedule; anything else is refused with the
        parser's coded error, so the author sees it on save rather than a silent skip later."""
        from src.common.quartz_cron import validate_in_app_cron

        text = (value or "").strip() if isinstance(value, str) else value
        if not text:
            return None
        return validate_in_app_cron(text)

    @staticmethod
    def _is_due(relation: AuthorityRelationDb, now: datetime) -> bool:
        """True when the AR's cron has fired since it was last measured (or it never was)."""
        from src.common.quartz_cron import previous_run

        last_fire = previous_run(relation.schedule_cron, None, now)
        if last_fire is None:
            return False
        measured = relation.dna_measured_at
        if measured is None:
            return True
        if measured.tzinfo is None:
            measured = measured.replace(tzinfo=timezone.utc)
        return measured < last_fire

    # --------------------------------------------------- the shared ADM schema

    def effective_schema(self, db: Session, relation: AuthorityRelationDb,
                         shared_schema: Any = _UNSET) -> Optional[str]:
        """The ADM schema an AR reads: its own override, else the shared app setting (``shared_schema``
        when the caller has it, the list view's prefetch)."""
        if relation.adm_schema_override:
            return relation.adm_schema_override
        return self._adm.shared_schema(db) if shared_schema is _UNSET else shared_schema

    def _adm_query(
        self, sql: str, *, allow_truncated: bool = False, deadline: Optional[Deadline] = None,
    ) -> List[Dict[str, Any]]:
        """Run one ADM statement as the app service principal (polled, see ``adm_sql``).

        A read that hit the row cap fails closed unless the caller can use a partial read
        (the sample does, and records the truncation in its basis). With a ``deadline`` (a
        resolve), the statement gets only the budget that is left and is polled briefly, so
        the fact reads can't hold a resolve past ``RESOLVE_BUDGET_S`` (#1659 review).
        """
        timing: Dict[str, float] = {}
        if deadline is not None:
            left = deadline.remaining()
            if left <= 0:
                raise AdmQueryError("The ADM read ran past the resolve budget.", code=ADM_QUERY_TIMEOUT)
            timing = {"timeout_s": left, "poll_s": RESOLVE_ADM_POLL_S}
        ws, warehouse_id = workspace_and_warehouse()
        rows = run_query(sql, ws=ws, warehouse_id=warehouse_id, **timing)
        if rows.truncated and not allow_truncated:
            raise AdmQueryError("The ADM read was truncated.", code=ADM_RESULT_TRUNCATED)
        return rows

    def _identity_links(
        self, schema: str, as_of: datetime, entity_ids: List[str],
    ) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, str]]:
        """``(links_by_entity, entity_by_alias)`` for the sample's actors, from VERIFIED links only.

        ``links_by_entity`` keeps every link the actors' entities hold (any validity, recorded by
        the snapshot), so each event can be judged against the link that held at its own time.
        Two batched phases, no silent truncation: the actors' links give their aliases; then every
        VERIFIED link of those aliases is read, so an alias that also maps to another entity (at any
        time) is ambiguous and drops out, even when that other link is not for an actor of this sample.
        """
        wanted = sorted({e for e in entity_ids if e})
        if not wanted:
            return {}, {}
        links: List[Dict[str, Any]] = []
        for batch in adm.chunked(wanted):
            links += self._adm_query(adm.identity_links_sql(schema, as_of=as_of, entities=batch, any_validity=True))
        aliases = sorted({str(link["source_id"]) for link in links if link.get("source_id")})
        all_links: List[Dict[str, Any]] = []
        for batch in adm.chunked(aliases):
            all_links += self._adm_query(adm.identity_links_sql(schema, as_of=as_of, aliases=batch, any_validity=True))
        _, entity_by_alias = adm.identity_index(all_links)
        by_entity: Dict[str, List[Dict[str, Any]]] = {}
        for link in links:
            alias = str(link.get("source_id") or "")
            if entity_by_alias.get(alias) == link.get("entity_id"):
                by_entity.setdefault(link["entity_id"], []).append(link)
        return by_entity, entity_by_alias

    @staticmethod
    def _alias_at(links: List[Dict[str, Any]], at: Any) -> Optional[str]:
        """The VERIFIED alias an actor held at ``at`` (half-open validity), or None (unknown)."""
        if at is None:
            return None
        held = [link for link in links if adm.in_validity(link.get("valid_from"), link.get("valid_to"), at)]
        return str(held[0]["source_id"]) if held else None

    def _collect_evidence(
        self, db: Session, relation: AuthorityRelationDb, run: Optional[AuthorityDnaRunDb] = None,
    ) -> "_AdmSample":
        """Read the AR's sample from the shared ADM schema (ARF 1.2.0 slice 4, #1294).

        Only the observations in the slice are read: action codes, object refs, the window
        (whole days back from the run's day), as of the run's snapshot, DNA-contributing
        only. The order is a seeded hash of the observation id, so the same AR version over
        the same window reads the same sample. Each observation's actor is canonicalised
        through the VERIFIED identity links; an actor without one is unknown and its row
        is skipped by the checks that read it.
        """
        schema = self.effective_schema(db, relation)
        if not schema:
            raise adm.AdmError(
                adm_manager.ADM_NOT_CONFIGURED,
                "No ADM schema is configured. Set the shared ADM schema in Settings, or override it on this Authority Relation.",
            )
        ev = relation.evidence_slice or {}
        # A stored code that no longer matches the grammar is flagged, not fatal: the valid codes read.
        codes, invalid_codes = adm.split_action_codes(ev.get("action_codes") or [])
        if not codes:
            raise adm.AdmError(
                "evidence_slice_empty",
                "This Authority Relation declares no valid action codes to read, so its DNA-Coefficient (decision-log only) cannot be measured.",
            )
        snapshot = (run.started_at if run is not None and run.started_at else self._now())
        snapshot = snapshot if snapshot.tzinfo else snapshot.replace(tzinfo=timezone.utc)
        window_end = snapshot.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        window_days = int(ev.get("window_days") or 90)
        window_start = window_end - timedelta(days=window_days)
        sample_size = int(ev.get("sample_size") or 500)
        seed = adm.sample_seed(relation.id, relation.version, window_start, window_end)

        sql = adm.observed_sample_sql(
            schema, action_codes=codes, object_refs=list(ev.get("object_refs") or []),
            window_start=window_start, window_end=window_end, as_of=snapshot, seed=seed,
            sample_size=sample_size,
        )
        observed = self._adm_query(sql, allow_truncated=True)
        links_by_entity, _ = self._identity_links(
            schema, snapshot, [obs.get("actor_entity_id") for obs in observed])
        # Disclosure (A6): the sampled observations by status, and the slice's non-contributing count.
        status_counts: Dict[str, int] = {}
        for obs in observed:
            status = obs.get("observation_status") or "UNRECORDED"
            status_counts[status] = status_counts.get(status, 0) + 1
        # The slice's non-contributing count rides on the sample statement (no extra round trip).
        total = observed[0].get("not_contributing_total") if len(observed) else None
        not_contributing = int(total) if total is not None else None

        rows: List[Dict[str, Any]] = []
        unknown = 0
        for obs in observed:
            # The actor's VERIFIED identity at this event's own time, not at the snapshot.
            entity = obs.get("actor_entity_id")
            alias = self._alias_at(links_by_entity.get(entity, []), obs.get("event_at")) if entity else None
            if alias is None:
                unknown += 1
            rows.append(adm.observation_row(
                obs, actor_identity=alias, identity_status="VERIFIED" if alias else "UNKNOWN",
            ))
        reads_facts = bool(adm.fact_references(self._fact_rule_texts(relation)))
        fact_gaps: Dict[str, int] = self._attach_event_facts(schema, relation, observed, rows, snapshot) if reads_facts else {}
        basis = {
            "schema": schema,
            "schema_source": "override" if relation.adm_schema_override else "shared",
            "facts_as_of_event": reads_facts,
            "fact_gaps": fact_gaps,
            "as_of": snapshot.isoformat(),
            "window": {"start": window_start.isoformat(), "end": window_end.isoformat(), "days": window_days},
            "seed": seed,
            "sample_size": sample_size,
            "action_codes": codes,
            "object_refs": list(ev.get("object_refs") or []),
            "observed": len(observed),
            "truncated": bool(getattr(observed, "truncated", False)),
            "invalid_action_codes": invalid_codes,
            "identity_unknown": unknown,
            "observation_status": status_counts,
            "not_contributing": not_contributing,
        }
        return _AdmSample(rows=rows, basis=basis)

    def _fact_rule_texts(self, relation: AuthorityRelationDb) -> List[str]:
        """The rule texts an AR evaluates (its ODRL rule and its checks), for finding fact reads."""
        try:
            rule_texts = [c.rule for c in self._rule_criteria(relation)]
        except ValueError:
            rule_texts = []  # a malformed rule is reported by _decide as a conflict
        return rule_texts + [c.rule for c in self._load_criteria(relation)]

    def _attach_event_facts(
        self, schema: str, relation: AuthorityRelationDb, observed: List[Dict[str, Any]],
        rows: List[Dict[str, Any]], snapshot: datetime,
    ) -> Dict[str, int]:
        """Each row's ``fact`` namespace, as of that row's own event (user decision A).

        One batched read for the sample's VERIFIED actors: their entitlements for the AR role,
        their delegations and the role itself, recorded as of the run snapshot (ADM 4.2). Each
        event is then judged at its own ``event_at``: half-open validity, revocations respected,
        VERIFIED claims only, delegations for the AR's role only. A row without a readable fact
        set (the read failed, or it has no event time) gets an empty namespace, so its checks are
        UNKNOWN and the row is skipped and counted. Returns the gap codes counted over the sample.
        """
        role = relation.actor_role
        verified_flags = [row["actor_identity_status"] == "VERIFIED" for row in rows]
        verified = sorted({obs.get("actor_entity_id") for obs, ok in zip(observed, verified_flags) if ok})
        entitlements: List[Dict[str, Any]] = []
        delegations: List[Dict[str, Any]] = []
        roles: List[Dict[str, Any]] = []
        # A failed or truncated read raises (the DNA run fails with its coded error): a silent
        # unknown would make a measurement look cleaner than the data allows.
        for batch in adm.chunked(verified):
            if role:
                entitlements += self._adm_query(adm.entitlements_batch_sql(
                    schema, entity_ids=batch, role_id=role, as_of=snapshot))
            delegations += self._adm_query(adm.delegations_batch_sql(schema, entity_ids=batch, as_of=snapshot))
        if role:
            roles = self._adm_query(adm.roles_sql(schema, role_id=role, as_of=snapshot))
        ents_by: Dict[str, List[Dict[str, Any]]] = {}
        for e in entitlements:
            ents_by.setdefault(e.get("entity_id"), []).append(e)
        dels_by: Dict[str, List[Dict[str, Any]]] = {}
        for d in delegations:
            dels_by.setdefault(d.get("grantee_entity_id"), []).append(d)

        gaps: Dict[str, int] = {}

        def count(code: str) -> None:
            gaps[code] = gaps.get(code, 0) + 1

        for obs, row, ok in zip(observed, rows, verified_flags):
            event_at = obs.get("event_at")
            if event_at is None:
                row["fact"] = {}
                count("no_event_time")
                continue
            entity = obs.get("actor_entity_id") if ok else None
            facts = adm.derive_facts(
                identity={"entity_id": entity} if entity else None,
                entitlements=ents_by.get(entity, []) if entity else [],
                roles=roles,
                delegations=dels_by.get(entity, []) if entity else [],
                at=event_at, role_id=role,
            )
            row["fact"] = facts
            for code in adm.fact_gaps(schema_configured=True, caller_given=True,
                                      identity_verified=ok, facts=facts):
                count(code)
        return gaps

    def _facts_for(
        self, db: Session, relation: AuthorityRelationDb, req: Dict[str, Any],
        rctx: Optional[_ResolveCtx] = None,
    ) -> Optional[FactsRead]:
        """The resolve-time ``fact.*`` namespace, read only when the AR's rules name one.

        ``None`` = no rule reads a fact (nothing to read). Otherwise a :class:`FactsRead`: the
        values (empty when they can't be read, so every fact is unknown and a rule that reads
        one fails closed) and the gap codes saying why (no schema, no identity, an unverified
        identity, no entitlement, no role, or a failed read). Facts are current at the resolve
        (ADM section 4.2): a revoked, unverified or expired entitlement is not current.
        """
        if not adm.fact_references(self._fact_rule_texts(relation)):
            return None
        schema = self.effective_schema(db, relation)
        if not schema:
            return FactsRead({}, ["no_schema"])
        now = (rctx.facts_now if rctx is not None else None) or self._now()
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        if rctx is not None:
            rctx.facts_now = now

        def query(sql: str) -> List[Dict[str, Any]]:
            if rctx is None:
                return self._adm_query(sql)
            if sql not in rctx.adm_cache:
                rctx.adm_cache[sql] = self._adm_query(sql, deadline=rctx.facts_deadline)
            return rctx.adm_cache[sql]

        caller = req.get("actor_identity")
        try:
            entity: Optional[str] = None
            if caller:
                _, entity_by_alias = adm.identity_index(query(
                    adm.identity_links_sql(schema, as_of=now, aliases=[str(caller)])))
                entity = entity_by_alias.get(str(caller))
            entitlements: List[Dict[str, Any]] = []
            delegations: List[Dict[str, Any]] = []
            roles: List[Dict[str, Any]] = []
            if entity and relation.actor_role:
                entitlements = query(adm.entitlements_sql(schema, entity_id=entity, role_id=relation.actor_role, as_of=now))
            if relation.actor_role:
                roles = query(adm.roles_sql(schema, role_id=relation.actor_role, as_of=now))
            if entity:
                delegations = query(adm.delegations_sql(schema, entity_id=entity, as_of=now))
        except CodedValueError as exc:
            logger.warning("ADM facts unavailable for AR %s (%s); facts are unknown", relation.id, exc.code)
            return FactsRead({}, ["read_failed"])
        values = adm.derive_facts(
            identity={"entity_id": entity} if entity else None,
            entitlements=entitlements, roles=roles, delegations=delegations, at=now,
            role_id=relation.actor_role,
        )
        gaps = adm.fact_gaps(schema_configured=True, caller_given=bool(caller),
                             identity_verified=bool(entity), facts=values)
        return FactsRead(values, gaps)

    def _check_schema_override(self, value: Optional[str], current: Optional[str], caller_is_admin: bool) -> Optional[str]:
        """An AR's ADM schema override. Admin only; the schema must pass the conformance check."""
        text = (value or "").strip() or None
        if text == (current or None):
            return text
        if text is None:
            return None
        if not caller_is_admin:
            raise AuthorityPermissionError(
                "Only an Admin can set the ADM schema for one Authority Relation.",
                field="adm_schema_override", required_level="Admin",
            )
        parsed = adm.parse_schema_fqn(text)
        schema = f"{parsed[0]}.{parsed[1]}"
        report = self._adm.conformance(schema)
        if report["status"] != "conformant":
            raise AdmNonconformantError(schema, report)
        return schema

    # ------------------------------------------------------------- lifecycle

    @staticmethod
    def _ceiling(relation: AuthorityRelationDb) -> float:
        t = relation.dna_max_threshold
        return DEFAULT_DNA_CEILING if t is None else t

    @staticmethod
    def _clear_affirmations(db: Session, relation_id: str) -> None:
        for aff in authority_affirmation_repo.list_for_relation(db, relation_id=relation_id):
            authority_affirmation_repo.update(db, db_obj=aff, obj_in={
                "affirmed": False, "affirmed_by": None, "affirmed_at": None,
            })

    @staticmethod
    def _check_transition(relation: AuthorityRelationDb, status: str) -> None:
        """The allowed status changes, from ``_ALLOWED_TRANSITIONS`` (S3)."""
        current = relation.status
        allowed = status in _ALLOWED_TRANSITIONS.get(current, set())
        if current == STATUS_NEEDS_REVIEW and status == STATUS_DRAFT and getattr(relation, "activated_at", None):
            allowed = False
        if not allowed:
            raise AuthorityStatusError(
                f"An Authority Relation cannot go from '{current}' to '{status}'.",
                reason="transition_not_allowed", **{"from": current, "to": status},
            )

    def _check_activation(self, db: Session, relation: AuthorityRelationDb) -> None:
        """The gates for activation: a gate to decide with, an ODRL rule or an enabled check (B5),
        as ``_decide`` accepts; a measurement and the approvals of the current definition (B6);
        the ceiling. Raises AuthorityStatusError."""
        try:
            has_rule = bool(self._rule_criteria(relation))
        except ValueError:
            has_rule = False  # a malformed rule is no gate; it was refused on save
        if not has_rule and not self._load_criteria(relation):
            raise AuthorityStatusError(
                "Add a rule or at least one enabled decision check before activating this version.",
                reason="no_enabled_checks",
            )
        if relation.dna_magnitude is None:
            raise AuthorityStatusError("The DNA-Coefficient (decision-log only) has not been measured yet.", reason="not_measured")
        current = self.definition_hash(db, relation)
        latest_ok = self._latest_succeeded_run(db, relation.id)
        if latest_ok is None or latest_ok.definition_hash != current:
            raise AuthorityStatusError(
                "The DNA-Coefficient (decision-log only) was measured on an earlier draft. Measure this definition again.",
                reason="dna_stale",
            )
        # A cited reference changed after the measurement (A5): measure again. Computed from the
        # reference's own record, so the cached dna_stale flag is not the only guard.
        changed = self.policy_changed_at(db, relation)
        measured = apol._aware(relation.dna_measured_at)
        if relation.dna_stale or (changed is not None and measured is not None and measured < changed):
            raise AuthorityStatusError(
                "A cited policy reference changed after the DNA-Coefficient (decision-log only) was measured. Measure this definition again.",
                reason="policy_changed",
            )
        ceiling = self._ceiling(relation)
        if relation.dna_magnitude > ceiling:
            raise AuthorityStatusError(
                f"DNA-Coefficient (decision-log only) {relation.dna_magnitude} exceeds the maximum {ceiling}.",
                reason="ceiling_exceeded", magnitude=relation.dna_magnitude, ceiling=ceiling,
            )
        # Upstream versions may have changed since this version's edges were saved (review #7):
        # re-check every edge against the upstream families' active versions now.
        head = self._family_slug_of(db, relation)
        if head:
            for edge in authority_prerequisite_repo.list_for_relation(db, relation_id=relation.id):
                if self._cycle_would_close(db, head, edge.prerequisite_family_slug):
                    raise AuthorityStatusError(
                        f"Activating this version would close a prerequisite cycle through "
                        f"'{edge.prerequisite_family_slug}'.",
                        reason="prerequisite_cycle", prerequisite=edge.prerequisite_family_slug,
                    )
        approvers = self._approvers(db, relation.id)
        if not approvers:
            raise AuthorityStatusError(
                "Name at least one required approver before activation.", reason="affirmations_missing",
            )
        if any(a.affirmed and a.definition_hash != current for a in approvers):
            raise AuthorityStatusError(
                "An approver affirmed an earlier draft. Affirm this definition again.",
                reason="affirmations_stale",
            )
        if not all(a.affirmed for a in approvers):
            raise AuthorityStatusError(
                "All required affirmations must be completed before activation.",
                reason="affirmations_missing",
            )
        # Three functions (A3): an affirmer of each of business, technical and governance, on top of
        # the required approvers. The app setting relaxes it to the approvals alone.
        if asettings.require_three_functions(db):
            covered = self.affirmed_functions(db, relation.id, current_hash=current)
            missing = [f for f in authority_dna.AFFIRMATION_FUNCTIONS if f not in covered]
            if missing:
                raise AuthorityStatusError(
                    "Activation needs an affirmation from each function. Missing: " + ", ".join(missing) + ".",
                    reason="functions_missing", missing_functions=missing,
                )

    def set_status(
        self, db: Session, relation_id: str, status: str, caller_is_admin: bool = False,
        caller: Union[str, Sequence[Optional[str]], None] = None, sod_waiver: bool = False,
    ) -> Optional[AuthorityRelationDb]:
        """Move an AR to another status. Returns None when the AR does not exist.

        Activating a version is open to a Read-write user who didn't author it (#1776 rule):
        the author can't activate it, unless a workspace admin or a direct Ontos Admin waives it
        on the record (``sod_waiver``). Retiring, taking an active version out of service and
        bringing a retired one back stay Admin-only (``caller_is_admin``). Refusals raise
        ``AuthorityPermissionError`` (an Admin-only move), ``AuthorityActivationAuthorError``
        (separation of duties) or ``AuthorityStatusError`` (an illegal transition, or an
        activation gate that failed, with the gate as ``reason``).
        """
        relation = authority_relation_repo.get(db, relation_id)
        if not relation:
            return None
        if (status == STATUS_RETIRED or relation.status in (STATUS_ACTIVE, STATUS_RETIRED)) and not caller_is_admin:
            raise AuthorityPermissionError(
                f"Only an Admin can change an Authority Relation from '{relation.status}' "
                f"to '{status}'.",
                **{"from": relation.status, "to": status, "required_level": "Admin"},
            )
        if status == STATUS_ACTIVE and relation.status != STATUS_ACTIVE and self._is_definition_author(relation, caller):
            if not sod_waiver:
                raise AuthorityActivationAuthorError(
                    "Separation of duties: you authored this version, so you can't activate it. "
                    "Another Read-write user can, or a workspace admin or an Ontos Admin can waive this.",
                )
            who = caller if isinstance(caller, str) else next((c for c in caller if c), None)
            self._log_timeline(
                db, relation_id,
                f"Separation of duties waived: {who} activated the version they authored (break-glass).",
            )
        if status not in _ALLOWED_STATUSES:
            raise AuthorityInvalidError(f"Unknown status '{status}' — expected one of {_ALLOWED_STATUSES}.")
        if status == relation.status:
            return relation
        self._check_transition(relation, status)
        if status == STATUS_ACTIVE:
            self._check_activation(db, relation)

        previous = relation.status
        changes: Dict[str, Any] = {"status": status}
        if status == STATUS_ACTIVE and getattr(relation, "activated_at", None) is None:
            changes["activated_at"] = self._now()
        updated = authority_relation_repo.update(db, db_obj=relation, obj_in=changes)
        if status == STATUS_RETIRED:
            self._clear_affirmations(db, relation_id)
        if status == STATUS_ACTIVE:
            self._retire_other_active_versions(db, updated)
        self._log_timeline(db, relation_id, f"Status changed from {previous} to {status}.")
        self._reindex(db, updated)
        return updated

    def _retire_other_active_versions(self, db: Session, relation: AuthorityRelationDb) -> None:
        """Activating a version retires the family's other active ones (S2), so a pinned
        UUID can't keep answering with a superseded verdict. Each gets a timeline entry."""
        family_id = getattr(relation, "version_family_id", None) or relation.id
        for other in authority_relation_repo.get_family_versions(db, family_id=family_id):
            if other.id == relation.id or other.status != STATUS_ACTIVE:
                continue
            authority_relation_repo.update(db, db_obj=other, obj_in={"status": STATUS_RETIRED})
            self._clear_affirmations(db, other.id)
            self._log_timeline(db, other.id, f"Retired: version {relation.version} was activated in its place.")
            self._log_timeline(db, relation.id, f"Retired the earlier active version {other.version}.")

    # --------------------------------------------------------- runtime gate

    def _policy_citation(self, db: Session, relation: AuthorityRelationDb,
                         prefetch: Optional["_ListPrefetch"] = None) -> Optional[Dict[str, Any]]:
        policies = prefetch.policies if prefetch is not None else None
        return apol.AuthorityPolicyManager().citation(db, relation, policies=policies)

    @staticmethod
    def _flat_domain_context(relation: AuthorityRelationDb) -> Dict[str, Any]:
        """Params plus each ``eq`` / ``isAnyOf`` scope value by key."""
        dc = arule.normalize_domain_context(relation.domain_context)
        flat = dict(dc["params"])
        for c in dc["scope"]:
            if c.get("operator") in ("eq", "isAnyOf"):
                flat.setdefault(arule.scope_key(c["leftOperand"]), c.get("rightOperand"))
        return flat

    def _rule_criteria(self, relation: AuthorityRelationDb) -> List[Criterion]:
        """The AR's ODRL rule compiled to engine criteria (prohibitions,
        constraints, duties). Raises ValueError on a malformed stored rule."""
        return arule.compile_rule(getattr(relation, "rule", None))

    @staticmethod
    def _ref_ctx(resolved_refs: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
        """``domain_context.<key>`` / ``domain_context.params.<key>`` refs as ``ctx.<key>``."""
        out: Dict[str, Any] = {}
        for r in resolved_refs or []:
            key = arule.ref_param_key(r.get("field_path"))
            if key:
                out[key] = r.get("value")
        return out

    def _policy_ref_for_relation(self, db: Session, relation: AuthorityRelationDb) -> Dict[str, Any]:
        """The AR's reference view, looked up once (DNA runs, the rule dry-run for a stored AR)."""
        return apol.AuthorityPolicyManager().policy_ref(db, relation)

    def _evaluation_object(
        self,
        relation: AuthorityRelationDb,
        req: Dict[str, Any],
        resolved_refs: Optional[List[Dict[str, Any]]],
        policy_ref: Dict[str, Any],
        facts: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """The request as rules see it: ``obj.<field>`` (normalised), ``req.<key>``,
        ``ctx.<param>``, ``obj.ref_<field_path>`` and ``policy_ref.*`` (ARF 1.2.0).
        Request keys in the ``ref_`` / ``ctx`` / ``req`` / ``policy_ref`` namespaces are
        dropped (anti-spoofing); a request field named ``justification`` is an ordinary field."""
        flat = {k: v for k, v in req.items() if not str(k).startswith(REF_KEY_PREFIX)}
        for r in resolved_refs or []:
            flat[ref_key(r["field_path"])] = r.get("value")
            if r.get("iri"):
                flat[ref_key(r["field_path"]) + "_iri"] = r["iri"]
        params = arule.normalize_domain_context(relation.domain_context)["params"]
        return arule.evaluation_object(
            authority_dna.normalize_row(flat), params, extra_ctx=self._ref_ctx(resolved_refs),
            policy_ref=policy_ref, facts=facts,
        )

    def _evaluate_decision(
        self,
        relation: AuthorityRelationDb,
        req: Dict[str, Any],
        resolved_refs: Optional[List[Dict[str, Any]]],
        policy_label: Optional[str],
        policy_ref: Dict[str, Any],
    ) -> Tuple[str, str, List[Dict[str, Any]]]:
        """``(verdict, reason, pending_duties)`` of :meth:`_decide`, without its reason code."""
        verdict, reason, pending, *_ = self._decide(relation, req, resolved_refs, policy_label, policy_ref)
        return verdict, reason, pending

    @staticmethod
    def _unknown_outcome(
        c: Criterion, missing: Tuple[Tuple[str, str], ...],
        request: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str, List[Dict[str, Any]], str, List[str]]:
        """A criterion that can't be decided, because an operand it reads is absent (#1491-1).

        A missing ``ctx.<param>`` is the AR's own configuration, so it is a conflict (the
        answer to a malformed rule). Otherwise the request lacks a value the rule needs:
        ``indeterminate`` (not approved, not refused), naming the fields to supply. Kleene
        evaluation already made the unknown decide the rule (see
        ``compliance_dsl.evaluate_rule_strict``). Returns ``(verdict, reason, pending,
        reason_code, missing_fields)``.
        """
        params = list(dict.fromkeys(k for ns, k in missing if ns == arule.NS_CTX))
        # Only what a request can carry is a missing field. A ``fact.*`` operand is a gap in the
        # person's facts (reported in ``fact_gaps``, withheld from callers who may not see it),
        # and ``policy_ref.*`` comes from the cited reference: neither goes to ``missing_fields``
        # (#1827 follow-up).
        server_side = (arule.NS_CTX, arule.NS_FACT, arule.NS_POLICY_REF)
        fields = list(dict.fromkeys(k for ns, k in missing if ns not in server_side))
        facts_missing = list(dict.fromkeys(f"{arule.NS_FACT}.{k}" for ns, k in missing if ns == arule.NS_FACT))
        policy_missing = list(dict.fromkeys(k for ns, k in missing if ns == arule.NS_POLICY_REF))
        if params:
            names = ", ".join(f"'{k}'" for k in params)
            message = f"The Authority Relation's parameter {names} is missing, so '{c.code}' cannot be decided."
            supplied = [k for k in params if request and k in request]
            if supplied:
                # The request has the value, but ctx reads only the AR's parameters.
                message += (
                    f" The request supplies {', '.join(repr(k) for k in supplied)}: "
                    f"the rule should read it as {arule.NS_REQ}.<name>."
                )
            return (VERDICT_CONFLICT, message, [], REASON_MISSING_PARAMETER, [])
        if fields and not facts_missing and not policy_missing:
            names = ", ".join(f"'{k}'" for k in fields)
            return (VERDICT_INDETERMINATE,
                    f"The request has no value for {names}, so '{c.code}' cannot be decided. "
                    "Supply the missing fields and ask again, or escalate.",
                    [], REASON_MISSING_OPERAND, fields)
        causes = []
        if fields:
            causes.append("the request has no value for " + ", ".join(f"'{k}'" for k in fields))
        if facts_missing:
            # Named in the reason, which is withheld with the rest of the person's fact details
            # (withhold_fact_gaps) whenever a person's facts were read.
            causes.append("the fact " + ", ".join(f"'{k}'" for k in facts_missing)
                          + " could not be read (see fact_gaps)")
        if policy_missing:
            causes.append("the cited policy reference has no " + ", ".join(f"'{k}'" for k in policy_missing))
        advice = "Supply the missing fields and ask again, or escalate." if fields else "Escalate."
        return (VERDICT_INDETERMINATE,
                f"'{c.code}' cannot be decided: {'; '.join(causes)}. {advice}",
                [], REASON_MISSING_OPERAND, fields)

    def _decide(
        self,
        relation: AuthorityRelationDb,
        req: Dict[str, Any],
        resolved_refs: Optional[List[Dict[str, Any]]],
        policy_label: Optional[str],
        policy_ref: Dict[str, Any],
        facts: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str, List[Dict[str, Any]], Optional[str], List[str]]:
        """Deterministic evaluation of the request against the AR's rule and checks.

        Order: prohibitions and permission constraints (ODRL rule), then the
        Compliance Checks; the first failure denies with its message. Duties
        come last: an unfulfilled duty makes the decision ``conditional`` and
        is returned in the pending list. No rule and no checks = an
        unconstrained gate (approve). A failure whose item cites a policy clause
        names it (``[POL v3 §7.2]``).

        Rules evaluate with three-valued strict semantics (#1491-1, see
        ``compliance_dsl.evaluate_rule_strict``). An UNKNOWN gating criterion (a constraint,
        check or prohibition) is not approved and not refused: it is ``indeterminate``, with a
        reason naming the absent request fields. A missing ``ctx`` parameter is a conflict, since
        it is the AR's own configuration. An UNKNOWN duty stays unfulfilled.
        Returns ``(verdict, reason, pending_duties, reason_code, missing_fields)``.
        """
        obj = self._evaluation_object(relation, req, resolved_refs, policy_ref, facts=facts)
        try:
            rule_criteria = self._rule_criteria(relation)
        except ValueError as e:
            return VERDICT_CONFLICT, f"The Authority Relation's rule is malformed: {e}", [], None, []
        if not rule_criteria and not self._load_criteria(relation):
            # B5: a version with no rule and no enabled check approves nothing.
            return VERDICT_NO_AUTHORITY, NO_ENABLED_CHECKS_MESSAGE, [], None, []
        duties = [c for c in rule_criteria if c.kind == arule.KIND_DUTY]
        gating = [c for c in rule_criteria if c.kind != arule.KIND_DUTY] + self._load_criteria(relation)
        # A definite failure anywhere denies, whatever the order: an undecided criterion before
        # it must not turn a "no" into "send more fields" (#1491 follow-up). Only when nothing
        # fails does the first undecided criterion decide (indeterminate, or conflict for ctx).
        undecided = None
        for c in gating:
            parse_error = authority_dna.rule_parse_error(c.rule)
            if parse_error:
                # Fail closed, and say it's the AR's configuration, not the request.
                return VERDICT_CONFLICT, f"Criterion '{c.code}' has a malformed rule: {parse_error}", [], None, []
            outcome = evaluate_rule_strict(c.rule, obj)
            if outcome.passed is None:
                if undecided is None:
                    undecided = (c, outcome.missing)
                continue
            if not outcome.passed:
                return VERDICT_DENIED, _cite(c.message or outcome.message or f"Criterion '{c.code}' failed",
                                             c.clause, policy_label), [], None, []
        if undecided is not None:
            c, missing = undecided
            verdict, reason, pending, code, missing_fields = self._unknown_outcome(
                c, missing, obj.get(arule.NS_REQ))
            return verdict, _cite(reason, c.clause, policy_label), pending, code, missing_fields
        pending: List[Dict[str, Any]] = []
        for c in duties:
            outcome = evaluate_rule_strict(c.rule, obj)
            if outcome.passed is None and any(ns == arule.NS_CTX for ns, _ in outcome.missing):
                verdict, reason, pending_, code, missing = self._unknown_outcome(
                    c, outcome.missing, obj.get(arule.NS_REQ))
                return verdict, _cite(reason, c.clause, policy_label), pending_, code, missing
            if outcome.passed is not True:
                duty = {"duty": c.code, "message": c.message}
                if c.clause:
                    duty["clause"] = c.clause
                pending.append(duty)
        if pending:
            return VERDICT_CONDITIONAL, "permitted once duties are fulfilled: " + ", ".join(
                d["message"] or d["duty"] for d in pending), pending, None, []
        return VERDICT_APPROVED, "all checks passed", [], None, []

    # ------------------------------------------------- policy-basis gate (A1)

    @staticmethod
    def _policy_state(db: Session, rctx: Optional["_ResolveCtx"], policy_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """The cited reference and its family, loaded once per resolve (``rctx``) and read by every
        check that needs it: the basis gate, the freshness check and the citation."""
        if not policy_id:
            return None
        if rctx is not None and policy_id in rctx.policies:
            return rctx.policies[policy_id]
        policy = authority_policy_repo.get(db, policy_id)
        state = None
        if policy is not None:
            family = authority_policy_repo.get_family_versions(db, family_id=policy.version_family_id or policy.id)
            state = {"policy": policy, "family": list(family)}
        if rctx is not None:
            rctx.policies[policy_id] = state
        return state

    @staticmethod
    def _newer_in_effect(state: Dict[str, Any], at: datetime) -> List[AuthorityPolicyDb]:
        """Versions of the family created after the cited one whose window has started by ``at``.
        Only these supersede it: a draft successor (no valid_from) changes nothing for its citers."""
        policy = state["policy"]
        mine = apol._aware(policy.created_at)
        out: List[AuthorityPolicyDb] = []
        for v in state["family"]:
            if v.id == policy.id or apol._aware(v.created_at) <= mine:
                continue
            if v.valid_from is not None and apol._aware(v.valid_from) <= at:
                out.append(v)
        return out

    def basis_problems(
        self, db: Session, relation: AuthorityRelationDb, at: Optional[datetime] = None,
        rctx: Optional["_ResolveCtx"] = None,
    ) -> List[str]:
        """The basis problems of the AR's cited reference at ``at`` (default now), in order.

        ``uncited`` when no reference is cited. ``expired`` and ``not_yet_valid`` from the window,
        through the same view the checks read. ``superseded`` when a newer version of the family is
        in effect (its window has started). The reference's own status plays no part.
        """
        at = apol._aware(at) or apol._aware(self._now())
        state = self._policy_state(db, rctx, relation.authority_policy_id)
        if state is None:
            return [BASIS_UNCITED]
        policy = state["policy"]
        problems: List[str] = []
        if apol.policy_ref_view(policy, at)["expired"]:
            problems.append(BASIS_EXPIRED)
        start = apol._aware(policy.valid_from)
        if start is not None and at < start:
            problems.append(BASIS_NOT_YET_VALID)
        if self._newer_in_effect(state, at):
            problems.append(BASIS_SUPERSEDED)
        return problems

    def dna_freshness(
        self, db: Session, relation: AuthorityRelationDb, rctx: Optional["_ResolveCtx"] = None,
    ) -> Dict[str, Any]:
        """Whether the AR's DNA-Coefficient measurement is too old, or predates a change to a cited
        reference (A5). Stale by age when older than the AR's maximum (its own ``dna_max_age_days``,
        else the app setting). Stale by policy when a cited reference changed after it was taken, or
        the ``dna_stale`` flag says so. A never-measured AR is not stale: activation refuses it."""
        settings = rctx.settings if rctx is not None and rctx.settings else asettings.effective(db)
        limit = getattr(relation, "dna_max_age_days", None) or settings["dna_max_age_days"]
        now = apol._aware((rctx.now if rctx is not None else None) or self._now())
        measured = apol._aware(relation.dna_measured_at)
        age_days = None
        by_age = False
        by_policy = False
        if measured is not None:
            age = now - measured
            age_days = age.days
            by_age = age > timedelta(days=limit)
            changed = self.policy_changed_at(db, relation, rctx=rctx, at=now)
            by_policy = bool(getattr(relation, "dna_stale", False)) or (changed is not None and measured < changed)
        if by_policy:
            message = "Re-measure the DNA-Coefficient: a cited policy reference changed after the last measurement."
        elif by_age:
            message = (f"Re-measure the DNA-Coefficient: the last measurement is {age_days} days old "
                       f"(the maximum is {limit}).")
        else:
            message = None
        return {
            "max_age_days": limit,
            "measured_at": measured.isoformat() if measured is not None else None,
            "age_days": age_days,
            "stale_by_age": by_age,
            "stale_by_policy_change": by_policy,
            "stale": message is not None,
            "message": message,
        }

    def policy_changed_at(
        self, db: Session, relation: AuthorityRelationDb,
        rctx: Optional["_ResolveCtx"] = None, at: Optional[datetime] = None,
    ) -> Optional[datetime]:
        """When the cited reference last changed in a way that counts for a measurement (A5): its own
        definition-relevant change, or the start of a newer version now in effect. None without one."""
        at = apol._aware(at) or apol._aware(self._now())
        state = self._policy_state(db, rctx, relation.authority_policy_id)
        if state is None:
            return None
        times = [apol._aware(state["policy"].definition_changed_at or state["policy"].created_at)]
        times += [apol._aware(v.valid_from) for v in self._newer_in_effect(state, at)]
        return max(times)

    @staticmethod
    def _basis_exception_covers(relation: AuthorityRelationDb, gating: List[str]) -> Optional[Dict[str, Any]]:
        """The recorded exception when it covers every gating problem of the cited reference now."""
        exc = getattr(relation, "basis_exception", None)
        if not isinstance(exc, dict) or exc.get("policy_id") != relation.authority_policy_id:
            return None
        return exc if set(gating) <= set(exc.get("problems") or []) else None

    def _basis_gate(
        self, db: Session, relation: AuthorityRelationDb,
        verdict: str, reason: str, own_pending: List[Dict[str, Any]],
        rctx: Optional["_ResolveCtx"] = None,
    ) -> Tuple[str, str, List[Dict[str, Any]], Dict[str, Any], Optional[str]]:
        """Apply the policy-basis setting to an approval or a conditional. Returns
        ``(verdict, reason, own_pending, basis, reason_code)``; ``basis`` is the record for provenance.

        ``off``: nothing gated. ``conditional``: every basis problem, a missing reference included,
        makes an approval conditional on a duty (``cite_or_confirm_basis`` without a reference,
        ``confirm_basis_exception`` otherwise); a recorded exception fulfils it. ``strict``: the same
        problems refuse the decision (``no_authority``, coded ``basis_<problem>``); an exception does not
        lift it. A verdict that is already a refusal is left as it is.
        """
        settings = rctx.settings if rctx is not None and rctx.settings else asettings.effective(db)
        own = getattr(relation, "authority_basis_enforcement", None)
        mode = own if own in asettings.BASIS_MODES else settings["basis_mode"]
        problems = self.basis_problems(db, relation, rctx=rctx)
        basis: Dict[str, Any] = {"mode": mode, "problems": problems, "outcome": "clear"}
        if not problems:
            return verdict, reason, own_pending, basis, None
        if mode == asettings.BASIS_OFF:
            basis["outcome"] = "not_gated"
            return verdict, reason, own_pending, basis, None
        gating = list(problems)
        if verdict not in (VERDICT_APPROVED, VERDICT_CONDITIONAL):
            basis["outcome"] = "not_needed"
            return verdict, reason, own_pending, basis, None
        text = "; ".join(BASIS_PROBLEM_TEXT[p] for p in gating)
        if mode == asettings.BASIS_STRICT:
            basis["outcome"] = "refused"
            return (VERDICT_NO_AUTHORITY, f"The policy basis does not hold: {text}.", [], basis,
                    REASON_BASIS_PREFIX + gating[0])
        exc = self._basis_exception_covers(relation, gating)
        if exc is not None:
            basis.update({"outcome": "excepted", "exception": {
                "recorded_by": exc.get("recorded_by"), "recorded_at": exc.get("recorded_at")}})
            return verdict, reason, own_pending, basis, None
        basis["outcome"] = "conditional"
        if BASIS_UNCITED in gating:
            duty = {"duty": DUTY_CITE_OR_CONFIRM_BASIS,
                    "message": "Cite a policy reference, or record a basis exception: the Authority Relation cites no policy reference",
                    "basis": gating}
        else:
            duty = {"duty": DUTY_CONFIRM_BASIS_EXCEPTION,
                    "message": f"Confirm an exception to the policy basis: {text}",
                    "basis": gating}
        return VERDICT_CONDITIONAL, reason, own_pending + [duty], basis, None

    def record_basis_exception(
        self, db: Session, relation_id: str, *, caller_is_admin: bool,
        recorded_by: Optional[str], notes: str,
    ) -> Optional[AuthorityRelationDb]:
        """Record an exception to the policy-basis gate for the problems the AR has now (Admin only).

        A reason is required. It binds to the cited reference (none, when uncited) and the problems it
        has now: a new problem, or another reference, needs a new exception. None when the AR is missing.
        """
        if not caller_is_admin:
            raise AuthorityPermissionError(
                "Only an Admin can record a policy-basis exception.",
                field="basis_exception", required_level="Admin",
            )
        text = (notes or "").strip()
        if not text:
            raise AuthorityInvalidError("Say why the basis exception is accepted.", field="notes", reason="notes_required")
        relation = authority_relation_repo.get(db, relation_id)
        if relation is None:
            return None
        problems = self.basis_problems(db, relation)
        if not problems:
            raise AuthorityInvalidError(
                "The cited policy reference holds now, so there is no basis exception to record.",
                reason="basis_holds",
            )
        exception = {
            "policy_id": relation.authority_policy_id,
            "problems": problems,
            "recorded_by": recorded_by,
            "recorded_at": self._now().isoformat(),
            "notes": text,
        }
        relation = authority_relation_repo.update(db, db_obj=relation, obj_in={"basis_exception": exception})
        self._log_timeline(db, relation_id, f"Policy-basis exception recorded ({', '.join(problems)}) by {recorded_by or 'an Admin'}: {text}")
        return relation

    def clear_basis_exception(self, db: Session, relation_id: str, *, caller_is_admin: bool) -> Optional[AuthorityRelationDb]:
        """Withdraw a recorded basis exception. Admin only."""
        if not caller_is_admin:
            raise AuthorityPermissionError(
                "Only an Admin can withdraw a policy-basis exception.",
                field="basis_exception", required_level="Admin",
            )
        relation = authority_relation_repo.get(db, relation_id)
        if relation is None:
            return None
        relation = authority_relation_repo.update(db, db_obj=relation, obj_in={"basis_exception": None})
        self._log_timeline(db, relation_id, "Policy-basis exception withdrawn.")
        return relation

    def _check_scope(
        self, relation: AuthorityRelationDb, req: Dict[str, Any], rctx: "_ResolveCtx",
    ) -> Tuple[bool, str, List[Dict[str, Any]]]:
        """The request context against the AR's scope (``domain_context.scope``).
        A value also matches through concept-label equivalence (label ↔ IRI)."""
        context = {k: v for k, v in req.items()
                   if k not in arule.RESERVED_KEYS and not str(k).startswith(REF_KEY_PREFIX)}
        def equivalents(v: Any) -> set:
            key = str(v)
            if key not in rctx.equivalents:
                rctx.equivalents[key] = self._caller_equivalents(v, rctx.semantic_models_manager)
            return rctx.equivalents[key]

        return arule.check_scope(relation.domain_context, context, equivalents=equivalents)

    def resolve(
        self,
        db: Session,
        ar_ref: str,
        req: Dict[str, Any],
        record: bool = True,
        require_active: bool = True,
        semantic_models_manager: Optional[Any] = None,
        obo_ws_factory: Optional[Callable[[], Any]] = None,
        app_ws_factory: Optional[Callable[[], Any]] = None,
        mcp_client_factory: Optional[Callable[..., Any]] = None,
        disclose_fact_gaps: bool = False,
        source: str = DECISION_SOURCE_REST,
        correlation: Optional[Dict[str, Optional[str]]] = None,
        may_record: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Deterministically resolve a decision against an AR (by id or slug).

        ``source`` is the channel a recorded decision names (``DECISION_SOURCE_MCP`` from the
        MCP tool, ``DECISION_SOURCE_REST`` from the resolve route). It is stored on the row only
        when ``record`` is true.

        Production/MCP use requires the AR to be ``active`` and records the
        decision (``require_active=True``, ``record=True``). The detail-view
        **Test** dry-run passes ``require_active=False, record=False`` so an author
        can preview the verdict for a draft/needs_review AR without affecting the
        usage counters. Returns ``no_authority`` when the AR does not exist, or
        (in production mode) is not active.

        Walks any declared ``authority_prerequisites`` depth-first before
        materialising ``authority_resource_refs`` and evaluating the AR's own
        criteria; a required prerequisite that comes back non-approved
        short-circuits the outer verdict to ``denied`` (``conflict`` on a
        cycle). The chain and the resolved refs are attached to the response
        and persisted together on the decision's ``provenance`` column.

        ``semantic_models_manager`` is optional — when a route supplies it,
        ``ontos_entity`` refs targeting Business Concepts can look up a
        label from the semantic graph; otherwise the IRI is passed through
        verbatim (safe for unit tests and cold-start resolves).

        ``obo_ws_factory`` / ``app_ws_factory`` lazily build the caller-scoped
        and app-SP WorkspaceClients for ``mcp_tool`` refs (picked per AR by
        ``resolver_auth``). All MCP calls in one resolve, prerequisites
        included, share a ``RESOLVE_BUDGET_S`` deadline; an MCP failure or
        timeout makes that AR's verdict ``no_authority``.

        ``disclose_fact_gaps``: the result names why the facts couldn't be read only when
        the caller may see that (:func:`may_see_fact_gaps`); otherwise ``fact_gaps`` is empty.
        The recorded decision keeps them either way.

        ``correlation`` holds the caller's ``case_id``, ``parent_decision_id``, ``trace_id`` and
        ``span_id`` (each optional; the boundary has checked them), and ``requested_by``, the caller's
        identity as the boundary knows it. A recorded decision keeps them, and each prerequisite it walked
        is recorded as a child row (see :meth:`_record_walked_decisions`).
        The response's ``decision_id`` is the recorded row, or ``None`` when nothing was recorded.

        ``may_record`` says whether the caller may write a decision (Use); it defaults to ``record``.
        Only then is the parent decision looked up (see :meth:`_checked_correlation`).
        """
        may_record = record if may_record is None else may_record
        # A prerequisite row always has its parent, so it records the requester even when the top
        # row, with no case or parent of its own, doesn't (see _checked_correlation).
        requester = ((correlation or {}).get(CORRELATION_REQUESTER) or None) if may_record else None
        correlation = self._checked_correlation(db, correlation, may_record=may_record)
        rctx = _ResolveCtx(
            semantic_models_manager=semantic_models_manager,
            obo_ws_factory=obo_ws_factory,
            app_ws_factory=app_ws_factory,
            mcp_client_factory=mcp_client_factory or McpHttpClient,
            deadline=Deadline(RESOLVE_BUDGET_S),
            facts_deadline=Deadline(RESOLVE_FACTS_BUDGET_S),
            write_cache=record,
            decision_source=source,
            correlation=correlation,
            requester=requester,
        )
        rctx.now = self._now()
        rctx.settings = asettings.effective(db)
        out = self._resolve_internal(
            db, ar_ref, req, visited=set(),
            record=record, require_active=require_active, rctx=rctx,
        )
        out.pop("own_pending_duties", None)
        # Top-level only: the verdict's three-function status (one definition hash, read once).
        if out.get("relation_id"):
            out["tri_functional"] = self.tri_functional(db, out["relation_id"])
        return out if disclose_fact_gaps else withhold_fact_gaps(out)

    def test_relation(
        self,
        db: Session,
        relation_id: str,
        req: Dict[str, Any],
        *,
        caller_can_write: bool,
        caller_is_admin: bool,
        caller_identity: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """The author's Test dialog: a dry run that records nothing.

        Needs Read-write (B2), except that a Read-only caller may dry-run as
        themselves, the signer (#1780). An ``app_sp`` AR is dry-run only by an Admin,
        since the dry run calls the MCP tool as the app service principal.
        """
        if not caller_can_write:
            req = self._self_signed_dry_run(req, caller_identity)
        relation = self.resolve_relation_ref(db, relation_id)
        if relation is not None and not caller_is_admin:
            sp_slug = self._app_sp_in_prerequisite_walk(db, relation)
            if sp_slug is not None:
                raise AuthorityPermissionError(
                    "Only an Admin can test an Authority Relation whose chain resolves as the app "
                    "service principal.",
                    required_level="Admin", ar=sp_slug,
                )
        return self.resolve(db, relation_id, req, record=False, require_active=False, **kwargs)

    @staticmethod
    def _self_signed_dry_run(req: Dict[str, Any], caller_identity: Optional[str]) -> Dict[str, Any]:
        """The request of a Read-only caller's dry run: the caller is the signer (#1780).

        Checked on the merged request (``params`` and ``context`` fold into it), so a
        signer can't be set around the typed field. Another signer is refused, not
        replaced, so the caller sees why the verdict isn't theirs.
        """
        if not caller_identity:
            raise AuthorityPermissionError(
                "Testing an Authority Relation needs Read-write on Authority Resolution.",
                required_level="Read/Write",
            )
        signer = req.get("actor_identity")
        if signer not in (None, "") and str(signer).strip().lower() != caller_identity.strip().lower():
            raise AuthorityPermissionError(
                "Without Read-write on Authority Resolution you can test an Authority Relation "
                "only as yourself, the signer.",
                required_level="Read/Write",
            )
        scoped = {k: v for k, v in req.items() if k != "arf:actor"}
        scoped["actor_identity"] = caller_identity
        return scoped

    def require_admin_for_app_sp(self, db: Session, relation_id: str, caller_is_admin: bool) -> None:
        """A chain that resolves as the app service principal runs only for an Admin (#859 review).

        The app SP's MCP references are remote calls made with the app's own identity, so a
        Read-only caller can't trigger them through resolve or test.
        """
        relation = self.resolve_relation_ref(db, relation_id)
        if relation is None or caller_is_admin:
            return
        sp_slug = self._app_sp_in_prerequisite_walk(db, relation)
        if sp_slug is not None:
            raise AuthorityPermissionError(
                "Only an Admin can resolve an Authority Relation whose chain resolves as the app "
                "service principal.",
                required_level="Admin", ar=sp_slug,
            )

    def _app_sp_in_prerequisite_walk(self, db: Session, relation: AuthorityRelationDb) -> Optional[str]:
        """The slug (or id) of the first app_sp AR in this AR's prerequisite walk, itself included.

        A dry run walks the prerequisites and calls their MCP refs as the app SP,
        so one app_sp AR anywhere in the chain counts (B2). Each version walks its
        own edges, and an upstream family is walked through its active version.
        """
        seen: set = set()
        stack = [relation]
        while stack:
            current = stack.pop()
            if current.resolver_auth == RESOLVER_AUTH_APP_SP:
                return current.slug or current.id
            if current.id in seen:
                continue
            seen.add(current.id)
            for edge in authority_prerequisite_repo.list_for_relation(db, relation_id=current.id):
                upstream = self.resolve_relation_ref(db, edge.prerequisite_family_slug)
                if upstream is not None:
                    stack.append(upstream)
        return None

    def _resolve_internal(
        self,
        db: Session,
        ar_ref: str,
        req: Dict[str, Any],
        *,
        visited: set,
        record: bool,
        require_active: bool,
        rctx: _ResolveCtx,
    ) -> Dict[str, Any]:
        """One resolve, top-level or a prerequisite walked by its parent.

        A prerequisite (the walker passes ``record=False``) is kept as a node under the resolve
        that walked it; the top-level resolve writes its node rows once it has recorded its own
        decision. ``_decision`` is the internal payload of a resolve that reached a verdict, and
        it is popped here so it never reaches a caller.
        """
        parent_nodes = rctx.walk_nodes
        nodes: List[Dict[str, Any]] = []
        rctx.walk_nodes = nodes
        try:
            out = self._resolve_decision(
                db, ar_ref, req, visited=visited, record=record, require_active=require_active, rctx=rctx,
            )
        finally:
            rctx.walk_nodes = parent_nodes
        decision = out.pop("_decision", None)
        if parent_nodes is not None:
            if decision is not None:
                parent_nodes.append({"decision": decision, "children": nodes})
            return out
        out["decision_id"] = decision["id"] if decision is not None and record else None
        if out["decision_id"] is not None:
            self._record_walked_decisions(
                db, parent_id=out["decision_id"], nodes=nodes, req=req, correlation=rctx.correlation,
                requester=rctx.requester,
            )
        return out

    def _checked_correlation(
        self, db: Session, correlation: Optional[Dict[str, Optional[str]]], *, may_record: bool,
    ) -> Dict[str, Optional[str]]:
        """The correlation ids a resolve keeps, with the parent decision checked against them (#1294).

        Only a caller who may record gets the ids looked at: for anyone else they are dropped
        before any lookup, so a Read-only resolve or dry run cannot probe which decision ids exist.
        For a caller who may record, the parent must exist, must be a resolve decision (not an
        evidence row) and must belong to the same case. A child with no case inherits the parent's
        case; a child naming a case other than its parent's (any case, when the parent has none) is refused.

        ``requested_by`` (the boundary's caller, never the request) is kept on a row that has a case or a
        parent, so anyone who links a row into a case can be seen; other rows keep it empty. The
        prerequisite rows of a walk always have a parent, so they take the caller's identity directly
        (see :meth:`_record_walked_decisions`).
        """
        ids = {name: (correlation or {}).get(name) or None for name in CORRELATION_FIELDS}
        requester = (correlation or {}).get(CORRELATION_REQUESTER) or None
        if not may_record:
            return {**dict.fromkeys(CORRELATION_FIELDS), CORRELATION_REQUESTER: None}
        if ids["parent_decision_id"] is not None:
            parent = authority_decision_repo.get(db, ids["parent_decision_id"])
            if parent is None:
                raise AuthorityInvalidError("The parent decision was not found.", field="parent_decision_id")
            if parent.source == DECISION_SOURCE_EVIDENCE:
                raise AuthorityInvalidError(
                    "The parent decision is an evidence row, not a resolve decision.", field="parent_decision_id",
                )
            if ids["case_id"] is None:
                ids["case_id"] = parent.case_id
            elif ids["case_id"] != parent.case_id:
                raise AuthorityInvalidError(
                    "The parent decision belongs to another case.", field="parent_decision_id",
                )
        linked = ids["case_id"] is not None or ids["parent_decision_id"] is not None
        ids[CORRELATION_REQUESTER] = requester if linked else None
        return ids

    def _record_walked_decisions(
        self,
        db: Session,
        *,
        parent_id: str,
        nodes: List[Dict[str, Any]],
        req: Dict[str, Any],
        correlation: Dict[str, Optional[str]],
        requester: Optional[str] = None,
    ) -> None:
        """Write each walked prerequisite under its parent as a ``prerequisite`` decision row.

        A child carries the walk's case, trace and span, and the request: all of them describe the
        one resolve call that walked it. It also carries ``requester``, the caller's identity: a child
        always has a parent, so it records who linked it even when the top row has no case or parent.
        Its ``parent_decision_id`` is the resolve that walked it
        (not the caller's own parent id), which gives the tree. A child row does not count in the
        usage counters: a prerequisite walk is not an agent's resolve, as before (``record=False``).
        Parents are written before their children, so the foreign key holds. The walk is iterative
        (pre-order, as a recursion would be), so a deep prerequisite chain cannot exhaust the recursion limit.
        """
        stack = [(parent_id, node) for node in reversed(nodes)]
        while stack:
            owner_id, node = stack.pop()
            decision = node["decision"]
            authority_decision_repo.create(db, obj_in={
                "id": decision["id"],
                "relation_id": decision["relation_id"],
                "relation_version": decision["relation_version"],
                "source": DECISION_SOURCE_PREREQUISITE,
                "parent_decision_id": owner_id,
                "case_id": correlation.get("case_id"),
                "trace_id": correlation.get("trace_id"),
                "span_id": correlation.get("span_id"),
                "requested_by": requester,
                "actor_identity": req.get("actor_identity"),
                "action": req.get("action"),
                "object_id": req.get("object_id"),
                "request_params": req,
                "verdict": decision["verdict"],
                "reason": decision["reason"],
                "provenance": decision["provenance"],
            })
            stack.extend((decision["id"], child) for child in reversed(node["children"]))

    def _resolve_decision(
        self,
        db: Session,
        ar_ref: str,
        req: Dict[str, Any],
        *,
        visited: set,
        record: bool,
        require_active: bool,
        rctx: _ResolveCtx,
    ) -> Dict[str, Any]:
        # By slug this resolves to the family's active version (the stable @id
        # agents call); by UUID it pins the exact version.
        relation = self.resolve_relation_ref(db, ar_ref)
        if not relation or (require_active and relation.status != STATUS_ACTIVE):
            reason = (
                "no Authority Relation matches the supplied id" if not relation
                else f"Authority Relation is '{relation.status}', not active"
            )
            return {
                "verdict": VERDICT_NO_AUTHORITY,
                "reason": reason,
                "relation_id": relation.id if relation else None,
                "relation_slug": relation.slug if relation else None,
                "prerequisite_chain": [],
                "resolved_refs": [],
                "scope_check": [],
                "pending_duties": [],
                "policy": None,
            }

        citation = self._policy_citation(db, relation)
        policy_ref = apol.policy_ref_from_citation(citation)
        policy_label = f"{citation['policy_key']} v{citation['version']}" if citation and citation.get("policy_key") else None

        # The AR applies only inside its scope; outside it there is no authority
        # to decide with (prerequisites are gated by their own scope).
        in_scope, scope_reason, scope_results = self._check_scope(relation, req, rctx)
        if not in_scope:
            return self._finalize_resolve(
                db, relation, req, VERDICT_NO_AUTHORITY, scope_reason, [], [], record,
                scope_check=scope_results,
                policy=citation, correlation=rctx.correlation, source=rctx.decision_source,
            )

        head_slug = self._family_slug_of(db, relation)
        # Edges belong to the version, so walk them by its id even when the family has no slug.
        head_key = head_slug or relation.id
        chain: List[Dict[str, Any]] = []
        # Entry-time cycle guard: the walker added our head when it recursed in.
        if head_key in visited:
            return self._finalize_resolve(
                db, relation, req,
                VERDICT_CONFLICT,
                f"cycle detected at {head_key}",
                chain, [], record=False, policy=citation, correlation=rctx.correlation, source=rctx.decision_source,
            )
        visited.add(head_key)
        try:
            outer_verdict, blocker_reason, chain, blocker = self._walk_prerequisites(
                db, relation.id, head_key, req, visited,
                require_active=require_active, rctx=rctx,
            )
        finally:
            visited.discard(head_key)
        if outer_verdict is not None:
            # A blocked outer still materialises its own refs — the
            # provenance audit trail wants to show *what the AR was
            # pointing at* even when the chain short-circuited.
            resolved_refs = self._materialise_refs(db, relation, req, rctx)
            out = self._finalize_resolve(
                db, relation, req, outer_verdict, blocker_reason,
                chain, resolved_refs, record, scope_check=scope_results, policy=citation,
                correlation=rctx.correlation, source=rctx.decision_source,
            )
            if blocker is not None:
                # Attributed to the prerequisite that blocked: the caller supplies the same request
                # fields, and the parent says which upstream AR needs them, and why.
                out["blocked_by"] = {k: blocker[k] for k in ("slug", "verdict", "reason", "reads_facts")}
                if blocker["missing_fields"]:
                    out["missing_fields"] = blocker["missing_fields"]
                if blocker["reason_code"]:
                    out["reason_code"] = blocker["reason_code"]
                if blocker["fact_gaps"]:
                    out["fact_gaps"] = blocker["fact_gaps"]
            if outer_verdict == VERDICT_NO_AUTHORITY and not (blocker and blocker["reason_code"]):
                out["resolver_failure"] = True
            return out

        resolved_refs = self._materialise_refs(db, relation, req, rctx)
        mcp_failure = next(
            (r for r in resolved_refs if r["ref_type"] == "mcp_tool" and r.get("error")), None,
        )
        if mcp_failure is not None:
            reason = (
                "resolver_timeout" if mcp_failure.get("error_kind") == "timeout"
                else f"MCP ref {mcp_failure['field_path']} failed: {mcp_failure['error']}"
            )
            out = self._finalize_resolve(
                db, relation, req, VERDICT_NO_AUTHORITY, reason, chain, resolved_refs, record,
                scope_check=scope_results,
                policy=citation, correlation=rctx.correlation, source=rctx.decision_source,
            )
            out["resolver_failure"] = True
            return out
        facts_read = self._facts_for(db, relation, req, rctx=rctx)
        facts = facts_read.values if facts_read is not None else None
        verdict, reason, own_pending, decision_code, missing_fields = self._decide(
            relation, req, resolved_refs, policy_label, policy_ref, facts=facts)
        # The policy-basis gate (A1) may make an approval conditional, or refuse it.
        verdict, reason, own_pending, basis, basis_code = self._basis_gate(db, relation, verdict, reason, own_pending, rctx)
        # A stale DNA-Coefficient asks for a re-measurement before an approval (A5).
        freshness = self.dna_freshness(db, relation, rctx)
        if freshness["stale"] and verdict in (VERDICT_APPROVED, VERDICT_CONDITIONAL):
            own_pending = own_pending + [{
                "duty": DUTY_REMEASURE_DNA, "message": freshness["message"],
                "max_age_days": freshness["max_age_days"], "measured_at": freshness["measured_at"],
            }]
        # A conditional prerequisite's duties are this decision's duties too.
        pending = [d for e in chain for d in (e.get("pending_duties") or [])] + own_pending
        if verdict == VERDICT_APPROVED and pending:
            verdict = VERDICT_CONDITIONAL
        if verdict == VERDICT_CONDITIONAL:
            # The reason lists every pending duty: this AR's own, its basis and freshness duties, and
            # the ones inherited from prerequisites (not only the duties the rule itself raised).
            reason = "permitted once duties are fulfilled: " + ", ".join(
                d.get("message") or d["duty"] for d in pending)
        if verdict == VERDICT_NO_AUTHORITY and basis.get("outcome") == "refused":
            pending = []
        out = self._finalize_resolve(
            db, relation, req, verdict, reason, chain, resolved_refs, record,
            scope_check=scope_results, pending_duties=pending, own_pending_duties=own_pending,
            policy=citation, facts=facts_read, missing_fields=missing_fields, basis=basis,
            dna_freshness=freshness, correlation=rctx.correlation, source=rctx.decision_source,
        )
        out["basis"] = basis
        out["dna_freshness"] = freshness
        if missing_fields:
            out["missing_fields"] = missing_fields
        if basis_code:
            out["reason_code"] = basis_code
        elif decision_code:
            out["reason_code"] = decision_code
        if verdict == VERDICT_NO_AUTHORITY and reason == NO_ENABLED_CHECKS_MESSAGE:
            out["reason_code"] = REASON_NO_ENABLED_CHECKS
        return out

    def _walk_prerequisites(
        self,
        db: Session,
        owner_id: str,
        head_slug: str,
        req: Dict[str, Any],
        visited: set,
        *,
        require_active: bool,
        rctx: _ResolveCtx,
    ) -> Tuple[Optional[str], Optional[str], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Depth-first walk over the AR's declared prerequisite edges.

        Each edge is recursed through :meth:`_resolve_internal` with
        ``record=False`` — inner decisions never count on the upstream AR's
        usage metrics — and inherits the outer call's ``require_active``:
        production walks demand each upstream AR be active, while the
        detail-view **Test** dry-run previews the chain against draft rows.
        The ``visited`` set carries family slugs currently on the stack so a
        cycle that the write-time check somehow missed is still caught here.
        Returns ``(blocked_verdict, blocker_reason, chain)``: ``blocked_verdict``
        is ``None`` when every required edge approved, ``conflict`` when the
        blocking edge hit a cycle, ``no_authority`` when it hit an MCP resolver
        failure, else ``denied``. ``chain`` is the full walk
        order (always populated for the caller to persist). The fourth element is the blocking
        prerequisite's own outcome (its missing fields, reason code and fact gaps), or None.
        """
        chain: List[Dict[str, Any]] = []
        # The version being resolved owns the edges: another version's edges never apply.
        edges = authority_prerequisite_repo.list_for_relation(db, relation_id=owner_id)
        for e in edges:
            pre_slug = e.prerequisite_family_slug
            inner = self._resolve_internal(
                db, pre_slug, req,
                visited=visited, record=False, require_active=require_active,
                rctx=rctx,
            )
            hop = {
                "slug": pre_slug,
                "version": inner.get("relation_version"),
                "verdict": inner["verdict"],
                "reason": inner.get("reason"),
                "required": e.required,
                # Its reason may rest on a person's facts (its own read, or a hop below it).
                "reads_facts": bool(inner.get("reads_facts") or any(
                    h.get("reads_facts") for h in inner.get("prerequisite_chain") or [])),
            }
            if inner.get("missing_fields"):
                hop["missing_fields"] = list(inner["missing_fields"])
            if inner.get("reason_code"):
                hop["reason_code"] = inner["reason_code"]
            # Only the prerequisite's own duties: its chain entries below carry theirs.
            own_duties = inner.get("own_pending_duties") or []
            if own_duties and e.required:
                hop["pending_duties"] = own_duties
            chain.append(hop)
            # Carry the inner's own chain forward so provenance records the full walk.
            inner_chain = inner.get("prerequisite_chain") or []
            if inner_chain:
                chain.extend(inner_chain)
            if e.required and inner["verdict"] not in (VERDICT_APPROVED, VERDICT_CONDITIONAL):
                reason = (
                    f"blocked by prerequisite ar:{pre_slug} — "
                    f"{inner.get('reason') or inner['verdict']}"
                )
                # A resolver (MCP) failure upstream is "can't decide", not a denial; neither is an
                # indeterminate prerequisite (a missing input), nor a basis refusal (the upstream's
                # policy basis does not hold): the parent is not approved, and is not denied either.
                basis_refused = (inner["verdict"] == VERDICT_NO_AUTHORITY
                                 and str(inner.get("reason_code") or "").startswith(REASON_BASIS_PREFIX))
                if inner["verdict"] == VERDICT_CONFLICT:
                    blocked = VERDICT_CONFLICT
                elif inner["verdict"] == VERDICT_INDETERMINATE:
                    blocked = VERDICT_INDETERMINATE
                elif inner.get("resolver_failure") or basis_refused:
                    blocked = VERDICT_NO_AUTHORITY
                else:
                    blocked = VERDICT_DENIED
                blocker = {
                    "slug": pre_slug,
                    "verdict": inner["verdict"],
                    "reason": inner.get("reason"),
                    "missing_fields": list(inner.get("missing_fields") or []),
                    "reason_code": inner.get("reason_code"),
                    "fact_gaps": list(inner.get("fact_gaps") or []),
                    "reads_facts": hop["reads_facts"],
                }
                return blocked, reason, chain, blocker
        return None, None, chain, None

    @staticmethod
    def _bump_usage_counters(db: Session, relation: AuthorityRelationDb, verdict: str) -> None:
        """Increment the usage counters in one SQL UPDATE.

        Read-modify-write on the ORM object loses increments when two resolves
        overlap; ``col = col + 1`` is applied by the database itself (S14).
        """
        values = {AuthorityRelationDb.usage_count: AuthorityRelationDb.usage_count + 1}
        if verdict == VERDICT_APPROVED:
            values[AuthorityRelationDb.approved_count] = AuthorityRelationDb.approved_count + 1
        elif verdict == VERDICT_DENIED:
            values[AuthorityRelationDb.denied_count] = AuthorityRelationDb.denied_count + 1
        db.query(AuthorityRelationDb).filter(AuthorityRelationDb.id == relation.id).update(
            values, synchronize_session=False,
        )
        db.expire(relation, ["usage_count", "approved_count", "denied_count"])

    def _finalize_resolve(
        self,
        db: Session,
        relation: AuthorityRelationDb,
        req: Dict[str, Any],
        verdict: str,
        reason: str,
        chain: List[Dict[str, Any]],
        resolved_refs: List[Dict[str, Any]],
        record: bool,
        *,
        scope_check: Optional[List[Dict[str, Any]]] = None,
        pending_duties: Optional[List[Dict[str, Any]]] = None,
        own_pending_duties: Optional[List[Dict[str, Any]]] = None,
        policy: Any = _UNSET,
        facts: Optional[FactsRead] = None,
        missing_fields: Optional[List[str]] = None,
        basis: Optional[Dict[str, Any]] = None,
        dna_freshness: Optional[Dict[str, Any]] = None,
        source: str = DECISION_SOURCE_REST,
        correlation: Optional[Dict[str, Optional[str]]] = None,
    ) -> Dict[str, Any]:
        pending_duties = pending_duties or []
        # The cited reference and its clause labels: what the decision was grounded in,
        # as it stood at decision time.
        if policy is _UNSET:
            policy = self._policy_citation(db, relation)
        provenance: Optional[Dict[str, Any]] = None
        if chain or resolved_refs or scope_check or pending_duties or policy or facts is not None or missing_fields or basis is not None or dna_freshness is not None:
            provenance = {}
            if policy:
                provenance["policy"] = policy
            if chain:
                provenance["chain"] = chain
            if resolved_refs:
                provenance["resolved_refs"] = resolved_refs
            if scope_check:
                provenance["scope_check"] = scope_check
            if pending_duties:
                provenance["pending_duties"] = pending_duties
            if missing_fields:
                # The request fields the verdict was indeterminate for (the caller supplies them).
                provenance["missing_fields"] = list(missing_fields)
            if basis is not None:
                # The policy-basis check at decision time: the mode, the problems, what the gate did.
                provenance["basis"] = basis
            if dna_freshness is not None:
                # The measurement's age against its maximum, at decision time (A5).
                provenance["dna_freshness"] = dna_freshness
            # The definition's structural breakdown at decision time (A7). Display only.
            provenance["structural"] = self.structural_breakdown(relation)
            if facts is not None:
                # The facts the verdict read, as they stood at the resolve (ADM section 4.2).
                # Only the names, the gaps and a digest of the values: the values are a person's
                # entitlements and roles, and provenance is readable by Read-only users (#1659 review).
                # The digest lets an auditor check a reproduced read against the stored one.
                values_digest = hashlib.sha256(
                    json.dumps(facts.values, sort_keys=True, default=str).encode("utf-8"),
                ).hexdigest()
                provenance["facts"] = {
                    "at": self._now().isoformat(), "keys": sorted(facts.values), "gaps": facts.gaps,
                    "values_digest": values_digest,
                }
        # The id is made whether or not the row is written: a prerequisite's node keeps it either way.
        decision_id = str(uuid.uuid4())
        if record:
            authority_decision_repo.create(db, obj_in={
                "id": decision_id,
                "relation_id": relation.id,
                "relation_version": relation.version,
                "source": source,
                "actor_identity": req.get("actor_identity"),
                "action": req.get("action"),
                "object_id": req.get("object_id"),
                "request_params": req,
                "verdict": verdict,
                "reason": reason,
                "provenance": provenance,
                **{name: (correlation or {}).get(name) for name in (*CORRELATION_FIELDS, CORRELATION_REQUESTER)},
            })
            self._bump_usage_counters(db, relation, verdict)

        return {
            "verdict": verdict,
            "reason": reason,
            "relation_id": relation.id,
            "relation_slug": relation.slug,
            "relation_version": relation.version,
            "dna_magnitude": relation.dna_magnitude,
            "dna_direction": relation.dna_direction,
            "prerequisite_chain": chain,
            "resolved_refs": resolved_refs,
            "scope_check": scope_check or [],
            "pending_duties": pending_duties,
            "policy": policy or None,
            # Why a fact-based check couldn't read its facts (codes only, no personal data).
            "fact_gaps": list(facts.gaps) if facts is not None else [],
            # Whether the verdict rests on a person's facts (what withhold_fact_gaps hides).
            "reads_facts": read_person_facts(facts),
            # Internal (popped by ``resolve``): this AR's own duties, without the
            # ones inherited from prerequisites (the walker records those per hop).
            "own_pending_duties": own_pending_duties or [],
            # Internal (popped by ``_resolve_internal``): the decision, for its walked prerequisites.
            "_decision": {
                "id": decision_id, "relation_id": relation.id, "relation_version": relation.version,
                "verdict": verdict, "reason": reason, "provenance": provenance,
            },
        }

    # ------------------------------------------------------- concept lookup

    def _concept_hops(
        self, concept_iri: str, semantic_models_manager: Optional[Any],
    ) -> Dict[str, int]:
        """``{iri: hops}`` — the concept itself (0) plus its broader/related
        concepts one hop out (1), when a semantic graph is available."""
        hops = {concept_iri: 0}
        if semantic_models_manager is None:
            return hops
        try:
            concept = semantic_models_manager.get_concept_details(concept_iri)
        except Exception as e:  # pragma: no cover - RDF read is best-effort
            logger.warning(f"Concept expansion failed for {concept_iri}: {e}")
            return hops
        if concept is not None:
            for iri in list(getattr(concept, "parent_concepts", []) or []) + \
                    list(getattr(concept, "related_concepts", []) or []):
                hops.setdefault(str(iri), 1)
        return hops

    def _caller_equivalents(
        self, value: Any, semantic_models_manager: Optional[Any],
    ) -> set:
        """Casefolded strings a caller-supplied context value is equivalent to:
        the value itself plus the IRI of any concept whose label matches it."""
        text = str(value).strip()
        out = {text.casefold()}
        if semantic_models_manager is None or not text or "://" in text or text.startswith("urn:"):
            return out
        lookup = getattr(semantic_models_manager, "find_concept_iris_by_label", None)
        if lookup is None:
            return out
        try:
            out.update(str(iri).casefold() for iri in lookup(text))
        except Exception as e:  # pragma: no cover - RDF read is best-effort
            logger.warning(f"Concept label lookup failed for {text!r}: {e}")
        return out

    def _ar_context_values(
        self, db: Session, relation: AuthorityRelationDb, rctx: _ResolveCtx,
    ) -> Dict[str, set]:
        """Per context key outside the AR's scope, the casefolded values the AR
        names: its scalar params plus any ``domain_context.<key>`` ref's value
        and IRI (scope keys are compared by their constraints instead). MCP refs
        contribute their last cached label (no live call here)."""
        dc = arule.normalize_domain_context(relation.domain_context)
        values: Dict[str, set] = {}
        for k, v in dc["params"].items():
            if v is not None and not isinstance(v, (dict, list)):
                values.setdefault(k, set()).add(str(v).strip().casefold())
        for row in authority_resource_ref_repo.list_for_relation(db, relation_id=relation.id):
            if not row.field_path.startswith("domain_context."):
                continue
            key = row.field_path.split(".", 1)[1]
            if "." in key:
                continue
            found: List[Optional[str]] = []
            if row.ref_type == "literal":
                found.append(row.literal_value)
            elif row.ref_type == "ontos_entity":
                lookup = self._resolve_ontos_entity(
                    db, entity_type=row.entity_type or "", entity_id=row.entity_id or "",
                    semantic_models_manager=rctx.semantic_models_manager,
                )
                found += [lookup.get("value"), lookup.get("iri")]
            else:
                found.append(row.cached_label)
            for f in found:
                if f:
                    values.setdefault(key, set()).add(str(f).strip().casefold())
        return values

    def find_authority_for_concept(
        self,
        db: Session,
        concept_iri: str,
        context: Optional[Dict[str, Any]] = None,
        domains: Optional[List[str]] = None,
        request: Optional[Dict[str, Any]] = None,
        *,
        semantic_models_manager: Optional[Any] = None,
        obo_ws_factory: Optional[Callable[[], Any]] = None,
        app_ws_factory: Optional[Callable[[], Any]] = None,
        mcp_client_factory: Optional[Callable[..., Any]] = None,
        caller_is_admin: bool = True,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        """Which active AR governs ``concept_iri`` in this context?

        ``dry_run=False`` skips the prerequisite dry run: every candidate counts as viable and
        the response says ``prerequisites_checked: false``. For a caller with no identity to
        resolve as (a keyless MCP API key), whose dry run could only be refused. A single
        survivor then isn't ``resolved``: ``reason`` is ``prerequisites_unchecked``, since a
        prerequisite might still deny it.

        ``caller_is_admin``: a chain that resolves as the app SP is a candidate only for an
        Admin; for anyone else it's left out, as its MCP references would run as the app (#859 review).

        Candidates are active ARs whose version family is semantically linked
        (``entity_semantic_links``, entity_type ``authority_relation``, entity_id
        = ``version_family_id``) to the concept or to a concept one broader/
        related hop away. Survivors are pruned in order: drop ARs whose
        ``domain_context`` contradicts the caller's context; keep ARs in a
        requested domain (if any match); keep the nearest hop; keep the highest
        context overlap; prefer ARs whose required prerequisites pass a dry run;
        then highest maturity, then lowest DNA divergence. ``resolved`` is set
        only when exactly one prerequisite-viable AR survives — otherwise the
        agent gets the ranked candidates and ``reason`` (``ambiguous`` /
        ``prerequisites_unmet`` / ``no_authority``, or ``prerequisites_unchecked`` without a dry run).
        """
        from src.repositories.semantic_links_repository import entity_semantic_links_repo

        context = {k: v for k, v in (context or {}).items() if v not in (None, "")}
        wanted_domains = {str(d).strip().casefold() for d in (domains or []) if str(d).strip()}
        rctx = _ResolveCtx(
            semantic_models_manager=semantic_models_manager,
            obo_ws_factory=obo_ws_factory,
            app_ws_factory=app_ws_factory,
            mcp_client_factory=mcp_client_factory or McpHttpClient,
            deadline=Deadline(RESOLVE_BUDGET_S),
        )

        hops_by_iri = self._concept_hops(concept_iri, semantic_models_manager)
        family_hops: Dict[str, Tuple[int, str]] = {}
        for iri, hop in hops_by_iri.items():
            for link in entity_semantic_links_repo.list_for_iri(db, iri=iri):
                if link.entity_type != ENTITY_TYPE:
                    continue
                prev = family_hops.get(link.entity_id)
                if prev is None or hop < prev[0]:
                    family_hops[link.entity_id] = (hop, iri)

        caller_equiv = {k: self._caller_equivalents(v, semantic_models_manager) for k, v in context.items()}
        # The prerequisite dry run sees the caller's context, as a resolve would.
        req = {**context, **(request or {})}
        candidates: List[Dict[str, Any]] = []
        for family_id, (hop, via_iri) in family_hops.items():
            anchor = authority_relation_repo.get(db, family_id)
            relation = self._family_active_version(db, anchor) if anchor else None
            if relation is None:
                continue
            if not caller_is_admin and self._app_sp_in_prerequisite_walk(db, relation) is not None:
                continue
            slug = self._family_slug_of(db, relation)

            ar_values = self._ar_context_values(db, relation, rctx)
            scope = arule.normalize_domain_context(relation.domain_context)["scope"]
            matches, conflicts = [], []
            for key, equiv in caller_equiv.items():
                constraints = [c for c in scope if arule.scope_key(c["leftOperand"]) == key]
                if constraints:
                    # Every operator, as the scope gate checks it at resolve time.
                    ok = all(arule.compare_value(context[key], c["operator"], c["rightOperand"],
                                                 lambda _v, e=equiv: e) for c in constraints)
                    (matches if ok else conflicts).append(key)
                    continue
                accepted = ar_values.get(key)
                if not accepted:
                    continue
                (matches if accepted & equiv else conflicts).append(key)

            assigned = entity_domain_repo.get_domains_for_entity(
                db, entity_type=ENTITY_TYPE, entity_id=relation.id,
            )
            domain_overlap = [
                getattr(d, "domain_name", None) for d in assigned
                if {str(getattr(d, "domain_id", "")).casefold(),
                    str(getattr(d, "domain_name", "")).casefold()} & wanted_domains
            ]

            unmet: List[str] = []
            head_key = slug or relation.id
            if dry_run:
                # Each candidate's walk gets its own fact budget (the reads it repeats are cached).
                rctx.facts_deadline = Deadline(RESOLVE_FACTS_BUDGET_S)
                _, _, chain, _ = self._walk_prerequisites(
                    db, relation.id, head_key, req, {head_key}, require_active=True, rctx=rctx,
                )
                # A conditional prerequisite passes (its duties carry over), as in resolve.
                unmet = [e["slug"] for e in chain
                         if e["required"] and e["verdict"] not in (VERDICT_APPROVED, VERDICT_CONDITIONAL)]

            candidates.append({
                "family_slug": slug,
                "relation_id": relation.id,
                "name": relation.name,
                "version": relation.version,
                "matched_via": via_iri,
                "hops": hop,
                "match_score": round(len(matches) / len(context), 4) if context else 0.0,
                "context_matches": matches,
                "context_conflicts": conflicts,
                "domain_overlap": domain_overlap,
                "unmet_prerequisites": unmet,
                "maturity_level_order": relation.maturity_level_order,
                "dna_magnitude": relation.dna_magnitude,
            })

        def _rank(c: Dict[str, Any]) -> Tuple:
            return (
                bool(c["context_conflicts"]),
                bool(c["unmet_prerequisites"]),
                not c["domain_overlap"],
                c["hops"],
                -c["match_score"],
                -(c["maturity_level_order"] if c["maturity_level_order"] is not None else -1),
                c["dna_magnitude"] if c["dna_magnitude"] is not None else float("inf"),
                c["family_slug"] or c["relation_id"],
            )
        candidates.sort(key=_rank)

        def _keep_best(rows: List[Dict[str, Any]], key: Callable[[Dict[str, Any]], Any]) -> List[Dict[str, Any]]:
            if not rows:
                return rows
            best = min(key(r) for r in rows)
            return [r for r in rows if key(r) == best]

        pool = [c for c in candidates if not c["context_conflicts"]]
        if wanted_domains and any(c["domain_overlap"] for c in pool):
            pool = [c for c in pool if c["domain_overlap"]]
        # Unmet prerequisites demote: a viable AR beats a nearer blocked one.
        viable = [c for c in pool if not c["unmet_prerequisites"]]
        pool = viable or pool
        pool = _keep_best(pool, lambda c: c["hops"])
        pool = _keep_best(pool, lambda c: -c["match_score"])
        pool = _keep_best(pool, lambda c: -(c["maturity_level_order"] if c["maturity_level_order"] is not None else -1))
        pool = _keep_best(pool, lambda c: c["dna_magnitude"] if c["dna_magnitude"] is not None else float("inf"))

        checked = {"prerequisites_checked": dry_run}
        if not pool:
            return {"candidates": candidates, "resolved": None, "reason": "no_authority", **checked}
        if not viable:
            return {"candidates": candidates, "resolved": None, "reason": "prerequisites_unmet", **checked}
        if len(pool) > 1:
            return {"candidates": candidates, "resolved": None, "reason": "ambiguous", **checked}
        if not dry_run:
            # One survivor, but its prerequisites weren't checked: not a match to act on.
            return {"candidates": candidates, "resolved": None, "reason": "prerequisites_unchecked", **checked}
        winner = pool[0]
        return {
            "candidates": candidates,
            "resolved": winner["family_slug"] or winner["relation_id"],
            "reason": "unique match",
            **checked,
        }

    # --------------------------------------------------------- read assembly

    def _editable(self, db: Session, relation: AuthorityRelationDb, include_state: bool,
                  prefetch: Optional["_ListPrefetch"]) -> Optional[bool]:
        """``is_editable``: from the list's prefetch when it has the row (the list keeps it, #1294)."""
        if prefetch is not None and relation.id in prefetch.editable:
            return prefetch.editable[relation.id]
        return self.is_editable(db, relation) if include_state else None

    def _read_tags(self, db: Session, entity_id: str,
                   prefetch: Optional["_ListPrefetch"] = None) -> List[Dict[str, Any]]:
        """An AR's tags for its read (best-effort: a failed read is logged, never raised)."""
        if prefetch is not None and entity_id in prefetch.tags:
            return prefetch.tags[entity_id]
        tags: List[Dict[str, Any]] = []
        try:
            from src.controller.tags_manager import TagsManager
            for t in TagsManager().list_assigned_tags(db, entity_id=entity_id, entity_type=ENTITY_TYPE):
                tags.append({
                    "fully_qualified_name": getattr(t, "fully_qualified_name", None),
                    "assigned_value": getattr(t, "assigned_value", None),
                })
        except Exception as e:  # pragma: no cover - tag read is best-effort
            logger.warning(f"Could not read tags for AR {entity_id}: {e}")
        return tags

    def _named(self, db: Session, prefetch: Optional["_ListPrefetch"], table: str, model,
               entity_id: Optional[str]) -> Optional[str]:
        if prefetch is not None and entity_id and entity_id in getattr(prefetch, table):
            return getattr(prefetch, table)[entity_id]
        return self._name_of(db, model, entity_id)

    @staticmethod
    def _names_bulk(db: Session, model, ids) -> Dict[str, Optional[str]]:
        ids = [i for i in ids if i]
        if not ids:
            return {}
        return {row[0]: row[1] for row in db.query(model.id, model.name).filter(model.id.in_(ids)).all()}

    def _tags_bulk(self, db: Session, ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        """The tags of several ARs in one query; best-effort like ``_read_tags``."""
        try:
            from src.controller.tags_manager import TagsManager
            by_entity = TagsManager().list_assigned_tags_for_entities(
                db, entity_ids=list(ids), entity_type=ENTITY_TYPE)
        except Exception as e:  # pragma: no cover - tag read is best-effort
            logger.warning(f"Could not read tags for {len(ids)} ARs: {e}")
            return {}
        return {
            i: [{"fully_qualified_name": getattr(t, "fully_qualified_name", None),
                 "assigned_value": getattr(t, "assigned_value", None)} for t in by_entity.get(i, [])]
            for i in ids
        }

    def prefetch_relations(self, db: Session, relations: List[AuthorityRelationDb]) -> "_ListPrefetch":
        """Load what ``to_read_dict`` reads per row, once for the whole list (#1294).

        Every listed row gets an entry, so ``to_read_dict(..., prefetch=...)`` doesn't query
        for it. The query count doesn't grow with the rows. Upstream prerequisites are
        resolved once per distinct reference, so it grows with those, not with the rows.
        """
        pf = _ListPrefetch()
        ids = [r.id for r in relations]
        if not ids:
            return pf

        def grouped(rows, attr: str = "relation_id") -> Dict[str, list]:
            table: Dict[str, list] = {i: [] for i in ids}
            for row in rows:
                table.setdefault(getattr(row, attr), []).append(row)
            return table

        pf.affs = grouped(authority_affirmation_repo.list_for_relations(db, relation_ids=ids))
        pf.criteria = grouped(authority_criterion_repo.list_for_relations(db, relation_ids=ids))
        pf.prerequisites = grouped(authority_prerequisite_repo.list_for_relations(db, relation_ids=ids))
        pf.refs = grouped(authority_resource_ref_repo.list_for_relations(db, relation_ids=ids))
        pf.prereq_targets = {
            ref: self.resolve_relation_ref(db, ref)
            for ref in {e.prerequisite_family_slug for rows in pf.prerequisites.values() for e in rows}
        }
        domains = entity_domain_repo.get_domains_for_entities(db, entity_type=ENTITY_TYPE, entity_ids=ids)
        pf.domains = {i: domains.get(i, []) for i in ids}
        pf.tags = self._tags_bulk(db, ids)
        families = {(r.version_family_id or r.id) for r in relations if not r.slug}
        if families:
            found = authority_relation_repo.family_slugs(db, family_ids=list(families))
            pf.family_slugs = {fam: found.get(fam) for fam in families}
        pf.teams = self._names_bulk(db, TeamDb, {r.owner_team_id for r in relations if r.owner_team_id})
        pf.projects = self._names_bulk(
            db, ProjectDb, {r.project_id for r in relations if getattr(r, "project_id", None)})
        measured = [r.id for r in relations if r.dna_magnitude is not None]
        latest: Dict[str, Any] = {}
        if measured:
            for run in authority_dna_run_repo.list_for_relations(db, relation_ids=measured):
                if run.status == "succeeded":
                    latest.setdefault(run.relation_id, run)
        pf.runs = {rid: latest.get(rid) for rid in measured}
        # ``is_editable`` for the list: a draft never activated, and the family's latest version.
        drafts = [r for r in relations if r.status == STATUS_DRAFT and getattr(r, "activated_at", None) is None]
        pf.editable = {r.id: False for r in relations}
        if drafts:
            newest: Dict[str, AuthorityRelationDb] = {}
            for v in authority_relation_repo.list_versions_for_families(
                    db, family_ids=list({(r.version_family_id or r.id) for r in drafts})):
                best = newest.get(v.version_family_id)
                if best is None or self._version_tuple(v.version) > self._version_tuple(best.version):
                    newest[v.version_family_id] = v
            for r in drafts:
                best = newest.get(r.version_family_id or r.id)
                pf.editable[r.id] = best is None or best.id == r.id
        pf.shared_schema = self._adm.shared_schema(db)
        cited = {r.authority_policy_id for r in relations if getattr(r, "authority_policy_id", None)}
        pf.policies = {p.id: p for p in authority_policy_repo.list_by_ids(db, ids=list(cited))} if cited else {}
        return pf

    def to_read_dict(self, db: Session, relation: AuthorityRelationDb, include_state: bool = True,
                     prefetch: Optional["_ListPrefetch"] = None) -> Dict[str, Any]:
        """The AR as the API returns it. ``include_state=False`` (the list view) skips the
        per-row lookups for ``editable`` (a family scan), ``dna_current`` (the runs) and the
        basis problems. ``prefetch`` (see ``prefetch_relations``) answers a list's rows from
        one load per table instead of one per row (#1294).
        """
        affs = self._rows(prefetch, "affs", relation.id,
                          lambda: authority_affirmation_repo.list_for_relation(db, relation_id=relation.id))
        # Load criteria via the repo (not relation.criteria) so a create/update
        # response reflects rows just written in the same transaction.
        criteria = self._rows(prefetch, "criteria", relation.id,
                              lambda: authority_criterion_repo.list_for_relation(db, relation_id=relation.id))
        domains = self._rows(prefetch, "domains", relation.id,
                             lambda: entity_domain_repo.get_domains_for_entity(
                                 db, entity_type=ENTITY_TYPE, entity_id=relation.id))
        current_hash = self.definition_hash(db, relation, prefetch=prefetch)
        fully_affirmed, functions = self.approval_state(
            db, relation.id, current_hash=current_hash, prefetch=prefetch, relation=relation)
        dna_current = self._dna_is_current(db, relation, current_hash, prefetch=prefetch) if include_state else None
        # The slug is the family-level agent @id but physically lives on one
        # version row (new versions have none). Surface the family's slug on
        # every version so it stays visible as the stable identifier.
        family_slug = relation.slug
        if not family_slug:
            fam_id = getattr(relation, "version_family_id", None) or relation.id
            if prefetch is not None and fam_id in prefetch.family_slugs:
                family_slug = prefetch.family_slugs[fam_id]
            else:
                for v in authority_relation_repo.get_family_versions(db, family_id=fam_id):
                    if v.slug:
                        family_slug = v.slug
                        break
        # Polymorphic tags (best-effort — never break the read).
        tags = self._read_tags(db, relation.id, prefetch)
        return {
            "id": relation.id,
            "slug": relation.slug,
            "family_slug": family_slug,
            "name": relation.name,
            "description": relation.description,
            "status": relation.status,
            # Maturity now comes from the shared compliance-gated Maturity Level
            # feature (cached order + timestamp; full report via the maturity API).
            "maturity_level_order": relation.maturity_level_order,
            "maturity_evaluated_at": relation.maturity_evaluated_at,
            "version": relation.version,
            "version_family_id": relation.version_family_id,
            "parent_relation_id": getattr(relation, "parent_relation_id", None),
            "base_name": getattr(relation, "base_name", None),
            "change_summary": getattr(relation, "change_summary", None),
            "draft_owner_id": getattr(relation, "draft_owner_id", None),
            "owner_team_id": getattr(relation, "owner_team_id", None),
            "owner_team_name": self._named(db, prefetch, "teams", TeamDb, getattr(relation, "owner_team_id", None)),
            "project_id": getattr(relation, "project_id", None),
            "project_name": self._named(db, prefetch, "projects", ProjectDb, getattr(relation, "project_id", None)),
            # Transient family size set by list_relations; absent on single reads.
            "version_count": getattr(relation, "_version_count", None),
            "actor_role": relation.actor_role,
            "actor_identity": relation.actor_identity,
            "actor_since": relation.actor_since,
            "action": relation.action,
            "object_type": relation.object_type,
            "object_id": relation.object_id,
            "object_resolves_to": relation.object_resolves_to,
            "domain_context": arule.normalize_domain_context(relation.domain_context),
            "rule": getattr(relation, "rule", None),
            "justification_chain": relation.justification_chain,
            "authority_policy_id": getattr(relation, "authority_policy_id", None),
            "policy_clause_refs": getattr(relation, "policy_clause_refs", None) or [],
            "policy": self._policy_citation(db, relation, prefetch=prefetch),
            "decision_logic": relation.decision_logic,
            "evidence_slice": relation.evidence_slice,
            "adm_schema_override": relation.adm_schema_override,
            "adm_schema": self.effective_schema(
                db, relation, shared_schema=prefetch.shared_schema if prefetch is not None else _UNSET),
            "authority_basis_enforcement": getattr(relation, "authority_basis_enforcement", None),
            "basis_exception": getattr(relation, "basis_exception", None),
            "basis_problems": self.basis_problems(db, relation) if include_state else None,
            "dna_max_age_days": getattr(relation, "dna_max_age_days", None),
            "dna_stale": bool(getattr(relation, "dna_stale", False)),
            "dna_magnitude": relation.dna_magnitude,
            "dna_position": relation.dna_position,
            "dna_direction": relation.dna_direction,
            "dna_dimensions": relation.dna_dimensions,
            "dna_measured_at": relation.dna_measured_at,
            "dna_max_threshold": relation.dna_max_threshold,
            "schedule_cron": relation.schedule_cron,
            "resolver_auth": getattr(relation, "resolver_auth", None) or RESOLVER_AUTH_OBO,
            "fully_affirmed": fully_affirmed,
            # Level 4 also needs an affirmer of each function (see maturity_level).
            "affirmation_functions": functions,
            "missing_affirmation_functions": [f for f in authority_dna.AFFIRMATION_FUNCTIONS if f not in functions],
            "definition_hash": current_hash,
            "definition_edited_by": getattr(relation, "definition_edited_by", None),
            "activated_at": getattr(relation, "activated_at", None),
            "editable": self._editable(db, relation, include_state, prefetch),
            "dna_current": dna_current,
            "enabled_check_count": sum(1 for c in criteria if c.enabled),
            "usage_count": relation.usage_count,
            "approved_count": relation.approved_count,
            "denied_count": relation.denied_count,
            "domains": [d.dict() if hasattr(d, "dict") else d for d in domains],
            "affirmations": [
                {
                    "id": a.id, "role": a.role, "principal": a.principal,
                    "business_role_id": getattr(a, "business_role_id", None),
                    "role_category": getattr(a, "role_category", None),
                    "principal_type": a.principal_type, "required": a.required,
                    "affirmed": a.affirmed, "affirmed_by": a.affirmed_by,
                    "affirmed_at": a.affirmed_at, "sort_order": a.sort_order,
                    "is_approver": getattr(a, "is_approver", True),
                    "is_reviewer": getattr(a, "is_reviewer", False),
                    "review_status": getattr(a, "review_status", "na"),
                    "review_request_id": getattr(a, "review_request_id", None),
                    "definition_hash": a.definition_hash,
                    "stale": bool(a.affirmed and a.definition_hash != current_hash),
                }
                for a in affs
            ],
            "criteria": [
                {
                    "id": c.id,
                    "name": c.name,
                    "rule": c.rule,
                    "failure_message": c.failure_message,
                    "direction": c.direction,
                    "weight": c.weight,
                    "dimension": getattr(c, "dimension", "people"),
                    "order": c.display_order,
                    "enabled": c.enabled,
                    "copied_from": c.copied_from,
                    "policy_clause_ref": getattr(c, "policy_clause_ref", None),
                }
                for c in criteria
            ],
            "prerequisites": self.list_prerequisites(db, relation, prefetch=prefetch),
            "resource_refs": self.list_resource_refs(db, relation, prefetch=prefetch),
            "tags": tags,
            "created_at": relation.created_at,
            "updated_at": relation.updated_at,
            "created_by": relation.created_by,
        }
