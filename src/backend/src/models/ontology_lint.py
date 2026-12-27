"""API models for the ontology lint (quality checks of a semantic model)."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

FindingState = Literal["open", "accepted", "dismissed"]


class LintFindingApi(BaseModel):
    rule_id: str
    severity: Literal["error", "warning", "info"]
    iri: str
    # Display name of the IRI (its label, else its local name).
    name: str
    # The UI translates ``message_code`` with ``params``; ``message`` is the English fallback.
    message_code: str
    message: str
    params: Dict[str, Any] = Field(default_factory=dict)
    fix_code: str
    state: FindingState = "open"
    note: Optional[str] = None
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None


class LintSummary(BaseModel):
    # Open findings.
    open: int = 0
    by_severity: Dict[str, int] = Field(default_factory=dict)
    by_rule: Dict[str, int] = Field(default_factory=dict)
    accepted: int = 0
    dismissed: int = 0


class LintResult(BaseModel):
    collection_iri: str
    collection_label: Optional[str] = None
    # An imported industry or standard vocabulary: not linted unless asked.
    third_party: bool = False
    excluded: bool = False
    # A third-party vocabulary over the size limit is not linted even when
    # asked: ``triples`` is its size, ``max_triples`` the limit.
    too_large: bool = False
    triples: Optional[int] = None
    max_triples: Optional[int] = None
    findings: List[LintFindingApi] = Field(default_factory=list)
    summary: LintSummary = Field(default_factory=LintSummary)


class LintDecisionRequest(BaseModel):
    collection_iri: str = Field(..., min_length=1)
    rule_id: str = Field(..., min_length=1)
    iri: str = Field(..., min_length=1)
    # A plain string checked by the manager, so an unknown action gets the coded
    # 400 ``unknown_lint_action`` rather than an uncoded 422.
    action: str = Field(..., json_schema_extra={"enum": ["accept", "dismiss", "reopen"]})
    note: Optional[str] = Field(default=None, max_length=1000)


class LintDecisionResponse(BaseModel):
    collection_iri: str
    rule_id: str
    iri: str
    state: FindingState
    note: Optional[str] = None
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None
