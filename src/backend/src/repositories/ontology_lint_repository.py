"""Repository for the decisions on ontology lint findings."""

from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.db_models.ontology_lint import OntologyLintDecisionDb

DECISION_ACCEPTED = "accepted"
DECISION_DISMISSED = "dismissed"
DECISIONS = (DECISION_ACCEPTED, DECISION_DISMISSED)


class OntologyLintRepository:
    def decisions_for_model(
        self, db: Session, model_iri: str
    ) -> Dict[Tuple[str, str], OntologyLintDecisionDb]:
        """Every decision of a model, keyed by (rule_id, iri)."""
        rows = (
            db.query(OntologyLintDecisionDb)
            .filter(OntologyLintDecisionDb.model_iri == model_iri)
            .all()
        )
        return {(row.rule_id, row.iri): row for row in rows}

    def set_decision(
        self,
        db: Session,
        *,
        model_iri: str,
        rule_id: str,
        iri: str,
        status: str,
        note: Optional[str],
        decided_by: Optional[str],
    ) -> OntologyLintDecisionDb:
        """Create the decision, or replace the earlier one on the same finding.

        Two first decisions on one finding can arrive together: the insert runs
        in a savepoint, and the one that loses the race on the unique key updates
        the row the winner made.
        """
        now = datetime.now(timezone.utc)
        key = {"model_iri": model_iri, "rule_id": rule_id, "iri": iri}
        row = db.query(OntologyLintDecisionDb).filter_by(**key).first()
        if row is None:
            try:
                with db.begin_nested():
                    row = OntologyLintDecisionDb(
                        **key, status=status, note=note, decided_by=decided_by, decided_at=now
                    )
                    db.add(row)
                    db.flush()
                return row
            except IntegrityError:
                row = db.query(OntologyLintDecisionDb).filter_by(**key).first()
                if row is None:
                    raise
        row.status = status
        row.note = note
        row.decided_by = decided_by
        row.decided_at = now
        db.flush()
        return row

    def reopen(self, db: Session, *, model_iri: str, rule_id: str, iri: str) -> bool:
        """Delete the decision; False when the finding had none."""
        deleted = (
            db.query(OntologyLintDecisionDb)
            .filter_by(model_iri=model_iri, rule_id=rule_id, iri=iri)
            .delete()
        )
        db.flush()
        return bool(deleted)

    def delete_for_model(self, db: Session, model_iri: str) -> int:
        deleted = (
            db.query(OntologyLintDecisionDb)
            .filter(OntologyLintDecisionDb.model_iri == model_iri)
            .delete()
        )
        db.flush()
        return deleted


ontology_lint_repo = OntologyLintRepository()
