"""SQLAlchemy models for the Authority Resolution feature (ARF).

An **Authority Relation (AR)** is realised as two entities, mirroring the
Data-Contract-definition vs. compliance-run/result split already in the codebase:

* :class:`AuthorityRelationDb` — the reusable authority *rule* (the Definition;
  the entity shown in the list view and called by agents via MCP).
* :class:`AuthorityDecisionDb` — one record per runtime evaluation or per sampled
  evidence row (the ARF JSON-LD ``ar-instance`` shape), carrying its own
  divergence and the AR *version* that decided it.

Supporting tables:

* :class:`AuthorityAffirmationDb` — the N-functional affirmation stakeholders
  (default the ARF Business/Technical/Governance trio; customer-tunable).
* :class:`AuthorityDnaRunDb` — a single DNA-Coefficient computation over the
  bound evidence (mirrors ``compliance_runs``); its per-row results are the
  ``AuthorityDecisionDb`` rows tagged with ``dna_run_id``.

DNA-Coefficient polarity follows the ARF paper: it is a **divergence**,
``0.0`` = documented authority exactly matches lived practice, higher = worse.
"""

from datetime import datetime

from sqlalchemy import (
    Column, String, DateTime, Text, Boolean, ForeignKey, Integer, Float, JSON,
    CheckConstraint, UniqueConstraint, false,
)
from sqlalchemy.orm import relationship

from src.common.database import Base


class AuthorityRelationDb(Base):
    """An Authority Relation *Definition* — the reusable, agent-callable rule."""
    __tablename__ = 'authority_relations'

    id = Column(String, primary_key=True)
    # Stable, human-meaningful key an agent passes to the MCP tool (the ARF @id).
    slug = Column(String, nullable=True, index=True, unique=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)

    # Lifecycle status is operational; maturity_level (L1-L4) is derived in the manager.
    status = Column(String, default='draft', nullable=False, index=True)  # draft|active|needs_review|retired

    # Versioning (full DP/DC snapshot parity): each version is an immutable row;
    # version_family_id groups the family, parent_relation_id is the lineage edge.
    version = Column(String, default='1.0.0', nullable=False)  # semantic version string
    version_family_id = Column(String, nullable=True, index=True)
    parent_relation_id = Column(String, nullable=True, index=True)  # source row this version was cloned from
    base_name = Column(String, nullable=True)          # stable family display name
    change_summary = Column(Text, nullable=True)       # what changed in this version
    draft_owner_id = Column(String, nullable=True, index=True)  # personal-draft owner (mirrors DP/DC)

    # Ownership & scoping (parity with Data Products / Contracts).
    owner_team_id = Column(String, ForeignKey('teams.id', ondelete='SET NULL'), nullable=True, index=True)
    project_id = Column(String, ForeignKey('projects.id', ondelete='SET NULL'), nullable=True, index=True)

    # --- ARF tuple: Actor ---------------------------------------------------
    actor_role = Column(String, nullable=True)        # arf:actor OrganizationalRole
    actor_identity = Column(String, nullable=True)    # arf:heldBy (principal)
    actor_since = Column(DateTime(timezone=True), nullable=True)  # arf:since

    # --- ARF tuple: Action --------------------------------------------------
    action = Column(String, nullable=True)            # controlled vocab: approve|escalate|override|delegate|veto

    # --- ARF tuple: Object (binds to an existing catalog entity) ------------
    object_type = Column(String, nullable=True)       # e.g. data_product | data_contract
    object_id = Column(String, nullable=True)
    object_resolves_to = Column(JSON, nullable=True)  # cross-domain anchors (list of URIs)

    # --- ARF tuple: Domain-Context (the evaluable predicate bag) ------------
    # {scope: [ODRL constraints {leftOperand, operator, rightOperand}], params: {key: value}}
    # — the scope the authority holds in and its parameters (``ctx.<key>`` in rules).
    domain_context = Column(JSON, nullable=True)
    # ODRL-shaped rule: {permission: {constraint, duty}, prohibition} (src.common.authority_rule).
    rule = Column(JSON, nullable=True)

    # --- ARF tuple: Justification-Chain -------------------------------------
    justification_chain = Column(JSON, nullable=True)  # legacy free-form {policy_id, effective_date, derived_from, doc_url}
    # The Authority Policy version this authority derives from, and the clauses it implements.
    authority_policy_id = Column(String, ForeignKey('authority_policies.id', ondelete='SET NULL'), nullable=True, index=True)
    policy_clause_refs = Column(JSON, nullable=True)  # ["§7.1", "§7.3"]

    # --- Ontos-compiled deterministic runtime rule --------------------------
    decision_logic = Column(JSON, nullable=True)      # {allowed_principals, threshold, required_affirmations, ...}

    # --- Evidence (ARF 1.2.0 slice 4, #1294): the shared ADM schema is the only source ---
    # The slice of the ADM observations this AR reads: {action_codes, object_refs, domain_scope,
    # window_days, sample_size}. The schema comes from the app setting, unless
    # ``adm_schema_override`` (Admin-only, conformance-checked) names another ADM schema.
    evidence_slice = Column(JSON, nullable=True)
    adm_schema_override = Column(String, nullable=True)  # "catalog.schema"
    # Per-AR override of the policy-basis gate (off|conditional|strict); NULL = the app setting.
    authority_basis_enforcement = Column(String, nullable=True)
    # The recorded exception to the basis gate ({policy_id, problems, recorded_by, recorded_at, notes}).
    basis_exception = Column(JSON, nullable=True)
    # Per-AR maximum age of the DNA-Coefficient measurement in days (NULL = the app setting) (A5).
    dna_max_age_days = Column(Integer, nullable=True)
    # Set when a cited policy reference changed after the last measurement: re-measure before approval (A5).
    dna_stale = Column(Boolean, nullable=False, default=False, server_default=false())

    # --- DNA-Coefficient (aggregate, rolled up from decisions/evidence) -----
    # dna_magnitude: share of sampled decisions that diverge on any dimension (0 = best).
    dna_magnitude = Column(Float, nullable=True)
    # dna_position: the signed weighted mean in [-1, +1] (negative = documented exceeds actual).
    dna_position = Column(Float, nullable=True)
    dna_direction = Column(String, nullable=True)     # actual-exceeds-documented | documented-exceeds-actual | balanced
    # {dimension: {position, magnitude, weight}} (legacy runs hold {dimension: float}).
    dna_dimensions = Column(JSON, nullable=True)
    dna_measured_at = Column(DateTime(timezone=True), nullable=True)
    dna_max_threshold = Column(Float, default=0.3, nullable=False)  # activation ceiling (magnitude must be <= this)
    dna_scoring_config = Column(JSON, nullable=True)  # admin/per-domain tunable weights

    # Optional scheduled recompute (background job reads this).
    schedule_cron = Column(String, nullable=True)

    # ARF v2: how MCP calls made while resolving this AR are authenticated.
    # 'obo'    — on-behalf-of the calling agent's token (default; correct for
    #            actor-identity-style resolution where context matters).
    # 'app_sp' — the Ontos app's own service principal (author pins this when
    #            stability matters more than per-caller context).
    resolver_auth = Column(String, nullable=False, default='obo', server_default='obo')

    # --- Maturity (shared, compliance-gated Maturity Level feature) ----------
    maturity_level_order = Column(Integer, nullable=True)   # cache of achieved level_order
    maturity_evaluated_at = Column(DateTime(timezone=True), nullable=True)

    # Denormalised usage metrics (detail tiles / list badges).
    usage_count = Column(Integer, default=0, nullable=False)
    approved_count = Column(Integer, default=0, nullable=False)
    denied_count = Column(Integer, default=0, nullable=False)

    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    created_by = Column(String, nullable=True)
    # Who last changed the definition (criteria, evidence, participants, ...). An
    # affirmation by this user is refused: nobody affirms a definition they changed (B4).
    definition_edited_by = Column(String, nullable=True)
    # When this version was first activated; once set it is never editable in place (B6).
    activated_at = Column(DateTime(timezone=True), nullable=True)

    affirmations = relationship(
        "AuthorityAffirmationDb", back_populates="relation",
        cascade="all, delete-orphan", lazy="selectin",
    )
    criteria = relationship(
        "AuthorityCriterionDb", back_populates="relation",
        cascade="all, delete-orphan", lazy="selectin",
        order_by="AuthorityCriterionDb.display_order",
    )
    decisions = relationship(
        "AuthorityDecisionDb", back_populates="relation",
        cascade="all, delete-orphan", lazy="select",
    )
    dna_runs = relationship(
        "AuthorityDnaRunDb", back_populates="relation",
        cascade="all, delete-orphan", lazy="select",
    )
    resource_refs = relationship(
        "AuthorityResourceRefDb", back_populates="relation",
        cascade="all, delete-orphan", lazy="selectin",
    )


class AuthorityAffirmationDb(Base):
    """A participant on an AR — an **approver** (affirmation gate), a **reviewer**
    (interviewee for the review process), or both.

    A DNA-Coefficient is *valid-for-use* only once every required **approver**
    affirmation is complete (ARF §4.5 tri-functional gate, generalised to N).
    **Reviewers** are the principals who must be interviewed to confirm the AR
    reflects real-world practice; each gets an Asset Review task and their
    elicited answers are captured here. A principal may be both.
    """
    __tablename__ = 'authority_affirmations'

    id = Column(String, primary_key=True)
    relation_id = Column(String, ForeignKey('authority_relations.id'), nullable=False, index=True)
    role = Column(String, nullable=False)             # Business Role name (cached label)
    # Reference to the Settings Business Role (organizational role, NOT an app RBAC role).
    business_role_id = Column(String, nullable=True)
    role_category = Column(String, nullable=True)     # governance|technical|business|operational (drives the questionnaire)
    principal = Column(String, nullable=False)        # email or group identifier
    principal_type = Column(String, default='user', nullable=False)  # user|group

    # A participant can be an approver, a reviewer, or both (not mutually exclusive).
    is_approver = Column(Boolean, default=True, nullable=False)   # counts toward the affirmation gate
    is_reviewer = Column(Boolean, default=False, nullable=False)  # must be interviewed in the review process

    # Approver facet (the affirmation gate).
    required = Column(Boolean, default=True, nullable=False)
    affirmed = Column(Boolean, default=False, nullable=False)
    affirmed_by = Column(String, nullable=True)
    affirmed_at = Column(DateTime(timezone=True), nullable=True)
    # Definition hash at the time of affirmation; an affirmation counts only while it
    # matches the AR's current definition hash (B6).
    definition_hash = Column(String, nullable=True)

    # Reviewer facet (the review process / structured elicitation).
    review_status = Column(String, default='na', nullable=False)  # na|pending|in_review|completed
    review_answers = Column(JSON, nullable=True)                  # elicited questionnaire responses
    review_request_id = Column(String, nullable=True, index=True)  # linked DataAssetReviewRequest id

    notes = Column(Text, nullable=True)
    sort_order = Column(Integer, default=0, nullable=False)

    relation = relationship("AuthorityRelationDb", back_populates="affirmations")


class AuthorityCriterionDb(Base):
    """A decision check owned by one AR version (ARF 1.2.0, #859 review B7, S12).

    The rule lives on the row: no Compliance Check backs it, so a Compliance edit
    or delete cannot change an AR, and each version is a self-contained snapshot.
    The Compliance DSL engine (``ASSERT`` rule) is the condition; the ARF divergence
    facets ``direction``/``weight``/``dimension`` score it for DNA. ``copied_from``
    is provenance only (``{kind, label, id?, key?}``), never a live link.
    New Version copies the rows.
    """
    __tablename__ = 'authority_criteria'

    id = Column(String, primary_key=True)
    relation_id = Column(
        String, ForeignKey('authority_relations.id', ondelete="CASCADE"),
        nullable=False, index=True,
    )
    name = Column(String, nullable=False)
    rule = Column(Text, nullable=False)              # Compliance-DSL rule (ASSERT ...)
    failure_message = Column(Text, nullable=True)
    # actual-exceeds-documented | documented-exceeds-actual | neutral
    direction = Column(String, nullable=False, default='neutral')
    weight = Column(Float, nullable=False, default=1.0)
    # DNAco dimension this check contributes to (people|policy|...); structural
    # is a separate definition-completeness evaluator, not a check dimension.
    dimension = Column(String, nullable=False, default='people')
    display_order = Column(Integer, nullable=False, default=0)
    enabled = Column(Boolean, nullable=False, default=True)
    # The clause of the AR's Authority Policy this check enforces (e.g. "§7.2").
    policy_clause_ref = Column(String, nullable=True)
    copied_from = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)

    relation = relationship("AuthorityRelationDb", back_populates="criteria")


class AuthorityDnaRunDb(Base):
    """A single DNA-Coefficient computation over an AR's bound evidence."""
    __tablename__ = 'authority_dna_runs'

    id = Column(String, primary_key=True)
    relation_id = Column(String, ForeignKey('authority_relations.id'), nullable=False, index=True)
    status = Column(String, default='queued', nullable=False, index=True)  # queued|running|succeeded|failed
    started_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    sampled_count = Column(Integer, default=0, nullable=False)
    divergent_count = Column(Integer, default=0, nullable=False)
    magnitude = Column(Float, default=0.0, nullable=False)
    direction = Column(String, nullable=True)
    per_dimension_scores = Column(JSON, nullable=True)  # {dimension: {position, magnitude, weight}} for this run
    # Signed position of this run in [-1, +1]; NULL on runs from before slice 4.
    position = Column(Float, nullable=True)
    # How the sample was read: schema, ADM version, as-of, window, seed, sample size, requester,
    # identity and method version (ADM section 8.6). NULL on runs from before slice 4.
    sample_basis = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)
    # Definition hash the run measured; activation requires it to match the current hash (B6).
    definition_hash = Column(String, nullable=True)

    relation = relationship("AuthorityRelationDb", back_populates="dna_runs")


class AuthorityDecisionDb(Base):
    """A single AR decision: a runtime MCP evaluation, an evidence-row comparison, or a test.

    This is the ARF JSON-LD ``ar-instance`` shape at the relational layer; it records
    the AR *version* that produced it so any decision is reproducible against the
    rule as it then stood.
    """
    __tablename__ = 'authority_decisions'

    id = Column(String, primary_key=True)
    relation_id = Column(String, ForeignKey('authority_relations.id'), nullable=False, index=True)
    relation_version = Column(String, nullable=True)  # semantic version of the AR that decided it
    # mcp|rest|evidence|test|prerequisite (a prerequisite walked under a recorded decision, see parent_decision_id)
    source = Column(String, default='mcp', nullable=False, index=True)
    dna_run_id = Column(String, ForeignKey('authority_dna_runs.id'), nullable=True, index=True)

    # Decision correlation: the agent's case, the decision it follows, and its trace and span.
    # A prerequisite row points at the decision that walked it; its case, trace and span are the walk's.
    case_id = Column(String(128), nullable=True, index=True)
    parent_decision_id = Column(
        String,
        ForeignKey('authority_decisions.id', ondelete='SET NULL', name='fk_authority_decisions_parent_decision_id'),
        nullable=True, index=True,
    )
    trace_id = Column(String(128), nullable=True)
    span_id = Column(String(128), nullable=True)
    # The caller who recorded a decision with a case or a parent (the Use caller, not the signer).
    requested_by = Column(String, nullable=True)

    actor_identity = Column(String, nullable=True)    # who signed off in this decision
    action = Column(String, nullable=True)
    object_id = Column(String, nullable=True)
    request_params = Column(JSON, nullable=True)

    verdict = Column(String, nullable=True)           # approved|denied|no_authority|conflict
    reason = Column(Text, nullable=True)

    divergence_magnitude = Column(Float, nullable=True)  # per-row divergence (evidence rows)
    direction = Column(String, nullable=True)

    # ARF v2 provenance: records the prerequisite chain the resolver walked
    # and the resource-ref values it materialised to reach this verdict.
    # Shape (nullable to stay compatible with existing rows):
    #   {
    #     "chain":          [{"ar_slug": "...", "version": "x.y.z", "verdict": "..."}],
    #     "resolved_refs":  [{"field_path": "...", "ref_type": "...",
    #                         "value": "...", "source": "..." }]
    #   }
    provenance = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False, index=True)

    relation = relationship("AuthorityRelationDb", back_populates="decisions")


class AuthorityResourceRefDb(Base):
    """A typed pointer that backs one of an AR's canonical fields.

    The AR row's own ``actor_identity`` / ``object_id`` / ``domain_context``
    columns continue to hold the resolved *string* so existing list views,
    search, and REST responses keep working unchanged; this row records
    where that string came from and lets the resolver re-materialise it
    on demand.

    ``ref_type`` selects which branch is populated:

    * ``literal``       — ``literal_value`` is the answer; nothing to resolve.
    * ``ontos_entity``  — points at another Ontos entity (Business Concept /
                          Term / Data Domain / Data Product / asset / …).
                          Resolution reuses the existing semantic-link +
                          entity-domain-association plumbing to fetch the
                          canonical label and IRI.
    * ``mcp_tool``      — invoked at eval time via the Databricks MCP SDK.
                          ``mcp_service_name`` is the SDK's full service
                          name (``mcp-services/system.ai.github`` etc.);
                          ``mcp_params`` is a Jinja template over the
                          resolve-time request; ``mcp_result_pointer`` is
                          a JSONPath into the tool response (default
                          ``$`` — take the whole value).
    """
    __tablename__ = 'authority_resource_refs'

    id = Column(String, primary_key=True)
    relation_id = Column(
        String, ForeignKey('authority_relations.id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    # JSON-pointer-ish path on the AR, e.g. ``actor_identity``,
    # ``object_id``, ``domain_context.brand``.
    field_path = Column(String, nullable=False)
    ref_type = Column(String, nullable=False)  # literal|ontos_entity|mcp_tool

    literal_value = Column(Text, nullable=True)

    entity_type = Column(String, nullable=True)
    entity_id = Column(String, nullable=True)

    mcp_service_name = Column(String, nullable=True)
    mcp_tool_name = Column(String, nullable=True)
    mcp_params = Column(JSON, nullable=True)
    mcp_result_pointer = Column(String, nullable=False, default='$', server_default='$')

    cached_label = Column(Text, nullable=True)
    cached_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint('relation_id', 'field_path', name='uq_authority_resource_refs_field'),
    )

    relation = relationship("AuthorityRelationDb", back_populates="resource_refs")


class AuthorityPrerequisiteDb(Base):
    """A ``requires_prior_authority`` edge owned by one AR version (ARF 1.2.0, B7).

    The edge belongs to the version that declared it (``relation_id``), so editing a
    draft v2's prerequisites cannot rewire the active v1. The target is a family slug:
    the resolver walks it to that family's active version at eval time, so an upstream
    AR's new active version flows to its dependants without re-pointing them.
    ``prerequisite_version_id`` records the upstream version the edge was saved against
    (audit and display only; resolution doesn't use it).

    Cycles are rejected at write time. A required prerequisite that comes back
    ``denied`` / ``no_authority`` short-circuits the outer AR to ``denied``.
    """
    __tablename__ = 'authority_prerequisites'

    id = Column(String, primary_key=True)
    relation_id = Column(
        String, ForeignKey('authority_relations.id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    prerequisite_family_slug = Column(String, nullable=False, index=True)
    prerequisite_version_id = Column(String, nullable=True)
    required = Column(Boolean, nullable=False, default=True, server_default='true')
    display_order = Column(Integer, nullable=False, default=0, server_default='0')
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            'relation_id', 'prerequisite_family_slug',
            name='uq_authority_prerequisites_owner_edge',
        ),
    )
