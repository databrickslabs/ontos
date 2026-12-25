from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from src.db_models.concept_alignments import ConceptAlignmentDecisionDb

ACCEPTED = "accepted"
REJECTED = "rejected"


class ConceptAlignmentsRepository:
    """Decisions on suggested concept alignments (not a CRUDBase: keyed by the pair)."""

    model = ConceptAlignmentDecisionDb

    def get_pair(self, db: Session, a: str, b: str) -> Optional[ConceptAlignmentDecisionDb]:
        """The decision on the pair, whichever direction it was made in."""
        M = self.model
        return (
            db.query(M)
            .filter(
                or_(
                    (M.source_iri == a) & (M.target_iri == b),
                    (M.source_iri == b) & (M.target_iri == a),
                )
            )
            .first()
        )

    def list_for_concept(
        self, db: Session, iri: str, decision: Optional[str] = None
    ) -> List[ConceptAlignmentDecisionDb]:
        M = self.model
        q = db.query(M).filter(or_(M.source_iri == iri, M.target_iri == iri))
        if decision:
            q = q.filter(M.decision == decision)
        return q.order_by(M.decided_at.desc(), M.id).all()

    def decided_pairs(self, db: Session, iris: Optional[List[str]] = None) -> Set[Tuple[str, str]]:
        """Pairs with any decision (source, target), for the concepts in ``iris`` (all if None)."""
        M = self.model
        q = db.query(M.source_iri, M.target_iri)
        if iris is not None:
            q = q.filter(or_(M.source_iri.in_(iris), M.target_iri.in_(iris)))
        return {(s, t) for s, t in q.all()}

    def save(
        self,
        db: Session,
        *,
        source_iri: str,
        target_iri: str,
        decision: str,
        link_type: Optional[str],
        score: Optional[float],
        evidence_coverage: Optional[float],
        evidence: Optional[Dict[str, Any]],
        note: Optional[str],
        decided_by: Optional[str],
    ) -> ConceptAlignmentDecisionDb:
        """Insert or replace the decision on the pair (flushes; the caller commits).

        A decision made the other way round (B -> A, then A -> B) is replaced, and the row
        takes the new direction: it must always name the direction of the link stored with it.
        """
        row = self.get_pair(db, source_iri, target_iri)
        if row is None:
            row = self.model()
            db.add(row)
        row.source_iri = source_iri
        row.target_iri = target_iri
        row.decision = decision
        row.link_type = link_type
        row.score = score
        row.evidence_coverage = evidence_coverage
        row.evidence = evidence
        row.note = note
        row.decided_by = decided_by
        row.decided_at = datetime.now(timezone.utc)
        db.flush()
        return row

    def delete_rejections(self, db: Session, iri: Optional[str] = None) -> int:
        """Forget the rejections of one concept (as source or target), or all of them."""
        M = self.model
        q = db.query(M).filter(M.decision == REJECTED)
        if iri is not None:
            q = q.filter(or_(M.source_iri == iri, M.target_iri == iri))
        n = q.delete(synchronize_session=False)
        db.flush()
        return int(n or 0)

    def delete_pair(self, db: Session, a: str, b: str) -> bool:
        row = self.get_pair(db, a, b)
        if row is None:
            return False
        db.delete(row)
        db.flush()
        return True


concept_alignments_repo = ConceptAlignmentsRepository()
