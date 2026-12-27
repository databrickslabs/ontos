from uuid import uuid4
from sqlalchemy import Column, ForeignKey, String, Text, Integer, Float, Index
from sqlalchemy.sql import func
from sqlalchemy import text
from sqlalchemy import TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from src.common.database import Base


# The rows ux_quality_items_run holds: those of a run that name a rule, or that
# never named one. A rule's measurement always has the rule's fingerprint.
RUN_INDEX_WHERE = "external_run_id IS NOT NULL AND (check_id IS NOT NULL OR check_fingerprint IS NULL)"


class QualityItemDb(Base):
    """Data quality measurements scoped to an entity (data_product, data_contract, asset, etc.).

    Multiple records per entity track quality over time. Each record captures a single
    measurement for a specific ODCS quality dimension from a given source system.
    """
    __tablename__ = "quality_items"

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)

    # Generic entity scoping
    entity_type = Column(String, nullable=False, index=True)
    entity_id = Column(String, nullable=False, index=True)

    # Descriptive fields
    title = Column(String, nullable=True)
    description = Column(Text, nullable=True)

    # Quality classification
    dimension = Column(String, nullable=False)  # accuracy|completeness|conformity|consistency|coverage|timeliness|uniqueness|other
    source = Column(String, nullable=False, default="manual")  # manual|dbt|dqx|great_expectations|soda|external

    # Score
    score_percent = Column(Float, nullable=False)  # 0.0 – 100.0
    checks_passed = Column(Integer, nullable=True)
    checks_total = Column(Integer, nullable=True)

    # The rule and the column measured (#898). A rule's measurement gets the rule's
    # column. Deleting the rule or the column keeps the measurement (history) and
    # clears the link; contract saves that recreate rules and columns re-link it
    # (controller/quality_item_links). ``check_fingerprint`` is the rule's
    # fingerprint when measured (utils/quality_rule_model.rule_fingerprint).
    check_id = Column(String, ForeignKey("data_contract_quality_checks.id", ondelete="SET NULL"),
                      nullable=True, index=True)
    property_id = Column(String, ForeignKey("data_contract_schema_properties.id", ondelete="SET NULL"),
                         nullable=True, index=True)
    check_fingerprint = Column(String(64), nullable=True)

    # The run of the source that measured it (#1102). A measurement with a run id
    # is upserted per (entity, source, dimension, rule): a re-post of the run
    # changes nothing, a newer run updates the row (QualityManager.create).
    # Null for manual entries and rows written before.
    external_run_id = Column(String(255), nullable=True)

    # When the measurement was taken (distinct from created_at)
    measured_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    # Audit
    created_by = Column(String, nullable=True)
    updated_by = Column(String, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_quality_items_entity", "entity_type", "entity_id"),
        Index("ix_quality_items_entity_measured", "entity_type", "entity_id", "measured_at"),
        # One row per run of a source for a dimension and rule of an entity: a
        # re-post can't add a second one, even in a race. A row whose rule was
        # deleted (check_id cleared, the fingerprint kept) is not in the index:
        # the rows of a run's rules would collide once their rules are gone
        # (alembic dq3_quality_item_runs)
        Index("ux_quality_items_run", "entity_type", "entity_id", "source", "dimension",
              text("coalesce(check_id, '')"), "external_run_id", unique=True,
              postgresql_where=text(RUN_INDEX_WHERE), sqlite_where=text(RUN_INDEX_WHERE)),
    )
