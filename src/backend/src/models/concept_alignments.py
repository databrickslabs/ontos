"""API models for concept alignment suggestions (#2189)."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

LinkType = Literal["skos:exactMatch", "skos:closeMatch", "skos:broadMatch"]


class AlignmentSignal(BaseModel):
    name: str  # label | synonym | parent | definition | embedding
    score: Optional[float] = None
    weight: float
    informative: bool
    detail: str = ""
    # When not informative: why (no_synonyms, no_parents, no_definition, no_embedding).
    reason_code: Optional[str] = None


class AlignmentDemotion(BaseModel):
    code: (
        str  # same_name_different_definition | same_name_different_parents | low_evidence_coverage
    )
    detail: str = ""


class AlignmentSuggestionRead(BaseModel):
    source_iri: str
    target_iri: str
    target_label: str
    target_definition: str = ""
    target_collection: str
    target_collection_iri: Optional[str] = None
    target_origin: Literal["collection", "bundled"]
    link_type: LinkType
    score: float
    evidence_coverage: float
    rank_score: float
    low_evidence: bool
    signals: List[AlignmentSignal]
    demotions: List[AlignmentDemotion] = Field(default_factory=list)
    rationale: str = ""


class AlignmentDecisionRead(BaseModel):
    id: str
    source_iri: str
    target_iri: str
    # The label of the other end of the link (not of the concept the list is read from).
    target_label: Optional[str] = None
    # The other concept is not in the loaded concept list (its collection was deleted).
    concept_missing: bool = False
    decision: Literal["accepted", "rejected"]
    link_type: Optional[LinkType] = None
    score: Optional[float] = None
    evidence_coverage: Optional[float] = None
    note: Optional[str] = None
    decided_by: Optional[str] = None
    decided_at: Optional[str] = None


class AlignmentRun(BaseModel):
    """How the suggestions were produced, so the UI can say what was and wasn't used."""

    embedding_used: bool
    # Why the embedding signal was left out: embeddings_unavailable | collection_too_large
    embedding_skipped: Optional[str] = None
    # Candidates that were scored (for a collection page: summed over its concepts).
    candidates_considered: int = 0


class ConceptAlignmentResponse(BaseModel):
    concept_iri: str
    concept_label: str
    suggestions: List[AlignmentSuggestionRead]
    accepted: List[AlignmentDecisionRead] = Field(default_factory=list)
    rejected_count: int = 0
    run: AlignmentRun


class CollectionAlignmentItem(BaseModel):
    concept_iri: str
    concept_label: str
    suggestions: List[AlignmentSuggestionRead]


class CollectionAlignmentResponse(BaseModel):
    collection_iri: str
    items: List[CollectionAlignmentItem]
    concepts_total: int
    concepts_checked: int
    offset: int = 0
    run: AlignmentRun


class AcceptRequest(BaseModel):
    source_iri: str = Field(..., min_length=1)
    target_iri: str = Field(..., min_length=1)
    # The steward may pick another type than the proposed one.
    link_type: Optional[LinkType] = None


class RejectRequest(BaseModel):
    source_iri: str = Field(..., min_length=1)
    target_iri: str = Field(..., min_length=1)
    note: Optional[str] = Field(None, max_length=1000)


class ResetRequest(BaseModel):
    # Required: an empty body must not clear every rejection of every concept.
    concept_iri: str = Field(..., min_length=1)


class ResetResult(BaseModel):
    removed: int


class AlignmentError(BaseModel):
    code: str
    message: str
    params: Dict[str, Any] = Field(default_factory=dict)
