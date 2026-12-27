import uuid

from sqlalchemy import JSON, TIMESTAMP, Column, Float, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.sql import func

from src.common.database import Base

_JSON = JSONB().with_variant(JSON(), "sqlite")


class ConceptAlignmentDecisionDb(Base):
    """A steward's decision on one suggested alignment between two concepts (#2189).

    ``accepted`` rows keep the SKOS link type that was stored in the graph
    (``urn:concept-alignments`` context); ``rejected`` rows are the memory that keeps
    a pair from being suggested again, until the rejections are reset. One row per
    (source, target) pair; the pair is also treated as decided in the other direction.
    """

    __tablename__ = "concept_alignment_decisions"

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # No index of its own: source_iri leads uq_concept_alignment_pair, which serves it.
    source_iri = Column(Text, nullable=False)
    target_iri = Column(Text, nullable=False, index=True)
    decision = Column(String(16), nullable=False)  # accepted | rejected
    link_type = Column(String(32), nullable=True)  # skos:exactMatch | closeMatch | broadMatch
    score = Column(Float, nullable=True)
    evidence_coverage = Column(Float, nullable=True)
    evidence = Column(_JSON, nullable=True)  # the signals at decision time
    note = Column(Text, nullable=True)
    decided_by = Column(String, nullable=True)
    decided_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("source_iri", "target_iri", name="uq_concept_alignment_pair"),
    )
