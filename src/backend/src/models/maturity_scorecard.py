"""Response models of the maturity scorecard of table and view assets."""
from typing import List, Optional

from pydantic import BaseModel, Field


class ScorecardLevelCount(BaseModel):
    level_order: int
    name: str
    color: Optional[str] = None
    count: int = 0


class ScorecardCounts(BaseModel):
    """The numbers of one scope: the whole filter, or one group of a breakdown."""
    total: int = 0
    # Latest snapshot taken with levels defined
    evaluated: int = 0
    # No snapshot (or none taken with levels): not "below the first level"
    never_evaluated: int = 0
    # Evaluated, no level reached
    below_first_level: int = 0
    at_or_above_first_level: int = 0
    # of ``total``, so never evaluated assets weigh against it; null when total is 0
    pct_at_or_above_first_level: Optional[float] = None
    levels: List[ScorecardLevelCount] = Field(default_factory=list)


class ScorecardGroup(ScorecardCounts):
    # domain id, catalog, or ``catalog.schema``; null = no domain / location unknown
    key: Optional[str] = None
    label: Optional[str] = None


class ScorecardFailingGate(BaseModel):
    policy_id: Optional[str] = None
    name: str
    level_order: int
    level_name: Optional[str] = None
    # Assets whose next level has this required gate evaluated and failed
    failing_assets: int = 0
    # Assets whose next level has it, but the gate could not be evaluated
    not_evaluated_assets: int = 0


class MaturityScorecard(ScorecardCounts):
    has_levels: bool = True
    group_by: Optional[str] = None
    groups: List[ScorecardGroup] = Field(default_factory=list)
    group_total: int = 0
    top_failing_gates: List[ScorecardFailingGate] = Field(default_factory=list)
