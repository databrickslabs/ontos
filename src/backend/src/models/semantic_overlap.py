"""API models of the KPI consistency worklist (#1263, phase 2).

As in phase 1, a candidate shows the normalized definitions and the component
differences only when the user can read both metric views in Unity Catalog;
otherwise only Ontos-level metadata (asset names, linked concepts, verdict).
Errors are coded (``CodedValueError``) and translated by the UI.
"""
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from src.models.metric_view_consistency import (
    ComponentDiff, Level, MeasureDefinition, MeasureRef, Verdict,
)

CandidateStatus = Literal['pending', 'resolved', 'distinct', 'dismissed']
DecisionAction = Literal['mark_distinct', 'dismiss', 'link_concept', 'deprecate', 'reopen']
DistinctReason = Literal['environment_copy', 'regional_variant', 'intentional_variant', 'other']
DeprecateTarget = Literal['a', 'b']


class RunRead(BaseModel):
    id: str
    kind: str
    scope: Dict[str, Any] = Field(default_factory=dict)
    status: str
    stats: Dict[str, Any] = Field(default_factory=dict)
    error_code: Optional[str] = None
    triggered_by: Optional[str] = None
    created_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class RunCreate(BaseModel):
    """Start a detection run: the whole catalog, or the pairs of one metric view asset."""
    asset_id: Optional[UUID] = None


class CandidateSide(BaseModel):
    """One measure of a candidate pair."""
    measure: MeasureRef
    # The full fingerprint digest when the pair was found
    fingerprint: Optional[str] = None
    # None unless the user can read the view
    definition: Optional[MeasureDefinition] = None


class CandidateRead(BaseModel):
    id: str
    kind: str
    verdict: Verdict
    status: CandidateStatus
    score: Optional[float] = None
    first_level: Optional[Level] = None
    a: CandidateSide
    b: CandidateSide
    # None when either definition can't be shown to the user
    differences: Optional[List[ComponentDiff]] = None
    decision_action: Optional[str] = None
    decision_reason_code: Optional[str] = None
    decision_reason: Optional[str] = None
    canonical_iri: Optional[str] = None
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None
    review_request_id: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class CandidatePage(BaseModel):
    items: List[CandidateRead] = Field(default_factory=list)
    total: int
    counts_by_status: Dict[str, int] = Field(default_factory=dict)
    last_run: Optional[RunRead] = None


class DecisionRequest(BaseModel):
    action: DecisionAction
    # mark_distinct: required. A reason code, and a text when the code is `other`
    reason_code: Optional[DistinctReason] = None
    reason: Optional[str] = Field(None, max_length=2000)
    # link_concept: the canonical concept both measures are linked to
    canonical_iri: Optional[str] = Field(None, min_length=1)
    # deprecate: which metric view asset of the pair is the duplicate
    target: Optional[DeprecateTarget] = None


class BatchDecisionRequest(DecisionRequest):
    candidate_ids: List[str] = Field(..., min_length=1, max_length=200)


class DecisionError(BaseModel):
    candidate_id: str
    code: str
    message: str
    params: Dict[str, Any] = Field(default_factory=dict)


class BatchDecisionResult(BaseModel):
    decided: List[CandidateRead] = Field(default_factory=list)
    errors: List[DecisionError] = Field(default_factory=list)
