"""Shapes shared by the alignment signals, the scorer and the manager."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

# SKOS mapping predicates a suggestion can propose, in the order of the bands.
EXACT_MATCH = "skos:exactMatch"
CLOSE_MATCH = "skos:closeMatch"
BROAD_MATCH = "skos:broadMatch"
LINK_TYPES = (EXACT_MATCH, CLOSE_MATCH, BROAD_MATCH)

# Named graph holding the accepted alignments (an internal index, like urn:semantic-links).
CONCEPT_ALIGNMENT_CONTEXT = "urn:concept-alignments"

SKOS_NS = "http://www.w3.org/2004/02/skos/core#"
LINK_TYPE_IRIS: Dict[str, str] = {
    EXACT_MATCH: SKOS_NS + "exactMatch",
    CLOSE_MATCH: SKOS_NS + "closeMatch",
    BROAD_MATCH: SKOS_NS + "broadMatch",
}

SIGNAL_NAMES = ("label", "synonym", "parent", "definition", "embedding")


@dataclass
class ConceptProfile:
    """What the signals need to know about one concept."""

    iri: str
    label: str
    alt_labels: List[str] = field(default_factory=list)
    definition: str = ""
    parent_iris: List[str] = field(default_factory=list)
    parent_labels: List[str] = field(default_factory=list)
    context: str = ""
    kind: str = "concept"  # concept | property
    status: Optional[str] = None


@dataclass
class SignalResult:
    """One signal for one pair. ``score`` is None when the signal cannot apply
    to the pair (``reason`` says why); it is then left out of the overall score."""

    name: str
    score: Optional[float]
    weight: float
    detail: str = ""
    reason: str = ""  # not-informative code, e.g. "no_synonyms", "no_parents"

    @property
    def informative(self) -> bool:
        return self.score is not None


@dataclass
class Demotion:
    code: str
    detail: str = ""


@dataclass
class AlignmentSuggestion:
    source_iri: str
    target_iri: str
    target_label: str
    target_definition: str
    target_context: str
    target_origin: str  # collection | bundled
    link_type: str
    score: float  # informative score over the signals that apply
    evidence_coverage: float  # share of the signal weight that applied
    rank_score: float
    low_evidence: bool
    signals: List[SignalResult]
    demotions: List[Demotion] = field(default_factory=list)
    rationale: str = ""
