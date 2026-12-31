"""
ODPS v1.0.0 Data Products Manager

This module implements the business logic layer for ODPS v1.0.0 Data Products.
Handles product creation, updates, versioning, contract integration, and search indexing.
"""

import asyncio
import json
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set
from uuid import UUID
from pathlib import Path

from src.controller.entity_data_cleanup import remove_entity_data
from src.common.timestamps import utc_now
from src.common.read_projection import ReadProjection
from src.common.api_errors import CodedValueError, VersioningRequiredError
from src.common.notification_i18n import notification_i18n_data
from src.common.product_read_rule import caller_identities, owns_draft

SOURCE_ID_PROPERTY = "sourceId"
# Reserved id round-trip keys (#853). ontosOriginalId folds in the legacy sourceId
# convention (both written during the transition; either read); ontosEntityId is the
# current Ontos primary key, re-derived on export so a re-import can detect/rebind.
ONTOS_ORIGINAL_ID_PROPERTY = "ontosOriginalId"
ONTOS_ENTITY_ID_PROPERTY = "ontosEntityId"


def _is_valid_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError):
        return False


class ProductNotSubscribableError(CodedValueError):
    """A product is not in a subscribable status (only active is).

    ``str()`` is the English message; ``code`` and ``params`` (the status
    and optional replacement product info) let the UI show it in the user's
    language.
    """

    code = 'product_not_subscribable'

    def __init__(
        self,
        status: str,
        product_name: Optional[str] = None,
        replacement_product_id: Optional[str] = None,
        replacement_product_name: Optional[str] = None,
    ):
        message = (
            f"Cannot subscribe to {product_name or 'product'} in status "
            f"'{status}'. Product must be in one of: active"
        )
        super().__init__(
            message,
            status=status,
            productName=product_name or '',
            replacementProductId=replacement_product_id or '',
            replacementProductName=replacement_product_name or '',
        )


def _canonical_uuid(value: str) -> Optional[str]:
    """Return the canonical lowercase hyphenated form of a UUID string, or None.

    Mirrors `data_contracts_manager._canonical_uuid` (#853 review item 2):
    guards the import duplicate check against case/braced/urn/hyphenless
    spellings that would otherwise create a second identity for the same UUID.
    """
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError):
        return None


# The ODPS spelling of the seeded product types, whose keys are kebab-case
_ODPS_TYPE_SPELLING = {'source-aligned': 'sourceAligned', 'consumer-aligned': 'consumerAligned'}


def _odps_custom_property(cp: Any, nested_ids: bool = False) -> Dict[str, Any]:
    """A stored custom property as an ODPS ``customProperties`` item (the API model
    reads the value back with its JSON type). ``nested_ids``: the version has the
    ``id`` and ``vendor`` of an item (ODPS v1.1.0)."""
    item: Dict[str, Any] = {"property": cp.property, "value": cp.value}
    if getattr(cp, 'description', None):
        item["description"] = cp.description
    if nested_ids:
        if getattr(cp, 'elementId', None):
            item["id"] = cp.elementId
        if getattr(cp, 'vendor', None):
            item["vendor"] = cp.vendor
    return item


def _port_ontos_properties(port: Any) -> List[Dict[str, Any]]:
    """The stored output port fields ODPS has no place for, as ``ontos*`` custom properties."""
    props: List[Dict[str, Any]] = []
    if port.status:
        props.append({"property": ONTOS_PORT_STATUS_PROPERTY, "value": port.status})
    server = port.server.model_dump(by_alias=True, exclude_none=True) if port.server else None
    if server:
        props.append({"property": ONTOS_PORT_SERVER_PROPERTY, "value": server})
    if port.containsPii:
        props.append({"property": ONTOS_PORT_CONTAINS_PII_PROPERTY, "value": True})
    if port.autoApprove:
        props.append({"property": ONTOS_PORT_AUTO_APPROVE_PROPERTY, "value": True})
    if port.deliveryMethodId:
        props.append({
            "property": ONTOS_PORT_DELIVERY_METHOD_PROPERTY, "value": str(port.deliveryMethodId),
        })
    return props + _port_asset_properties(port)


def _port_asset_properties(port: Any) -> List[Dict[str, Any]]:
    """A port's Databricks asset (an Ontos extension), as ``ontos*`` custom properties."""
    return [
        {"property": prop, "value": value}
        for prop, value in (
            (ONTOS_PORT_ASSET_TYPE_PROPERTY, port.assetType),
            (ONTOS_PORT_ASSET_IDENTIFIER_PROPERTY, port.assetIdentifier),
        ) if value
    ]


def _odps_authoritative_definition(ad: Any, nested_ids: bool = False) -> Dict[str, Any]:
    item = {"url": ad.url, "type": ad.type}
    if getattr(ad, 'description', None):
        item["description"] = ad.description
    if nested_ids and getattr(ad, 'elementId', None):
        item["id"] = ad.elementId
    return item


def _note_unexported_odps_fields(item: Any, document: Dict[str, Any], api_version: str) -> None:
    """Note on an imported product's item the ODPS v1.1.0 fields its document holds: Ontos
    keeps them, the export of its (older) apiVersion leaves them out."""
    fields = odps_versions.unexported_features({**document, 'apiVersion': api_version})
    if not fields:
        return
    params = {'apiVersion': api_version, 'fields': ', '.join(fields),
              'latestVersion': odps_versions.LATEST_ODPS_VERSION}
    message = (
        f"Kept, but left out of its ODPS {api_version} export (fields of a newer version): "
        f"{params['fields']}. Set apiVersion to {params['latestVersion']} in the file to "
        "export them."
    )
    if item.code:
        item.notes = (item.notes or []) + [
            {'code': 'odps_fields_not_exported', 'params': params, 'message': message}
        ]
        item.message = f"{item.message} {message}" if item.message else message
    else:
        item.message, item.code, item.params = message, 'odps_fields_not_exported', params


def _odps_element_extras(
    element: Any, version: Optional[str], *,
    extra_properties: Optional[List[Dict[str, Any]]] = None,
    only: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """The per-element metadata of a port, SBOM, support channel or team member as ODPS
    fields: ``tags``, ``customProperties`` (``extra_properties`` first), definitions and,
    where ``version`` has them, ``id``, ``deprecated``, ``synonyms`` and ``context``."""
    nested = odps_versions.supports('nested_id', version)
    fields: Dict[str, Any] = {
        "tags": list(getattr(element, 'tags', None) or []),
        "customProperties": (extra_properties or []) + [
            _odps_custom_property(cp, nested)
            for cp in getattr(element, 'customProperties', None) or []
        ],
        "authoritativeDefinitions": [
            _odps_authoritative_definition(ad, nested)
            for ad in getattr(element, 'authoritativeDefinitions', None) or []
        ],
    }
    if odps_versions.supports('element_id', version):
        fields["id"] = getattr(element, 'elementId', None)
    if odps_versions.supports('deprecated', version):
        fields["deprecated"] = getattr(element, 'deprecated', None)
    if odps_versions.supports('synonyms', version):
        fields["synonyms"] = getattr(element, 'synonyms', None)
    if odps_versions.supports('context', version):
        fields["context"] = getattr(element, 'context', None)
    return fields if only is None else {k: v for k, v in fields.items() if k in only}


# What an SBOM, a support channel and a team member carry besides their own fields
_SBOM_FIELDS = ("id", "tags", "customProperties", "authoritativeDefinitions")


def _odps_timestamp(value: Any) -> Optional[str]:
    """ISO 8601 UTC timestamp for ``productCreatedTs`` (naive values are UTC)."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _odps_non_empty(**fields: Any) -> Dict[str, Any]:
    """The given fields, without the ones that are None or empty (False and 0 stay)."""
    return {k: v for k, v in fields.items() if v is not None and v != '' and v != []}


def _upsert_custom_property(data: Dict[str, Any], prop: str, value: Any) -> None:
    """Set a customProperties entry on a product/contract payload dict, tolerating the
    list-of-{property,value} form and the legacy {key: value} dict form."""
    cprops = data.get('customProperties')
    if isinstance(cprops, dict):
        cprops[prop] = value
        return
    if not isinstance(cprops, list):
        cprops = []
    cprops = [c for c in cprops if not (isinstance(c, dict) and c.get('property') == prop)]
    cprops.append({"property": prop, "value": value})
    data['customProperties'] = cprops

import yaml
from pydantic import ValidationError
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session
from sqlalchemy.exc import ResourceClosedError, SQLAlchemyError

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound, PermissionDenied

from src.models.data_products import (
    DataProduct as DataProductApi,
    DataProductCreate,
    DataProductUpdate,
    DataProductStatus,
    Description,
    AuthoritativeDefinition,
    CustomProperty,
    InputPort,
    OutputPort,
    ManagementPort,
    Support,
    Team,
    TeamMember,
    GenieSpaceRequest,
    NewVersionRequest,
    Subscription,
    SubscriptionCreate,
    SubscriptionResponse,
    SubscriberInfo,
    SubscribersListResponse,
    OnBehalfOf,
    ONTOS_PORT_STATUS_PROPERTY,
    ONTOS_PORT_SERVER_PROPERTY,
    ONTOS_PORT_CONTAINS_PII_PROPERTY,
    ONTOS_PORT_AUTO_APPROVE_PROPERTY,
    ONTOS_PORT_DELIVERY_METHOD_PROPERTY,
    ONTOS_PORT_ASSET_TYPE_PROPERTY,
    ONTOS_PORT_ASSET_IDENTIFIER_PROPERTY,
    ONTOS_OWNER_TEAM_PROPERTY,
)
from src.models.assets import public_properties
from src.models.import_results import (
    BatchImportResult, ImportDeliveryResult, ImportItemResult, UnparseableImportFile,
)
from src.common.entity_kind import classify_import_entity, describe_import_entity
from src.common.api_errors import CodedValueError
from src.common import odps_extras, odps_versions
from src.common.lifecycle_status import (
    check_status_unchanged,
)
from src.controller.lifecycle_service import NAMED_ACTIONS, lifecycle_service
from src.models.users import UserInfo
from src.repositories.data_products_repository import data_product_repo, subscription_repo
from src.common.uc_tag_sync_trigger import request_uc_tag_sync_after_transition
from src.repositories.teams_repository import team_repo
from src.repositories.entity_domain_association_repository import entity_domain_repo
from src.controller.domain_export_adapter import (
    domain_export_adapter,
    ONTOS_ORIGINAL_DOMAIN_PROPERTY,
    original_domain_strings_from_props,
)
from src.controller.lifecycle_fields import (
    DeprecationDetails,
    ImportedLifecycleError,
    ImportLinks,
    add_import_notes,
    apply_lifecycle_fields,
    check_lifecycle_fields,
    imported_lifecycle_columns,
    lifecycle_custom_properties,
    lifecycle_trigger_data,
    peek_lifecycle_replacement,
    pop_lifecycle_custom_properties,
    requested_deprecation,
    audit_approved_lifecycle_change,
    set_lifecycle_columns,
)
from src.repositories.genie_spaces_repository import genie_space_repo
from src.models.genie_spaces import GenieSpaceCreate
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
from src.common.search_registry import searchable_asset
from src.controller.notifications_manager import NotificationsManager
from src.controller.tags_manager import TagsManager
from src.repositories.tags_repository import entity_tag_repo
from src.models.tags import AssignedTag, AssignedTagCreate, DEFAULT_NAMESPACE_NAME
from src.common.logging import get_logger
from src.common.database import get_session_factory
from src.common import genie_client
from src.common.delivery_mixin import DeliveryMixin
from src.repositories.entity_relationships_repository import entity_relationship_repo
from src.repositories.assets_repository import asset_repo
from src.repositories.data_product_types_repository import (
    data_product_types_repo,
    normalize_type_key,
    type_label_for,
)
from src.controller.compliance_templates_manager import compliance_templates_manager, raise_if_incomplete
from src.controller import compliance_template_exchange
from src.models.data_products import SHOW_COMPLIANCE_UNMATCHED

logger = get_logger(__name__)


class UnknownDataProductTypeError(CodedValueError):
    """A product type key that doesn't exist or has been deactivated."""

    code = 'unknown_data_product_type'

    def __init__(self, key: str):
        super().__init__(f"Unknown or inactive data product type: '{key}'", key=key)


# The product type lives on data_products.product_type_id. Payloads and ODPS
# files carry it as this custom property (or a root `productType`, as early
# ODPS drafts did); it's moved onto the FK on write and added back on read.
PRODUCT_TYPE_PROPERTY = 'productType'
ROOT_TYPE_FIELD = 'type'


def _pop_product_type(data: dict[str, Any]) -> tuple[bool, Any]:
    """Remove the product type from a create/update payload.

    Returns ``(sent, value)``: ``sent`` is True when the payload says anything
    about the type (an ODPS v1.1.0 root ``type``, a ``productType`` root field, or a
    ``customProperties``
    list or dict, which replaces the stored properties). A ``customProperties``
    without a ``productType`` therefore clears the type. ``value`` is the first
    non-empty value found, or None.
    """
    values = []
    sent = False
    if ROOT_TYPE_FIELD in data:
        # ODPS v1.1.0 `type`; wins over the productType of earlier exports
        sent = True
        values.append(data.pop(ROOT_TYPE_FIELD))
    if PRODUCT_TYPE_PROPERTY in data:
        sent = True
        values.append(data.pop(PRODUCT_TYPE_PROPERTY))
    cprops = data.get('customProperties')
    if isinstance(cprops, list):
        sent = True
        kept = []
        for cp in cprops:
            if isinstance(cp, dict) and cp.get('property') == PRODUCT_TYPE_PROPERTY:
                values.append(cp.get('value'))
            elif isinstance(cp, CustomProperty) and cp.property == PRODUCT_TYPE_PROPERTY:
                values.append(cp.value)
            else:
                kept.append(cp)
        data['customProperties'] = kept
    elif isinstance(cprops, dict):
        sent = True
        if PRODUCT_TYPE_PROPERTY in cprops:
            values.append(cprops.pop(PRODUCT_TYPE_PROPERTY))
    value = next((v for v in values if v not in (None, '')), None)
    return sent, value


_PRODUCT_API_INPUT_NAMES = frozenset(
    key for name, field in DataProductApi.model_fields.items()
    for key in (name, field.alias) if isinstance(key, str)
)


def _apply_product_type(product_api: DataProductApi, db_obj: Any) -> DataProductApi:
    """Add the product's type (from the FK) to its customProperties."""
    product_type = getattr(db_obj, 'product_type', None)
    props = [
        cp for cp in (product_api.customProperties or [])
        if cp.property != PRODUCT_TYPE_PROPERTY
    ]
    if product_type is not None:
        props.append(CustomProperty(property=PRODUCT_TYPE_PROPERTY, value=product_type.key))
    product_api.customProperties = props or None
    return product_api


def _set_product_type(db: Session, db_obj: Any, value: Any, *, create_missing: bool = False) -> None:
    """Point ``db_obj`` at the type ``value`` names; an empty value clears it.

    Only an import (``create_missing``) adds a type that doesn't exist yet,
    flagged ``is_imported``. Otherwise the type must be active, or be the one
    the product already has, so that writing a product doesn't create or reuse
    reference data the ``settings-data-product-types`` feature manages.

    Raises:
        UnknownDataProductTypeError: Without ``create_missing``, for a type that
            doesn't exist, or is deactivated and isn't the product's current one.
    """
    if create_missing:
        product_type = data_product_types_repo.resolve_or_create_imported(db, value)
    else:
        key = normalize_type_key(value)
        product_type = data_product_types_repo.get_by_key(db, key) if key is not None else None
        if key is not None and (
            product_type is None
            or (not product_type.is_active and product_type.id != db_obj.product_type_id)
        ):
            raise UnknownDataProductTypeError(type_label_for(value) or key)
    db_obj.product_type_id = product_type.id if product_type is not None else None
    db_obj.product_type = product_type
    db.flush()


def _dataset_tag_string(tag) -> str:
    """A dataset's tag as one string, as the asset CSV writes it: a default-namespace tag
    by name, another by its FQN (so same-named tags of two namespaces stay apart), and
    ``=value`` when it has one."""
    bare = (getattr(tag, 'namespace_name', DEFAULT_NAMESPACE_NAME) == DEFAULT_NAMESPACE_NAME
            and '/' not in tag.tag_name)
    name = tag.tag_name if bare else (getattr(tag, 'fully_qualified_name', None) or tag.tag_name)
    value = getattr(tag, 'assigned_value', None)
    return name if value is None else f"{name}={value}"


@searchable_asset
class DataProductsManager(DeliveryMixin, SearchableAsset):
    """Manager for ODPS v1.0.0 Data Products.
    
    Inherits DeliveryMixin to support automatic delivery of changes
    to configured delivery modes (Direct, Indirect, Manual).
    """
    
    # DeliveryMixin configuration
    DELIVERY_ENTITY_TYPE = "DataProduct"
    def __init__(
        self,
        db: Session,
        ws_client: Optional[WorkspaceClient] = None,
        notifications_manager: Optional[NotificationsManager] = None,
        tags_manager: Optional[TagsManager] = None
    ):
        """
        Initializes the DataProductsManager for ODPS v1.0.0.

        Args:
            db: SQLAlchemy Session for database operations.
            ws_client: Optional Databricks WorkspaceClient for SDK operations.
            notifications_manager: Optional NotificationsManager instance.
            tags_manager: Optional TagsManager for tag operations.
        """
        self._db = db
        self._ws_client = ws_client
        self._repo = data_product_repo
        self._notifications_manager = notifications_manager
        self._tags_manager = tags_manager
        self._entity_tag_repo = entity_tag_repo

        if not self._ws_client:
            logger.warning("WorkspaceClient not provided to DataProductsManager. SDK operations might fail.")
        if not self._notifications_manager:
            logger.warning("NotificationsManager not provided. Notifications will not be sent.")
        if not self._tags_manager:
            logger.warning("TagsManager not provided. Tag operations will not be available.")

    def _attach_domains(self, api_obj, db: Optional[Session] = None, preloaded_domains=None):
        """Populate a DataProduct API model's domain fields from the junction table.

        Callers that operate on an explicit session (clone/new-version/import) must pass
        that ``db`` so associations written-but-not-yet-committed on it are visible;
        otherwise the manager's own session is used.

        ``preloaded_domains`` lets a batch caller (e.g. ``list_products``) hand in the
        already-loaded ``[AssignedDomain, ...]`` for this product, avoiding a per-row
        query (N+1) — mirrors the search-index batch path.
        """
        if api_obj is None or not getattr(api_obj, "id", None):
            return api_obj
        session = db if db is not None else self._db
        try:
            assigned = preloaded_domains if preloaded_domains is not None else entity_domain_repo.get_domains_for_entity(
                session, entity_type="data_product", entity_id=str(api_obj.id)
            )
            api_obj.domain_ids = [d.domain_id for d in assigned]
            primary = next((d for d in assigned if d.is_primary), None)
            api_obj.primary_domain_id = primary.domain_id if primary else None
            api_obj.domain = primary.domain_name if primary else None
        except Exception as e:
            logger.warning(f"Failed to attach domains for product {getattr(api_obj, 'id', '?')}: {e}")
        return api_obj

    def _resolve_product_domain_assignment(
        self,
        data: dict,
        db: Optional[Session] = None,
        create_missing: bool = False,
        created_by: Optional[str] = None,
    ) -> tuple:
        """Resolve a product payload to (domain_ids, primary_domain_id).

        Prefers domain_ids + primary_domain_id; falls back to the legacy single ``domain``
        (which may be a domain ID or name). Names are resolved via the data domain repo.
        Uses the caller's ``db`` session when provided so resolution sees rows written in
        the same request transaction. When ``create_missing`` is set, unresolved names in
        the round-trip/ODCS-standard path are auto-created (the opt-in import toggle, #851).
        """
        from src.repositories.data_domain_repository import data_domain_repo
        session = db if db is not None else self._db

        def _resolve_one(value):
            if not value:
                return None
            if data_domain_repo.get(session, value):
                return value
            byname = data_domain_repo.get_by_name(session, name=value)
            return byname.id if byname else None

        # 1. App/API snake_case payload (create/edit forms, batch import rows).
        raw_ids = data.get('domain_ids')
        if isinstance(raw_ids, list) and raw_ids:
            resolved = [r for r in (_resolve_one(str(x)) for x in raw_ids) if r]
            primary = data.get('primary_domain_id')
            primary = _resolve_one(str(primary)) if primary else None
            if primary not in resolved:
                primary = resolved[0] if resolved else None
            return resolved, primary

        # 2. Legacy single ``domain`` that is a domain *ID* (pre-#520 form): resolve
        #    it directly. parse_odcs only resolves a bare ``domain`` by *name*, so an
        #    ID here would be silently dropped. This form never carried additionals.
        single = data.get('domain')
        if single and data_domain_repo.get(session, str(single)):
            return [str(single)], str(single)

        # 3. ODPS round-trip / re-import: delegate to the shared export adapter so
        #    camelCase round-trip keys (domainIds/primaryDomainId/domainId) AND the
        #    ODCS-standard primary ``domain`` name + ``customProperties.additionalDomains``
        #    are all honoured. Reading only the single ``domain`` name here previously
        #    dropped additional domains on re-import (round-trip loss).
        return domain_export_adapter.parse_odcs(
            data, session, create_missing=create_missing, created_by=created_by,
        )

    def get_statuses(self) -> List[str]:
        """Get all ODPS v1.0.0 status values."""
        return [s.value for s in DataProductStatus]

    def create_product(
        self,
        product_data: Dict[str, Any],
        db: Optional[Session] = None,
        user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
        preserve_source_id: bool = False,
        create_missing_domains: bool = False,
        adopt_ids: bool = True,
        on_delivery: Optional[Callable[[ImportDeliveryResult], None]] = None,
        import_links: Optional[ImportLinks] = None,
        workflow_user: Optional[str] = None,
        create_missing_type: bool = False,
    ) -> DataProductApi:
        """Creates a new ODPS v1.0.0 data product via the repository.

        Fires the ``on_create`` workflows once the product is created, for every
        caller (POST /data-products, the assistant tool, the ODPS import, a product
        from a contract).

        Args:
            product_data: Dictionary containing product data
            db: Optional database session to use. If not provided, uses self._db
            user: Optional user who created the product (for delivery tracking)
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
            preserve_source_id: If True, preserve the original non-UUID id as a
                sourceId custom property (used during batch upload/import)
            create_missing_domains: When True, auto-create by name any domain that doesn't
                resolve (the opt-in "Create missing domains" import toggle, #851).
            adopt_ids: When True (the "Adopt IDs from file" toggle, #853), a valid,
                non-colliding UUID in the payload is adopted as the primary key so
                YAML-expressed cross-entity links survive import. Otherwise (or on a
                non-UUID / colliding id) a fresh UUID is generated as before.
            on_delivery: For an import, called with the outcome of the product's
                delivery once it is committed (not when no delivery mode is active).
            import_links: Set by an ODPS import, which commits the product in its
                savepoint and records it in ``import_links`` (here it is only
                flushed). The ontos* lifecycle properties
                then set the lifecycle columns, with replacements resolved among
                the entities of the same import. Otherwise they're ignored, since
                those columns only change through a status transition.
            workflow_user: Who the ``on_create`` workflows run for; defaults to ``user``
                (the REST routes stamp the username and fire for the email).
            create_missing_type: Set by the imports (batch upload, ODPS files): an
                unknown productType becomes a new imported type. Otherwise the type
                must exist and be active (UnknownDataProductTypeError).
        """
        from src.controller.delivery_service import DeliveryChangeType

        logger.debug(f"Manager creating ODPS product from data: {product_data}")
        # Use provided session or fall back to instance session
        db_session = db if db is not None else self._db
        try:
            # Only an import stores the compliance values it couldn't write
            # (import_product_values, after the product): a payload can't set them
            if product_data.get('customProperties'):
                product_data['customProperties'] = compliance_template_exchange.without_unmatched(
                    product_data['customProperties']
                )
            # Preserve original external ID (e.g. URN) as a custom property
            # Only when explicitly requested (e.g. during batch upload/import)
            incoming_id = product_data.get('id')
            if preserve_source_id and incoming_id and isinstance(incoming_id, str):
                # ontosOriginalId (#853) records the source id verbatim regardless of form;
                # the legacy sourceId is also written for non-UUID ids during the transition.
                _upsert_custom_property(product_data, ONTOS_ORIGINAL_ID_PROPERTY, incoming_id)
                if not _is_valid_uuid(incoming_id):
                    _upsert_custom_property(product_data, SOURCE_ID_PROPERTY, incoming_id)
                    logger.info(f"Preserved original ID '{incoming_id}' as {SOURCE_ID_PROPERTY} custom property")

            # Always preserve the raw incoming domain string(s) as provenance (#851), so the
            # original is never lost and a later export can surface it via ontosOriginalDomain.
            original_domains = domain_export_adapter.extract_original_domain_strings(product_data)
            if original_domains:
                cprops = product_data.get('customProperties')
                if isinstance(cprops, list):
                    cprops = [
                        c for c in cprops
                        if not (isinstance(c, dict) and c.get('property') == ONTOS_ORIGINAL_DOMAIN_PROPERTY)
                    ]
                    cprops.append({"property": ONTOS_ORIGINAL_DOMAIN_PROPERTY, "value": original_domains})
                    product_data['customProperties'] = cprops
                elif not cprops:
                    product_data['customProperties'] = [
                        {"property": ONTOS_ORIGINAL_DOMAIN_PROPERTY, "value": original_domains}
                    ]

            # Adopt a valid, non-colliding UUID from the payload as the primary key (#853)
            # so YAML-expressed links survive import; otherwise generate a fresh UUID.
            # Canonicalize before lookup/storage so spelling variants cannot create
            # a second identity for the same logical UUID (#853 review item 2).
            canon_incoming = _canonical_uuid(incoming_id)
            if (
                adopt_ids
                and canon_incoming is not None
                and self._repo.get(db=db_session, id=canon_incoming) is None
            ):
                product_data['id'] = canon_incoming
                logger.info(f"Adopted id {canon_incoming} from payload for new product.")
            else:
                product_data['id'] = str(uuid.uuid4())
                logger.info(f"Generated ID {product_data['id']} for new product.")

            # Ensure ODPS required fields have defaults
            product_data.setdefault('apiVersion', 'v1.0.0')
            product_data.setdefault('kind', 'DataProduct')
            # No default status: a new product without one starts in its
            # group's first stage (draft in the default lifecycle)
            # A new product starts in one of the lifecycle statuses; `certified`
            # is certification_level, set by the certify action.
            # It starts in a stage of its lifecycle stage group (the default one
            # unless the payload names one).
            requested_group = (product_data.get('lifecycle_stage_group_id')
                               or product_data.get('lifecycleStageGroupId'))
            # The create model defaults status to 'draft': in a group (named or the
            # default) without that stage it means "no status", the first stage
            group_id, stage_key = lifecycle_service.stage_for_new(
                db_session, 'data_product', requested_group, product_data.get('status'),
                model_default='draft',
            )
            product_data['status'] = stage_key
            product_data['lifecycle_stage_group_id'] = group_id
            product_data.pop('lifecycleStageGroupId', None)

            # An exported owner team is an owner: restore it before the check below
            self._apply_imported_owner_team(db_session, product_data)

            # Stamp the creator as the single-user owner when no other owner is
            # supplied. Without this, a freshly created product has no
            # project_id, owner_team_id, or draft_owner_id, so the update
            # authorization cascade fails for *everyone* except a workspace
            # admin — the creator can't even add deliverables to their own
            # product (ONT-CUJ-015). Mirrors the personal-draft clone path.
            if (
                user
                and not product_data.get('draft_owner_id')
                and not product_data.get('draftOwnerId')
                and not product_data.get('owner_team_id')
                and not product_data.get('project_id')
            ):
                product_data['draft_owner_id'] = user

            # Lifecycle fields exported as ontos* customProperties map back to
            # columns on import, checked before anything is created
            lifecycle_props = pop_lifecycle_custom_properties(product_data.get('customProperties'))
            lifecycle_columns = {}
            if import_links is not None and lifecycle_props:
                lifecycle_columns = imported_lifecycle_columns(
                    db_session, 'data_product', product_data['id'], lifecycle_props,
                    links=import_links, source_id=incoming_id,
                )

            # The product type goes onto product_type_id, not into customProperties
            _, product_type_value = _pop_product_type(product_data)

            # Validate
            try:
                product_api_model = DataProductCreate(**product_data)
            except ValidationError as e:
                logger.error(f"Validation failed for ODPS product: {e}")
                raise ValueError(f"Invalid ODPS product data: {e}") from e
            if import_links is not None:
                self._drop_unknown_delivery_methods(db_session, product_api_model)

            # Extract tags (handled separately)
            tags_data = product_data.get('tags', [])
            if tags_data and self._tags_manager:
                self._tags_manager.check_assigned_values(db_session, tags_data)

            # Create via repository
            created_db_obj = self._repo.create(db=db_session, obj_in=product_api_model)
            if lifecycle_columns:
                set_lifecycle_columns(created_db_obj, lifecycle_columns)
                db_session.flush()
            if product_type_value is not None:
                _set_product_type(
                    db_session, created_db_obj, product_type_value, create_missing=create_missing_type,
                )

            # Assign domains via the junction table (accepts domain_ids/primary_domain_id
            # or legacy single `domain` id/name).
            prod_domain_ids, prod_primary = self._resolve_product_domain_assignment(
                product_data, db=db_session, create_missing=create_missing_domains, created_by=user,
            )
            if prod_domain_ids:
                entity_domain_repo.set_domains_for_entity(
                    db_session, entity_type="data_product", entity_id=created_db_obj.id,
                    domain_ids=prod_domain_ids, primary_domain_id=prod_primary, assigned_by=user,
                )

            # Handle tag assignments
            if tags_data and self._tags_manager:
                try:
                    # An import commits each product once it is complete
                    self._assign_tags_to_product(
                        created_db_obj.id, tags_data, commit=import_links is None,
                    )
                except Exception as e:
                    logger.error(f"Failed to assign tags to product {created_db_obj.id}: {e}")

            # Load product with tags
            result = self._load_product_with_tags(created_db_obj, db=db_session)
            
            # Log to change log for timeline. An import commits each product
            # once it is complete: there the entry is only flushed, in a
            # savepoint, so a failed write doesn't abort the import's
            # transaction (Postgres).
            importing = import_links is not None
            try:
                from src.controller.change_log_manager import change_log_manager
                details = {
                    "name": result.name,
                    "status": getattr(result.status, 'value', result.status),
                    "summary": f"Product '{result.name}' created" + (f" by {user}" if user else ""),
                    # Imported lifecycle fields, as a deprecation records them
                    **{
                        column: value.isoformat() if hasattr(value, 'isoformat') else value
                        for column, value in lifecycle_columns.items()
                    },
                }
                with db_session.begin_nested() if importing else nullcontext():
                    change_log_manager.log_change_with_details(
                        db_session, entity_type="data_product",
                        entity_id=str(created_db_obj.id), action="CREATE", username=user,
                        details=details, commit=not importing,
                    )
            except Exception as log_err:
                logger.warning(f"Failed to log change for product creation: {log_err}")

            # Queue delivery for active modes. An import delivers once the
            # product is committed: a product that is rolled back must not
            # leave a Unity Catalog change or a Git file behind.
            if importing:
                self._queue_delivery_after_commit(
                    db_session, entity=created_db_obj,
                    change_type=DeliveryChangeType.PRODUCT_CREATE, user=user,
                    on_outcome=on_delivery,
                )
            else:
                self._queue_delivery(
                    entity=created_db_obj,
                    change_type=DeliveryChangeType.PRODUCT_CREATE,
                    user=user,
                    background_tasks=background_tasks,
                )
            
            self._update_search_index(result)
            self._fire_create_trigger(db_session, result, workflow_user or user)
            return result

        except SQLAlchemyError as e:
            logger.error(f"Database error creating ODPS product: {e}")
            raise
        except ValueError as e:
            logger.error(f"Value error during ODPS product creation: {e}")
            raise

    def get_product(self, product_id: str) -> Optional[DataProductApi]:
        """Get an ODPS v1.0.0 data product by ID."""
        try:
            product_db = self._repo.get(db=self._db, id=product_id)
            if product_db:
                return self._load_product_with_tags(product_db)
            return None
        except SQLAlchemyError as e:
            logger.error(f"Database error getting product {product_id}: {e}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error getting product {product_id}: {e}")
            raise

    def list_products(
        self,
        skip: int = 0,
        limit: Optional[int] = None,
        project_id: Optional[str] = None,
        is_admin: bool = False,
        caller_email: Optional[str] = None,
        caller_team_ids: Optional[List[str]] = None,
        caller_project_ids: Optional[List[str]] = None,
        include_history: bool = False,
        caller_username: Optional[str] = None,
    ) -> List[DataProductApi]:
        """List ODPS v1.0.0 data products.

        For non-admin callers, results are filtered by the ownership cascade
        described on ``DataProductsRepository.get_multi``: a product is
        visible if it matches the caller's project membership, team
        membership, or creator (``draft_owner_id``).

        Back-compat: existing call sites that pass only ``is_admin`` (or
        nothing) continue to compile. Non-admin calls with no scope inputs
        intentionally return an empty list — fail-closed.

        Args:
            skip: Number of visible products to skip
            limit: Maximum number of products to return (``None`` = all).
                Applied after the visibility filter and family collapse, so
                a page never comes back short because hidden rows or older
                versions used up the limit (#1295).
            project_id: Optional project ID to filter by (ignored if is_admin=True)
            is_admin: If True, return all products regardless of scope
            caller_email: Caller email — matched against ``draft_owner_id``
            caller_username: Caller username — matched with the email against
                ``draft_owner_id``, trimmed and case-insensitive
            caller_team_ids: Caller team memberships — matched against ``owner_team_id``
            caller_project_ids: Caller's accessible projects — matched against ``project_id``

        Returns:
            List of DataProduct API models
        """
        try:
            products_db = self._repo.get_multi(
                db=self._db,
                project_id=project_id,
                is_admin=is_admin,
                caller_email=caller_email,
                caller_team_ids=caller_team_ids,
                caller_project_ids=caller_project_ids,
                caller_username=caller_username,
                read_projection=True,
            )

            # Role-aware visibility collapse (PRD #442). Elevation for
            # products is broader than for contracts because we have a
            # subscriptions table — subscribers see in-flight versions
            # of families they consume.
            from src.common.version_visibility import (
                collapse_by_family,
                family_counts as compute_family_counts,
                is_admin_only_status,
                is_visible_consumer,
            )
            elevated_families: Set[str] = set()
            if not is_admin:
                team_set = set(caller_team_ids or [])
                project_set = set(caller_project_ids or [])
                identities = caller_identities(caller_email, caller_username)
                for p in products_db:
                    fid = getattr(p, "version_family_id", None) or p.id
                    if fid in elevated_families:
                        continue
                    if owns_draft(p, identities):
                        elevated_families.add(fid)
                        continue
                    if p.owner_team_id and p.owner_team_id in team_set:
                        elevated_families.add(fid)
                        continue
                    if p.project_id and p.project_id in project_set:
                        elevated_families.add(fid)
                # Subscription-based elevation: query once for the caller's
                # subscribed product ids, then map back to families. The
                # query is bounded by the set we already loaded so this
                # stays O(rows_loaded) regardless of total subscriptions.
                # The caller is the username or the email (#2084).
                if identities:
                    try:
                        product_ids = [p.id for p in products_db]
                        if product_ids:
                            subbed_pids = subscription_repo.subscribed_product_ids(
                                self._db,
                                product_ids=product_ids,
                                subscriber_identities=identities,
                            )
                            for p in products_db:
                                if p.id in subbed_pids:
                                    fid = getattr(p, "version_family_id", None) or p.id
                                    elevated_families.add(fid)
                    except Exception:
                        # Subscriptions are a soft elevation signal — a
                        # failure here downgrades the caller to ownership-
                        # only elevation, which is still safer than
                        # over-disclosing.
                        logger.exception(
                            f"Subscription lookup failed for {caller_email}; "
                            "falling back to ownership-only elevation"
                        )

                # Pre-filter for the expanded view too so a consumer who
                # flips "Show all versions" doesn't see drafts of families
                # they don't own (PRD #442 consumer-visibility rule).
                products_db = [
                    p
                    for p in products_db
                    if (getattr(p, "version_family_id", None) or p.id) in elevated_families
                    or (not is_admin_only_status(p) and is_visible_consumer(p))
                ]

            family_counts = compute_family_counts(products_db)

            if not include_history:
                products_db = collapse_by_family(
                    products_db,
                    elevated_family_ids=elevated_families,
                    is_admin=is_admin,
                )

            if skip or limit is not None:
                end = skip + limit if limit is not None else None
                products_db = products_db[skip:end]

            # Batch-load domains once for the whole page (avoids N+1: every sibling
            # list path batches via get_domains_for_entities).
            domains_map = entity_domain_repo.get_domains_for_entities(
                self._db, entity_type="data_product", entity_ids=[str(p.id) for p in products_db]
            ) if products_db else {}

            # Batch-load referenced contracts once per page (#854 review): otherwise
            # resolving port.contractId → port.contractName does N products × M ports
            # single-row lookups per list request.
            port_contract_ids: Set[str] = set()
            for p in products_db:
                for port in list(getattr(p, 'output_ports', []) or []) + list(getattr(p, 'input_ports', []) or []):
                    cid = getattr(port, 'contract_id', None)
                    if cid:
                        port_contract_ids.add(cid)
            from src.repositories.data_contracts_repository import data_contract_repo
            contracts_map = (
                data_contract_repo.get_by_ids(db=self._db, ids=port_contract_ids)
                if port_contract_ids else {}
            )

            # Only names are needed here; loading TeamDb also loads its members.
            owner_team_names = {}
            owner_team_ids = {p.owner_team_id for p in products_db if p.owner_team_id}
            if owner_team_ids:
                try:
                    with self._db.begin_nested():
                        owner_team_names = team_repo.get_names_by_ids(self._db, ids=owner_team_ids)
                except SQLAlchemyError:
                    logger.debug("Could not batch-resolve owner team names", exc_info=True)

            project_names: Optional[dict[str, str]] = {}
            project_ids = {p.project_id for p in products_db if p.project_id}
            if project_ids:
                from src.repositories.projects_repository import project_repo

                try:
                    with self._db.begin_nested():
                        project_names = project_repo.get_names_by_ids(self._db, ids=project_ids)
                except Exception:
                    project_names = None
                    logger.debug("Could not batch-resolve project names; using single reads", exc_info=True)
            # Keep each IN clause below database parameter limits. Only fetch tags
            # for the visible page, and keep the existing single-read fallback for
            # a failed chunk (including malformed legacy tag metadata).
            tags_map: dict[str, list[AssignedTag]] = {}
            if self._tags_manager:
                product_ids = [str(p.id) for p in products_db]
                for start in range(0, len(product_ids), 500):
                    try:
                        with self._db.begin_nested():
                            chunk_tags = self._entity_tag_repo.get_assigned_tags_for_entities(
                                db=self._db,
                                entity_ids=product_ids[start : start + 500],
                                entity_type="data_product",
                            )
                        tags_map.update(chunk_tags)
                    except Exception:
                        logger.warning(
                            "Failed to batch-load product tags; falling back to single reads",
                            exc_info=True,
                        )

            products_with_tags = []
            for product_db in products_db:
                product_with_tags = self._load_product_with_tags(
                    product_db,
                    preloaded_domains=domains_map.get(str(product_db.id), []),
                    preloaded_contracts=contracts_map,
                    preloaded_owner_team_names=owner_team_names,
                    preloaded_project_names=project_names,
                    preloaded_tags=tags_map.get(str(product_db.id)),
                    prefer_loaded_values=True,
                )
                fid = getattr(product_db, "version_family_id", None) or product_db.id
                # Only emit a count on the collapsed view; on the expanded
                # view the rows speak for themselves and a per-row count
                # would be misleading.
                if not include_history:
                    product_with_tags.version_count = family_counts.get(fid)
                products_with_tags.append(product_with_tags)
            return products_with_tags
        except SQLAlchemyError as e:
            logger.error(f"Database error listing products: {e}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error listing products: {e}")
            raise

    def list_output_port_ids_for_products(
        self, db: Session, *, product_ids: Iterable[str]
    ) -> Set[str]:
        """Return OutputPort IDs belonging to the given Data Products."""
        return self._repo.get_output_port_ids_for_products(db, product_ids=product_ids)

    def list_linked_asset_ids_for_products(
        self,
        db: Session,
        *,
        product_ids: Iterable[str],
        port_ids: Optional[Iterable[str]] = None,
    ) -> Set[UUID]:
        """Return asset UUIDs linked to the given Data Products / OutputPorts.

        Asset linkage is materialized in ``entity_relationships`` (DataProduct ->
        asset, OutputPort -> asset). When ``port_ids`` is None, the manager looks
        them up via the data-products repository so callers can pass just the
        accessible product set.
        """
        pid_list = [str(p) for p in product_ids]
        if not pid_list and not port_ids:
            return set()
        if port_ids is None:
            port_ids = self._repo.get_output_port_ids_for_products(
                db, product_ids=pid_list
            )
        return entity_relationship_repo.get_asset_ids_linked_to_products(
            db, product_ids=pid_list, port_ids=port_ids,
        )

    def update_product(
        self,
        product_id: str,
        product_data_dict: Dict[str, Any],
        db: Optional[Session] = None,
        user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
        workflow_user: Optional[str] = None,
        force_update: bool = False,
        user_is_admin: bool = False,
        keep_compliance_unmatched: bool = True,
    ) -> Optional[DataProductApi]:
        """Update an existing ODPS v1.0.0 data product.

        ``keep_compliance_unmatched``: the stored ``ontosComplianceValuesUnmatched``
        stays as it is, whatever the payload holds; only a caller with the values
        feature at read/write (the PUT route checks it) may replace it.

        An edit of a product that is not a draft that breaks consumers (removed
        ports, a repointed output port, an unlinked contract) raises
        ``VersioningRequiredError`` unless an admin forces it (``force_update`` and
        ``user_is_admin``). The REST route, the assistant and the MCP tools go
        through this check. The one writer that does not is the UC bulk import job
        (``workflows/uc_bulk_import``): it runs as a separate Databricks job with its
        own database connection and no app user, and links output port contracts
        with SQL.

        Fires the ``on_update`` workflows once the product is updated (PUT
        /data-products/{id}, the assistant tool), with the fields sent.
        
        Args:
            product_id: ID of product to update
            product_data_dict: Updated product data
            db: Optional database session. If not provided, uses self._db
            user: Optional user who updated the product (for delivery tracking)
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
            workflow_user: Who the ``on_update`` workflows run for; defaults to ``user``
        """
        from src.controller.delivery_service import DeliveryChangeType
        
        logger.debug(f"Manager updating ODPS product {product_id}")
        logger.debug(f"Update payload keys: {product_data_dict.keys()}")
        logger.debug(f"owner_team_id in payload: {product_data_dict.get('owner_team_id')}")
        logger.debug(f"project_id in payload: {product_data_dict.get('project_id')}")
        db_session = db if db is not None else self._db
        try:
            # VALIDATE FIRST - before acquiring any database locks
            # Extract tags (handled separately)
            tags_data = product_data_dict.pop('tags', None)
            if tags_data and self._tags_manager:
                self._tags_manager.check_assigned_values(
                    db_session, tags_data, entity_id=str(product_id), entity_type="data_product",
                )
            # The product type goes onto product_type_id, not into customProperties
            product_type_sent, product_type_value = _pop_product_type(product_data_dict)
            if keep_compliance_unmatched and product_data_dict.get('customProperties'):
                # Left out of the payload, the stored entry is kept (the repository)
                product_data_dict['customProperties'] = (
                    compliance_template_exchange.without_unmatched(
                        product_data_dict['customProperties']
                    )
                )

            # Prepare update payload
            update_payload = product_data_dict.copy()
            update_payload['id'] = product_id

            # Validate input data before DB operations
            try:
                product_update_model = DataProductUpdate(**update_payload)
            except ValidationError as e:
                logger.error(f"Validation error for ODPS update: {e}")
                raise ValueError(f"Invalid ODPS update data: {e}") from e

            # NOW do database operations after validation passes
            db_obj = self._repo.get(db=db_session, id=product_id)
            if not db_obj:
                logger.warning(f"Attempted to update non-existent product: {product_id}")
                return None

            # The status changes only through transition_status (change-status,
            # request-status-change), which runs the gates; an update may only
            # repeat it.
            check_status_unchanged(db_obj.status, product_data_dict.get('status'))

            # Only an admin may force a breaking edit through; others get the 409.
            forced = force_update and user_is_admin
            # A product that isn't edited in place (past draft and the review awaiting
            # its decision) is versioned; the clone guard uses the same rule
            if not forced and db_obj.status and \
                    not lifecycle_service.editable_in_place(db_session, 'data_product', db_obj):
                impact = self.analyze_update_impact(
                    product_id=product_id,
                    proposed_changes=product_update_model.model_dump(
                        by_alias=False, exclude_unset=True
                    ),
                    db=db_session,
                )
                if impact['requires_versioning']:
                    raise VersioningRequiredError(
                        "Breaking changes detected - new version required"
                        if not user_is_admin
                        else "Breaking changes detected - recommend new version",
                        change_analysis=impact['change_analysis'],
                        user_can_override=user_is_admin,
                    )

            # Update via repository
            updated_db_obj = self._repo.update(db=db_session, db_obj=db_obj, obj_in=product_update_model)
            if 'output_ports' in product_data_dict or 'outputPorts' in product_data_dict:
                # A port published (or a live one added): the product's Agreements extend to it (#1193).
                from src.controller import access_agreements
                access_agreements.on_product_ports_changed(db_session, product_id, user)
            if product_type_sent:
                _set_product_type(db_session, updated_db_obj, product_type_value)

            # Replace domain assignments when the caller supplied any domain field.
            if any(k in product_data_dict for k in ('domain_ids', 'primary_domain_id', 'domain')):
                upd_domain_ids, upd_primary = self._resolve_product_domain_assignment(product_data_dict, db=db_session)
                entity_domain_repo.set_domains_for_entity(
                    db_session, entity_type="data_product", entity_id=product_id,
                    domain_ids=upd_domain_ids, primary_domain_id=upd_primary, assigned_by=user,
                )

            # Handle tag updates
            if tags_data is not None and self._tags_manager:
                try:
                    self._assign_tags_to_product(product_id, tags_data)
                except Exception as e:
                    logger.error(f"Failed to update tags for product {product_id}: {e}")
                    # Rollback on tag assignment failure
                    db_session.rollback()
                    raise

            # Load product with tags
            result = self._load_product_with_tags(updated_db_obj, db=db_session)
            
            # Log to change log for timeline
            try:
                from src.controller.change_log_manager import change_log_manager
                change_log_manager.log_change_with_details(
                    db_session,
                    entity_type="data_product",
                    entity_id=str(product_id),
                    action="UPDATE",
                    username=user,
                    details={
                        "name": result.name,
                        "status": result.status.value if hasattr(result.status, 'value') else result.status,
                        "summary": f"Product '{result.name}' updated" + (f" by {user}" if user else ""),
                    },
                )
            except Exception as log_err:
                logger.warning(f"Failed to log change for product update: {log_err}")
            
            # Queue delivery for active modes
            self._queue_delivery(
                entity=updated_db_obj,
                change_type=DeliveryChangeType.PRODUCT_UPDATE,
                user=user,
                background_tasks=background_tasks,
            )
            
            self._update_search_index(result)
            self._fire_update_trigger(
                db_session, result, product_data_dict, workflow_user or user
            )
            return result

        except VersioningRequiredError:
            raise
        except SQLAlchemyError as e:
            logger.error(f"Database error updating ODPS product {product_id}: {e}")
            db_session.rollback()
            raise
        except ValueError as e:
            logger.error(f"Value error updating ODPS product {product_id}: {e}")
            db_session.rollback()
            raise

    def check_update_allowed(
        self,
        product_db: Any,
        user_email: Optional[str],
        user_groups: List[str],
        db: Optional[Session] = None,
        caller_team_ids: Optional[List[str]] = None,
        is_feature_admin: bool = False,
        user_username: Optional[str] = None,
    ) -> None:
        """Raise ``PermissionError`` unless the caller may edit ``product_db``.

        The ownership cascade of ``update_product_with_auth`` (documented
        there), shared with the assistant's update tool. ``product_db`` needs
        ``id``, ``project_id``, ``owner_team_id`` and ``draft_owner_id``.
        """
        from src.controller.projects_manager import projects_manager
        from src.common.authorization import is_user_admin
        from src.common.config import get_settings

        db_session = db if db is not None else self._db
        settings = get_settings()

        # Admin always allowed (short-circuit, also matches existing
        # is_user_project_member behavior). This covers both workspace
        # admins (group-based) and callers whose *feature-level*
        # data-products permission is ADMIN — e.g. an in-app role override
        # that grants data-products=Admin. The latter is resolved by the
        # route (which has access to the effective-permissions/role
        # machinery) and passed in as ``is_feature_admin``; without it an
        # in-app admin who isn't the object owner was wrongly denied
        # (ONT-CUJ-015).
        if is_feature_admin or is_user_admin(user_groups, settings, user_email=user_email):
            logger.debug("User %s is admin — bypassing ownership cascade", user_email)
            return

        authorized = False

        # 1. Project membership (preserves prior fast-path semantics)
        if product_db.project_id:
            if projects_manager.is_user_project_member(
                db=db_session,
                user_identifier=user_email,
                user_groups=user_groups,
                project_id=product_db.project_id,
                settings=settings,
            ):
                authorized = True

        # 2. Team ownership
        if not authorized and product_db.owner_team_id and caller_team_ids:
            if product_db.owner_team_id in caller_team_ids:
                authorized = True

        # 3. Creator / single-user ownership (drafts AND non-drafts): the
        #    email or the username, trimmed and case-insensitive (the routes
        #    stamp the username, the assistant tools the email).
        if not authorized and owns_draft(product_db, caller_identities(user_email, user_username)):
            authorized = True

        if not authorized:
            logger.warning(
                "User %s denied update on product %s "
                "(project_id=%s, owner_team_id=%s, draft_owner_id=%s)",
                user_email, product_db.id, product_db.project_id,
                product_db.owner_team_id, product_db.draft_owner_id,
            )
            # Generic message — do not leak which sub-check failed.
            raise PermissionError(
                "Insufficient permissions to edit this data product"
            )

    def update_product_with_auth(
        self,
        product_id: str,
        product_data_dict: Dict[str, Any],
        user_email: str,
        user_groups: List[str],
        db: Optional[Session] = None,
        background_tasks: Optional[Any] = None,
        caller_team_ids: Optional[List[str]] = None,
        is_feature_admin: bool = False,
        force_update: bool = False,
        user_is_admin: bool = False,
        user_username: Optional[str] = None,
        keep_compliance_unmatched: bool = True,
    ) -> Optional[DataProductApi]:
        """
        Update a data product with ownership-scope authorization.

        The authorization check runs first; the versioning check of
        ``update_product`` follows, so a caller who may not edit gets a 403, not a 409.

        Authorization cascade for non-admin callers (any condition allows):
          1. Project membership — caller is a member of any team assigned to
             ``existing_product_db.project_id`` (when set).
          2. Team ownership — ``existing_product_db.owner_team_id`` is in the
             caller's ``caller_team_ids``.
          3. Creator / single-user ownership — ``existing_product_db.draft_owner_id``
             matches ``user_email`` or ``user_username``. This serves drafts AND non-drafts: a user
             who created a product and never assigned it to a team still owns
             it.

        Admins always pass. If none of the above conditions match, raises
        ``PermissionError`` with a generic message that does not disclose
        which check failed.

        Legacy / orphan rows (no project_id, no owner_team_id, no
        draft_owner_id) fail closed for non-admins. An admin can promote
        them later by setting an owner.

        Args:
            product_id: ID of product to update
            product_data_dict: Updated product data
            user_email: Email of user making the update
            user_groups: List of groups the user belongs to
            db: Optional database session. If not provided, uses self._db
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
            caller_team_ids: Caller's team memberships (UUIDs from teams_manager).
                Optional — back-compat call sites that don't pass it lose the
                team-ownership branch but keep project-membership and
                draft-owner branches.

        Returns:
            Updated product if successful, None if not found

        Raises:
            PermissionError: If caller has no ownership claim on the product
            ValueError: If validation fails
            SQLAlchemyError: If database operation fails
        """
        logger.debug(f"Updating product {product_id} with auth check for user {user_email}")
        db_session = db if db is not None else self._db

        try:
            existing_product_db = self._repo.get(db=db_session, id=product_id)
            if not existing_product_db:
                logger.warning(f"Product not found for update: {product_id}")
                return None

            self.check_update_allowed(
                existing_product_db,
                user_email=user_email,
                user_groups=user_groups,
                db=db_session,
                caller_team_ids=caller_team_ids,
                is_feature_admin=is_feature_admin,
                user_username=user_username,
            )

            # Perform update (validation happens inside update_product)
            return self.update_product(
                product_id,
                product_data_dict,
                db=db_session,
                user=user_email,
                background_tasks=background_tasks,
                force_update=force_update,
                user_is_admin=user_is_admin,
                keep_compliance_unmatched=keep_compliance_unmatched,
            )
        
        except (PermissionError, VersioningRequiredError):
            # Don't rollback for refusals as no data was modified
            raise
        except Exception as e:
            logger.error(f"Error in update_product_with_auth for {product_id}: {e}")
            db_session.rollback()
            raise

    def delete_product(
        self,
        product_id: str,
        user: Optional[str] = None,
        db: Optional[Session] = None,
        workflow_user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
    ) -> bool:
        """Delete an ODPS v1.0.0 data product.

        Subscribers are notified only after the deletion is committed, so a
        failed delete notifies nobody. The recipients are read before the
        delete, since it cascades the subscription rows. Then the ``on_delete``
        workflows fire (DELETE /data-products/{id}, the assistant tool).

        Args:
            product_id: ID of the product to delete
            user: Who deletes it (change log, notices)
            db: The caller's session, for the ``on_delete`` workflows; the delete
                itself uses the manager's session, as before
            workflow_user: Who the ``on_delete`` workflows run for; defaults to ``user``
        """
        try:
            # Get product info and subscribers before deletion
            product_db = self._repo.get(db=self._db, id=product_id)
            if not product_db:
                # Nothing to delete: touch nothing on the shared session.
                return False
            product_name = product_db.name
            deletion_notice = self._collect_deletion_notice(
                product_id=product_id, product_name=product_name, deleted_by=user
            )

            # Its Git file name, read while the product is there
            delivery_snapshot = self._delivery_snapshot(product_db)

            entity_domain_repo.remove_all_for_entity(self._db, entity_type="data_product", entity_id=product_id)
            removed = remove_entity_data(self._db, entity_type="data_product", entity_id=product_id, ws=self._ws_client,
                                         user=user)
            deleted_obj = self._repo.remove(db=self._db, id=product_id)

            if deleted_obj:
                # The file goes once the delete is committed
                from src.controller.delivery_service import DeliveryChangeType
                self._queue_delivery(
                    entity=delivery_snapshot, change_type=DeliveryChangeType.PRODUCT_DELETE,
                    user=user, db=self._db, background_tasks=background_tasks,
                )

                # Log to change log for timeline
                try:
                    from src.controller.change_log_manager import change_log_manager
                    change_log_manager.log_change_with_details(
                        self._db,
                        entity_type="data_product",
                        entity_id=str(product_id),
                        action="DELETE",
                        username=user,
                        details={
                            "name": product_name,
                            "summary": f"Product '{product_name}' deleted" + (f" by {user}" if user else ""),
                            "removed": removed,
                        },
                    )
                except Exception as log_err:
                    logger.warning(f"Failed to log change for product deletion: {log_err}")

                # Persist the deletion before anyone is told about it.
                self._db.commit()

                self._notify_index_remove(f"product::{product_id}")

                if deletion_notice:
                    self._notify_subscribers_on_delete(**deletion_notice)

                self._fire_delete_trigger(
                    db if db is not None else self._db, product_id, workflow_user or user
                )

            return deleted_obj is not None
        except SQLAlchemyError as e:
            logger.error(f"Database error deleting product {product_id}: {e}")
            self._db.rollback()
            raise
        except Exception as e:
            logger.error(f"Unexpected error deleting product {product_id}: {e}")
            self._db.rollback()
            raise

    # ==================== Lifecycle Transition Methods ====================

    def transition_status(
        self,
        product_id: str,
        new_status: str,
        current_user: Optional[str] = None,
        deprecation: Optional[DeprecationDetails] = None,
        fire_status_change_trigger: bool = True,
    ) -> DataProductApi:
        """
        Transition product status with validation.
        
        Validates the transition is allowed per ODPS lifecycle rules (aligned with ODCS),
        then updates the product status.
        
        Lifecycle: draft → [sandbox] → proposed → under_review → approved → active → deprecated → retired (certification is certification_level)
        
        Args:
            product_id: ID of the product
            new_status: Target status
            current_user: Username for audit trail
            deprecation: Reason, sunset date and replacement, required when
                moving to ``deprecated`` (see ``lifecycle_fields``)
            fire_status_change_trigger: Fire on_status_change for this step.
                A caller that makes one change in several lifecycle steps (a
                product review going under_review -> approved -> active)
                passes False and fires the trigger once for the whole change.
            
        Returns:
            Updated product
            
        Raises:
            ValueError: If transition is invalid or product not found
            SQLAlchemyError: If database operation fails
        """
        try:
            product_db = self._repo.get(db=self._db, id=product_id)
            if not product_db:
                raise ValueError(f"Data product with ID {product_id} not found")

            # The product's lifecycle stage group allows the move (coded
            # InvalidStatusTransitionError otherwise); both keys lowercase
            current_status, new_status_lower = lifecycle_service.check_transition(
                self._db, 'data_product', product_db, new_status
            )

            # A product deprecated while published keeps its scope, so making it active
            # again re-publishes it: the publish paths' compliance check applies, before
            # the gates (#731)
            if ((product_db.publication_scope or 'none').lower() != 'none'
                    and lifecycle_service.category_of(self._db, 'data_product', product_db) != 'active'
                    and lifecycle_service.group_for(self._db, 'data_product', product_db)
                    .category(new_status_lower) == 'active'):
                raise_if_incomplete(compliance_templates_manager.check_completeness(
                    self._db, entity_type="data_product", entity_id=product_id
                ), action="reactivate")

            # Run before_status_change workflows (gating)
            # (a gate that errors refuses the transition when it is fail_closed, #1103);
            # the deprecation fields are checked after the certified guard, before the gates
            from src.common.workflow_triggers import run_status_gates
            from src.models.process_workflows import EntityType as WFEntityType
            run_status_gates(
                self._db,
                entity_type=WFEntityType.DATA_PRODUCT,
                entity_id=product_id,
                from_status=current_status,
                to_status=new_status_lower,
                entity_name=product_db.name,
                entity_data={"name": product_db.name, "status": current_status},
                user_email=current_user,
                before_gates=lambda: check_lifecycle_fields(
                    self._db, 'data_product', product_id, new_status_lower, deprecation
                ),
            )
            
            # Update status
            old_status = product_db.status
            was_personal_draft = self._is_personal_draft(product_db)
            lifecycle_changes = apply_lifecycle_fields(
                product_db, 'data_product', current_status, new_status_lower, deprecation
            )
            product_db.status = new_status_lower
            self._db.add(product_db)
            self._db.commit()
            # A personal draft that left its first stage: delivered now (its creation wasn't)
            from src.controller.delivery_service import DeliveryChangeType
            self._queue_delivery_if_published(
                product_db, was_personal_draft, DeliveryChangeType.PRODUCT_UPDATE, user=current_user,
            )
            
            logger.info(
                f"Product {product_id} status transitioned: {old_status} → {new_status_lower}"
                + (f" by {current_user}" if current_user else "")
            )
            # After the commit; never raises, so the transition stands whatever happens.
            request_uc_tag_sync_after_transition(
                "data_product", product_id, current_status, new_status_lower
            )
            
            # Log to change log for timeline
            try:
                from src.controller.change_log_manager import change_log_manager
                change_log_manager.log_change_with_details(
                    self._db,
                    entity_type="data_product",
                    entity_id=str(product_id),
                    action="STATUS_CHANGE",
                    username=current_user,
                    details={
                        "name": product_db.name,
                        "from_status": old_status,
                        "to_status": new_status_lower,
                        "summary": f"Status changed from '{old_status}' to '{new_status_lower}'" + (f" by {current_user}" if current_user else ""),
                        **lifecycle_changes,
                    },
                )
            except Exception as log_err:
                logger.warning(f"Failed to log change for product status transition: {log_err}")
            
            # Notify subscribers about important status changes
            self._notify_subscribers_of_status_change(
                product_id=product_id,
                product_name=product_db.name or product_id,
                old_status=old_status,
                new_status=new_status_lower
            )
            
            # Fire on_status_change workflow trigger
            if fire_status_change_trigger:
                self.fire_status_change_trigger(
                    product_id, product_db.name, current_status, new_status_lower, current_user,
                    extra_data={
                        **lifecycle_changes,
                        **lifecycle_trigger_data(
                            self._db, 'data_product', product_db, new_status_lower
                        ),
                    },
                )

            result = self._load_product_with_tags(product_db)
            self._update_search_index(result)
            return result

        except SQLAlchemyError as e:
            logger.error(f"Database error transitioning product {product_id} status: {e}")
            raise
        except ValueError as e:
            logger.error(f"Validation error transitioning product {product_id}: {e}")
            raise

    def fire_status_change_trigger(
        self,
        product_id: str,
        product_name: Optional[str],
        from_status: str,
        to_status: str,
        current_user: Optional[str] = None,
        extra_data: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Fire the on_status_change workflow trigger for a product.

        ``extra_data`` goes into the trigger's entity data (e.g. the
        deprecation fields set with the change).
        """
        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            self._db, "on_status_change",
            entity_type=EntityType.DATA_PRODUCT,
            entity_id=product_id,
            from_status=from_status,
            to_status=to_status,
            entity_name=product_name,
            entity_data={"name": product_name, "status": to_status, **(extra_data or {})},
            user_email=current_user,
        )

    # The on_create / on_update / on_delete workflow triggers, fired by the write
    # methods above once the change succeeded, whoever calls them (not blocking: a
    # failing workflow is only logged and doesn't undo the change).

    @staticmethod
    def _fire_create_trigger(db: Session, product: Any, user_email: Optional[str]) -> None:
        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        name = getattr(product, 'name', None)
        fire_trigger_safe(
            db, "on_create",
            entity_type=EntityType.DATA_PRODUCT,
            entity_id=str(product.id),
            entity_name=name,
            entity_data={"product_id": str(product.id), "name": name},
            user_email=user_email,
        )

    @staticmethod
    def _fire_update_trigger(
        db: Session, product: Any, changes: Dict[str, Any], user_email: Optional[str]
    ) -> None:
        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_update",
            entity_type=EntityType.DATA_PRODUCT,
            entity_id=str(product.id),
            entity_name=getattr(product, 'name', None),
            entity_data=changes,
            user_email=user_email,
        )

    @staticmethod
    def _fire_delete_trigger(db: Session, product_id: str, user_email: Optional[str]) -> None:
        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_delete",
            entity_type=EntityType.DATA_PRODUCT,
            entity_id=product_id,
            entity_data={"product_id": product_id},
            user_email=user_email,
        )

    def move_to_sandbox(self, product_id: str, current_user: Optional[str] = None) -> DataProductApi:
        """
        Move a draft product to sandbox for testing (draft → sandbox).

        Args:
            product_id: ID of the product to move
            current_user: Username for audit trail

        Returns:
            Updated product with 'sandbox' status

        Raises:
            ValueError: If product not found or invalid status transition
            SQLAlchemyError: If database operation fails
        """
        return self._apply_action(product_id, 'move_to_sandbox', current_user)

    def _apply_action(self, product_id: str, action: str, current_user: Optional[str],
                      **kwargs: Any) -> DataProductApi:
        """Apply a named lifecycle action: the stage ``lifecycle_service.resolve_action``
        picks for it in the product's group (409 when none or several)."""
        product_db = self._repo.get(db=self._db, id=product_id)
        if not product_db:
            raise ValueError(f"Data product with ID {product_id} not found")
        target = lifecycle_service.resolve_action(self._db, 'data_product', product_db, action)
        return self.transition_status(product_id, target, current_user, **kwargs)

    def submit_for_review(self, product_id: str, current_user: Optional[str] = None) -> DataProductApi:
        """Submit a draft/sandbox product for review (draft/sandbox → proposed)."""
        return self._apply_action(product_id, 'submit_review', current_user)

    # Backward-compatible alias
    submit_for_certification = submit_for_review

    def approve_product(self, product_id: str, current_user: Optional[str] = None) -> DataProductApi:
        """
        Approve a product under review (under_review → approved).

        Args:
            product_id: ID of the product to approve
            current_user: Username for audit trail

        Returns:
            Updated product with 'approved' status

        Raises:
            ValueError: If product not found or invalid status transition
            SQLAlchemyError: If database operation fails
        """
        return self._apply_action(product_id, 'approve', current_user)

    def reject_product(self, product_id: str, current_user: Optional[str] = None) -> DataProductApi:
        """
        Reject a product review, returning to draft (under_review → draft).

        Args:
            product_id: ID of the product to reject
            current_user: Username for audit trail

        Returns:
            Updated product with 'draft' status

        Raises:
            ValueError: If product not found or invalid status transition
            SQLAlchemyError: If database operation fails
        """
        return self._apply_action(product_id, 'reject', current_user)

    def _validate_output_port_contracts(self, product_db, db=None) -> None:
        """Raise ``OutputPortContractsError`` unless every port has an approved contract."""
        from src.common.output_port_contracts import validate_output_port_contracts

        validate_output_port_contracts(product_db, db or self._db)

    def set_publication_scope(self, product_id: str, scope: str,
                              current_user: Optional[str] = None, db=None,
                              gate_user: Optional[str] = None):
        """Set a product's marketplace publication scope and return the product row.

        Publishing (any scope but ``none``) needs an ``active`` product whose
        output ports all have approved / active contracts, as ``publish_product``
        does, and fires ``on_publish`` when the product wasn't published yet.
        ``none`` unpublishes it and fires ``on_unpublish`` when it was published.
        Routes pass their request session as ``db``; it defaults to the
        manager's own session. The ``before_publish`` gates run for
        ``gate_user`` (a publish request's requester), else ``current_user``.

        Raises:
            ValueError: If the product is not found or can't be published
        """
        from datetime import datetime, timezone
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType as WFEntityType

        db = db or self._db
        product_db = self._repo.get(db=db, id=product_id)
        if not product_db:
            raise ValueError(f"Data product with ID {product_id} not found")
        was_published = (product_db.publication_scope or 'none').lower() != 'none'

        if scope != 'none':
            if lifecycle_service.category_of(db, 'data_product', product_db) != 'active':
                raise ValueError(
                    f"Product must be active to publish. Current status: {product_db.status}"
                )
            self._validate_output_port_contracts(product_db, db)
            # Compliance Templates (#712): block publishing to any non-none scope
            # when mandatory compliance fields are incomplete. Advisory on edit,
            # blocking here at publish. No-op when no template is active.
            raise_if_incomplete(compliance_templates_manager.check_completeness(
                db, entity_type="data_product", entity_id=product_id
            ))
            if not was_published:
                # The before_publish gates (#996), before anything is written
                from src.common.workflow_triggers import publish_gate_inputs, run_publish_gates
                run_publish_gates(db, entity_type=WFEntityType.DATA_PRODUCT,
                                  user_email=gate_user or current_user,
                                  **publish_gate_inputs(product_db))
            product_db.publication_scope = scope
            if not was_published:
                # A scope change keeps who published it and when
                product_db.published_at = datetime.now(timezone.utc)
                product_db.published_by = current_user
        else:
            product_db.publication_scope = 'none'
            product_db.published_at = None
            product_db.published_by = None
        db.add(product_db)
        db.commit()
        db.refresh(product_db)

        try:
            registry = get_trigger_registry(db)
            if scope != 'none' and not was_published:
                registry.on_publish(
                    entity_type=WFEntityType.DATA_PRODUCT,
                    entity_id=product_id,
                    entity_name=product_db.name,
                    entity_data={
                        "name": product_db.name,
                        "status": product_db.status,
                        "publication_scope": scope,
                        "published_by": current_user,
                    },
                    user_email=current_user,
                )
            elif scope == 'none' and was_published:
                registry.on_unpublish(
                    WFEntityType.DATA_PRODUCT,
                    product_id,
                    entity_name=product_db.name,
                    user_email=current_user,
                )
        except Exception:
            # The publication is committed; its on_publish / on_unpublish
            # workflows didn't run, so log it as an error
            logger.exception("Publication trigger failed for data product %s", product_id)

        return product_db

    def unpublish_product(
        self, product_id: str, current_user: Optional[str] = None, db: Optional[Session] = None
    ):
        """Remove a product from the marketplace (scope ``none``) and fire ``on_unpublish``.

        Same rule as the ``none`` scope of ``set_publication_scope``: ``on_unpublish``
        fires only when the product was published. A failing trigger is only logged:
        the unpublish is committed.

        Returns:
            The product row, or None when there is no such product
        """
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType as WFEntityType

        db = db if db is not None else self._db
        product_db = self._repo.get(db=db, id=product_id)
        if not product_db:
            return None
        was_published = (product_db.publication_scope or "none").lower() != "none"
        product_db.publication_scope = "none"
        product_db.published_at = None
        product_db.published_by = None
        db.add(product_db)
        db.commit()

        if was_published:
            try:
                get_trigger_registry(db).on_unpublish(
                    WFEntityType.DATA_PRODUCT,
                    product_id,
                    entity_name=product_db.name,
                    user_email=current_user,
                )
            except Exception:
                # The unpublish is committed; its on_unpublish workflows didn't run
                logger.exception("on_unpublish trigger failed for data product %s", product_id)
        return product_db

    def certify_at_level(
        self,
        product_id: str,
        certification_level: int,
        certified_by: Optional[str],
        notes: Optional[str] = None,
        db: Optional[Session] = None,
    ):
        """Certify a product at a level, propagate it downstream and fire ``on_certify``.

        The caller checks the product is active and the level exists. A failing
        ``on_certify`` workflow is only logged: the certification is committed.

        Returns:
            The product row, or None when there is no such product
        """
        from datetime import timezone
        from src.common.workflow_triggers import get_trigger_registry
        from src.controller.certification_propagator import propagate_certification
        from src.models.process_workflows import EntityType as WFEntityType

        db = db if db is not None else self._db
        product_db = self._repo.get(db=db, id=product_id)
        if not product_db:
            return None
        product_db.certification_level = certification_level
        product_db.certified_at = datetime.now(timezone.utc)
        product_db.certified_by = certified_by
        product_db.certification_notes = notes
        db.add(product_db)
        db.commit()
        db.refresh(product_db)

        propagate_certification(db, "DataProduct", product_id)
        db.commit()

        try:
            get_trigger_registry(db).on_certify(
                WFEntityType.DATA_PRODUCT,
                product_id,
                entity_name=product_db.name,
                entity_data={
                    "certification_level": certification_level,
                    "notes": notes,
                    "certified_by": certified_by,
                },
                user_email=certified_by,
                blocking=False,
            )
        except Exception as trigger_err:
            logger.warning("on_certify trigger error (non-fatal): %s", trigger_err)
        return product_db

    def decertify_product(
        self, product_id: str, current_user: Optional[str] = None, db: Optional[Session] = None
    ) -> Optional[int]:
        """Remove a product's certification and fire ``on_decertify``.

        Returns:
            The previous certification level

        Raises:
            ValueError: If there is no such product
        """
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType as WFEntityType

        db = db if db is not None else self._db
        product_db = self._repo.get(db=db, id=product_id)
        if not product_db:
            raise ValueError(f"Data product with ID {product_id} not found")
        old_level = product_db.certification_level
        product_db.certification_level = None
        product_db.certified_at = None
        product_db.certified_by = None
        product_db.certification_expires_at = None
        product_db.certification_notes = None
        db.add(product_db)
        db.commit()

        get_trigger_registry(db).on_decertify(
            WFEntityType.DATA_PRODUCT,
            product_id,
            entity_name=product_db.name,
            user_email=current_user,
        )
        return old_level

    def request_certification(
        self,
        product_id: str,
        certification_level: Any,
        message: Optional[str],
        requester: Optional[str],
        db: Optional[Session] = None,
    ) -> None:
        """Ask for a product's certification: run the ``on_request_certify`` workflows.

        A pre-review product (draft / sandbox) moves to ``proposed`` first, so it
        surfaces in the review queue (ONT-CUJ-019); a product already in flight
        keeps its status. The caller checks the product has a deliverable.

        Raises:
            ValueError: If there is no such product
        """
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType as WFEntityType

        db = db if db is not None else self._db
        product_db = self._repo.get(db=db, id=product_id)
        if not product_db:
            raise ValueError(f"Data product with ID {product_id} not found")
        # From a draft-category stage (draft or sandbox by default)
        if not product_db.status or \
                lifecycle_service.category_of(db, 'data_product', product_db) == 'draft':
            self.submit_for_review(product_id, requester)

        get_trigger_registry(db).on_request_certify(
            WFEntityType.DATA_PRODUCT,
            product_id,
            entity_name=product_db.name,
            entity_data={
                "requested_certification_level": certification_level,
                "message": message,
                "requester": requester,
            },
            user_email=requester,
            blocking=True,
        )

    def request_publication(
        self,
        product_id: str,
        scope: str,
        justification: Optional[str],
        requester: Optional[str],
        current_status: str,
        db: Optional[Session] = None,
    ) -> List[Any]:
        """Ask for a product's publication: run the ``on_request_publish`` workflows.

        The caller checks the scope and that an ``active`` product is published.

        Returns:
            The workflow executions that ran

        Raises:
            ValueError: If there is no such product
        """
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType as WFEntityType

        db = db if db is not None else self._db
        product_db = self._repo.get(db=db, id=product_id)
        if not product_db:
            raise ValueError(f"Data product with ID {product_id} not found")
        return get_trigger_registry(db).on_request_publish(
            WFEntityType.DATA_PRODUCT,
            product_id,
            entity_name=product_db.name,
            entity_data={
                "requested_scope": scope,
                "justification": justification,
                "requester": requester,
                # Same key as the data contract request (data_contracts_manager)
                "current_status": current_status,
            },
            user_email=requester,
            blocking=True,
        )

    def publish_product(self, product_id: str, current_user: Optional[str] = None) -> DataProductApi:
        """
        Publish an approved product (approved → active).

        ODPS lifecycle (aligned with ODCS): Publishes a product to make it active and available
        in the marketplace. Validates that all output ports have data contracts assigned.
        An unpublished product is published at organization scope, stamped and fires
        ``on_publish``; one still published (e.g. deprecated, then re-published) keeps its
        scope, ``published_at`` / ``published_by``, and fires no ``on_publish``.

        Args:
            product_id: ID of the product to publish
            current_user: Username for audit trail

        Returns:
            Updated product with 'active' status

        Raises:
            ValueError: If product not found, invalid status, or validation fails
            SQLAlchemyError: If database operation fails
        """
        try:
            product_db = self._repo.get(db=self._db, id=product_id)
            if not product_db:
                raise ValueError(f"Data product with ID {product_id} not found")

            self._validate_output_port_contracts(product_db)
            # A product deprecated while published keeps its scope (e.g. domain)
            was_published = (product_db.publication_scope or 'none').lower() != 'none'
            # Refuse a move the product's lifecycle doesn't have before any other check
            # (a product deprecated while published too)
            lifecycle_service.resolve_action(self._db, 'data_product', product_db, 'publish')

            # Check compliance template completeness (blocks publish if mandatory fields are missing),
            # before the before_publish gates, so an incomplete product starts no gate run
            try:
                raise_if_incomplete(compliance_templates_manager.check_completeness(
                    self._db, entity_type="data_product", entity_id=product_id
                ))
            except ValueError as e:
                logger.error(f"Compliance check failed for product {product_id}: {e}")
                raise
            logger.info(f"Compliance check passed for product {product_id}")

            if not was_published:
                # The before_publish gates (#996), before the product goes active, once
                # its lifecycle has the publish move (an invalid move starts no gate run)
                from src.common.workflow_triggers import publish_gate_inputs, run_publish_gates
                from src.models.process_workflows import EntityType as WFEntityType
                run_publish_gates(self._db, entity_type=WFEntityType.DATA_PRODUCT,
                                  user_email=current_user, **publish_gate_inputs(product_db))

            # Use transition_status for validation and update
            result = self._apply_action(product_id, 'publish', current_user)
            if was_published:
                # Same rule as set_publication_scope: no new scope, stamp or
                # on_publish unless the product goes from unpublished to published
                return result

            # Set publication scope
            from datetime import datetime, timezone
            product_db.publication_scope = "organization"
            product_db.published_at = datetime.now(timezone.utc)
            product_db.published_by = current_user
            self._db.add(product_db)
            self._db.commit()

            # Fire on_publish trigger
            try:
                from src.common.workflow_triggers import get_trigger_registry
                from src.models.process_workflows import EntityType as WFEntityType
                trigger_registry = get_trigger_registry(self._db)
                trigger_registry.on_publish(
                    entity_type=WFEntityType.DATA_PRODUCT,
                    entity_id=product_id,
                    entity_name=product_db.name,
                    entity_data={"name": product_db.name, "status": "active"},
                    user_email=current_user,
                )
            except Exception:
                logger.exception("on_publish trigger failed for data product %s", product_id)

            # ``result`` was read before the scope was set: return the product as published
            return self.get_product(product_id)

        except ValueError as e:
            logger.error(f"Validation error publishing product {product_id}: {e}")
            raise

    def certify_product(self, product_id: str, current_user: Optional[str] = None) -> DataProductApi:
        """DEPRECATED: certification is now a separate dimension. Use the certify endpoint instead.
        
        Kept for backward compatibility — raises informative error.
        """
        raise ValueError(
            "Status-based certification is removed. "
            "Use POST /api/data-products/{id}/certify with a certification_level instead."
        )

    def deprecate_product(self, product_id: str, current_user: Optional[str] = None,
                          deprecation: Optional[DeprecationDetails] = None) -> DataProductApi:
        """
        Deprecate an active product (active → deprecated).

        ODPS lifecycle: Marks a product as deprecated, signaling
        it will be retired soon and consumers should migrate.

        Args:
            product_id: ID of the product to deprecate
            current_user: Username for audit trail

        Returns:
            Updated product with 'deprecated' status

        Raises:
            ValueError: If product not found or invalid status transition
            SQLAlchemyError: If database operation fails
        """
        return self._apply_action(
            product_id, 'deprecate', current_user, deprecation=deprecation
        )

    # ==================== Status Change Request/Approval Methods ====================

    def _get_allowed_status_transitions(
        self, current_status: str, product: Any = None,
    ) -> List[Dict[str, str]]:
        """Get allowed status transitions for a given status.

        The targets are the ones ``transition_status`` allows (the product's
        lifecycle stage group, ``lifecycle_service``), so a request is only
        accepted for a change that can be applied. Certification isn't a status.

        Args:
            current_status: Current product status

        Returns:
            List of allowed transitions with target and label
        """
        labels = {
            'draft': 'Return to Draft',
            'sandbox': 'Move to Sandbox',
            'proposed': 'Submit for Review',
            'under_review': 'Start Review',
            'approved': 'Approve',
            'active': 'Publish/Activate',
            'deprecated': 'Deprecate',
            'retired': 'Retire',
        }
        current = (current_status or 'draft').lower()
        group = (
            lifecycle_service.group_for(self._db, 'data_product', product)
            if product is not None else lifecycle_service.default_group(self._db, 'data_product')
        )
        return [
            {
                'target': stage.key,
                'label': 'Reactivate'
                if group.category(current) == 'deprecated' and stage.category == 'active'
                else labels.get(stage.key, stage.label),
            }
            for stage in group.targets(current)
        ]

    def request_status_change(
        self,
        db: Session,
        notifications_manager: NotificationsManager,
        product_id: str,
        target_status: str,
        justification: str,
        requester_email: str,
        current_user: Optional[str] = None,
        sunset_date: Optional[str] = None,
        replacement_id: Optional[str] = None,
    ) -> Dict[str, str]:
        """Request a status change for a product via workflow.
        
        Fires ON_REQUEST_STATUS_CHANGE trigger to execute configured workflows
        for notifications and approvals.
        
        Args:
            db: Database session
            notifications_manager: NotificationsManager instance (kept for backward compat)
            product_id: ID of product to change
            target_status: Requested target status
            justification: Reason for the status change
            requester_email: Email of user requesting the change
            current_user: Username of requester
            
        Returns:
            Dict with success message and workflow execution info
            
        Raises:
            ValueError: If product not found or invalid transition
        """
        from uuid import uuid4
        from src.common.workflow_triggers import (
            get_trigger_registry, request_submitted_message, request_workflow_outcome,
        )
        from src.models.process_workflows import EntityType
        from src.controller.change_log_manager import change_log_manager
        
        product = data_product_repo.get(db, id=product_id)
        if not product:
            raise ValueError("Product not found")
        
        from_status = (product.status or 'draft').lower()
        target_status_lower = target_status.lower()
        
        # Validate transition is allowed
        allowed_transitions = self._get_allowed_status_transitions(from_status, product)
        if target_status_lower not in [t['target'] for t in allowed_transitions]:
            raise ValueError(f"Invalid status transition from '{from_status}' to '{target_status}'.")

        # A requested deprecation may carry a sunset date and a replacement,
        # checked now and applied with the justification as the reason
        requested_deprecation: Dict[str, Optional[str]] = {}
        if target_status_lower == 'deprecated' and (sunset_date or replacement_id):
            from src.controller.lifecycle_fields import (
                check_requested_deprecation, requested_deprecation_data,
            )
            details = check_requested_deprecation(
                db, 'data_product', product_id, justification, sunset_date, replacement_id,
            )
            requested_deprecation = requested_deprecation_data(db, 'data_product', details)

        now = utc_now()
        request_id = str(uuid4())
        
        # Fire the ON_REQUEST_STATUS_CHANGE trigger
        trigger_registry = get_trigger_registry(db)
        executions = trigger_registry.on_request_status_change(
            entity_type=EntityType.DATA_PRODUCT,
            entity_id=product_id,
            from_status=from_status,
            to_status=target_status_lower,
            entity_name=product.name,
            entity_data={
                "product_id": product_id,
                "product_name": product.name,
                "from_status": from_status,
                "target_status": target_status_lower,
                "justification": justification,
                "request_id": request_id,
                **requested_deprecation,
            },
            user_email=requester_email,
        )
        outcome = request_workflow_outcome(executions)
        
        # Log to change_log
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_product",
            entity_id=product_id,
            action="status_change_requested",
            username=current_user or "anonymous",
            details={
                "requester_email": requester_email,
                # Ties the decision to this request (certified deprecation guard)
                "request_id": request_id,
                "from_status": from_status,
                "target_status": target_status,
                "justification": justification,
                **requested_deprecation,
                "timestamp": now.isoformat(),
                "summary": f"Status change requested from {from_status} to {target_status} by {current_user}",
                **outcome,
            },
        )
        
        # Build response
        result = {
            "message": request_submitted_message("Status change", outcome),
            "request_id": request_id,
        }
        result.update({k: v for k, v in outcome.items() if k != "workflow_triggered"})
        
        return result

    def handle_status_change_response(
        self,
        db: Session,
        notifications_manager: NotificationsManager,
        product_id: str,
        approver_email: str,
        decision: str,
        target_status: str,
        message: Optional[str] = None,
        current_user: Optional[str] = None
    ) -> Dict[str, str]:
        """Handle a status change request decision (approve/deny/clarify).
        
        Args:
            db: Database session
            notifications_manager: NotificationsManager instance
            product_id: ID of product
            approver_email: Email of approver
            decision: 'approve', 'deny', or 'clarify'
            target_status: The target status that was requested
            message: Optional message from approver
            current_user: Username of approver
            
        Returns:
            Dict with result message
            
        Raises:
            ValueError: If product not found or invalid decision
        """
        from uuid import uuid4
        from src.models.notifications import NotificationType, Notification
        from src.controller.change_log_manager import change_log_manager
        
        product = data_product_repo.get(db, id=product_id)
        if not product:
            raise ValueError("Product not found")
        
        decision = decision.lower()
        if decision not in ('approve', 'deny', 'clarify'):
            raise ValueError("Decision must be 'approve', 'deny', or 'clarify'")
        
        now = utc_now()
        notification_title = ""
        notification_desc = ""
        
        # The persisted request is the only authoritative recipient source.
        requester_email = None
        try:
            recent_changes = change_log_manager.get_changes_for_entity(db, "data_product", product_id, action="status_change_requested", limit=1)
            for change in recent_changes:
                if change.action == "status_change_requested":
                    requester_email = change.details.get("requester_email")
                    break
        except Exception:
            logger.exception(
                "Failed to read requester for product status change %s",
                product_id,
            )
        if not requester_email:
            logger.warning(
                "No requester found for product status change %s; decision notification skipped",
                product_id,
            )
        
        if decision == 'approve':
            # Apply the status change directly; a requested deprecation uses
            # the request's justification as its reason
            from_status = (product.status or '').lower()
            request_id, deprecation = requested_deprecation(
                db, 'data_product', product_id, target_status
            )
            self.transition_status(
                product_id, target_status, current_user, deprecation=deprecation,
            )
            audit_approved_lifecycle_change(
                db, 'data_product', product_id, from_status, target_status,
                request_id, current_user or approver_email,
            )
            notification_title = "Product Status Change Approved"
            notification_desc = f"Your request to change the status of '{product.name}' to '{target_status}' has been approved by '{approver_email}'."
        elif decision == 'deny':
            notification_title = "Product Status Change Denied"
            notification_desc = f"Your request to change the status of '{product.name}' to '{target_status}' has been denied by '{approver_email}'."
        elif decision == 'clarify':
            notification_title = "Product Status Change - Clarification Needed"
            notification_desc = f"Your request to change the status of '{product.name}' to '{target_status}' requires clarification from '{approver_email}'."
        
        if message:
            notification_desc += f"\n\nApprover message: {message}"
        
        # Notify requester
        if requester_email:
            requester_note = Notification(
                id=str(uuid4()),
                created_at=now,
                type=NotificationType.INFO,
                title=notification_title,
                subtitle=f"Product: {product.name}",
                description=notification_desc,
                recipient=requester_email,
                can_delete=True,
            )
            notifications_manager.create_notification(notification=requester_note, db=db)
        
        # Mark actionable notification as handled
        try:
            notifications_manager.handle_actionable_notification(
                db=db,
                action_type="handle_product_status_change",
                action_payload={"product_id": product_id, "target_status": target_status},
            )
        except Exception:
            pass
        
        # Change log entry
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_product",
            entity_id=product_id,
            action=f"status_change_{decision}",
            username=current_user or "anonymous",
            details={
                "approver_email": approver_email,
                "decision": decision,
                "target_status": target_status,
                "message": message,
                "timestamp": now.isoformat(),
                "summary": f"Status change {decision} by {approver_email}" + (f": {message}" if message else ""),
            },
        )
        
        return {"message": f"Status change request {decision} recorded successfully"}

    def request_review(
        self,
        product_id: str,
        reviewer_email: Optional[str],
        requester_email: str,
        message: Optional[str] = None,
        current_user: Optional[str] = None
    ) -> dict:
        """
        Request a data steward review for a product via workflow.
        
        Transitions DRAFT/SANDBOX → PROPOSED → UNDER_REVIEW, fires ON_REQUEST_REVIEW
        trigger to execute configured workflows for notifications and approvals.
        
        Args:
            product_id: Product ID to request review for
            reviewer_email: Email of the reviewer, or None to let the review
                workflow resolve it (its ``create_asset_review`` step)
            requester_email: Email of user requesting review
            message: Optional message to reviewer
            current_user: Username requesting review
            
        Returns:
            Dict with status, message, and workflow execution info
            
        Raises:
            ValueError: If product not found or invalid status
        """
        from uuid import uuid4
        from src.common.workflow_triggers import (
            get_trigger_registry, request_submitted_message, request_workflow_outcome,
        )
        from src.models.process_workflows import EntityType
        
        product_db = self._repo.get(db=self._db, id=product_id)
        if not product_db:
            raise ValueError("Product not found")
        
        from_status = (product_db.status or '').lower()
        if lifecycle_service.category_of(self._db, 'data_product', product_db) != 'draft':
            raise ValueError(f"Cannot request review from status {product_db.status}. Must be DRAFT or SANDBOX.")
        
        # Submit it (PROPOSED in the default lifecycle), then start the review
        # (UNDER_REVIEW) when its lifecycle has that step
        self._apply_action(product_id, 'submit_review', current_user)
        product_db = self._repo.get(db=self._db, id=product_id)
        # Only the start-review step itself (under_review): a group without it
        # stays in the stage submit-review reached, rather than skipping ahead
        # to another review stage by category
        start_key = NAMED_ACTIONS['start_review'][0]
        if start_key in lifecycle_service.allowed_target_keys(
                self._db, 'data_product', product_db):
            self._apply_action(product_id, 'start_review', current_user)
            product_db = self._repo.get(db=self._db, id=product_id)
        
        request_id = str(uuid4())

        # The review record is created by the review workflow's
        # ``create_asset_review`` step (as ``product:<id>``, type DATA_PRODUCT),
        # which also resolves the reviewer when none is named.

        # Fire the ON_REQUEST_REVIEW trigger
        trigger_registry = get_trigger_registry(self._db)
        executions = trigger_registry.on_request_review(
            entity_type=EntityType.DATA_PRODUCT,
            entity_id=product_id,
            entity_name=product_db.name,
            entity_data={
                "product_id": product_id,
                "product_name": product_db.name,
                "from_status": from_status,
                "to_status": (product_db.status or "").lower(),
                "message": message,
                "reviewer_email": reviewer_email,
                "request_id": request_id,
            },
            user_email=requester_email,
        )
        outcome = request_workflow_outcome(executions)
        
        # Build response
        failed = outcome.get("workflow_status") == "failed"
        result = {
            "status": "success",
            "message": (
                request_submitted_message("Review", outcome) if failed
                else f"Review request created for product {product_db.name or product_id}"
            ),
            "request_id": request_id,
        }
        result.update({k: v for k, v in outcome.items() if k != "workflow_triggered"})
        
        return result

    def get_published_products(
        self, skip: int = 0, limit: Optional[int] = None, scope: Optional[str] = None
    ) -> List[DataProductApi]:
        """
        Get data products published to the marketplace (by publication scope).

        Returns products with a non-none publication_scope whose stage is in the
        active or deprecated Stage Category. Optionally filter to one scope.

        Args:
            skip: Number of published products to skip (for pagination)
            limit: Maximum number of products to return (``None`` = all);
                applied after the publication filter (#1295)
            scope: If set, only products whose publication_scope matches (case-insensitive)

        Returns:
            List of marketplace-visible data products

        Raises:
            SQLAlchemyError: If database operation fails
        """
        try:
            # Marketplace-visibility helper: ``publication_scope`` is the
            # authoritative permission for these products, NOT the
            # per-user ownership cascade. Bypass the cascade so published
            # products surface regardless of who's asking.
            all_products = self.list_products(is_admin=True)
            # Published (a scope) and in a published Stage Category: a product
            # whose lifecycle loops back into review (Active -> Needs Review)
            # leaves the Marketplace until it is active again
            from src.common.version_visibility import CONSUMER_VISIBLE_CATEGORIES
            published_products = [
                product for product in all_products
                if product.publication_scope and product.publication_scope.lower() != 'none'
                and lifecycle_service.category_of_row(product, self._db)
                in CONSUMER_VISIBLE_CATEGORIES
            ]
            if scope:
                published_products = [
                    p for p in published_products
                    if p.publication_scope and p.publication_scope.lower() == scope.lower()
                ]
            if skip or limit is not None:
                end = skip + limit if limit is not None else None
                published_products = published_products[skip:end]
            logger.info(
                f"Retrieved {len(published_products)} published products (scope={scope or 'all'})"
            )
            return published_products
        except SQLAlchemyError as e:
            logger.error(f"Database error retrieving published products: {e}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error retrieving published products: {e}")
            raise

    def upload_products_batch(
        self,
        file_content: bytes,
        filename: str
    ) -> tuple[List[DataProductApi], List[Dict[str, Any]]]:
        """
        Process and create multiple data products from uploaded YAML/JSON file.

        Handles:
        - File format detection and parsing (YAML/JSON)
        - ID generation for products without IDs
        - Duplicate detection
        - Validation
        - Batch creation with error collection

        Args:
            file_content: Raw file bytes
            filename: Original filename (used to detect format)

        Returns:
            Tuple of (created_products, errors_list)
            - created_products: List of successfully created products
            - errors_list: List of error dicts with 'id' and 'error' keys

        Raises:
            ValueError: If file format is invalid or parsing fails
        """
        logger.info(f"Processing batch upload from file: {filename}")

        data_list = self._parse_products_content(file_content, filename)

        # Process each product
        created_products: List[DataProductApi] = []
        errors: List[Dict[str, Any]] = []

        for idx, product_data in enumerate(data_list):
            if not isinstance(product_data, dict):
                errors.append({
                    "index": idx,
                    "error": "Item is not a dictionary/object",
                    "item_preview": str(product_data)[:100]
                })
                continue

            try:
                # create_product() always generates a UUID; preserve_source_id=True
                # stores any non-UUID original id as a sourceId custom property
                payload = odps_extras.import_payload(product_data)
                if 'apiVersion' in payload:
                    payload['apiVersion'] = odps_versions.checked_api_version(
                        payload['apiVersion'])
                created_product = self.create_product(
                    payload, preserve_source_id=True, create_missing_type=True,
                )
                created_products.append(created_product)
                logger.info(f"Successfully created product {created_product.id} from batch upload")

            except CodedValueError as e:
                errors.append({
                    "id": product_data.get('id', f"index_{idx}"), "index": idx,
                    "error": str(e), "code": e.code, "params": e.params or None,
                })
                logger.info(f"Refused product at index {idx}: {e}")
            except Exception as e:
                error_id = product_data.get('id', f"index_{idx}")
                errors.append({
                    "id": error_id,
                    "index": idx,
                    "error": f"Creation failed: {str(e)}"
                })
                logger.error(f"Failed to create product at index {idx}: {e}")

        logger.info(
            f"Batch upload complete: {len(created_products)} created, "
            f"{len(errors)} errors from {len(data_list)} total items"
        )
        return created_products, errors

    def _import_compliance_values(
        self, product_id: str, entries, compliance_import
    ) -> List[Dict[str, Any]]:
        """Store an imported product's template values, after the product is committed.

        The values are written in a savepoint and then committed, so a later
        product's rollback in the same import can't discard them. What isn't
        written is kept as the product's ``ontosComplianceValuesUnmatched``
        custom property when the importer may write values. A failure here rolls
        back only the savepoint and leaves the committed product as it is. The
        values written are recorded for the audit once committed.

        Returns the coded notes of the values not written, for the product's
        import item (``compliance_values_*``).
        """
        exchange = compliance_template_exchange
        try:
            with self._db.begin_nested():
                outcome = exchange.import_product_values(
                    self._db, product_id=str(product_id), entries=entries,
                    imp=compliance_import,
                )
        except Exception:
            logger.warning(
                "Compliance values of imported product %s not stored", product_id, exc_info=True
            )
            outcome = exchange.ProductValuesResult(
                notes=[exchange.not_stored_note(entries.count())] if entries.count() else [],
            )
        try:
            self._db.commit()
        except Exception:
            # Only the values are uncommitted: the product is
            self._db.rollback()
            logger.warning(
                "Compliance values of imported product %s not committed", product_id,
                exc_info=True,
            )
            return [exchange.not_stored_note(entries.count())] if entries.count() else []
        compliance_import.record(
            exchange.DATA_PRODUCT_ENTITY_TYPE, str(product_id), outcome.written
        )
        return outcome.notes

    @staticmethod
    def _parse_products_content(file_content: bytes, filename: str) -> List[Dict[str, Any]]:
        """Parse a single uploaded ODPS file into a list of product dicts.

        A file may hold a single product object or a top-level array; a dict is
        normalized to ``[dict]`` and a list is returned as-is.
        """
        import json
        try:
            if filename.endswith('.yaml') or filename.endswith('.yml'):
                data = yaml.safe_load(file_content)
            elif filename.endswith('.json'):
                data = json.loads(file_content)
            else:
                raise ValueError(f"Unsupported file type: {filename}. Must be .yaml, .yml, or .json")
        except yaml.YAMLError as e:
            raise UnparseableImportFile(f"Invalid YAML format: {e}")
        except json.JSONDecodeError as e:
            raise UnparseableImportFile(f"Invalid JSON format: {e}")
        except UnicodeDecodeError as e:  # json.loads of bytes that aren't UTF-8
            raise UnparseableImportFile(f"Invalid text encoding: {e}")

        if isinstance(data, dict):
            return [data]
        if isinstance(data, list):
            return data
        raise ValueError("File must contain a JSON object/array or YAML mapping/list of data products")

    @staticmethod
    def _import_replacement_entries(parsed_files):
        """``(id, ontosReplacedBy)`` of every product in the parsed import files,
        for ``ImportLinks.plan``; files that didn't parse are left out (the
        import reports them)."""
        entries = []
        for _filename, data_list, _error in parsed_files:
            for product_data in data_list or []:
                if isinstance(product_data, dict):
                    entries.append((
                        product_data.get('id'),
                        peek_lifecycle_replacement(product_data.get('customProperties')),
                    ))
        return entries

    def create_products_from_files(
        self,
        files: List[tuple],
        user: Optional[str] = None,
        create_missing_domains: bool = False,
        adopt_ids: bool = True,
        on_duplicate: str = "skip",
        reveal_dup_detail: bool = False,
        workflow_user: Optional[str] = None,
        compliance_import=None,
    ) -> BatchImportResult:
        """Import ODPS products from one or more uploaded files.

        Args:
            files: List of ``(filename, content_bytes)`` tuples. Each file may
                contain a single product object or an array of them.
            user: Username of the uploader (stamped as personal-draft owner).
            create_missing_domains: opt-in "Create missing domains" import toggle (#851),
                applied per-upload to every entity in the batch.
            adopt_ids: "Adopt IDs from file" toggle (#853, default on). A valid, non-colliding
                UUID is adopted as the primary key; otherwise a fresh UUID is generated.
            on_duplicate: what to do when the payload id is a valid UUID that already exists
                in the table — "skip" (default, recorded as skipped) or "new" (import as a new
                copy with a fresh UUID). Import stays create-only either way.
            workflow_user: Who the ``on_create`` workflows of each imported product
                run for (``create_product``); defaults to ``user``.
            compliance_import: A ``ComplianceImport`` (the importer's rights): each
                product's ``ontosComplianceValues`` are written to its compliance
                template values, and what was written is recorded on it.

        Returns:
            A :class:`BatchImportResult`. A file that cannot be parsed at all is
            recorded as a single failed item; per-entity failures are captured
            individually and never abort the batch.
        """
        result = BatchImportResult()
        # Each file is parsed once: the replacement links of the whole import
        # are planned before any product is created
        parsed_files = []
        for filename, content in files:
            try:
                data_list = self._parse_products_content(content, filename)
                parsed_files.append((filename, data_list, None))
            except ValueError as e:
                parsed_files.append((filename, None, e))
        links = ImportLinks('data_product')
        links.plan(self._import_replacement_entries(parsed_files))
        self._ensure_default_tag_namespace(parsed_files, user)
        index = 0
        for filename, data_list, parse_error in parsed_files:
            if isinstance(parse_error, UnparseableImportFile):
                # The parser's text stays in the log: it can't be translated
                logger.warning(
                    "Could not parse uploaded product file %s: %s", filename, parse_error,
                )
                result.add(ImportItemResult(
                    index=index, source_file=filename, status="failed",
                    message="Could not parse file.", code="file_unparseable",
                ))
                index += 1
                continue
            if parse_error is not None:
                # The app's own refusal (file type, top-level shape)
                result.add(ImportItemResult(
                    index=index, source_file=filename, status="failed",
                    message=str(parse_error),
                ))
                index += 1
                continue

            # An empty array is a failed item (parity with the contract path), not a
            # silent no-op that the UI renders as "0 imported successfully".
            if not data_list:
                result.add(ImportItemResult(
                    index=index, source_file=filename, status="failed",
                    message="File contained no data product entities",
                    code="file_empty", params={"expectedKind": "DataProduct"},
                ))
                index += 1
                continue

            for product_data in data_list:
                source_id = product_data.get('id') if isinstance(product_data, dict) else None
                if not isinstance(product_data, dict):
                    result.add(ImportItemResult(
                        index=index, source_file=filename, status="failed",
                        message="Entity is not an object/mapping", code="entity_not_mapping",
                    ))
                    index += 1
                    continue
                # Only import a recognizable ODPS Data Product. An ODCS contract is
                # routed to the right page; anything unrecognizable is skipped rather
                # than imported as a junk product. Runs before dup-check so a
                # wrong-kind payload is never resolved against the products table.
                entity_kind = classify_import_entity(product_data)
                if entity_kind != "product":
                    if entity_kind == "contract":
                        skip_msg = (
                            f"Skipped: this is an {describe_import_entity(product_data)} "
                            "(kind: DataContract), not a Data Product. "
                            "Import it from the Data Contracts page."
                        )
                        skip_code = {"code": "wrong_entity_kind", "params": {"kind": "DataContract"}}
                    else:
                        skip_msg = (
                            "Skipped: not a recognizable ODPS Data Product "
                            "(expected kind: DataProduct or product ports)."
                        )
                        skip_code = {"code": "not_recognized", "params": {"expectedKind": "DataProduct"}}
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=product_data.get('name'), status="skipped", message=skip_msg,
                        **skip_code,
                    ))
                    index += 1
                    continue
                # Duplicate-id handling (#853): a valid UUID already present is either
                # skipped (default) or imported as a new copy with a fresh UUID.
                # Canonicalize the source id so case/braced/urn/hyphenless spellings
                # cannot bypass the dup check (#853 review item 2).
                canon_source = _canonical_uuid(source_id) if isinstance(source_id, str) else None
                dup = bool(canon_source and self._repo.get(db=self._db, id=canon_source) is not None)
                if dup and on_duplicate == "skip":
                    # Don't surface the existing row's id/name to a caller who can't
                    # read it — otherwise the skipped-dup message becomes an
                    # existence oracle (#853 review item 5).
                    if reveal_dup_detail:
                        result.add(ImportItemResult(
                            index=index, source_file=filename, source_id=source_id,
                            entity_id=canon_source, name=product_data.get('name'), status="skipped",
                            message="already present (same id)", code="duplicate_id",
                        ))
                    else:
                        result.add(ImportItemResult(
                            index=index, source_file=filename, source_id=source_id,
                            status="skipped",
                            message="Supplied id cannot be adopted (import toggles or an existing entity prevent it).",
                            code="id_not_adoptable",
                        ))
                    index += 1
                    continue
                # on_duplicate == "new" with dup: fall through with adoption disabled;
                # the row gets a fresh UUID. Intra-batch reference remap is not needed
                # here because ODPS carries no product-to-product reference field (the
                # only cross-ref is inputPorts[].contractId, which points at contracts
                # imported through a separate endpoint, not at other products in this
                # batch). If a cross-entity batch flow is introduced later, build an
                # old→new map keyed on canon_source and rewrite port.contractId before
                # calling create_product (#853 review item 4).
                try:
                    # A status Ontos doesn't have is imported as draft, with a note
                    # The stage and group the file carries (ontosLifecycleStage /
                    # ontosLifecycleStageGroup), else its status mapped by category;
                    # a status Ontos doesn't have is imported as draft, with a note
                    group_id, status_value, status_note = lifecycle_service.imported_status(
                        self._db, 'data_product', product_data.get('status'),
                        product_data.get('customProperties'),
                    )
                    # An apiVersion outside the supported ODPS versions is refused (coded)
                    api_version = odps_versions.checked_api_version(product_data.get('apiVersion'))
                    schema_errors = odps_versions.validation_errors(product_data, api_version)
                    if schema_errors:
                        # Imported anyway, as for contracts: a file with extra fields is common
                        logger.warning(
                            "Product file %s does not follow ODPS %s (%d errors), first: %s",
                            filename, api_version, len(schema_errors), schema_errors[0],
                        )
                    document = product_data
                    product_data = {
                        **odps_extras.import_payload(product_data), 'status': status_value,
                        'lifecycle_stage_group_id': group_id, 'apiVersion': api_version,
                    }
                    # Delivered once committed, before the import returns
                    deliveries: List[ImportDeliveryResult] = []
                    compliance_entries = None
                    if compliance_import is not None:
                        compliance_entries = compliance_template_exchange.take_product_entries(
                            product_data
                        )
                    created = self._create_imported_product(
                        product_data, user=user, preserve_source_id=True,
                        create_missing_domains=create_missing_domains,
                        adopt_ids=adopt_ids and not dup,
                        import_links=links,
                        workflow_user=workflow_user,
                        on_delivery=deliveries.append,
                    )
                    # Only a product that was created can be a replacement of
                    # the import: one that failed leaves no link
                    links.record(source_id, created.id)
                    compliance_notes = []
                    if compliance_entries is not None:
                        compliance_notes = self._import_compliance_values(
                            created.id, compliance_entries, compliance_import
                        )
                    item = ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        entity_id=created.id, name=created.name, status="created",
                        delivery=deliveries[-1] if deliveries else None,
                        **(status_note or {}),
                    )
                    for note in compliance_notes:
                        item.add_note(**note)
                    _note_unexported_odps_fields(item, document, api_version)
                    result.add(item)
                except ImportedLifecycleError as e:
                    # The app's own message, naming the lifecycle property
                    logger.warning(
                        "Failed to import data product at batch index %d (file %s): %s",
                        index, filename, e,
                    )
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=product_data.get('name'), status="failed", message=str(e),
                        code=e.code, params=e.params,
                    ))
                except CodedValueError as e:
                    # The app's own refusal (e.g. ``certified`` as a status):
                    # its English message is safe to show, and its code lets
                    # the UI translate it.
                    logger.info(
                        "Refused product at batch index %d (file %s): %s", index, filename, e,
                    )
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=product_data.get('name'), status="failed",
                        message=str(e), code=e.code, params=e.params or None,
                    ))
                except Exception as e:
                    # Log full detail (may carry SQL/internal text); keep the
                    # client-facing per-item message generic.
                    logger.warning(
                        "Failed to import product at batch index %d (file %s): %s",
                        index, filename, e, exc_info=True,
                    )
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=product_data.get('name'), status="failed",
                        message="Could not import this data product. See server logs for details.",
                        code="import_failed", params={"expectedKind": "DataProduct"},
                    ))
                index += 1

        add_import_notes(result, links.finish(self._db, username=user))
        # The links are kept even when their change log entry couldn't be written
        self._db.commit()
        logger.info(
            "Product batch import complete: %d created, %d skipped, %d failed (%d total)",
            result.created, result.skipped, result.failed, result.total,
        )
        return result

    def create_new_version(self, original_product_id: str, request: NewVersionRequest) -> DataProductApi:
        """Creates a new version of an ODPS v1.0.0 data product."""
        logger.info(f"Creating new ODPS version '{request.new_version}' from product {original_product_id}")

        original_product = self.get_product(original_product_id)
        if not original_product:
            raise ValueError(f"Original data product with ID {original_product_id} not found.")

        # Create new product data (exclude id, created_at, updated_at; the new version
        # gets its own creation timestamp)
        new_product_data = original_product.model_dump(
            exclude={'id', 'created_at', 'updated_at', 'productCreatedTs'},
            # A new version keeps the compliance values an import couldn't write
            context={SHOW_COMPLIANCE_UNMATCHED: True},
        )

        # Generate new ID and set new version
        new_product_data['id'] = str(uuid.uuid4())
        new_product_data['version'] = request.new_version

        # Link new version back to the original product (lineage edge) and
        # propagate the family id (set-membership). PRD #442.
        new_product_data['parent_product_id'] = original_product_id
        new_product_data['version_family_id'] = (
            getattr(original_product, 'version_family_id', None)
            or original_product_id
        )

        # Reset status to the first stage of the original's lifecycle (DRAFT by default)
        group_id, initial_key = lifecycle_service.initial_stage_of(
            self._db, 'data_product', original_product
        )
        new_product_data['lifecycle_stage_group_id'] = group_id
        new_product_data['status'] = initial_key
        logger.info(f"Resetting status to DRAFT for new version {new_product_data['id']}")

        # The type is carried over on product_type_id, not as a custom property
        _, product_type_value = _pop_product_type(new_product_data)

        try:
            # Validate and create
            new_product_api_model = DataProductCreate(**new_product_data)
            created_db_obj = self._repo.create(db=self._db, obj_in=new_product_api_model)

            # The version's rows (product, domains, tags) are committed together here,
            # on the manager's startup session, not the request's, so nothing else
            # commits them. Any failure from the product flush on rolls all of them back.
            try:
                if product_type_value is not None:
                    # The source product's type: it exists, and the new version keeps
                    # it even when it's been deactivated since.
                    _set_product_type(self._db, created_db_obj, product_type_value, create_missing=True)

                # Carry the source product's domain assignments onto the new version.
                d_ids, d_primary = self._resolve_product_domain_assignment(new_product_data)
                if d_ids:
                    entity_domain_repo.set_domains_for_entity(
                        self._db, entity_type="data_product", entity_id=created_db_obj.id,
                        domain_ids=d_ids, primary_domain_id=d_primary, assigned_by="system",
                    )

                # Copy the tag assignments with their values (#1489).
                entity_tag_repo.copy_tags_for_entity(
                    self._db, source_id=original_product_id, target_id=created_db_obj.id,
                    entity_type="data_product", assigned_by="system",
                )
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise

            logger.info(f"Successfully created new version {request.new_version} (ID: {created_db_obj.id})")
            result = _apply_product_type(
                self._attach_domains(DataProductApi.model_validate(created_db_obj)), created_db_obj
            )
            self._update_search_index(result)
            return result

        except ValidationError as e:
            logger.error(f"Validation error creating new ODPS version: {e}")
            raise ValueError(f"Validation error creating new version: {e}")
        except SQLAlchemyError as e:
            logger.error(f"Database error creating new version: {e}")
            raise

    def get_product_versions(
        self,
        db: Session,
        product_id: str,
        *,
        user_email: Optional[str] = None,
        is_admin: bool = False,
        user_username: Optional[str] = None,
    ) -> List["DataProductDb"]:
        """Get every visible version of a product's family, newest first.

        Uses the canonical ``version_family_id`` grouping key (PRD #442).
        Personal drafts owned by other users are hidden unless ``is_admin``.

        Args:
            db: Database session
            product_id: Any product ID in the family.
            user_email: Caller email (personal-draft owner check).
            is_admin: If True, bypasses the personal-draft filter.
            user_username: Caller username; with the email, a draft owned by
                either (trimmed, case-insensitive) is the caller's.

        Returns:
            List of DataProductDb rows ordered by created_at DESC.

        Raises:
            ValueError: If product not found.
        """
        source = data_product_repo.get(db, id=product_id)
        if not source:
            raise ValueError("Product not found")
        family_id = getattr(source, 'version_family_id', None) or source.id
        return data_product_repo.get_family_versions(
            db,
            family_id=family_id,
            user_email=user_email,
            is_admin=is_admin,
            user_identities=caller_identities(user_email, user_username),
        )

    # ==================== Versioned Editing Methods ====================

    def clone_product_for_new_version(
        self,
        db: Session,
        product_id: str,
        new_version: str,
        change_summary: Optional[str] = None,
        current_user: Optional[str] = None,
        as_personal_draft: bool = False
    ) -> DataProductApi:
        """Clone a product to create a new version with full deep copy.
        
        Creates a complete copy of the product including all nested entities:
        - Description, Authoritative definitions, Custom properties
        - Input ports, Output ports, Management ports
        - Support channels, Team members
        
        Args:
            db: Database session
            product_id: Source product ID to clone
            new_version: Semantic version string (e.g., "2.0.0") or placeholder
            change_summary: Optional summary of changes in this version
            current_user: Username creating the clone
            as_personal_draft: If True, creates a personal draft visible only to owner
            
        Returns:
            The newly created product API model
            
        Raises:
            ValueError: If product not found or version format invalid
        """
        import re
        from src.db_models.data_products import (
            DataProductDb, DescriptionDb, AuthoritativeDefinitionDb,
            CustomPropertyDb, InputPortDb, OutputPortDb, ManagementPortDb,
            SupportDb, DataProductTeamDb, DataProductTeamMemberDb,
            SBOMDb, InputContractDb
        )
        
        # Validate semantic version format (allow -draft suffix for personal drafts)
        if as_personal_draft:
            if not re.match(r'^\d+\.\d+\.\d+(-draft)?$', new_version):
                raise ValueError("new_version must be in format X.Y.Z or X.Y.Z-draft")
        else:
            if not re.match(r'^\d+\.\d+\.\d+$', new_version):
                raise ValueError("new_version must be in format X.Y.Z (e.g., 2.0.0)")
        
        # Get source product with all relationships
        source_product = data_product_repo.get(db, id=product_id)
        if not source_product:
            raise ValueError("Product not found")
        
        try:
            # Generate new ID
            new_id = str(uuid.uuid4())
            
            # Extract base_name from source (strip version suffix if present)
            base_name = source_product.base_name or source_product.name
            
            # Carry the family id forward unchanged on clone (PRD #442).
            family_id = getattr(source_product, 'version_family_id', None) or source_product.id
            # The new version keeps the lifecycle and starts in its first stage
            group_id, initial_key = lifecycle_service.initial_stage_of(
                db, 'data_product', source_product
            )

            # Create new product with core fields
            new_product = DataProductDb(
                id=new_id,
                lifecycle_stage_group_id=group_id,
                api_version=source_product.api_version,
                kind=source_product.kind,
                status=initial_key,
                name=source_product.name,
                version=new_version,
                tenant=source_product.tenant,
                project_id=source_product.project_id,
                owner_team_id=source_product.owner_team_id,
                max_level_inheritance=source_product.max_level_inheritance,
                # Versioning fields
                draft_owner_id=current_user if as_personal_draft else None,
                parent_product_id=product_id,
                version_family_id=family_id,
                base_name=base_name,
                change_summary=change_summary,
                product_type_id=source_product.product_type_id,
                extra_json=source_product.extra_json,
            )
            db.add(new_product)
            db.flush()

            # Copy domain assignments from the source product.
            src_domains = entity_domain_repo.get_domains_for_entity(
                db, entity_type="data_product", entity_id=source_product.id
            )
            if src_domains:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="data_product", entity_id=new_product.id,
                    domain_ids=[d.domain_id for d in src_domains],
                    primary_domain_id=next((d.domain_id for d in src_domains if d.is_primary), None),
                    assigned_by=current_user,
                )
            
            # Clone Description (One-to-One)
            if source_product.description:
                src_desc = source_product.description
                new_desc = DescriptionDb(
                    product_id=new_id,
                    purpose=src_desc.purpose,
                    limitations=src_desc.limitations,
                    usage=src_desc.usage,
                    extra_json=src_desc.extra_json,
                )
                db.add(new_desc)
                
                # Clone description's authoritative definitions
                if hasattr(src_desc, 'authoritative_definitions') and src_desc.authoritative_definitions:
                    for auth_def in src_desc.authoritative_definitions:
                        new_auth_def = AuthoritativeDefinitionDb(
                            description_id=new_desc.id,
                            type=auth_def.type,
                            url=auth_def.url,
                            description=auth_def.description
                        )
                        db.add(new_auth_def)
            
            # Clone Authoritative Definitions (product-level)
            if source_product.authoritative_definitions:
                for auth_def in source_product.authoritative_definitions:
                    new_auth_def = AuthoritativeDefinitionDb(
                        product_id=new_id,
                        type=auth_def.type,
                        url=auth_def.url,
                        description=auth_def.description,
                        extra_json=auth_def.extra_json,
                    )
                    db.add(new_auth_def)
            
            # Clone Custom Properties
            if source_product.custom_properties:
                for prop in source_product.custom_properties:
                    new_prop = CustomPropertyDb(
                        product_id=new_id,
                        property=prop.property,
                        value=prop.value,
                        description=prop.description,
                        extra_json=prop.extra_json,
                    )
                    db.add(new_prop)
            
            # Clone Input Ports
            if source_product.input_ports:
                for port in source_product.input_ports:
                    new_port = InputPortDb(
                        product_id=new_id,
                        name=port.name,
                        version=port.version,
                        contract_id=port.contract_id,
                        extra_json=port.extra_json,
                    )
                    db.add(new_port)
                    db.flush()
                    
                    # Clone input contracts
                    if hasattr(port, 'input_contracts') and port.input_contracts:
                        for ic in port.input_contracts:
                            new_ic = InputContractDb(
                                input_port_id=new_port.id,
                                contract_id=ic.contract_id
                            )
                            db.add(new_ic)
            
            # Clone Output Ports
            #
            # Earlier versions of this block referenced ``port.expectation``
            # and ``port.dataset_name`` — neither of which exist on
            # ``OutputPortDb`` (the columns were dropped before delivery_method
            # landed). Cloning any product with output ports therefore raised
            # AttributeError. Fix: replicate only the columns currently on the
            # model (see db_models/data_products.py:193). Includes the
            # Databricks extensions (asset_type, asset_identifier, server,
            # contains_pii, auto_approve) so clones stay faithful to source.
            if source_product.output_ports:
                for port in source_product.output_ports:
                    new_port = OutputPortDb(
                        product_id=new_id,
                        name=port.name,
                        version=port.version,
                        description=port.description,
                        port_type=port.port_type,
                        contract_id=port.contract_id,
                        delivery_method_id=port.delivery_method_id,
                        asset_type=port.asset_type,
                        asset_identifier=port.asset_identifier,
                        status=port.status,
                        server=port.server,
                        contains_pii=port.contains_pii,
                        auto_approve=port.auto_approve,
                        extra_json=port.extra_json,
                    )
                    db.add(new_port)
                    db.flush()

                    # Clone SBOMs. The earlier code asked for ``port.sboms``
                    # (plural); the actual relationship on ``OutputPortDb`` is
                    # ``sbom`` (singular, see line 222 of db_models). Because
                    # ``hasattr`` returned False, the block silently no-op'd
                    # and SBOMs were never carried over. The earlier code also
                    # referenced four nonexistent SBOMDb columns
                    # (``spdx_version``, ``spdx_id``, ``name``,
                    # ``creation_info_created``); ``SBOMDb`` only has ``type``
                    # and ``url`` today.
                    if port.sbom:
                        for sbom in port.sbom:
                            new_sbom = SBOMDb(
                                output_port_id=new_port.id,
                                type=sbom.type,
                                url=sbom.url,
                                extra_json=sbom.extra_json,
                            )
                            db.add(new_sbom)

                    # Clone input contracts on output ports too. The
                    # relationship is declared on OutputPortDb as
                    # ``input_contracts`` (line 223 of db_models).
                    if port.input_contracts:
                        for ic in port.input_contracts:
                            new_ic = InputContractDb(
                                output_port_id=new_port.id,
                                contract_id=ic.contract_id,
                                contract_version=ic.contract_version,
                            )
                            db.add(new_ic)

            # Clone Management Ports
            #
            # Earlier code referenced ``port.type`` and ``port.endpoint``;
            # neither exists on ``ManagementPortDb`` (real fields are
            # ``port_type`` and ``url``). It also omitted the required
            # ``content`` column (nullable=False), which would have raised
            # IntegrityError on commit had the AttributeError not fired first.
            if source_product.management_ports:
                for port in source_product.management_ports:
                    new_port = ManagementPortDb(
                        product_id=new_id,
                        name=port.name,
                        content=port.content,
                        port_type=port.port_type,
                        url=port.url,
                        channel=port.channel,
                        description=port.description,
                        extra_json=port.extra_json,
                    )
                    db.add(new_port)

            # Clone Support Channels
            #
            # Earlier code referenced ``channel.type`` (no such column) and
            # omitted the required ``channel`` column itself (nullable=False).
            # IntegrityError on any product with support channels.
            if source_product.support_channels:
                for support in source_product.support_channels:
                    new_channel = SupportDb(
                        product_id=new_id,
                        channel=support.channel,
                        url=support.url,
                        description=support.description,
                        tool=support.tool,
                        scope=support.scope,
                        invitation_url=support.invitation_url,
                        extra_json=support.extra_json,
                    )
                    db.add(new_channel)

            # Clone Team
            if source_product.team:
                src_team = source_product.team
                new_team = DataProductTeamDb(
                    product_id=new_id,
                    name=src_team.name,
                    description=src_team.description,
                    extra_json=src_team.extra_json,
                )
                db.add(new_team)
                db.flush()

                # Clone team members. Earlier code referenced ``member.email``
                # and omitted the required ``username`` column; ``email`` is
                # not a column on ``DataProductTeamMemberDb`` — the required
                # identity field is ``username`` (line 356 of db_models).
                if src_team.members:
                    for member in src_team.members:
                        new_member = DataProductTeamMemberDb(
                            team_id=new_team.id,
                            username=member.username,
                            name=member.name,
                            description=member.description,
                            role=member.role,
                            date_in=member.date_in,
                            date_out=member.date_out,
                            replaced_by_username=member.replaced_by_username,
                            extra_json=member.extra_json,
                        )
                        db.add(new_member)
            
            # Copy the tag assignments with their values (#1489). A failure
            # propagates: the handler below rolls the new version back.
            entity_tag_repo.copy_tags_for_entity(
                db, source_id=product_id, target_id=new_id,
                entity_type='data_product', assigned_by=current_user,
            )

            db.commit()
            db.refresh(new_product)
            
            logger.info(f"Successfully cloned product {product_id} to new version {new_version} (ID: {new_id})")
            return _apply_product_type(
                self._attach_domains(DataProductApi.model_validate(new_product), db=db), new_product
            )
            
        except SQLAlchemyError as e:
            db.rollback()
            logger.error(f"Database error cloning product: {e}", exc_info=True)
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Error cloning product: {e}", exc_info=True)
            raise

    def clone_product_for_editing(
        self,
        db: Session,
        product_id: str,
        current_user: str
    ) -> DataProductApi:
        """Create a personal draft copy of a product for editing.
        
        This is a convenience method that clones the product as a personal draft
        with a placeholder version (e.g., "1.0.0-draft").
        
        Args:
            db: Database session
            product_id: Source product ID to clone
            current_user: Username creating the draft
            
        Returns:
            The newly created personal draft product
        """
        # Get source product to extract current version
        source_product = data_product_repo.get(db, id=product_id)
        if not source_product:
            raise ValueError("Product not found")
        
        # Check if source is in an editable state - if so, don't clone
        # Edited in place, not cloned: the rule of the update gate (editable_in_place)
        if source_product.status and lifecycle_service.editable_in_place(
                db, 'data_product', source_product):
            raise ValueError("Product is already in an editable state. Edit directly instead of cloning.")
        
        # Use current version with -draft suffix
        draft_version = f"{source_product.version or '0.0.0'}-draft"
        
        return self.clone_product_for_new_version(
            db=db,
            product_id=product_id,
            new_version=draft_version,
            change_summary="Personal draft for editing",
            current_user=current_user,
            as_personal_draft=True
        )

    def commit_personal_draft(
        self,
        db: Session,
        draft_id: str,
        new_version: str,
        change_summary: str,
        current_user: str,
        caller_email: Optional[str] = None,
    ) -> DataProductApi:
        """Commit a personal draft to team/project visibility (tier 2).
        
        This promotes a personal draft from tier 1 (only owner sees it) to 
        tier 2 (team/project members can see it). The product is NOT published
        to the marketplace - that's a separate action.
        
        Args:
            db: Database session
            draft_id: ID of the personal draft to commit
            new_version: Final version string (e.g., "1.1.0")
            change_summary: Summary of changes made
            current_user: Username committing the draft
            caller_email: The same user's email; a draft stamped with either
                (trimmed, case-insensitive) is theirs
            
        Returns:
            The committed product
            
        Raises:
            ValueError: If draft not found
            PermissionError: If user is not the draft owner
        """
        import re
        
        # Validate version format
        if not re.match(r'^\d+\.\d+\.\d+$', new_version):
            raise ValueError("new_version must be in format X.Y.Z (e.g., 1.1.0)")
        
        draft = data_product_repo.get(db, id=draft_id)
        if not draft:
            raise ValueError("Draft product not found")
        if not owns_draft(draft, caller_identities(current_user, caller_email)):
            raise PermissionError("Not owner of this draft")
        
        was_personal_draft = self._is_personal_draft(draft)
        try:
            # Update the draft to remove personal ownership (promote to tier 2)
            draft.version = new_version
            draft.change_summary = change_summary
            draft.draft_owner_id = None  # Remove personal draft ownership
            # publication_scope stays none until an explicit marketplace publish

            db.commit()
            db.refresh(draft)
            
            logger.info(f"Committed personal draft {draft_id} as version {new_version}")
            # Shared now: delivered (its creation wasn't)
            from src.controller.delivery_service import DeliveryChangeType
            self._queue_delivery_if_published(
                draft, was_personal_draft, DeliveryChangeType.PRODUCT_UPDATE, user=current_user,
            )
            return _apply_product_type(
                self._attach_domains(DataProductApi.model_validate(draft), db=db), draft
            )
            
        except SQLAlchemyError as e:
            db.rollback()
            logger.error(f"Database error committing draft: {e}", exc_info=True)
            raise

    def discard_personal_draft(
        self,
        db: Session,
        draft_id: str,
        current_user: str,
        caller_email: Optional[str] = None,
    ) -> bool:
        """Discard (delete) a personal draft.
        
        Args:
            db: Database session
            draft_id: ID of the personal draft to discard
            current_user: Username discarding the draft
            caller_email: The same user's email; a draft stamped with either
                (trimmed, case-insensitive) is theirs
            
        Returns:
            True if successfully discarded
            
        Raises:
            ValueError: If draft not found
            PermissionError: If user is not the draft owner
        """
        draft = data_product_repo.get(db, id=draft_id)
        if not draft:
            raise ValueError("Draft product not found")
        if not owns_draft(draft, caller_identities(current_user, caller_email)):
            raise PermissionError("Not owner of this draft")
        
        try:
            entity_domain_repo.remove_all_for_entity(db, entity_type="data_product", entity_id=draft_id)
            remove_entity_data(db, entity_type="data_product", entity_id=draft_id, ws=self._ws_client,
                               user=current_user)
            data_product_repo.remove(db, id=draft_id)
            db.commit()
            logger.info(f"Discarded personal draft {draft_id}")
            return True
            
        except SQLAlchemyError as e:
            db.rollback()
            logger.error(f"Database error discarding draft: {e}", exc_info=True)
            raise

    def get_diff_from_parent(
        self,
        db: Session,
        product_id: str
    ) -> Dict[str, Any]:
        """Compare a draft product to its parent and suggest a version bump.
        
        Args:
            db: Database session
            product_id: ID of the draft product
            
        Returns:
            Dict with parent_version, suggested_bump, suggested_version, and analysis
            
        Raises:
            ValueError: If product or parent not found
        """
        product = data_product_repo.get(db, id=product_id)
        if not product:
            raise ValueError("Product not found")
        if not product.parent_product_id:
            raise ValueError("Product has no parent to compare against")
        
        parent = data_product_repo.get(db, id=product.parent_product_id)
        if not parent:
            raise ValueError("Parent product not found")
        
        # Convert to dicts for comparison
        product_dict = self._product_db_to_dict(product)
        parent_dict = self._product_db_to_dict(parent)
        
        # Run comparison analysis
        analysis_result = self.compare_products(parent_dict, product_dict)
        
        # Calculate suggested version
        suggested_version = self._calculate_next_version(
            parent.version or "0.0.0",
            analysis_result.get("version_bump", "patch")
        )
        
        return {
            "parent_version": parent.version or "0.0.0",
            "suggested_bump": analysis_result.get("version_bump", "patch"),
            "suggested_version": suggested_version,
            "analysis": analysis_result
        }

    def _calculate_next_version(self, current_version: str, bump_type: str) -> str:
        """Calculate the next semantic version based on bump type.
        
        Args:
            current_version: Current version string (e.g., "1.2.3")
            bump_type: Type of bump ("major", "minor", or "patch")
            
        Returns:
            Next version string
        """
        import re
        
        # Handle version with -draft suffix
        version = current_version.replace('-draft', '')
        
        # Parse version components
        match = re.match(r'^(\d+)\.(\d+)\.(\d+)', version)
        if not match:
            return "0.0.1"
        
        major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
        
        if bump_type == "major":
            return f"{major + 1}.0.0"
        elif bump_type == "minor":
            return f"{major}.{minor + 1}.0"
        else:  # patch
            return f"{major}.{minor}.{patch + 1}"

    async def initiate_genie_space_creation(self, request: GenieSpaceRequest, user_info: UserInfo, db: Session):
        """Initiates Genie Agent creation for selected ODPS data products."""
        if not self._notifications_manager:
            logger.error("Cannot initiate Genie Agent creation: NotificationsManager not configured.")
            raise RuntimeError("Notification system is not available.")

        user_email = user_info.email
        product_ids_str = ", ".join(request.product_ids)
        logger.info(f"Initiating Genie Agent for products: {product_ids_str} by {user_email}")

        # Send initial notification
        try:
            from src.models.notifications import NotificationType
            await self._notifications_manager.create_user_notification(
                db=db,
                user_id=user_email,
                title="Genie Agent Creation Started",
                description=f"Genie Agent creation for Data Product(s) {product_ids_str} initiated. "
                           "You will be notified when it's ready.",
                type=NotificationType.INFO
            )
        except Exception as e:
            logger.error(f"Failed to send initial Genie Agent notification: {e}", exc_info=True)

        # Schedule background task
        asyncio.create_task(self._create_genie_space_task(request.product_ids, user_email))
        logger.info(f"Genie Agent creation task scheduled for: {product_ids_str}")

    async def _create_genie_space_task(self, product_ids: List[str], user_email: str):
        """Real Genie Agent creation with Databricks API."""
        logger.info(f"Starting Genie Agent creation for products: {product_ids}")

        # Get new database session for background task
        session_factory = get_session_factory()
        if not session_factory:
            logger.error("Cannot create Genie Agent: Database session factory not available.")
            return

        try:
            with session_factory() as db:
                # Step 1: Collect datasets from output ports
                logger.info("Collecting datasets from output ports...")
                datasets = genie_client.collect_datasets_from_products(product_ids, db)

                if not datasets:
                    logger.warning("No datasets found in output ports")
                    raise ValueError("No datasets found to add to Genie Agent")

                logger.info(f"Found {len(datasets)} datasets: {datasets}")

                # Step 2: Collect rich text metadata
                logger.info("Collecting rich text metadata...")
                metadata_map = genie_client.collect_rich_text_metadata(product_ids, db)

                # Step 3: Get product details for formatting
                products = [self._repo.get(db, id=pid) for pid in product_ids if self._repo.get(db, id=pid)]

                # Resolve each product's primary domain from the junction (the legacy
                # DataProductDb.domain column was dropped) so the Genie instructions keep
                # showing the Domain line.
                genie_domains_map = entity_domain_repo.get_domains_for_entities(
                    db, entity_type="data_product", entity_ids=[str(p.id) for p in products]
                ) if products else {}
                product_domains = {
                    str(pid): next((a.domain_name for a in assigned if a.is_primary), None)
                    for pid, assigned in genie_domains_map.items()
                }

                # Step 4: Format metadata as instructions
                contract_ids = sorted({
                    port.contract_id for p in products for port in p.output_ports
                    if port.contract_id
                })
                instructions = genie_client.format_metadata_for_genie(
                    metadata_map, products, product_domains=product_domains,
                    contract_names=genie_client.collect_contract_names(contract_ids, db),
                )
                logger.info(f"Formatted {len(instructions)} characters of metadata")

                # Step 5: Create Genie Agent via API
                space_name = f"Data Product Space ({len(products)} products)"
                if len(products) == 1:
                    space_name = f"{products[0].name} - Genie Agent"

                logger.info(f"Creating Genie Agent: {space_name}")
                result = await genie_client.create_genie_space(
                    ws_client=self._ws_client,
                    name=space_name,
                    datasets=datasets,
                    description=f"Genie Agent for {len(products)} Data Product(s)",
                    instructions=instructions
                )

                # Step 6: Persist to database
                genie_space_create = GenieSpaceCreate(
                    space_id=result['space_id'],
                    space_name=space_name,
                    space_url=result['space_url'],
                    status=result['status'],
                    datasets=datasets,
                    product_ids=product_ids,
                    instructions=instructions,
                    created_by=user_email
                )
                genie_space_db = genie_space_repo.create(db, obj_in=genie_space_create)
                db.commit()

                logger.info(f"Genie Agent persisted: {genie_space_db.id}")

                # Step 7: Send success notification
                if self._notifications_manager:
                    from src.models.notifications import NotificationType
                    await self._notifications_manager.create_user_notification(
                        db=db,
                        user_id=user_email,
                        title="Genie Agent Ready",
                        description=f"Your Genie Agent '{space_name}' has been created with {len(datasets)} datasets.",
                        link=result['space_url'],
                        type=NotificationType.SUCCESS
                    )
                    # repo.create only flushes; background sessions must
                    # commit or the notification is rolled back on close
                    db.commit()

        except Exception as e:
            logger.error(f"Failed to create Genie Agent: {e}", exc_info=True)

            # Send failure notification
            if self._notifications_manager:
                try:
                    with session_factory() as db:
                        from src.models.notifications import NotificationType
                        await self._notifications_manager.create_user_notification(
                            db=db,
                            user_id=user_email,
                            title="Genie Agent Creation Failed",
                            description=f"Failed to create Genie Agent: {str(e)}",
                            type=NotificationType.ERROR
                        )
                        db.commit()
                except Exception as notify_error:
                    logger.error(f"Failed to send error notification: {notify_error}")

            # Persist failed attempt
            try:
                with session_factory() as db:
                    genie_space_create = GenieSpaceCreate(
                        space_id=f"failed-{uuid.uuid4()}",
                        space_name="Failed Space",
                        status="failed",
                        product_ids=product_ids,
                        created_by=user_email,
                        error_message=str(e)
                    )
                    genie_space_repo.create(db, obj_in=genie_space_create)
                    db.commit()
            except Exception as persist_error:
                logger.error(f"Failed to persist error: {persist_error}")

    def save_to_yaml(self, yaml_path: str) -> bool:
        """Save current ODPS v1.0.0 data products to a YAML file.

        System-level export — bypasses per-user ownership scope, and keeps the
        compliance values an import kept apart (``ontosComplianceValuesUnmatched``).
        """
        try:
            all_products_api = self.list_products(is_admin=True)
            products_list = [
                p.model_dump(by_alias=True, context={SHOW_COMPLIANCE_UNMATCHED: True})
                for p in all_products_api
            ]

            with open(yaml_path, 'w') as file:
                yaml.dump(products_list, file, default_flow_style=False, sort_keys=False)

            logger.info(f"Saved {len(products_list)} ODPS products to {yaml_path}")
            return True

        except Exception as e:
            logger.error(f"Error saving ODPS products to YAML {yaml_path}: {e}")
            return False

    # --- ODPS-specific query helpers ---

    def get_distinct_domains(self) -> List[str]:
        """Get distinct domain values from ODPS products."""
        try:
            return self._repo.get_distinct_domains(db=self._db)
        except Exception as e:
            logger.error(f"Error getting distinct domains: {e}", exc_info=True)
            return []

    def get_distinct_tenants(self) -> List[str]:
        """Get distinct tenant values from ODPS products."""
        try:
            return self._repo.get_distinct_tenants(db=self._db)
        except Exception as e:
            logger.error(f"Error getting distinct tenants: {e}", exc_info=True)
            return []

    def get_distinct_statuses(self) -> List[str]:
        """Get all distinct ODPS status values."""
        try:
            return self._repo.get_distinct_statuses(db=self._db)
        except Exception as e:
            logger.error(f"Error getting distinct statuses: {e}", exc_info=True)
            return []

    def get_distinct_product_types(self) -> List[str]:
        """Get distinct product types from output ports."""
        try:
            return self._repo.get_distinct_product_types(db=self._db)
        except Exception as e:
            logger.error(f"Error getting distinct product types: {e}", exc_info=True)
            return []

    def get_distinct_owners(self) -> List[str]:
        """Get distinct owner names from product teams."""
        try:
            return self._repo.get_distinct_owners(db=self._db)
        except Exception as e:
            logger.error(f"Error getting distinct owners: {e}", exc_info=True)
            return []

    # --- SearchableAsset implementation ---

    def _concept_synonyms(self, iris: List[str]) -> Dict[str, List[str]]:
        """skos:altLabel values per concept IRI (served graph). Empty on failure:
        synonyms only widen the index, so a lookup error must not fail indexing."""
        if not iris:
            return {}
        try:
            from rdflib.namespace import SKOS
            from src.repositories.rdf_triples_repository import rdf_triples_repo
            # A savepoint: a failed lookup rolls back only itself, not the caller's
            # transaction (the product write that follows must still succeed).
            with self._db.begin_nested():
                return rdf_triples_repo.current_objects_for_subjects(self._db, iris, str(SKOS.altLabel))
        except Exception as syn_err:
            logger.debug("Could not load concept synonyms for the product search index: %s", syn_err)
            return {}

    def _build_search_index_item(self, product: DataProductApi, preloaded_domains=None, preloaded_concepts=None) -> Optional[SearchIndexItem]:
        """Convert a single DataProduct API model to a SearchIndexItem.

        ``preloaded_concepts`` (linked ontology concept labels/IRI tails) is
        indexed so plain-language queries can match a product via its semantic
        links — the same matching the MCP search tool used to do with a
        dedicated DB lookup. During a full index build the concepts are
        batch-loaded and passed in; on a single upsert they are fetched here.
        """
        if not product.id or not product.name:
            return None

        description = ""
        if product.description:
            parts = []
            if product.description.purpose:
                parts.append(product.description.purpose)
            if product.description.usage:
                parts.append(product.description.usage)
            description = " | ".join(parts)

        tag_strings: List[str] = []
        try:
            for t in (product.tags or []):
                if hasattr(t, 'fully_qualified_name') and t.fully_qualified_name:
                    tag_strings.append(t.fully_qualified_name)
                elif isinstance(t, dict):
                    fqn = t.get('fully_qualified_name') or t.get('tag_fqn')
                    if fqn:
                        tag_strings.append(str(fqn))
                elif hasattr(t, 'tag_name') and t.tag_name:
                    tag_strings.append(str(t.tag_name))
                else:
                    tag_strings.append(str(t))
        except Exception:
            tag_strings = []

        owner_team_name = ""
        if product.owner_team_id:
            try:
                from uuid import UUID
                owner_team = team_repo.get(self._db, id=UUID(product.owner_team_id))
                if owner_team:
                    owner_team_name = owner_team.name or ""
            except Exception as e:
                logger.debug(f"Could not resolve owner_team_id {product.owner_team_id}: {e}")

        product_team_name = product.team.name if product.team and product.team.name else ""
        team_member_names: List[str] = []
        if product.team and product.team.members:
            for member in product.team.members:
                # Deliberately exclude `member.username` — ODPS usernames are often
                # email addresses and this index is readable by anyone with
                # data-products:read; the UI already shows the username on the
                # detail page without needing search to match on it (#921 review).
                if member.name:
                    team_member_names.append(member.name)

        # Index every assigned domain NAME so domain-keyed search matches by any of the
        # product's domains (primary or additional) — issue #520 story 14.
        assigned_domain_names: List[str] = []
        primary_domain_name: Optional[str] = None
        try:
            assigned = preloaded_domains if preloaded_domains is not None else entity_domain_repo.get_domains_for_entity(
                self._db, entity_type="data_product", entity_id=str(product.id)
            )
            assigned_domain_names = [d.domain_name for d in assigned if d.domain_name]
            primary_domain_name = next(
                (d.domain_name for d in assigned if getattr(d, "is_primary", False) and d.domain_name),
                None,
            )
            tag_strings = tag_strings + assigned_domain_names
        except Exception as dom_err:
            logger.debug("Could not load domains for product %s search index: %s", product.id, dom_err)

        # Fallback: index the original ODPS-supplied domain string(s) preserved as the
        # ontosOriginalDomain custom property, so a product imported with an unmatched domain
        # (create_missing off → no native assignment) is still findable by that domain name.
        # De-duped against native names so a resolved domain is not indexed twice.
        try:
            original_domains = [
                d for d in original_domain_strings_from_props(product.customProperties)
                if d and d not in assigned_domain_names
            ]
            if original_domains:
                tag_strings = tag_strings + original_domains
                assigned_domain_names = assigned_domain_names + original_domains
                if not primary_domain_name:
                    primary_domain_name = original_domains[0]
        except Exception as od_err:
            logger.debug("Could not load original domains for product %s search index: %s", product.id, od_err)

        # Index linked ontology concept labels / IRI tails so semantic queries match.
        try:
            from src.repositories.semantic_links_repository import entity_semantic_links_repo
            if preloaded_concepts is not None:
                concept_terms = preloaded_concepts
            else:
                links = entity_semantic_links_repo.list_for_entity(
                    self._db, entity_id=str(product.id), entity_type="data_product"
                )
                concept_terms = []
                for sl in links:
                    label = (sl.label or "").strip()
                    iri_tail = (sl.iri.split('#')[-1].split('/')[-1]).strip() if sl.iri else ""
                    concept_terms.extend(v for v in (label, iri_tail) if v)
                # Concept synonyms (skos:altLabel): "sales" as a synonym of Revenue finds
                # the products linked to Revenue (#1608).
                synonyms = self._concept_synonyms([sl.iri for sl in links if sl.iri])
                concept_terms.extend(s for sl in links for s in synonyms.get(sl.iri, []))
            tag_strings = tag_strings + [c for c in concept_terms if c]
        except Exception as sem_err:
            logger.debug("Could not load semantic links for product %s search index: %s", product.id, sem_err)

        extra_data = {
            "status": product.status or "",
            "version": product.version or "",
            # Primary domain for display; full assigned set for exact domain filtering.
            "domain": primary_domain_name or product.domain or "",
            "domains": assigned_domain_names,
            "owner": owner_team_name or product_team_name,
            "owner_team": owner_team_name,
            "product_team": product_team_name,
            "team_members": ", ".join(team_member_names),
        }

        # Dedupe tag_strings while preserving insertion order. The list accumulates
        # from multiple sources (unified tags, assigned domains, ontosOriginalDomain,
        # concept labels) and the same string often lands twice — e.g. a tag that is
        # also a domain name, or a native-matched domain whose name also appears in
        # the preserved YAML string. Duplicates waste the result's tags[:5] slice.
        tag_strings = list(dict.fromkeys(t for t in tag_strings if t))

        return SearchIndexItem(
            id=f"product::{product.id}",
            type="data-product",
            feature_id="data-products",
            title=product.name,
            description=description,
            link=f"/data-products/{product.id}",
            tags=tag_strings,
            extra_data=extra_data,
        )

    def _update_search_index(self, product: DataProductApi) -> None:
        """Build a SearchIndexItem from a product and upsert it into the index."""
        item = self._build_search_index_item(product)
        if item:
            self._notify_index_upsert(item)

    def get_search_index_items(self) -> List[SearchIndexItem]:
        """Fetches ODPS v1.0.0 data products and maps them to SearchIndexItem format.

        System-level caller (search indexer) — uses ``is_admin=True`` to bypass
        the per-user ownership scope. Per-user filtering happens at query time
        in the search route, not at index-build time.
        """
        logger.info("Fetching ODPS products for search indexing...")
        items = []
        try:
            products_api = self.list_products(is_admin=True)
            # Batch-load domains once for the whole index build (avoids N+1).
            domains_map = entity_domain_repo.get_domains_for_entities(
                self._db, entity_type="data_product", entity_ids=[str(p.id) for p in products_api]
            ) if products_api else {}
            # Batch-load linked concept terms once (label + IRI tail) for semantic search.
            concepts_map: Dict[str, List[str]] = {}
            try:
                from src.repositories.semantic_links_repository import entity_semantic_links_repo
                product_links = [
                    sl for sl in entity_semantic_links_repo.list_all(self._db)
                    if sl.entity_type == "data_product"
                ]
                synonyms = self._concept_synonyms([sl.iri for sl in product_links if sl.iri])
                for sl in product_links:
                    label = (sl.label or "").strip()
                    iri_tail = (sl.iri.split('#')[-1].split('/')[-1]).strip() if sl.iri else ""
                    terms = [v for v in (label, iri_tail) if v]
                    terms.extend(synonyms.get(sl.iri, []))
                    if terms:
                        concepts_map.setdefault(str(sl.entity_id), []).extend(terms)
            except Exception as sem_err:
                logger.debug("Could not batch-load semantic links for search index: %s", sem_err)
            for product in products_api:
                item = self._build_search_index_item(
                    product,
                    preloaded_domains=domains_map.get(str(product.id), []),
                    preloaded_concepts=concepts_map.get(str(product.id), []),
                )
                if item:
                    items.append(item)
            logger.info(f"Prepared {len(items)} ODPS products for search index.")
            return items
        except Exception as e:
            logger.error(f"Error fetching/mapping ODPS products for search: {e}", exc_info=True)
            return []

    def _create_imported_product(self, product_data: Dict[str, Any], **kwargs) -> DataProductApi:
        """Create and commit one product of a batch import, in its own savepoint.

        A product that fails after its first flush leaves nothing, and on
        Postgres its failed statement doesn't abort the transaction of the rest
        of the import. Each product is committed once created, so a
        session-wide rollback inside (a repository's error path) only loses
        this one. Raises when the product isn't created, with the session
        usable for the next product.
        """
        savepoint = self._db.begin_nested()
        try:
            created = self.create_product(product_data, create_missing_type=True, **kwargs)
            if savepoint.is_active:
                savepoint.commit()
            else:
                # Deactivated by a failed flush a helper swallowed, or ended by
                # a commit or a session-wide rollback inside (nothing to undo)
                self._end_savepoint(savepoint)
                if not self._product_row_exists(created.id):
                    # Writes made after that rollback are in a new transaction
                    # holding only this product's work: drop them too
                    self._db.rollback()
                    raise RuntimeError(
                        f"Product {created.id} was rolled back while it was imported"
                    )
            self._db.commit()
            return created
        except Exception:
            already_ended = self._end_savepoint(savepoint)
            if already_ended or not self._db.is_active:
                # e.g. the commit failed, or create_product kept writing after a
                # session-wide rollback a helper swallowed: only this product's
                # work is uncommitted
                self._db.rollback()
            raise

    @staticmethod
    def _drop_unknown_delivery_methods(session: Session, product: DataProductCreate) -> None:
        """Clear an imported output port's delivery method that doesn't exist here (an
        export from another Ontos): the port would otherwise fail its foreign key."""
        from src.repositories.delivery_methods_repository import delivery_method_repo
        for port in product.outputPorts or []:
            if not port.deliveryMethodId:
                continue
            try:
                known = delivery_method_repo.get(session, uuid.UUID(str(port.deliveryMethodId)))
            except ValueError:  # not a UUID
                known = None
            if known is None:
                logger.info("Imported output port %r: delivery method %s not found, not kept",
                            port.name, port.deliveryMethodId)
                port.deliveryMethodId = None

    @staticmethod
    def _end_savepoint(savepoint) -> bool:
        """Roll back a savepoint that is still open, also when a failed flush
        deactivated it (``is_active`` is then False, but it needs a rollback).
        Returns True when it had already ended."""
        try:
            savepoint.rollback()
        except ResourceClosedError:
            return True  # already ended by a commit or a session-wide rollback
        return False

    def _product_row_exists(self, product_id: str) -> bool:
        """Whether the product's row is in the database (not just in the session)."""
        from src.db_models.data_products import DataProductDb
        return self._db.query(DataProductDb.id).filter(
            DataProductDb.id == product_id).first() is not None

    # --- Tag integration helpers ---

    def _ensure_default_tag_namespace(self, parsed_files, user: Optional[str]) -> None:
        """Create and commit the default tag namespace before an import's products
        are, if one of them has tags. Creating it only flushes, and created inside a
        product's savepoint it would go with that product's rollback; nothing else of
        the import is pending yet, so the commit here holds only the namespace."""
        if not self._tags_manager:
            return
        if not any(
            isinstance(entity, dict) and entity.get('tags')
            for _filename, entities, _error in parsed_files for entity in entities or []
        ):
            return
        try:
            if self._tags_manager.get_namespace_by_name(self._db, name=DEFAULT_NAMESPACE_NAME) is None:
                self._tags_manager.get_or_create_default_namespace(self._db, user_email=user)
                self._db.commit()
        except Exception as e:
            # The tags of the products then fail on their own, as before
            self._db.rollback()
            logger.warning(f"Could not create the default tag namespace for the import: {e}")

    def _assign_tags_to_product(
        self, product_id: str, tags_data: List[Dict[str, Any]], commit: bool = True,
    ) -> None:
        """Helper to assign tags to an ODPS data product.

        With ``commit=False`` (a batch import) the tags are only flushed, in a
        savepoint, so a failure is rolled back without aborting the import's
        transaction (Postgres).
        """
        if not self._tags_manager:
            logger.warning("TagsManager not available, cannot assign tags")
            return

        try:
            assigned_tags = []
            for tag_data in tags_data:
                if isinstance(tag_data, dict):
                    try:
                        assigned_tag = AssignedTagCreate(**tag_data)
                        assigned_tags.append(assigned_tag)
                    except Exception as e:
                        logger.warning(f"Failed to parse tag data {tag_data}: {e}")
                else:
                    try:
                        assigned_tag = AssignedTagCreate(tag_fqn=str(tag_data), assigned_value=None)
                        assigned_tags.append(assigned_tag)
                    except Exception as e:
                        logger.warning(f"Failed to create AssignedTagCreate from string {tag_data}: {e}")

            # An explicit empty list removes every tag (#1435). A list whose entries
            # couldn't be read is not taken as "no tags", so it keeps the current ones.
            if not assigned_tags and tags_data:
                logger.debug(f"No valid tags to assign to ODPS product {product_id}")
                return

            if commit:
                self._tags_manager.set_tags_for_entity(
                    db=self._db,
                    entity_id=product_id,
                    entity_type="data_product",
                    tags=assigned_tags,
                    user_email="system"
                )
            else:
                with self._db.begin_nested():
                    self._tags_manager.set_tags_for_entity(
                        db=self._db, entity_id=product_id, entity_type="data_product",
                        tags=assigned_tags, user_email="system", commit=False,
                    )
            logger.debug(f"Successfully assigned {len(assigned_tags)} tags to ODPS product {product_id}")

        except Exception as e:
            logger.error(f"Failed to assign tags to ODPS product {product_id}: {e}", exc_info=True)

    def _load_product_with_tags(
        self, db_obj, db: Optional[Session] = None, preloaded_domains=None,
        preloaded_contracts: Optional[Dict[str, Any]] = None,
        preloaded_owner_team_names: Optional[Dict[str, str]] = None,
        preloaded_project_names: dict[str, str] | None = None,
        preloaded_tags: list[AssignedTag] | None = None,
        prefer_loaded_values: bool = False,
    ) -> DataProductApi:
        """Helper to load an ODPS data product with its associated tags.

        ``db`` must be the caller's request session on write paths (create/update) so the
        domains just written in that transaction are visible; otherwise the manager's
        startup session is used and the response would show empty domains.

        ``preloaded_domains`` is forwarded to ``_attach_domains`` so batch list callers
        can supply pre-fetched domains and avoid a per-row lookup (N+1).

        ``preloaded_owner_team_names`` suppresses per-row team/member loads, including
        for missing teams when the supplied map is empty. None retains single reads.

        ``preloaded_project_names`` likewise suppresses per-row project/team loads.
        None retains single reads; an empty map leaves project names unset.

        ``preloaded_tags`` supplies the list path's complete tag metadata. An empty
        list skips the tag query; None retains the single-product read and fallback.
        """
        try:
            validation_source = db_obj
            if isinstance(db_obj, ReadProjection):
                validation_source = vars(db_obj)
            elif prefer_loaded_values:
                state = sa_inspect(db_obj, raiseerr=False)
                # Never turn an expired/unloaded ORM value into an API default.
                if state is not None and not state.unloaded.intersection(_PRODUCT_API_INPUT_NAMES):
                    validation_source = state.dict
            product_api = self._attach_domains(
                DataProductApi.model_validate(
                    validation_source, context={"_data_product_orm_source": db_obj},
                ), db=db, preloaded_domains=preloaded_domains,
            )
            _apply_product_type(product_api, db_obj)

            if self._tags_manager:
                try:
                    assigned_tags = (
                        preloaded_tags
                        if preloaded_tags is not None
                        else self._entity_tag_repo.get_assigned_tags_for_entity(
                            db=self._db,
                            entity_id=db_obj.id,
                            entity_type="data_product",
                        )
                    )
                    product_api.tags = assigned_tags
                except Exception as e:
                    logger.error(f"Failed to load tags for ODPS product {db_obj.id}: {e}")
                    product_api.tags = []
            else:
                product_api.tags = []

            # Resolve owner team name
            if product_api.owner_team_id:
                try:
                    from uuid import UUID
                    owner_team_id = UUID(product_api.owner_team_id)
                    if preloaded_owner_team_names is not None:
                        product_api.owner_team_name = preloaded_owner_team_names.get(str(owner_team_id))
                    else:
                        owner_team = team_repo.get(self._db, id=owner_team_id)
                        product_api.owner_team_name = owner_team.name if owner_team else None
                except Exception as e:
                    logger.debug(f"Could not resolve owner_team: {e}")

            # Resolve project name
            if product_api.project_id:
                try:
                    if preloaded_project_names is not None:
                        product_api.project_name = preloaded_project_names.get(product_api.project_id)
                    else:
                        from src.repositories.projects_repository import project_repo
                        project = project_repo.get(self._db, id=product_api.project_id)
                        product_api.project_name = project.name if project else None
                except Exception as e:
                    logger.debug(f"Could not resolve project: {e}")

            # Resolve contract names and delivery method names for output + input ports.
            # Prefer the batch-preloaded contracts map (list path) to avoid N+1; fall
            # back to a per-port repo.get() for the single-entity callers (#854 review).
            # A None contractName tells the frontend the id is dangling so it doesn't
            # render a navigable link that leads to a 404.
            def _resolve_port_contract(port):
                if not port.contractId:
                    return
                try:
                    if preloaded_contracts is not None:
                        contract = preloaded_contracts.get(port.contractId)
                    else:
                        from src.repositories.data_contracts_repository import data_contract_repo
                        contract = data_contract_repo.get(self._db, id=port.contractId)
                    port.contractName = contract.name if contract else None
                except Exception as e:
                    logger.debug(f"Could not resolve port contract {port.contractId}: {e}")

            if product_api.outputPorts:
                from src.repositories.delivery_methods_repository import delivery_method_repo
                for port in product_api.outputPorts:
                    _resolve_port_contract(port)
                    if port.deliveryMethodId:
                        try:
                            dm = delivery_method_repo.get(self._db, port.deliveryMethodId)
                            port.deliveryMethodName = dm.name if dm else None
                        except Exception as e:
                            logger.debug(f"Could not resolve delivery method: {e}")

            if product_api.inputPorts:
                for port in product_api.inputPorts:
                    _resolve_port_contract(port)

            return product_api

        except Exception as e:
            logger.error(f"Failed to load ODPS product with tags: {e}")
            return _apply_product_type(
                self._attach_domains(DataProductApi.model_validate(db_obj)), db_obj
            )

    def assign_tag_to_product(self, product_id: str, tag_id: str, assigned_value: Optional[str] = None,
                              assigned_by: str = "system") -> bool:
        """Public method to assign a tag to an ODPS data product."""
        if not self._tags_manager:
            logger.error("TagsManager not available, cannot assign tag")
            return False

        try:
            self._entity_tag_repo.add_tag_to_entity(
                db=self._db,
                tag_id=tag_id,
                entity_id=product_id,
                entity_type="data_product",
                assigned_value=assigned_value,
                assigned_by=assigned_by
            )
            return True
        except Exception as e:
            logger.error(f"Failed to assign tag {tag_id} to ODPS product {product_id}: {e}")
            return False

    def remove_tag_from_product(self, product_id: str, tag_id: str) -> bool:
        """Public method to remove a tag from an ODPS data product."""
        if not self._tags_manager:
            logger.error("TagsManager not available, cannot remove tag")
            return False

        try:
            removed = self._entity_tag_repo.remove_tag_from_entity(
                db=self._db,
                tag_id=tag_id,
                entity_id=product_id,
                entity_type="data_product"
            )
        except Exception as e:
            logger.error(f"Failed to remove tag {tag_id} from ODPS product {product_id}: {e}")
            return False
        if removed:
            # Tags are indexed, so drop the removed one from search too.
            try:
                product = self.get_product(product_id)
                if product:
                    self._update_search_index(product)
            except Exception as e:  # the tag is gone either way; the next reconcile catches up
                logger.warning(
                    f"Search reindex after removing tag {tag_id} from {product_id} failed: {e}"
                )
        return removed

    def get_product_tags(self, product_id: str) -> List[Dict[str, Any]]:
        """Public method to get all tags assigned to an ODPS data product."""
        if not self._tags_manager:
            logger.warning("TagsManager not available, returning empty tags list")
            return []

        try:
            return self._entity_tag_repo.get_assigned_tags_for_entity(
                db=self._db,
                entity_id=product_id,
                entity_type="data_product"
            )
        except Exception as e:
            logger.error(f"Failed to get tags for ODPS product {product_id}: {e}")
            return []

    def _preprocess_tags_for_yaml_loading(self, product_dict: Dict[str, Any]) -> None:
        """Convert tag_fqn format in YAML to AssignedTagCreate format."""
        def process_tags_in_dict(obj: Dict[str, Any]):
            if 'tags' in obj and isinstance(obj['tags'], list):
                new_tags = []
                for tag_item in obj['tags']:
                    if isinstance(tag_item, dict) and 'tag_fqn' in tag_item:
                        if 'assigned_value' not in tag_item:
                            tag_item['assigned_value'] = None
                        new_tags.append(tag_item)
                    elif isinstance(tag_item, str):
                        new_tags.append({"tag_fqn": tag_item, "assigned_value": None})
                    else:
                        if isinstance(tag_item, dict) and 'assigned_value' not in tag_item:
                            tag_item['assigned_value'] = None
                        new_tags.append(tag_item)
                obj['tags'] = new_tags

            for key, value in obj.items():
                if isinstance(value, dict):
                    process_tags_in_dict(value)
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            process_tags_in_dict(item)

        process_tags_in_dict(product_dict)

    # --- Contract-Product Integration (ODPS v1.0.0) ---

    def create_from_contract(
        self,
        contract_id: str,
        product_name: str,
        version: str,
        output_port_name: Optional[str] = None,
        user_email: Optional[str] = None,
        product_type: Optional[str] = None,
    ) -> DataProductApi:
        """
        Creates a new ODPS v1.0.0 Data Product from an existing Data Contract.

        The contract governs one output port of the product. Inherits domain,
        owner team, and project from the contract.

        Args:
            contract_id: ID of the contract to create product from
            product_name: Name for the new data product
            version: Version string for the product
            output_port_name: Optional name for the output port
            user_email: Who the ``on_create`` workflows run for (``create_product``)
            product_type: Optional product type key. Must be an active type;
                when omitted, the default type is used (if one is set). Stored
                on ``product_type_id``.

        Returns:
            Created DataProduct API model

        Raises:
            UnknownDataProductTypeError: If product_type is unknown or inactive
            ValueError: If contract doesn't exist or is not in valid status
        """
        logger.info("Creating ODPS Data Product '%s' from contract %s", product_name, contract_id)

        if product_type:
            type_db = data_product_types_repo.get_by_key(self._db, product_type)
            if type_db is None or not type_db.is_active:
                raise UnknownDataProductTypeError(product_type)
        else:
            type_db = data_product_types_repo.get_default(self._db)

        from src.repositories.data_contracts_repository import data_contract_repo

        # Validate contract exists
        contract_db = data_contract_repo.get(db=self._db, id=contract_id)
        if not contract_db:
            raise ValueError(f"Data Contract with ID {contract_id} not found")

        # An active-category stage or approved, the rule for publishing it
        if contract_db.status and not lifecycle_service.contract_publishable(
                self._db, contract_db):
            raise ValueError(
                f"Cannot create product from contract in status '{contract_db.status}'. "
                "Contract must be approved or active."
            )

        # Create ODPS product data
        product_id = str(uuid.uuid4())
        product_data = {
            'id': product_id,
            'apiVersion': 'v1.0.0',
            'kind': 'DataProduct',
            'name': product_name,
            'version': version,
            'status': DataProductStatus.DRAFT.value,
            'description': {
                'purpose': f"Data Product created from contract: {contract_db.name}",
                'limitations': None,
                'usage': None
            },
            'inputPorts': [],
            'outputPorts': [
                {
                    'name': output_port_name or contract_db.name,
                    'version': version,
                    'description': f"Output governed by contract: {contract_db.name}",
                    'contractId': contract_id  # Link to contract
                }
            ]
        }

        # TODO: Add team members from contract owner
        if contract_db.owner_team_id:
            product_data['team'] = {
                'name': f"Team from contract {contract_db.name}",
                'members': []  # Could populate from contract owner
            }

        # Inherit the contract's domain assignments.
        contract_domains = entity_domain_repo.get_domains_for_entity(
            self._db, entity_type="data_contract", entity_id=contract_id
        )
        if contract_domains:
            product_data['domain_ids'] = [d.domain_id for d in contract_domains]
            product_data['primary_domain_id'] = next(
                (d.domain_id for d in contract_domains if d.is_primary), None
            )

        # create_product moves it onto product_type_id
        if type_db is not None:
            product_data[PRODUCT_TYPE_PROPERTY] = type_db.key

        # Create the product
        created_product = self.create_product(product_data, workflow_user=user_email)

        logger.info("Created ODPS Data Product %s from contract %s", created_product.id, contract_id)
        return created_product

    def get_products_by_contract(self, contract_id: str) -> List[DataProductApi]:
        """
        Get all ODPS Data Products that use a specific Data Contract.

        Args:
            contract_id: ID of the contract to search for

        Returns:
            List of DataProduct API models with output ports linked to this contract
        """
        logger.debug(f"Fetching ODPS products linked to contract {contract_id}")

        try:
            from src.db_models.data_products import OutputPortDb

            # Query output_ports directly to find all product_ids referencing this contract.
            # This avoids loading all products and is immune to session identity-map staleness.
            self._db.expire_all()
            port_rows = (
                self._db.query(OutputPortDb.product_id)
                .filter(OutputPortDb.contract_id == contract_id)
                .distinct()
                .all()
            )
            product_ids = [row[0] for row in port_rows]
            logger.debug(f"Found {len(product_ids)} product IDs with output ports linked to contract {contract_id}")

            linked_products = []
            for pid in product_ids:
                product_db = self._repo.get(db=self._db, id=pid)
                if product_db:
                    linked_products.append(self._load_product_with_tags(product_db))

            logger.info(f"Found {len(linked_products)} ODPS products linked to contract {contract_id}")
            return linked_products

        except Exception as e:
            logger.error(f"Error fetching ODPS products by contract {contract_id}: {e}")
            raise

    @staticmethod
    def contract_ids_of(product) -> List[str]:
        """The distinct contract IDs on ``product``'s output ports, in port order."""
        contract_ids: List[str] = []
        for port in product.outputPorts or []:
            if port.contractId and port.contractId not in contract_ids:
                contract_ids.append(port.contractId)
        return contract_ids

    def get_contracts_for_product(self, product_id: str) -> List[str]:
        """
        Get all Data Contract IDs associated with an ODPS Data Product's output ports.

        Args:
            product_id: ID of the product

        Returns:
            List of contract IDs (may be empty)
        """
        logger.debug(f"Fetching contracts for ODPS product {product_id}")

        try:
            product = self.get_product(product_id)
            if not product:
                raise ValueError(f"Product with ID {product_id} not found")

            contract_ids = self.contract_ids_of(product)

            logger.info(f"Found {len(contract_ids)} contracts for ODPS product {product_id}")
            return contract_ids

        except Exception as e:
            logger.error(f"Error fetching contracts for ODPS product {product_id}: {e}")
            raise

    # ------------------------------------------------------------------
    # Dataset hierarchy (Phase 5 — asset-backed datasets)
    # ------------------------------------------------------------------

    def get_product_datasets(
        self,
        product_id: str,
        db: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Return Dataset assets linked to this product via hasDataset relationships.

        Each entry contains the asset summary plus the relationship ID.
        """
        session = db or self._db
        rels = entity_relationship_repo.query_filtered(
            session,
            source_type="DataProduct",
            source_id=product_id,
            relationship_type="hasDataset",
        )
        linked = [(r, asset_repo.get(session, r.target_id)) for r in rels]
        linked = [(r, asset) for r, asset in linked if asset]
        # The datasets' tags in one query, not one per dataset
        tags_by_asset = entity_tag_repo.get_assigned_tags_for_entities(
            session, entity_ids=[str(asset.id) for _, asset in linked], entity_type="asset",
        ) if linked else {}
        results = []
        for r, asset in linked:
            results.append({
                "relationship_id": str(r.id),
                "dataset_id": str(asset.id),
                "name": asset.name,
                "description": asset.description,
                "status": asset.status,
                "properties": public_properties(asset.properties) or {},
                "tags": [_dataset_tag_string(t) for t in tags_by_asset.get(str(asset.id), [])],
                "created_at": asset.created_at.isoformat() if asset.created_at else None,
            })
        return results

    def get_product_hierarchy(
        self,
        product_id: str,
        db: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Resolve the full DP > Dataset > Table/View > Column hierarchy.

        Returns a nested dict:
        {
          "product_id": "...",
          "product_name": "...",
          "datasets": [
            {
              "dataset_id": "...", "name": "...", "status": "...",
              "tables": [ { "id", "name", "location", "columns": [...] } ],
              "views": [ { "id", "name", "location", "columns": [...] } ],
              "contract": { "id", "type" } | null
            }, ...
          ]
        }
        """
        session = db or self._db

        product = self.get_product(product_id)
        if not product:
            raise ValueError(f"Product {product_id} not found")

        datasets_out = []
        ds_rels = entity_relationship_repo.query_filtered(
            session,
            source_type="DataProduct",
            source_id=product_id,
            relationship_type="hasDataset",
        )

        for ds_rel in ds_rels:
            ds_asset = asset_repo.get(session, ds_rel.target_id)
            if not ds_asset:
                continue

            ds_entry: Dict[str, Any] = {
                "dataset_id": str(ds_asset.id),
                "name": ds_asset.name,
                "description": ds_asset.description,
                "status": ds_asset.status,
                "properties": public_properties(ds_asset.properties) or {},
                "tables": [],
                "views": [],
                "contract": None,
            }

            child_rels = entity_relationship_repo.query_filtered(
                session,
                source_type="Dataset",
                source_id=str(ds_asset.id),
            )

            for child_rel in child_rels:
                if child_rel.relationship_type == "governedBy":
                    ds_entry["contract"] = {
                        "id": child_rel.target_id,
                        "type": child_rel.target_type,
                    }
                    continue

                child_asset = asset_repo.get(session, child_rel.target_id)
                if not child_asset:
                    continue

                child_entry = {
                    "id": str(child_asset.id),
                    "name": child_asset.name,
                    "location": child_asset.location,
                    "status": child_asset.status,
                    "properties": public_properties(child_asset.properties) or {},
                    "columns": [],
                }

                col_rels = entity_relationship_repo.query_filtered(
                    session,
                    source_type=child_rel.target_type,
                    source_id=child_rel.target_id,
                    relationship_type="hasColumn",
                )
                for col_rel in col_rels:
                    col_asset = asset_repo.get(session, col_rel.target_id)
                    if col_asset:
                        child_entry["columns"].append({
                            "id": str(col_asset.id),
                            "name": col_asset.name,
                            "properties": public_properties(col_asset.properties) or {},
                        })

                if child_rel.relationship_type == "hasTable":
                    ds_entry["tables"].append(child_entry)
                elif child_rel.relationship_type == "hasView":
                    ds_entry["views"].append(child_entry)

            datasets_out.append(ds_entry)

        return {
            "product_id": product_id,
            "product_name": product.name or product_id,
            "datasets": datasets_out,
        }

    # Role mapping from Business Role names to ODPS team role strings
    BUSINESS_ROLE_TO_TEAM_ROLE = {
        "data owner": "owner",
        "technical owner": "technical steward",
        "business sponsor": "business steward",
    }

    def _merge_business_owners_into_team(
        self, members_list: list, db_session, object_type: str, object_id: str
    ) -> list:
        """Merge active Business Owners into the team members list for YAML export.
        Deduplicates by (username/email, role). Owners take precedence over existing members."""
        from src.repositories.business_owners_repository import business_owner_repo

        try:
            active_owners = business_owner_repo.get_for_object(
                db_session, object_type=object_type, object_id=object_id, active_only=True
            )
        except Exception:
            return members_list

        if not active_owners:
            return members_list

        existing_keys = {
            (m.get('username', '').lower(), m.get('role', '').lower())
            for m in members_list
        }

        for owner in active_owners:
            # A group owner isn't a team member (a username): not exported here (#1795)
            if not owner.user_email:
                continue
            role_name = owner.role.name if owner.role else 'owner'
            team_role = self.BUSINESS_ROLE_TO_TEAM_ROLE.get(role_name.lower(), role_name.lower())
            username = owner.user_email
            key = (username.lower(), team_role.lower())

            if key not in existing_keys:
                member_dict = {'role': team_role, 'username': username}
                if owner.user_name:
                    member_dict['name'] = owner.user_name
                members_list.append(member_dict)
                existing_keys.add(key)

        return members_list

    @staticmethod
    def _owner_team_value(session: Session, team_id: Optional[str]) -> Optional[Dict[str, str]]:
        """The ``ontosOwnerTeam`` value for the owner team: ``{id, name}`` (the shape
        contracts use), only ``{id}`` when the team no longer exists, None when unset."""
        if not team_id:
            return None
        try:
            team = team_repo.get(session, id=UUID(str(team_id)))
        except (ValueError, TypeError):
            team = None
        return {"id": str(team.id), "name": team.name} if team else {"id": str(team_id)}

    @staticmethod
    def _resolve_owner_team(session: Session, value: Any) -> Optional[str]:
        """The id of the existing team an ``ontosOwnerTeam`` value names: ``{id, name}``
        by id, then by name; a bare name (older exports) by name."""
        if isinstance(value, str):
            value = {"name": value}
        if not isinstance(value, dict):
            return None
        team_id = value.get("id")
        if isinstance(team_id, str) and team_id:
            try:
                team = team_repo.get(session, id=UUID(team_id))
            except (ValueError, TypeError):
                team = None
            if team:
                return str(team.id)
        name = value.get("name")
        team = team_repo.get_by_name(session, name=name) if isinstance(name, str) and name else None
        return str(team.id) if team else None

    @classmethod
    def _apply_imported_owner_team(cls, session: Session, product_data: Dict[str, Any]) -> None:
        """Set ``owner_team_id`` from an exported ``ontosOwnerTeam`` custom property.

        Only when the payload names no owner team and the property names an existing
        team (the property is then consumed); otherwise it stays a plain custom property.
        """
        props = product_data.get('customProperties')
        if not isinstance(props, list) or product_data.get('owner_team_id'):
            return
        for item in props:
            if isinstance(item, dict) and item.get('property') == ONTOS_OWNER_TEAM_PROPERTY:
                team_id = cls._resolve_owner_team(session, item.get('value'))
                if team_id:
                    product_data['owner_team_id'] = team_id
                    props.remove(item)
                return

    def build_odps_export(
        self,
        product_id: str,
        db: Optional[Session] = None,
        compliance_read=None,
        *,
        strict: bool = False,
    ) -> Dict[str, Any]:
        """Build a full ODPS v1.0.0-compatible YAML export of a Data Product.

        ``compliance_read`` (a ``ValuesReadAccess``): the exporting user's right to
        read the product's compliance template values; without it they're omitted.

        Includes the standard ODPS structure plus entity relationship-based
        dataset hierarchy as an extension section. With ``strict`` a failure to load
        the dataset hierarchy raises instead of dropping ``datasets`` with a warning:
        a sealed manifest must never be built from a partial export.
        """
        session = db or self._db
        product = self.get_product(product_id)
        if not product:
            raise ValueError(f"Product {product_id} not found")

        # ``status`` is the Stage Category's standard value; the exact stage and
        # group travel as ontosLifecycleStage / ontosLifecycleStageGroup
        export_status, lifecycle_props = lifecycle_service.export_status(
            session, 'data_product', product
        )
        # The product is exported as the ODPS version it was stored as, so a v1.0.0
        # product never gets a v1.1.0-only field
        version = odps_versions.normalize(product.apiVersion)
        odps: Dict[str, Any] = {
            "kind": product.kind or "DataProduct",
            "apiVersion": version,
            "id": product.id,
            "status": export_status,
        }

        if product.name:
            odps["name"] = product.name
        if product.version:
            odps["version"] = product.version
        # Domain fields (primary name + additionalDomains) via the shared export adapter.
        domain_export_adapter.apply_odcs(odps, session, "data_product", product_id)
        if product.tenant:
            odps["tenant"] = product.tenant
        created_ts = _odps_timestamp(product.productCreatedTs)
        if created_ts:
            odps["productCreatedTs"] = created_ts

        tag_names = [
            t.tag_name if getattr(t, 'namespace_name', None) in (None, 'default')
            else t.fully_qualified_name
            for t in (product.tags or []) if getattr(t, 'tag_name', None)
        ]
        if tag_names:
            odps["tags"] = tag_names

        if product.description:
            desc: Dict[str, Any] = {}
            if product.description.purpose:
                desc["purpose"] = product.description.purpose
            if product.description.usage:
                desc["usage"] = product.description.usage
            if product.description.limitations:
                desc["limitations"] = product.description.limitations
            desc.update(_odps_non_empty(**_odps_element_extras(
                product.description, version,
                only=("customProperties", "authoritativeDefinitions"))))
            if desc:
                odps["description"] = desc

        for field in ("deprecated", "synonyms", "context"):
            value = getattr(product, field, None)
            if value is not None and odps_versions.supports(field, version):
                odps[field] = value
        product_type_key = None
        if odps_versions.supports('root_type', version):
            # v1.1.0 has the product type as a field of its own, not a custom property
            product_type_key = next(
                (cp.value for cp in product.customProperties or []
                 if cp.property == PRODUCT_TYPE_PROPERTY and cp.value), None)
            if product_type_key:
                odps["type"] = _ODPS_TYPE_SPELLING.get(product_type_key, product_type_key)

        if product.inputPorts:
            odps["inputPorts"] = [
                _odps_non_empty(
                    name=p.name, version=p.version, contractId=p.contractId,
                    **_odps_element_extras(
                        p, version, extra_properties=_port_asset_properties(p)),
                )
                for p in product.inputPorts
            ]

        if product.outputPorts:
            odps["outputPorts"] = [
                _odps_non_empty(
                    name=p.name, description=p.description, type=p.type,
                    version=p.version, contractId=p.contractId,
                    sbom=[
                        _odps_non_empty(
                            type=b.type, url=b.url,
                            **(_odps_element_extras(b, version, only=_SBOM_FIELDS)
                               if odps_versions.supports('sbom_extras', version) else {}),
                        )
                        for b in p.sbom or []
                    ],
                    inputContracts=[
                        {"id": c.id, "version": c.version} for c in p.inputContracts or []
                    ],
                    # ODPS has no port status, server, PII, auto-approve, delivery
                    # method or asset: carried as custom properties.
                    **_odps_element_extras(p, version, extra_properties=_port_ontos_properties(p)),
                )
                for p in product.outputPorts
            ]

        if product.managementPorts:
            odps["managementPorts"] = [
                _odps_non_empty(
                    name=p.name, content=p.content, type=p.type, url=p.url,
                    channel=p.channel, description=p.description,
                    **_odps_element_extras(p, version),
                )
                for p in product.managementPorts
            ]

        if product.support:
            odps["support"] = [
                _odps_non_empty(
                    channel=s.channel, url=s.url, description=s.description,
                    tool=s.tool, scope=s.scope, invitationUrl=s.invitationUrl,
                    **_odps_element_extras(s, version, only=_SBOM_FIELDS),
                )
                for s in product.support
            ]

        # Build team members from ODPS data, then merge active Business Owners
        team_members = []
        if product.team and product.team.members:
            team_members = [
                _odps_non_empty(
                    username=m.username, role=m.role, name=getattr(m, 'name', None),
                    description=m.description,
                    dateIn=m.dateIn.isoformat() if m.dateIn else None,
                    dateOut=m.dateOut.isoformat() if m.dateOut else None,
                    replacedByUsername=m.replacedByUsername,
                    **_odps_element_extras(m, version, only=_SBOM_FIELDS),
                )
                for m in product.team.members
            ]
        team_members = self._merge_business_owners_into_team(
            team_members, session, 'data_product', product_id
        )
        team_extras = _odps_non_empty(**(
            _odps_element_extras(
                product.team, version,
                only=("tags", "customProperties", "authoritativeDefinitions"))
            if product.team else {}))
        if team_members or team_extras:
            team_name = product.team.name if product.team else None
            odps["team"] = {**({"members": team_members} if team_members else {}), **team_extras}
            if team_name:
                odps["team"]["name"] = team_name
            if product.team and product.team.description:
                odps["team"]["description"] = product.team.description

        if product.customProperties:
            nested = odps_versions.supports('nested_id', version)
            rebuilt_props = [
                _odps_custom_property(cp, nested) for cp in product.customProperties
                if not (product_type_key and cp.property == PRODUCT_TYPE_PROPERTY)
            ]
            # Preserve the additionalDomains entry apply_odcs injected above; a plain
            # overwrite here drops additional domains on export/round-trip.
            odps["customProperties"] = domain_export_adapter.merge_custom_properties(
                rebuilt_props, odps.get("customProperties")
            )
        # Compliance template values of the product (replaces a stored copy)
        compliance_template_exchange.apply_product_export(
            session, odps, product_id=product_id, access=compliance_read
        )

        # ontosEntityId (#853): re-derive the current Ontos primary key so a re-import can
        # detect/rebind. ontosOriginalId (provenance) rides along in the rebuilt properties.
        _upsert_custom_property(odps, ONTOS_ENTITY_ID_PROPERTY, product.id)
        for prop, value in lifecycle_custom_properties(product, 'data_product').items():
            _upsert_custom_property(odps, prop, value)
        for prop, value in lifecycle_props.items():
            _upsert_custom_property(odps, prop, value)
        owner_team = self._owner_team_value(session, product.owner_team_id)
        if owner_team:
            _upsert_custom_property(odps, ONTOS_OWNER_TEAM_PROPERTY, owner_team)

        if product.authoritativeDefinitions:
            odps["authoritativeDefinitions"] = [
                _odps_authoritative_definition(ad, odps_versions.supports('nested_id', version))
                for ad in product.authoritativeDefinitions
            ]

        # Extension: include entity relationship-based dataset hierarchy
        try:
            hierarchy = self.get_product_hierarchy(product_id, db=session)
            if hierarchy.get("datasets"):
                datasets_export = []
                for ds in hierarchy["datasets"]:
                    ds_export: Dict[str, Any] = {
                        "name": ds["name"],
                        "status": ds.get("status"),
                    }
                    if ds.get("contract"):
                        ds_export["contractId"] = ds["contract"]["id"]
                    if ds.get("tables"):
                        ds_export["tables"] = [
                            {"name": t["name"], "location": t.get("location")}
                            for t in ds["tables"]
                        ]
                    if ds.get("views"):
                        ds_export["views"] = [
                            {"name": v["name"], "location": v.get("location")}
                            for v in ds["views"]
                        ]
                    datasets_export.append(ds_export)
                odps["datasets"] = datasets_export
        except Exception as e:
            if strict:
                raise
            logger.warning(f"Failed to include dataset hierarchy in ODPS export: {e}")

        return odps

    def link_dataset(
        self,
        product_id: str,
        dataset_asset_id: str,
        current_user: str,
        db: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Link a Dataset asset to this product via hasDataset relationship."""
        from src.db_models.entity_relationships import EntityRelationshipDb

        session = db or self._db
        product = self.get_product(product_id)
        if not product:
            raise ValueError(f"Product {product_id} not found")

        ds_asset = asset_repo.get(session, dataset_asset_id)
        if not ds_asset:
            raise ValueError(f"Dataset asset {dataset_asset_id} not found")

        existing = entity_relationship_repo.find_existing(
            session,
            source_type="DataProduct",
            source_id=product_id,
            target_type="Dataset",
            target_id=dataset_asset_id,
            relationship_type="hasDataset",
        )
        if existing:
            raise ValueError("Dataset is already linked to this product")

        rel = EntityRelationshipDb(
            source_type="DataProduct",
            source_id=product_id,
            target_type="Dataset",
            target_id=dataset_asset_id,
            relationship_type="hasDataset",
            created_by=current_user,
        )
        session.add(rel)
        session.commit()
        session.refresh(rel)

        return {
            "relationship_id": str(rel.id),
            "dataset_id": dataset_asset_id,
            "dataset_name": ds_asset.name,
        }

    def unlink_dataset(
        self,
        product_id: str,
        dataset_asset_id: str,
        db: Optional[Session] = None,
    ) -> bool:
        """Remove a hasDataset relationship between a product and a dataset."""
        session = db or self._db
        existing = entity_relationship_repo.find_existing(
            session,
            source_type="DataProduct",
            source_id=product_id,
            target_type="Dataset",
            target_id=dataset_asset_id,
            relationship_type="hasDataset",
        )
        if not existing:
            return False
        session.delete(existing)
        session.commit()
        return True

    def get_team_members_for_import(
        self,
        product_id: str,
        team_id: str,
        current_user: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Get team members formatted for import into product ODPS team array.
        
        Business logic:
        - Validates product exists and user has access
        - Fetches team and validates it exists
        - Maps team members to ODPS-compatible format
        - Enriches with suggested roles from app_role_override
        
        Args:
            product_id: Data product ID
            team_id: Team ID to fetch members from
            current_user: Optional username for authorization
            
        Returns:
            List of dicts with member info: [{
                'member_identifier': str,
                'member_name': str,
                'member_type': str,
                'suggested_role': str
            }]
            
        Raises:
            ValueError: If product or team not found
        """
        # Validate product exists
        product = self.get_product(product_id)
        if not product:
            raise ValueError(f"Product {product_id} not found")
        
        # Fetch team with members
        team = team_repo.get_with_members(self._db, id=team_id)
        if not team:
            raise ValueError(f"Team {team_id} not found")
        
        # Map team members to ODPS-compatible format
        result = []
        for member in team.members:
            # Use app_role_override if set, otherwise suggest a default role
            suggested_role = member.app_role_override or "team_member"
            
            result.append({
                'member_identifier': member.member_identifier,
                'member_name': member.member_identifier,  # Will be same as identifier; UI can enhance
                'member_type': member.member_type,  # 'user' or 'group'
                'suggested_role': suggested_role,
            })
        
        logger.info(f"Retrieved {len(result)} team members from team {team_id} for product {product_id} import")
        return result

    def compare_products(self, old_product: Dict, new_product: Dict) -> Dict:
        """
        Compare two product versions and analyze changes.
        
        Args:
            old_product: Previous version (dict representation)
            new_product: New version (dict representation)
            
        Returns:
            Dict with change analysis results
        """
        from src.utils.product_change_analyzer import ProductChangeAnalyzer
        
        analyzer = ProductChangeAnalyzer()
        result = analyzer.analyze(old_product, new_product)
        
        return {
            'change_type': result.change_type.value,
            'version_bump': result.version_bump,
            'summary': result.summary,
            'breaking_changes': result.breaking_changes,
            'new_features': result.new_features,
            'fixes': result.fixes,
            'port_changes': [
                {
                    'change_type': pc.change_type,
                    'port_type': pc.port_type,
                    'port_name': pc.port_name,
                    'field_name': pc.field_name,
                    'old_value': pc.old_value,
                    'new_value': pc.new_value,
                    'severity': pc.severity.value
                }
                for pc in result.port_changes
            ],
            'team_changes': result.team_changes,
            'support_changes': result.support_changes
        }

    def analyze_update_impact(
        self,
        product_id: str,
        proposed_changes: Dict,
        db: Optional[Session] = None
    ) -> Dict:
        """
        Analyze the impact of proposed changes to a product.
        
        Classifies changes as metadata vs child entities and determines
        if versioning is required based on breaking changes.
        
        Args:
            product_id: ID of product being updated
            proposed_changes: Dict with proposed field changes
            db: Optional database session (uses self.db if not provided)
            
        Returns:
            Dict with analysis results:
            {
                'requires_versioning': bool,
                'change_analysis': {...},
                'recommended_action': 'clone' | 'update_in_place',
                'metadata_changes': List[str],
                'child_entity_changes': List[str]
            }
        """
        session = db or self.db
        
        # Fetch current product
        current_product_db = data_product_repo.get(session, id=product_id)
        if not current_product_db:
            raise ValueError(f"Product {product_id} not found")
        
        # Convert current DB model to dict for comparison
        current_product_dict = self._product_db_to_dict(current_product_db)
        
        # Run change analysis
        # Fields the caller left out are unchanged, not emptied.
        analysis = self.compare_products(
            current_product_dict, {**current_product_dict, **proposed_changes}
        )
        
        # Classify changes
        metadata_changes = []
        child_entity_changes = []
        
        # Metadata fields (top-level, non-nested)
        metadata_fields = ['name', 'version', 'status', 'domain', 'tenant']
        for field in metadata_fields:
            if field in proposed_changes and proposed_changes.get(field) != current_product_dict.get(field):
                metadata_changes.append(field)
        
        # Child entity changes (nested structures)
        child_entity_fields = ['inputPorts', 'outputPorts', 'managementPorts', 'team', 'support', 'description']
        for field in child_entity_fields:
            if field in proposed_changes and proposed_changes.get(field) != current_product_dict.get(field):
                child_entity_changes.append(field)
        
        # Determine if versioning is required
        has_breaking_changes = len(analysis['breaking_changes']) > 0
        requires_versioning = has_breaking_changes
        
        return {
            'requires_versioning': requires_versioning,
            'change_analysis': analysis,
            'recommended_action': 'clone' if has_breaking_changes else 'update_in_place',
            'metadata_changes': metadata_changes,
            'child_entity_changes': child_entity_changes
        }

    def _product_db_to_dict(self, product_db) -> Dict:
        """
        Convert product DB model to dict for comparison.
        
        Args:
            product_db: DataProductDb instance
            
        Returns:
            Dict representation of product
        """
        # Use the existing get_product logic which returns API model
        product_api = self.get_product(product_db.id)
        if product_api:
            # Field names, not aliases: ProductChangeAnalyzer reads inputPorts /
            # outputPorts / managementPorts / support, while the aliases are
            # input_ports / output_ports / ... / support_channels.
            return product_api.model_dump(by_alias=False)
        return {}

    # ==================== Subscription Methods ====================

    def subscribe(
        self,
        product_id: str,
        subscriber_email: str,
        reason: Optional[str] = None,
        on_behalf_of: Optional[OnBehalfOf] = None,
        db: Optional[Session] = None,
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> SubscriptionResponse:
        """
        Subscribe a user to a data product.

        Args:
            product_id: ID of the product to subscribe to
            subscriber_email: The identity stamped on a new subscription (the
                routes pass the username, the agreement wizard the email)
            reason: Optional reason for subscribing
            on_behalf_of: Optional principal that the subscription is for
                (). When set, ``type`` ∈ {user, group,
                service_principal} and ``value`` is validated against the
                workspace SCIM directory for non-user types. ``user`` accepts
                arbitrary strings to cover new hires not yet indexed.
            db: Optional database session
            subscriber_identities: The caller's other identities (the email);
                an existing subscription stamped with any of them, trimmed and
                case-insensitive, is the caller's (#2084)

        Returns:
            SubscriptionResponse with subscription details

        Raises:
            ValueError: If product not found, not in subscribable status, or
                ``on_behalf_of`` references an unknown group / SP.
        """
        db_session = db if db is not None else self._db
        if on_behalf_of:
            logger.info(
                "User %s subscribing to product %s on behalf of %s '%s'",
                subscriber_email, product_id, on_behalf_of.type, on_behalf_of.value,
            )
        else:
            logger.info(f"User {subscriber_email} subscribing to product {product_id}")

        try:
            # Validate product exists and is subscribable
            product = self.get_product(product_id)
            if not product:
                raise ValueError(f"Product {product_id} not found")

            # Check if product is in a subscribable status
            # Only an active-category stage is subscribable
            # Through the session: a cold or stale cache still knows custom groups
            if product.status and \
                    lifecycle_service.category_of_row(product, db or self._db) != 'active':
                # Try to get replacement product info if available (from #1042)
                replacement_id = None
                replacement_name = None
                if hasattr(product, 'replacement_product_id'):
                    replacement_id = product.replacement_product_id
                    # Try to get replacement product name
                    if replacement_id:
                        try:
                            replacement = self.get_product(replacement_id)
                            if replacement:
                                replacement_name = replacement.name
                        except Exception:
                            # If we can't get replacement, continue without it
                            pass
                raise ProductNotSubscribableError(
                    status=product.status,
                    product_name=product.name,
                    replacement_product_id=replacement_id,
                    replacement_product_name=replacement_name,
                )

            # Validate on_behalf_of principal exists in workspace SCIM (groups,
            # service principals). User type is intentionally not validated —
            # covers new hires not yet indexed (explicit ask).
            if on_behalf_of and on_behalf_of.type in ('group', 'service_principal'):
                self._validate_on_behalf_of_principal(on_behalf_of)

            # Check if already subscribed
            existing = subscription_repo.get_by_product_and_user(
                db_session,
                product_id=product_id,
                subscriber_email=subscriber_email,
                subscriber_identities=subscriber_identities,
            )

            if existing:
                logger.info(f"User {subscriber_email} already subscribed to product {product_id}")
                response = SubscriptionResponse(
                    subscribed=True,
                    subscription=Subscription.model_validate(existing)
                )
                # Fire on_subscribe trigger even for the duplicate path so all
                # subscribe call sites consistently surface the event (matches
                # the prior route-handler behavior that fired regardless of
                # new vs. duplicate). See _fire_on_subscribe_trigger.
                self._fire_on_subscribe_trigger(
                    db_session=db_session,
                    product=product,
                    product_id=product_id,
                    subscriber_email=subscriber_email,
                    reason=reason,
                    on_behalf_of=on_behalf_of,
                    subscription_id=getattr(existing, 'id', None),
                )
                return response

            # Create subscription
            subscription_db = subscription_repo.create(
                db_session,
                product_id=product_id,
                subscriber_email=subscriber_email,
                reason=reason,
                on_behalf_of_type=on_behalf_of.type if on_behalf_of else None,
                on_behalf_of_value=on_behalf_of.value if on_behalf_of else None,
            )

            # Log to change log for audit
            self._log_subscription_change(
                db_session,
                product_id=product_id,
                subscriber_email=subscriber_email,
                action="SUBSCRIBE",
                reason=reason
            )

            db_session.commit()

            logger.info(f"User {subscriber_email} subscribed to product {product_id}")
            response = SubscriptionResponse(
                subscribed=True,
                subscription=Subscription.model_validate(subscription_db)
            )
            # Fire on_subscribe trigger after successful persistence (Option A:
            # moved from the route handler so the wizard auto-subscribe path
            # — agreement_wizard_manager._complete_session → dp_manager.subscribe
            # — also fires it. Wrapped in try/except inside the helper so a
            # transient trigger error does not break the subscribe response.
            self._fire_on_subscribe_trigger(
                db_session=db_session,
                product=product,
                product_id=product_id,
                subscriber_email=subscriber_email,
                reason=reason,
                on_behalf_of=on_behalf_of,
                subscription_id=getattr(subscription_db, 'id', None),
            )
            return response

        except ValueError as e:
            logger.error(f"Validation error subscribing to product {product_id}: {e}")
            raise
        except SQLAlchemyError as e:
            logger.error(f"Database error subscribing to product {product_id}: {e}")
            db_session.rollback()
            raise

    # ------------------------------------------------------------------
    # on_subscribe trigger firing (Option A — moved from route handler)
    # ------------------------------------------------------------------
    def _fire_on_subscribe_trigger(
        self,
        *,
        db_session: Session,
        product: Any,
        product_id: str,
        subscriber_email: str,
        reason: Optional[str],
        on_behalf_of: Optional[OnBehalfOf],
        subscription_id: Optional[Any],
    ) -> None:
        """Fire the on_subscribe workflow trigger.

        Centralized here so every subscribe call site (route handler + wizard
        auto-subscribe via agreement_wizard_manager._complete_session +
        any future caller) consistently fires the trigger. Previously this
        lived in data_product_routes.subscribe_to_product, which meant the
        wizard path silently bypassed the trigger.

        Builds the entity_data payload that the executor flattens into
        StepContext (.on_behalf_of for ${context.on_behalf_of.value} in
        webhook bodies / grant_permissions principals; .consumer_principals
        for ${entity.consumer_principals}).

        Wrapped in try/except — a trigger fire failure must not break the
        subscribe response.
        """
        try:
            from src.common.workflow_triggers import (
                enrich_entity_data_with_data_product,
                fire_trigger_safe,
            )
            from src.db_models.data_products import DataProductDb as _DataProductDb
            from src.models.process_workflows import EntityType

            entity_data: Dict[str, Any] = {
                "product_id": product_id,
                "subscriber_email": subscriber_email,
                "reason": reason,
            }
            if on_behalf_of:
                obo_dict: Dict[str, Any] = {
                    "type": on_behalf_of.type,
                    "value": on_behalf_of.value,
                }
                # Resolved display string for human-friendly templates
                if on_behalf_of.type == 'user':
                    obo_dict["display"] = on_behalf_of.value
                elif on_behalf_of.type == 'group':
                    obo_dict["display"] = f"Group: {on_behalf_of.value}"
                else:  # service_principal
                    obo_dict["display"] = f"SP: {on_behalf_of.value}"
                entity_data["on_behalf_of"] = obo_dict

            # Surface consumer_principals so workflow webhook bodies can pipe
            # them via ${entity.consumer_principals}. Each principal is dumped
            # to a plain {type, value} dict so _render_template_value's JSON
            # serializer produces a clean array of objects in the rendered
            # webhook body.
            principals = getattr(product, 'consumer_principals', None) if product is not None else None
            if principals:
                entity_data["consumer_principals"] = [
                    p.model_dump() if hasattr(p, 'model_dump') else p
                    for p in principals
                ]

            # Catalog + output_ports enrichment for ${entity.catalogs} /
            # ${entity.output_ports}. Requires the DB model (has the
            # output_ports relationship); ``product`` here is the API model.
            dp_db = db_session.query(_DataProductDb).filter(
                _DataProductDb.id == product_id
            ).first()
            if dp_db is not None:
                enrich_entity_data_with_data_product(entity_data, dp_db)
                if "data_product_name" not in entity_data and dp_db.name:
                    entity_data["data_product_name"] = dp_db.name

            # Fire with entity_type=DATA_PRODUCT (NOT SUBSCRIPTION). Process
            # workflows register with entity_types=["data_product"] because
            # the docstring on TriggerRegistry.on_subscribe explicitly states
            # the type is "(dataset, data_product)" — i.e. the entity the
            # user is subscribing TO. The prior route-handler code used
            # EntityType.SUBSCRIPTION, which is why the cross-workflow E2E
            # never matched any workflow even on the route path. Using
            # DATA_PRODUCT makes the on_subscribe trigger actually wire up
            # to the registered workflows. The entity_id is the product id
            # so workflows can resolve ${entity.product_id} consistently.
            fire_trigger_safe(
                db_session, "on_subscribe",
                entity_type=EntityType.DATA_PRODUCT,
                entity_id=product_id,
                entity_name=product_id,
                entity_data=entity_data,
                user_email=subscriber_email,
            )
        except Exception as e:
            # Non-fatal — never break the subscribe response on trigger errors.
            logger.warning("on_subscribe trigger fire failed (non-fatal): %s", e)

    # ------------------------------------------------------------------
    # on_behalf_of validation
    # ------------------------------------------------------------------
    def _validate_on_behalf_of_principal(self, on_behalf_of: OnBehalfOf) -> None:
        """Look up the principal in the workspace SCIM directory.

        Raises ValueError (caller maps to HTTP 400) if not found. Underlying
        SDK calls go through ``CachingWorkspaceClient`` which already caches
        SCIM responses — no manager-side cache needed (per PR #315 review).
        """
        try:
            # Late import: workspace_client is heavyweight and may be mocked
            # in unit tests via dependency override.
            from src.common.workspace_client import get_workspace_client
            ws = get_workspace_client()
        except Exception as e:
            # Workspace client not available in dev / tests — skip validation
            # rather than reject. This mirrors how grant_permissions handles
            # missing SP credentials (see GrantPermissionsStepHandler).
            logger.warning(
                "on_behalf_of validation skipped (workspace client unavailable): %s", e,
            )
            return

        try:
            if on_behalf_of.type == 'group':
                # SCIM filter — exact displayName match
                results = list(ws.groups.list(filter=f'displayName eq "{on_behalf_of.value}"'))
            else:  # service_principal
                # Allow either applicationId or displayName
                results = list(ws.service_principals.list(
                    filter=f'displayName eq "{on_behalf_of.value}"'
                ))
                if not results:
                    results = list(ws.service_principals.list(
                        filter=f'applicationId eq "{on_behalf_of.value}"'
                    ))
            exists = bool(results)
        except Exception as e:
            logger.warning(
                "on_behalf_of SCIM lookup failed for %s '%s': %s — treating as not found",
                on_behalf_of.type, on_behalf_of.value, e,
            )
            exists = False

        if not exists:
            raise ValueError(
                f"{on_behalf_of.type} '{on_behalf_of.value}' not found in workspace directory"
            )

    def unsubscribe(
        self,
        product_id: str,
        subscriber_email: str,
        db: Optional[Session] = None,
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> SubscriptionResponse:
        """
        Unsubscribe a user from a data product.
        
        Args:
            product_id: ID of the product to unsubscribe from
            subscriber_email: The caller's identity (the routes pass the username)
            db: Optional database session
            subscriber_identities: The caller's other identities (the email);
                every subscription row stamped with any of them is removed
            
        Returns:
            SubscriptionResponse indicating unsubscribed
        """
        db_session = db if db is not None else self._db
        logger.info(f"User {subscriber_email} unsubscribing from product {product_id}")
        
        try:
            deleted = subscription_repo.delete_by_product_and_user(
                db_session,
                product_id=product_id,
                subscriber_email=subscriber_email,
                subscriber_identities=subscriber_identities,
            )
            
            if deleted:
                # Log to change log for audit
                # The stamps removed: the caller's username and/or email rows
                self._log_subscription_change(
                    db_session,
                    product_id=product_id,
                    subscriber_email=subscriber_email,
                    action="UNSUBSCRIBE",
                    removed_subscriptions=list(deleted) if isinstance(deleted, list) else None,
                )
                db_session.commit()
                logger.info(f"User {subscriber_email} unsubscribed from product {product_id}")
            else:
                logger.info(f"User {subscriber_email} was not subscribed to product {product_id}")

            # The on_unsubscribe workflows (fired whether a subscription was removed)
            from src.common.workflow_triggers import fire_trigger_safe
            from src.models.process_workflows import EntityType as WFEntityType
            fire_trigger_safe(
                db_session, "on_unsubscribe",
                entity_type=WFEntityType.SUBSCRIPTION,
                entity_id=product_id,
                entity_name=product_id,
                entity_data={"product_id": product_id, "subscriber_email": subscriber_email},
                user_email=subscriber_email,
            )
            return SubscriptionResponse(subscribed=False, subscription=None)
            
        except SQLAlchemyError as e:
            logger.error(f"Database error unsubscribing from product {product_id}: {e}")
            db_session.rollback()
            raise

    def get_subscription_status(
        self,
        product_id: str,
        subscriber_email: str,
        db: Optional[Session] = None,
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> SubscriptionResponse:
        """
        Check if a user is subscribed to a product.
        
        Args:
            product_id: ID of the product
            subscriber_email: The caller's identity (the routes pass the username)
            db: Optional database session
            subscriber_identities: The caller's other identities (the email)
            
        Returns:
            SubscriptionResponse with subscription status
        """
        db_session = db if db is not None else self._db
        
        subscription = subscription_repo.get_by_product_and_user(
            db_session,
            product_id=product_id,
            subscriber_email=subscriber_email,
            subscriber_identities=subscriber_identities,
        )
        
        if subscription:
            return SubscriptionResponse(
                subscribed=True,
                subscription=Subscription.model_validate(subscription)
            )
        return SubscriptionResponse(subscribed=False, subscription=None)

    def get_subscribers(
        self,
        product_id: str,
        skip: int = 0,
        limit: Optional[int] = None,
        db: Optional[Session] = None
    ) -> SubscribersListResponse:
        """
        Get all subscribers for a product.
        
        Args:
            product_id: ID of the product
            skip: Number of records to skip
            limit: Maximum number of records to return
            db: Optional database session
            
        Returns:
            SubscribersListResponse with subscriber information
        """
        db_session = db if db is not None else self._db
        logger.debug(f"Fetching subscribers for product {product_id}")
        
        subscriptions = subscription_repo.get_subscribers_for_product(
            db_session,
            product_id=product_id,
            skip=skip,
            limit=limit
        )
        
        count = subscription_repo.count_subscribers_for_product(
            db_session,
            product_id=product_id
        )
        
        subscribers = [
            SubscriberInfo(
                email=sub.subscriber_email,
                subscribed_at=sub.subscribed_at,
                reason=sub.subscription_reason
            )
            for sub in subscriptions
        ]
        
        return SubscribersListResponse(
            product_id=product_id,
            subscriber_count=count,
            subscribers=subscribers
        )

    def get_user_subscriptions(
        self,
        subscriber_email: str,
        skip: int = 0,
        limit: Optional[int] = None,
        db: Optional[Session] = None,
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> List[DataProductApi]:
        """
        Get all products a user is subscribed to.
        
        Args:
            subscriber_email: The caller's identity (the routes pass the username)
            skip: Number of records to skip
            limit: Maximum number of records to return
            db: Optional database session
            subscriber_identities: The caller's other identities (the email)
            
        Returns:
            List of DataProduct API models the user is subscribed to
        """
        db_session = db if db is not None else self._db
        logger.debug(f"Fetching subscriptions for user {subscriber_email}")
        
        # Get product IDs the user is subscribed to
        product_ids = subscription_repo.get_product_ids_for_user(
            db_session,
            subscriber_email=subscriber_email,
            subscriber_identities=subscriber_identities,
        )
        
        if not product_ids:
            return []
        
        # Fetch the actual products with pagination
        products = []
        for pid in product_ids[skip:skip + limit if limit is not None else None]:
            product = self.get_product(pid)
            if product:
                products.append(product)
        
        return products

    def get_subscriber_count(self, product_id: str, db: Optional[Session] = None) -> int:
        """Get the number of subscribers for a product."""
        db_session = db if db is not None else self._db
        return subscription_repo.count_subscribers_for_product(
            db_session,
            product_id=product_id
        )

    def notify_subscribers(
        self,
        product_id: str,
        title: str,
        description: str,
        notification_type: str = "INFO",
        link: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
        db: Optional[Session] = None,
        subscriber_emails: Optional[List[str]] = None,
    ) -> int:
        """
        Send a notification to all subscribers of a product.

        Args:
            product_id: ID of the product
            title: Notification title
            description: Notification description
            notification_type: Type of notification (INFO, WARNING, ACTION_REQUIRED)
            link: Optional link to include
            data: Optional additional data including i18n keys
            db: Optional database session
            subscriber_emails: Recipients read beforehand (the deletion notice
                reads them before the delete cascades the subscription rows);
                when omitted they are read from the subscriptions now

        Returns:
            Number of notifications sent
        """
        if not self._notifications_manager:
            logger.warning("NotificationsManager not available, cannot notify subscribers")
            return 0

        db_session = db if db is not None else self._db

        if subscriber_emails is None:
            subscriber_emails = subscription_repo.get_subscriber_emails_for_product(
                db_session,
                product_id=product_id
            )

        if not subscriber_emails:
            logger.debug(f"No subscribers to notify for product {product_id}")
            return 0

        from src.models.notifications import NotificationType, Notification

        # Map string to enum
        type_map = {
            "INFO": NotificationType.INFO,
            "WARNING": NotificationType.WARNING,
            "ACTION_REQUIRED": NotificationType.ACTION_REQUIRED,
            "SUCCESS": NotificationType.SUCCESS,
            "ERROR": NotificationType.ERROR
        }
        notif_type = type_map.get(notification_type.upper(), NotificationType.INFO)

        notifications_sent = 0
        for email in subscriber_emails:
            try:
                notification = Notification(
                    id=str(uuid.uuid4()),
                    created_at=utc_now(),
                    type=notif_type,
                    title=title,
                    description=description,
                    recipient=email,
                    link=link or f"/data-products/{product_id}",
                    can_delete=True,
                    data=data
                )
                self._notifications_manager.create_notification(
                    notification=notification,
                    db=db_session
                )
                notifications_sent += 1
            except Exception as e:
                logger.error(f"Failed to send notification to {email}: {e}")

        logger.info(f"Sent {notifications_sent} notifications for product {product_id}")
        return notifications_sent

    def _collect_deletion_notice(
        self,
        product_id: str,
        product_name: Optional[str],
        deleted_by: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Read what the deletion notice needs while the product still exists.

        The delete cascades the subscription rows and removes the product, so
        the recipients, the name and the replacement (from #1042) are read
        before it. Returns None when there is nobody to notify or the read
        fails (a failed read never blocks the delete).

        Args:
            product_id: ID of the product
            product_name: Name of the product
            deleted_by: Username or email of who deletes it
        """
        try:
            subscriber_emails = subscription_repo.get_subscriber_emails_for_product(
                self._db, product_id=product_id
            )
            if not subscriber_emails:
                return None

            # Get replacement info if available
            product = self.get_product(product_id) if product_id else None
            replacement_id = None
            replacement_name = None

            if product:
                if hasattr(product, 'replacement_product_id') and product.replacement_product_id:
                    replacement_id = product.replacement_product_id
                    try:
                        replacement = self.get_product(replacement_id)
                        if replacement:
                            replacement_name = replacement.name
                    except Exception:
                        pass

            return {
                'product_id': product_id,
                'product_name': product_name,
                'deleted_by': deleted_by,
                'subscriber_emails': subscriber_emails,
                'replacement_id': replacement_id,
                'replacement_name': replacement_name,
            }
        except Exception as e:
            # Log but don't raise - notification failure shouldn't block deletion
            logger.error("Failed to read subscribers of product %s before deletion: %s",
                         product_id, e)
            return None

    def _notify_subscribers_on_delete(
        self,
        product_id: str,
        product_name: Optional[str],
        subscriber_emails: List[str],
        deleted_by: Optional[str] = None,
        replacement_id: Optional[str] = None,
        replacement_name: Optional[str] = None,
    ) -> None:
        """
        Notify the subscribers of a deleted product.

        The notification includes who deleted it, when it happened, and the product
        name. If the product has a replacement (from #1042), that info is included.

        Called only AFTER the deletion is committed, so a failed delete notifies
        nobody; the recipients come from ``_collect_deletion_notice`` (read before
        the delete cascaded the subscription rows).

        Args:
            product_id: ID of the product
            product_name: Name of the product
            subscriber_emails: Recipients read before the delete
            deleted_by: Username or email of who deleted it
            replacement_id: Replacement product id, if any
            replacement_name: Replacement product name, if any
        """
        try:
            # Prepare i18n data
            deletion_time = datetime.utcnow().isoformat()
            i18n_params = {
                'productName': product_name or product_id,
                'deletedAt': deletion_time,
            }
            if deleted_by:
                i18n_params['deletedBy'] = deleted_by
            if replacement_id:
                i18n_params['replacementProductId'] = replacement_id
            if replacement_name:
                i18n_params['replacementProductName'] = replacement_name

            # Create i18n data
            i18n_data = notification_i18n_data(
                title_key='notifications:lifecycle.deletion.title',
                description_key='notifications:lifecycle.deletion.description',
                **i18n_params
            )

            # Send notification
            count = self.notify_subscribers(
                product_id=product_id,
                title=f"Product '{product_name or product_id}' has been deleted",
                description=(
                    f"The data product '{product_name or product_id}' has been deleted "
                    f"{'by ' + deleted_by if deleted_by else 'recently'}."
                ),
                notification_type='ACTION_REQUIRED',
                link="/data-products",
                data=i18n_data,
                subscriber_emails=subscriber_emails,
            )
            # The delete is already committed: commit the notices on their own.
            self._db.commit()
            logger.info("Notified %s subscribers about product %s deletion", count, product_id)
        except Exception as e:
            # Log but don't raise - notification failure shouldn't block deletion
            logger.error("Failed to notify subscribers of product %s deletion: %s",
                         product_id, e)
            try:
                self._db.rollback()
            except Exception:
                pass

    def _log_subscription_change(
        self,
        db: Session,
        product_id: str,
        subscriber_email: str,
        action: str,
        reason: Optional[str] = None,
        removed_subscriptions: Optional[List[str]] = None,
    ) -> None:
        """
        Log subscription changes to the change log for audit purposes.
        
        Args:
            db: Database session
            product_id: ID of the product
            subscriber_email: Email of the subscriber
            action: Action type (SUBSCRIBE or UNSUBSCRIBE)
            reason: Optional reason for the action
            removed_subscriptions: On unsubscribe, the stamps of the rows removed
        """
        try:
            from src.controller.change_log_manager import change_log_manager
            import json
            
            details = {
                "subscriber_email": subscriber_email,
                "action": action,
                "timestamp": datetime.utcnow().isoformat()
            }
            if reason:
                details["reason"] = reason
            if removed_subscriptions:
                details["removed_subscriptions"] = removed_subscriptions
            
            change_log_manager.log_change(
                db,
                entity_type="data_product",
                entity_id=product_id,
                action=action,
                username=subscriber_email,
                details_json=json.dumps(details)
            )
            logger.debug(f"Logged subscription change: {action} for product {product_id}")
        except Exception as e:
            # Don't fail the subscription operation if logging fails
            logger.error(f"Failed to log subscription change: {e}")

    def _notify_subscribers_of_status_change(
        self,
        product_id: str,
        product_name: str,
        old_status: str,
        new_status: str
    ) -> None:
        """
        Notify subscribers when a product's status changes to a notable state.

        Subscribers are notified for:
        - Deprecation (deprecated status)
        - Retirement (retired status)
        - Activation (active status from non-active)

        Notifications include i18n keys so each subscriber sees their language.
        Deprecation and retirement notifications include reason, sunset date, and
        replacement product info when available (from #1042).

        Args:
            product_id: ID of the product
            product_name: Name of the product
            old_status: Previous status
            new_status: New status
        """
        # Define which status changes warrant notifications (per #998 PRD)
        # Deprecation, retirement and activation notify subscribers; certification
        # isn't a status (#1125), so a status change never reaches it
        notification_configs = {
            'deprecated': {
                'title': f"Product '{product_name}' has been deprecated",
                'description': (
                    "The data product has been marked as deprecated. "
                    "Please plan to migrate to an alternative or contact the owner for information."
                ),
                'title_key': 'notifications:lifecycle.deprecation.title',
                'description_key': 'notifications:lifecycle.deprecation.description',
                'notification_type': 'WARNING'
            },
            'retired': {
                'title': f"Product '{product_name}' has been retired",
                'description': (
                    "The data product has been retired and is no longer available. "
                    "If you were using this product, please migrate to an alternative immediately."
                ),
                'title_key': 'notifications:lifecycle.retirement.title',
                'description_key': 'notifications:lifecycle.retirement.description',
                'notification_type': 'ACTION_REQUIRED'
            },
            'active': {
                'title': f"Product '{product_name}' is now active",
                'description': (
                    "The data product has been activated and is now available for use."
                ),
                'title_key': 'notifications:lifecycle.activation.title',
                'description_key': 'notifications:lifecycle.activation.description',
                'notification_type': 'INFO'
            },
            'certified': {
                'title': f"Product '{product_name}' has been certified",
                'description': (
                    "The data product has achieved certified status, "
                    "indicating it meets all quality and compliance requirements."
                ),
                'title_key': 'notifications:lifecycle.certification.title',
                'description_key': 'notifications:lifecycle.certification.description',
                'notification_type': 'SUCCESS'
            }
        }

        # Check if this status change warrants notification
        config = notification_configs.get(new_status)
        if not config:
            logger.debug(f"No notification needed for status change to {new_status}")
            return

        try:
            # Prepare i18n data with product name and any lifecycle fields
            i18n_params = {'productName': product_name}

            # Add deprecation fields if available (from #1042)
            product = self.get_product(product_id)
            if product:
                if hasattr(product, 'deprecation_reason') and product.deprecation_reason:
                    i18n_params['reason'] = product.deprecation_reason
                if hasattr(product, 'sunset_date') and product.sunset_date:
                    i18n_params['sunsetDate'] = str(product.sunset_date)
                if hasattr(product, 'replacement_product_id') and product.replacement_product_id:
                    i18n_params['replacementProductId'] = product.replacement_product_id
                    # Try to get replacement name
                    try:
                        replacement = self.get_product(product.replacement_product_id)
                        if replacement:
                            i18n_params['replacementProductName'] = replacement.name
                    except Exception:
                        pass

            # Create i18n data
            i18n_data = notification_i18n_data(
                title_key=config['title_key'],
                description_key=config['description_key'],
                **i18n_params
            )

            count = self.notify_subscribers(
                product_id=product_id,
                title=config['title'],
                description=config['description'],
                notification_type=config['notification_type'],
                link=f"/data-products/{product_id}",
                data=i18n_data
            )
            logger.info(
                f"Notified {count} subscribers about product {product_id} status change "
                f"({old_status} → {new_status})"
            )
        except Exception as e:
            # Don't fail the status transition if notification fails
            logger.error(f"Failed to notify subscribers of status change: {e}")
