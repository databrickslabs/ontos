"""SQLAlchemy models for Access Policies (W3C ODRL 2.2).

* :class:`AccessPolicyDb` — an ODRL Policy (``Set`` / ``Offer`` / ``Agreement``).
  The rules live in ``body`` as normalized (atomic) ODRL JSON — the canonical
  source of truth; :class:`AccessPolicyIndexDb` is a derived lookup index
  ("which policies touch asset X / principal Y").
* :class:`AccessAudienceDb` — a named ``odrl:PartyCollection``: who.
* :class:`AccessAssetCollectionDb` — a named ``odrl:AssetCollection``: what.
* :class:`AccessTargetDb` — where compiled policies ship (Phase 4): a platform
  adapter, the securables it manages, allowed Delivery Modes, reconcile schedule.

All four are first-class governed entities and share the lifecycle columns in
:class:`GovernedEntityMixin` (status, semantic version family, ownership via
team/project/draft owner, maturity cache) — the same shape as Data Products.
Domains, tags, comments and metadata attach polymorphically by entity type.
"""
from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, event, func
from sqlalchemy.orm import declared_attr

from src.common.database import Base

ENTITY_TYPE_POLICY = "access_policy"
ENTITY_TYPE_AUDIENCE = "access_audience"
ENTITY_TYPE_ASSET_COLLECTION = "access_asset_collection"
ENTITY_TYPE_TARGET = "access_target"


class GovernedEntityMixin:
    """Lifecycle columns shared by every Access Policy entity."""

    id = Column(String, primary_key=True, default=lambda: str(uuid4()))
    # Stable ODRL IRI of the family (urn:ontos:<kind>:<family-id>); referenced from policy bodies.
    uid = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False, index=True)
    description = Column(Text, nullable=True)
    # draft, under_review, approved, active, needs_review, deprecated, retired
    status = Column(String, nullable=False, default="draft", index=True)

    # Versioning (Data Product / Contract parity).
    version = Column(String, nullable=False, default="1.0.0")
    version_family_id = Column(String, nullable=False, index=True)
    change_summary = Column(Text, nullable=True)
    # Personal draft owner — while the entity is a draft, visible only to the owner and admins.
    draft_owner_id = Column(String, nullable=True, index=True)

    # Maturity (shared compliance-gated Maturity Level subsystem cache).
    maturity_level_order = Column(Integer, nullable=True)
    maturity_evaluated_at = Column(DateTime(timezone=True), nullable=True)

    created_by = Column(String, nullable=True)
    updated_by = Column(String, nullable=True)
    # Who last changed the content (not a status): a separation-of-duties author too (#1195-era Isaac review).
    content_updated_by = Column(String, nullable=True)
    # Review trail of the current version (separation of duties: approver != submitter/author).
    submitted_by = Column(String, nullable=True)
    approved_by = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    @declared_attr
    def owner_team_id(cls):  # noqa: N805
        return Column(String, ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True)

    @declared_attr
    def project_id(cls):  # noqa: N805
        return Column(String, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)

    @declared_attr
    def parent_id(cls):  # noqa: N805
        return Column(String, ForeignKey(f"{cls.__tablename__}.id", ondelete="SET NULL"), nullable=True, index=True)


class AccessPolicyDb(GovernedEntityMixin, Base):
    __tablename__ = "access_policies"

    # ODRL policy subclass: Set | Offer | Agreement.
    policy_type = Column(String, nullable=False, default="Set")
    # ODRL conflict strategy: perm | prohibit | invalid.
    conflict = Column(String, nullable=False, default="prohibit")
    # Parent policy IRIs (ODRL inheritFrom).
    inherit_from = Column(JSON, nullable=True)
    # Normalized atomic rules: {"permission": [...], "prohibition": [...], "obligation": [...]}.
    body = Column(JSON, nullable=False, default=dict)
    # Agreements only: the approved Access Grant this odrl:Agreement records.
    access_grant_id = Column(String, nullable=True, index=True)
    # The Ontos entity the policy is about — e.g. a Data Product's Offer (its terms of use),
    # which every Agreement for that product inherits (odrl:hasPolicy on the product).
    subject_entity_type = Column(String, nullable=True, index=True)
    subject_entity_id = Column(String, nullable=True, index=True)
    # Agreements: duties the assignee / an approver fulfilled —
    # [{"action", "fulfilled_by", "fulfilled_at", "note"}]. A permission whose duties are all
    # fulfilled is no longer conditional (ODRL §2.6: a duty is a precondition of the permission).
    fulfilled_duties = Column(JSON, nullable=True)

    def __repr__(self):
        return f"<AccessPolicyDb(id='{self.id}', name='{self.name}', status='{self.status}')>"


class AccessPolicyIndexDb(Base):
    """Derived (rule_kind, role, value) lookup rows; rebuilt on every policy write."""
    __tablename__ = "access_policy_index"
    __table_args__ = (UniqueConstraint("policy_id", "rule_kind", "role", "value", name="uq_access_policy_index"),)

    id = Column(String, primary_key=True, default=lambda: str(uuid4()))
    policy_id = Column(String, ForeignKey("access_policies.id", ondelete="CASCADE"), nullable=False, index=True)
    rule_kind = Column(String, nullable=False)  # permission | prohibition | obligation
    role = Column(String, nullable=False)  # action | target | assignee | assigner
    value = Column(String, nullable=False, index=True)


class AccessAudienceDb(GovernedEntityMixin, Base):
    """A named ``odrl:PartyCollection``.

    ``members`` is the collection source (typed principals ``user:``/``group:``/
    ``sp:``); empty means "every principal". ``refinement`` narrows it by
    principal attributes (ODRL §2.5.6). v1 attribute source = Ontos Business Roles.
    """
    __tablename__ = "access_audiences"

    members = Column(JSON, nullable=False, default=list)
    refinement = Column(JSON, nullable=False, default=list)


class AccessAssetCollectionDb(GovernedEntityMixin, Base):
    """A named ``odrl:AssetCollection``: member asset refs + refinement (ODRL §2.5.5)."""
    __tablename__ = "access_asset_collections"

    members = Column(JSON, nullable=False, default=list)
    refinement = Column(JSON, nullable=False, default=list)


class AccessTargetDb(GovernedEntityMixin, Base):
    """A compile + delivery target (replaces the Entitlements Sync configs).

    ``key`` is what releases and Grant Ledger rows reference; it stays the same across
    versions. ``system`` picks the adapter (``uc``, ...). ``scope`` = securable prefixes
    this target manages (empty = all of the system). ``connection`` holds non-secret
    connection settings only — credentials stay in secret scopes / app config.
    """
    __tablename__ = "access_targets"

    key = Column(String, nullable=False, index=True)
    system = Column(String, nullable=False)
    connection = Column(JSON, nullable=False, default=dict)
    scope = Column(JSON, nullable=False, default=list)
    # Allowed Delivery Modes (values); empty = whatever is enabled in Settings.
    delivery_modes = Column(JSON, nullable=False, default=list)
    # Drift reconciliation schedule (cron) and what to do with drift (report only).
    reconcile_schedule = Column(String, nullable=True)
    drift_policy = Column(String, nullable=False, default="report")


UID_PREFIXES = {
    AccessPolicyDb: "urn:ontos:policy:",
    AccessAudienceDb: "urn:ontos:audience:",
    AccessAssetCollectionDb: "urn:ontos:asset-collection:",
    AccessTargetDb: "urn:ontos:target:",
}


def _seed_family(_mapper, _connection, target):
    """Guarantee id / version_family_id / uid regardless of insert path (mirrors DataProductDb)."""
    if not getattr(target, "id", None):
        target.id = str(uuid4())
    if not getattr(target, "version_family_id", None):
        target.version_family_id = target.id
    if not getattr(target, "uid", None):
        target.uid = UID_PREFIXES[type(target)] + target.version_family_id


for _model in UID_PREFIXES:
    event.listen(_model, "before_insert", _seed_family)


# ------------------------------------------------------------- delivery (Phase 2)

ENTITY_TYPE_RELEASE = "access_policy_release"


class AccessPolicyReleaseDb(Base):
    """A compiled, reviewable deployment of all active policies to one target.

    Immutable once delivered. ``plan`` is the full desired state (target-native
    grants), ``changes`` the diff against the Grant Ledger at compile time; the
    ``ledger_fingerprint`` detects a ledger that moved on before delivery.
    Lifecycle: draft → under_review → approved → delivered → applied
    (or failed / superseded / discarded); approval needs separation of duties.
    """
    __tablename__ = "access_policy_releases"
    __table_args__ = (UniqueConstraint("target", "sequence", name="uq_access_policy_release_seq"),)

    id = Column(String, primary_key=True, default=lambda: str(uuid4()))
    target = Column(String, nullable=False, index=True)  # uc (snowflake later)
    sequence = Column(Integer, nullable=False)
    # policy (compiled from active policies) | revocation (expired-grant sweep)
    release_kind = Column(String, nullable=False, default="policy")
    status = Column(String, nullable=False, default="draft", index=True)
    notes = Column(Text, nullable=True)

    plan = Column(JSON, nullable=False, default=dict)  # {"grants": [...], "ir": {...}}
    changes = Column(JSON, nullable=False, default=dict)  # {"add": [...], "remove": [...], "update": [...]}
    # Policy releases: the changes as approved. Delivery ships only a subset of them (v10_release_approved_changes).
    approved_changes = Column(JSON, nullable=True)
    issues = Column(JSON, nullable=False, default=list)
    source_policies = Column(JSON, nullable=False, default=list)
    ledger_fingerprint = Column(String, nullable=True)

    delivery_modes = Column(JSON, nullable=True)
    delivery_results = Column(JSON, nullable=True)
    live_diff = Column(JSON, nullable=True)

    created_by = Column(String, nullable=True)
    submitted_by = Column(String, nullable=True)
    approved_by = Column(String, nullable=True)
    delivered_by = Column(String, nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    applied_by = Column(String, nullable=True)
    applied_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AccessGrantLedgerDb(Base):
    """What Ontos believes is applied on a target: one row per (principal, securable, privilege).

    Rows are written only when a release is confirmed applied (Direct mode success,
    or an admin confirming an Indirect / Manual release). Time-bound rows
    (``expires_at``) are revoked by the expiry sweep. Unmanaged platform grants
    never enter the ledger, so Ontos never revokes what it didn't grant.
    """
    __tablename__ = "access_grant_ledger"

    id = Column(String, primary_key=True, default=lambda: str(uuid4()))
    target = Column(String, nullable=False, index=True)
    principal = Column(String, nullable=False, index=True)
    securable_type = Column(String, nullable=False)
    securable_name = Column(String, nullable=False, index=True)
    privilege = Column(String, nullable=False)
    implied = Column(Boolean, nullable=False, default=False)
    # Already on the platform when Ontos applied it → Ontos stops tracking it but never revokes it.
    preexisting = Column(Boolean, nullable=False, default=False)
    expires_at = Column(String, nullable=True, index=True)  # ISO 8601 UTC ("...Z"), compared lexically
    sources = Column(JSON, nullable=False, default=list)
    # ABAC policy rows: the policy definition (for display and re-creation).
    spec = Column(JSON, nullable=True)
    # Legal basis / originating agreement for GDPR tracking (Agreements, Phase 3).
    legal_basis = Column(String, nullable=True)
    status = Column(String, nullable=False, default="active", index=True)  # active | revoked | released
    granted_release_id = Column(String, ForeignKey("access_policy_releases.id", ondelete="SET NULL"), nullable=True)
    revoked_release_id = Column(String, ForeignKey("access_policy_releases.id", ondelete="SET NULL"), nullable=True)
    granted_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


# ------------------------------------------------------------- drift (Phase 4)

class AccessDriftReportDb(Base):
    """A report-only comparison of a target's Grant Ledger with the live platform grants.

    ``missing`` = tracked by Ontos but not on the platform (revoked out of band); ``unmanaged`` =
    on a tracked securable but unknown to Ontos (granted out of band). Nothing is changed.
    """
    __tablename__ = "access_drift_reports"

    id = Column(String, primary_key=True, default=lambda: str(uuid4()))
    target = Column(String, nullable=False, index=True)
    # in_sync | drift | error
    status = Column(String, nullable=False)
    checked_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    checked_by = Column(String, nullable=True)
    counts = Column(JSON, nullable=False, default=dict)
    report = Column(JSON, nullable=False, default=dict)
