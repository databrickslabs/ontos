"""Decisions on ontology lint findings (accept / dismiss).

A finding is not stored; a run recomputes them. What is stored is what a person
decided about one: accepted (acknowledged) or dismissed (not a problem here),
keyed by (model, rule, IRI) so the same finding stays quiet on the next run.
Reopening a finding deletes its row.
"""

from sqlalchemy import Column, DateTime, Index, String, Text, UniqueConstraint, func
from uuid import uuid4

from src.common.database import Base


class OntologyLintDecisionDb(Base):
    """One decision on the finding (model_iri, rule_id, iri)."""

    __tablename__ = "ontology_lint_decisions"

    id = Column(String, primary_key=True, default=lambda: str(uuid4()))
    # The collection / semantic model the finding was raised on (its context IRI).
    model_iri = Column(String, nullable=False)
    rule_id = Column(String, nullable=False)
    # The IRI the finding applies to.
    iri = Column(String, nullable=False)
    # 'accepted' | 'dismissed'
    status = Column(String, nullable=False)
    note = Column(Text, nullable=True)
    decided_by = Column(String, nullable=True)
    decided_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("model_iri", "rule_id", "iri", name="uq_ontology_lint_decision"),
        Index("ix_ontology_lint_decisions_model", "model_iri"),
    )

    def __repr__(self):
        return (
            f"<OntologyLintDecisionDb(model='{self.model_iri}', rule='{self.rule_id}', "
            f"iri='{self.iri}', status='{self.status}')>"
        )
