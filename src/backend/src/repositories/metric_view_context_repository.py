"""Database access for the usage metadata and AI context of metric views (#2107)."""
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import func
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
        """The row of a field, matching its name ignoring case (Unity Catalog's rule).

        An exact spelling wins when several rows differ only by case.
        """
        rows = db.query(self.model).filter(
            self.model.asset_id == asset_id,
            func.lower(self.model.field_name) == field_name.casefold(),
        ).all()
        return next((r for r in rows if r.field_name == field_name), rows[0] if rows else None)


metric_view_context_repo = MetricViewContextRepository(MetricViewContextDb)
