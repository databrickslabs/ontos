"""Repository for maturity levels, gates, and snapshots."""
import copy
from typing import Any, List, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import func, select, and_
from sqlalchemy.orm import Session

from src.db_models.maturity import MaturityLevelDb, MaturityGateDb, MaturitySnapshotDb
from src.common.logging import get_logger

logger = get_logger(__name__)

# Entity ids per IN list (SQLite allows 999 bound variables)
ID_CHUNK = 500

# Entity types whose ladder doesn't include the shared ``all`` levels
OWN_LADDER_ENTITY_TYPES = frozenset({"Asset", "AuthorityRelation"})
# Entity types the shared ``all`` levels apply to
SHARED_LEVEL_ENTITY_TYPES = ("DataProduct", "DataContract")


# Candidate ids per IN clause (keeps under the bind-parameter limits)
IN_CLAUSE_CHUNK = 5000


class MaturityLevelRepository:

    # ------------------------------------------------------------------
    # Levels
    # ------------------------------------------------------------------

    def get_all_ordered(self, db: Session, *, entity_type: Optional[str] = None) -> List[MaturityLevelDb]:
        """Return levels ordered by level_order, optionally filtered by entity_type.

        Levels with entity type ``all`` apply to data products and data
        contracts. Assets have their own ladder (``Asset`` levels only): the
        shared levels gate on product/contract fields (contracts, delivery
        channels) that an asset doesn't have.
        """
        q = db.query(MaturityLevelDb)
        if entity_type:
            types = [entity_type]
            if entity_type not in OWN_LADDER_ENTITY_TYPES:
                types.append("all")
            q = q.filter(MaturityLevelDb.entity_type.in_(types))
        return q.order_by(MaturityLevelDb.level_order).all()

    def get_by_id(self, db: Session, level_id: UUID) -> Optional[MaturityLevelDb]:
        return db.query(MaturityLevelDb).filter(MaturityLevelDb.id == level_id).first()

    def get_by_order(self, db: Session, level_order: int, entity_type: str) -> Optional[MaturityLevelDb]:
        return db.query(MaturityLevelDb).filter(
            and_(
                MaturityLevelDb.level_order == level_order,
                MaturityLevelDb.entity_type == entity_type,
            )
        ).first()

    def create(self, db: Session, *, name: str, level_order: int,
               entity_type: str = "all", description: Optional[str] = None,
               icon: Optional[str] = None, color: Optional[str] = None) -> MaturityLevelDb:
        obj = MaturityLevelDb(
            name=name,
            level_order=level_order,
            entity_type=entity_type,
            description=description,
            icon=icon,
            color=color,
        )
        db.add(obj)
        db.flush()
        db.refresh(obj)
        logger.info(f"Created maturity level '{name}' (order={level_order}, entity_type={entity_type})")
        return obj

    def update(self, db: Session, *, db_obj: MaturityLevelDb, update_data: dict) -> MaturityLevelDb:
        for field, value in update_data.items():
            if hasattr(db_obj, field) and field != "id":
                setattr(db_obj, field, value)
        db.add(db_obj)
        db.flush()
        db.refresh(db_obj)
        logger.info(f"Updated maturity level '{db_obj.name}'")
        return db_obj

    def delete(self, db: Session, *, db_obj: MaturityLevelDb) -> None:
        db.delete(db_obj)
        db.flush()
        logger.info(f"Deleted maturity level '{db_obj.name}' (order={db_obj.level_order})")

    def reorder(self, db: Session, *, order_map: dict[str, int]) -> List[MaturityLevelDb]:
        """Bulk reorder: order_map = {str(uuid): new_order, ...}.
        Two-pass to avoid unique constraint violations.
        """
        all_levels = self.get_all_ordered(db)
        changed = []
        for level in all_levels:
            new_order = order_map.get(str(level.id))
            if new_order is not None and new_order != level.level_order:
                changed.append((level, new_order))

        if not changed:
            return all_levels

        for i, (level, _) in enumerate(changed):
            level.level_order = -(i + 1)
            db.add(level)
        db.flush()

        for level, new_order in changed:
            level.level_order = new_order
            db.add(level)
        db.flush()

        return self.get_all_ordered(db)

    def count_snapshots_for_level(self, db: Session, level_order: int,
                                  entity_type: str = "all") -> int:
        """Snapshots at ``level_order`` of the entity types the level applies to.

        An ``all`` level covers data products and data contracts; any other
        level only its own entity type, so an asset snapshot never blocks
        deleting a product or contract level (nor the reverse).
        """
        types = list(SHARED_LEVEL_ENTITY_TYPES) if entity_type == "all" else [entity_type]
        return db.query(func.count(MaturitySnapshotDb.id)).filter(
            MaturitySnapshotDb.achieved_level_order == level_order,
            MaturitySnapshotDb.entity_type.in_(types),
        ).scalar() or 0

    def is_empty(self, db: Session, entity_type: Optional[str] = None) -> bool:
        q = db.query(MaturityLevelDb)
        if entity_type:
            q = q.filter(MaturityLevelDb.entity_type == entity_type)
        return q.count() == 0

    # ------------------------------------------------------------------
    # Gates
    # ------------------------------------------------------------------

    def add_gate(self, db: Session, *, maturity_level_id: UUID,
                 compliance_policy_id: str, required: bool = True,
                 display_order: int = 0) -> MaturityGateDb:
        gate = MaturityGateDb(
            maturity_level_id=maturity_level_id,
            compliance_policy_id=compliance_policy_id,
            required=required,
            display_order=display_order,
        )
        db.add(gate)
        db.flush()
        db.refresh(gate)
        logger.info(f"Added gate: level={maturity_level_id}, policy={compliance_policy_id}")
        return gate

    def get_gate_by_id(self, db: Session, gate_id: UUID) -> Optional[MaturityGateDb]:
        return db.query(MaturityGateDb).filter(MaturityGateDb.id == gate_id).first()

    def remove_gate(self, db: Session, *, db_obj: MaturityGateDb) -> None:
        db.delete(db_obj)
        db.flush()
        logger.info(f"Removed gate {db_obj.id}")

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------

    def create_snapshot(self, db: Session, **kwargs) -> MaturitySnapshotDb:
        snap = MaturitySnapshotDb(**kwargs)
        db.add(snap)
        db.flush()
        db.refresh(snap)
        return snap

    def list_snapshots(self, db: Session, *, entity_type: str,
                       entity_id: str, limit: int = 50) -> List[MaturitySnapshotDb]:
        return (
            db.query(MaturitySnapshotDb)
            .filter(
                and_(
                    MaturitySnapshotDb.entity_type == entity_type,
                    MaturitySnapshotDb.entity_id == entity_id,
                )
            )
            .order_by(MaturitySnapshotDb.evaluated_at.desc())
            .limit(limit)
            .all()
        )

    def entity_ids_below_first_level(
        self, db: Session, *, entity_type: str,
        entity_ids: Optional[Sequence[Any]] = None,
    ) -> List[str]:
        """Ids of the entities whose latest snapshot reached no level
        (``latest_snapshots_below_first_level`` without the gate results)."""
        return [
            entity_id for entity_id, _ in self.latest_snapshots_below_first_level(
                db, entity_type=entity_type, entity_ids=entity_ids,
            )
        ]

    def latest_snapshots_below_first_level(
        self, db: Session, *, entity_type: str,
        entity_ids: Optional[Sequence[Any]] = None,
    ) -> List[Tuple[str, Optional[str]]]:
        """``(entity_id, gate_results_json)`` of the latest snapshot of each entity
        whose latest snapshot reached no level.

        Only snapshots taken with levels defined count (``total_levels > 0``), and
        nothing counts while ``entity_type`` has no level of its own: an entity
        never evaluated, or evaluated without levels, isn't below the first level.

        ``entity_ids`` (when not None) limits the search to those candidates in SQL;
        an empty list returns nothing. The latest snapshot is the newest
        ``evaluated_at``, ties broken by the highest ``id``.
        """
        if entity_ids is not None and not entity_ids:
            return []
        if self.is_empty(db, entity_type=entity_type):
            return []
        candidates = None if entity_ids is None else [str(i) for i in entity_ids]
        chunks = [None] if candidates is None else [
            candidates[i:i + IN_CLAUSE_CHUNK] for i in range(0, len(candidates), IN_CLAUSE_CHUNK)
        ]
        found: List[Tuple[str, Optional[str]]] = []
        for chunk in chunks:
            ranked = (
                db.query(
                    MaturitySnapshotDb.entity_id.label("entity_id"),
                    MaturitySnapshotDb.gate_results_json.label("gate_results_json"),
                    MaturitySnapshotDb.achieved_level_order.label("achieved_level_order"),
                    MaturitySnapshotDb.total_levels.label("total_levels"),
                    func.row_number().over(
                        partition_by=MaturitySnapshotDb.entity_id,
                        order_by=(
                            MaturitySnapshotDb.evaluated_at.desc(),
                            MaturitySnapshotDb.id.desc(),
                        ),
                    ).label("rn"),
                )
                .filter(MaturitySnapshotDb.entity_type == entity_type)
            )
            if chunk is not None:
                ranked = ranked.filter(MaturitySnapshotDb.entity_id.in_(chunk))
            sub = ranked.subquery()
            rows = (
                db.query(sub.c.entity_id, sub.c.gate_results_json)
                .filter(
                    sub.c.rn == 1,
                    sub.c.achieved_level_order.is_(None),
                    sub.c.total_levels > 0,
                )
                .all()
            )
            found.extend((r.entity_id, r.gate_results_json) for r in rows)
        return found

    @staticmethod
    def _latest_ranked(db: Session, entity_type: str, *columns, entity_ids=None):
        """The latest snapshot of each entity of ``entity_type`` as a subquery with
        ``columns`` and ``rn`` (1 = latest: newest ``evaluated_at``, ties by highest id).
        ``entity_ids``: only the snapshots of these entities are ranked."""
        query = (
            db.query(
                *columns,
                func.row_number().over(
                    partition_by=MaturitySnapshotDb.entity_id,
                    order_by=(
                        MaturitySnapshotDb.evaluated_at.desc(),
                        MaturitySnapshotDb.id.desc(),
                    ),
                ).label("rn"),
            )
            .filter(MaturitySnapshotDb.entity_type == entity_type)
        )
        if entity_ids is not None:
            query = query.filter(MaturitySnapshotDb.entity_id.in_(list(entity_ids)))
        return query.subquery()

    @staticmethod
    def _chunks(entity_ids, size: int = ID_CHUNK):
        ids = sorted(entity_ids)
        return [ids[i:i + size] for i in range(0, len(ids), size)]

    def latest_snapshot_levels(
        self, db: Session, *, entity_type: str, entity_ids=None,
    ) -> dict:
        """``{entity_id: (achieved_level_order, achieved_level_name, total_levels)}`` of the
        latest snapshot of every entity of ``entity_type``; no gate results are read.

        ``entity_ids``: when not None, only these entities (queried in chunks).
        """
        found: dict = {}
        for chunk in (self._chunks(entity_ids) if entity_ids is not None else [None]):
            sub = self._latest_ranked(
                db, entity_type,
                MaturitySnapshotDb.entity_id.label("entity_id"),
                MaturitySnapshotDb.achieved_level_order.label("achieved_level_order"),
                MaturitySnapshotDb.achieved_level_name.label("achieved_level_name"),
                MaturitySnapshotDb.total_levels.label("total_levels"),
                entity_ids=chunk,
            )
            rows = db.query(
                sub.c.entity_id, sub.c.achieved_level_order, sub.c.achieved_level_name,
                sub.c.total_levels,
            ).filter(sub.c.rn == 1).all()
            found.update({r.entity_id: (r.achieved_level_order, r.achieved_level_name,
                                        r.total_levels) for r in rows})
        return found

    def latest_gate_results(
        self, db: Session, *, entity_type: str, below_level_order: Optional[int] = None,
        entity_ids=None,
    ) -> dict:
        """``{entity_id: (achieved_level_order, gate_results_json)}`` of the latest snapshot
        of each entity that evaluated with levels (``total_levels > 0``).

        ``below_level_order``: leaves out the entities whose latest snapshot reached that
        level or a higher one (nothing left to fail), so their gate text isn't read.
        ``entity_ids``: when not None, only these entities (queried in chunks).
        """
        found: dict = {}
        for chunk in (self._chunks(entity_ids) if entity_ids is not None else [None]):
            sub = self._latest_ranked(
                db, entity_type,
                MaturitySnapshotDb.entity_id.label("entity_id"),
                MaturitySnapshotDb.achieved_level_order.label("achieved_level_order"),
                MaturitySnapshotDb.total_levels.label("total_levels"),
                MaturitySnapshotDb.gate_results_json.label("gate_results_json"),
                entity_ids=chunk,
            )
            query = db.query(sub.c.entity_id, sub.c.achieved_level_order,
                             sub.c.gate_results_json)
            query = query.filter(sub.c.rn == 1, sub.c.total_levels > 0)
            if below_level_order is not None:
                query = query.filter(
                    (sub.c.achieved_level_order.is_(None))
                    | (sub.c.achieved_level_order < below_level_order)
                )
            found.update({r.entity_id: (r.achieved_level_order, r.gate_results_json)
                          for r in query.all()})
        return found

    def get_latest_snapshot(self, db: Session, *, entity_type: str,
                            entity_id: str) -> Optional[MaturitySnapshotDb]:
        return (
            db.query(MaturitySnapshotDb)
            .filter(
                and_(
                    MaturitySnapshotDb.entity_type == entity_type,
                    MaturitySnapshotDb.entity_id == entity_id,
                )
            )
            .order_by(MaturitySnapshotDb.evaluated_at.desc(), MaturitySnapshotDb.id.desc())
            .first()
        )


    def seed_defaults(self, db: Session) -> List[MaturityLevelDb]:
        """Seed default 5-level maturity model with compliance policy gates.

        Only seeds if no maturity levels exist yet. Creates compliance policies
        for each gate and wires them up.
        """
        if not self.is_empty(db):
            return self.get_all_ordered(db)

        # Define the 5-level model
        LEVELS = [
            {
                "level_order": 1, "name": "Accessible", "entity_type": "all",
                "description": "Data can be found and requested through clear procedures",
                "icon": "lock-keyhole", "color": "blue",
                "gates": [
                    {"name": "Owner is known", "rule": "ASSERT obj.has_owner = True",
                     "severity": "high", "category": "Maturity"},
                    {"name": "Name is defined", "rule": "ASSERT obj.name != ''",
                     "severity": "high", "category": "Maturity"},
                ],
            },
            {
                "level_order": 2, "name": "Described", "entity_type": "all",
                "description": "Purpose and usage are properly documented",
                "icon": "file-text", "color": "cyan",
                "gates": [
                    {"name": "Description present", "rule": "ASSERT obj.has_description = True",
                     "severity": "high", "category": "Maturity"},
                    {"name": "Tags assigned", "rule": "ASSERT obj.tag_count > 0",
                     "severity": "medium", "category": "Maturity", "required": False},
                ],
            },
            {
                "level_order": 3, "name": "Defined", "entity_type": "all",
                "description": "Business definitions and governance roles are established",
                "icon": "book-open", "color": "green",
                "gates": [
                    {"name": "Business terms linked",
                     "rule": "ASSERT obj.business_term_count > 0",
                     "severity": "high", "category": "Maturity"},
                    {"name": "Upstream lineage defined",
                     "rule": "ASSERT obj.has_upstream_lineage = True",
                     "severity": "high", "category": "Maturity"},
                ],
            },
            {
                "level_order": 4, "name": "Monitored", "entity_type": "all",
                "description": "Data quality is actively monitored and issues are followed up",
                "icon": "activity", "color": "amber",
                "gates": [
                    {"name": "Quality checks active",
                     "rule": "ASSERT obj.quality_check_count > 0",
                     "severity": "high", "category": "Maturity"},
                ],
            },
            {
                "level_order": 5, "name": "Trusted", "entity_type": "all",
                "description": "Certified, reusable data product with complete governance",
                "icon": "shield-check", "color": "purple",
                "gates": [
                    {"name": "Entity is certified",
                     "rule": "ASSERT obj.effective_certification >= 1",
                     "severity": "high", "category": "Maturity"},
                    {"name": "Delivery channels defined",
                     "rule": "ASSERT obj.has_delivery_channels = True",
                     "severity": "medium", "category": "Maturity", "required": False},
                    {"name": "Has output contracts",
                     "rule": "ASSERT obj.has_contract = True",
                     "severity": "high", "category": "Maturity"},
                ],
            },
        ]

        created_levels = self._create_levels_with_gates(db, LEVELS)
        logger.info("Seeded default 5-level maturity model with compliance policy gates")
        return created_levels


    # Default ladder for table and view assets. Loaded on request
    # (``seed_asset_defaults``), never at startup. The gates only use fields of
    # the asset entity dict: Ontos fields, and the column fields read from the
    # Unity Catalog table (absent when the table can't be read, so those gates fail).
    ASSET_LEVELS = [
        {
            "level_order": 1, "name": "Prerequisite", "entity_type": "Asset",
            "description": "The table has an owner and a domain",
            "icon": "lock-keyhole", "color": "blue",
            "gates": [
                {"name": "Owner is known", "rule": "ASSERT obj.has_owner = True",
                 "severity": "high"},
                {"name": "Domain assigned", "rule": "ASSERT obj.has_domain = True",
                 "severity": "high"},
            ],
        },
        {
            "level_order": 2, "name": "1 star", "entity_type": "Asset",
            "description": "The table and most of its columns are described",
            "icon": "file-text", "color": "cyan",
            "gates": [
                {"name": "Description has at least 50 characters",
                 "rule": "ASSERT LENGTH(obj.description) >= 50", "severity": "high"},
                {"name": "Half of the columns have a comment",
                 "rule": "ASSERT obj.column_comment_ratio >= 0.5", "severity": "high"},
            ],
        },
        {
            "level_order": 3, "name": "2 stars", "entity_type": "Asset",
            "description": "Every column is documented and the table is linked to business terms",
            "icon": "book-open", "color": "green",
            "gates": [
                {"name": "Every column has a comment",
                 "rule": "ASSERT obj.columns_without_comment_count = 0", "severity": "high"},
                {"name": "Business terms linked",
                 "rule": "ASSERT obj.business_term_count > 0", "severity": "medium"},
                {"name": "Tags assigned", "rule": "ASSERT obj.tag_count > 0",
                 "severity": "low", "required": False},
            ],
        },
        {
            "level_order": 4, "name": "3 stars", "entity_type": "Asset",
            "description": "The table is certified and its quality is checked",
            "icon": "shield-check", "color": "purple",
            "gates": [
                {"name": "Table is certified",
                 "rule": "ASSERT obj.effective_certification >= 1", "severity": "high"},
                {"name": "Certification is current",
                 "rule": "ASSERT obj.is_certification_expired = False", "severity": "high"},
                {"name": "Quality checks active",
                 "rule": "ASSERT obj.quality_check_count > 0", "severity": "medium",
                 "required": False},
            ],
        },
    ]

    def seed_asset_defaults(self, db: Session) -> List[MaturityLevelDb]:
        """Load the default asset ladder (``ASSET_LEVELS``) with its gate policies.

        Does nothing when a level with entity type ``Asset`` exists already,
        and returns an empty list then; else returns the created levels. The
        caller commits.
        """
        if not self.is_empty(db, entity_type="Asset"):
            return []
        levels = self._create_levels_with_gates(
            db, copy.deepcopy(self.ASSET_LEVELS), slug_prefix="maturity-asset",
            name_prefix="Asset maturity",
        )
        logger.info("Seeded the default asset maturity ladder (%d levels)", len(levels))
        return levels

    def _create_levels_with_gates(
        self, db: Session, level_defs: List[dict], *, slug_prefix: str = "maturity",
        name_prefix: str = "Maturity",
    ) -> List[MaturityLevelDb]:
        """Create levels and one compliance policy per gate (category ``Maturity``).

        A policy whose slug exists already (left from an earlier load whose
        levels were deleted) is reused, so loading the defaults again works.
        """
        from src.db_models.compliance import CompliancePolicyDb, POLICY_KIND_MATURITY
        import uuid as _uuid

        created_levels = []
        for level_def in level_defs:
            gate_defs = level_def.pop("gates")
            level = self.create(db, **level_def)
            order, level_name = level_def["level_order"], level_def.get("name")

            for idx, gate_def in enumerate(gate_defs):
                is_required = gate_def.pop("required", True)
                gate_name = gate_def["name"]
                slug = f"{slug_prefix}-{order}-{gate_name.lower().replace(' ', '-')}"
                policy = db.query(CompliancePolicyDb).filter(
                    CompliancePolicyDb.slug == slug
                ).first()
                if policy is None:
                    policy = CompliancePolicyDb(
                        id=str(_uuid.uuid4()),
                        slug=slug,
                        name=f"[{name_prefix} L{order}] {gate_name}",
                        description=f"Maturity gate for level '{level_name or order}': {gate_name}",
                        failure_message=f"Gate failed: {gate_name}",
                        rule=gate_def["rule"],
                        category=gate_def.get("category", "Maturity"),
                        kind=POLICY_KIND_MATURITY,
                        severity=gate_def.get("severity", "medium"),
                        is_active=True,
                    )
                    db.add(policy)
                    db.flush()
                elif policy.kind != POLICY_KIND_MATURITY:
                    # Reused from an earlier load (before the kind column): a gate's policy is a maturity one
                    policy.kind = POLICY_KIND_MATURITY

                self.add_gate(
                    db,
                    maturity_level_id=level.id,
                    compliance_policy_id=policy.id,
                    required=is_required,
                    display_order=idx,
                )

            created_levels.append(level)

        return created_levels

    def _ensure_authority_gate(self, db: Session, *, level_order: int, gate_name: str, rule: str) -> None:
        """Add one AR maturity gate to a level, unless its policy already exists (by slug)."""
        from src.db_models.compliance import CompliancePolicyDb
        import uuid as _uuid

        slug = f"ar-maturity-{level_order}-{gate_name.lower().replace(' ', '-')}"
        if db.query(CompliancePolicyDb).filter(CompliancePolicyDb.slug == slug).first() is not None:
            return
        level = db.query(MaturityLevelDb).filter(
            MaturityLevelDb.entity_type == "AuthorityRelation",
            MaturityLevelDb.level_order == level_order,
        ).first()
        if level is None:
            return
        policy = CompliancePolicyDb(
            id=str(_uuid.uuid4()), slug=slug,
            name=f"[AR Maturity L{level_order}] {gate_name}",
            description=f"ARF maturity gate for level '{level.name}': {gate_name}",
            failure_message=f"Gate failed: {gate_name}", rule=rule,
            category="Authority Maturity", severity="high", is_active=True,
        )
        db.add(policy)
        db.flush()
        self.add_gate(db, maturity_level_id=level.id, compliance_policy_id=policy.id, required=True,
                      display_order=len(level.gates) if getattr(level, "gates", None) else 99)
        logger.info("Added AR maturity gate '%s' to level %s", gate_name, level_order)

    def seed_authority_defaults(self, db: Session) -> List[MaturityLevelDb]:
        """Seed the ARF-specific 4-level Authority Maturity ladder + gates.

        Distinct from the data-product/contract model: levels are scoped to
        entity_type="AuthorityRelation" and gated by compliance policies that
        assert on the AR entity dict. Only seeds if no AuthorityRelation levels
        exist yet (idempotent; independent of the "all"/product levels).
        """
        ar_empty = self.is_empty(db, entity_type="AuthorityRelation")
        logger.info(f"seed_authority_defaults: AuthorityRelation levels empty? {ar_empty}")
        if not ar_empty:
            # Installs seeded before a gate existed get it added here (idempotent, by policy slug).
            self._ensure_authority_gate(db, level_order=4, gate_name="Affirmed by each function",
                                        rule="ASSERT obj.functions_covered = True")
            return self.get_all_ordered(db, entity_type="AuthorityRelation")

        LEVELS = [
            {
                "level_order": 1, "name": "Documented", "entity_type": "AuthorityRelation",
                "description": "The authority rule is captured with a name.",
                "icon": "file-text", "color": "blue",
                "gates": [
                    {"name": "Name is defined", "rule": "ASSERT obj.name != ''",
                     "severity": "high", "category": "Authority Maturity"},
                ],
            },
            {
                "level_order": 2, "name": "Object-Resolved", "entity_type": "AuthorityRelation",
                "description": "The relation names a concrete object it governs.",
                "icon": "book-open", "color": "cyan",
                "gates": [
                    {"name": "Object resolved", "rule": "ASSERT obj.has_object = True",
                     "severity": "high", "category": "Authority Maturity"},
                ],
            },
            {
                "level_order": 3, "name": "DNA-Measured", "entity_type": "AuthorityRelation",
                "description": "Evidence is bound and the DNA-Coefficient has been computed.",
                "icon": "activity", "color": "amber",
                "gates": [
                    {"name": "Evidence bound", "rule": "ASSERT obj.has_evidence = True",
                     "severity": "high", "category": "Authority Maturity"},
                    {"name": "DNA-Coefficient measured", "rule": "ASSERT obj.dna_measured = True",
                     "severity": "high", "category": "Authority Maturity"},
                ],
            },
            {
                "level_order": 4, "name": "N-Functionally-Affirmed", "entity_type": "AuthorityRelation",
                "description": "Divergence is within its ceiling, every required approver has affirmed, and each function has an affirmer.",
                "icon": "shield-check", "color": "purple",
                "gates": [
                    {"name": "Within divergence ceiling", "rule": "ASSERT obj.dna_within_ceiling = True",
                     "severity": "high", "category": "Authority Maturity"},
                    {"name": "Fully affirmed", "rule": "ASSERT obj.fully_affirmed = True",
                     "severity": "high", "category": "Authority Maturity"},
                    {"name": "Affirmed by each function", "rule": "ASSERT obj.functions_covered = True",
                     "severity": "high", "category": "Authority Maturity"},
                ],
            },
        ]
        created_levels = self._create_levels_with_gates(
            db, LEVELS, slug_prefix="ar-maturity", name_prefix="AR Maturity",
        )
        logger.info("Seeded ARF 4-level Authority Maturity ladder with compliance policy gates")
        return created_levels
maturity_repo = MaturityLevelRepository()
