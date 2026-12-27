from __future__ import annotations
from typing import List, Optional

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


quality_items_repo = QualityItemsRepository(QualityItemDb)
