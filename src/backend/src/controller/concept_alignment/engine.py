"""Candidate generation + scoring over an in-memory list of concept profiles."""

from __future__ import annotations

from collections import defaultdict
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .scoring import BROAD_MIN, classify
from .signals import all_signals, lexical_prefilter_score, tokens_of
from .types import AlignmentSuggestion, ConceptProfile

LEXICAL_CANDIDATES = 60  # best lexical matches kept for full scoring
MAX_POSTING = 3000  # a word shared by more concepts than this recalls nothing useful
DEFAULT_LIMIT = 10


class AlignmentEngine:
    def __init__(self, profiles: Sequence[ConceptProfile]):
        self.profiles: List[ConceptProfile] = list(profiles)
        self.by_iri: Dict[str, ConceptProfile] = {p.iri: p for p in self.profiles}
        self._index: Dict[str, List[int]] = defaultdict(list)
        for i, p in enumerate(self.profiles):
            for token in set(tokens_of(p)):
                self._index[token].append(i)

    def lexical_candidates(self, source: ConceptProfile) -> List[ConceptProfile]:
        hits: Set[int] = set()
        for token in set(tokens_of(source)):
            posting = self._index.get(token, [])
            if len(posting) <= MAX_POSTING:
                hits.update(posting)
        scored = [(lexical_prefilter_score(source, self.profiles[i]), i) for i in hits]
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [self.profiles[i] for s, i in scored[:LEXICAL_CANDIDATES] if s > 0.0]

    def suggest(
        self,
        source: ConceptProfile,
        *,
        embedding_similarities: Optional[Dict[str, float]] = None,
        excluded_pairs: Optional[Set[Tuple[str, str]]] = None,
        include_same_collection: bool = False,
        origin_of: Callable[[str], str] = lambda ctx: "collection",
        limit: int = DEFAULT_LIMIT,
        min_score: float = BROAD_MIN,
    ) -> List[AlignmentSuggestion]:
        sims = embedding_similarities or {}
        excluded = excluded_pairs or set()
        pool: Dict[str, ConceptProfile] = {c.iri: c for c in self.lexical_candidates(source)}
        for iri in sims:
            if iri in self.by_iri:
                pool.setdefault(iri, self.by_iri[iri])

        out: List[AlignmentSuggestion] = []
        for tgt in pool.values():
            if tgt.iri == source.iri or tgt.kind != source.kind:
                continue
            if tgt.status in ("retired",):
                continue
            if not include_same_collection and tgt.context == source.context:
                continue
            if (source.iri, tgt.iri) in excluded or (tgt.iri, source.iri) in excluded:
                continue
            signals = all_signals(source, tgt, sims.get(tgt.iri))
            verdict = classify(source, tgt, signals, min_score=min_score)
            if verdict is None:
                continue
            out.append(
                AlignmentSuggestion(
                    source_iri=source.iri,
                    target_iri=tgt.iri,
                    target_label=tgt.label,
                    target_definition=tgt.definition,
                    target_context=tgt.context,
                    target_origin=origin_of(tgt.context),
                    link_type=verdict["link_type"],
                    score=verdict["score"],
                    evidence_coverage=verdict["evidence_coverage"],
                    rank_score=verdict["rank_score"],
                    low_evidence=verdict["low_evidence"],
                    signals=signals,
                    demotions=verdict["demotions"],
                    rationale=verdict["broader_hint"] or "",
                )
            )
        out.sort(key=lambda s: (-s.rank_score, s.target_label.lower(), s.target_iri))
        return out[: max(1, limit)]


def profiles_from_concepts(
    concepts: Iterable,
    skip_contexts: Iterable[str] = (),
    alt_labels: Optional[Dict[str, List[str]]] = None,
) -> List[ConceptProfile]:
    """ConceptProfile list from the cached ``OntologyConcept`` list of the semantic models
    manager (the same data concept search serves). That list does not carry skos:altLabel,
    so ``alt_labels`` (IRI -> labels) adds them."""
    extra = alt_labels or {}
    skip = set(skip_contexts)
    concepts = list(concepts)
    labels = {c.iri: (c.label or c.iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]) for c in concepts}
    out: List[ConceptProfile] = []
    for c in concepts:
        ctx = c.source_context or ""
        if ctx in skip or c.concept_type == "individual":
            continue
        status = getattr(c.status, "value", c.status)
        out.append(
            ConceptProfile(
                iri=c.iri,
                label=labels[c.iri],
                alt_labels=sorted(
                    {
                        s.strip()
                        for s in [*(c.synonyms or []), *extra.get(c.iri, [])]
                        if s and s.strip() and s.strip() != labels[c.iri]
                    }
                ),
                definition=c.comment or "",
                parent_iris=list(c.parent_concepts or []),
                parent_labels=[labels[p] for p in (c.parent_concepts or []) if p in labels],
                context=ctx,
                kind="property" if c.concept_type == "property" else "concept",
                status=status,
            )
        )
    return out
