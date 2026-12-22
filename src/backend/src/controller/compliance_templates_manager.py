"""Manager for Compliance Templates: validation + composed reads over the repository."""
import re
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.compliance_completeness import CompletenessResult, FieldSpec, check_completeness
from src.common.compliance_reconcile import FieldDesc, reconcile
from src.common.compliance_value_types import ValueTypeError, coerce_value
from src.common.logging import get_logger
from src.models.process_workflows import EntityType
from src.models.compliance_templates import (
    ComplianceFieldCreate,
    ComplianceFieldRead,
    ComplianceFieldUpdate,
    ComplianceTemplateCreate,
    ComplianceTemplateRead,
    ComplianceValueRead,
    ComplianceValueType,
    ComplianceValueWrite,
    EntityComplianceRead,
)
from src.repositories.compliance_templates_repository import compliance_templates_repo

logger = get_logger(__name__)

# Reference ids are validated slugs: lowercase alphanumerics and separators.
_REFERENCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class ComplianceTemplateError(ValueError):
    """Raised for validation failures; routes convert to HTTP 4xx."""


class ComplianceNotFoundError(ComplianceTemplateError):
    """A template or field that does not exist (HTTP 404)."""


class ComplianceUnknownEntityTypeError(ComplianceTemplateError):
    """A template bound to an entity type the app doesn't know (HTTP 400)."""


# The entity types the app knows. The column stays an open string, so a type added
# later needs only this enum; a typo is refused when a template is created or activated.
_KNOWN_ENTITY_TYPES = frozenset(t.value for t in EntityType)


def _assert_known_entity_type(entity_type: str) -> None:
    if entity_type not in _KNOWN_ENTITY_TYPES:
        raise ComplianceUnknownEntityTypeError("Unknown entity type.")


class ComplianceConflictError(ComplianceTemplateError):
    """A change that would destroy or contradict stored values (HTTP 409)."""


class ComplianceIncompleteError(CodedValueError):
    """A publish refused because mandatory compliance fields are unset. ``missing`` lists their labels."""

    code = 'compliance_incomplete'


def raise_if_incomplete(
    result: CompletenessResult, *, action: str = "publish", entity_type: str = "data_product",
) -> None:
    """The publish gate, shared by every publish path (routes, publish_product, workflow steps).

    Raises ``ComplianceIncompleteError`` unless ``result`` passed. ``action`` is what was
    refused: ``publish``, or ``reactivate`` (a published product or contract made active
    again by a status change); it is in the message and the params. ``entity_type``
    (``data_product`` or ``data_contract``) only names the entity in the English message.
    """
    if result.passed:
        return
    noun = "contract" if entity_type == "data_contract" else "product"
    lead = f"Cannot reactivate the {noun}" if action == "reactivate" else "Cannot publish"
    raise ComplianceIncompleteError(
        f"{lead}: required compliance fields are incomplete. " + " ".join(result.messages),
        missing=", ".join(result.missing),
        action=action,
    )


# Value types whose allowed values are the field's possible_values.
_VOCABULARY_TYPES = frozenset({ComplianceValueType.ENUM, ComplianceValueType.MULTI_ENUM})


def _parse_field_update(payload: dict) -> ComplianceFieldUpdate:
    """Parse a raw field-update body; a bad body is a 400 (ComplianceTemplateError), not a 422."""
    try:
        return ComplianceFieldUpdate.model_validate(payload)
    except ValidationError as e:
        problem = e.errors()[0]
        name = ".".join(str(part) for part in problem.get("loc", ())) or "update"
        if name == "value_type":
            raise ComplianceTemplateError("Unknown value type.")
        raise ComplianceTemplateError(f"Invalid value for '{name}': {problem.get('msg', 'invalid')}.")


class ComplianceVocabularyRequiredError(ComplianceTemplateError, CodedValueError):
    """An enum or multi_enum field without allowed values (HTTP 400)."""

    code = 'compliance_field_vocabulary_required'


class ComplianceVocabularyNotAllowedError(ComplianceTemplateError, CodedValueError):
    """Allowed values on a field whose type takes none (HTTP 400)."""

    code = 'compliance_field_vocabulary_not_allowed'


def _assert_vocabulary_fits_type(value_type: str, vocabulary: list[str] | None, label: str) -> None:
    """An enum or multi_enum field needs allowed values; no other type takes them.

    Run on create, add_field and update_field alike: an enum without values would make
    every value write fail, and a mandatory one would block every publish.
    """
    kind = ComplianceValueType(value_type)
    if kind in _VOCABULARY_TYPES:
        if not vocabulary:
            raise ComplianceVocabularyRequiredError(
                f"{label}: {kind.value} fields need at least one allowed value (possible_values).",
                label=label, valueType=kind.value,
            )
    elif vocabulary:
        raise ComplianceVocabularyNotAllowedError(
            f"{label}: only enum and multi_enum fields take possible_values.",
            label=label, valueType=kind.value,
        )


class ComplianceDuplicateReferenceIdError(ComplianceTemplateError, CodedValueError):
    """Two fields of a template with the same reference id (HTTP 400)."""

    code = 'compliance_field_duplicate_reference_id'


class ComplianceDuplicateKeyError(ComplianceTemplateError, CodedValueError):
    """Two fields of a template with the same key (HTTP 400)."""

    code = 'compliance_field_duplicate_key'


def _duplicate_reference_id(reference_id: str) -> ComplianceDuplicateReferenceIdError:
    return ComplianceDuplicateReferenceIdError(
        f"Duplicate reference id '{reference_id}' within template.", referenceId=reference_id,
    )


def _duplicate_key(key: str) -> ComplianceDuplicateKeyError:
    return ComplianceDuplicateKeyError(f"Duplicate field key '{key}' within template.", key=key)


def _validate_reference_id(reference_id: str) -> None:
    if not _REFERENCE_ID_RE.match(reference_id):
        raise ComplianceTemplateError(
            f"Invalid reference id '{reference_id}': must be a slug "
            "(lowercase letters, digits, '-' or '_', starting alphanumeric)."
        )


def _assert_unique_reference_ids(fields: list[ComplianceFieldCreate]) -> None:
    seen_refs, seen_keys = set(), set()
    for f in fields:
        _validate_reference_id(f.reference_id)
        if f.reference_id in seen_refs:
            raise _duplicate_reference_id(f.reference_id)
        if f.key in seen_keys:
            raise _duplicate_key(f.key)
        seen_refs.add(f.reference_id)
        seen_keys.add(f.key)


class ComplianceTemplatesManager:

    # ----- Template CRUD --------------------------------------------------

    def list_templates(self, db: Session, *, entity_type: str | None = None) -> list[ComplianceTemplateRead]:
        return [ComplianceTemplateRead.model_validate(t) for t in compliance_templates_repo.list_templates(db, entity_type=entity_type)]

    def get_template(self, db: Session, template_id: UUID) -> ComplianceTemplateRead | None:
        t = compliance_templates_repo.get_template(db, template_id)
        return ComplianceTemplateRead.model_validate(t) if t else None

    def create_template(self, db: Session, *, payload: ComplianceTemplateCreate, user_email: str | None) -> ComplianceTemplateRead:
        _assert_known_entity_type(payload.entity_type)
        _assert_unique_reference_ids(payload.fields)
        for f in payload.fields:
            _assert_vocabulary_fits_type(f.value_type, f.possible_values, f.label)
        template = compliance_templates_repo.create_template(
            db,
            name=payload.name,
            entity_type=payload.entity_type,
            description=payload.description,
            created_by=user_email,
        )
        for f in payload.fields:
            # Coerce the default against the field's type + vocabulary so it is
            # stored in canonical form and can never be an invalid value.
            try:
                default_value = coerce_value(f.value_type, f.default_value, f.possible_values)
            except ValueTypeError as e:
                db.rollback()
                raise ComplianceTemplateError(f"{f.label} default: {e}")
            compliance_templates_repo.add_field(
                db,
                template_id=template.id,
                group_title=f.group_title,
                group_order=f.group_order,
                key=f.key,
                label=f.label,
                reference_id=f.reference_id,
                value_type=f.value_type.value,
                possible_values=f.possible_values,
                default_value=default_value,
                hint_text=f.hint_text,
                is_mandatory=f.is_mandatory,
                field_order=f.field_order,
            )
        db.commit()
        db.refresh(template)
        return ComplianceTemplateRead.model_validate(template)

    def update_template(self, db: Session, *, template_id: UUID, update_data: dict) -> ComplianceTemplateRead:
        t = compliance_templates_repo.get_template(db, template_id)
        if not t:
            raise ComplianceNotFoundError("Template not found")
        compliance_templates_repo.update_template(db, db_obj=t, update_data=update_data)
        db.commit()
        db.refresh(t)
        return ComplianceTemplateRead.model_validate(t)

    def delete_template(self, db: Session, *, template_id: UUID) -> None:
        """Delete a template with its fields. Guarded like delete_field: refused while any product has values."""
        t = compliance_templates_repo.get_template(db, template_id)
        if not t:
            raise ComplianceNotFoundError("Template not found")
        if compliance_templates_repo.count_template_values(db, template_id=template_id) > 0:
            raise ComplianceConflictError(
                f"Cannot delete template '{t.name}': stored values exist. "
                f"Delete the values first."
            )
        compliance_templates_repo.delete_template(db, db_obj=t)
        db.commit()

    def set_active(self, db: Session, *, template_id: UUID, active: bool) -> ComplianceTemplateRead:
        t = compliance_templates_repo.get_template(db, template_id)
        if not t:
            raise ComplianceNotFoundError("Template not found")
        if active:
            _assert_known_entity_type(t.entity_type)
            compliance_templates_repo.activate_template(db, db_obj=t)
        else:
            compliance_templates_repo.deactivate_template(db, db_obj=t)
        db.commit()
        db.refresh(t)
        return ComplianceTemplateRead.model_validate(t)

    # ----- Field CRUD (safe & destructive) -----------------------------------

    def add_field(self, db: Session, *, template_id: UUID, payload: ComplianceFieldCreate) -> ComplianceFieldRead:
        """Add a field to a template. Safe to call on active template."""
        t = compliance_templates_repo.get_template(db, template_id)
        if not t:
            raise ComplianceNotFoundError("Template not found")
        _validate_reference_id(payload.reference_id)

        # Ensure unique reference_id and key within template
        existing_fields = compliance_templates_repo.list_fields(db, template_id=template_id)
        for f in existing_fields:
            if f.reference_id == payload.reference_id:
                raise _duplicate_reference_id(payload.reference_id)
            if f.key == payload.key:
                raise _duplicate_key(payload.key)
        _assert_vocabulary_fits_type(payload.value_type, payload.possible_values, payload.label)

        # Coerce default against type + vocabulary
        try:
            default_value = coerce_value(payload.value_type, payload.default_value, payload.possible_values)
        except ValueTypeError as e:
            raise ComplianceTemplateError(f"{payload.label} default: {e}")

        field = compliance_templates_repo.add_field(
            db,
            template_id=template_id,
            group_title=payload.group_title,
            group_order=payload.group_order,
            key=payload.key,
            label=payload.label,
            reference_id=payload.reference_id,
            value_type=payload.value_type.value,
            possible_values=payload.possible_values,
            default_value=default_value,
            hint_text=payload.hint_text,
            is_mandatory=payload.is_mandatory,
            field_order=payload.field_order,
        )
        db.commit()
        return ComplianceFieldRead.model_validate(field)

    def update_field(self, db: Session, *, field_id: UUID, template_id: UUID | None = None, payload: dict) -> ComplianceFieldRead:
        """Update a field's attributes: safe ones always, value_type / vocabulary when they are safe.

        Safe (persisted): label, hint, default, mandatory, group order, adding enum values,
        and any value_type / vocabulary change while no stored values exist.
        Unsafe (``ComplianceConflictError``, 409): changing value_type, or removing enum
        values, while stored values exist. A malformed body or an inconsistent type and
        vocabulary is a ``ComplianceTemplateError`` (400).

        The whole update is checked before anything is written, and the response model is
        built before the commit: a value that can't be read back must never be committed.
        """
        field = compliance_templates_repo.get_field(db, field_id)
        if not field or (template_id is not None and field.template_id != template_id):
            # A field of another template is not found through this template's URL
            raise ComplianceNotFoundError("Field not found")

        changes = _parse_field_update(payload).model_dump(exclude_unset=True)
        # Identity fields: the editor sends them, but writing them would orphan stored values.
        changes.pop("key", None)
        changes.pop("reference_id", None)
        if "value_type" in changes:
            changes["value_type"] = changes["value_type"].value

        # Detect destructive changes: value_type change or possible_values narrowing
        has_stored_values = compliance_templates_repo.count_field_values(db, field_id=field_id) > 0
        if has_stored_values:
            if "value_type" in changes and changes["value_type"] != field.value_type:
                raise ComplianceConflictError(
                    f"Cannot change field value type when stored values exist. "
                    f"Either delete stored values or use a new field."
                )
            # Removing enum values is unsafe while values exist; adding them is not.
            # An explicit null clears the whole vocabulary, which removes every value.
            if "possible_values" in changes and field.possible_values:
                removed = set(field.possible_values) - set(changes["possible_values"] or [])
                if removed:
                    raise ComplianceConflictError(
                        f"Cannot remove enum values {sorted(removed)} when stored values exist. "
                        f"Edit the stored values first."
                    )

        if "value_type" in changes or "possible_values" in changes:
            _assert_vocabulary_fits_type(
                changes.get("value_type", field.value_type),
                changes.get("possible_values", field.possible_values),
                changes.get("label", field.label),
            )

        # Re-coerce default if value_type or possible_values changed
        if "value_type" in changes or "possible_values" in changes or "default_value" in changes:
            new_value_type = changes.get("value_type", field.value_type)
            new_possible_values = changes.get("possible_values", field.possible_values)
            new_default = changes.get("default_value", field.default_value)
            try:
                changes["default_value"] = coerce_value(new_value_type, new_default, new_possible_values)
            except ValueTypeError as e:
                raise ComplianceTemplateError(f"Default value error: {e}")

        # The editor sends value_type and possible_values on every save: only a changed type or a
        # vocabulary that lost values can leave a stored default behind.
        new_value_type = changes.get("value_type", field.value_type)
        new_vocabulary = changes.get("possible_values", field.possible_values)
        vocabulary_shrank = bool(set(field.possible_values or []) - set(new_vocabulary or []))
        if new_value_type != field.value_type or vocabulary_shrank:
            self._drop_stale_defaults(db, field=field, value_type=new_value_type, vocabulary=new_vocabulary)

        updated = compliance_templates_repo.update_field(db, field_id=field_id, update_data=changes)
        read = ComplianceFieldRead.model_validate(updated)
        db.commit()
        return read

    @staticmethod
    def _drop_stale_defaults(db: Session, *, field, value_type: str, vocabulary: list[str] | None) -> None:
        """Delete the field's untouched default rows that the new type or vocabulary doesn't fit.

        They don't lock the field (only users' values do), so a type change or a narrowed
        vocabulary may leave them behind: a type change drops them all, a narrowed
        vocabulary those holding a removed value. The next reconcile stores the new default.
        """
        type_changed = value_type != field.value_type
        for row in compliance_templates_repo.list_default_values(db, field_id=field.id):
            if not type_changed:
                try:
                    coerce_value(value_type, row.value, vocabulary)
                    continue
                except ValueTypeError:
                    pass
            db.delete(row)
        db.flush()

    def delete_field(self, db: Session, *, field_id: UUID, template_id: UUID | None = None) -> None:
        """Delete a field. Guarded: cannot delete if stored values exist."""
        field = compliance_templates_repo.get_field(db, field_id)
        if not field or (template_id is not None and field.template_id != template_id):
            # A field of another template is not found through this template's URL
            raise ComplianceNotFoundError("Field not found")

        # Guard: check for stored values
        has_stored_values = compliance_templates_repo.count_field_values(db, field_id=field_id) > 0
        if has_stored_values:
            raise ComplianceConflictError(
                f"Cannot delete field '{field.label}': stored values exist. "
                f"Delete the values first."
            )

        compliance_templates_repo.delete_field(db, field_id=field_id)
        db.commit()

    def reorder_fields(self, db: Session, *, template_id: UUID, order_map: list[dict]) -> list[ComplianceFieldRead]:
        """Reorder fields and groups. Safe: produces new ordinals without side effects."""
        t = compliance_templates_repo.get_template(db, template_id)
        if not t:
            raise ComplianceNotFoundError("Template not found")

        fields = compliance_templates_repo.reorder_fields(db, template_id=template_id, order_map=order_map)
        db.commit()
        return [ComplianceFieldRead.model_validate(f) for f in fields]

    # ----- Composed read + replace-all write ------------------------------

    def read_for_entity(self, db: Session, *, entity_type: str, entity_id: str) -> EntityComplianceRead:
        """Return { template, fields, values } for the active template of an entity type.

        Fields and values are those of the active template only; with no active
        template the result is empty. Values of a deactivated template's fields
        stay stored and show again when it is reactivated.
        """
        active = compliance_templates_repo.get_active_template(db, entity_type=entity_type)
        if not active:
            return EntityComplianceRead(template=None, fields=[], values=[])

        fields = compliance_templates_repo.list_fields(db, template_id=active.id)
        field_ids = [f.id for f in fields]
        ref_by_field = {f.id: f.reference_id for f in fields}
        value_rows = compliance_templates_repo.list_values(
            db, entity_type=entity_type, entity_id=entity_id, field_ids=field_ids
        )
        values = [
            ComplianceValueRead(
                field_id=v.field_id,
                reference_id=ref_by_field.get(v.field_id, ""),
                entity_type=v.entity_type,
                entity_id=v.entity_id,
                value=v.value,
                filled_by=v.filled_by,
                filled_at=v.filled_at,
            )
            for v in value_rows
        ]
        return EntityComplianceRead(
            template=ComplianceTemplateRead.model_validate(active),
            fields=[ComplianceFieldRead.model_validate(f) for f in fields],
            values=values,
        )

    def replace_values(
        self,
        db: Session,
        *,
        entity_type: str,
        entity_id: str,
        writes: list[ComplianceValueWrite],
        user_email: str | None,
    ) -> EntityComplianceRead:
        """Replace-all write of an entity's values against the active template."""
        active = compliance_templates_repo.get_active_template(db, entity_type=entity_type)
        if not active:
            raise ComplianceTemplateError(f"No active compliance template for entity type '{entity_type}'.")
        fields = compliance_templates_repo.list_fields(db, template_id=active.id)
        valid_field_ids = {f.id for f in fields}
        fields_by_id = {f.id: f for f in fields}

        # Validate/coerce each written value against its field's type + vocabulary.
        values_by_field: dict = {}
        for w in writes:
            field = fields_by_id.get(w.field_id)
            if field is None:
                # Unknown field ids are ignored by the repository's replace-all.
                continue
            try:
                values_by_field[w.field_id] = coerce_value(
                    field.value_type, w.value, field.possible_values
                )
            except ValueTypeError as e:
                raise ComplianceTemplateError(f"{field.label}: {e}")
        compliance_templates_repo.replace_values(
            db,
            entity_type=entity_type,
            entity_id=entity_id,
            valid_field_ids=valid_field_ids,
            values_by_field=values_by_field,
            filled_by=user_email,
        )
        db.commit()
        return self.read_for_entity(db, entity_type=entity_type, entity_id=entity_id)

    # ----- Completeness ---------------------------------------------------

    def check_completeness(self, db: Session, *, entity_type: str, entity_id: str) -> CompletenessResult:
        """Run the completeness check for an entity against its active template.

        Returns a result with ``applicable=False`` semantics handled by the
        caller: when no template is active, this returns a passing result over
        zero fields (nothing to complete).
        """
        active = compliance_templates_repo.get_active_template(db, entity_type=entity_type)
        if not active:
            return CompletenessResult(passed=True)
        fields = compliance_templates_repo.list_fields(db, template_id=active.id)
        field_ids = [f.id for f in fields]
        value_rows = compliance_templates_repo.list_values(
            db, entity_type=entity_type, entity_id=entity_id, field_ids=field_ids
        )
        stored = {v.field_id: v.value for v in value_rows}
        specs = [
            FieldSpec(
                field_id=f.id,
                label=f.label,
                value_type=f.value_type,
                is_mandatory=f.is_mandatory,
                default_value=f.default_value,
            )
            for f in fields
        ]
        return check_completeness(specs, stored)

    def reconcile_entity(
        self,
        db: Session,
        *,
        entity_type: str,
        entity_id: str,
        user_email: str | None,
    ) -> None:
        """Reconcile an entity's compliance values: materialize defaults for fields without rows.

        Gets the active template; if none, no-op. Lists fields and existing value rows;
        calls the pure reconciler to decide which defaults to insert. Inserts ONLY the
        proposed default rows (coerced via coerce_value), never modifying existing rows.

        Designed to be called on every entity update (e.g., Data Product save). Failures
        are logged as warnings and never break the entity update.

        Args:
            db: Database session.
            entity_type: Entity type (e.g., "data_product").
            entity_id: Entity id.
            user_email: Email of the user performing the reconciliation (for filled_by).
        """
        try:
            # In a savepoint: a failed query or flush rolls back only the reconcile, so the
            # caller's session (the product update) can still commit
            with db.begin_nested():
                self._materialize_defaults(
                    db, entity_type=entity_type, entity_id=entity_id, user_email=user_email,
                )
        except Exception as e:
            # Non-fatal: log warning but never break the entity update
            logger.warning(
                f"Compliance reconcile failed for {entity_type} {entity_id}: {e}"
            )

    def _materialize_defaults(
        self, db: Session, *, entity_type: str, entity_id: str, user_email: str | None,
    ) -> None:
        """reconcile_entity's work: insert the default rows the reconciler proposes."""
        active = compliance_templates_repo.get_active_template(db, entity_type=entity_type)
        if not active:
            return  # No template, nothing to reconcile

        fields = compliance_templates_repo.list_fields(db, template_id=active.id)
        if not fields:
            return  # No fields, nothing to reconcile

        field_ids = [f.id for f in fields]
        existing_rows = compliance_templates_repo.list_values(
            db, entity_type=entity_type, entity_id=entity_id, field_ids=field_ids
        )
        existing_field_ids = {v.field_id for v in existing_rows}

        # Convert to pure reconciler input
        field_descs = [
            FieldDesc(
                field_id=f.id,
                value_type=f.value_type,
                default_value=f.default_value,
            )
            for f in fields
        ]

        # Get reconcile actions
        actions = reconcile(field_descs, existing_field_ids)
        if not actions:
            return  # No defaults to materialize

        # Insert proposed default rows
        fields_by_id = {f.id: f for f in fields}
        for action in actions:
            field = fields_by_id.get(action.field_id)
            if not field:
                continue
            # Coerce the default value (should already be canonical, but re-coerce for safety)
            try:
                coerced_value = coerce_value(
                    field.value_type, action.value, field.possible_values
                )
            except ValueTypeError as e:
                logger.warning(
                    f"Failed to coerce default for field {action.field_id} during reconcile: {e}"
                )
                continue
            # Insert the row
            compliance_templates_repo.add_value(
                db,
                field_id=action.field_id,
                entity_type=entity_type,
                entity_id=entity_id,
                value=coerced_value,
                filled_by=user_email,
                is_default=True,
            )
        db.flush()  # Flush but don't commit — caller commits
        logger.info(
            f"Reconciled {len(actions)} default value(s) for {entity_type} {entity_id}"
        )

    def has_active_template(self, db: Session, *, entity_type: str) -> bool:
        return compliance_templates_repo.get_active_template(db, entity_type=entity_type) is not None


compliance_templates_manager = ComplianceTemplatesManager()
