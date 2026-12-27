from __future__ import annotations
from typing import Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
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
from src.db_models.quality import QualityItemDb
from src.utils.quality_rollup import comparable, rollup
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


class QualityResultCheckDuplicateError(CodedValueError):
    """A run with two results for one rule and dimension."""

    code = 'quality_result_check_duplicate'

    def __init__(self, first: int, second: int):
        # positions from 1, as a person counts the results
        super().__init__('Two results of the run measure the same rule and dimension: send one result '
                         'per rule and dimension.', first=first + 1, second=second + 1)


class QualityItemRunDuplicateError(CodedValueError):
    """A change that would give a run of a source two rows for one dimension and rule."""

    code = 'quality_item_run_duplicate'
    http_status = 409

    def __init__(self, run_id: Optional[str]):
        super().__init__('The run already has a measurement of this source, dimension and rule.',
                         run=str(run_id or '')[:255])


# What a create did with a measurement of a run (#1102)
CREATED, UPDATED, UNCHANGED = 'created', 'updated', 'unchanged'

# Fields a newer run of a source writes over its measurement
_RUN_FIELDS = ('title', 'description', 'score_percent', 'checks_passed', 'checks_total',
               'property_id', 'check_fingerprint', 'external_run_id')


def _source_set(value: Optional[Iterable[str] | str]) -> Set[str]:
    if value is None:
        return set()
    parts = value.split(',') if isinstance(value, str) else value
    return {p.strip().lower() for p in parts if p and p.strip()}


class QualityManager:
    def __init__(self, repository: QualityItemsRepository = quality_items_repo,
                 history_sources: Optional[Iterable[str]] = None):
        self._repo = repository
        self._history_sources = None if history_sources is None else _source_set(history_sources)

    @property
    def history_sources(self) -> Set[str]:
        """Sources that keep one row per run (``QUALITY_HISTORY_SOURCES``); the
        others' newer runs update their measurement in place."""
        if self._history_sources is not None:
            return self._history_sources
        from src.common.config import get_settings
        return _source_set(getattr(get_settings(), 'QUALITY_HISTORY_SOURCES', ''))

    # ── helpers ──────────────────────────────────────────────────────────

    def _log_change(self, db: Session, *, entity_type: str, entity_id: str, action: str, username: Optional[str],
                    commit: bool = True) -> None:
        entry = ChangeLogDb(
            entity_type=f"{entity_type}:quality_item",
            entity_id=entity_id,
            action=action,
            username=username,
        )
        db.add(entry)
        if commit:
            db.commit()
        else:
            db.flush()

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

    def _run_rows(self, db: Session, values: dict):
        q = db.query(QualityItemDb).filter(
            QualityItemDb.entity_type == values['entity_type'],
            QualityItemDb.entity_id == values['entity_id'],
            QualityItemDb.source == values['source'],
            QualityItemDb.dimension == values['dimension'],
        )
        check_id = values.get('check_id')
        if check_id:
            return q.filter(QualityItemDb.check_id == check_id)
        # no rule: the rows that never named one. A row whose rule was deleted
        # keeps the rule's fingerprint; it is that rule's history, not this key's
        # (ux_quality_items_run leaves it out too)
        return q.filter(QualityItemDb.check_id.is_(None), QualityItemDb.check_fingerprint.is_(None))

    def _insert(self, db: Session, values: dict):
        values = dict(values)
        if values.get('measured_at') is None:
            values.pop('measured_at', None)  # the database's now()
        if not values.get('external_run_id'):
            return self._repo.create(db, obj_in=values), CREATED
        obj = QualityItemDb(**values)
        try:
            # Added here, not by the repository (whose error path rolls the whole
            # session back): a concurrent post of the run rolls back only this
            # savepoint, and the rest of the run is kept
            with db.begin_nested():
                db.add(obj)
                db.flush()
        except IntegrityError:
            same = self._run_rows(db, values).filter(
                QualityItemDb.external_run_id == values['external_run_id']).first()
            if same is None:
                raise
            return same, UNCHANGED
        db.refresh(obj)
        return obj, CREATED

    @staticmethod
    def _run_lock(values: dict) -> int:
        """The advisory lock of an (entity, source, dimension): its rules' run rows."""
        import hashlib
        key = '\0'.join(str(values.get(n) or '') for n in ('entity_type', 'entity_id', 'source', 'dimension'))
        return int.from_bytes(hashlib.sha256(key.encode('utf-8')).digest()[:8], 'big', signed=True)

    @staticmethod
    def _lock_run_key(db: Session, values: dict) -> None:
        """Serializes writers of one (entity, source, dimension) on Postgres until
        the transaction ends: two first runs don't both insert, of two newer runs
        the later one wins, and a contract save doesn't link a row onto a rule a
        run is writing (``pg_advisory_xact_lock``; taking it again is free)."""
        if db.get_bind().dialect.name != 'postgresql':
            return
        from sqlalchemy import text as sql_text
        db.execute(sql_text('SELECT pg_advisory_xact_lock(:lock)'), {'lock': QualityManager._run_lock(values)})

    @staticmethod
    def lock_contract_rules(db: Session, contract_id: str) -> None:
        """Serializes, on Postgres, a run of a contract's rules with a save that
        may recreate them: taken before either reads the rules (and before any
        ``lock_run_keys``), so a run doesn't write rows for rules a save is
        deleting, and a save sees the rows a run wrote."""
        if db.get_bind().dialect.name != 'postgresql':
            return
        import hashlib
        from sqlalchemy import text as sql_text
        key = f'quality-rules\0{contract_id}'
        lock = int.from_bytes(hashlib.sha256(key.encode('utf-8')).digest()[:8], 'big', signed=True)
        db.execute(sql_text('SELECT pg_advisory_xact_lock(:lock)'), {'lock': lock})

    @classmethod
    def lock_run_keys(cls, db: Session, rows: Iterable[dict]) -> None:
        """The locks of all the rows' keys, in one order (by lock), before any is
        read: two runs (or a run and a save) naming the same keys in other orders
        can't deadlock."""
        locks = {}
        for values in rows:
            locks.setdefault(cls._run_lock(values), values)
        for lock in sorted(locks):
            cls._lock_run_key(db, locks[lock])

    @staticmethod
    def _orphan_of_run(db: Session, values: dict) -> Optional[QualityItemDb]:
        """The run's row of the rule's fingerprint whose rule was deleted (its
        ``check_id`` cleared), if the rule is named."""
        if not values.get('check_id') or not values.get('check_fingerprint'):
            return None
        return db.query(QualityItemDb).filter(
            QualityItemDb.entity_type == values['entity_type'],
            QualityItemDb.entity_id == values['entity_id'],
            QualityItemDb.source == values['source'],
            QualityItemDb.dimension == values['dimension'],
            QualityItemDb.external_run_id == values['external_run_id'],
            QualityItemDb.check_id.is_(None),
            QualityItemDb.check_fingerprint == values['check_fingerprint'],
        ).order_by(QualityItemDb.measured_at.desc()).first()

    def _upsert(self, db: Session, values: dict, user_email: Optional[str]) -> Tuple[QualityItemDb, str]:
        """A measurement written (#1102). Without a run id it is appended, as
        before. With one, per (entity, source, dimension, rule): the run's row if
        it was posted already (unchanged); else, for a source that keeps history,
        a new row; else the source's run row updated in place by a newer run, or
        left alone by an older one. Rows without a run id are never updated."""
        run_id = values.get('external_run_id')
        if not run_id:
            return self._insert(db, values)
        self._lock_run_key(db, values)
        rows = self._run_rows(db, values)
        same = rows.filter(QualityItemDb.external_run_id == run_id).first()
        if same is not None:
            return same, UNCHANGED
        history = values['source'].lower() in self.history_sources
        current = None if history else (rows.filter(QualityItemDb.external_run_id.isnot(None))
                                        .order_by(QualityItemDb.measured_at.desc()).first())
        orphan = self._orphan_of_run(db, values) if history or current is None else None
        if orphan is not None:
            # the run's row of this rule from before the rule was deleted and
            # created again: linked to it, so a re-post adds nothing. Not when
            # the rule has a row of another run already (a source without
            # history keeps one): that row decides, as below
            orphan.check_id, orphan.property_id = values['check_id'], values.get('property_id')
            orphan.updated_by = user_email
            db.flush()
            return orphan, UPDATED
        if history:
            return self._insert(db, values)
        if current is None:
            return self._insert(db, values)
        measured_at = values.get('measured_at')
        if measured_at is not None and comparable(measured_at) < comparable(current.measured_at):
            return current, UNCHANGED  # an older run arriving late
        for name in _RUN_FIELDS:
            setattr(current, name, values.get(name))
        current.measured_at = measured_at if measured_at is not None else func.now()
        current.updated_by = user_email
        db.flush()
        return current, UPDATED

    def create_measurement(self, db: Session, *, data: QualityItemCreate,
                           user_email: Optional[str]) -> Tuple[QualityItem, str]:
        """A measurement created, or for a run (``external_run_id``) upserted:
        the item and ``created``, ``updated`` or ``unchanged``."""
        values = data.model_dump()
        links = resolve_links(db, entity_type=data.entity_type, entity_id=data.entity_id,
                              check_id=data.check_id, property_id=data.property_id)
        values.update(check_id=links.check_id, property_id=links.property_id,
                      check_fingerprint=links.check_fingerprint)
        obj, outcome = self._upsert(db, values, user_email)
        db.commit()
        db.refresh(obj)
        if outcome != UNCHANGED:
            self._log_change(db, entity_type=data.entity_type, entity_id=data.entity_id,
                             action="CREATE" if outcome == CREATED else "UPDATE", username=user_email)
        return self._api(db, obj), outcome

    def create(self, db: Session, *, data: QualityItemCreate, user_email: Optional[str]) -> QualityItem:
        return self.create_measurement(db, data=data, user_email=user_email)[0]

    def entity_of(self, db: Session, *, id: str) -> Optional[Tuple[str, str]]:
        """(entity_type, entity_id) of an item, read without converting it."""
        row = self._repo.get(db, id=id)
        return (row.entity_type, row.entity_id) if row is not None else None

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
        values.pop('id', None)
        run_id = db_obj.external_run_id
        target = {name: values.get(name, getattr(db_obj, name))
                  for name in ('entity_type', 'entity_id', 'source', 'dimension', 'check_id', 'check_fingerprint')}
        if run_id and (target['check_id'] or not target['check_fingerprint']):
            # A run has one row per source, dimension and rule (ux_quality_items_run;
            # a row of a deleted rule is not in it)
            self._lock_run_key(db, target)
            clash = self._run_rows(db, target).filter(QualityItemDb.external_run_id == run_id,
                                                      QualityItemDb.id != db_obj.id).first()
            if clash is not None:
                raise QualityItemRunDuplicateError(run_id)
        try:
            with db.begin_nested():  # a concurrent write of the run: refused, the session stays usable
                for name, value in values.items():
                    setattr(db_obj, name, value)
                db_obj.updated_by = user_email
                db.flush()
        except IntegrityError as e:
            if run_id and 'ux_quality_items_run' in str(e.orig):
                raise QualityItemRunDuplicateError(run_id) from e
            raise
        updated = db_obj
        db.commit()
        db.refresh(updated)
        self._log_change(db, entity_type=updated.entity_type, entity_id=updated.entity_id, action="UPDATE", username=user_email)
        return self._api(db, updated)

    def record_check_results(
        self, db: Session, *, contract_id: str, source: str, measured_at,
        results: List[CheckResult], user_email: Optional[str], external_run_id: Optional[str] = None,
        commit: bool = True,
    ) -> List[QualityItem]:
        """A run's results for a contract's rules (#898): one measurement of the
        contract per rule, linked to the rule and its column. The rule is named by
        row id or by fingerprint; nothing is written when one is not found or has
        no score. With ``commit=False`` the rows are only flushed: the caller
        commits them with its own writes (#2236)."""
        return self.record_run(db, contract_id=contract_id, source=source, measured_at=measured_at,
                               results=results, user_email=user_email, external_run_id=external_run_id,
                               commit=commit)[0]

    def record_run(
        self, db: Session, *, contract_id: str, source: str, measured_at,
        results: List[CheckResult], user_email: Optional[str], external_run_id: Optional[str] = None,
        commit: bool = True,
    ) -> Tuple[List[QualityItem], bool]:
        """``record_check_results``, and whether it created a row (a re-post of a
        run, or a newer run of a source updated in place, creates none). A run
        (``external_run_id``) with two results for one rule and dimension is
        refused: it has one measurement of each."""
        if external_run_id:
            self.lock_contract_rules(db, contract_id)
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
                'external_run_id': external_run_id,
                'measured_at': measured_at,
            }
            rows.append(values)
        if external_run_id:
            seen: Dict[tuple, int] = {}
            for index, values in enumerate(rows):
                key = (values['check_id'], values['dimension'])
                if key in seen:
                    raise QualityResultCheckDuplicateError(seen[key], index)
                seen[key] = index
            self.lock_run_keys(db, rows)
        written = [self._upsert(db, values, user_email) for values in rows]
        if commit:
            db.commit()
        else:
            db.flush()
        for obj, _outcome in written:
            db.refresh(obj)
        outcomes = {outcome for _obj, outcome in written}
        if outcomes - {UNCHANGED}:
            self._log_change(db, entity_type='data_contract', entity_id=contract_id,
                             action="CREATE" if CREATED in outcomes else "UPDATE", username=user_email,
                             commit=commit)
        return self._api_list(db, [obj for obj, _outcome in written]), CREATED in outcomes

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
        """The entity's scores by the rollup rule (``utils/quality_rollup``): each
        source's latest value per dimension and rule counts."""
        pairs = [(entity_type, entity_id)]
        return self._summary(self._repo.latest_for_entities(db, pairs), self._repo.count_for_entities(db, pairs))

    @staticmethod
    def _summary(rows, count: int) -> QualitySummary:
        result = rollup(rows)
        return QualitySummary(
            overall_score_percent=result.overall,
            items_count=count,
            by_dimension=result.by_dimension,
            by_source=result.by_source,
            measured_at=result.latest,
            measured_source=result.latest_source,
        )

    def aggregate_for_product(
        self,
        db: Session,
        *,
        product: DataProduct,
    ) -> QualitySummary:
        """Roll up quality from direct product items + child contract items, by
        the rollup rule (``utils/quality_rollup``): each entity's sources count.

        ``product`` is the already-loaded product (the caller has checked it may
        be read), so the roll-up runs on the same snapshot as that check.
        """
        product_id = str(product.id)
        contract_ids = DataProductsManager.contract_ids_of(product)
        pairs = [("data_product", product_id)] + [("data_contract", cid) for cid in contract_ids]
        return self._summary(self._repo.latest_for_entities(db, pairs), self._repo.count_for_entities(db, pairs))
