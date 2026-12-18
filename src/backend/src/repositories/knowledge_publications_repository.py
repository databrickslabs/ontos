"""Publication persistence; managers retain authorization and state transitions."""

from sqlalchemy.orm import Session

from src.db_models.knowledge_publications import (
    KnowledgePublicationDb,
    KnowledgePublicationEventDb,
    KnowledgePublicationRevisionDb,
)


class KnowledgePublicationsRepository:
    def get(self, db: Session, publication_id: str, *, lock: bool = False):
        query = db.query(KnowledgePublicationDb).filter_by(id=publication_id)
        return (query.with_for_update() if lock else query).one_or_none()

    def revision(self, db: Session, publication):
        return (
            db.query(KnowledgePublicationRevisionDb)
            .filter_by(
                publication_id=publication.id,
                revision=publication.current_revision,
            )
            .one()
        )

    def list_for_actor(self, db: Session, actor: str, limit: int = 100):
        return (
            db.query(KnowledgePublicationDb)
            .filter_by(created_by=actor)
            .order_by(
                KnowledgePublicationDb.created_at.desc(),
            )
            .limit(limit)
            .all()
        )

    def event(self, db: Session, publication, action: str, actor: str, **details):
        db.add(
            KnowledgePublicationEventDb(
                publication_id=publication.id,
                revision=publication.current_revision,
                action=action,
                actor=actor,
                details=details,
            )
        )


knowledge_publications_repo = KnowledgePublicationsRepository()
