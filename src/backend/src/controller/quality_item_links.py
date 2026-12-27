"""Links of quality measurements to the rule and the column measured (#898).

A measurement (``quality_items``) may name the rule (``check_id``, a row of
``data_contract_quality_checks``) and the column (``property_id``, a row of
``data_contract_schema_properties``) it measured:

- a rule's measurement gets the rule's column (a table rule has none); a column
  sent with it must be that column;
- the links belong to the measured entity: a contract's own rules and columns, or
  for a data product those of the contracts on its output ports. Other entity types
  take no links;
- contract saves that recreate rules and columns (the editor's schema save, the
  page's rule list) keep the links: they are read before the save
  (``snapshot_links``) and set again after it (``restore_links``) by the rule's row
  id, else its target and fingerprint, else its target and name; the column by its
  object and column names.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.db_models.data_contracts import DataQualityCheckDb, SchemaObjectDb, SchemaPropertyDb
from src.db_models.data_products import OutputPortDb
from src.db_models.quality import QualityItemDb
from src.utils.quality_rule_model import rule_fingerprint

logger = get_logger(__name__)

LINKABLE_ENTITY_TYPES = ('data_contract', 'data_product')


class QualityItemCheckNotFoundError(CodedValueError):
    code = 'quality_item_check_not_found'

    def __init__(self, check: str):
        super().__init__('The quality rule of the measurement was not found.', check=str(check)[:128])


class QualityItemPropertyNotFoundError(CodedValueError):
    code = 'quality_item_property_not_found'

    def __init__(self, property_id: str):
        super().__init__('The column of the measurement was not found.', property=str(property_id)[:128])


class QualityItemPropertyMismatchError(CodedValueError):
    code = 'quality_item_property_mismatch'

    def __init__(self, check: str):
        super().__init__("The column of the measurement is not its rule's column.", check=str(check)[:128])


class QualityItemLinkOtherEntityError(CodedValueError):
    code = 'quality_item_link_other_entity'

    def __init__(self):
        super().__init__("The measurement's rule or column belongs to another contract than the measured one.")


class QualityItemLinkNotSupportedError(CodedValueError):
    code = 'quality_item_link_not_supported'

    def __init__(self, entity_type: str):
        super().__init__('Only measurements of data contracts and data products name a rule or a column.',
                         entity_type=str(entity_type)[:64], allowed=list(LINKABLE_ENTITY_TYPES))


class QualityResultCheckAmbiguousError(CodedValueError):
    code = 'quality_result_check_ambiguous'

    def __init__(self, fingerprint: str, count: int):
        super().__init__('More than one rule of the contract has the fingerprint of the result: name it by check_id.',
                         fingerprint=str(fingerprint)[:64], count=count)


@dataclass
class ResolvedLinks:
    check_id: Optional[str]
    property_id: Optional[str]
    check_fingerprint: Optional[str]
    check: Optional[DataQualityCheckDb] = None


def contract_ids_of_entity(db: Session, entity_type: str, entity_id: str) -> Set[str]:
    """The contracts whose rules and columns a measurement of the entity may name."""
    if entity_type == 'data_contract':
        return {entity_id}
    if entity_type == 'data_product':
        return {cid for (cid,) in db.query(OutputPortDb.contract_id).filter(
            OutputPortDb.product_id == entity_id, OutputPortDb.contract_id.isnot(None))}
    return set()


def _check_with_target(db: Session, check_id: str):
    return (db.query(DataQualityCheckDb, SchemaObjectDb.contract_id, SchemaObjectDb.name, SchemaPropertyDb.name)
            .join(SchemaObjectDb, DataQualityCheckDb.object_id == SchemaObjectDb.id)
            .outerjoin(SchemaPropertyDb, DataQualityCheckDb.property_id == SchemaPropertyDb.id)
            .filter(DataQualityCheckDb.id == check_id).first())


def _property_contract(db: Session, property_id: str) -> Optional[str]:
    row = (db.query(SchemaObjectDb.contract_id)
           .join(SchemaPropertyDb, SchemaPropertyDb.object_id == SchemaObjectDb.id)
           .filter(SchemaPropertyDb.id == property_id).first())
    return row[0] if row else None


def resolve_links(db: Session, *, entity_type: str, entity_id: str,
                  check_id: Optional[str], property_id: Optional[str]) -> ResolvedLinks:
    """Checks a measurement's links and completes them (a rule's column, its
    fingerprint). Raises the coded errors above."""
    if not check_id and not property_id:
        return ResolvedLinks(None, None, None)
    if entity_type not in LINKABLE_ENTITY_TYPES:
        raise QualityItemLinkNotSupportedError(entity_type)
    allowed = contract_ids_of_entity(db, entity_type, entity_id)
    if check_id:
        row = _check_with_target(db, check_id)
        if row is None:
            raise QualityItemCheckNotFoundError(check_id)
        check, contract_id, object_name, property_name = row
        if contract_id not in allowed:
            raise QualityItemLinkOtherEntityError()
        if property_id and property_id != check.property_id:
            if _property_contract(db, property_id) is None:
                raise QualityItemPropertyNotFoundError(property_id)
            raise QualityItemPropertyMismatchError(check_id)
        return ResolvedLinks(check.id, check.property_id,
                             rule_fingerprint(check, object_name, property_name), check)
    contract_id = _property_contract(db, property_id)
    if contract_id is None:
        raise QualityItemPropertyNotFoundError(property_id)
    if contract_id not in allowed:
        raise QualityItemLinkOtherEntityError()
    return ResolvedLinks(None, property_id, None)


def contract_checks(db: Session, contract_ids: Iterable[str]) -> List[tuple]:
    """(check, contract id, object name, property name) of the contracts' rules."""
    ids = list(contract_ids)
    if not ids:
        return []
    return (db.query(DataQualityCheckDb, SchemaObjectDb.contract_id, SchemaObjectDb.name, SchemaPropertyDb.name)
            .join(SchemaObjectDb, DataQualityCheckDb.object_id == SchemaObjectDb.id)
            .outerjoin(SchemaPropertyDb, DataQualityCheckDb.property_id == SchemaPropertyDb.id)
            .filter(SchemaObjectDb.contract_id.in_(ids))
            .order_by(DataQualityCheckDb.id).all())


def link_names(db: Session, items: Iterable[QualityItemDb]) -> Dict[str, Tuple[Optional[str], Optional[str]]]:
    """``{item id: (rule name, column name)}`` of linked measurements."""
    items = list(items)
    check_ids = {i.check_id for i in items if i.check_id}
    property_ids = {i.property_id for i in items if i.property_id}
    check_names = dict(db.query(DataQualityCheckDb.id, DataQualityCheckDb.name)
                       .filter(DataQualityCheckDb.id.in_(check_ids))) if check_ids else {}
    property_names = dict(db.query(SchemaPropertyDb.id, SchemaPropertyDb.name)
                          .filter(SchemaPropertyDb.id.in_(property_ids))) if property_ids else {}
    return {str(i.id): (check_names.get(i.check_id), property_names.get(i.property_id)) for i in items}


# ── keeping links across contract saves ─────────────────────────────────────

@dataclass
class _Link:
    item_id: object
    check_id: Optional[str]
    check_target: Optional[Tuple[str, Optional[str]]]  # (object name, property name), lower case
    check_fingerprint: Optional[str]
    check_name: Optional[str]
    property_target: Optional[Tuple[str, str]]  # (object name, column path), lower case


def _key(name: Optional[str]) -> Optional[str]:
    return name.strip().lower() if isinstance(name, str) else None


def _property_paths(db: Session, contract_id: str) -> Dict[str, Tuple[str, str]]:
    """``{property id: (object name, column path)}`` of a contract's columns, lower
    case; a nested column's path names its parents (``address.id``)."""
    rows = (db.query(SchemaPropertyDb.id, SchemaObjectDb.name, SchemaPropertyDb.name,
                     SchemaPropertyDb.parent_property_id)
            .join(SchemaObjectDb, SchemaPropertyDb.object_id == SchemaObjectDb.id)
            .filter(SchemaObjectDb.contract_id == contract_id).all())
    by_id = {pid: (obj, name, parent) for pid, obj, name, parent in rows}
    paths: Dict[str, Tuple[str, str]] = {}
    for pid, (obj, name, parent) in by_id.items():
        names, seen = [_key(name) or ''], {pid}
        while parent and parent in by_id and parent not in seen:
            seen.add(parent)
            names.append(_key(by_id[parent][1]) or '')
            parent = by_id[parent][2]
        paths[pid] = (_key(obj), '.'.join(reversed(names)))
    return paths


def _run_key(item: QualityItemDb) -> dict:
    return {'entity_type': item.entity_type, 'entity_id': item.entity_id,
            'source': item.source, 'dimension': item.dimension}


def snapshot_links(db: Session, contract_id: str) -> List[_Link]:
    """The links of measurements to the contract's rules and columns, by row id
    and by names, read before a save recreates them."""
    # A run of the contract's rules waits for the save (and the save for a run
    # being written): taken before the rows are read, as a run takes it before
    # it reads the rules
    from src.controller.quality_manager import QualityManager
    QualityManager.lock_contract_rules(db, contract_id)
    objects = db.query(SchemaObjectDb.id).filter(SchemaObjectDb.contract_id == contract_id)
    check_ids = db.query(DataQualityCheckDb.id).filter(DataQualityCheckDb.object_id.in_(objects))
    property_ids = db.query(SchemaPropertyDb.id).filter(SchemaPropertyDb.object_id.in_(objects))
    items = db.query(QualityItemDb).populate_existing().filter(
        or_(QualityItemDb.check_id.in_(check_ids), QualityItemDb.property_id.in_(property_ids))).all()
    if not items:  # most saves: nothing measured links to the contract
        return []
    run_rows = [_run_key(item) for item in items if item.external_run_id]
    if run_rows:
        # Taken before the save clears links (row locks), as a run takes them
        # before its rows: writers of these keys through other paths (the
        # entity endpoint, an edit) wait for the save, and none can deadlock
        QualityManager.lock_run_keys(db, run_rows)
    checks = {c.id: (c, _key(o), _key(p)) for c, _cid, o, p in contract_checks(db, [contract_id])}
    properties = _property_paths(db, contract_id)
    links = []
    for item in items:
        target = checks.get(item.check_id)
        links.append(_Link(
            item_id=item.id,
            check_id=item.check_id if target else None,
            check_target=(target[1], target[2]) if target else None,
            check_fingerprint=rule_fingerprint(target[0], target[1], target[2]) if target else None,
            check_name=_key(target[0].name) if target else None,
            property_target=properties.get(item.property_id),
        ))
    return links


def restore_links(db: Session, contract_id: str, links: List[_Link]) -> int:
    """Sets the snapshot's links again on the contract's rules and columns as they
    are after the save. A rule that is gone leaves its measurement without a rule
    (its column stays while it exists); a column that is gone, without a column.
    Returns the number of measurements whose links changed."""
    if not links:
        return 0
    db.flush()
    checks = contract_checks(db, [contract_id])
    by_id = {c.id: c for c, *_ in checks}
    by_fingerprint: Dict[tuple, List[str]] = {}
    by_name: Dict[tuple, List[str]] = {}
    for c, _cid, o, p in checks:
        target = (_key(o), _key(p))
        by_fingerprint.setdefault(rule_fingerprint(c, target[0], target[1]), []).append(c.id)
        by_name.setdefault(target + (_key(c.name),), []).append(c.id)
    properties: Dict[tuple, Optional[str]] = {}
    for pid, path in _property_paths(db, contract_id).items():
        # two columns with one path: neither is taken
        properties[path] = None if path in properties else pid

    # Read again: the database may have cleared the links (ON DELETE SET NULL)
    # under the session's copies
    items = {i.id: i for i in db.query(QualityItemDb).populate_existing()
             .filter(QualityItemDb.id.in_([link.item_id for link in links]))}
    targets = []
    for link in links:
        check_id = None
        if link.check_target is not None:
            if link.check_id in by_id:
                check_id = link.check_id
            else:
                same = by_fingerprint.get(link.check_fingerprint) or []
                if len(same) != 1 and link.check_name:
                    same = by_name.get(link.check_target + (link.check_name,)) or []
                check_id = same[0] if len(same) == 1 else None
        item = items.get(link.item_id)
        if item is not None:
            targets.append((link, item, check_id))

    # A run has one row per source, dimension and rule (ux_quality_items_run):
    # rows that keep their rule hold it; of two rows of a run that would go to one
    # rule (two rules of one fingerprint, one kept), the first takes it, the other
    # stays without a rule
    def run_key(item, check_id):
        return (item.entity_type, item.entity_id, item.source, item.dimension, check_id, item.external_run_id)

    taken = {run_key(item, item.check_id) for _link, item, check_id in targets
             if item.external_run_id and item.check_id and item.check_id == check_id}
    changed = 0
    for link, item, check_id in targets:
        if check_id is not None and item.external_run_id and item.check_id != check_id:
            key = run_key(item, check_id)
            if key in taken:
                check_id = None
            else:
                taken.add(key)
        if check_id is not None:
            property_id = by_id[check_id].property_id
        else:
            property_id = properties.get(link.property_target) if link.property_target else None
        if (item.check_id, item.property_id) != (check_id, property_id):
            item.check_id, item.property_id = check_id, property_id
            changed += 1
    if changed:
        db.flush()
        logger.info('Re-linked %d quality measurement(s) of contract %s after its save', changed, contract_id)
    return changed
