"""Durable, revision-bound Knowledge publication intents and execution history."""

from uuid import uuid4

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from src.common.database import Base


class KnowledgePublicationDb(Base):
    __tablename__ = "knowledge_publications"
    __table_args__ = (UniqueConstraint("account_id", "remote_name", name="uq_knowledge_remote"),)

    id = Column(String(36), primary_key=True, default=lambda: str(uuid4()))
    account_id = Column(String, nullable=False)
    domain = Column(String, nullable=False)
    created_by = Column(String, nullable=False, index=True)
    current_revision = Column(Integer, nullable=False, default=1)
    status = Column(String(32), nullable=False, default="draft", index=True)
    remote_name = Column(String, nullable=True)
    baseline = Column(JSON, nullable=True)
    owned_links = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class KnowledgePublicationRevisionDb(Base):
    __tablename__ = "knowledge_publication_revisions"
    __table_args__ = (UniqueConstraint("publication_id", "revision", name="uq_knowledge_revision"),)

    id = Column(String(36), primary_key=True, default=lambda: str(uuid4()))
    publication_id = Column(
        String(36), ForeignKey("knowledge_publications.id"), nullable=False, index=True
    )
    revision = Column(Integer, nullable=False)
    config = Column(JSON, nullable=False)
    plan = Column(JSON, nullable=False)
    plan_hash = Column(String(64), nullable=False)
    confirmed_hash = Column(String(64), nullable=True)
    confirmed_by = Column(String, nullable=True)
    policy_fingerprint = Column(String(64), nullable=True)
    workflow_execution_ids = Column(JSON, nullable=False, default=list)
    request_id = Column(String(36), nullable=False, default=lambda: str(uuid4()))
    status = Column(String(32), nullable=False, default="draft", index=True)
    run_id = Column(String, nullable=True)
    attempt = Column(Integer, nullable=False, default=0)
    error_code = Column(String, nullable=True)
    checkpoint = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    confirmed_at = Column(DateTime(timezone=True), nullable=True)


class KnowledgePublicationEventDb(Base):
    __tablename__ = "knowledge_publication_events"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid4()))
    publication_id = Column(
        String(36), ForeignKey("knowledge_publications.id"), nullable=False, index=True
    )
    revision = Column(Integer, nullable=False)
    action = Column(String(40), nullable=False)
    actor = Column(String, nullable=False)
    details = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
