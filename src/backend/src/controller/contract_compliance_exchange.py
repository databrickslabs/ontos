"""Compliance template values in ODCS documents (data contracts, #2157).

Export: the stored values of the active ``data_contract`` template go to one contract-level
``customProperties`` entry, ``ontosComplianceValues``, whose value maps each field's reference
id to its value. The entry is only exported to a user who may read the values (the read rule of
the values routes). A stored copy of the entry is always replaced by the live values.

Import: the entry is written to the fields of the active template whose reference id it names,
when the importer has the values feature at read/write. Nulls are skipped (an import never
clears a value). The rest (no active template, an unknown reference id, a value that doesn't
fit the field) is kept apart in the contract custom property ``ontosComplianceValuesUnmatched``
when the importer may write values, and dropped otherwise. That entry is exported as it is
and never written as values on a later import, so the importer can still see what was not
written and fix the template or the file.

Neither entry is ever written by a regular contract write (create, update, the custom-property
routes: ``pop_entries``), and the contract API shows them only to a user who may read values.

The values live in the polymorphic ``compliance_template_values`` rows, keyed by the contract
id: they are not copied by a contract clone (see the contracts manager).
"""
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.compliance_value_types import ValueTypeError, coerce_value
from src.common.logging import get_logger
from src.db_models.compliance_templates import ComplianceTemplateValueDb
from src.db_models.data_contracts import DataContractCustomPropertyDb
from src.repositories.compliance_templates_repository import compliance_templates_repo
from src.utils.odcs_values import typed_text

logger = get_logger(__name__)

COMPLIANCE_VALUES_PROPERTY = "ontosComplianceValues"
UNMATCHED_VALUES_PROPERTY = "ontosComplianceValuesUnmatched"
_ENTRY_PROPERTIES = (COMPLIANCE_VALUES_PROPERTY, UNMATCHED_VALUES_PROPERTY)
CONTRACT_ENTITY_TYPE = "data_contract"
# An entry larger than this is ignored on import (not written, not kept).
MAX_ENTRY_KEYS = 200
MAX_ENTRY_BYTES = 64 * 1024


class ReservedCustomPropertyError(CodedValueError):
    """A custom-property route asked to write a compliance values entry (answered 400)."""

    code = 'reserved_custom_property'
    http_status = 400


def check_writable_property(name: Any) -> None:
    """Refuse a custom-property write that names (or targets) a compliance values entry."""
    if is_entry_property(name):
        raise ReservedCustomPropertyError(
            f"The custom property {name} is reserved: it is written by an ODCS import only.",
            property=name,
        )


@dataclass
class ComplianceImport:
    """What an import may do with template values, what it wrote (for the audit), and the
    coded notes of the values it lost, per contract (for the import items)."""
    user_email: Optional[str]
    can_write_values: bool = False
    written: List[Dict[str, Any]] = field(default_factory=list)
    notes: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)

    def record(
        self, entity_id: str, reference_ids: List[str],
        notes: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        if reference_ids:
            self.written.append({
                "entityType": CONTRACT_ENTITY_TYPE, "entityId": str(entity_id),
                "referenceIds": list(reference_ids),
            })
        if notes:
            self.notes.setdefault(str(entity_id), []).extend(notes)

    def take_notes(self, entity_id: str) -> List[Dict[str, Any]]:
        """The coded notes of a committed contract (``{code, params, message}``), once."""
        return self.notes.pop(str(entity_id), [])


def unmatched_too_large_note(count: int) -> Dict[str, Any]:
    """The unmatched values were not kept: together they're over the entry cap."""
    max_kb = MAX_ENTRY_BYTES // 1024
    what = ("1 compliance value was neither written nor kept: it is"
            if count == 1 else
            f"{count} compliance values were neither written nor kept: together they are")
    return {
        "code": "compliance_values_unmatched_too_large",
        "params": {"count": count, "maxKeys": MAX_ENTRY_KEYS, "maxKb": max_kb},
        "message": (f"Imported, but {what} over the limit of {MAX_ENTRY_KEYS} fields "
                    f"or {max_kb} KB."),
    }


def entity_values(db: Session, *, entity_id: str) -> Optional[Dict[str, Any]]:
    """Reference id -> stored value for the active template, in field order.

    ``None`` when no template is active for contracts.
    """
    active = compliance_templates_repo.get_active_template(db, entity_type=CONTRACT_ENTITY_TYPE)
    if active is None:
        return None
    fields = compliance_templates_repo.list_fields(db, template_id=active.id)
    rows = compliance_templates_repo.list_values(
        db, entity_type=CONTRACT_ENTITY_TYPE, entity_id=str(entity_id),
        field_ids=[f.id for f in fields],
    )
    stored = {r.field_id: r.value for r in rows if r.value is not None}
    return {f.reference_id: stored[f.id] for f in fields if f.id in stored}


# ----- customProperties helpers --------------------------------------------

def _is_prop(prop: Any, name: str) -> bool:
    return isinstance(prop, dict) and prop.get("property") == name


def read_entry(
    custom_props: Any, name: str = COMPLIANCE_VALUES_PROPERTY
) -> Optional[Dict[str, Any]]:
    """The entry's reference id -> value mapping, or ``None`` (absent, not a mapping or over
    the size cap). A JSON text is read too."""
    if isinstance(custom_props, dict):
        value = custom_props.get(name)
    elif isinstance(custom_props, list):
        value = next((p.get("value") for p in custom_props if _is_prop(p, name)), None)
    else:
        value = None
    if isinstance(value, str):
        if len(value) > MAX_ENTRY_BYTES:
            logger.warning("Compliance values entry %s over the size cap; ignored", name)
            return None
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict):
        return None
    if over_cap(value):
        logger.warning("Compliance values entry %s over the size cap; ignored", name)
        return None
    return value


def over_cap(values: Dict[str, Any]) -> bool:
    """Whether an entry's mapping is over the key or size cap (``read_entry`` ignores it)."""
    return len(values) > MAX_ENTRY_KEYS or len(json.dumps(values, default=str)) > MAX_ENTRY_BYTES


def without_entries(custom_props: Any) -> Any:
    """``custom_props`` without the values and unmatched-values entries."""
    if isinstance(custom_props, dict):
        return {k: v for k, v in custom_props.items() if k not in _ENTRY_PROPERTIES}
    if isinstance(custom_props, list):
        return [p for p in custom_props if not any(_is_prop(p, n) for n in _ENTRY_PROPERTIES)]
    return custom_props


def pop_entries(custom_props: Any) -> List[str]:
    """Remove the values and unmatched-values entries from a ``customProperties`` payload
    (list or dict form), in place, and return the names found.

    A regular contract write (create, update, the custom-property routes) never stores
    either: only an ODCS import does (``take_entries``), under the values rules."""
    found: List[str] = []
    if isinstance(custom_props, dict):
        for name in _ENTRY_PROPERTIES:
            if name in custom_props:
                custom_props.pop(name)
                found.append(name)
    elif isinstance(custom_props, list):
        for item in list(custom_props):
            for name in _ENTRY_PROPERTIES:
                if _is_prop(item, name):
                    custom_props.remove(item)
                    found.append(name)
    return found


def is_entry_property(name: Any) -> bool:
    """Whether a custom property name is the values or the unmatched-values entry."""
    return name in _ENTRY_PROPERTIES


def _with_prop(custom_props: Any, name: str, values: Dict[str, Any]) -> Any:
    if isinstance(custom_props, dict):
        return {**custom_props, name: values}
    return [*(custom_props or []), {"property": name, "value": values}]


# ----- Export ---------------------------------------------------------------

def apply_to_document(
    doc: Dict[str, Any], live: Optional[Dict[str, Any]], *, readable: bool
) -> None:
    """Export: put the live values in ``doc["customProperties"]``.

    A stored ``ontosComplianceValues`` entry is always replaced by the live values (or removed
    when there are none); the unmatched entry is kept. When the user may not read the values,
    neither entry is exported.
    """
    current = doc.get("customProperties")
    unmatched = read_entry(current, UNMATCHED_VALUES_PROPERTY) if readable else None
    props = without_entries(current)
    if unmatched:
        props = _with_prop(props, UNMATCHED_VALUES_PROPERTY, unmatched)
    if readable and live:
        props = _with_prop(props, COMPLIANCE_VALUES_PROPERTY, dict(live))
    if props:
        doc["customProperties"] = props
    else:
        doc.pop("customProperties", None)


def apply_contract_export(
    db: Session, odcs: Dict[str, Any], *, contract_id: str, readable: bool
) -> None:
    """Export: the values of a data contract, for a user who may (``readable``) read them."""
    live = entity_values(db, entity_id=contract_id) if readable else None
    apply_to_document(odcs, live, readable=readable)


# ----- Import ---------------------------------------------------------------

def apply_imported_values(
    db: Session, *, entity_id: str, values: Dict[str, Any], user_email: Optional[str],
) -> Tuple[List[str], Dict[str, Any]]:
    """Write imported values for the active template's fields.

    Upsert per field (other fields keep their values). Nulls are skipped. Returns the reference
    ids written and the values not written (unknown reference ids, values that don't fit the
    field). Flushes; the caller commits.
    """
    present = {k: v for k, v in values.items() if v is not None}
    active = compliance_templates_repo.get_active_template(db, entity_type=CONTRACT_ENTITY_TYPE)
    if active is None:
        return [], present
    fields = compliance_templates_repo.list_fields(db, template_id=active.id)
    by_ref = {f.reference_id: f for f in fields}
    existing = {
        r.field_id: r
        for r in compliance_templates_repo.list_values(
            db, entity_type=CONTRACT_ENTITY_TYPE, entity_id=str(entity_id),
            field_ids=[f.id for f in fields],
        )
    }
    written: List[str] = []
    rest: Dict[str, Any] = {}
    for reference_id, raw in present.items():
        template_field = by_ref.get(reference_id)
        if template_field is None:
            rest[reference_id] = raw
            continue
        try:
            value = coerce_value(template_field.value_type, raw, template_field.possible_values)
        except ValueTypeError:
            rest[reference_id] = raw
            continue
        row = existing.get(template_field.id)
        if row is None:
            db.add(ComplianceTemplateValueDb(
                field_id=template_field.id, entity_type=CONTRACT_ENTITY_TYPE,
                entity_id=str(entity_id), value=value, filled_by=user_email,
            ))
        else:
            row.value = value
            row.filled_by = user_email
            row.is_default = False  # an imported value is the user's, not the template's default
        written.append(reference_id)
    db.flush()
    return written, rest


def take_entries(
    odcs: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Import: detach the values and unmatched-values entries from a contract's
    ``customProperties`` (neither is ever stored as a plain custom property)."""
    props = odcs.get("customProperties")
    if props is None and odcs.get("custom_properties") is not None:
        props = odcs.get("custom_properties")
        key = "custom_properties"
    else:
        key = "customProperties"
    values = read_entry(props)
    carried = read_entry(props, UNMATCHED_VALUES_PROPERTY)
    if props is not None:
        odcs[key] = without_entries(props)
    return values, carried


def import_contract_values(
    db: Session,
    *,
    contract_id: str,
    values: Optional[Dict[str, Any]],
    carried: Optional[Dict[str, Any]],
    imp: Optional[ComplianceImport],
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Import: write a stored contract's values; keep what wasn't written (see the module).

    The writes run in a savepoint: a failure keeps the contract and only loses the values,
    which are then kept as unmatched for an importer who may write them. Returns the
    reference ids written and the coded notes of the values lost; the caller records both
    (``ComplianceImport.record``) once the contract is committed. Flushes.
    """
    can_write = bool(imp and imp.can_write_values)
    rest = {k: v for k, v in (values or {}).items() if v is not None}
    written: List[str] = []
    notes: List[Dict[str, Any]] = []
    if rest and can_write and compliance_templates_repo.get_active_template(
        db, entity_type=CONTRACT_ENTITY_TYPE
    ) is not None:
        try:
            with db.begin_nested():
                written, rest = apply_imported_values(
                    db, entity_id=contract_id, values=rest, user_email=imp.user_email,
                )
        except Exception:
            written = []
            logger.warning(
                "Imported compliance values of contract %s not stored", contract_id, exc_info=True
            )
    leftovers = {**(carried or {}), **rest}
    if leftovers and not can_write:
        logger.debug("%d unmatched imported compliance value(s) dropped", len(leftovers))
        leftovers = {}
    if leftovers and over_cap(leftovers):
        # Each part fits the cap but their union may not: an entry over it would be stored
        # and then ignored by every export, so it isn't stored; the import item says so
        logger.warning(
            "Unmatched compliance values of contract %s over the size cap; not kept", contract_id
        )
        notes.append(unmatched_too_large_note(len(leftovers)))
        leftovers = {}
    if leftovers:
        db.add(DataContractCustomPropertyDb(
            contract_id=str(contract_id), property=UNMATCHED_VALUES_PROPERTY,
            value=typed_text(leftovers),
        ))
    db.flush()
    return written, notes


def keep_unmatched(
    db: Session, contract_id: str, previous: Dict[str, tuple], *, sent: bool,
    may_read_values: bool,
) -> None:
    """A custom property edit replaces all rows and never writes the unmatched entry (its
    copy in the payload is dropped, ``pop_entries``): put the stored entry back.

    ``sent``: the payload named the entry. A caller who may read the values is shown the
    entry, so one who left it out removed it; a caller who may not never sees it, and the
    entry is always kept.
    """
    stored = previous.get(UNMATCHED_VALUES_PROPERTY)
    if stored is None or (may_read_values and not sent):
        return
    stable_id, value = stored
    db.add(DataContractCustomPropertyDb(
        contract_id=str(contract_id), stable_id=stable_id,
        property=UNMATCHED_VALUES_PROPERTY, value=value,
    ))
