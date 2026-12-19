"""Database access for the usage metadata and AI context of metric views (#2107)."""
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from src.common.repository import CRUDBase
from src.db_models.metric_view_context import MetricViewContextDb


class MetricViewContextRepository(CRUDBase[MetricViewContextDb, Dict[str, Any], Dict[str, Any]]):
    def list_for_asset(self, db: Session, asset_id: UUID) -> List[MetricViewContextDb]:
        return db.query(self.model).filter(self.model.asset_id == asset_id).all()

    def list_for_assets(self, db: Session, asset_ids) -> List[MetricViewContextDb]:
        ids = list(asset_ids)
        if not ids:
            return []
        return db.query(self.model).filter(self.model.asset_id.in_(ids)).all()

    def get_one(
        self, db: Session, asset_id: UUID, field_name: str
    ) -> Optional[MetricViewContextDb]:
        return db.query(self.model).filter(
            self.model.asset_id == asset_id, self.model.field_name == field_name,
        ).first()


metric_view_context_repo = MetricViewContextRepository(MetricViewContextDb)
