from __future__ import annotations
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.controller.data_products_manager import DataProductsManager
from src.repositories.quality_repository import quality_items_repo, QualityItemsRepository
from src.models.data_products import DataProduct
from src.common.api_errors import CodedValueError
from src.controller.quality_item_links import (
    QualityItemCheckNotFoundError, QualityResultCheckAmbiguousError, contract_checks, link_names,
    resolve_links,
)
from src.models.quality import (
    QUALITY_DIMENSIONS, CheckResult, QualityItem, QualityItemCreate, QualityItemUpdate, QualitySummary,
)
from src.utils.quality_rule_model import rule_fingerprint
from src.repositories.change_log_repository import change_log_repo
from src.db_models.change_log import ChangeLogDb

logger = get_logger(__name__)


class QualityResultScoreMissingError(CodedValueError):
    """A run result with neither a score, a pass/total count nor passed."""

    code = 'quality_result_score_missing'

    def __init__(self, index: int):
        super().__init__('A result of the run has no score: send score_percent, '
                         'checks_passed with checks_total, or passed.', index=index)


def _result_score(result: CheckResult, index: int) -> float:
    if result.score_percent is not None:
        return float(result.score_percent)
    if result.checks_total and result.checks_passed is not None:
        return round(100.0 * min(result.checks_passed, result.checks_total) / result.checks_total, 2)
    if result.passed is not None:
        return 100.0 if result.passed else 0.0
    raise QualityResultScoreMissingError(index)


def _dimension(*candidates: Optional[str]) -> str:
    for value in candidates:
        key = value.strip().lower() if isinstance(value, str) else None
        if key in QUALITY_DIMENSIONS:
            return key
    return 'other'


class QualityManager:
    def __init__(self, repository: QualityItemsRepository = quality_items_repo):
        self._repo = repository

    # ── helpers ──────────────────────────────────────────────────────────

    def _log_change(self, db: Session, *, entity_type: str, entity_id: str, action: str, username: Optional[str]) -> None:
        entry = ChangeLogDb(
            entity_type=f"{entity_type}:quality_item",
            entity_id=entity_id,
            action=action,
            username=username,
        )
        db.add(entry)
        db.commit()

    # ── CRUD ─────────────────────────────────────────────────────────────

    def _api(self, db: Session, obj, names: Optional[Dict[str, tuple]] = None) -> QualityItem:
        item = QualityItem.model_validate(obj, from_attributes=True)
        if obj.check_id or obj.property_id:
            check_name, property_name = (names if names is not None else link_names(db, [obj])).get(
                str(obj.id), (None, None))
            item.check_name, item.property_name = check_name, property_name
        return item

    def _api_list(self, db: Session, rows) -> List[QualityItem]:
        names = link_names(db, rows)
        return [self._api(db, r, names) for r in rows]

    def create(self, db: Session, *, data: QualityItemCreate, user_email: Optional[str]) -> QualityItem:
        values = data.model_dump()
        links = resolve_links(db, entity_type=data.entity_type, entity_id=data.entity_id,
                              check_id=data.check_id, property_id=data.property_id)
        values.update(check_id=links.check_id, property_id=links.property_id,
                      check_fingerprint=links.check_fingerprint)
        if values.get('measured_at') is None:
            values.pop('measured_at', None)  # the database's now()
        obj = self._repo.create(db, obj_in=values)
        db.commit()
        db.refresh(obj)
        self._log_change(db, entity_type=data.entity_type, entity_id=data.entity_id, action="CREATE", username=user_email)
        return self._api(db, obj)

    def get(self, db: Session, *, id: str) -> Optional[QualityItem]:
        db_obj = self._repo.get(db, id=id)
        return self._api(db, db_obj) if db_obj else None

    def list(self, db: Session, *, entity_type: str, entity_id: str, limit: Optional[int] = None) -> List[QualityItem]:
        rows = self._repo.list_for_entity(db, entity_type=entity_type, entity_id=entity_id, limit=limit)
        return self._api_list(db, rows)

    def update(self, db: Session, *, id: str, data: QualityItemUpdate, user_email: Optional[str]) -> Optional[QualityItem]:
        db_obj = self._repo.get(db, id=id)
        if not db_obj:
            return None
        values = data.model_dump(exclude_unset=True)
        if 'check_id' in values or 'property_id' in values:
            check_id = values.get('check_id', db_obj.check_id)
            # A new rule brings its own column unless one is sent
            property_id = values.get('property_id') if 'property_id' in values or 'check_id' in values \
                else db_obj.property_id
            links = resolve_links(db, entity_type=db_obj.entity_type, entity_id=db_obj.entity_id,
                                  check_id=check_id, property_id=property_id)
            values.update(check_id=links.check_id, property_id=links.property_id,
                          check_fingerprint=links.check_fingerprint
                          if links.check_id != db_obj.check_id else db_obj.check_fingerprint or links.check_fingerprint)
        updated = self._repo.update(db, db_obj=db_obj, obj_in=values)
        db.commit()
        db.refresh(updated)
        self._log_change(db, entity_type=updated.entity_type, entity_id=updated.entity_id, action="UPDATE", username=user_email)
        return self._api(db, updated)

    def record_check_results(
        self, db: Session, *, contract_id: str, source: str, measured_at,
        results: List[CheckResult], user_email: Optional[str],
    ) -> List[QualityItem]:
        """A run's results for a contract's rules (#898): one measurement of the
        contract per rule, linked to the rule and its column. The rule is named by
        row id or by fingerprint; nothing is written when one is not found or has
        no score."""
        checks = contract_checks(db, [contract_id])
        by_id = {c.id: (c, o, p) for c, _cid, o, p in checks}
        by_fingerprint: Dict[str, List[tuple]] = {}
        for c, _cid, o, p in checks:
            by_fingerprint.setdefault(rule_fingerprint(c, o, p), []).append((c, o, p))

        def rule_of(result: CheckResult) -> tuple:
            if result.check_id and result.check_id in by_id:
                return by_id[result.check_id]
            if result.fingerprint:
                same = by_fingerprint.get(result.fingerprint, [])
                # The same rule from two origins has one fingerprint: the contract's wins
                contract = [t for t in same if (t[0].origin or 'contract') == 'contract']
                pick = contract or same
                if len(pick) == 1:
                    return pick[0]
                if pick:
                    raise QualityResultCheckAmbiguousError(result.fingerprint, len(pick))
            raise QualityItemCheckNotFoundError(result.check_id or result.fingerprint or '')

        rows = []
        for index, result in enumerate(results):
            target = rule_of(result)
            check, object_name, property_name = target
            values = {
                'entity_type': 'data_contract', 'entity_id': contract_id,
                'title': result.title or check.name,
                'description': result.description,
                'dimension': _dimension(result.dimension, check.dimension),
                'source': source,
                'score_percent': _result_score(result, index),
                'checks_passed': result.checks_passed,
                'checks_total': result.checks_total,
                'check_id': check.id, 'property_id': check.property_id,
                'check_fingerprint': rule_fingerprint(check, object_name, property_name),
            }
            if measured_at is not None:
                values['measured_at'] = measured_at
            rows.append(values)
        created = [self._repo.create(db, obj_in=values) for values in rows]
        db.commit()
        for obj in created:
            db.refresh(obj)
        self._log_change(db, entity_type='data_contract', entity_id=contract_id, action="CREATE", username=user_email)
        return self._api_list(db, created)

    def delete(self, db: Session, *, id: str, user_email: Optional[str]) -> bool:
        db_obj = self._repo.get(db, id=id)
        if not db_obj:
            return False
        entity_type, entity_id = db_obj.entity_type, db_obj.entity_id
        removed = self._repo.remove(db, id=id)
        if removed:
            db.commit()
            self._log_change(db, entity_type=entity_type, entity_id=entity_id, action="DELETE", username=user_email)
            return True
        return False

    # ── summaries ────────────────────────────────────────────────────────

    def summarize(self, db: Session, *, entity_type: str, entity_id: str) -> QualitySummary:
        overall, count, by_dim, by_src, latest_ts = self._repo.summarize_for_entity(
            db, entity_type=entity_type, entity_id=entity_id
        )
        return QualitySummary(
            overall_score_percent=overall,
            items_count=count,
            by_dimension=by_dim,
            by_source=by_src,
            measured_at=latest_ts,
        )

    def aggregate_for_product(
        self,
        db: Session,
        *,
        product: DataProduct,
    ) -> QualitySummary:
        """Roll up quality from direct product items + child contract items.

        ``product`` is the already-loaded product (the caller has checked it may
        be read), so the roll-up runs on the same snapshot as that check.
        """
        product_id = str(product.id)
        contract_ids = DataProductsManager.contract_ids_of(product)

        # Gather all relevant quality items
        direct_items = self._repo.list_for_entity(db, entity_type="data_product", entity_id=product_id)
        child_items = self._repo.list_for_entities(db, entity_type="data_contract", entity_ids=contract_ids) if contract_ids else []
        all_items = direct_items + child_items

        if not all_items:
            return QualitySummary(overall_score_percent=0.0, items_count=0, by_dimension={}, by_source={}, measured_at=None)

        # Keep the latest per (entity_type, entity_id, dimension); a run's rows of
        # one moment (one per rule, #898) all count
        latest_map: Dict[tuple, list] = {}
        for item in all_items:
            key = (item.entity_type, item.entity_id, item.dimension)
            existing = latest_map.get(key)
            if existing is None or item.measured_at > existing[0].measured_at:
                latest_map[key] = [item]
            elif item.measured_at == existing[0].measured_at:
                existing.append(item)

        latest = [item for items in latest_map.values() for item in items]

        by_dimension: Dict[str, float] = {}
        dim_counts: Dict[str, int] = {}
        by_source: Dict[str, float] = {}
        source_counts: Dict[str, int] = {}
        latest_ts = None

        for item in latest:
            by_dimension[item.dimension] = by_dimension.get(item.dimension, 0.0) + item.score_percent
            dim_counts[item.dimension] = dim_counts.get(item.dimension, 0) + 1
            by_source[item.source] = by_source.get(item.source, 0.0) + item.score_percent
            source_counts[item.source] = source_counts.get(item.source, 0) + 1
            if latest_ts is None or item.measured_at > latest_ts:
                latest_ts = item.measured_at

        for dim in by_dimension:
            by_dimension[dim] = round(by_dimension[dim] / dim_counts[dim], 2)
        for src in by_source:
            by_source[src] = round(by_source[src] / source_counts[src], 2)

        overall = round(sum(by_dimension.values()) / len(by_dimension), 2)

        return QualitySummary(
            overall_score_percent=overall,
            items_count=len(all_items),
            by_dimension=by_dimension,
            by_source=by_source,
            measured_at=latest_ts,
        )
