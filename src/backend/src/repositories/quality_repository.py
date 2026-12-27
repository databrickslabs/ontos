from __future__ import annotations
from typing import List, Optional, Sequence, Tuple

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from src.common.repository import CRUDBase
from src.db_models.quality import QualityItemDb
from src.models.quality import QualityItemCreate, QualityItemUpdate


class QualityItemsRepository(CRUDBase[QualityItemDb, QualityItemCreate, QualityItemUpdate]):

    def list_for_entity(
        self,
        db: Session,
        *,
        entity_type: str,
        entity_id: str,
        limit: Optional[int] = None,
    ) -> List[QualityItemDb]:
        q = (
            db.query(QualityItemDb)
            .filter(QualityItemDb.entity_type == entity_type, QualityItemDb.entity_id == entity_id)
            .order_by(QualityItemDb.measured_at.desc())
        )
        if limit is not None:
            q = q.limit(limit)
        return q.all()

    def list_for_entities(
        self,
        db: Session,
        *,
        entity_type: str,
        entity_ids: List[str],
    ) -> List[QualityItemDb]:
        """Batch fetch quality items for multiple entities of the same type."""
        if not entity_ids:
            return []
        return (
            db.query(QualityItemDb)
            .filter(QualityItemDb.entity_type == entity_type, QualityItemDb.entity_id.in_(entity_ids))
            .order_by(QualityItemDb.measured_at.desc())
            .all()
        )

    @staticmethod
    def _of_entities(pairs: Sequence[Tuple[str, str]]):
        return or_(*[and_(QualityItemDb.entity_type == t, QualityItemDb.entity_id == i) for t, i in pairs])

    def latest_for_entities(self, db: Session, pairs: Sequence[Tuple[str, str]]) -> List[QualityItemDb]:
        """The latest rows per (entity, source, dimension, rule) of the entities,
        rows of the same moment all kept: what the rollup reads (#1102). Older
        rows (history, superseded runs) stay in the database."""
        if not pairs:
            return []
        rank = func.rank().over(
            partition_by=(QualityItemDb.entity_type, QualityItemDb.entity_id, QualityItemDb.source,
                          QualityItemDb.dimension, func.coalesce(QualityItemDb.check_id, '')),
            order_by=QualityItemDb.measured_at.desc(),
        ).label('rank')
        ranked = db.query(QualityItemDb.id.label('id'), rank).filter(self._of_entities(pairs)).subquery()
        return (db.query(QualityItemDb).join(ranked, QualityItemDb.id == ranked.c.id)
                .filter(ranked.c.rank == 1).all())

    def count_for_entities(self, db: Session, pairs: Sequence[Tuple[str, str]]) -> int:
        if not pairs:
            return 0
        return int(db.query(func.count(QualityItemDb.id)).filter(self._of_entities(pairs)).scalar() or 0)


quality_items_repo = QualityItemsRepository(QualityItemDb)
