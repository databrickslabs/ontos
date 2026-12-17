import uuid

from sqlalchemy import (
    JSON, TIMESTAMP, Boolean, Column, ForeignKey, String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.sql import false, func

from src.common.database import Base

# ``field_name`` of the row that holds the metric view's own AI context
VIEW_FIELD_NAME = ''


class MetricViewContextDb(Base):
    """Usage metadata and AI context of a metric view or of one of its fields (#2107).

    One row per (asset, ``field_name``); ``field_name`` is the ``name`` of the dimension
    or measure in the YAML spec (the key its concept links use too), or ``''`` for the
    view itself. A field that is no longer in the definition keeps its row (reported as
    orphaned) and is never attached to another field: the key is the name.
    """
    __tablename__ = "metric_view_context"

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id = Column(
        PG_UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    field_name = Column(String, nullable=False, default=VIEW_FIELD_NAME)
    desired_direction = Column(String(16), nullable=True)
    default_aggregation = Column(String(16), nullable=True)
    default_time_granularity = Column(String(16), nullable=True)
    hidden = Column(Boolean, nullable=False, default=False, server_default=false())
    instructions = Column(Text, nullable=True)
    # [{question, sql?}]
    examples = Column(JSON, nullable=True)

    updated_by = Column(String, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False,
    )

    __table_args__ = (
        UniqueConstraint("asset_id", "field_name", name="uq_metric_view_context_field"),
    )
