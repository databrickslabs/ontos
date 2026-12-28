"""Candidate generation + scoring over an in-memory list of concept profiles."""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .scoring import BROAD_MIN, classify
from .signals import all_signals, lexical_prefilter_score, name_keys_of, tokens_of
from .types import AlignmentSuggestion, ConceptProfile

LEXICAL_CANDIDATES = 60  # best lexical matches kept for full scoring
MAX_POSTING = 3000  # a word shared by more concepts than this recalls nothing on its own
DEFAULT_LIMIT = 10
# Lifecycle states of a concept that is on its way out, or a concept version a newer one
# replaced (``superseded``): never offered, nor accepted, as a target.
INACTIVE_STATUSES = frozenset({"retired", "deprecated", "archived", "superseded"})


class AlignmentEngine:
    def __init__(self, profiles: Sequence[ConceptProfile]):
        self.profiles: List[ConceptProfile] = list(profiles)
        self.by_iri: Dict[str, ConceptProfile] = {p.iri: p for p in self.profiles}
        self._index: Dict[str, List[int]] = defaultdict(list)
        # The whole name (label or synonym, words joined): the same name always recalls, however
        # common or short its words are ("ID", "Account" in a vocabulary of thousands).
        self._names: Dict[str, List[int]] = defaultdict(list)
        for i, p in enumerate(self.profiles):
            for token in set(tokens_of(p)):
                self._index[token].append(i)
            for key in set(name_keys_of(p)):
                self._names[key].append(i)

    @staticmethod
    def ineligible_target(source: ConceptProfile, target: ConceptProfile) -> Optional[str]:
        """Why ``target`` can never be linked to ``source`` (an error code), or None. Checked for
        suggestions and again for a direct accept."""
        if target.kind != source.kind:
            return "target_kind_mismatch"
        if target.status in INACTIVE_STATUSES:
            return "target_inactive"
        return None

    @staticmethod
    def is_candidate(
        source: ConceptProfile,
        target: ConceptProfile,
        *,
        excluded_pairs: Optional[Set[Tuple[str, str]]] = None,
        include_same_collection: bool = False,
    ) -> bool:
        """Whether ``target`` may be suggested for ``source`` at all (before any scoring)."""
        if target.iri == source.iri or AlignmentEngine.ineligible_target(source, target):
            return False
        if not include_same_collection and target.context == source.context:
            return False
        excluded = excluded_pairs or ()
        return (source.iri, target.iri) not in excluded and (target.iri, source.iri) not in excluded

    def lexical_candidates(
        self,
        source: ConceptProfile,
        eligible: Callable[[ConceptProfile], bool] = lambda p: True,
    ) -> List[ConceptProfile]:
        """The best lexical matches among the eligible targets. Ineligible ones (same collection,
        decided, retired, ...) are dropped before the cut, so they never take a place."""
        hits: Set[int] = set()
        common: List[List[int]] = []
        for token in set(tokens_of(source)):
            posting = self._index.get(token, [])
            if len(posting) <= MAX_POSTING:
                hits.update(posting)
            else:
                common.append(posting)
        # Words too common to recall alone still recall together: the concepts that share two
        # of them ("Customer" and "Account" for "Customer Bank Account").
        if len(common) >= 2:
            sets = [set(p) for p in common]
            for a, b in combinations(sets, 2):
                both = a & b
                if len(both) <= MAX_POSTING:
                    hits.update(both)
        for key in set(name_keys_of(source)):
            hits.update(self._names.get(key, []))
        scored = [
            (lexical_prefilter_score(source, self.profiles[i]), i)
            for i in hits
            if eligible(self.profiles[i])
        ]
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [self.profiles[i] for s, i in scored[:LEXICAL_CANDIDATES] if s > 0.0]

    def suggest(self, source: ConceptProfile, **kwargs) -> List[AlignmentSuggestion]:
        return self.suggest_scored(source, **kwargs)[0]

    def suggest_scored(
        self,
        source: ConceptProfile,
        *,
        embedding_similarities: Optional[Dict[str, float]] = None,
        excluded_pairs: Optional[Set[Tuple[str, str]]] = None,
        include_same_collection: bool = False,
        origin_of: Callable[[str], str] = lambda ctx: "collection",
        limit: int = DEFAULT_LIMIT,
        min_score: float = BROAD_MIN,
    ) -> Tuple[List[AlignmentSuggestion], int]:
        """(the suggestions, best first and cut to ``limit``; how many candidates were scored)."""
        sims = embedding_similarities or {}

        def eligible(tgt: ConceptProfile) -> bool:
            return self.is_candidate(
                source,
                tgt,
                excluded_pairs=excluded_pairs,
                include_same_collection=include_same_collection,
            )

        pool: Dict[str, ConceptProfile] = {
            c.iri: c for c in self.lexical_candidates(source, eligible)
        }
        for iri in sims:
            tgt = self.by_iri.get(iri)
            if tgt is not None and eligible(tgt):
                pool.setdefault(iri, tgt)

        out: List[AlignmentSuggestion] = []
        for tgt in pool.values():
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
        return out[: max(1, limit)], len(pool)


def profiles_from_concepts(
    concepts: Iterable,
    skip_contexts: Iterable[str] = (),
    alt_labels: Optional[Dict[str, List[str]]] = None,
    contexts: Optional[Dict[Tuple[str, str], str]] = None,
) -> List[ConceptProfile]:
    """ConceptProfile list from the cached ``OntologyConcept`` list of the semantic models
    manager (the same data concept search serves). That list does not carry skos:altLabel,
    so ``alt_labels`` (IRI -> labels) adds them; nor the full name of a concept's graph, so
    ``contexts`` ((IRI, source_context) -> graph name) gives it (else the short key is kept)."""
    extra = alt_labels or {}
    graph_of = contexts or {}
    skip = set(skip_contexts)
    concepts = list(concepts)
    labels = {c.iri: (c.label or c.iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]) for c in concepts}
    out: List[ConceptProfile] = []
    for c in concepts:
        ctx = graph_of.get((c.iri, c.source_context or "")) or c.source_context or ""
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
