"""API models for Metadata Generation (Generation Runs and Description Suggestions)."""

import re
from datetime import datetime
from enum import Enum
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

_ENDPOINT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class GenerationRunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    # Job finished; its results are being loaded into suggestions
    INGESTING = "ingesting"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_RUN_STATUSES = {
    GenerationRunStatus.COMPLETED.value,
    GenerationRunStatus.FAILED.value,
    GenerationRunStatus.CANCELLED.value,
}


class SuggestionStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    APPLIED = "applied"
    CONFLICT = "conflict"
    NOT_APPLICABLE = "not_applicable"
    SUPERSEDED = "superseded"


class CommentStyle(str, Enum):
    CONCISE = "concise"
    STANDARD = "standard"
    DETAILED = "detailed"


class SelectionItem(BaseModel):
    """One picked UC object; a catalog or schema stands for all its tables."""
    type: Literal["catalog", "schema", "table"]
    fqn: str = Field(..., min_length=1)


class StartRunRequest(BaseModel):
    selection: List[SelectionItem] = Field(..., min_length=1)
    comment_style: CommentStyle = CommentStyle.STANDARD
    # Serving endpoint; defaults to the app's LLM_ENDPOINT
    model: Optional[str] = None
    regenerate_existing: bool = False
    # Send sample rows to the LLM; only allowed when the admin setting permits it
    allow_data: bool = False
    auto_submit: bool = False
    # Reviewer of the auto-submitted review; defaults to a Data Steward
    reviewer_email: Optional[EmailStr] = None


class MetadataGenerationSettings(BaseModel):
    """Admin settings of the feature (GET/PUT /settings)."""
    # At most what fits the job's table-list parameter: MAX_TABLES_PER_RUN (199) in
    # metadata_generation_manager; a higher value is refused with a coded error
    max_tables_per_run: int = Field(199, ge=1)
    max_active_runs_per_user: int = Field(1, ge=1, le=20)
    # Whether runs may send sample rows (and column min/max values) to the LLM
    allow_data_sampling: bool = False
    sample_size: int = Field(5, ge=1, le=50)
    # Column statistics (null and distinct counts, lengths), tags and constraints;
    # off means the LLM sees only names, types and existing comments
    send_column_metadata: bool = True
    # Serving endpoints runs may use besides the app's default LLM endpoint
    allowed_endpoints: List[str] = Field(default_factory=list, max_length=50)

    @field_validator("allowed_endpoints")
    @classmethod
    def _clean_endpoints(cls, value: List[str]) -> List[str]:
        cleaned: List[str] = []
        for name in value:
            name = name.strip()
            if not name:
                continue
            if len(name) > 200 or not _ENDPOINT_NAME.fullmatch(name):
                raise ValueError(f"'{name}' is not a valid serving endpoint name")
            if name not in cleaned:
                cleaned.append(name)
        return cleaned


class MetadataGenerationSettingsResponse(MetadataGenerationSettings):
    # The highest max_tables_per_run that may be saved (MAX_TABLES_PER_RUN)
    max_tables_per_run_limit: int
    default_endpoint: str
    # Endpoints a run can pick, the default first
    endpoints: List[str]


class StartRunResponse(BaseModel):
    run_id: str
    status: GenerationRunStatus


class SuggestionCounts(BaseModel):
    pending: int = 0
    accepted: int = 0
    rejected: int = 0
    applied: int = 0
    conflict: int = 0
    not_applicable: int = 0
    superseded: int = 0


class GenerationRunSummary(BaseModel):
    run_id: str
    user_id: str
    status: GenerationRunStatus
    progress_message: Optional[str] = None
    # Translated by the UI; progress_message and error are the English fallback
    progress_code: Optional[str] = None
    error: Optional[str] = None
    error_code: Optional[str] = None
    error_params: Optional[Dict] = None
    selection: List[SelectionItem]
    options: Dict = Field(default_factory=dict)
    job_run_id: Optional[str] = None
    suggestion_count: int = 0
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class DescriptionSuggestion(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    kind: str
    object_type: str
    table_fqn: str
    column_name: Optional[str] = None
    base_text: Optional[str] = None
    proposed_text: str
    edited_text: Optional[str] = None
    status: SuggestionStatus
    review_request_id: Optional[str] = None
    reviewed_asset_id: Optional[str] = None
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None
    review_comment: Optional[str] = None
    applied_by: Optional[str] = None
    applied_at: Optional[datetime] = None
    applied_text: Optional[str] = None
    error: Optional[str] = None


class GenerationRunDetail(GenerationRunSummary):
    counts: SuggestionCounts = Field(default_factory=SuggestionCounts)
    # Pending suggestions that can be submitted for review
    unsubmitted: int = 0
    # Asset Reviews holding the run's suggestions
    review_request_ids: List[str] = Field(default_factory=list)
    # Accepted suggestions in approved reviews, ready to be applied to UC
    applicable: int = 0


class RunListResponse(BaseModel):
    runs: List[GenerationRunSummary]


class SuggestionListResponse(BaseModel):
    suggestions: List[DescriptionSuggestion]
    total: int


class SubmitReviewRequest(BaseModel):
    """POST /runs/{run_id}/review: put the run's pending suggestions up for review."""
    # Defaults to a Data Steward other than the requester
    reviewer_email: Optional[EmailStr] = None
    notes: Optional[str] = Field(None, max_length=2000)


class SubmitReviewResponse(BaseModel):
    run_id: str
    review_request_id: str
    reviewer_email: str
    suggestion_count: int


class SuggestionDecision(BaseModel):
    """A reviewer's decision on one Description Suggestion.

    ``accept`` approves it (with ``edited_text`` if the reviewer changed the
    description), ``reject`` closes it, ``clarify`` sends it back to pending
    so it can be regenerated or put up for review again.
    """
    id: str
    decision: Literal["accept", "reject", "clarify"]
    edited_text: Optional[str] = Field(None, max_length=10000)
    comment: Optional[str] = Field(None, max_length=2000)


class SuggestionDecisionBatch(BaseModel):
    decisions: List[SuggestionDecision] = Field(..., min_length=1, max_length=1000)


class SuggestionDecisionResult(BaseModel):
    accepted: int = 0
    rejected: int = 0
    clarify: int = 0
    skipped: int = 0
    errors: List[str] = Field(default_factory=list)


class ApplyRequest(BaseModel):
    """POST /runs/{run_id}/apply: write accepted, approved suggestions to UC.

    ``force`` (feature admins only) also applies Conflicts, overwriting the
    description that changed in UC since generation.
    """
    force: bool = False
    # Limit to these suggestions; defaults to all the run's applicable ones
    suggestion_ids: Optional[List[str]] = Field(None, max_length=5000)


class ApplyResult(BaseModel):
    applied: int = 0
    conflict: int = 0
    not_applicable: int = 0
    failed: int = 0
    errors: List[str] = Field(default_factory=list)

    @property
    def total(self) -> int:
        return self.applied + self.conflict + self.not_applicable + self.failed
