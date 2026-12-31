"""API models for the usage metadata and AI context of metric views (#2107).

Kept in Ontos, not in the metric view YAML (which has no keys for them). The names
are those of the Apache Ossie semantic model spec (``extended_metadata``,
``ai_context``), so a later export stays straightforward.
"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

DesiredDirection = Literal['higher_is_better', 'lower_is_better', 'neutral']
DefaultAggregation = Literal['sum', 'avg', 'min', 'max', 'count', 'count_distinct']
TimeGranularity = Literal['day', 'week', 'month', 'quarter', 'year']

# Bounds on the free text and the lists
MAX_INSTRUCTIONS_LENGTH = 4000
MAX_EXAMPLES = 20
MAX_QUESTION_LENGTH = 500
MAX_EXAMPLE_SQL_LENGTH = 4000


class MetricViewExample(BaseModel):
    """An example question, with an optional SQL query or measure expression."""
    question: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH)
    sql: Optional[str] = Field(default=None, max_length=MAX_EXAMPLE_SQL_LENGTH)

    @field_validator('question')
    @classmethod
    def _question_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('question must not be blank')
        return value.strip()

    @field_validator('sql')
    @classmethod
    def _sql_blank_is_none(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() or None if value is not None else None


class MetricViewAiContext(BaseModel):
    """Free text for an agent that queries the view, and example questions."""
    instructions: Optional[str] = Field(default=None, max_length=MAX_INSTRUCTIONS_LENGTH)
    examples: List[MetricViewExample] = Field(default_factory=list, max_length=MAX_EXAMPLES)

    @field_validator('instructions')
    @classmethod
    def _instructions_blank_is_none(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() or None if value is not None else None


class MetricViewFieldUsage(BaseModel):
    """How a dimension or measure is meant to be used."""
    desired_direction: Optional[DesiredDirection] = None
    default_aggregation: Optional[DefaultAggregation] = None
    # Time dimensions only
    default_time_granularity: Optional[TimeGranularity] = None
    # Not offered to consumers by default
    hidden: bool = False


class MetricViewFieldContextWrite(BaseModel):
    """What a PUT stores for one field: usage metadata and AI context."""
    usage: MetricViewFieldUsage = Field(default_factory=MetricViewFieldUsage)
    ai_context: MetricViewAiContext = Field(default_factory=MetricViewAiContext)


class MetricViewContextWrite(BaseModel):
    """What a PUT stores for the view itself: its AI context."""
    ai_context: MetricViewAiContext = Field(default_factory=MetricViewAiContext)


class MetricViewFieldContext(MetricViewFieldContextWrite):
    name: str
    # None for a field that is no longer in the definition (orphaned)
    kind: Optional[Literal['dimension', 'measure']] = None
    # Only a dimension that looks like a time dimension takes a default time granularity
    time_dimension: bool = False
    orphaned: bool = False
    updated_by: Optional[str] = None
    updated_at: Optional[datetime] = None


class MetricViewContext(BaseModel):
    """The metadata of a metric view: its own AI context and that of each field.

    ``fields`` lists every dimension and measure of the stored definition (empty
    metadata when none was set), then the ``orphaned`` ones: metadata whose field is
    no longer in the definition. It is kept, never attached to another field, and can
    be deleted.
    """
    asset_id: str
    ai_context: MetricViewAiContext = Field(default_factory=MetricViewAiContext)
    updated_by: Optional[str] = None
    updated_at: Optional[datetime] = None
    # False when no parsed definition is stored for the asset yet (fields can't be edited)
    definition_available: bool = True
    fields: List[MetricViewFieldContext] = Field(default_factory=list)
    orphaned: List[MetricViewFieldContext] = Field(default_factory=list)
