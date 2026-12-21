"""Pydantic request/response models for the Authority Resolution API.

Response assembly is done in the manager (``to_read_dict``) so we don't depend on
ORM-mode across Pydantic versions; these models are primarily for request
validation and typed response shapes.
"""
import re
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from src.common.api_errors import CodedValueError
from src.common.authority_rule import checked_weight

from src.models.tags import AssignedTagCreate


class EvidenceSlice(BaseModel):
    """The slice of the shared ADM schema's observations an AR reads (ARF 1.2.0, #1294 slice 4).

    ``action_codes`` are the ADM ``action_code`` values in scope; ``object_refs`` narrows
    them to specific ``object_ref`` values (empty = every object of those actions).
    ``domain_scope`` applies the AR's domain-context scope to each observed row. The window
    is ``window_days`` back from the run; ``sample_size`` caps the deterministic sample.
    There is no table reference: the schema is the app setting, or the AR's own override.
    """
    action_codes: List[str] = Field(..., min_length=1, max_length=20)
    object_refs: List[str] = Field(default_factory=list, max_length=200)
    domain_scope: bool = True
    window_days: int = Field(90, ge=1, le=3650)
    sample_size: int = Field(500, ge=1, le=5000)


class AffirmationInput(BaseModel):
    role: str                                   # Business Role name (cached label)
    business_role_id: Optional[str] = None      # Settings Business Role id (organizational role)
    role_category: Optional[str] = None         # governance|technical|business|operational
    principal: str                              # email or group id
    principal_type: str = "user"                # user|group
    required: bool = True
    sort_order: int = 0
    # A participant can be an approver (affirmation gate), a reviewer
    # (interviewee in the review process), or both.
    is_approver: bool = True
    is_reviewer: bool = False


class CopiedFrom(BaseModel):
    """Where a copied check came from. Provenance only: the check keeps no live link."""
    kind: str                                   # compliance | template
    label: str = Field("", max_length=200)
    id: Optional[str] = Field(None, max_length=64)
    key: Optional[str] = Field(None, max_length=64)


class CriterionInput(BaseModel):
    """One decision check owned by the AR version (ARF 1.2.0).

    The rule is written in the AR: the DSL ``ASSERT`` rule (``rule``), or an ARF
    template (``template_key``, the server supplies rule and message). A check copied
    from Compliance arrives with its rule and ``copied_from``. ``weight`` is a finite
    number of 0 or more; ``order`` defaults to the check's position.
    """
    id: Optional[str] = None                    # the stored check this one is (saved ones keep their rule)
    name: Optional[str] = None
    rule: Optional[str] = None
    failure_message: Optional[str] = None
    direction: Optional[str] = None             # actual-exceeds-documented | documented-exceeds-actual | neutral
    weight: Optional[float] = Field(None, ge=0, allow_inf_nan=False)
    dimension: Optional[str] = None             # DNAco dimension this check scores (people|policy|...)
    order: Optional[int] = None
    enabled: bool = True
    # The clause of the AR's Authority Policy this check enforces (e.g. "§7.2").
    policy_clause_ref: Optional[str] = None
    copied_from: Optional[CopiedFrom] = None
    template_key: Optional[str] = None

    @field_validator("weight", mode="before")
    @classmethod
    def _weight_is_a_number(cls, value):
        # The rule module's weight check (#1491-5): a bool is refused, not read as 1.0.
        return None if value is None else checked_weight(value, "A check")


class PrerequisiteInput(BaseModel):
    """One ``requires_prior_authority`` edge keyed by the upstream AR's family slug.

    Edges are per-family slug (never version UUIDs) so a published AR survives
    version bumps of its prerequisites; the resolver walks each slug to the
    family's active version at eval time. ``required=False`` edges are advisory
    — they appear in the response chain but do not block.
    """
    prerequisite_family_slug: str
    required: bool = True
    display_order: int = 0
    notes: Optional[str] = None


class ResourceRefInput(BaseModel):
    """A typed pointer that backs one of an AR's canonical fields.

    ``field_path`` is a JSON-pointer-ish path on the AR row (``actor_identity``,
    ``object_id``, ``domain_context.brand``). The AR's own scalar column is
    the cached literal; this row records where that value came from and lets
    the resolver re-materialise it on demand.
    """
    field_path: str
    ref_type: str                              # literal | ontos_entity | mcp_tool
    literal_value: Optional[str] = None
    entity_type: Optional[str] = None          # business_concept | data_product | data_domain | …
    entity_id: Optional[str] = None            # IRI (for concepts) or entity UUID
    mcp_service_name: Optional[str] = None
    mcp_tool_name: Optional[str] = None
    mcp_params: Optional[Dict[str, Any]] = None
    mcp_result_pointer: Optional[str] = None


class AuthorityRelationCreate(BaseModel):
    name: str
    description: Optional[str] = None
    slug: Optional[str] = None
    # ARF tuple. It describes whom and what the AR covers; resolve doesn't compare it with
    # the request. A check does that, e.g. ``ASSERT obj.actor_identity IN ['a@x.com']``.
    actor_role: Optional[str] = None
    actor_identity: Optional[str] = None
    actor_since: Optional[datetime] = None
    action: Optional[str] = None
    object_type: Optional[str] = None
    object_id: Optional[str] = None
    object_resolves_to: Optional[List[str]] = None
    # {scope: [ODRL constraints], params: {...}}; a legacy flat object is taken as params.
    domain_context: Optional[Dict[str, Any]] = None
    # ODRL-shaped rule: {permission: {constraint, duty}, prohibition} (src.common.authority_rule).
    rule: Optional[Dict[str, Any]] = None
    justification_chain: Optional[Dict[str, Any]] = None
    # The Authority Policy version this authority derives from, and the clauses it implements.
    authority_policy_id: Optional[str] = None
    policy_clause_refs: Optional[List[str]] = None
    decision_logic: Optional[Dict[str, Any]] = None
    evidence_slice: Optional[EvidenceSlice] = None
    # Admin-only: another ADM v0.4 conformant schema ("catalog.schema") for this AR.
    adm_schema_override: Optional[str] = Field(None, max_length=255)
    # Admin-only: this AR's policy-basis gate. None = the app setting (authority_basis_enforcement).
    authority_basis_enforcement: Optional[Literal["off", "conditional", "strict"]] = None
    # Admin-only: the longest a DNA-Coefficient measurement may stand before approvals need a re-measure (A5).
    dna_max_age_days: Optional[int] = Field(None, ge=1, le=3650)
    dna_max_threshold: float = Field(0.3, ge=0, le=1, allow_inf_nan=False)
    dna_scoring_config: Optional[Dict[str, Any]] = None
    schedule_cron: Optional[str] = None
    # Credentials for this AR's mcp_tool refs: ``obo`` (caller's token) or ``app_sp``.
    resolver_auth: Optional[str] = None
    # Multi-domain assignment
    domain_ids: List[str] = Field(default_factory=list)
    primary_domain_id: Optional[str] = None
    # Ownership & scoping (parity with Data Products / Contracts)
    owner_team_id: Optional[str] = None
    project_id: Optional[str] = None
    # N-functional affirmation stakeholders
    affirmations: List[AffirmationInput] = Field(default_factory=list)
    # Author-configurable decision criteria (Compliance Checks)
    criteria: List[CriterionInput] = Field(default_factory=list)
    # Declarative prerequisite chain — this AR requires each listed slug's
    # family active version to resolve ``approved`` before deciding.
    prerequisites: Optional[List[PrerequisiteInput]] = None
    # Typed pointers backing the canonical fields (``actor_identity``,
    # ``object_id``, ``domain_context.*``). Omit the field to leave the
    # authored scalar as a plain literal.
    resource_refs: Optional[List[ResourceRefInput]] = None
    # Polymorphic tags
    tags: Optional[List[AssignedTagCreate]] = None


class AuthorityRelationUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    actor_role: Optional[str] = None
    actor_identity: Optional[str] = None
    actor_since: Optional[datetime] = None
    action: Optional[str] = None
    object_type: Optional[str] = None
    object_id: Optional[str] = None
    object_resolves_to: Optional[List[str]] = None
    # Each part sent (scope / params) replaces that part; the other is kept.
    domain_context: Optional[Dict[str, Any]] = None
    rule: Optional[Dict[str, Any]] = None
    justification_chain: Optional[Dict[str, Any]] = None
    # The Authority Policy version this authority derives from, and the clauses it implements.
    authority_policy_id: Optional[str] = None
    policy_clause_refs: Optional[List[str]] = None
    decision_logic: Optional[Dict[str, Any]] = None
    evidence_slice: Optional[EvidenceSlice] = None
    adm_schema_override: Optional[str] = Field(None, max_length=255)
    authority_basis_enforcement: Optional[Literal["off", "conditional", "strict"]] = None
    dna_max_age_days: Optional[int] = Field(None, ge=1, le=3650)
    dna_max_threshold: Optional[float] = Field(None, ge=0, le=1, allow_inf_nan=False)
    dna_scoring_config: Optional[Dict[str, Any]] = None
    schedule_cron: Optional[str] = None
    resolver_auth: Optional[str] = None
    domain_ids: Optional[List[str]] = None
    primary_domain_id: Optional[str] = None
    owner_team_id: Optional[str] = None
    project_id: Optional[str] = None
    affirmations: Optional[List[AffirmationInput]] = None
    criteria: Optional[List[CriterionInput]] = None
    prerequisites: Optional[List[PrerequisiteInput]] = None
    resource_refs: Optional[List[ResourceRefInput]] = None
    tags: Optional[List[AssignedTagCreate]] = None


class NewVersionRequest(BaseModel):
    """Request to snapshot an AR into a new version (mirrors Data Products)."""
    new_version: str = Field(..., description="The new semantic version string (e.g. 1.1.0, 2.0.0)")
    change_summary: Optional[str] = None


class StatusChangeRequest(BaseModel):
    status: str                                 # active|draft|needs_review|retired


class AuthoritySettingsUpdate(BaseModel):
    """The app-wide Authority Resolution settings. A field left out is not changed."""
    authority_basis_enforcement: Optional[Literal["off", "conditional", "strict"]] = None
    authority_require_three_functions: Optional[bool] = None
    authority_dna_max_age_days: Optional[int] = Field(None, ge=1, le=3650)


class BasisExceptionInput(BaseModel):
    """Why an Admin accepts the policy-basis problems of an AR's cited reference. The reason is required."""
    notes: str = Field(..., min_length=1, max_length=2000)


class AdmSchemaUpdate(BaseModel):
    """The shared ADM schema setting: ``catalog.schema``, or null to clear it."""
    adm_schema: Optional[str] = Field(None, max_length=255)


class AffirmRequest(BaseModel):
    notes: Optional[str] = None


# Decision correlation: opaque ids an agent passes so its case, trace and the decision it follows
# can be matched to the verdict. Letters, digits and . _ : / - only; at most 128 characters.
CORRELATION_FIELDS = ("case_id", "parent_decision_id", "trace_id", "span_id")
CORRELATION_ID_MAX_LENGTH = 128
_CORRELATION_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")


class CorrelationIdError(CodedValueError):
    """A correlation id outside the rule: the message names the field and the rule, and is safe to show."""

    code = "authority_invalid"


def check_correlation_id(field: str, value: Any) -> Optional[str]:
    """The boundary check for one correlation id. ``None`` or blank means absent."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise CorrelationIdError(f"{field} must be a string", field=field)
    if value == "":
        return None
    if len(value) > CORRELATION_ID_MAX_LENGTH or not _CORRELATION_ID_PATTERN.fullmatch(value):
        raise CorrelationIdError(
            f"{field} must be at most {CORRELATION_ID_MAX_LENGTH} characters of letters, digits "
            "and . _ : / -", field=field,
        )
    return value


def correlation_from_args(args: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The four correlation ids from a tool's arguments, each checked at the boundary."""
    return {name: check_correlation_id(name, args.get(name)) for name in CORRELATION_FIELDS}


class DecisionCorrelation(BaseModel):
    """The optional correlation ids of one decision (see ``CORRELATION_FIELDS``).

    The values are not checked here: ``correlation()`` checks them, so a bad id is the coded 400
    every other refusal gives, not a Pydantic 422 (the resolve and dry-run routes both call it).
    """
    case_id: Optional[str] = None
    parent_decision_id: Optional[str] = None
    trace_id: Optional[str] = None
    span_id: Optional[str] = None

    def correlation(self) -> Dict[str, Optional[str]]:
        """The four ids, each checked at the boundary; a bad one raises ``CorrelationIdError``."""
        return {name: check_correlation_id(name, getattr(self, name)) for name in CORRELATION_FIELDS}


class ResolveRequest(DecisionCorrelation):
    """Runtime decision parameters an agent supplies to the resolution gate."""
    actor_identity: Optional[str] = None
    action: Optional[str] = None
    object_id: Optional[str] = None
    value: Optional[float] = None
    cosign_present: Optional[bool] = None
    escalated: Optional[bool] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    # Request context checked against the AR's scope and read by rules as
    # ``req.<key>`` (e.g. {"market": "DE"}). Merged with ``params``.
    context: Dict[str, Any] = Field(default_factory=dict)


class FindAuthorityForConceptRequest(BaseModel):
    """Concept-based AR lookup: which active AR governs this concept here?"""
    concept_iri: str
    # Caller's domain context, compared against each AR's domain_context
    # (literal values and domain_context.* resource refs), e.g. {"market": "DE"}.
    context: Dict[str, Any] = Field(default_factory=dict)
    # Data-domain ids or names the decision belongs to.
    domains: List[str] = Field(default_factory=list)
    # Decision params used to dry-run each candidate's prerequisite chain.
    request: Dict[str, Any] = Field(default_factory=dict)


class ResolveResponse(BaseModel):
    verdict: str                                # approved|conditional|denied|indeterminate|no_authority|conflict
    reason: str
    relation_id: Optional[str] = None
    relation_slug: Optional[str] = None
    relation_version: Optional[str] = None
    dna_magnitude: Optional[float] = None
    dna_direction: Optional[str] = None
    # The prerequisite chain walked for this decision. Each entry is
    # ``{slug, version, verdict, reason, required}`` — present even when the
    # outer verdict is approved so agents can see which gates were cleared.
    prerequisite_chain: List[Dict[str, Any]] = Field(default_factory=list)
    # Typed pointers that were materialised during this resolve, one entry per
    # ``authority_resource_refs`` row the AR declared. Each entry carries
    # ``{field_path, ref_type, value, iri?, source}`` so agents (and the
    # provenance audit trail) know whether a scalar came from a literal, an
    # Ontos entity lookup, or an MCP tool call.
    resolved_refs: List[Dict[str, Any]] = Field(default_factory=list)
    # Each scope constraint checked: ``{operand, operator, expected, actual, passed}``.
    scope_check: List[Dict[str, Any]] = Field(default_factory=list)
    # Duties still to fulfil when the verdict is ``conditional``: ``{duty, message, clause?}``.
    pending_duties: List[Dict[str, Any]] = Field(default_factory=list)
    # The cited Authority Policy: ``{authority_policy_id, policy_key, version, status,
    # clause_refs, problem}`` (``problem`` set when it is no valid root).
    policy: Optional[Dict[str, Any]] = None
    # The request fields a rule read that were absent, when the verdict is ``indeterminate``
    # (not approved, not refused): supply them and resolve again. Empty otherwise.
    missing_fields: List[str] = Field(default_factory=list)
    # Why the facts a rule read were missing (codes): no_schema, no_identity, identity_unverified,
    # no_entitlement, no_role, read_failed. Empty when every fact was read. No personal data.
    fact_gaps: List[str] = Field(default_factory=list)
