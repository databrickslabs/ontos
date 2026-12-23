"""Compliance template values in ODPS documents.

Export: the stored values of the active data product template go to one
``customProperties`` entry of the product, ``ontosComplianceValues``, whose value
maps each field's reference id to its value. The entry is only exported to a user
who may read the values (the read rule of the values routes).

Import: the entry is written to the fields of the active template whose
reference id it names, when the importer has the values feature at read/write
and may edit the created product's values (the rule of the values route, #731:
admin, or owner of the product). Nulls are skipped. The rest (no active
template, an unknown reference id, a value that doesn't fit the field, or every
value when the importer doesn't own the product) is kept apart in
``ontosComplianceValuesUnmatched`` when the importer has the values feature at
read/write, and dropped otherwise. That entry is exported as it is and never
written as values on a later import.

Compliance templates are bound to data products only for now; ODCS files carry no
values until contracts get templates of their own.
"""
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session

from src.common.compliance_value_types import ValueTypeError, coerce_value
from src.common import product_read_rule
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.db_models.compliance_templates import ComplianceTemplateValueDb
from src.db_models.data_products import CustomPropertyDb, DataProductDb
from src.models.data_products import COMPLIANCE_UNMATCHED_PROPERTY
from src.models.users import UserInfo
from src.repositories.compliance_templates_repository import compliance_templates_repo

if TYPE_CHECKING:
    from src.controller.authorization_manager import AuthorizationManager

logger = get_logger(__name__)

COMPLIANCE_VALUES_PROPERTY = "ontosComplianceValues"
UNMATCHED_VALUES_PROPERTY = COMPLIANCE_UNMATCHED_PROPERTY
_ENTRY_PROPERTIES = (COMPLIANCE_VALUES_PROPERTY, UNMATCHED_VALUES_PROPERTY)
DATA_PRODUCT_ENTITY_TYPE = "data_product"
VALUES_FEATURE_ID = "compliance-template-values"
# An entry larger than this is ignored on import (not written, not kept).
MAX_ENTRY_KEYS = 200
MAX_ENTRY_BYTES = 64 * 1024


@dataclass(frozen=True)
class ValuesReadAccess:
    """Whether the exporting user may read template values (the values routes' rule)."""
    values: bool = False

    def may_read_product(self) -> bool:
        return self.values


@dataclass
class ComplianceImport:
    """What an import may do with template values, and what it wrote (for the audit).

    ``can_write_values``: the values feature at read/write. The importer's
    identity and ``is_product_admin`` decide, per created product, whether they
    may edit its values (``may_edit``).
    """
    user_email: Optional[str]
    can_write_values: bool = False
    is_product_admin: bool = False
    username: Optional[str] = None
    groups: List[str] = field(default_factory=list)
    written: List[Dict[str, Any]] = field(default_factory=list)

    def may_edit(self, db: Session, product: Any) -> bool:
        """The values route's rule (#731) for ``product``: admin, or owner of it."""
        return product_read_rule.can_edit_product_values(
            db, product, is_admin=self.is_product_admin, caller_email=self.user_email,
            caller_groups=self.groups, caller_username=self.username,
        )

    def record(self, entity_type: str, entity_id: str, reference_ids: List[str]) -> None:
        if reference_ids:
            self.written.append({
                "entityType": entity_type, "entityId": str(entity_id),
                "referenceIds": list(reference_ids),
            })


def has_active_template(db: Session, entity_type: str) -> bool:
    return compliance_templates_repo.get_active_template(db, entity_type=entity_type) is not None


def entity_values(db: Session, *, entity_type: str, entity_id: str) -> Optional[Dict[str, Any]]:
    """Reference id -> stored value for the active template, in field order.

    ``None`` when no template is active for the entity type.
    """
    active = compliance_templates_repo.get_active_template(db, entity_type=entity_type)
    if active is None:
        return None
    fields = compliance_templates_repo.list_fields(db, template_id=active.id)
    rows = compliance_templates_repo.list_values(
        db, entity_type=entity_type, entity_id=str(entity_id), field_ids=[f.id for f in fields]
    )
    stored = {r.field_id: r.value for r in rows if r.value is not None}
    return {f.reference_id: stored[f.id] for f in fields if f.id in stored}


# ----- customProperties helpers --------------------------------------------

def _is_prop(prop: Any, name: str) -> bool:
    return isinstance(prop, dict) and prop.get("property") == name


def _entry(custom_props: Any, name: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """The entry's mapping (or ``None``), and whether it was ignored for its size."""
    if isinstance(custom_props, dict):
        value = custom_props.get(name)
    elif isinstance(custom_props, list):
        value = next((p.get("value") for p in custom_props if _is_prop(p, name)), None)
    else:
        value = None
    if isinstance(value, str):
        if len(value) > MAX_ENTRY_BYTES:
            logger.warning("Compliance values entry %s over the size cap; ignored", name)
            return None, True
        try:
            value = json.loads(value)
        except ValueError:
            return None, False
    if not isinstance(value, dict):
        return None, False
    if len(value) > MAX_ENTRY_KEYS or len(json.dumps(value, default=str)) > MAX_ENTRY_BYTES:
        logger.warning("Compliance values entry %s over the size cap; ignored", name)
        return None, True
    return value, False


def read_entry(
    custom_props: Any, name: str = COMPLIANCE_VALUES_PROPERTY
) -> Optional[Dict[str, Any]]:
    """The entry's reference id -> value mapping, or ``None`` (absent, not a mapping
    or over the size cap). A JSON text is read too: data products store custom
    property values as text."""
    return _entry(custom_props, name)[0]


def without_entries(custom_props: Any) -> Any:
    """``custom_props`` without the values and unmatched-values entries."""
    if isinstance(custom_props, dict):
        return {k: v for k, v in custom_props.items() if k not in _ENTRY_PROPERTIES}
    if isinstance(custom_props, list):
        return [
            p for p in custom_props if not any(_is_prop(p, n) for n in _ENTRY_PROPERTIES)
        ]
    return custom_props


def without_unmatched(custom_props: Any) -> Any:
    """``custom_props`` without the unmatched-values entry (a create or an edit by a
    caller who may not write values can't set it)."""
    if isinstance(custom_props, dict):
        return {k: v for k, v in custom_props.items() if k != UNMATCHED_VALUES_PROPERTY}
    if isinstance(custom_props, list):
        return [p for p in custom_props if not _is_prop(p, UNMATCHED_VALUES_PROPERTY)]
    return custom_props


def _with_prop(custom_props: Any, name: str, values: Dict[str, Any]) -> Any:
    if isinstance(custom_props, dict):
        return {**custom_props, name: values}
    return [*(custom_props or []), {"property": name, "value": values}]


def apply_to_document(
    doc: Dict[str, Any], live: Optional[Dict[str, Any]], *, readable: bool
) -> None:
    """Export: put the live values in ``doc["customProperties"]``.

    A stored ``ontosComplianceValues`` entry is always replaced by the live values
    (or removed when there are none); the unmatched entry is kept. When the user
    may not read the values, neither entry is exported.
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


# ----- Export ---------------------------------------------------------------

def apply_product_export(
    db: Session, odps: Dict[str, Any], *, product_id: str, access: Optional[ValuesReadAccess]
) -> None:
    """Export: the values of a data product."""
    readable = access is not None and access.may_read_product()
    live = (
        entity_values(db, entity_type=DATA_PRODUCT_ENTITY_TYPE, entity_id=product_id)
        if readable else None
    )
    apply_to_document(odps, live, readable=readable)


# ----- Import ---------------------------------------------------------------

def apply_imported_values(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    values: Dict[str, Any],
    user_email: Optional[str],
) -> Tuple[List[str], Dict[str, Any]]:
    """Write imported values for the active template's fields.

    Upsert per field (other fields keep their values). Nulls are skipped (an
    import never clears a value). Returns the reference ids written and the
    values not written (unknown reference ids, values that don't fit the field).
    Flushes; the caller commits.
    """
    present = {k: v for k, v in values.items() if v is not None}
    active = compliance_templates_repo.get_active_template(db, entity_type=entity_type)
    if active is None:
        return [], present
    fields = compliance_templates_repo.list_fields(db, template_id=active.id)
    by_ref = {f.reference_id: f for f in fields}
    existing = {
        r.field_id: r
        for r in compliance_templates_repo.list_values(
            db, entity_type=entity_type, entity_id=str(entity_id),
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
                field_id=template_field.id, entity_type=entity_type, entity_id=str(entity_id),
                value=value, filled_by=user_email,
            ))
        else:
            row.value = value
            row.filled_by = user_email
            row.is_default = False  # an imported value is the user's, not the template's default
        written.append(reference_id)
    if rest:
        logger.debug(
            "%d imported compliance value(s) for %s %s not written (unknown field or invalid)",
            len(rest), entity_type, entity_id,
        )
    db.flush()
    return written, rest


def _write_in_savepoint(
    db: Session, imp: ComplianceImport, *, entity_type: str, entity_id: str,
    values: Dict[str, Any],
) -> Tuple[List[str], Dict[str, Any]]:
    """Write ``values`` in a savepoint; returns the reference ids written and what
    wasn't written (all of it on failure)."""
    try:
        with db.begin_nested():
            return apply_imported_values(
                db, entity_type=entity_type, entity_id=entity_id, values=values,
                user_email=imp.user_email,
            )
    except Exception:
        logger.warning(
            "Imported compliance values of %s %s not stored", entity_type, entity_id,
            exc_info=True,
        )
        return [], dict(values)


@dataclass(frozen=True)
class ProductEntries:
    """A product's compliance entries, detached from its document before it's stored.

    ``too_large``: an entry was ignored for its size (``MAX_ENTRY_KEYS`` /
    ``MAX_ENTRY_BYTES``).
    """
    values: Optional[Dict[str, Any]] = None
    carried: Optional[Dict[str, Any]] = None
    too_large: bool = False

    def present_values(self) -> Dict[str, Any]:
        return {k: v for k, v in (self.values or {}).items() if v is not None}

    def count(self) -> int:
        """How many values the entries hold (nulls aside)."""
        return len(self.present_values()) + len(self.carried or {})


@dataclass
class ProductValuesResult:
    """What an import did with a product's values: the reference ids written, and the
    coded notes ({code, params, message}) of the values it didn't write."""
    written: List[str] = field(default_factory=list)
    notes: List[Dict[str, Any]] = field(default_factory=list)


def _note(code: str, message: str, **params: Any) -> Dict[str, Any]:
    return {"code": code, "params": params, "message": message}


def _values(count: int, singular: str = "", plural: str = "") -> str:
    """``1 compliance value<singular>`` / ``N compliance values<plural>``."""
    return f"{count} compliance value{singular}" if count == 1 else (
        f"{count} compliance values{plural}"
    )


def unmatched_note(rest: Dict[str, Any]) -> Dict[str, Any]:
    """Values kept apart: no active template, an unknown reference id, or a value that
    doesn't fit its field."""
    ids = ", ".join(rest)
    return _note(
        "compliance_values_unmatched",
        f"Imported, but {_values(len(rest), ' was', ' were')} not written ({ids}): no "
        "field of the active template takes them. They're kept with the product.",
        count=len(rest), referenceIds=ids,
    )


def not_owner_note(count: int) -> Dict[str, Any]:
    return _note(
        "compliance_values_not_owner",
        f"Imported, but its {_values(count, ' was', ' were')} not written: only the "
        "product's owners or an admin can fill them. They're kept with the product.",
        count=count,
    )


def no_permission_note(count: int) -> Dict[str, Any]:
    return _note(
        "compliance_values_no_permission",
        f"Imported without its {_values(count)}: you can't edit compliance values.",
        count=count,
    )


def too_large_note() -> Dict[str, Any]:
    return _note(
        "compliance_values_too_large",
        f"Imported without its compliance values: the entry is over the limit of "
        f"{MAX_ENTRY_KEYS} fields or {MAX_ENTRY_BYTES // 1024} KB.",
        maxKeys=MAX_ENTRY_KEYS, maxKb=MAX_ENTRY_BYTES // 1024,
    )


def not_stored_note(count: int) -> Dict[str, Any]:
    return _note(
        "compliance_values_not_stored",
        f"Imported, but its {_values(count)} could not be stored. "
        "The server logs have the details.",
        count=count,
    )


def take_product_entries(product_data: Dict[str, Any]) -> ProductEntries:
    """Import: detach a product's values and unmatched-values entries before it's stored."""
    props = product_data.get("customProperties")
    values, values_too_large = _entry(props, COMPLIANCE_VALUES_PROPERTY)
    carried, carried_too_large = _entry(props, UNMATCHED_VALUES_PROPERTY)
    if props is not None:
        product_data["customProperties"] = without_entries(props)
    return ProductEntries(
        values=values, carried=carried, too_large=values_too_large or carried_too_large,
    )


def _may_edit_product(db: Session, imp: ComplianceImport, product_id: str) -> bool:
    """Whether the importer may edit the values of the created product (its stored row)."""
    product = db.get(DataProductDb, str(product_id))
    return product is not None and imp.may_edit(db, product)


def import_product_values(
    db: Session, *, product_id: str, entries: ProductEntries, imp: ComplianceImport,
) -> ProductValuesResult:
    """Import: write a stored product's values; keep what wasn't written (see the module).

    Returns the reference ids written and a note for each kind of value not
    written. Flushes; the caller commits, then records the ids on ``imp`` (the
    audit lists only committed values).
    """
    result = ProductValuesResult()
    if entries.too_large:
        result.notes.append(too_large_note())
    if not imp.can_write_values:
        # Nothing is written or kept for an importer without the values right
        if entries.count():
            result.notes.append(no_permission_note(entries.count()))
        return result
    rest = entries.present_values()
    if rest and not _may_edit_product(db, imp, product_id):
        result.notes.append(not_owner_note(len(rest)))
    elif rest:
        if has_active_template(db, DATA_PRODUCT_ENTITY_TYPE):
            result.written, rest = _write_in_savepoint(
                db, imp, entity_type=DATA_PRODUCT_ENTITY_TYPE, entity_id=str(product_id),
                values=rest,
            )
        if rest:
            result.notes.append(unmatched_note(rest))
    leftovers = {**(entries.carried or {}), **rest}
    if leftovers:
        db.add(CustomPropertyDb(
            product_id=str(product_id), property=UNMATCHED_VALUES_PROPERTY,
            value=json.dumps(leftovers, default=str),
        ))
    db.flush()
    return result


# ----- Permissions ----------------------------------------------------------

async def _has(
    request: Request, user: UserInfo, auth_manager: "AuthorizationManager",
    feature_id: str, level: FeatureAccessLevel,
) -> bool:
    # Imported here: src.common.authorization imports the managers that import this module.
    from src.common.authorization import PermissionChecker

    try:
        await PermissionChecker(feature_id, level)(request, user, auth_manager)
    except HTTPException as e:
        if e.status_code == status.HTTP_403_FORBIDDEN:
            return False
        raise
    return True


async def can_write_values(
    request: Request, user: UserInfo, auth_manager: "AuthorizationManager"
) -> bool:
    """Whether the caller has the values feature at READ_WRITE."""
    return await _has(
        request, user, auth_manager, VALUES_FEATURE_ID, FeatureAccessLevel.READ_WRITE
    )


async def import_access(
    request: Request, user: UserInfo, auth_manager: "AuthorizationManager"
) -> ComplianceImport:
    """The importer's rights: the values feature at READ_WRITE (write product values,
    and keep what can't be written), and who they are for the owner rule of each
    created product (admin, or owner of it)."""
    values_rw = await can_write_values(request, user, auth_manager)
    return ComplianceImport(
        user_email=user.email or user.username, can_write_values=values_rw,
        is_product_admin=product_read_rule.is_product_admin_or_denies(request, user),
        username=getattr(user, "username", None),
        groups=list(getattr(user, "groups", None) or []),
    )


async def read_access(
    request: Request, user: UserInfo, auth_manager: "AuthorizationManager"
) -> ValuesReadAccess:
    """The exporter's rights, as the values routes: the values feature at READ_ONLY."""
    values = await _has(
        request, user, auth_manager, VALUES_FEATURE_ID, FeatureAccessLevel.READ_ONLY
    )
    return ValuesReadAccess(values=values)
