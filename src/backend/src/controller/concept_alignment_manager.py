"""Concept alignment suggestions (#2189): orchestration over the semantic models manager
(concepts of every loaded collection and bundled ontology), the search embeddings (#1096,
when on) and the decisions table.

Nothing is written without an explicit accept: suggestions are computed on demand and
not stored; accept writes the typed SKOS link, reject is remembered.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

from rdflib import RDF, URIRef
from rdflib.namespace import SKOS
from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.common.search_embeddings import embedding_text
from src.controller.concept_alignment.engine import (
    LEXICAL_CANDIDATES,
    AlignmentEngine,
    profiles_from_concepts,
)
from src.controller.concept_alignment.scoring import classify, shown_score
from src.controller.concept_alignment.signals import all_signals
from src.controller.concept_alignment.types import (
    CONCEPT_ALIGNMENT_CONTEXT,
    LINK_TYPE_IRIS,
    LINK_TYPES,
    AlignmentSuggestion,
    ConceptProfile,
    SignalResult,
)
from src.controller.term_mapping.concept_source import INTERNAL_BLOCKED_CONTEXTS
from src.models.concept_alignments import (
    AlignmentDecisionRead,
    AlignmentDemotion,
    AlignmentRun,
    AlignmentSignal,
    AlignmentSuggestionRead,
    CollectionAlignmentItem,
    CollectionAlignmentResponse,
    ConceptAlignmentResponse,
)
from src.repositories.concept_alignments_repository import (
    ACCEPTED,
    REJECTED,
    concept_alignments_repo,
)
from src.repositories.rdf_triples_repository import rdf_triples_repo

logger = get_logger(__name__)

EMBEDDING_CANDIDATES = 100
# One query embedding per concept: a collection run uses the embedding signal only up to this size.
EMBEDDING_COLLECTION_MAX = 50
COLLECTION_PAGE = 100  # also the largest page a request may ask for
SUGGESTIONS_PER_CONCEPT = 10
# The candidate pool is at most the lexical candidates plus the embedding ones: a limit this high
# returns every suggestion that was scored (for a caller that filters before it cuts).
ALL_SUGGESTIONS = LEXICAL_CANDIDATES + EMBEDDING_CANDIDATES
SEARCH_TYPE = "glossary-term"
SEARCH_FEATURE = "semantic-models"
TAXONOMY_PREFIX = "urn:taxonomy:"


class AlignmentError(Exception):
    """A coded failure the route turns into a translated message (code + params)."""

    def __init__(
        self, code: str, message: str, params: Optional[Dict[str, Any]] = None, status: int = 422
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.params = params or {}
        self.status = status


def _signal_out(s: SignalResult) -> AlignmentSignal:
    return AlignmentSignal(
        name=s.name,
        score=s.score,
        weight=s.weight,
        informative=s.informative,
        detail=s.detail if s.informative else "",
        reason_code=s.reason or None,
    )


def _suggestion_out(
    s: AlignmentSuggestion, collections: Dict[str, Dict[str, str]]
) -> AlignmentSuggestionRead:
    coll = collections.get(s.target_context) or {}
    return AlignmentSuggestionRead(
        source_iri=s.source_iri,
        target_iri=s.target_iri,
        target_label=s.target_label,
        target_definition=s.target_definition,
        target_collection=coll.get("label") or s.target_context,
        target_collection_iri=coll.get("iri"),
        target_origin=s.target_origin,
        link_type=s.link_type,
        score=s.score,
        evidence_coverage=s.evidence_coverage,
        rank_score=s.rank_score,
        low_evidence=s.low_evidence,
        signals=[_signal_out(x) for x in s.signals],
        demotions=[AlignmentDemotion(code=d.code, detail=d.detail) for d in s.demotions],
        rationale=s.rationale,
    )


class _Snapshot(NamedTuple):
    """What a request reads besides the decisions, rebuilt only with the concept list."""

    engine: AlignmentEngine
    collections: Dict[str, Dict[str, str]]  # collection key -> {iri, label}
    bundled: Set[str]  # names of the bundled ontologies


class ConceptAlignmentManager:
    # Profiles, collections and bundled names are rebuilt only when the semantic models
    # manager's concept list changes (a collection rename or delete invalidates it too).
    _cache_lock = threading.Lock()
    _cache: Optional[Tuple[Any, _Snapshot]] = None

    def __init__(self, db: Session, semantic_models_manager: Any, search_manager: Any = None):
        self._db = db
        self._smm = semantic_models_manager
        self._search = search_manager

    # -- profiles -----------------------------------------------------------------

    def _engine(self) -> AlignmentEngine:
        return self._snapshot().engine

    def _snapshot(self) -> _Snapshot:
        # Read the cache key first: a rebuild between the two reads can then only make the key
        # older than the data, never newer (the engine would be rebuilt on the next call).
        concepts = getattr(self._smm, "_cached_concepts", None)
        grouped = self._smm.get_grouped_concepts()
        with ConceptAlignmentManager._cache_lock:
            cached = ConceptAlignmentManager._cache
            if concepts is not None and cached is not None and cached[0] is concepts:
                return cached[1]
        flat = [c for group in grouped.values() for c in group]
        # A profile's context is the full graph name of its collection ("urn:glossary:finance"),
        # so a user collection whose short key equals an internal or bundled one's is not taken
        # for it. The short keys only apply to a concept whose graph could not be resolved.
        skip = set(INTERNAL_BLOCKED_CONTEXTS) | {
            k
            for k in (self._smm._extract_source_context(c) for c in INTERNAL_BLOCKED_CONTEXTS)
            if k
        }
        engine = AlignmentEngine(
            profiles_from_concepts(
                flat,
                skip_contexts=skip,
                alt_labels=self._alt_labels(),
                contexts=self._context_names(flat),
            )
        )
        snapshot = _Snapshot(engine, self._collections(), set(self._smm.bundled_taxonomy_names()))
        if concepts is not None:
            with ConceptAlignmentManager._cache_lock:
                ConceptAlignmentManager._cache = (concepts, snapshot)
        return snapshot

    def _alt_labels(self) -> Dict[str, List[str]]:
        """skos:altLabel of every concept (the concept list does not carry them)."""
        out: Dict[str, List[str]] = {}
        try:
            for subj, label in self._smm._graph.subject_objects(SKOS.altLabel):
                out.setdefault(str(subj), []).append(str(label))
        except Exception:
            logger.warning("Could not read synonyms for concept alignment", exc_info=True)
        return out

    def _context_names(self, concepts: List[Any]) -> Dict[Tuple[str, str], str]:
        """(concept IRI, short key) -> the full name of the graph it is defined in.

        The concept list only carries the short key of a concept's graph (the name after
        ``urn:<kind>:``), and graphs of different kinds can share it ("urn:glossary:x" and
        "urn:taxonomy:x"). A key held by one graph names it; for a shared key, the graph that
        types the concept does. A concept whose graph is not found keeps its short key."""
        by_key: Dict[str, List[str]] = {}
        graph = self._smm._graph
        try:
            for g in graph.contexts():
                name = str(g.identifier)
                key = self._smm._extract_source_context(name)
                if key:
                    by_key.setdefault(key, []).append(name)
        except Exception:
            logger.warning("Could not list the graphs for concept alignment", exc_info=True)
        out: Dict[Tuple[str, str], str] = {}
        for c in concepts:
            key = c.source_context or ""
            names = by_key.get(key, [])
            if len(names) == 1:
                out[(c.iri, key)] = names[0]
            elif names:
                subject = URIRef(c.iri)
                out[(c.iri, key)] = next(
                    (
                        n
                        for n in sorted(names)
                        if (subject, RDF.type, None) in graph.get_context(URIRef(n))
                    ),
                    key,
                )
        return out

    def _context_key(self, collection_iri: str) -> str:
        return self._smm._extract_source_context(collection_iri) or collection_iri.split(":")[-1]

    def _collections(self) -> Dict[str, Dict[str, str]]:
        """Collection IRI -> {iri, label}, for naming the collection of a suggestion. A short key
        held by one collection only is also a key (for a concept whose graph was not resolved)."""
        out: Dict[str, Dict[str, str]] = {}
        by_key: Dict[str, List[Dict[str, str]]] = {}
        try:
            for c in self._smm.get_collections():
                iri = c.get("iri")
                if iri:
                    info = {"iri": iri, "label": c.get("label") or iri}
                    out[iri] = info
                    by_key.setdefault(self._context_key(iri), []).append(info)
        except Exception:
            logger.warning("Could not list collections for concept alignment", exc_info=True)
        for key, infos in by_key.items():
            if len(infos) == 1:
                out.setdefault(key, infos[0])
        return out

    @staticmethod
    def _origin_of(snapshot: _Snapshot):
        """Bundled for a concept of a bundled ontology's own graph (``urn:taxonomy:<name>``)."""

        def origin(context: str) -> str:
            iri = (snapshot.collections.get(context) or {}).get("iri") or context
            name = iri[len(TAXONOMY_PREFIX) :] if iri.startswith(TAXONOMY_PREFIX) else None
            return "bundled" if name in snapshot.bundled else "collection"

        return origin

    def _source(self, engine: AlignmentEngine, iri: str) -> ConceptProfile:
        profile = engine.by_iri.get(iri)
        if profile is None:
            raise AlignmentError("concept_not_found", "Concept not found", {"iri": iri}, 404)
        return profile

    # -- embeddings ---------------------------------------------------------------

    def _embedding_similarities(self, source: ConceptProfile) -> Dict[str, float]:
        """Cosine similarity of the concepts whose search embedding is nearest the source's text.
        Empty when semantic search is off, no vectors exist yet, or the endpoint fails."""
        backend = getattr(self._search, "backend", None)
        if backend is None or not getattr(backend, "semantic_enabled", False):
            return {}
        query = embedding_text(source.label, source.definition, ", ".join(source.alt_labels))
        try:
            ranked = backend.vector_rank(
                query,
                type_filter=SEARCH_TYPE,
                allowed_features=[SEARCH_FEATURE],
                limit=EMBEDDING_CANDIDATES,
            )
        except Exception:
            logger.warning("Embedding lookup for concept alignment failed", exc_info=True)
            return {}
        prefix = f"{SEARCH_TYPE}::"
        return {i[len(prefix) :]: float(sim) for i, sim in ranked if i.startswith(prefix)}

    # -- suggestions --------------------------------------------------------------

    def suggest_for_concept(
        self,
        concept_iri: str,
        *,
        limit: int = SUGGESTIONS_PER_CONCEPT,
        include_same_collection: bool = False,
        use_embeddings: bool = True,
    ) -> ConceptAlignmentResponse:
        snapshot = self._snapshot()
        engine, collections = snapshot.engine, snapshot.collections
        source = self._source(engine, concept_iri)
        sims = self._embedding_similarities(source) if use_embeddings else {}
        decided = concept_alignments_repo.decided_pairs(self._db, [concept_iri])
        found, scored = engine.suggest_scored(
            source,
            embedding_similarities=sims,
            excluded_pairs=decided,
            include_same_collection=include_same_collection,
            origin_of=self._origin_of(snapshot),
            limit=limit,
        )
        accepted = concept_alignments_repo.list_for_concept(self._db, concept_iri, ACCEPTED)
        rejected = concept_alignments_repo.list_for_concept(self._db, concept_iri, REJECTED)
        skipped = (
            None if sims else ("embeddings_unavailable" if use_embeddings else "not_requested")
        )
        return ConceptAlignmentResponse(
            concept_iri=concept_iri,
            concept_label=source.label,
            suggestions=[_suggestion_out(s, collections) for s in found],
            accepted=[self._decision_out(engine, d, relative_to=concept_iri) for d in accepted],
            rejected_count=len(rejected),
            run=AlignmentRun(
                embedding_used=bool(sims),
                embedding_skipped=skipped,
                candidates_considered=scored,
            ),
        )

    def suggest_for_collection(
        self,
        collection_iri: str,
        *,
        offset: int = 0,
        limit: int = COLLECTION_PAGE,
        per_concept: int = 3,
        include_same_collection: bool = False,
    ) -> CollectionAlignmentResponse:
        snapshot = self._snapshot()
        engine, collections = snapshot.engine, snapshot.collections
        # A profile's context is the collection IRI (its short key only when it was not resolved)
        names = {collection_iri, self._context_key(collection_iri)}
        members = sorted(
            (p for p in engine.profiles if p.context in names),
            key=lambda p: (p.label.lower(), p.iri),
        )
        if not members:
            raise AlignmentError(
                "collection_not_found",
                "Collection not found or empty",
                {"iri": collection_iri},
                404,
            )
        page = members[max(0, offset) : max(0, offset) + max(1, limit)]
        use_emb = len(members) <= EMBEDDING_COLLECTION_MAX
        decided = concept_alignments_repo.decided_pairs(self._db, [p.iri for p in page])
        origin = self._origin_of(snapshot)
        items: List[CollectionAlignmentItem] = []
        used = False
        scored = 0
        for p in page:
            sims = self._embedding_similarities(p) if use_emb else {}
            used = used or bool(sims)
            found, n = engine.suggest_scored(
                p,
                embedding_similarities=sims,
                excluded_pairs=decided,
                include_same_collection=include_same_collection,
                origin_of=origin,
                limit=per_concept,
            )
            scored += n
            if found:
                items.append(
                    CollectionAlignmentItem(
                        concept_iri=p.iri,
                        concept_label=p.label,
                        suggestions=[_suggestion_out(s, collections) for s in found],
                    )
                )
        skipped = (
            None if used else ("collection_too_large" if not use_emb else "embeddings_unavailable")
        )
        return CollectionAlignmentResponse(
            collection_iri=collection_iri,
            items=items,
            concepts_total=len(members),
            concepts_checked=len(page),
            offset=max(0, offset),
            run=AlignmentRun(
                embedding_used=used,
                embedding_skipped=skipped,
                candidates_considered=scored,
            ),
        )

    # -- decisions ----------------------------------------------------------------

    def _decision_out(
        self, engine: AlignmentEngine, d: Any, relative_to: Optional[str] = None
    ) -> AlignmentDecisionRead:
        # The label names the other end of the link, whichever side the decision was made from.
        other = d.target_iri
        if relative_to and d.target_iri == relative_to:
            other = d.source_iri
        profile = engine.by_iri.get(other)
        return AlignmentDecisionRead(
            id=str(d.id),
            source_iri=d.source_iri,
            target_iri=d.target_iri,
            target_label=profile.label if profile else None,
            concept_missing=profile is None,
            decision=d.decision,
            link_type=d.link_type,
            score=d.score,
            evidence_coverage=d.evidence_coverage,
            note=d.note,
            decided_by=d.decided_by,
            decided_at=d.decided_at.isoformat() if d.decided_at else None,
        )

    def _evaluate(
        self,
        engine: AlignmentEngine,
        source: ConceptProfile,
        target: ConceptProfile,
        link_type: Optional[str],
        require_link_type: bool = True,
    ) -> Dict[str, Any]:
        """The evidence for one pair as it is suggested now (with the embedding signal when
        semantic search is on, as in the suggestion), and the link type to store. The score,
        coverage and evidence a decision stores are therefore the ones the steward saw."""
        sims = self._embedding_similarities(source)
        signals = all_signals(source, target, sims.get(target.iri))
        verdict = classify(source, target, signals)
        chosen = link_type or (verdict or {}).get("link_type")
        if chosen is None and require_link_type:
            raise AlignmentError(
                "link_type_required", "The pair is below every band: choose a link type", {}
            )
        score, coverage = shown_score(signals)
        return {
            "link_type": chosen,
            "score": score,
            "evidence_coverage": coverage,
            "evidence": {
                "signals": [
                    {
                        "name": s.name,
                        "score": s.score,
                        "weight": s.weight,
                        "detail": s.detail,
                        "reason": s.reason,
                    }
                    for s in signals
                ],
                "demotions": [
                    {"code": d.code, "detail": d.detail}
                    for d in (verdict or {}).get("demotions", [])
                ],
                "proposed_link_type": (verdict or {}).get("link_type"),
            },
        }

    def _release_pair(self) -> None:
        """Nothing was written: end the transaction, which releases the pair lock."""
        self._db.commit()

    def _add_link_triple(
        self, source_iri: str, link_type: str, target_iri: str, decided_by: Optional[str]
    ) -> None:
        """Write ``source skos:xMatch target`` (idempotent: a no-op when it exists)."""
        rdf_triples_repo.add_triple(
            self._db,
            subject_uri=source_iri,
            predicate_uri=LINK_TYPE_IRIS[link_type],
            object_value=target_iri,
            object_is_uri=True,
            context_name=CONCEPT_ALIGNMENT_CONTEXT,
            source_type="alignment",
            source_identifier=f"{source_iri}|{target_iri}",
            created_by=decided_by,
        )

    def accept(
        self, source_iri: str, target_iri: str, link_type: Optional[str], decided_by: Optional[str]
    ) -> AlignmentDecisionRead:
        if source_iri == target_iri:
            raise AlignmentError("same_concept", "A concept cannot be aligned to itself", {})
        if link_type is not None and link_type not in LINK_TYPES:
            raise AlignmentError("invalid_link_type", "Unknown link type", {"link_type": link_type})
        engine = self._engine()
        source = self._source(engine, source_iri)
        target = engine.by_iri.get(target_iri)
        if target is None:
            raise AlignmentError("concept_not_found", "Concept not found", {"iri": target_iri}, 404)
        # The checks a suggestion passes: no link between a property and a class, nor to a
        # concept on its way out (a direct REST caller skips the suggestion list).
        reason = AlignmentEngine.ineligible_target(source, target)
        if reason == "target_kind_mismatch":
            raise AlignmentError(
                reason,
                "A property and a class cannot be aligned",
                {"source_kind": source.kind, "target_kind": target.kind},
            )
        if reason == "target_inactive":
            raise AlignmentError(
                reason,
                "The target concept is no longer active",
                {"iri": target_iri, "status": target.status},
            )
        # One embedding call per decision (off the event loop): the stored evidence keeps the
        # embedding signal the suggestion showed, also when the steward chose the link type.
        ev = self._evaluate(engine, source, target, link_type)

        # Taken after the embedding call, so the lock is never held over a network round trip.
        concept_alignments_repo.lock_pair(self._db, source_iri, target_iri)
        previous = concept_alignments_repo.get_pair(self._db, source_iri, target_iri)
        retract: Optional[Tuple[str, str, str]] = None
        if previous is not None and previous.decision == ACCEPTED:
            same = (previous.source_iri, previous.target_iri, previous.link_type) == (
                source_iri,
                target_iri,
                ev["link_type"],
            )
            if same:
                # The row is kept, but its triple may be gone (deleted by hand, see the
                # migration's cleanup notes): put it back. The add is a no-op when it exists.
                try:
                    self._add_link_triple(source_iri, ev["link_type"], target_iri, decided_by)
                    self._db.commit()
                except Exception:
                    self._db.rollback()
                    raise
                self._smm.learn_concept_alignment(
                    source_iri, LINK_TYPE_IRIS[ev["link_type"]], target_iri
                )
                return self._decision_out(engine, previous)
            # The triple was written in the direction the row names (``save`` keeps them equal).
            retract = (previous.source_iri, LINK_TYPE_IRIS[previous.link_type], previous.target_iri)
        try:
            if retract:
                rdf_triples_repo.remove_triple(
                    self._db, retract[0], retract[1], retract[2], CONCEPT_ALIGNMENT_CONTEXT
                )
            self._add_link_triple(source_iri, ev["link_type"], target_iri, decided_by)
            row = concept_alignments_repo.save(
                self._db,
                source_iri=source_iri,
                target_iri=target_iri,
                decision=ACCEPTED,
                link_type=ev["link_type"],
                score=ev["score"],
                evidence_coverage=ev["evidence_coverage"],
                evidence=ev["evidence"],
                note=None,
                decided_by=decided_by,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        if retract:
            self._smm.forget_concept_alignment(*retract)
        self._smm.learn_concept_alignment(source_iri, LINK_TYPE_IRIS[ev["link_type"]], target_iri)
        return self._decision_out(engine, row)

    def reject(
        self, source_iri: str, target_iri: str, note: Optional[str], decided_by: Optional[str]
    ) -> AlignmentDecisionRead:
        if source_iri == target_iri:
            raise AlignmentError("same_concept", "A concept cannot be aligned to itself", {})
        engine = self._engine()
        source = self._source(engine, source_iri)
        target = engine.by_iri.get(target_iri)
        if target is None:
            raise AlignmentError("concept_not_found", "Concept not found", {"iri": target_iri}, 404)
        ev = self._evaluate(engine, source, target, None, require_link_type=False)
        concept_alignments_repo.lock_pair(self._db, source_iri, target_iri)
        previous = concept_alignments_repo.get_pair(self._db, source_iri, target_iri)
        if previous is not None and previous.decision == ACCEPTED:
            accepted_type = previous.link_type
            self._release_pair()
            raise AlignmentError(
                "already_accepted",
                "The pair was accepted; remove the link first",
                {"link_type": accepted_type},
                409,
            )
        try:
            row = concept_alignments_repo.save(
                self._db,
                source_iri=source_iri,
                target_iri=target_iri,
                decision=REJECTED,
                link_type=None,
                score=ev["score"],
                evidence_coverage=ev["evidence_coverage"],
                evidence=ev["evidence"],
                note=note,
                decided_by=decided_by,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        return self._decision_out(engine, row)

    def remove_accepted(self, source_iri: str, target_iri: str) -> bool:
        """Take an accepted link back (the pair can be suggested again)."""
        concept_alignments_repo.lock_pair(self._db, source_iri, target_iri)
        row = concept_alignments_repo.get_pair(self._db, source_iri, target_iri)
        if row is None or row.decision != ACCEPTED:
            self._release_pair()
            return False
        triple = (row.source_iri, LINK_TYPE_IRIS[row.link_type], row.target_iri)
        try:
            rdf_triples_repo.remove_triple(self._db, *triple, CONCEPT_ALIGNMENT_CONTEXT)
            concept_alignments_repo.delete_pair(self._db, source_iri, target_iri)
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        self._smm.forget_concept_alignment(*triple)
        return True

    def reset_rejections(self, concept_iri: str) -> int:
        try:
            n = concept_alignments_repo.delete_rejections(self._db, concept_iri)
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        return n
