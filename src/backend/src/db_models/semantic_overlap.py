"""Candidates and decisions of the KPI consistency worklist (#1263, phase 2).

``semantic_overlap_runs`` records each detection run; ``semantic_overlap_candidates``
holds one row per pair of subjects (a pair of measures today; the ``kind`` column
leaves room for concept/concept pairs of #914). A decision stays on the row, keyed
on the pair and on both full fingerprints: a ``distinct`` pair isn't proposed again
until one of the definitions changes.
"""
import uuid

from sqlalchemy import (
    JSON, TIMESTAMP, Column, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from src.common.database import Base

KIND_MEASURE_MEASURE = 'measure_measure'
KIND_CONCEPT_CONCEPT = 'concept_concept'
KIND_MEASURE_CONCEPT_LINK = 'measure_concept_link'
KINDS = (KIND_MEASURE_MEASURE, KIND_CONCEPT_CONCEPT, KIND_MEASURE_CONCEPT_LINK)

RUN_RUNNING = 'running'
RUN_COMPLETED = 'completed'
RUN_FAILED = 'failed'

STATUS_PENDING = 'pending'
STATUS_RESOLVED = 'resolved'
STATUS_DISTINCT = 'distinct'
STATUS_DISMISSED = 'dismissed'
STATUSES = (STATUS_PENDING, STATUS_RESOLVED, STATUS_DISTINCT, STATUS_DISMISSED)


class SemanticOverlapRunDb(Base):
    __tablename__ = 'semantic_overlap_runs'

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind = Column(String, nullable=False, default=KIND_MEASURE_MEASURE)
    # {"asset_id": "..."} for an incremental run; {} for the whole catalog
    scope = Column(JSON, nullable=False, default=dict)
    status = Column(String, nullable=False, default=RUN_RUNNING, index=True)
    # {"measures": N, "pairs_compared": N, "candidates": N, "new": N, "resolved": N, ...}
    stats = Column(JSON, nullable=False, default=dict)
    error_code = Column(String, nullable=True)
    triggered_by = Column(String, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    finished_at = Column(TIMESTAMP(timezone=True), nullable=True)

    candidates = relationship('SemanticOverlapCandidateDb', back_populates='run')


class SemanticOverlapCandidateDb(Base):
    __tablename__ = 'semantic_overlap_candidates'

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # The run that last saw or changed the candidate
    run_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey('semantic_overlap_runs.id', ondelete='SET NULL'),
        nullable=True, index=True,
    )
    kind = Column(String, nullable=False, default=KIND_MEASURE_MEASURE, index=True)
    # Subject A sorts before B (lowercased entity ids), so a pair has one row
    subject_a_type = Column(String, nullable=False)
    subject_a_id = Column(String, nullable=False)
    subject_b_type = Column(String, nullable=False)
    subject_b_id = Column(String, nullable=False)
    fingerprint_a = Column(String, nullable=True)
    fingerprint_b = Column(String, nullable=True)

    verdict = Column(String, nullable=False, index=True)
    score = Column(Float, nullable=True)
    # {"first_level": ..., "differences": [...], "concepts_a": [...], "concepts_b": [...]}
    signals = Column(JSON, nullable=False, default=dict)

    status = Column(String, nullable=False, default=STATUS_PENDING, index=True)
    decision_action = Column(String, nullable=True)
    decision_reason_code = Column(String, nullable=True)
    decision_reason = Column(Text, nullable=True)
    canonical_iri = Column(Text, nullable=True)
    decided_by = Column(String, nullable=True)
    decided_at = Column(TIMESTAMP(timezone=True), nullable=True)

    # Back-pointers for batch review through an Asset Review request (varchar PKs)
    review_request_id = Column(
        String, ForeignKey('data_asset_review_requests.id', ondelete='SET NULL'),
        nullable=True, index=True,
    )
    reviewed_asset_id = Column(
        String, ForeignKey('reviewed_assets.id', ondelete='SET NULL'),
        nullable=True, index=True,
    )

    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False,
    )

    run = relationship('SemanticOverlapRunDb', back_populates='candidates')

    __table_args__ = (
        UniqueConstraint(
            'kind', 'subject_a_id', 'subject_b_id', name='uq_semantic_overlap_pair',
        ),
        Index('ix_semantic_overlap_candidates_status_verdict', 'status', 'verdict'),
    )
