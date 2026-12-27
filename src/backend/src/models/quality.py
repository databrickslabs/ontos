from __future__ import annotations
from typing import Dict, List, Optional
from uuid import UUID
from datetime import datetime

from pydantic import BaseModel, Field


QUALITY_DIMENSIONS = ("accuracy", "completeness", "conformity", "consistency", "coverage", "timeliness", "uniqueness", "other")
QUALITY_SOURCES = ("manual", "dbt", "dqx", "great_expectations", "soda", "external")

_DIM_PATTERN = r"^(" + "|".join(QUALITY_DIMENSIONS) + r")$"
_SRC_PATTERN = r"^(" + "|".join(QUALITY_SOURCES) + r")$"
_ENTITY_PATTERN = r"^(data_domain|data_product|data_contract|asset)$"


class QualityItemBase(BaseModel):
    entity_id: str
    entity_type: str = Field(..., pattern=_ENTITY_PATTERN)
    title: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = Field(None, max_length=2000)
    dimension: str = Field(..., pattern=_DIM_PATTERN)
    source: str = Field("manual", pattern=_SRC_PATTERN)
    score_percent: float = Field(..., ge=0.0, le=100.0)
    checks_passed: Optional[int] = Field(None, ge=0)
    checks_total: Optional[int] = Field(None, ge=0)
    measured_at: Optional[datetime] = None
    # The rule and the column measured (#898): a rule's measurement gets its column
    check_id: Optional[str] = Field(None, max_length=128)
    property_id: Optional[str] = Field(None, max_length=128)
    # The source's run (#1102): a re-post of the run changes nothing, a newer run
    # updates the measurement in place (unless the source keeps history)
    external_run_id: Optional[str] = Field(None, min_length=1, max_length=255)


class QualityItemCreate(QualityItemBase):
    pass


class QualityItemUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = Field(None, max_length=2000)
    dimension: Optional[str] = Field(None, pattern=_DIM_PATTERN)
    source: Optional[str] = Field(None, pattern=_SRC_PATTERN)
    score_percent: Optional[float] = Field(None, ge=0.0, le=100.0)
    checks_passed: Optional[int] = Field(None, ge=0)
    checks_total: Optional[int] = Field(None, ge=0)
    measured_at: Optional[datetime] = None
    # Sent (also as null) to change the links; a rule's column follows the rule
    check_id: Optional[str] = Field(None, max_length=128)
    property_id: Optional[str] = Field(None, max_length=128)


class QualityItem(QualityItemBase):
    id: UUID
    # Read-only (#898): the rule's fingerprint when measured, the names linked now
    check_fingerprint: Optional[str] = None
    check_name: Optional[str] = None
    property_name: Optional[str] = None
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True
    }


class QualitySummary(BaseModel):
    overall_score_percent: float
    items_count: int
    by_dimension: Dict[str, float]
    by_source: Dict[str, float]
    measured_at: Optional[datetime] = None
    # The source of the latest measurement (an asset's last DQ run, #2125)
    measured_source: Optional[str] = None


class CheckResult(BaseModel):
    """One rule's result in a run (#898): the rule by row id or fingerprint, and
    a score, a pass/total count, or passed."""

    check_id: Optional[str] = Field(None, max_length=128)
    fingerprint: Optional[str] = Field(None, max_length=64)
    score_percent: Optional[float] = Field(None, ge=0.0, le=100.0)
    checks_passed: Optional[int] = Field(None, ge=0)
    checks_total: Optional[int] = Field(None, ge=0)
    passed: Optional[bool] = None
    dimension: Optional[str] = Field(None, pattern=_DIM_PATTERN)
    title: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = Field(None, max_length=2000)


class QualityRunResults(BaseModel):
    """A run's results for a contract's rules: one measurement per rule."""

    source: str = Field("external", pattern=_SRC_PATTERN)
    measured_at: Optional[datetime] = None
    # The run (#1102): posting it again changes nothing
    external_run_id: Optional[str] = Field(None, min_length=1, max_length=255)
    results: List[CheckResult] = Field(..., min_length=1, max_length=1000)
