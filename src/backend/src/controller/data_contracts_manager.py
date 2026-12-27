import json
import uuid
from uuid import uuid4
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any, Set, Tuple
import os
from pathlib import Path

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


def _canonical_uuid(value: str) -> Optional[str]:
    """Return the canonical lowercase hyphenated form of a UUID string, or None.

    ``uuid.UUID`` accepts upper/lower case, braced, URN and hyphenless spellings
    (all of which refer to the same logical UUID), but the import duplicate
    check compares strings. Canonicalizing before lookup and storage prevents a
    second identity for the same logical UUID (#853 review item 2).
    """
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError):
        return None


def _isoformat(value) -> Optional[str]:
    """ISO 8601 string for a date / datetime column, or None."""
    return value.isoformat() if value else None


def _upsert_custom_property(data: dict, prop: str, value) -> None:
    """Set a customProperties entry on an ODCS payload dict, tolerating the
    list-of-{property,value} form and the legacy {key: value} dict form."""
    cprops = data.get('customProperties')
    if cprops is None:
        cprops = data.get('custom_properties')
    if isinstance(cprops, dict):
        cprops[prop] = value
        data['customProperties'] = cprops
        return
    if not isinstance(cprops, list):
        cprops = []
    cprops = [c for c in cprops if not (isinstance(c, dict) and c.get('property') == prop)]
    cprops.append({"property": prop, "value": value})
    data['customProperties'] = cprops

import yaml
from sqlalchemy.orm import Session

from src.controller.entity_data_cleanup import remove_entity_data
from src.common.timestamps import utc_now
from src.common.ontology_type_names import canonical_type_name
from src.models.import_results import BatchImportResult, ImportItemResult, UnparseableImportFile
from src.models.tags import DEFAULT_NAMESPACE_NAME, TAG_NAMESPACE_SEPARATOR
from src.common.entity_kind import classify_import_entity, describe_import_entity
from src.common.api_errors import CodedValueError
from src.common.lifecycle_status import check_status_unchanged
from src.common.version_visibility import caller_identities, owns_draft

from src.controller.lifecycle_service import lifecycle_service
from src.models.data_contracts import (
    ColumnDefinition,
    DataContract,
    Dataset,
    DatasetSchema,
    DataType,
    Metadata,
    Quality,
    SecurityClassification,
    Security,
    DatasetLifecycle,
)

# ODCS version registry (supported versions + feature-capability gating)
from src.common import odcs_versions

# Import Search Interfaces
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
# Import the registry decorator
from src.common.search_registry import searchable_asset

from src.common.logging import get_logger
from src.common.database import get_session_factory
from src.common.api_errors import CodedValueError
from src.common.errors import ConflictError
from src.common.uc_tag_sync_trigger import request_uc_tag_sync_after_transition
from src.db_models.data_contracts import (
    DataContractDb,
    DataContractTagDb,
    DataContractRoleDb,
    DataContractServerDb,
    SchemaObjectDb,
    SchemaPropertyDb,
    DataQualityCheckDb,
    DataContractCustomPropertyDb,
    DataContractTeamDb,
    DataContractSupportDb,
    DataContractPricingDb,
    DataContractSlaPropertyDb,
    DataContractAuthoritativeDefinitionDb,
    DataContractServerPropertyDb,
    SchemaObjectAuthoritativeDefinitionDb,
    SchemaPropertyAuthoritativeDefinitionDb,
    SchemaObjectRelationshipDb,
    SchemaPropertyRelationshipDb,
)
from src.repositories.data_contracts_repository import data_contract_repo
from src.utils.contract_servers import (
    json_list, json_list_text, keep_unsent_server_fields,
    odcs_property_value as odcs_server_value, property_values as server_property_values,
)
from src.utils.contract_owners import (
    ONTOS_OWNERS_PROPERTY, OWNER_MEMBER_MARKER, OwnerRestorer, audit_restored,
    is_owner_member, owners_value, restore_owners, take_owners, unrestored_owners,
)
from src.utils.contract_owner_team import (
    ONTOS_OWNER_TEAM_PROPERTY, owner_team_value, pop_owner_team,
)
from src.utils.odcs_values import dumps, page_text, strict_loads, typed_text, typed_value
from src.utils.odcs_quality_operators import (
    implementation_page_text, implementation_text, odcs_implementation, odcs_quality_check,
    operator_columns, tags_text,
)
from src.utils.quality_rule_model import is_library, quality_rule_columns, suggestion_metric
from src.utils.schema_editor_fields import keep_unsent_fields
from src.utils.property_custom_properties import SCHEMA_PROPERTY_ORDER
from src.utils.property_custom_properties import (
    custom_properties_by_property,
    object_custom_property_rows,
    odcs_custom_properties,
    property_custom_property_rows,
    stable_ids_by_property,
)
from src.repositories.teams_repository import team_repo
from src.utils.odcs_type_options import (
    EDITOR_UNSENT_OPTIONS, nests_type_options, read_type_options, split_type_options,
    valid_type_options, without_option_properties,
)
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

from src.common.logging import get_logger
from src.common.delivery_mixin import DeliveryMixin
from src.common.api_errors import CodedValueError
from src.common.odcs_api_version import (
    check_api_version_change, checked_api_version, normalized_api_version,
)
# What an admin's own deploy decision went past, as the audit entry and the change log
# record it (``overridden``): the same value as for access requests
from src.controller.access_grants_manager import OVERRIDE_SELF_APPROVAL

logger = get_logger(__name__)

# ``created_by`` stamps that name no user (a contract created without a caller)
_SENTINEL_CREATORS = frozenset({"system"})

# Warning code for a deploy decision sent with execute_deployment (see
# handle_deploy_response)
DEPLOYMENT_NOT_AVAILABLE_CODE = 'deployment_not_available'


class DeployRequestAlreadyDecidedError(CodedValueError):
    """A decision on a deployment request that another decision already took."""

    code = 'deploy_request_already_decided'

    def __init__(self):
        super().__init__("This deployment request has already been decided.")


class DeployRequestOwnRequestError(CodedValueError):
    """A decision by the request's own requester, who may not waive separation of duties."""

    code = 'deploy_request_own_request'

    def __init__(self):
        super().__init__("You can't decide your own deployment request.")


class InvalidTagEntryError(CodedValueError):
    """A contract update whose ``tags`` has an entry that is neither a string nor an object."""

    code = 'invalid_tag_entry'

    def __init__(self, index: int):
        super().__init__(f"tags[{index}] must be a string or an object", index=index)


class InvalidVersionFormatError(CodedValueError):
    """A new contract version that isn't ``X.Y.Z`` (or ``X.Y.Z-draft`` for a personal draft)."""

    code = 'invalid_version_format'

    def __init__(self, version: str, message: str):
        super().__init__(message, version=version)


class ContractNotFoundError(CodedValueError):
    """A contract id that doesn't exist (a 404 on the routes)."""

    code = 'contract_not_found'

    def __init__(self, contract_id: str):
        super().__init__("Contract not found", contractId=contract_id)


class OdcsVersionUnsupportedError(CodedValueError):
    """An ODCS apiVersion Ontos doesn't read or write."""

    code = 'odcs_version_unsupported'

    def __init__(self, target_version: str, supported: List[str]):
        super().__init__(
            f"Unsupported ODCS apiVersion: {target_version}",
            targetVersion=target_version, supported=', '.join(supported),
        )


class OdcsUpgradeNotNewerError(CodedValueError):
    """An upgrade target that isn't newer than the contract's apiVersion."""

    code = 'odcs_upgrade_not_newer'

    def __init__(self, target_version: str, current_version: Optional[str], targets: List[str]):
        valid = ', '.join(targets)
        super().__init__(
            f"{target_version} is not an upgrade from {current_version} "
            f"(valid targets: {valid or 'none'})",
            targetVersion=target_version, currentVersion=current_version or '',
            validTargets=valid,
        )


class OdcsUpgradeVersionTakenError(CodedValueError):
    """An upgrade's explicit new version that its version family already has."""

    code = 'odcs_upgrade_version_taken'

    def __init__(self, version: str):
        super().__init__(f"Version {version} already exists for this contract", version=version)


class OdcsUpgradeInvalidError(CodedValueError):
    """An upgrade whose new draft has schema errors of the target version that
    the source's own document doesn't have: the upgrade would introduce them."""

    code = 'odcs_upgrade_invalid'

    def __init__(self, target_version: str, errors: List[str]):
        super().__init__(
            f"The contract upgraded to ODCS {target_version} has {len(errors)} schema "
            f"errors its current document doesn't have. First: {errors[0]}",
            targetVersion=target_version, count=len(errors), firstError=errors[0],
        )


#: The warning of an upgrade whose source document already had schema errors
#: that its new draft keeps (they don't refuse the upgrade).
ODCS_UPGRADE_PREEXISTING_ERRORS = 'odcs_upgrade_preexisting_errors'


def _preexisting_errors_warning(
        target_version: str, current_version: Optional[str], errors: List[str]) -> Dict[str, Any]:
    params = {
        'targetVersion': target_version, 'currentVersion': current_version or '',
        'count': len(errors), 'firstError': errors[0],
    }
    return {
        'code': ODCS_UPGRADE_PREEXISTING_ERRORS,
        'message': (
            f"The contract already had {len(errors)} schema errors, which the "
            f"ODCS {target_version} draft keeps. First: {errors[0]}"),
        'params': params,
    }


def _note_unexported_features(item, document: Dict[str, Any], api_version: Optional[str]) -> None:
    """Note on an imported contract's item the fields of a newer ODCS version
    its document holds: Ontos keeps them, the export of its apiVersion doesn't."""
    fields = odcs_versions.unexported_features({**document, 'apiVersion': api_version})
    if not fields:
        return
    params = {'apiVersion': api_version, 'fields': ', '.join(fields),
              'latestVersion': odcs_versions.LATEST_ODCS_VERSION}
    message = (
        f"Kept, but left out of its ODCS {api_version} export (fields of a newer version): "
        f"{params['fields']}. Upgrade the contract to {params['latestVersion']} to export them."
    )
    if item.code:
        item.notes = (item.notes or []) + [
            {'code': 'odcs_fields_not_exported', 'params': params, 'message': message}
        ]
        item.message = f"{item.message} {message}" if item.message else message
    else:
        item.message, item.code, item.params = message, 'odcs_fields_not_exported', params


def _is_draft_stage(db, group_id: Optional[str], key: Optional[str]) -> bool:
    """Whether ``key`` is a draft-category stage of the contract group ``group_id``."""
    from types import SimpleNamespace

    row = SimpleNamespace(status=key, lifecycle_stage_group_id=group_id)
    return lifecycle_service.category_of(db, 'data_contract', row) == 'draft'


class SlaValueCollectionError(CodedValueError):
    """An SLA ``value`` or ``valueExt`` that is a list or an object: ODCS allows a
    string, number, boolean or null there (``AnyNonCollectionType``)."""

    code = 'sla_value_collection'

    def __init__(self, sla_property: str, field: str):
        super().__init__(
            f"SLA property '{sla_property}': {field} must be a string, number, boolean "
            "or null, not a list or an object.",
            property=sla_property, field=field,
        )


def check_sla_values(sla_properties: Any) -> None:
    """Refuse SLA properties whose ``value`` or ``valueExt`` is a collection, before
    anything is stored (the export would write them typed and fail the schema)."""
    if not isinstance(sla_properties, list):
        return
    for item in sla_properties:
        if not isinstance(item, dict):
            continue
        for field in ('value', 'valueExt'):
            if isinstance(item.get(field), (list, dict)):
                raise SlaValueCollectionError(str(item.get('property') or ''), field)


def sla_value(text: Optional[str]) -> Any:
    """A stored SLA ``value`` / ``valueExt`` with its type. A list or object (rows
    written before collections were refused) stays its stored JSON text, as it was
    exported before, so the export stays valid and a page save isn't refused."""
    value = typed_value(text)
    return text if isinstance(value, (list, dict)) else value


def relationship_stable_id(rel_data: Dict[str, Any], from_document: bool) -> Optional[str]:
    """The ODCS id of an incoming relationship: its `id` in an ODCS document,
    `stableId` in an API payload (where `id` is the row id)."""
    return rel_data.get('id') if from_document else rel_data.get('stableId')


def _odcs_at_least(api_version: Optional[str], minimum: tuple) -> bool:
    """Whether the contract's ODCS version is ``minimum`` (major, minor) or later."""
    parts = (api_version or 'v3.1.0').lstrip('vV').split('.')
    try:
        return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0) >= minimum
    except ValueError:
        return False


def _writes_relationship_ids(api_version: Optional[str]) -> bool:
    """A relationship `id` is ODCS v3.2.0+ (v3.1.0 relationships don't allow it)."""
    return _odcs_at_least(api_version, (3, 2))


def _relationship_read(rel) -> Dict[str, Any]:
    """A stored schema-level relationship in its API (ODCS) form."""
    def _decode(raw):
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return raw
    # `id` is the row id; the ODCS id (v3.2.0) is `stableId`, as for columns
    out: Dict[str, Any] = {'id': rel.id, 'stableId': rel.stable_id,
                           'type': rel.relationship_type,
                           'from': _decode(rel.from_value), 'to': _decode(rel.to_value)}
    if rel.custom_properties_json:
        out['customProperties'] = _decode(rel.custom_properties_json)
    return out



def _json_list(raw) -> list:
    """A list stored as JSON text (older rows may hold the list itself)."""
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return [raw] if raw else []
    return value if isinstance(value, list) else [value]

# Inherit from SearchableAsset and DeliveryMixin
@searchable_asset
class DataContractsManager(DeliveryMixin, SearchableAsset):
    """Manager for Data Contracts.
    
    Inherits DeliveryMixin to support automatic delivery of changes
    to configured delivery modes (Direct, Indirect, Manual).
    """
    
    # DeliveryMixin configuration
    DELIVERY_ENTITY_TYPE = "DataContract"
    
    def __init__(self, data_dir: Path, tags_manager=None):
        self._contracts: Dict[str, DataContract] = {}
        self._data_dir = data_dir
        self._tags_manager = tags_manager

    def create_contract(self, name: str, contract_text: str, format: str, version: str,
                       owner: str, description: Optional[str] = None) -> DataContract:
        """Create a new contract"""
        # Validate format
        if not DataContract.validate_contract_text(contract_text, format):
            raise ValueError(f"Invalid {format} format")

        contract = DataContract(
            id=str(uuid.uuid4()),
            name=name,
            contract_text=contract_text,
            format=format.lower(),
            version=version,
            owner=owner,
            description=description
        )

        self._contracts[contract.id] = contract
        return contract

    def get_contract(self, contract_id: str) -> Optional[DataContract]:
        """Get a contract by ID"""
        return self._contracts.get(contract_id)

    def list_contracts(self) -> List[DataContract]:
        """List all contracts"""
        return list(self._contracts.values())

    def update_contract(self, contract_id: str, name: Optional[str] = None,
                       contract_text: Optional[str] = None, format: Optional[str] = None,
                       version: Optional[str] = None, owner: Optional[str] = None,
                       description: Optional[str] = None, status: Optional[str] = None) -> Optional[DataContract]:
        """Update an existing contract"""
        contract = self._contracts.get(contract_id)
        if not contract:
            return None

        if name is not None:
            contract.name = name
        if contract_text is not None:
            if format is not None:
                if not DataContract.validate_contract_text(contract_text, format):
                    raise ValueError(f"Invalid {format} format")
                contract.format = format.lower()
            contract.contract_text = contract_text
        if version is not None:
            contract.version = version
        if owner is not None:
            contract.owner = owner
        if description is not None:
            contract.description = description
        if status is not None:
            contract.status = status

        contract.updated_at = utc_now()
        return contract

    def delete_contract(self, contract_id: str) -> bool:
        """Delete a contract"""
        if contract_id in self._contracts:
            del self._contracts[contract_id]
            return True
        return False

    def save_to_yaml(self, file_path: str):
        """Save contracts to YAML file"""
        data = {
            'contracts': [
                {
                    'id': c.id,
                    'name': c.name,
                    'contract_text': c.contract_text,
                    'format': c.format,
                    'version': c.version,
                    'owner_team_id': c.owner_team_id,
                    'description': c.description,
                    'status': c.status,
                    'created_at': c.created_at.isoformat(),
                    'updated_at': c.updated_at.isoformat()
                }
                for c in self._contracts.values()
            ]
        }

        with open(file_path, 'w') as f:
            yaml.dump(data, f, sort_keys=False)

    def load_from_yaml(self, file_path: str):
        """Load contracts from YAML file"""
        with open(file_path) as f:
            data = yaml.safe_load(f)

        if not data or 'contracts' not in data:
            raise ValueError("Invalid YAML file format: missing 'contracts' key")

        self._contracts.clear()
        for c in data['contracts']:
            contract = DataContract(
                id=c['id'],
                name=c['name'],
                contract_text=c['contract_text'],
                format=c['format'],
                version=c['version'],
                owner=c['owner'],
                description=c.get('description'),
                status=c.get('status', 'draft'),
                created_at=datetime.fromisoformat(c['created_at']),
                updated_at=datetime.fromisoformat(c['updated_at'])
            )
            self._contracts[contract.id] = contract

    def validate_schema(self, schema: DatasetSchema) -> List[str]:
        errors = []
        column_names = set()

        for column in schema.columns:
            if column.name in column_names:
                errors.append(f"Duplicate column name: {column.name}")
            column_names.add(column.name)

            if schema.primary_key and column.name in schema.primary_key and column.nullable:
                errors.append(
                    f"Primary key column {column.name} cannot be nullable")

        if schema.primary_key:
            for pk_column in schema.primary_key:
                if pk_column not in column_names:
                    errors.append(
                        f"Primary key column {pk_column} not found in schema")

        if schema.partition_columns:
            for part_column in schema.partition_columns:
                if part_column not in column_names:
                    errors.append(
                        f"Partition column {part_column} not found in schema")

        return errors

    def validate_contract(self, contract: DataContract) -> List[str]:
        errors = []

        # Validate metadata
        if not contract.metadata.domain:
            errors.append("Domain is required in metadata")
        if not contract.metadata.owner:
            errors.append("Owner is required in metadata")

        # Validate datasets
        dataset_names = set()
        for dataset in contract.datasets:
            if dataset.name in dataset_names:
                errors.append(f"Duplicate dataset name: {dataset.name}")
            dataset_names.add(dataset.name)

            # Validate schema
            schema_errors = self.validate_schema(dataset.schema)
            errors.extend(
                [f"Dataset {dataset.name}: {error}" for error in schema_errors])

            # Validate security
            if dataset.security.classification == SecurityClassification.RESTRICTED:
                if not dataset.security.access_control:
                    errors.append(
                        f"Dataset {dataset.name}: Access control required for restricted data")

        # Validate contract dates
        if contract.effective_until and contract.effective_from:
            if contract.effective_until < contract.effective_from:
                errors.append(
                    "Effective until date must be after effective from date")

        return errors

    def validate_odcs_format(self, data: Dict) -> bool:
        """Validate if the data follows ODCS v3 format"""
        required_fields = ['name', 'version', 'datasets']
        if not all(field in data for field in required_fields):
            return False

        # Add more validation as needed
        return True

    def to_odcs_format(self, contract: DataContract) -> Dict:
        """Convert a data contract to ODCS v3 format"""

        def map_type_to_odcs(data_type: DataType) -> str:
            """Reverse mapping of data types to ODCS format"""
            mapping = {
                DataType.STRING: 'string',
                DataType.INTEGER: 'integer',
                DataType.DOUBLE: 'number',
                DataType.BOOLEAN: 'boolean',
                DataType.DATE: 'date',
                DataType.TIMESTAMP: 'timestamp'
            }
            return mapping.get(data_type, 'string')

        def map_classification_to_odcs(classification: SecurityClassification) -> str:
            """Reverse mapping of security classifications to ODCS format"""
            mapping = {
                SecurityClassification.PUBLIC: 'public',
                SecurityClassification.INTERNAL: 'internal',
                SecurityClassification.CONFIDENTIAL: 'confidential',
                SecurityClassification.RESTRICTED: 'restricted'
            }
            return mapping.get(classification, 'internal')

        # Convert datasets
        datasets = []
        for ds in contract.datasets:
            # Convert columns to ODCS schema
            columns = []
            for col in ds.schema.columns:
                columns.append({
                    'name': col.name,
                    'type': map_type_to_odcs(col.data_type),
                    'description': col.comment,
                    'nullable': col.nullable,
                    'unique': col.is_unique,
                    'tags': col.tags
                })

            datasets.append({
                'name': ds.name,
                'type': ds.type,
                'description': ds.description,
                'schema': {
                    'columns': columns,
                    'primaryKey': ds.schema.primary_key,
                    'version': ds.schema.version
                },
                'quality': {
                    'rules': ds.quality.rules,
                    'scores': ds.quality.scores,
                    'metrics': ds.quality.metrics
                },
                'security': {
                    'classification': map_classification_to_odcs(ds.security.classification),
                    'containsPII': ds.security.pii_data,
                    'complianceLabels': ds.security.compliance_labels
                }
            })

        # Build ODCS contract
        return {
            'name': contract.name,
            'version': contract.version,
            'status': getattr(contract.status, 'value', contract.status),
            'description': contract.metadata.business_description,
            'owner': contract.metadata.owner,
            'domain': contract.metadata.domain,
            'tags': contract.metadata.tags,
            'datasets': datasets,
            'validationRules': contract.validation_rules,
            'effectiveFrom': contract.effective_from.isoformat() + 'Z' if contract.effective_from else None,
            'effectiveUntil': contract.effective_until.isoformat() + 'Z' if contract.effective_until else None,
            'termsAndConditions': contract.terms_and_conditions,
            # omit created/updated from ODCS export roundtrip
        }

    # --- Implementation of SearchableAsset --- 

    def _build_search_index_item(self, contract_db_obj, db, preloaded_tags=None, preloaded_domains=None) -> Optional[SearchIndexItem]:
        """Build a SearchIndexItem from a contract DB object. Returns None if id or name missing.

        ``preloaded_domains`` (list of AssignedDomain) lets the bulk indexer batch the junction
        lookup once instead of querying per contract; when omitted it queries per contract."""
        contract_id = getattr(contract_db_obj, 'id', None)
        name = getattr(contract_db_obj, 'name', None)
        if not contract_id or not name:
            logger.warning(f"Skipping contract due to missing id or name: {contract_db_obj}")
            return None

        version = getattr(contract_db_obj, 'version', None)
        status = getattr(contract_db_obj, 'status', None)
        description_usage = getattr(contract_db_obj, 'description_usage', None)
        # Keep description as the raw usage text. version + status are already
        # surfaced as structured extra_data fields (and bubble up to the search
        # result row via _RESULT_FIELDS) — composing them into a "1.0.0 • active
        # • …" prefix wastes tokens for MCP agents and is harder to parse than
        # just reading the structured fields.
        description = str(description_usage) if description_usage else ""

        tag_names: List[str] = []
        legacy_names: List[str] = []

        # 1. Legacy ODCS tags (DataContractTagDb) -- still uses selectin, lightweight.
        # Added after the unified tags, skipping names those already cover (#1484:
        # an upload writes each file tag to both stores).
        try:
            if getattr(contract_db_obj, 'tags', None):
                for t in contract_db_obj.tags:
                    if getattr(t, 'name', None):
                        legacy_names.append(t.name)
        except Exception:
            pass

        # 2. Unified tag system -- use preloaded batch when available
        if preloaded_tags is not None:
            for tag in preloaded_tags:
                if hasattr(tag, 'fully_qualified_name') and tag.fully_qualified_name:
                    tag_names.append(tag.fully_qualified_name)
        else:
            try:
                from src.repositories.tags_repository import entity_tag_repo
                assigned_tags = entity_tag_repo.get_assigned_tags_for_entity(
                    db=db, entity_id=str(contract_id), entity_type="data_contract"
                )
                for tag in assigned_tags:
                    if hasattr(tag, 'fully_qualified_name') and tag.fully_qualified_name:
                        tag_names.append(tag.fully_qualified_name)
            except Exception as tag_err:
                logger.debug(f"Could not load unified tags for contract {contract_id}: {tag_err}")
        covered = set(tag_names) | {n.split(TAG_NAMESPACE_SEPARATOR, 1)[-1] for n in tag_names}
        tag_names.extend(n for n in legacy_names if n not in covered)

        # Owner/team: resolve the native owning team, then fall back to the ODCS-supplied team
        # (team-object name + member names) so a contract whose owner_team_id is unset is still
        # findable by the team that only exists in the imported YAML.
        owner = ""
        if getattr(contract_db_obj, 'owner_team_id', None):
            try:
                from uuid import UUID
                owner_team = team_repo.get(db, id=UUID(str(contract_db_obj.owner_team_id)))
                if owner_team:
                    owner = owner_team.name or ""
            except Exception as team_err:
                logger.debug("Could not resolve owner_team_id for contract %s: %s", contract_id, team_err)

        # Build the searchable team strings: team-object name + member DISPLAY NAMES.
        # Deliberately exclude `member.username` — ODCS usernames are often email
        # addresses and this index is readable by anyone with contracts:read; the
        # UI already shows the username on the detail page without needing search
        # to match on it (#921 review).
        tm_name: str = ""
        team_strings: List[str] = []
        try:
            tm = getattr(contract_db_obj, 'team_metadata', None)
            if tm is not None and getattr(tm, 'name', None):
                tm_name = tm.name
                team_strings.append(tm_name)
            for member in (getattr(contract_db_obj, 'team', None) or []):
                m_name = getattr(member, 'name', None)
                if m_name:
                    team_strings.append(m_name)
        except Exception as tm_err:
            logger.debug("Could not load team for contract %s search index: %s", contract_id, tm_err)
        # With no native owning team, fall back to the ODCS team-object name only.
        # NOT to team_strings[0] — if `team_metadata.name` is unset, that would be
        # the first member's name, which is not necessarily the owner (#921 review).
        if not owner and tm_name:
            owner = tm_name

        # Index every assigned domain NAME so domain-keyed search matches by any of the
        # contract's domains (primary or additional) — issue #520 story 14.
        assigned_domain_names: List[str] = []
        primary_domain = ""
        try:
            assigned = preloaded_domains if preloaded_domains is not None else entity_domain_repo.get_domains_for_entity(
                db, entity_type="data_contract", entity_id=str(contract_id)
            )
            assigned_domain_names = [d.domain_name for d in assigned if d.domain_name]
            primary_domain = next((d.domain_name for d in assigned if d.is_primary), "") or ""
            tag_names = tag_names + assigned_domain_names
        except Exception as dom_err:
            logger.debug("Could not load domains for contract %s search index: %s", contract_id, dom_err)

        # Fallback: index the original ODCS-supplied domain string(s) preserved as the
        # ontosOriginalDomain custom property, so a contract imported with an unmatched domain
        # (create_missing off → no native assignment) is still findable by that domain name.
        # De-duped against native names so a resolved domain is not indexed twice.
        try:
            original_domains = [
                d for d in original_domain_strings_from_props(getattr(contract_db_obj, 'custom_properties', None))
                if d and d not in assigned_domain_names
            ]
            if original_domains:
                tag_names = tag_names + original_domains
                if not primary_domain:
                    primary_domain = original_domains[0]
        except Exception as od_err:
            logger.debug("Could not load original domains for contract %s search index: %s", contract_id, od_err)

        # Index team strings as tags too, so team-keyed search matches even without a native team.
        tag_names = tag_names + team_strings

        extra_data = {
            "version": str(version) if version else "",
            "status": str(status) if status else "",
            "owner": owner,
            "domain": primary_domain,
            "team_members": ", ".join(team_strings),
        }

        # Dedupe tag_names while preserving insertion order — same rationale as
        # products: multiple sources (unified tags, assigned domains, …) can
        # contribute the same string, and the result's tags[:5] slice would
        # otherwise waste slots on duplicates.
        tag_names = list(dict.fromkeys(t for t in tag_names if t))

        return SearchIndexItem(
            id=f"contract::{contract_id}",
            type="data-contract",
            feature_id="data-contracts",
            title=name,
            description=description or "",
            link=f"/data-contracts/{contract_id}",
            tags=tag_names,
            extra_data=extra_data,
        )

    def _update_search_index(self, contract_db_obj, db) -> None:
        """Upsert a single contract into the search index."""
        item = self._build_search_index_item(contract_db_obj, db)
        if item:
            self._notify_index_upsert(item)

    def get_search_index_items(self) -> List[SearchIndexItem]:
        """Fetches data contracts from the database and maps them to SearchIndexItem format."""
        logger.info("Fetching data contracts for search indexing (DB-backed)...")
        items: List[SearchIndexItem] = []
        try:
            session_factory = get_session_factory()
            if not session_factory:
                logger.warning("Session factory not available; cannot index data contracts.")
                return []

            with session_factory() as db:
                contracts_db = data_contract_repo.get_multi(db=db, limit=10000)

                # Batch-load unified tags for all contracts at once (avoids N+1)
                contract_ids = [str(c.id) for c in contracts_db]
                batch_tags: dict = {}
                try:
                    from src.repositories.tags_repository import entity_tag_repo
                    batch_tags = entity_tag_repo.get_assigned_tags_for_entities(
                        db, entity_ids=contract_ids, entity_type="data_contract"
                    )
                except Exception as e:
                    logger.debug(f"Batch tag loading for search index failed: {e}")

                # Batch-load domains for all contracts at once (avoids N+1).
                batch_domains: dict = {}
                try:
                    batch_domains = entity_domain_repo.get_domains_for_entities(
                        db, entity_type="data_contract", entity_ids=contract_ids
                    )
                except Exception as e:
                    logger.debug(f"Batch domain loading for search index failed: {e}")

                for contract_db in contracts_db:
                    item = self._build_search_index_item(
                        contract_db, db,
                        preloaded_tags=batch_tags.get(str(contract_db.id), []),
                        preloaded_domains=batch_domains.get(str(contract_db.id), []),
                    )
                    if item:
                        items.append(item)

            logger.info(f"Prepared {len(items)} data contracts for search index.")
            return items
        except Exception as e:
            logger.error(f"Error fetching or mapping data contracts for search: {e}", exc_info=True)
            return []

    # --- ODCS Helpers ---
    def create_from_odcs_dict(self, db, odcs: Dict[str, Any], current_username: Optional[str]) -> DataContractDb:
        name = odcs.get('name') or 'contract'
        version = odcs.get('version') or '1.0.0'
        status = odcs.get('status') or 'draft'
        owner = odcs.get('owner') or (current_username or 'unknown')
        kind = odcs.get('kind') or 'DataContract'
        # The ODCS spelling ('3.0.2' -> 'v3.0.2'); refused outside the ODCS versions, as on
        # every create path
        api_version = checked_api_version(odcs.get('apiVersion') or 'v3.0.1')
        description = odcs.get('description') or {}

        # Try to resolve owner as team name
        owner_team_id = None
        if owner:
            owner_team_id = self._resolve_team_name_to_id(db, owner)

        db_obj = DataContractDb(
            name=name,
            version=version,
            status=status,
            owner_team_id=owner_team_id,
            kind=kind,
            api_version=api_version,
            description_usage=description.get('usage'),
            description_purpose=description.get('purpose'),
            description_limitations=description.get('limitations'),
            created_by=current_username,
            updated_by=current_username,
        )
        created = data_contract_repo.create(db=db, obj_in=db_obj)  # type: ignore[arg-type]

        # tags: the ODCS tag rows (read by the ODCS export) and the tag
        # assignments the contract page shows (#1484)
        tags = odcs.get('tags') or []
        if isinstance(tags, list):
            for t in tags:
                if isinstance(t, str):
                    db.add(DataContractTagDb(contract_id=created.id, name=t))
            self._assign_tags_on_create(
                db, created.id, [t for t in tags if isinstance(t, str)], current_username,
            )
        # roles
        for r in odcs.get('roles', []) or []:
            if isinstance(r, dict) and r.get('role'):
                db.add(DataContractRoleDb(
                    contract_id=created.id,
                    role=r.get('role'),
                    description=r.get('description'),
                    access=r.get('access'),
                    first_level_approvers=r.get('firstLevelApprovers'),
                    second_level_approvers=r.get('secondLevelApprovers'),
                ))
        # servers (minimal)
        for s in odcs.get('servers', []) or []:
            if isinstance(s, dict) and s.get('type'):
                db.add(DataContractServerDb(
                    contract_id=created.id,
                    server=s.get('server'),
                    type=s.get('type'),
                    description=s.get('description'),
                    environment=s.get('environment'),
                ))
        return created

    def _resolve_product_via_relationships(self, db_session, contract_id: str) -> Optional[str]:
        """Resolve the Data Product linked to this contract via entity relationships.

        Path: DataContract <--governedBy-- Dataset <--hasDataset-- DataProduct
        """
        try:
            from src.db_models.entity_relationships import EntityRelationshipDb
            from src.db_models.data_products import DataProductDb

            # Find Datasets that are governedBy this contract
            governed_datasets = (
                db_session.query(EntityRelationshipDb)
                .filter(
                    EntityRelationshipDb.relationship_type == "governedBy",
                    EntityRelationshipDb.target_type == "DataContract",
                    EntityRelationshipDb.target_id == contract_id,
                )
                .all()
            )
            if not governed_datasets:
                return None

            dataset_ids = [r.source_id for r in governed_datasets]

            # Find DataProducts that hasDataset any of these datasets
            product_rel = (
                db_session.query(EntityRelationshipDb)
                .filter(
                    EntityRelationshipDb.relationship_type == "hasDataset",
                    EntityRelationshipDb.source_type == "DataProduct",
                    EntityRelationshipDb.target_id.in_(dataset_ids),
                )
                .first()
            )
            if not product_rel:
                return None

            product = db_session.query(DataProductDb).filter(DataProductDb.id == product_rel.source_id).first()
            return product.name if product else None
        except Exception as e:
            logger.warning(f"Failed to resolve product via entity relationships for contract {contract_id}: {e}")
            return None

    def get_contract_entity_relationships(self, db_session, contract_id: str) -> Dict[str, Any]:
        """Return entity relationships involving this contract (as source or target)."""
        try:
            from src.db_models.entity_relationships import EntityRelationshipDb

            outgoing = (
                db_session.query(EntityRelationshipDb)
                .filter(
                    EntityRelationshipDb.source_type == "DataContract",
                    EntityRelationshipDb.source_id == contract_id,
                )
                .all()
            )
            incoming = (
                db_session.query(EntityRelationshipDb)
                .filter(
                    EntityRelationshipDb.target_type == "DataContract",
                    EntityRelationshipDb.target_id == contract_id,
                )
                .all()
            )

            def _rel_to_dict(r):
                return {
                    "id": str(r.id),
                    "source_type": r.source_type,
                    "source_id": r.source_id,
                    "target_type": r.target_type,
                    "target_id": r.target_id,
                    "relationship_type": r.relationship_type,
                    "properties": r.properties,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }

            return {
                "outgoing": [_rel_to_dict(r) for r in outgoing],
                "incoming": [_rel_to_dict(r) for r in incoming],
                "total": len(outgoing) + len(incoming),
            }
        except Exception as e:
            logger.warning(f"Failed to get entity relationships for contract {contract_id}: {e}")
            return {"outgoing": [], "incoming": [], "total": 0}

    def auto_link_schema_to_assets(
        self,
        db_session: Session,
        contract_id: str,
        current_user: str,
    ) -> Dict[str, Any]:
        """Auto-create entity relationships between a contract's schema objects
        and matching Table/View assets.

        Matches by: SchemaObjectDb.physical_name ↔ AssetDb.location or AssetDb.name
        Also creates a governedBy relationship from any Dataset that owns
        the matched table/view back to this contract.

        Returns summary of created relationships.
        """
        from src.db_models.entity_relationships import EntityRelationshipDb
        from src.db_models.assets import AssetDb, AssetTypeDb
        from src.models.assets import PHYSICAL_TABLE_ASSET_TYPES

        contract = data_contract_repo.get_with_all(db_session, id=contract_id)
        if not contract:
            raise ValueError(f"Contract {contract_id} not found")

        if not contract.schema_objects:
            return {"matched": 0, "created": [], "skipped": []}

        # Table, View and Metric View assets, by type id
        type_names = {
            t.id: t.name
            for t in db_session.query(AssetTypeDb)
            .filter(AssetTypeDb.name.in_(PHYSICAL_TABLE_ASSET_TYPES))
            .all()
        }
        asset_type_ids = list(type_names)
        if not asset_type_ids:
            return {"matched": 0, "created": [], "skipped": ["No Table/View asset types found"]}

        created = []
        skipped = []

        for schema_obj in contract.schema_objects:
            match_name = schema_obj.physical_name or schema_obj.name
            if not match_name:
                skipped.append(f"Schema object {schema_obj.id} has no name")
                continue

            asset = (
                db_session.query(AssetDb)
                .filter(
                    AssetDb.asset_type_id.in_(asset_type_ids),
                    (AssetDb.location.ilike(f"%{match_name}%")) | (AssetDb.name == match_name),
                )
                .first()
            )

            if not asset:
                skipped.append(f"No matching asset found for '{match_name}'")
                continue

            rel_type = "implementsContract"
            existing = (
                db_session.query(EntityRelationshipDb)
                .filter(
                    EntityRelationshipDb.source_type.in_([canonical_type_name(t) for t in PHYSICAL_TABLE_ASSET_TYPES]),
                    EntityRelationshipDb.source_id == str(asset.id),
                    EntityRelationshipDb.target_type == "DataContract",
                    EntityRelationshipDb.target_id == contract_id,
                    EntityRelationshipDb.relationship_type == rel_type,
                )
                .first()
            )
            if existing:
                skipped.append(f"Relationship already exists for '{match_name}'")
                continue

            asset_type_name = type_names.get(asset.asset_type_id, "Table")

            rel = EntityRelationshipDb(
                source_type=asset_type_name,
                source_id=str(asset.id),
                target_type="DataContract",
                target_id=contract_id,
                relationship_type=rel_type,
                properties={"schema_object_id": schema_obj.id, "schema_object_name": schema_obj.name},
                created_by=current_user,
            )
            db_session.add(rel)
            created.append({
                "asset_id": str(asset.id),
                "asset_name": asset.name,
                "asset_type": asset_type_name,
                "schema_object": schema_obj.name,
                "relationship_type": rel_type,
            })

            # Also check if this asset has a parent Dataset; if so, create governedBy
            parent_ds_rel = (
                db_session.query(EntityRelationshipDb)
                .filter(
                    EntityRelationshipDb.relationship_type.in_(["hasTable", "hasView"]),
                    EntityRelationshipDb.target_id == str(asset.id),
                )
                .first()
            )
            if parent_ds_rel:
                ds_gov_existing = (
                    db_session.query(EntityRelationshipDb)
                    .filter(
                        EntityRelationshipDb.source_type == "Dataset",
                        EntityRelationshipDb.source_id == parent_ds_rel.source_id,
                        EntityRelationshipDb.target_type == "DataContract",
                        EntityRelationshipDb.target_id == contract_id,
                        EntityRelationshipDb.relationship_type == "governedBy",
                    )
                    .first()
                )
                if not ds_gov_existing:
                    gov_rel = EntityRelationshipDb(
                        source_type="Dataset",
                        source_id=parent_ds_rel.source_id,
                        target_type="DataContract",
                        target_id=contract_id,
                        relationship_type="governedBy",
                        created_by=current_user,
                    )
                    db_session.add(gov_rel)
                    created.append({
                        "asset_id": parent_ds_rel.source_id,
                        "asset_type": "Dataset",
                        "relationship_type": "governedBy",
                        "target": contract_id,
                    })

        if created:
            db_session.commit()

        return {
            "matched": len(created),
            "created": created,
            "skipped": skipped,
        }

    # Role mapping from Business Role names to ODCS/ODPS team role strings
    BUSINESS_ROLE_TO_TEAM_ROLE = {
        "data owner": "owner",
        "technical owner": "technical steward",
        "business sponsor": "business steward",
    }

    def _without_restored_owners(self, members: list, owners) -> list:
        """The team members, without those the export added for the business
        owners being restored: marked by ``_merge_business_owners_into_team``
        and matching a restored owner. An unmarked member (a real one, or an
        ODCS v3.0.x export, which has no marker) is kept."""
        added = {
            (owner['email'].lower(),
             self.BUSINESS_ROLE_TO_TEAM_ROLE.get(role.name.lower(), role.name.lower()))
            for owner, role in owners
        }
        return [
            m for m in members
            if not (is_owner_member(m) and (str(m.get('username') or '').lower(),
                                            str(m.get('role') or '').lower()) in added)
        ]

    def _merge_business_owners_into_team(
        self, members_list: list, db_session, object_type: str, object_id: str,
        mark: bool = False,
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
            role_name = owner.role.name if owner.role else 'owner'
            team_role = self.BUSINESS_ROLE_TO_TEAM_ROLE.get(role_name.lower(), role_name.lower())
            username = owner.user_email
            key = (username.lower(), team_role.lower())

            if key not in existing_keys:
                member_dict = {'role': team_role, 'username': username}
                if owner.user_name:
                    member_dict['name'] = owner.user_name
                if mark:  # so an import can leave it out when it restores the owner
                    member_dict['customProperties'] = [
                        {'property': OWNER_MEMBER_MARKER, 'value': True}]
                members_list.append(member_dict)
                existing_keys.add(key)

        return members_list

    @staticmethod
    def _build_context_dict(context_obj) -> Optional[Dict[str, Any]]:
        """Serialize an ODCS v3.2.0 context ORM row to an ODCS dict, or None."""
        if not context_obj:
            return None

        def _json_load(value):
            if not value:
                return None
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return None

        result: Dict[str, Any] = {}
        if getattr(context_obj, 'instructions', None):
            result['instructions'] = context_obj.instructions

        verified = []
        for vs in (getattr(context_obj, 'verified_statements', None) or []):
            item: Dict[str, Any] = {'question': vs.question}
            if getattr(vs, 'stable_id', None):
                item['id'] = vs.stable_id
            if vs.answer is not None:
                item['answer'] = vs.answer
            tags = _json_load(vs.tags_json)
            if tags:
                item['tags'] = tags
            ad = _json_load(vs.authoritative_definitions_json)
            if ad:
                item['authoritativeDefinitions'] = ad
            cp = _json_load(vs.custom_properties_json)
            if cp:
                item['customProperties'] = cp
            verified.append(item)
        if verified:
            result['verifiedStatements'] = verified

        constraints = []
        for c in (getattr(context_obj, 'constraints', None) or []):
            item = {'constraint': c.constraint}
            if getattr(c, 'stable_id', None):
                item['id'] = c.stable_id
            tags = _json_load(c.tags_json)
            if tags:
                item['tags'] = tags
            ad = _json_load(c.authoritative_definitions_json)
            if ad:
                item['authoritativeDefinitions'] = ad
            cp = _json_load(c.custom_properties_json)
            if cp:
                item['customProperties'] = cp
            constraints.append(item)
        if constraints:
            result['constraints'] = constraints

        return result or None

    def build_odcs_from_db(
        self, db_obj: DataContractDb, db_session=None, for_export: bool = False, *,
        all_relationship_ids: bool = False, rule_origins: bool = False,
    ) -> Dict[str, Any]:
        """The contract as an ODCS document. ``for_export`` leaves out the stored
        options ODCS v3.1 doesn't define (``timezone`` on a date, ``customFormat``);
        the update path reads the stored values with it off, so a save keeps them.
        ``all_relationship_ids``: write a relationship's ``id`` whatever the ODCS
        version (for an editor save, which completes its payload from this document).
        ``rule_origins``: write each quality check as stored (its metric, legacy rule
        name, arguments and Ontos ``origin``, whatever the version; for an editor
        save, so recreated checks keep them).

        Version-aware: only fields valid for the contract's apiVersion are written, so a
        v3.0.x/v3.1.0 contract round-trips without v3.2.0-only constructs (context,
        vector/map, semanticType)."""
        odcs: Dict[str, Any] = {
            'id': db_obj.id,
            'kind': db_obj.kind or 'DataContract',
            # The ODCS spelling: a row stored before the spelling fix may hold '3.0.2'
            'apiVersion': normalized_api_version(db_obj.api_version) or 'v3.1.0',
            'name': db_obj.name,
            'version': db_obj.version,
            # The Stage Category's standard value; the exact stage and group
            # travel as ontosLifecycleStage / ontosLifecycleStageGroup
            'status': lifecycle_service.export_status(
                db_session, 'data_contract', db_obj
            )[0],
        }
        # The version checks below read the exported value, not the stored one
        api_version = odcs['apiVersion']
        
        # Apply multi-domain fields via the export adapter: primary name in `domain`,
        # additional domains under customProperties.additionalDomains, plus app round-trip
        # keys (domainIds / primaryDomainId). Best-effort; skip if resolution fails.
        try:
            if db_session is not None:
                domain_export_adapter.apply_odcs(odcs, db_session, "data_contract", db_obj.id)
        except Exception:
            logger.warning("Failed to apply domain fields for contract %s", getattr(db_obj, 'id', '?'))

        # Add optional top-level fields
        if db_obj.tenant:
            odcs['tenant'] = db_obj.tenant
        
        # Auto-populate dataProduct from linked output ports or entity relationships
        if db_session is not None:
            try:
                from src.db_models.data_products import DataProductDb, OutputPortDb
                linked_product = (
                    db_session.query(DataProductDb)
                    .join(OutputPortDb, OutputPortDb.product_id == DataProductDb.id)
                    .filter(OutputPortDb.contract_id == db_obj.id)
                    .first()
                )
                if linked_product:
                    odcs['dataProduct'] = linked_product.name
                else:
                    # Try entity relationships: Contract <--governedBy-- Dataset <--hasDataset-- Product
                    product_name = self._resolve_product_via_relationships(db_session, db_obj.id)
                    if product_name:
                        odcs['dataProduct'] = product_name
                    elif db_obj.data_product:
                        odcs['dataProduct'] = db_obj.data_product
            except Exception as e:
                logger.warning(f"Failed to auto-populate dataProduct: {e}")
                if db_obj.data_product:
                    odcs['dataProduct'] = db_obj.data_product

        # ODCS additional top-level fields
        if getattr(db_obj, 'sla_default_element', None):
            odcs['slaDefaultElement'] = db_obj.sla_default_element
        if getattr(db_obj, 'contract_created_ts', None):
            created_ts = db_obj.contract_created_ts
            # In UTC, as ODCS files usually write it, not the DB session's zone
            # (a value without a zone is UTC: the import stores it that way)
            if created_ts.tzinfo is None:
                created_ts = created_ts.replace(tzinfo=timezone.utc)
            created_ts = created_ts.astimezone(timezone.utc)
            odcs['contractCreatedTs'] = created_ts.isoformat().replace('+00:00', 'Z')
            
        # Build description object
        description: Dict[str, Any] = {}
        if db_obj.description_usage:
            description['usage'] = db_obj.description_usage
        if db_obj.description_purpose:
            description['purpose'] = db_obj.description_purpose
        if db_obj.description_limitations:
            description['limitations'] = db_obj.description_limitations

        # Add authoritativeDefinitions under description (ODCS structure)
        if hasattr(db_obj, 'authoritative_defs') and db_obj.authoritative_defs:
            auth_defs = []
            for auth_def in db_obj.authoritative_defs:
                ad_item: Dict[str, Any] = {
                    'url': auth_def.url,
                    'type': auth_def.type
                }
                if getattr(auth_def, 'stable_id', None):
                    ad_item['id'] = auth_def.stable_id
                auth_defs.append(ad_item)
            description['authoritativeDefinitions'] = auth_defs

        if description:
            odcs['description'] = description
            
        # Build schema array from relationships
        if hasattr(db_obj, 'schema_objects') and db_obj.schema_objects:
            relationship_ids = all_relationship_ids or _writes_relationship_ids(db_obj.api_version)
            schema = []
            for schema_obj in db_obj.schema_objects:
                schema_dict = {
                    'name': schema_obj.name,
                    'properties': []
                }
                if getattr(schema_obj, 'stable_id', None):
                    schema_dict['id'] = schema_obj.stable_id
                # ODCS v3.1.0 allows only `object` here; other writers store e.g. `table`
                if schema_obj.logical_type == 'object':
                    schema_dict['logicalType'] = schema_obj.logical_type
                if schema_obj.physical_name:
                    schema_dict['physicalName'] = schema_obj.physical_name
                if schema_obj.data_granularity_description:
                    schema_dict['dataGranularityDescription'] = schema_obj.data_granularity_description

                # ODCS additional schema object fields
                if getattr(schema_obj, 'business_name', None):
                    schema_dict['businessName'] = schema_obj.business_name
                if getattr(schema_obj, 'physical_type', None):
                    schema_dict['physicalType'] = schema_obj.physical_type
                if getattr(schema_obj, 'description', None):
                    schema_dict['description'] = schema_obj.description
                if getattr(schema_obj, 'tags', None):
                    # Stored as a JSON list (see _create_schema_objects)
                    schema_dict['tags'] = _json_list(schema_obj.tags)
                    
                # Add properties with full ODCS field support
                if hasattr(schema_obj, 'properties') and schema_obj.properties:
                    for prop in schema_obj.properties:
                        prop_dict = {
                            'name': prop.name,
                        }
                        if getattr(prop, 'stable_id', None):
                            prop_dict['id'] = prop.stable_id
                        if prop.logical_type:
                            prop_dict['logicalType'] = prop.logical_type
                        if prop.physical_type:
                            prop_dict['physicalType'] = prop.physical_type
                        if prop.required is not None:
                            prop_dict['required'] = prop.required
                        # Only emit 'unique' when True; omit when False to avoid implying explicit uniqueness
                        if prop.unique is True:
                            prop_dict['unique'] = True
                        if prop.partitioned is not None:
                            prop_dict['partitioned'] = prop.partitioned
                        # Always include primaryKey and primaryKeyPosition for ODCS compliance
                        if prop.primary_key_position is not None and prop.primary_key_position >= 0:
                            prop_dict['primaryKey'] = True
                            prop_dict['primaryKeyPosition'] = prop.primary_key_position
                        else:
                            prop_dict['primaryKey'] = False
                            prop_dict['primaryKeyPosition'] = -1
                        # Always include partitionKeyPosition for ODCS compliance
                        if prop.partition_key_position is not None and prop.partition_key_position >= 0:
                            prop_dict['partitionKeyPosition'] = prop.partition_key_position
                        else:
                            prop_dict['partitionKeyPosition'] = -1
                        if prop.classification:
                            prop_dict['classification'] = prop.classification
                        if prop.encrypted_name:
                            prop_dict['encryptedName'] = prop.encrypted_name
                        if prop.transform_logic:
                            prop_dict['transformLogic'] = prop.transform_logic
                        if prop.transform_source_objects:
                            try:
                                prop_dict['transformSourceObjects'] = json.loads(prop.transform_source_objects)
                            except (json.JSONDecodeError, TypeError):
                                prop_dict['transformSourceObjects'] = prop.transform_source_objects
                        if prop.description:
                            prop_dict['description'] = prop.description
                        if prop.examples:
                            try:
                                prop_dict['examples'] = json.loads(prop.examples)
                            except (json.JSONDecodeError, TypeError):
                                prop_dict['examples'] = prop.examples
                        if prop.critical_data_element is not None:
                            prop_dict['criticalDataElement'] = prop.critical_data_element
                        # ODCS v3.2.0 semanticType (column|measure|dimension), version-gated
                        if getattr(prop, 'semantic_type', None) and odcs_versions.supports(
                                'semantic_type', api_version):
                            prop_dict['semanticType'] = prop.semantic_type
                        # vector (RFC-0042) / map (RFC-0030) are v3.2.0 logicalTypes: an older
                        # version gets the nearest older type, so the document still validates
                        # (the vector/map options then travel as ontos.* custom properties)
                        export_logical_type = prop.logical_type
                        if export_logical_type in ('vector', 'map') and not odcs_versions.supports(
                                export_logical_type, api_version):
                            export_logical_type = (
                                'string' if export_logical_type == 'vector' else 'object')
                            prop_dict['logicalType'] = export_logical_type
                        # An array of vectors or maps: its items get the older type too
                        export_items_type = prop.items_logical_type
                        if export_items_type in ('vector', 'map') and not odcs_versions.supports(
                                export_items_type, api_version):
                            export_items_type = (
                                'string' if export_items_type == 'vector' else 'object')
                        degraded = export_logical_type != prop.logical_type
                        option_props: List[Dict[str, Any]] = []
                        logical_type_options = None
                        if prop.logical_type_options_json:
                            try:
                                logical_type_options = json.loads(prop.logical_type_options_json)
                                if for_export:
                                    if prop.logical_type == 'date':
                                        # ODCS v3.1 has no timezone on a date
                                        logical_type_options.pop('timezone', None)
                                    # customFormat is not an ODCS key
                                    logical_type_options.pop('customFormat', None)
                            except (json.JSONDecodeError, TypeError):
                                logical_type_options = None
                        if not isinstance(logical_type_options, dict):
                            logical_type_options = {}
                        if nests_type_options(api_version):
                            # ODCS v3.x: logicalTypeOptions, items.logicalType and
                            # ontos.* custom properties (utils/odcs_type_options)
                            if export_items_type:
                                logical_type_options['itemType'] = export_items_type
                            if export_logical_type == 'map' and isinstance(
                                    logical_type_options.get('map'), dict):
                                # A map's key/value definition is the property's `map` (RFC-0030)
                                prop_dict['map'] = logical_type_options.pop('map')
                            nested, item_type, option_props = split_type_options(
                                export_logical_type, logical_type_options, api_version)
                            if nested:
                                prop_dict['logicalTypeOptions'] = nested
                            if item_type:
                                prop_dict['items'] = {'logicalType': item_type}
                        else:  # older contracts: the options on the property, as before
                            # (not a vector's or map's: no such keys before v3.2.0)
                            if not degraded:
                                prop_dict.update(logical_type_options)
                            if export_items_type:
                                prop_dict['itemType'] = export_items_type

                        # Add missing ODCS property-level fields

                        if prop.physical_name:
                            prop_dict['physicalName'] = prop.physical_name

                        if getattr(prop, 'business_name', None):
                            prop_dict['businessName'] = prop.business_name
                        if getattr(prop, 'encrypted_name', None):
                            prop_dict['encryptedName'] = prop.encrypted_name
                        if getattr(prop, 'transform_logic', None):
                            prop_dict['transformLogic'] = prop.transform_logic
                        # transformSourceObjects is set above, parsed from its JSON text
                        if getattr(prop, 'transform_description', None):
                            prop_dict['transformDescription'] = prop.transform_description

                        # Stored as a JSON list (see _create_schema_objects)
                        if prop.tags:
                            prop_dict['tags'] = _json_list(prop.tags)

                        # Property-level authoritative definitions (if relationship exists)
                        if hasattr(prop, 'authoritative_definitions') and prop.authoritative_definitions:
                            auth_defs = []
                            for auth_def in prop.authoritative_definitions:
                                ad_item: Dict[str, Any] = {
                                    'url': auth_def.url,
                                    'type': auth_def.type
                                }
                                if getattr(auth_def, 'stable_id', None):
                                    ad_item['id'] = auth_def.stable_id
                                auth_defs.append(ad_item)
                            prop_dict['authoritativeDefinitions'] = auth_defs

                        # Property-level custom properties
                        if prop.custom_properties:
                            prop_dict['customProperties'] = odcs_custom_properties(prop.custom_properties)
                        if option_props:
                            prop_dict['customProperties'] = [
                                *(prop_dict.get('customProperties') or []), *option_props]

                        # Property-level quality rules - filter from schema object's quality checks
                        # Quality checks are stored at schema level with property_id linking to specific columns
                        if hasattr(schema_obj, 'quality_checks') and schema_obj.quality_checks:
                            property_quality_checks = [
                                check for check in schema_obj.quality_checks 
                                if check.property_id == prop.id
                            ]
                            if property_quality_checks:
                                quality = []
                                for check in property_quality_checks:
                                    quality_dict = odcs_quality_check(check, api_version, stored=rule_origins)
                                    quality.append(quality_dict)
                                prop_dict['quality'] = quality

                        # Property-level relationships (ODCS v3.1.0)
                        if hasattr(prop, 'relationships') and prop.relationships:
                            prop_rels = []
                            for rel in prop.relationships:
                                rel_dict = {'type': rel.relationship_type}
                                if rel.stable_id and relationship_ids:
                                    rel_dict['id'] = rel.stable_id
                                try:
                                    rel_dict['to'] = json.loads(rel.to_value)
                                except (json.JSONDecodeError, TypeError):
                                    rel_dict['to'] = rel.to_value
                                if rel.custom_properties_json:
                                    try:
                                        rel_dict['customProperties'] = json.loads(rel.custom_properties_json)
                                    except (json.JSONDecodeError, TypeError):
                                        pass
                                prop_rels.append(rel_dict)
                            prop_dict['relationships'] = prop_rels

                        schema_dict['properties'].append(prop_dict)

                # Add schema-level quality rules (ODCS compliant structure)
                if hasattr(schema_obj, 'quality_checks') and schema_obj.quality_checks:
                    quality = []
                    for check in schema_obj.quality_checks:
                        # Skip property-level checks when exporting object-level quality
                        # Property-level checks have property_id set and are exported with their properties
                        if check.property_id is not None:
                            continue
                        quality_dict = odcs_quality_check(check, api_version, stored=rule_origins)
                        quality.append(quality_dict)
                    schema_dict['quality'] = quality

                # Add schema-level authoritative definitions
                if hasattr(schema_obj, 'authoritative_definitions') and schema_obj.authoritative_definitions:
                    auth_defs = []
                    for auth_def in schema_obj.authoritative_definitions:
                        ad_item: Dict[str, Any] = {
                            'url': auth_def.url,
                            'type': auth_def.type
                        }
                        if getattr(auth_def, 'stable_id', None):
                            ad_item['id'] = auth_def.stable_id
                        auth_defs.append(ad_item)
                    schema_dict['authoritativeDefinitions'] = auth_defs

                # Add schema-level custom properties
                if hasattr(schema_obj, 'custom_properties') and schema_obj.custom_properties:
                    custom_props = []
                    for custom_prop in schema_obj.custom_properties:
                        prop_value = custom_prop.value
                        try:
                            prop_value = json.loads(custom_prop.value)
                        except (json.JSONDecodeError, TypeError):
                            pass
                        cp_item: Dict[str, Any] = {
                            'property': custom_prop.property,
                            'value': prop_value
                        }
                        if getattr(custom_prop, 'stable_id', None):
                            cp_item['id'] = custom_prop.stable_id
                        custom_props.append(cp_item)
                    schema_dict['customProperties'] = custom_props

                # Schema-level relationships (ODCS v3.1.0)
                if hasattr(schema_obj, 'relationships') and schema_obj.relationships:
                    rels = []
                    for rel in schema_obj.relationships:
                        rel_dict = {'type': rel.relationship_type}
                        if rel.stable_id and relationship_ids:
                            rel_dict['id'] = rel.stable_id
                        try:
                            rel_dict['from'] = json.loads(rel.from_value)
                        except (json.JSONDecodeError, TypeError):
                            rel_dict['from'] = rel.from_value
                        try:
                            rel_dict['to'] = json.loads(rel.to_value)
                        except (json.JSONDecodeError, TypeError):
                            rel_dict['to'] = rel.to_value
                        if rel.custom_properties_json:
                            try:
                                rel_dict['customProperties'] = json.loads(rel.custom_properties_json)
                            except (json.JSONDecodeError, TypeError):
                                pass
                        rels.append(rel_dict)
                    schema_dict['relationships'] = rels

                # ODCS v3.2.0 schema-object-level context (version-gated)
                if odcs_versions.supports('context', api_version):
                    ctx_dict = self._build_context_dict(getattr(schema_obj, 'context', None))
                    if ctx_dict:
                        schema_dict['context'] = ctx_dict

                schema.append(schema_dict)
            odcs['schema'] = schema

        # ODCS v3.2.0 contract-level context (version-gated)
        if odcs_versions.supports('context', api_version):
            contract_ctx = self._build_context_dict(getattr(db_obj, 'context', None))
            if contract_ctx:
                odcs['context'] = contract_ctx
            
        # Build team (version-aware: Team object for v3.1.0+, plain array for v3.0.x)
        # Merge active Business Owners into the exported team array for YAML fidelity
        members_list = []
        if hasattr(db_obj, 'team') and db_obj.team:
            for member in db_obj.team:
                member_dict = {
                    'role': member.role,
                    'username': member.username,
                }
                if getattr(member, 'stable_id', None):
                    member_dict['id'] = member.stable_id
                if getattr(member, 'name', None):
                    member_dict['name'] = member.name
                if member.date_in:
                    member_dict['dateIn'] = member.date_in
                if member.date_out:
                    member_dict['dateOut'] = member.date_out
                if getattr(member, 'replaced_by_username', None):
                    member_dict['replacedByUsername'] = member.replaced_by_username
                if getattr(member, 'description', None):
                    member_dict['description'] = member.description
                members_list.append(member_dict)

        if db_session:
            # Marked (v3.1.0+ team members have customProperties) so an import
            # that restores the owners from ontosOwners leaves them out
            members_list = self._merge_business_owners_into_team(
                members_list, db_session, 'data_contract', str(db_obj.id),
                mark=_odcs_at_least(db_obj.api_version, (3, 1)),
            )

        if members_list:
            tm = getattr(db_obj, 'team_metadata', None)
            if api_version >= 'v3.1.0' and tm:
                team_obj: Dict[str, Any] = {}
                if tm.stable_id:
                    team_obj['id'] = tm.stable_id
                if tm.name:
                    team_obj['name'] = tm.name
                if tm.description:
                    team_obj['description'] = tm.description
                team_obj['members'] = members_list
                if tm.tags_json:
                    try:
                        team_obj['tags'] = json.loads(tm.tags_json)
                    except (json.JSONDecodeError, TypeError):
                        pass
                if tm.custom_properties_json:
                    try:
                        team_obj['customProperties'] = json.loads(tm.custom_properties_json)
                    except (json.JSONDecodeError, TypeError):
                        pass
                if tm.authoritative_definitions_json:
                    try:
                        team_obj['authoritativeDefinitions'] = json.loads(tm.authoritative_definitions_json)
                    except (json.JSONDecodeError, TypeError):
                        pass
                odcs['team'] = team_obj
            else:
                odcs['team'] = members_list
            
        # Legacy: Top-level quality rules are deprecated in favor of schema-nested quality rules
        # ODCS specifies quality rules should be nested under schema objects (implemented above)
        # Keeping this section commented for backwards compatibility reference:
        # if hasattr(db_obj, 'quality_checks') and db_obj.quality_checks:
        #     legacy_quality_rules = [check for check in db_obj.quality_checks if getattr(check, 'level', None) == 'contract']
        #     if legacy_quality_rules:
        #         # Only export legacy contract-level rules at top level for backwards compatibility
        #         pass
            
        # Build support channels (ODCS format as list)
        if hasattr(db_obj, 'support') and db_obj.support:
            support = []
            for channel in db_obj.support:
                support_item = {
                    'channel': channel.channel,
                    'url': channel.url
                }
                if getattr(channel, 'stable_id', None):
                    support_item['id'] = channel.stable_id
                if channel.description:
                    support_item['description'] = channel.description
                if channel.tool:
                    support_item['tool'] = channel.tool
                if channel.scope:
                    support_item['scope'] = channel.scope
                if channel.invitation_url:
                    support_item['invitationUrl'] = channel.invitation_url
                support.append(support_item)
            odcs['support'] = support
            
        # Build SLA properties (ODCS format as list)
        if hasattr(db_obj, 'sla_properties') and db_obj.sla_properties:
            sla_properties = []
            for prop in db_obj.sla_properties:
                sla_item = {
                    'property': prop.property,
                }
                if getattr(prop, 'stable_id', None):
                    sla_item['id'] = prop.stable_id
                # With their JSON type (see _create_sla_properties)
                if prop.value not in (None, ''):
                    sla_item['value'] = sla_value(prop.value)
                if prop.value_ext not in (None, ''):
                    sla_item['valueExt'] = sla_value(prop.value_ext)

                if prop.unit:
                    sla_item['unit'] = prop.unit
                if prop.element:
                    sla_item['element'] = prop.element
                if prop.driver:
                    sla_item['driver'] = prop.driver

                sla_properties.append(sla_item)
            odcs['slaProperties'] = sla_properties

        # Build pricing information
        if hasattr(db_obj, 'pricing') and db_obj.pricing:
            price = {}
            if db_obj.pricing.stable_id:
                price['id'] = db_obj.pricing.stable_id
            if db_obj.pricing.price_amount:
                try:
                    # Try to convert to numeric if possible
                    if '.' in db_obj.pricing.price_amount:
                        price['priceAmount'] = float(db_obj.pricing.price_amount)
                    else:
                        price['priceAmount'] = int(db_obj.pricing.price_amount)
                except (ValueError, TypeError):
                    price['priceAmount'] = db_obj.pricing.price_amount
            if db_obj.pricing.price_currency:
                price['priceCurrency'] = db_obj.pricing.price_currency
            if db_obj.pricing.price_unit:
                price['priceUnit'] = db_obj.pricing.price_unit
            if price:
                odcs['price'] = price

        # Build custom properties (emit as list-of-objects to mirror ODCS input form)
        if hasattr(db_obj, 'custom_properties') and db_obj.custom_properties:
            custom_props_list = []
            for prop in db_obj.custom_properties:
                cp_item: Dict[str, Any] = {
                    'property': prop.property,
                    'value': typed_value(prop.value),
                }
                if getattr(prop, 'stable_id', None):
                    cp_item['id'] = prop.stable_id
                custom_props_list.append(cp_item)
            # Preserve the additionalDomains entry apply_odcs injected above; a plain
            # overwrite here drops additional domains on export/round-trip.
            odcs['customProperties'] = domain_export_adapter.merge_custom_properties(
                custom_props_list, odcs.get('customProperties')
            )

        # ontosEntityId (#853): re-derive the current Ontos primary key so a re-import can
        # detect/rebind. ontosOriginalId (provenance) rides along in the rebuilt properties.
        _upsert_custom_property(odcs, ONTOS_ENTITY_ID_PROPERTY, db_obj.id)
        # The owner team, which ODCS has no field for (read back by create_from_upload)
        owner_team = owner_team_value(db_session, db_obj.owner_team_id)
        if owner_team:
            _upsert_custom_property(odcs, ONTOS_OWNER_TEAM_PROPERTY, owner_team)
        # The business owners, also merged into the team above (read back on import)
        owners = owners_value(db_session, 'data_contract', str(db_obj.id))
        if owners:
            # Entries an import couldn't restore (kept as stored) go out too
            _upsert_custom_property(odcs, ONTOS_OWNERS_PROPERTY, owners + unrestored_owners(
                odcs.get('customProperties'), owners))
        for prop, value in lifecycle_custom_properties(db_obj, 'data_contract').items():
            _upsert_custom_property(odcs, prop, value)
        for prop, value in lifecycle_service.export_status(
            db_session, 'data_contract', db_obj
        )[1].items():
            _upsert_custom_property(odcs, prop, value)

        # No native domain linked: the imported root `domain` goes back out as `domain`
        if db_session is not None:
            domain_export_adapter.surface_original_domain(odcs, db_session)

        # Build authoritative definitions
        if hasattr(db_obj, 'authoritative_defs') and db_obj.authoritative_defs:
            auth_defs = []
            for auth_def in db_obj.authoritative_defs:
                ad_item: Dict[str, Any] = {
                    'url': auth_def.url,
                    'type': auth_def.type
                }
                if getattr(auth_def, 'stable_id', None):
                    ad_item['id'] = auth_def.stable_id
                auth_defs.append(ad_item)
            odcs['authoritativeDefinitions'] = auth_defs

        # Tags: the tag assignments the contract page shows (#1484), a name in the
        # default namespace written without it, plus the ODCS tag rows that couldn't
        # be assigned (a name the tag pattern rejects, or a namespace that doesn't
        # exist). The other ODCS rows aren't used: imports, the ODCS tag routes and
        # migration t1 mirror them onto the assignments, and a tag removed on the page
        # keeps its row. Without a session only the ODCS rows can be read.
        legacy_tag_names = [t.name.strip() for t in (getattr(db_obj, 'tags', None) or []) if t.name and t.name.strip()]
        if db_session is not None:
            exported_tags = self._odcs_tag_names(db_session, db_obj.id)
            for name in legacy_tag_names:
                if name not in exported_tags and not self._is_assignable_tag_name(db_session, name):
                    exported_tags.append(name)
            if exported_tags:
                odcs['tags'] = exported_tags
        elif legacy_tag_names:
            odcs['tags'] = legacy_tag_names
            
        if hasattr(db_obj, 'roles') and db_obj.roles:
            roles = []
            for r in db_obj.roles:
                role_dict: Dict[str, Any] = {
                    'role': r.role,
                }
                if getattr(r, 'stable_id', None):
                    role_dict['id'] = r.stable_id
                if r.description:
                    role_dict['description'] = r.description
                if r.access:
                    role_dict['access'] = r.access
                if r.first_level_approvers:
                    role_dict['firstLevelApprovers'] = r.first_level_approvers
                if r.second_level_approvers:
                    role_dict['secondLevelApprovers'] = r.second_level_approvers

                # Role custom properties, as the ODCS list
                if r.custom_properties:
                    role_dict['customProperties'] = [
                        {'property': prop.property, 'value': typed_value(prop.value),
                         **({'id': prop.stable_id} if prop.stable_id else {})}
                        for prop in r.custom_properties
                    ]

                roles.append(role_dict)
            odcs['roles'] = roles

        # Build servers array with full ODCS structure
        if hasattr(db_obj, 'servers') and db_obj.servers:
            servers = []
            for server in db_obj.servers:
                server_dict: Dict[str, Any] = {
                    'server': server.server,
                    'type': server.type,
                }
                if getattr(server, 'stable_id', None):
                    server_dict['id'] = server.stable_id

                # Add optional server fields
                if server.description:
                    server_dict['description'] = server.description
                if server.environment:
                    server_dict['environment'] = server.environment

                # The fields of the server's type (host, port, format, ...)
                for prop in server.properties or []:
                    server_dict[prop.key] = odcs_server_value(prop.key, prop.value)
                roles = json_list(server.roles_json)
                if roles:
                    server_dict['roles'] = roles
                server_custom_props = json_list(server.custom_properties_json)
                if server_custom_props:
                    server_dict['customProperties'] = server_custom_props

                servers.append(server_dict)
            odcs['servers'] = servers

        # Inject semantic assignments from EntitySemanticLinks
        from contextlib import nullcontext
        from src.controller.semantic_links_manager import SemanticLinksManager
        from src.common.database import get_db_session
        from src.utils.semantic_helpers import get_semantic_assignment_type

        SEMANTIC_ASSIGNMENT_TYPE = get_semantic_assignment_type()

        # Reuse the caller's session when one was passed, rather than opening a
        # second session via get_db_session(). The read-only semantic lookups don't
        # need their own session, and get_db_session() commits on exit — under the
        # test harness's shared single SQLite connection that commit lands on the
        # outer per-test transaction, defeating its rollback and leaking rows across
        # tests; in production it was simply a redundant session + commit per export.
        try:
            session_cm = nullcontext(db_session) if db_session is not None else get_db_session()
            with session_cm as db:
                semantic_manager = SemanticLinksManager(db)

                # Inject contract-level semantic assignments
                contract_links = semantic_manager.list_for_entity(entity_id=db_obj.id, entity_type='data_contract')
                if contract_links:
                    if 'authoritativeDefinitions' not in odcs:
                        odcs['authoritativeDefinitions'] = []
                    for link in contract_links:
                        auth_def = {
                            'url': link.iri,
                            'type': SEMANTIC_ASSIGNMENT_TYPE
                        }
                        odcs['authoritativeDefinitions'].append(auth_def)

                # Inject schema and property-level semantic assignments
                if 'schema' in odcs:
                    for schema_dict in odcs['schema']:
                        schema_name = schema_dict['name']

                        # Schema-level semantic assignments
                        schema_entity_id = f"{db_obj.id}#{schema_name}"
                        schema_links = semantic_manager.list_for_entity(entity_id=schema_entity_id, entity_type='data_contract_schema')
                        if schema_links:
                            if 'authoritativeDefinitions' not in schema_dict:
                                schema_dict['authoritativeDefinitions'] = []
                            for link in schema_links:
                                auth_def = {
                                    'url': link.iri,
                                    'type': SEMANTIC_ASSIGNMENT_TYPE
                                }
                                schema_dict['authoritativeDefinitions'].append(auth_def)

                        # Property-level semantic assignments
                        if 'properties' in schema_dict:
                            for prop_dict in schema_dict['properties']:
                                prop_name = prop_dict['name']
                                prop_entity_id = f"{db_obj.id}#{schema_name}#{prop_name}"
                                prop_links = semantic_manager.list_for_entity(entity_id=prop_entity_id, entity_type='data_contract_property')
                                if prop_links:
                                    if 'authoritativeDefinitions' not in prop_dict:
                                        prop_dict['authoritativeDefinitions'] = []
                                    for link in prop_links:
                                        auth_def = {
                                            'url': link.iri,
                                            'type': SEMANTIC_ASSIGNMENT_TYPE
                                        }
                                        prop_dict['authoritativeDefinitions'].append(auth_def)
        except Exception as e:
            # Log error but don't fail export
            logger.warning(f"Failed to inject semantic assignments during ODCS export: {e}")

        return odcs

    # --- App startup data loader ---
    def _resolve_team_name_to_id(self, db, team_name: str) -> Optional[str]:
        """Helper method to resolve team name to team UUID."""
        if not team_name:
            return None

        try:
            from src.repositories.teams_repository import team_repo
            team = team_repo.get_by_name(db, name=team_name)
            if team:
                logger.info(f"Successfully resolved team '{team_name}' to ID: {team.id}")
                return str(team.id)
            else:
                logger.warning(f"Team '{team_name}' not found")
                return None
        except Exception as e:
            logger.warning(f"Failed to resolve team '{team_name}': {e}")
            return None

    # --- Helper Methods for Contract CRUD ---
    
    def _resolve_domain(self, db, domain_id: Optional[str] = None, domain_name: Optional[str] = None) -> Optional[str]:
        """
        Resolve domain ID from either domain_id or domain_name.
        
        Args:
            db: Database session
            domain_id: UUID of the domain
            domain_name: Name of the domain
            
        Returns:
            Domain UUID or None
            
        Raises:
            ValueError: If domain_id provided but domain not found
        """
        if not domain_id and not domain_name:
            return None
            
        try:
            from src.repositories.data_domain_repository import data_domain_repo
            
            if domain_id and domain_id.strip():
                # Validate that the domain exists
                domain_obj = data_domain_repo.get(db, id=domain_id)
                if not domain_obj:
                    raise ValueError(f"Domain with ID {domain_id} not found")
                return domain_id
            elif domain_name:
                domain_obj = data_domain_repo.get_by_name(db, name=domain_name)
                if domain_obj:
                    return domain_obj.id
                # No match → leave unassigned (#851). The previous silent auto-create is
                # gone; auto-create is now an explicit, opt-in import toggle handled in the
                # reconciliation path (domain_export_adapter.parse_odcs(create_missing=...)).
                logger.info("Domain name '%s' not found; leaving unassigned.", domain_name)
                return None
        except ValueError:
            raise
        except Exception as e:
            logger.warning(f"Domain resolution failed: {e}")
            return None

    def _primary_within_stored_domains(
        self, db, contract_id: str, data_dict: dict,
    ) -> tuple[List[str], Optional[str]]:
        """(stored domain ids, new primary) for an update that sends only primaryDomainId.

        Raises ValueError when that domain is not one of the contract's domains.
        """
        from src.common import contract_domain_fields as dom

        field, requested = dom.sent_domain_field(data_dict, dom.PRIMARY_DOMAIN_KEYS)
        primary = self._resolve_domain(db, domain_id=dom.domain_identifier(field, requested))
        stored = [
            d.domain_id for d in entity_domain_repo.get_domains_for_entity(
                db, entity_type="data_contract", entity_id=contract_id,
            )
        ]
        if primary not in stored:
            raise dom.PrimaryDomainNotAssignedError(primary)
        return stored, primary

    def _resolve_domain_assignment(self, db, data_dict: dict) -> tuple[List[str], Optional[str]]:
        """Resolve a contract payload's domain assignment to (domain_ids, primary_domain_id).

        A field counts as sent when its key is present with a non-null value, so ``[]``
        and ``""`` are values, not absence. Precedence:

        1. ``domainIds`` / ``domain_ids`` (a list) with an optional ``primaryDomainId``.
           When ``domainIds`` is sent, the legacy ``domainId`` / ``domain`` are ignored:
           ``domainIds: []`` clears the assignment.
        2. ``primaryDomainId`` alone (without ``domainIds``) wins over the legacy
           ``domainId`` / ``domain`` as the single domain.
        3. Legacy single ``domainId`` (ID) or ``domain`` (name) → single primary.

        A blank identifier (``""``, in any of those fields, the ``domain`` name included)
        is refused with ``invalid_domain_identifier``. A ``primaryDomainId`` that is not one
        of the ``domainIds`` (``[]`` included) is refused with ``primary_domain_not_in_domains``,
        as when it is sent alone. Each ID is validated via ``_resolve_domain``: an unknown
        id is refused. A legacy ``domain`` name that matches no domain is not: the contract
        is left without that domain, silently (by design since #851).
        """
        from src.common import contract_domain_fields as dom

        sent_ids = dom.sent_domain_field(data_dict, dom.DOMAIN_IDS_KEYS)
        sent_primary = dom.sent_domain_field(data_dict, dom.PRIMARY_DOMAIN_KEYS)
        sent_legacy = dom.sent_domain_field(data_dict, dom.LEGACY_DOMAIN_ID_KEYS)
        # Validate every sent identifier first, so a blank one never clears silently.
        primary_id = dom.domain_identifier(*sent_primary) if sent_primary else None
        legacy_id = dom.domain_identifier(*sent_legacy) if sent_legacy else None
        sent_name = dom.sent_domain_field(data_dict, dom.LEGACY_DOMAIN_NAME_KEYS)
        legacy_name = dom.domain_identifier(*sent_name) if sent_name else None

        if sent_ids:
            field, raw_ids = sent_ids
            if not isinstance(raw_ids, list):
                raise dom.InvalidDomainIdentifierError(field)
            resolved = []
            for did in raw_ids:
                rid = self._resolve_domain(db, domain_id=dom.domain_identifier(field, did))
                if rid and rid not in resolved:
                    resolved.append(rid)
            primary = self._resolve_domain(db, domain_id=primary_id) if primary_id else None
            if primary and primary not in resolved:
                raise dom.PrimaryDomainNotAssignedError(primary)
            return resolved, primary or (resolved[0] if resolved else None)

        single = None
        if primary_id:
            single = self._resolve_domain(db, domain_id=primary_id)
        elif legacy_id:
            single = self._resolve_domain(db, domain_id=legacy_id)
        elif legacy_name:
            single = self._resolve_domain(db, domain_name=legacy_name)
        return ([single], single) if single else ([], None)

    def _create_schema_objects(
        self, db, contract_id: str, schema_data: List, current_user: Optional[str] = None,
        semantic_manager: Optional[Any] = None, commit_links: bool = True,
        custom_property_ids: Optional[Dict[str, Dict[str, Dict[str, str]]]] = None,
        include_object_quality: bool = False,
        from_document: bool = False,
    ):
        """
        Create schema objects and properties for a contract using bulk inserts.
        
        Assigns UUIDs in Python to avoid per-row db.flush() round-trips.
        ``custom_property_ids``: per schema and property name, the ODCS ids of
        the property-level custom properties before an update recreated them.
        ``from_document``: the objects come from an ODCS document (upload), so a
        relationship's ``id`` is its ODCS id (in API payloads it's the row id).
        ``include_object_quality``: also store the objects' own ``quality``
        rules (ODCS files). The create and update routes send object-level
        rules separately as ``qualityRules``, so they leave it off.
        """
        all_schema_objs = []
        all_properties = []
        all_obj_relationships = []
        all_prop_relationships = []
        all_quality_checks = []
        all_prop_custom_props = []
        all_obj_custom_props = []
        all_auth_defs = []
        all_context_rows = []
        # Collect semantic link work to process after bulk insert
        schema_semantic_work = []
        prop_semantic_work = []

        for schema_obj_data in schema_data:
            if hasattr(schema_obj_data, 'model_dump'):
                schema_dict = schema_obj_data.model_dump()
            else:
                schema_dict = schema_obj_data

            schema_obj_id = str(uuid4())
            schema_obj = SchemaObjectDb(
                id=schema_obj_id,
                contract_id=contract_id,
                stable_id=schema_dict.get('id'),
                name=schema_dict.get('name', 'table'),
                physical_name=schema_dict.get('physicalName') or schema_dict.get('physical_name'),
                logical_type='object',
                data_granularity_description=schema_dict.get('dataGranularityDescription') or schema_dict.get('data_granularity_description'),
                business_name=schema_dict.get('businessName'),
                physical_type=schema_dict.get('physicalType'),
                description=schema_dict.get('description'),
                tags=json.dumps(schema_dict.get('tags', [])) if schema_dict.get('tags') else None
            )
            all_schema_objs.append(schema_obj)

            # Schema-level (object) customProperties and authoritativeDefinitions
            all_obj_custom_props.extend(object_custom_property_rows(
                schema_obj_id,
                schema_dict.get('customProperties') or schema_dict.get('custom_properties'),
            ))
            all_auth_defs.extend(self._authoritative_definition_rows(
                SchemaObjectAuthoritativeDefinitionDb, 'schema_object_id', schema_obj_id,
                schema_dict.get('authoritativeDefinitions'),
            ))
            if include_object_quality:
                for rule_data in (schema_dict.get('quality') or []):
                    all_quality_checks.append(
                        self._build_quality_check_db(rule_data, object_id=schema_obj_id)
                    )

            # Collect schema-level semantic link work
            schema_auth_defs = schema_dict.get('authoritativeDefinitions', [])
            if schema_auth_defs and current_user:
                schema_semantic_work.append((contract_id, schema_dict.get('name', 'table'), schema_auth_defs))

            properties = schema_dict.get('properties', [])

            for position, prop_data in enumerate(properties or []):
                if hasattr(prop_data, 'model_dump'):
                    prop_dict = prop_data.model_dump()
                else:
                    prop_dict = prop_data

                logical_type_options = read_type_options(prop_dict)
                # ontos.* custom properties are type options, not custom properties;
                # an array's items.logicalType is its item type
                prop_dict = {**prop_dict, **{
                    key: without_option_properties(prop_dict[key])
                    for key in ('customProperties', 'custom_properties') if key in prop_dict}}
                if prop_dict.get('itemType') is None and logical_type_options.get('itemType'):
                    prop_dict['itemType'] = logical_type_options['itemType']
                for field in ['minLength', 'maxLength', 'pattern']:
                    if prop_dict.get(field) is not None:
                        logical_type_options[field] = prop_dict[field]
                for field in ['minimum', 'maximum', 'multipleOf', 'precision', 'exclusiveMinimum', 'exclusiveMaximum']:
                    if prop_dict.get(field) is not None:
                        logical_type_options[field] = prop_dict[field]
                for field in ['format', 'timezone', 'customFormat']:
                    if prop_dict.get(field) is not None:
                        logical_type_options[field] = prop_dict[field]
                for field in ['itemType', 'minItems', 'maxItems']:
                    if prop_dict.get(field) is not None:
                        logical_type_options[field] = prop_dict[field]
                for field in EDITOR_UNSENT_OPTIONS:  # flat as the contract API shows them
                    if prop_dict.get(field) is not None:
                        logical_type_options[field] = prop_dict[field]
                logical_type_options = valid_type_options(logical_type_options)

                examples_json = None
                if prop_dict.get('examples'):
                    examples_json = json.dumps(prop_dict['examples']) if isinstance(prop_dict['examples'], list) else str(prop_dict['examples'])

                transform_source_objects_json = None
                if prop_dict.get('transformSourceObjects'):
                    transform_source_objects_json = json.dumps(prop_dict['transformSourceObjects']) if isinstance(prop_dict['transformSourceObjects'], list) else str(prop_dict['transformSourceObjects'])

                prop_id = str(uuid4())
                prop = SchemaPropertyDb(
                    id=prop_id,
                    object_id=schema_obj_id,
                    stable_id=prop_dict.get('id'),
                    name=prop_dict.get('name', 'column'),
                    logical_type=prop_dict.get('logicalType') or prop_dict.get('logical_type', 'string'),
                    physical_type=prop_dict.get('physicalType') or prop_dict.get('physical_type'),
                    required=prop_dict.get('required', False),
                    unique=prop_dict.get('unique', False),
                    partitioned=prop_dict.get('partitioned', False),
                    primary_key=bool(prop_dict.get('primaryKey')),
                    position=position,
                    primary_key_position=prop_dict.get('primaryKeyPosition', -1) if prop_dict.get('primaryKey') else -1,
                    partition_key_position=prop_dict.get('partitionKeyPosition', -1) if prop_dict.get('partitioned') else -1,
                    classification=prop_dict.get('classification'),
                    encrypted_name=prop_dict.get('encryptedName'),
                    transform_logic=prop_dict.get('transformLogic'),
                    transform_source_objects=transform_source_objects_json,
                    physical_name=prop_dict.get('physicalName') or prop_dict.get('physical_name'),
                    description=prop_dict.get('description'),
                    transform_description=prop_dict.get('transformDescription'),
                    tags=json.dumps(prop_dict['tags']) if prop_dict.get('tags') else None,
                    examples=examples_json,
                    critical_data_element=prop_dict.get('criticalDataElement', False),
                    logical_type_options_json=json.dumps(logical_type_options) if logical_type_options else None,
                    items_logical_type=prop_dict.get('itemType'),
                    business_name=prop_dict.get('businessName'),
                    semantic_type=prop_dict.get('semanticType') or prop_dict.get('semantic_type'),
                )
                all_properties.append(prop)

                # Property-level (column) customProperties: list or dict form
                all_prop_custom_props.extend(property_custom_property_rows(
                    prop_id, prop_dict.get('customProperties') or prop_dict.get('custom_properties'),
                    previous_ids=(custom_property_ids or {}).get(
                        schema_dict.get('name', 'table'), {}
                    ).get(prop_dict.get('name', 'column')),
                ))

                # Collect property-level (column) quality rules. These arrive
                # nested under the column as `properties[].quality`; previously
                # nothing read them here, so column-level rules silently
                # vanished on save (the only persisted quality was object-level
                # via the separate `qualityRules` field).
                for rule_data in (prop_dict.get('quality') or []):
                    all_quality_checks.append(
                        self._build_quality_check_db(
                            rule_data, object_id=schema_obj_id, property_id=prop_id
                        )
                    )

                # Collect property-level relationships (ODCS v3.1.0)
                for rel_data in (prop_dict.get('relationships') or []):
                    if isinstance(rel_data, dict):
                        from src.db_models.data_contracts import SchemaPropertyRelationshipDb
                        to_val = rel_data.get('to', '')
                        all_prop_relationships.append(SchemaPropertyRelationshipDb(
                            id=str(uuid4()),
                            property_id=prop_id,
                            stable_id=relationship_stable_id(rel_data, from_document),
                            relationship_type=rel_data.get('type', 'foreignKey'),
                            to_value=json.dumps(to_val) if isinstance(to_val, list) else str(to_val),
                            custom_properties_json=json.dumps(rel_data['customProperties']) if rel_data.get('customProperties') else None,
                        ))

                prop_auth_defs = prop_dict.get('authoritativeDefinitions', [])
                all_auth_defs.extend(self._authoritative_definition_rows(
                    SchemaPropertyAuthoritativeDefinitionDb, 'property_id', prop_id, prop_auth_defs,
                ))
                if prop_auth_defs and current_user:
                    prop_semantic_work.append((contract_id, schema_dict.get('name', 'table'), prop_dict.get('name', 'column'), prop_auth_defs))

            # Collect schema-level relationships (ODCS v3.1.0)
            for rel_data in (schema_dict.get('relationships') or []):
                if isinstance(rel_data, dict):
                    from src.db_models.data_contracts import SchemaObjectRelationshipDb
                    # `from_value` when the payload went through the API model (alias `from`)
                    from_val = rel_data.get('from') or rel_data.get('from_value') or ''
                    to_val = rel_data.get('to', '')
                    all_obj_relationships.append(SchemaObjectRelationshipDb(
                        id=str(uuid4()),
                        schema_object_id=schema_obj_id,
                        stable_id=relationship_stable_id(rel_data, from_document),
                        relationship_type=rel_data.get('type', 'foreignKey'),
                        from_value=json.dumps(from_val) if isinstance(from_val, list) else str(from_val),
                        to_value=json.dumps(to_val) if isinstance(to_val, list) else str(to_val),
                        custom_properties_json=json.dumps(rel_data['customProperties']) if rel_data.get('customProperties') else None,
                    ))

            # Collect schema-object-level context (ODCS v3.2.0)
            all_context_rows.extend(
                self._build_context_rows(schema_dict.get('context'), 'schema_object', schema_obj_id)
            )

        # Bulk add all schema objects, properties, and relationships in one flush
        db.add_all(all_schema_objs)
        db.add_all(all_properties)
        if all_obj_relationships:
            db.add_all(all_obj_relationships)
        if all_prop_relationships:
            db.add_all(all_prop_relationships)
        if all_quality_checks:
            db.add_all(all_quality_checks)
        if all_prop_custom_props:
            db.add_all(all_prop_custom_props)
        if all_obj_custom_props:
            db.add_all(all_obj_custom_props)
        if all_auth_defs:
            db.add_all(all_auth_defs)
        if all_context_rows:
            db.add_all(all_context_rows)
        db.flush()

        # Process semantic links after bulk insert. ``semantic_manager`` /
        # ``commit_links=False``: an update writes them in its own commit (their
        # graph changes are that manager's pending ones, applied once it committed)
        if schema_semantic_work or prop_semantic_work:
            from src.controller.semantic_links_manager import SemanticLinksManager
            from src.utils.semantic_helpers import process_schema_semantic_links, process_property_semantic_links
            semantic_manager = semantic_manager or SemanticLinksManager(db)
            for cid, sname, auth_defs in schema_semantic_work:
                process_schema_semantic_links(
                    semantic_manager=semantic_manager,
                    contract_id=cid,
                    schema_name=sname,
                    authoritative_definitions=auth_defs,
                    created_by=current_user,
                    commit=commit_links,
                )
            for cid, sname, pname, auth_defs in prop_semantic_work:
                process_property_semantic_links(
                    semantic_manager=semantic_manager,
                    contract_id=cid,
                    schema_name=sname,
                    property_name=pname,
                    authoritative_definitions=auth_defs,
                    created_by=current_user,
                    commit=commit_links,
                )

    @staticmethod
    def _authoritative_definition_rows(model, owner_column: str, owner_id: str, auth_defs) -> List:
        """Rows of ``model`` for the ODCS ``authoritativeDefinitions`` of a schema
        object or property.

        Semantic assignments (``SEMANTIC_ASSIGNMENT_TYPE``) are left out: they are
        stored as semantic links, and the export adds those back.
        """
        from src.utils.semantic_helpers import SEMANTIC_ASSIGNMENT_TYPE

        rows = []
        for auth_def in auth_defs or []:
            item = auth_def.model_dump() if hasattr(auth_def, 'model_dump') else auth_def
            if not isinstance(item, dict) or not item.get('url') or not item.get('type'):
                continue
            if item['type'] == SEMANTIC_ASSIGNMENT_TYPE:
                continue
            rows.append(model(**{
                owner_column: owner_id, 'stable_id': item.get('id'),
                'url': item['url'], 'type': item['type'],
            }))
        return rows

    @staticmethod
    def _build_context_rows(context_payload, owner_kind: str, owner_id: str) -> list:
        """Build ODCS v3.2.0 context ORM rows (context + verifiedStatements + constraints).

        ``context_payload`` may be a shorthand string (stored as ``instructions``)
        or an object with ``instructions``/``verifiedStatements``/``constraints``.
        ``owner_kind`` is 'contract' or 'schema_object'. All ids are assigned in
        Python so the returned rows can be bulk-added before a single flush.
        Returns an empty list when there is nothing to persist.
        """
        from src.db_models.data_contracts import (
            DataContractContextDb,
            DataContractContextVerifiedStatementDb,
            DataContractContextConstraintDb,
        )
        if context_payload is None:
            return []

        instructions = None
        verified_statements = []
        constraints = []
        if isinstance(context_payload, str):
            instructions = context_payload
        elif isinstance(context_payload, dict):
            instructions = context_payload.get('instructions')
            verified_statements = (
                context_payload.get('verifiedStatements')
                or context_payload.get('verified_statements')
                or []
            )
            constraints = context_payload.get('constraints') or []
        else:
            return []

        # Skip a completely empty context object.
        if not instructions and not verified_statements and not constraints:
            return []

        ctx_id = str(uuid4())
        ctx = DataContractContextDb(
            id=ctx_id,
            instructions=instructions,
            contract_id=owner_id if owner_kind == 'contract' else None,
            schema_object_id=owner_id if owner_kind == 'schema_object' else None,
        )
        rows = [ctx]

        def _json_or_none(value):
            return json.dumps(value) if value else None

        for idx, vs in enumerate(verified_statements or []):
            if not isinstance(vs, dict) or not vs.get('question'):
                continue
            rows.append(DataContractContextVerifiedStatementDb(
                id=str(uuid4()),
                context_id=ctx_id,
                stable_id=vs.get('id'),
                question=vs.get('question'),
                answer=vs.get('answer'),
                position=idx,
                tags_json=_json_or_none(vs.get('tags')),
                authoritative_definitions_json=_json_or_none(
                    vs.get('authoritativeDefinitions') or vs.get('authoritative_definitions')),
                custom_properties_json=_json_or_none(
                    vs.get('customProperties') or vs.get('custom_properties')),
            ))
        for idx, c in enumerate(constraints or []):
            if not isinstance(c, dict) or not c.get('constraint'):
                continue
            rows.append(DataContractContextConstraintDb(
                id=str(uuid4()),
                context_id=ctx_id,
                stable_id=c.get('id'),
                constraint=c.get('constraint'),
                position=idx,
                tags_json=_json_or_none(c.get('tags')),
                authoritative_definitions_json=_json_or_none(
                    c.get('authoritativeDefinitions') or c.get('authoritative_definitions')),
                custom_properties_json=_json_or_none(
                    c.get('customProperties') or c.get('custom_properties')),
            ))
        return rows

    @staticmethod
    def _drop_schema_object_context(db, schema_object) -> None:
        """Delete a schema object's ODCS v3.2.0 context through the ORM, so its
        statements and constraints go too on any engine (a bulk delete of the
        schema object leaves them where the FK doesn't cascade)."""
        from src.db_models.data_contracts import DataContractContextDb
        for stored_context in db.query(DataContractContextDb).filter(
            DataContractContextDb.schema_object_id == schema_object.id
        ).all():
            db.delete(stored_context)
        db.flush()

    def _create_contract_context(self, db, contract_id: str, context_payload) -> None:
        """Persist the contract-level ODCS v3.2.0 context block."""
        rows = self._build_context_rows(context_payload, 'contract', contract_id)
        if rows:
            db.add_all(rows)
            db.flush()

    @staticmethod
    def _build_quality_check_db(rule_data, object_id: str, property_id: Optional[str] = None) -> 'DataQualityCheckDb':
        """Map an incoming quality-rule dict/model to a DataQualityCheckDb row.

        Shared by object-level (``property_id is None``) and property-level
        (``property_id`` set) persistence so both honour the same ODCS field
        mapping and camelCase/snake_case aliases. The default ``level`` follows
        whether the check targets a column or the whole object.
        """
        rule_dict = rule_data.model_dump() if hasattr(rule_data, 'model_dump') else rule_data
        default_level = 'property' if property_id else 'object'
        return DataQualityCheckDb(
            object_id=object_id,
            property_id=property_id,
            stable_id=rule_dict.get('id'),
            level=rule_dict.get('level', default_level),
            name=rule_dict.get('name'),
            description=rule_dict.get('description'),
            dimension=rule_dict.get('dimension'),
            business_impact=rule_dict.get('businessImpact') or rule_dict.get('business_impact'),
            method=rule_dict.get('method'),
            schedule=rule_dict.get('schedule'),
            scheduler=rule_dict.get('scheduler'),
            severity=rule_dict.get('severity'),
            type=rule_dict.get('type', 'library'),
            unit=rule_dict.get('unit'),
            tags=tags_text(rule_dict.get('tags')),
            query=rule_dict.get('query'),
            engine=rule_dict.get('engine'),
            implementation=implementation_text(rule_dict.get('implementation')),
            **quality_rule_columns(rule_dict),
            **operator_columns(rule_dict),
        )

    def _create_quality_checks(self, db, contract_id: str, quality_rules: List,
                               previous: Optional[Dict[str, str]] = None,
                               targeted: bool = False,
                               reusable_ids: Optional[Dict[str, tuple]] = None):
        """
        Create quality checks for a contract from its ``qualityRules``.

        Args:
            db: Database session
            contract_id: Contract UUID
            quality_rules: List of quality rule data (can be Pydantic models or dicts)
            previous: name (or a row key for an unnamed check) -> stored
                implementation of the checks being replaced; a rule sending back
                the implementation the API showed keeps it
            targeted: the rules name their ``schema_object`` and ``property`` (a
                list read from the API): each goes on its target. Otherwise (and
                for a rule whose target isn't found) on the first schema object.
            reusable_ids: id -> (object name, column name, object id, property id) of
                the checks being replaced; a rule sending back its ``check_id`` keeps
                it, and its row's table and column when it names the same ones
        """
        schema_objects = (db.query(SchemaObjectDb).filter(SchemaObjectDb.contract_id == contract_id)
                          .order_by(SchemaObjectDb.id).all()) if targeted else []
        # Get the first schema object to attach untargeted quality checks to
        schema_obj = db.query(SchemaObjectDb).filter(SchemaObjectDb.contract_id == contract_id).first()
        if not schema_obj:
            logger.warning(f"No schema objects found for contract {contract_id}, skipping quality checks")
            return
        by_name = {}
        for obj in schema_objects:
            by_name.setdefault(obj.name, obj)

        for rule_data in quality_rules:
            rule_dict = rule_data if isinstance(rule_data, dict) else rule_data.model_dump()
            object_id, property_id = schema_obj.id, None
            reused = (reusable_ids or {}).pop(rule_dict.get('check_id'), None) if rule_dict.get('check_id') else None
            if targeted and reused and reused[:2] == (rule_dict.get('schema_object'), rule_dict.get('property')):
                # back on the same table and column (the same row, also for a nested column)
                object_id, property_id = reused[2], reused[3]
            elif targeted and rule_dict.get('schema_object') in by_name:
                target = by_name[rule_dict['schema_object']]
                object_id = target.id
                if rule_dict.get('property'):
                    # a top-level column before a nested one of the same name
                    candidates = sorted((p for p in target.properties if p.name == rule_dict['property']),
                                        key=lambda p: (p.parent_property_id is not None, p.id))
                    if candidates:
                        property_id = candidates[0].id
                    else:
                        logger.warning("Quality rule column %s not found on %s; stored on the table",
                                       rule_dict.get('property'), target.name)
            check = self._build_quality_check_db(rule_data, object_id=object_id, property_id=property_id)
            if reused:
                check.id = rule_dict['check_id']
            stored = (previous or {}).get(check.name) if check.name else None
            name_stored = stored
            sent = rule_data.get('implementation') if isinstance(rule_data, dict) else getattr(
                rule_data, 'implementation', None)
            if stored is None or sent != implementation_page_text(stored):
                # a check without a name, or a second one of a name: the stored
                # implementation that shows as the sent text
                stored = next((v for v in (previous or {}).values()
                               if sent is not None and sent == implementation_page_text(v)),
                              None)
            if stored is not None and sent == implementation_page_text(stored):
                check.implementation = stored
            elif name_stored is not None and isinstance(sent, str) \
                    and not isinstance(odcs_implementation(name_stored), str):
                # an edited object implementation (its JSON text, as the page shows
                # it) stays an object when the edit is still a JSON object or list
                try:
                    edited = strict_loads(sent)
                except ValueError:
                    edited = None
                if isinstance(edited, (dict, list)):
                    check.implementation = dumps(edited)
            db.add(check)
    
    def _process_semantic_links(
        self, db, contract_id: str, contract_data, current_user: Optional[str] = None,
        semantic_manager: Optional[Any] = None, commit: bool = True,
    ):
        """
        Process all semantic links from authoritative definitions.
        
        Args:
            db: Database session
            contract_id: Contract UUID
            contract_data: Contract data (can be Pydantic model or dict)
            current_user: Username for semantic link creation
            semantic_manager: The caller's SemanticLinksManager (its pending graph changes)
            commit: False to write the links in the caller's transaction
        """
        from src.controller.semantic_links_manager import SemanticLinksManager
        from src.utils.semantic_helpers import process_contract_semantic_links
        
        # Support both Pydantic models and dicts
        if hasattr(contract_data, 'model_dump'):
            contract_dict = contract_data.model_dump()
        else:
            contract_dict = contract_data
        
        semantic_manager = semantic_manager or SemanticLinksManager(db)
        
        # Process contract-level semantic assignments
        contract_auth_defs = contract_dict.get('authoritativeDefinitions', []) or []
        if contract_auth_defs:
            process_contract_semantic_links(
                semantic_manager=semantic_manager,
                contract_id=contract_id,
                authoritative_definitions=contract_auth_defs,
                created_by=current_user,
                commit=commit,
            )
    
    def _create_team_members(self, db, contract_id: str, team_data: List[dict]):
        """Create team members from ODCS team array."""
        from src.db_models.data_contracts import DataContractTeamDb
        
        for member_data in team_data:
            if not isinstance(member_data, dict):
                continue
            member_db = DataContractTeamDb(
                contract_id=contract_id,
                stable_id=member_data.get('id'),
                name=member_data.get('name'),
                username=member_data.get('username'),
                role=member_data.get('role'),
                description=member_data.get('description'),
                date_in=member_data.get('dateIn'),
                date_out=member_data.get('dateOut'),
                replaced_by_username=member_data.get('replacedByUsername')
            )
            db.add(member_db)
    
    def _normalize_team_data(self, team_raw) -> List[dict]:
        """Normalize ODCS team data to a list of member dicts.
        
        ODCS v3.1.0 allows team as either:
        - A Team object: { members: [...], name?, description?, ... }
        - A deprecated array of TeamMember dicts (v3.0.x compat)
        """
        if team_raw is None:
            return []
        if isinstance(team_raw, dict):
            return team_raw.get('members', [])
        if isinstance(team_raw, list):
            return team_raw
        return []

    def _create_team_metadata(self, db, contract_id: str, team_raw):
        """Persist ODCS v3.1.0 Team object metadata (name, description, tags, customProperties, authoritativeDefinitions)."""
        if not isinstance(team_raw, dict):
            return
        from src.db_models.data_contracts import DataContractTeamMetadataDb
        metadata = DataContractTeamMetadataDb(
            contract_id=contract_id,
            stable_id=team_raw.get('id'),
            name=team_raw.get('name'),
            description=team_raw.get('description'),
            tags_json=json.dumps(team_raw['tags']) if team_raw.get('tags') else None,
            custom_properties_json=json.dumps(team_raw['customProperties']) if team_raw.get('customProperties') else None,
            authoritative_definitions_json=json.dumps(team_raw['authoritativeDefinitions']) if team_raw.get('authoritativeDefinitions') else None,
        )
        db.add(metadata)

    def _create_support_channels(self, db, contract_id: str, support_data: List[dict]):
        """Create support channels from ODCS support array."""
        from src.db_models.data_contracts import DataContractSupportDb
        
        for support_item in support_data:
            if not isinstance(support_item, dict):
                continue
            channel_db = DataContractSupportDb(
                contract_id=contract_id,
                stable_id=support_item.get('id'),
                channel=support_item.get('channel', ''),
                url=support_item.get('url', ''),
                description=support_item.get('description'),
                tool=support_item.get('tool'),
                scope=support_item.get('scope'),
                invitation_url=support_item.get('invitationUrl'),
            )
            db.add(channel_db)
    
    def _create_pricing(self, db, contract_id: str, price_data: dict):
        """Create pricing record from ODCS price object."""
        from src.db_models.data_contracts import DataContractPricingDb
        
        pricing_db = DataContractPricingDb(
            contract_id=contract_id,
            stable_id=price_data.get('id'),
            price_amount=price_data.get('priceAmount'),
            price_currency=price_data.get('priceCurrency'),
            price_unit=price_data.get('priceUnit')
        )
        db.add(pricing_db)
    
    def _create_custom_properties(self, db, contract_id: str, custom_props,
                                  apply_lifecycle: bool = False,
                                  import_links: Optional[ImportLinks] = None,
                                  source_id: Optional[str] = None,
                                  previous: Optional[Dict[str, tuple]] = None,
                                  ) -> Dict[str, Any]:
        """Create custom properties from ODCS customProperties (handles both array and dict formats).
        
        ODCS uses array format: [{"property": "key", "value": "val"}, ...]
        Legacy format uses dict: {"key": "val", ...}
        The ontos* lifecycle properties are never stored as custom properties:
        on import (``apply_lifecycle``) they set the lifecycle columns, which
        are returned; on a regular update they're ignored, since those columns
        only change through a status transition.
        """
        columns: Dict[str, Any] = {}
        lifecycle_props = pop_lifecycle_custom_properties(custom_props)
        if lifecycle_props and apply_lifecycle:
            columns = imported_lifecycle_columns(
                db, 'data_contract', contract_id, lifecycle_props,
                links=import_links, source_id=source_id,
            )
            contract = db.get(DataContractDb, contract_id)
            if contract is not None:
                set_lifecycle_columns(contract, columns)
        if isinstance(custom_props, list):
            # ODCS array format
            for prop_data in custom_props:
                if not isinstance(prop_data, dict):
                    continue
                prop_name = prop_data.get('property')
                prop_value = prop_data.get('value')
                if prop_name and prop_value is not None:
                    # As JSON when not plain text, so every value keeps its type
                    custom_prop_db = DataContractCustomPropertyDb(
                        contract_id=contract_id,
                        stable_id=prop_data.get('id'),
                        property=prop_name,
                        value=typed_text(prop_value)
                    )
                    db.add(custom_prop_db)
        elif isinstance(custom_props, dict):
            # Legacy dict format
            for key, value in custom_props.items():
                if value is not None:
                    # The map the contract page sends back holds the values as
                    # the contract API shows them (page_text); one that wasn't
                    # edited keeps its stored text. An edited text value stays
                    # text when the stored one was text ("42" -> "43"); other
                    # text is stored as is. The map has no ids: a property keeps
                    # the one it had.
                    stable_id, stored = (previous or {}).get(key, (None, None))
                    if isinstance(value, str):
                        unedited = stored is not None and value == page_text(stored)
                        if unedited:
                            text = stored
                        elif stored is not None and isinstance(typed_value(stored), str):
                            text = typed_text(value)
                        else:
                            text = value
                    else:
                        text = typed_text(value)
                    custom_prop_db = DataContractCustomPropertyDb(
                        contract_id=contract_id,
                        stable_id=stable_id,
                        property=key,
                        value=text,
                    )
                    db.add(custom_prop_db)
        return columns
    
    def _create_sla_properties(self, db, contract_id: str, sla_properties_data: List[dict]):
        """Create SLA properties from ODCS slaProperties array."""
        from src.db_models.data_contracts import DataContractSlaPropertyDb

        check_sla_values(sla_properties_data)
        for sla_prop_data in sla_properties_data:
            if not isinstance(sla_prop_data, dict):
                continue
            sla_prop = DataContractSlaPropertyDb(
                contract_id=contract_id,
                stable_id=sla_prop_data.get('id'),
                property=sla_prop_data.get('property'),
                # As JSON when not plain text, so `true` and `"42"` keep their type
                value=typed_text(sla_prop_data.get('value')),
                value_ext=typed_text(sla_prop_data.get('valueExt')),
                unit=sla_prop_data.get('unit'),
                element=sla_prop_data.get('element'),
                driver=sla_prop_data.get('driver')
            )
            db.add(sla_prop)
    
    def _create_contract_authoritative_definitions(self, db, contract_id: str, auth_defs_data: List[dict]):
        """Create contract-level authoritative definition DB records (not semantic links)."""
        from src.db_models.data_contracts import DataContractAuthoritativeDefinitionDb
        
        for auth_def in auth_defs_data:
            if isinstance(auth_def, dict) and auth_def.get('url') and auth_def.get('type'):
                auth_def_db = DataContractAuthoritativeDefinitionDb(
                    contract_id=contract_id,
                    stable_id=auth_def.get('id'),
                    url=auth_def['url'],
                    type=auth_def['type']
                )
                db.add(auth_def_db)
    
    @staticmethod
    def _servers_payload(contract_data, data_dict: dict) -> Optional[List[dict]]:
        """The servers of an update in the ODCS form `_create_servers` reads
        (`schema`, not the model's `database_schema`), or None when the update
        doesn't carry any. `servers` and the older `serverConfigs` are both read."""
        for key in ('servers', 'serverConfigs'):
            models = getattr(contract_data, key, None)
            if models is not None:
                return [m.model_dump(by_alias=True, exclude_none=True) if hasattr(m, 'model_dump') else dict(m)
                        for m in models]
            if isinstance(contract_data, dict) and data_dict.get(key) is not None:
                return [dict(s) for s in data_dict[key]]
        return None

    def _create_servers(self, db, contract_id: str, servers_data: List[dict]):
        """Create servers and server properties from ODCS servers array."""
        from src.db_models.data_contracts import DataContractServerPropertyDb
        
        for server_data in servers_data:
            if not isinstance(server_data, dict):
                continue
            
            server_db = DataContractServerDb(
                contract_id=contract_id,
                stable_id=server_data.get('id'),
                server=server_data.get('server'),
                type=server_data.get('type', ''),
                description=server_data.get('description'),
                environment=server_data.get('environment'),
                roles_json=json_list_text(server_data.get('roles')),
                custom_properties_json=json_list_text(server_data.get('customProperties')),
            )
            db.add(server_db)
            db.flush()  # Get server ID for properties

            # Every other field of the server's type, and the `properties` map
            for prop_key, prop_value in server_property_values(server_data).items():
                db.add(DataContractServerPropertyDb(
                    server_id=server_db.id, key=prop_key, value=prop_value,
                ))
    
    @staticmethod
    def _tag_creates(tags_data) -> list:
        """Tag assignments from a payload's or an ODCS file's ``tags`` (FQN strings or dicts)."""
        from src.models.tags import AssignedTagCreate

        tag_creates = []
        for tag in tags_data or []:
            try:
                if isinstance(tag, str):
                    if tag.strip():
                        tag_creates.append(AssignedTagCreate(tag_fqn=tag.strip()))
                elif isinstance(tag, dict):
                    tag_creates.append(AssignedTagCreate(**tag))
                elif hasattr(tag, 'model_dump'):
                    tag_creates.append(AssignedTagCreate(**tag.model_dump()))
            except (ValueError, TypeError) as e:  # pydantic's ValidationError is a ValueError
                logger.warning("Skipping unreadable tag %r: %s", tag, e)
        return tag_creates

    def _assign_tags_on_create(self, db, contract_id: str, tags_data, current_user: Optional[str]) -> None:
        """Assign the tags a contract is created or imported with, in the caller's transaction (#1484).

        Tags resolve as on update: an unknown name is created, an unknown id is
        skipped. Each tag has its own savepoint, so one that can't be assigned
        doesn't stop the others: a name the tag pattern rejects (ODCS tags are free
        text, see _is_assignable_tag_name) or in a namespace that doesn't exist is
        skipped and logged. A database error propagates, as in the version copy (#1490),
        so it fails the create; the tag that caused it is not skipped.
        """
        tag_creates = self._tag_creates(tags_data)
        if not tag_creates:
            return

        # Flush the create's own rows first, so their errors surface as themselves
        # and not as a tag failure (begin_nested flushes before its SAVEPOINT).
        db.flush()
        assigned: List[str] = []
        for tag in tag_creates:
            try:
                with db.begin_nested():
                    assigned.append(self._assign_one_tag(db, contract_id, tag, current_user))
            except ValueError as e:  # pydantic's ValidationError, an unknown id or namespace
                logger.warning("Skipping tag %r of contract %s: %s", tag.tag_fqn or tag.tag_id, contract_id, e)
        if not assigned:
            return

        # One TAGS_SET entry for the timeline, as the tag write of an update logs. In a
        # savepoint, so a failed log can't abort the create (see TagsManager.set_tags_for_entity).
        from src.controller.change_log_manager import change_log_manager
        summary = ", ".join(assigned[:5]) + (f", ... ({len(assigned)} total)" if len(assigned) > 5 else "")
        try:
            with db.begin_nested():
                change_log_manager.log_change_with_details(
                    db, entity_type="data_contract", entity_id=str(contract_id), action="TAGS_SET",
                    username=current_user,
                    details={
                        "tag_count": len(assigned),
                        "tags": summary,
                        "summary": f"Tags updated: {summary}" + (f" by {current_user}" if current_user else ""),
                    },
                    commit=False,
                )
        except Exception as log_err:
            logger.warning("Failed to log change for tags of new contract %s: %s", contract_id, log_err)

    @staticmethod
    def _default_namespace(db, current_user: Optional[str]):
        """The default tag namespace, created with a flush if missing.

        Startup seeds it. get_or_create_default_namespace commits, which would end the
        create's transaction, so a missing one is created here.
        """
        from src.models.tags import TagNamespaceCreate
        from src.repositories.tags_repository import tag_namespace_repo

        namespace = tag_namespace_repo.get_by_name(db, name=DEFAULT_NAMESPACE_NAME)
        if namespace is None:
            namespace = tag_namespace_repo.create(
                db,
                obj_in=TagNamespaceCreate(name=DEFAULT_NAMESPACE_NAME, description="Default system namespace"),
                user_email=current_user,
            )
            db.flush()
        return namespace

    @staticmethod
    def _assign_one_tag(db, contract_id: str, tag, current_user: Optional[str]) -> str:
        """Assign one tag to a contract and return its fully qualified name.

        Raises ValueError for a tag that can't be assigned (an unknown id, a namespace
        that doesn't exist, a name the tag pattern rejects).
        """
        from src.repositories.tags_repository import entity_tag_repo, tag_repo

        if tag.tag_id:
            tag_db = tag_repo.get(db, id=tag.tag_id)
            if tag_db is None:
                raise ValueError(f"no tag with id {tag.tag_id}")
        elif tag.tag_fqn:
            parts = tag.tag_fqn.split(TAG_NAMESPACE_SEPARATOR, 1)
            tag_db = tag_repo.find_or_create_tag(
                db,
                tag_name=parts[-1],
                namespace_name=parts[0] if len(parts) > 1 else None,
                user_email=current_user,
                default_namespace_id=DataContractsManager._default_namespace(db, current_user).id,
            )
            db.flush()
        else:
            raise ValueError("the tag has neither an id nor a name")

        entity_tag_repo.add_tag_to_entity(
            db,
            entity_id=str(contract_id),
            entity_type="data_contract",
            tag_id=tag_db.id,
            assigned_value=tag.assigned_value,
            assigned_by=current_user,
        )
        db.flush()
        namespace_name = tag_db.namespace.name if getattr(tag_db, "namespace", None) else DEFAULT_NAMESPACE_NAME
        return f"{namespace_name}{TAG_NAMESPACE_SEPARATOR}{tag_db.name}"

    def add_odcs_tag_assignment(self, db, contract_id: str, name: str, current_user: Optional[str]) -> None:
        """Mirror an ODCS tag row onto the tag assignments the page shows (#1484).

        Used by the ODCS tag routes, so a tag added there is shown on the page and
        exported. A name that can't be assigned is skipped, as on import.
        """
        if name and name.strip():
            self._assign_tags_on_create(db, contract_id, [name.strip()], current_user)

    def remove_odcs_tag_assignment(self, db, contract_id: str, name: str) -> None:
        """Remove the tag assignment an ODCS tag row was mirrored to (see add_odcs_tag_assignment)."""
        from src.repositories.tags_repository import entity_tag_repo, tag_repo

        if not name or not name.strip():
            return
        fqn = name.strip() if TAG_NAMESPACE_SEPARATOR in name else f"{DEFAULT_NAMESPACE_NAME}{TAG_NAMESPACE_SEPARATOR}{name.strip()}"
        tag = tag_repo.get_by_fully_qualified_name(db, fqn=fqn)
        if tag is not None:
            entity_tag_repo.remove_tag_from_entity(
                db, entity_id=str(contract_id), entity_type="data_contract", tag_id=tag.id,
            )
            # Sessions don't autoflush: a later read of the contract's tags (a rename
            # adds the new name next) must not see the removed one.
            db.flush()

    @staticmethod
    def _is_assignable_tag_name(db, name: str) -> bool:
        """True when an ODCS tag name can be assigned (#1484): its namespace exists (a bare
        name is in the default namespace) and its tag name passes TagBase's pattern.

        The import, the ODCS export and the ODCS tag routes use this one test. Migration
        t1 applies the same pattern to the rows it backfills.
        """
        from src.models.tags import TagBase
        from src.repositories.tags_repository import tag_namespace_repo

        namespace, tag_name = (
            name.split(TAG_NAMESPACE_SEPARATOR, 1) if TAG_NAMESPACE_SEPARATOR in name else ("", name)
        )
        # An empty namespace is the default one, as on import; the default one is seeded at startup.
        if namespace not in ("", DEFAULT_NAMESPACE_NAME) and tag_namespace_repo.get_by_name(db, name=namespace) is None:
            return False
        try:
            TagBase(name=tag_name)
        except ValueError:
            return False
        return True

    @staticmethod
    def _odcs_tag_names(db, contract_id: str) -> List[str]:
        """ODCS ``tags`` strings from a contract's tag assignments (default-namespace names bare)."""
        from src.repositories.tags_repository import entity_tag_repo

        names = []
        for tag in entity_tag_repo.get_assigned_tags_for_entity(
            db, entity_id=str(contract_id), entity_type="data_contract",
        ):
            if tag.namespace_name == DEFAULT_NAMESPACE_NAME:
                names.append(tag.tag_name)
            else:
                names.append(tag.fully_qualified_name)
        return names

    def _create_tags(self, db, contract_id: str, tags: List[str]):
        """Create tags from ODCS tags array."""
        for tag in tags:
            if tag:
                tag_db = DataContractTagDb(
                    contract_id=contract_id,
                    name=tag
                )
                db.add(tag_db)
    
    def _create_roles(self, db, contract_id: str, roles: List[dict]):
        """Create roles from ODCS roles array."""
        for role_data in roles:
            if not isinstance(role_data, dict):
                continue
            role_db = DataContractRoleDb(
                contract_id=contract_id,
                stable_id=role_data.get('id'),
                role=role_data.get('role'),
                description=role_data.get('description'),
                access=role_data.get('access'),
                first_level_approvers=role_data.get('firstLevelApprovers'),
                second_level_approvers=role_data.get('secondLevelApprovers'),
            )
            db.add(role_db)
            db.flush()

            # The ODCS list; also the {property: value} map older exports wrote
            role_custom_props = role_data.get('customProperties') or []
            if isinstance(role_custom_props, dict):
                role_custom_props = [
                    {'property': k, 'value': v} for k, v in role_custom_props.items()]
            if isinstance(role_custom_props, list):
                from src.db_models.data_contracts import DataContractRolePropertyDb
                for cp in role_custom_props:
                    if isinstance(cp, dict) and cp.get('property'):
                        db.add(DataContractRolePropertyDb(
                            role_id=role_db.id,
                            stable_id=cp.get('id'),
                            property=cp['property'],
                            value=typed_text(cp.get('value')),
                        ))
    
    def _create_legacy_quality_rules(self, db, contract_id: str, quality_rules_data: List[dict]):
        """Create top-level quality rules (legacy ODCS format)."""
        # Get first schema object to associate quality checks
        first_schema_obj = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.contract_id == contract_id
        ).first()
        
        if not first_schema_obj:
            logger.warning(f"No schema objects found for contract {contract_id}, skipping legacy quality rules")
            return
        
        for rule_data in quality_rules_data:
            if not isinstance(rule_data, dict):
                continue
            
            quality_rule_db = DataQualityCheckDb(
                object_id=first_schema_obj.id,
                stable_id=rule_data.get('id'),
                name=rule_data.get('name'),
                description=rule_data.get('description'),
                level=rule_data.get('level', 'contract'),
                dimension=rule_data.get('dimension'),
                business_impact=rule_data.get('business_impact') or rule_data.get('businessImpact'),
                severity=rule_data.get('severity'),
                type=rule_data.get('type', 'library'),
                method=rule_data.get('method'),
                schedule=rule_data.get('schedule'),
                scheduler=rule_data.get('scheduler'),
                unit=rule_data.get('unit'),
                tags=tags_text(rule_data.get('tags')),
                query=rule_data.get('query'),
                engine=rule_data.get('engine'),
                implementation=implementation_text(rule_data.get('implementation')),
                **quality_rule_columns(rule_data),
                **operator_columns(rule_data),
            )
            db.add(quality_rule_db)
    
    # --- Main Business Logic Methods ---
    
    def create_contract_with_relations(
        self, 
        db, 
        contract_data,
        current_user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
    ) -> DataContractDb:
        """
        Create a new contract with all nested relations. Manages transaction.
        
        Args:
            db: Database session
            contract_data: Contract data (Pydantic DataContractCreate model or dict)
            current_user: Username of current user
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
            
        Returns:
            Created DataContractDb instance
            
        Raises:
            ValueError: If validation fails
            Exception: If creation fails
        """
        from src.controller.delivery_service import DeliveryChangeType
        try:
            # Support both Pydantic models and dicts
            if hasattr(contract_data, 'model_dump'):
                data_dict = contract_data.model_dump()
            else:
                data_dict = contract_data
            
            # Validate required fields
            if not data_dict.get('name') or not data_dict.get('name', '').strip():
                raise ValueError("Contract name is required")
            
            # Resolve the domain assignment set (multi-domain). Accepts domain_ids +
            # primary_domain_id (preferred) and falls back to legacy single domainId/domain name.
            resolved_domain_ids, resolved_primary_domain_id = self._resolve_domain_assignment(db, data_dict)

            # Reject a duplicate contract name within the same (primary) domain. This
            # path always creates a *new* version family (new versions go through
            # create_version), so any existing contract sharing the name + primary
            # domain is a genuine duplicate, not another version of the same family
            # (ONT-NEG-002). Name match is case-insensitive. Domain now lives in the
            # entity_domain_associations junction, so resolve each name match's primary
            # domain there rather than reading the dropped DataContractDb.domain_id.
            from sqlalchemy import func as _sa_func
            from src.common.errors import ConflictError
            new_name = data_dict.get('name', '').strip()
            name_matches = db.query(DataContractDb.id).filter(
                _sa_func.lower(DataContractDb.name) == new_name.lower()
            ).all()
            for (existing_id,) in name_matches:
                existing_primary = entity_domain_repo.get_primary_domain_id(
                    db, entity_type="data_contract", entity_id=str(existing_id)
                )
                if existing_primary == resolved_primary_domain_id:
                    where = "domain" if resolved_primary_domain_id is not None else "global scope"
                    raise ConflictError(
                        f"A data contract named '{new_name}' already exists in this {where}"
                    )

            # Resolve owner team if provided
            owner_team_id = data_dict.get('owner_team_id')
            if not owner_team_id and data_dict.get('owner'):
                owner_team_id = self._resolve_team_name_to_id(db, data_dict['owner'])
            
            # Validate project access if project_id is provided
            project_id = data_dict.get('project_id')
            if project_id:
                # Import here to avoid circular dependency
                from src.controller.projects_manager import projects_manager
                from src.common.config import get_settings
                
                # Need user info - get from current_user parameter (username)
                # Note: This validation requires user_groups which aren't available here
                # The actual validation should happen in the route where we have access to current_user with groups
                # For now, we'll just store the project_id and rely on route-level validation
                pass
            
            # Extract description fields
            description = data_dict.get('description', {})
            if isinstance(description, str):
                description = {"purpose": description}
            elif not isinstance(description, dict):
                description = {}
            
            # A contract created without an owning team would otherwise have no
            # owner at all, which makes it invisible to its own creator under the
            # PRD #442 role-aware visibility filter (the family is "elevated" only
            # for the draft_owner or owner_team members). Stamp the creator as the
            # personal-draft owner so they can find the contract they just created.
            # When an owner team is supplied the draft is team-visible from the
            # start, so we leave draft_owner_id unset (tier-2 visibility). The
            # draft_owner_id is cleared again on the draft->proposed transition.
            # A new contract starts in one of the lifecycle statuses; `certified`
            # is certification_level, set by the certify action.
            # It starts in a stage of its lifecycle stage group (the default one
            # unless the payload names one).
            # The model's default 'draft' means "no status" in a group without it
            group_id, status_value = lifecycle_service.stage_for_new(
                db, 'data_contract', data_dict.get('lifecycle_stage_group_id'),
                data_dict.get('status'), model_default='draft',
            )
            draft_owner_id = (
                current_user
                if _is_draft_stage(db, group_id, status_value) and not owner_team_id
                else None
            )

            # Create main contract record
            db_obj = DataContractDb(
                name=data_dict.get('name'),
                version=data_dict.get('version', '1.0.0'),
                status=status_value,
                lifecycle_stage_group_id=group_id,
                owner_team_id=owner_team_id,
                draft_owner_id=draft_owner_id,
                project_id=project_id,  # Add project_id
                kind=data_dict.get('kind', 'DataContract'),
                # A dict caller (assistant tools) skips the create model: same check
                api_version=checked_api_version(
                    data_dict.get('apiVersion', odcs_versions.DEFAULT_ODCS_VERSION)),
                tenant=data_dict.get('tenant'),
                data_product=data_dict.get('dataProduct'),
                description_usage=description.get('usage'),
                description_purpose=description.get('purpose'),
                description_limitations=description.get('limitations'),
                created_by=current_user,
                updated_by=current_user,
            )
            created = data_contract_repo.create(db=db, obj_in=db_obj)

            # Assign domains via the junction table.
            if resolved_domain_ids:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="data_contract", entity_id=created.id,
                    domain_ids=resolved_domain_ids, primary_domain_id=resolved_primary_domain_id,
                    assigned_by=current_user,
                )
            
            # Create schema objects and properties if provided
            if data_dict.get('contract_schema') or data_dict.get('schema'):
                schema_data = data_dict.get('contract_schema') or data_dict.get('schema')
                self._create_schema_objects(db, created.id, schema_data, current_user)

            # Contract-level context (ODCS v3.2.0), e.g. from the wizard
            if data_dict.get('context') is not None:
                self._create_contract_context(db, created.id, data_dict['context'])
            
            # Create quality checks if provided
            if data_dict.get('qualityRules'):
                self._create_quality_checks(db, created.id, data_dict['qualityRules'])

            # SLA properties, and the SLA form's four values, as an update stores them
            if data_dict.get('slaProperties'):
                self._create_sla_properties(db, created.id, data_dict['slaProperties'])
            if data_dict.get('sla'):
                from src.utils.contract_sla import apply_legacy_sla
                db.flush()  # the form's values replace the rows just added (no autoflush)
                apply_legacy_sla(db, created.id, data_dict['sla'],
                                 data_dict.get('slaProperties') or None)
            
            # Process semantic links if provided
            if data_dict.get('authoritativeDefinitions'):
                self._process_semantic_links(db, created.id, data_dict, current_user)

            # Create team members if provided (v3.1.0: team can be object with members or deprecated array)
            team_raw = data_dict.get('team')
            team_data = self._normalize_team_data(team_raw)
            if team_data:
                self._create_team_members(db, created.id, team_data)
            self._create_team_metadata(db, created.id, team_raw)

            self._assign_tags_on_create(db, created.id, data_dict.get('tags'), current_user)

            db.commit()
            db.refresh(created)
            
            # Log to change log for timeline
            try:
                from src.controller.change_log_manager import change_log_manager
                change_log_manager.log_change_with_details(
                    db,
                    entity_type="data_contract",
                    entity_id=str(created.id),
                    action="CREATE",
                    username=current_user,
                    details={
                        "name": created.name,
                        "version": created.version,
                        "status": created.status,
                        "summary": f"Contract '{created.name}' created" + (f" by {current_user}" if current_user else ""),
                    },
                )
            except Exception as log_err:
                logger.warning(f"Failed to log change for contract creation: {log_err}")
            
            # Queue delivery for active modes
            self._queue_delivery(
                entity=created,
                change_type=DeliveryChangeType.CONTRACT_CREATE,
                user=current_user,
                background_tasks=background_tasks,
            )
            
            self._update_search_index(created, db)
            return created
            
        except ValueError:
            db.rollback()
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating contract with relations: {e}", exc_info=True)
            raise
    
    def update_contract_with_relations(
        self,
        db,
        contract_id: str,
        contract_data,
        current_user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
        gate_executions: Optional[List[Any]] = None,
    ) -> DataContractDb:
        """
        Update a contract with all nested relations. Manages transaction.
        
        Args:
            db: Database session
            contract_id: Contract UUID
            contract_data: Contract update data (Pydantic DataContractUpdate model or dict)
            current_user: Username of current user
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
            gate_executions: The executions of the before_update gates the update
                passed (``run_update_gates``): their tag steps' changes are written
                after the update's own tags, in the same commit
            
        Returns:
            Updated DataContractDb instance
            
        Raises:
            ValueError: If validation fails or contract not found
            Exception: If update fails
        """
        from src.controller.delivery_service import DeliveryChangeType
        try:
            # Support both Pydantic models and dicts
            if hasattr(contract_data, 'model_dump'):
                # Only include fields that were explicitly provided in the request
                data_dict = contract_data.model_dump(exclude_unset=True)
            else:
                data_dict = contract_data
            
            logger.info(f"[DEBUG MANAGER] update_contract_with_relations data_dict keys: {data_dict.keys()}")
            logger.info(f"[DEBUG MANAGER] owner_team_id in data_dict: {'owner_team_id' in data_dict}")
            logger.info(f"[DEBUG MANAGER] owner_team_id value: {data_dict.get('owner_team_id')}")
            
            db_obj = data_contract_repo.get(db, id=contract_id)
            if not db_obj:
                raise ValueError("Contract not found")

            # The status changes only through transition_status (change-status,
            # request-status-change, approve/reject), which runs the gates; an
            # update may only repeat it.
            check_status_unchanged(db_obj.status, data_dict.get('status'))
            check_api_version_change(db_obj.api_version, data_dict.get('apiVersion'))
            
            # Validate required fields
            if data_dict.get('name') is not None and (not data_dict['name'] or not data_dict['name'].strip()):
                raise ValueError("Contract name cannot be empty")
            
            # Extract tags (handled separately)
            tags_data = data_dict.get('tags')
            if isinstance(tags_data, list):
                # Refuse a list with an unreadable entry; applying the readable
                # subset would silently drop the others from the stored tags.
                for i, tag in enumerate(tags_data):
                    if not isinstance(tag, (str, dict)):
                        raise InvalidTagEntryError(i)
            if tags_data and self._tags_manager:
                self._tags_manager.check_assigned_values(
                    db, tags_data, entity_id=str(contract_id), entity_type="data_contract",
                )
            semantic_manager = None  # set when the update replaces the contract's links
            
            # Determine whether the caller supplied a domain assignment (multi-domain).
            from src.common import contract_domain_fields as dom

            domains_provided = any(
                data_dict.get(k) is not None
                for k in (*dom.DOMAIN_IDS_KEYS, *dom.PRIMARY_DOMAIN_KEYS,
                          *dom.LEGACY_DOMAIN_ID_KEYS, *dom.LEGACY_DOMAIN_NAME_KEYS)
            )
            lone_primary = (
                dom.sent_domain_field(data_dict, dom.PRIMARY_DOMAIN_KEYS) is not None
            ) and all(
                data_dict.get(k) is None
                for k in (*dom.DOMAIN_IDS_KEYS, *dom.LEGACY_DOMAIN_ID_KEYS,
                          *dom.LEGACY_DOMAIN_NAME_KEYS)
            )
            if lone_primary:
                # primaryDomainId alone moves the primary within the stored domains
                resolved_domain_ids, resolved_primary_domain_id = (
                    self._primary_within_stored_domains(db, contract_id, data_dict)
                )
            else:
                resolved_domain_ids, resolved_primary_domain_id = (
                    self._resolve_domain_assignment(db, data_dict)
                    if domains_provided else ([], None)
                )

            # Extract description fields from nested dict or flat keys
            description = data_dict.get('description')
            if isinstance(description, str):
                description = {"purpose": description}
            elif not isinstance(description, dict):
                description = None

            desc_usage = data_dict.get('descriptionUsage') or (description.get('usage') if description else None)
            desc_purpose = data_dict.get('descriptionPurpose') or (description.get('purpose') if description else None)
            desc_limitations = data_dict.get('descriptionLimitations') or (description.get('limitations') if description else None)

            # Build update payload
            update_payload = {}
            payload_map = {
                'name': data_dict.get('name'),
                'version': data_dict.get('version'),
                'status': data_dict.get('status'),
                'owner_team_id': data_dict.get('owner_team_id'),
                'project_id': data_dict.get('project_id'),
                'tenant': data_dict.get('tenant'),
                'data_product': data_dict.get('dataProduct'),
                'description_usage': desc_usage,
                'description_purpose': desc_purpose,
                'description_limitations': desc_limitations,
                'api_version': data_dict.get('apiVersion'),
                'kind': data_dict.get('kind'),
            }
            for k, v in payload_map.items():
                if v is not None:
                    update_payload[k] = v
            update_payload["updated_by"] = current_user
            
            logger.info(f"[DEBUG MANAGER] update_payload keys: {update_payload.keys()}")
            logger.info(f"[DEBUG MANAGER] update_payload owner_team_id: {update_payload.get('owner_team_id')}")
            logger.info(f"[DEBUG MANAGER] Full update_payload: {update_payload}")
            
            updated = data_contract_repo.update(db=db, db_obj=db_obj, obj_in=update_payload)

            # Replace domain assignments when the caller supplied any domain field.
            if domains_provided:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="data_contract", entity_id=updated.id,
                    domain_ids=resolved_domain_ids, primary_domain_id=resolved_primary_domain_id,
                    assigned_by=current_user,
                )

            logger.info(f"[DEBUG MANAGER] After update, db_obj.owner_team_id = {updated.owner_team_id}")
            
            # Measurements linked to the rules and columns this save may recreate
            # are linked again after it (#898)
            quality_links = None
            if (data_dict.get('contract_schema') is not None or data_dict.get('schema') is not None
                    or data_dict.get('qualityRules') is not None):
                from src.controller.quality_item_links import snapshot_links
                quality_links = snapshot_links(db, contract_id)

            # Handle schema objects if provided
            if data_dict.get('contract_schema') is not None or data_dict.get('schema') is not None:
                schema_data = data_dict.get('contract_schema') or data_dict.get('schema') or []

                # Build map of existing schemas by name so we can preserve
                # properties for schemas sent with an empty properties list
                # (the frontend lazy-loads properties and doesn't include them
                # in the contract-level payload).
                existing_schemas = {
                    s.name: s
                    for s in db.query(SchemaObjectDb).filter(
                        SchemaObjectDb.contract_id == contract_id
                    ).all()
                }
                incoming_names = set()
                schemas_to_create = []
                custom_property_ids = {}
                # The stored objects as the export writes them: what an editor
                # save leaves out is taken from here (utils/schema_editor_fields)
                stored_objects = {
                    o['name']: o for o in self.build_odcs_from_db(
                        db_obj, db, all_relationship_ids=True, rule_origins=True).get('schema', [])
                } if existing_schemas else {}

                for s in schema_data:
                    s_dict = s.model_dump() if hasattr(s, 'model_dump') else s
                    name = s_dict.get('name', '')
                    incoming_names.add(name)
                    props = s_dict.get('properties', [])

                    if name in existing_schemas and not props:
                        # Schema exists and payload has no properties → preserve
                        # existing DB row (and its properties); update metadata only.
                        existing = existing_schemas[name]
                        if s_dict.get('physicalName') or s_dict.get('physical_name'):
                            existing.physical_name = s_dict.get('physicalName') or s_dict.get('physical_name')
                        if s_dict.get('businessName'):
                            existing.business_name = s_dict['businessName']
                        if s_dict.get('physicalType'):
                            existing.physical_type = s_dict['physicalType']
                        if s_dict.get('description'):
                            existing.description = s_dict['description']
                        if s_dict.get('context') is not None:
                            # A sent context replaces the stored one; {} clears it
                            self._drop_schema_object_context(db, existing)
                            rows = self._build_context_rows(
                                s_dict['context'], 'schema_object', existing.id)
                            if rows:
                                db.add_all(rows)
                                db.flush()
                    else:
                        # New schema or schema with updated properties → recreate.
                        # Recreation cascade-deletes the schema-object context
                        # (ODCS v3.2.0). Preserve it across the edit when the
                        # payload doesn't carry its own context.
                        if name in existing_schemas:
                            custom_property_ids[name] = stable_ids_by_property(
                                db, existing_schemas[name].id
                            )
                            if name in stored_objects:
                                s_dict = keep_unsent_fields(s_dict, stored_objects[name])
                            # Recreation cascade-deletes the schema-object context;
                            # keep it when the payload doesn't carry one (None).
                            # An empty one ({}: the user cleared it) clears it.
                            existing = existing_schemas[name]
                            if s_dict.get('context') is None and getattr(existing, 'context', None):
                                preserved_ctx = self._build_context_dict(existing.context)
                                if preserved_ctx:
                                    s_dict['context'] = preserved_ctx
                            self._drop_schema_object_context(db, existing)
                            db.query(SchemaObjectDb).filter(
                                SchemaObjectDb.id == existing.id
                            ).delete()
                        schemas_to_create.append(s_dict)

                # Remove schemas no longer in the payload
                for name, existing in existing_schemas.items():
                    if name not in incoming_names:
                        self._drop_schema_object_context(db, existing)
                        db.query(SchemaObjectDb).filter(
                            SchemaObjectDb.id == existing.id
                        ).delete()

                if schemas_to_create:
                    from src.controller.semantic_links_manager import SemanticLinksManager
                    semantic_manager = SemanticLinksManager(db)
                    # Object-level quality kept from a recreated object is in
                    # its `quality`; `qualityRules` (below) still replaces it.
                    # Their semantic links are written in the update's commit
                    self._create_schema_objects(
                        db, contract_id, schemas_to_create, current_user,
                        custom_property_ids=custom_property_ids,
                        include_object_quality=True,
                        semantic_manager=semantic_manager, commit_links=False,
                    )
            
            # Handle contract-level context (ODCS v3.2.0) if provided: replace-all.
            # Only touched when the caller supplies `context`, so unrelated updates
            # never disturb previously-saved context.
            # An empty object (``{}``: the user cleared every field) stores none.
            if 'context' in data_dict and data_dict.get('context') is not None:
                from src.db_models.data_contracts import DataContractContextDb
                # Through the ORM, so its statements and constraints go too on any
                # engine (a bulk delete leaves them where the FK doesn't cascade)
                for stored_context in db.query(DataContractContextDb).filter(
                    DataContractContextDb.contract_id == contract_id
                ).all():
                    db.delete(stored_context)
                db.flush()
                self._create_contract_context(db, contract_id, data_dict.get('context'))

            # Handle quality rules if provided
            if data_dict.get('qualityRules') is not None:
                # Get all schema objects for this contract
                schema_objects = db.query(SchemaObjectDb).filter(
                    SchemaObjectDb.contract_id == contract_id
                ).all()
                
                if schema_objects:
                    # A list read from the API names each rule's target
                    # (`schema_object`, `property`): it is the contract's whole
                    # list, object- and column-level, and each rule goes back on
                    # its target with its row id. Any other list replaces only the
                    # OBJECT-level checks (property_id IS NULL): column checks are
                    # then owned by the schema recreation path above, and deleting
                    # them here would drop the column rules just persisted from
                    # the same save.
                    rules = [r if isinstance(r, dict) else r.model_dump() for r in data_dict['qualityRules']]
                    # An empty list (the page deleted its last rule) clears them all.
                    targeted = (data_dict.get('schema') is None and data_dict.get('contract_schema') is None
                                and (not rules or any(r.get('schema_object') or r.get('property') for r in rules)))
                    previous: Dict[str, str] = {}
                    replaced_ids: Dict[str, tuple] = {}
                    property_names = {p.id: p.name for p in db.query(SchemaPropertyDb.id, SchemaPropertyDb.name)
                                      .join(SchemaObjectDb, SchemaPropertyDb.object_id == SchemaObjectDb.id)
                                      .filter(SchemaObjectDb.contract_id == contract_id)} if targeted else {}
                    for schema_obj in schema_objects:
                        replaced = db.query(DataQualityCheckDb).filter(
                            DataQualityCheckDb.object_id == schema_obj.id,
                        )
                        if not targeted:
                            replaced = replaced.filter(DataQualityCheckDb.property_id.is_(None))
                        for check in replaced:
                            # where it was: kept when the rule comes back to the same names
                            replaced_ids[check.id] = (schema_obj.name, property_names.get(check.property_id),
                                                      check.object_id, check.property_id)
                            if check.implementation is not None:
                                # unnamed (or same-named) checks under their row id:
                                # matched by the implementation they show
                                key = check.name if check.name and check.name not in previous \
                                    else f'\0{check.id}'
                                previous[key] = check.implementation
                        replaced.delete()

                    if rules:
                        self._create_quality_checks(
                            db, contract_id, rules, previous=previous,
                            targeted=targeted, reusable_ids=replaced_ids)
            
            # Handle team members if provided (v3.1.0: team can be object with members or deprecated array)
            if data_dict.get('team') is not None:
                from src.db_models.data_contracts import DataContractTeamDb, DataContractTeamMetadataDb
                # Remove existing team members and metadata
                db.query(DataContractTeamDb).filter(
                    DataContractTeamDb.contract_id == contract_id
                ).delete()
                db.query(DataContractTeamMetadataDb).filter(
                    DataContractTeamMetadataDb.contract_id == contract_id
                ).delete()
                
                # Add new team members and metadata
                team_raw = data_dict['team']
                team_data = self._normalize_team_data(team_raw)
                if team_data:
                    self._create_team_members(db, contract_id, team_data)
                self._create_team_metadata(db, contract_id, team_raw)
            
            # Handle tags if provided and tags_manager is available
            if tags_data is not None and self._tags_manager:
                from src.models.tags import AssignedTagCreate
                try:
                    # Convert tags to AssignedTagCreate objects
                    tag_creates = []
                    for tag in tags_data:
                        if isinstance(tag, str):
                            tag_creates.append(AssignedTagCreate(tag_fqn=tag))
                        elif isinstance(tag, dict):
                            tag_creates.append(AssignedTagCreate(**tag))
                    
                    # An explicit [] removes every tag (#1435); a list whose entries
                    # couldn't be read keeps the current ones, as for products.
                    if tags_data and not tag_creates:
                        logger.warning("No readable tag in the update of contract %s; its tags are kept", contract_id)
                    else:
                        # Set tags for the contract entity inside a savepoint: a failed
                        # write is rolled back on its own and the update's transaction stays usable.
                        with db.begin_nested():
                            self._tags_manager.set_tags_for_entity(
                                db,
                                entity_id=contract_id,
                                entity_type="data_contract",
                                tags=tag_creates,
                                user_email=current_user,
                                commit=False,
                            )
                        logger.info(f"Successfully updated {len(tag_creates)} tags for contract {contract_id}")
                except Exception as e:
                    logger.error(f"Failed to update tags for contract {contract_id}: {e}")
                    if gate_executions:
                        # The before_update gates passed on this tag list as written:
                        # saving the update with the old tags would bypass them
                        from src.common.workflow_executor import UpdateGateTagListWriteError
                        raise UpdateGateTagListWriteError(contract_id) from e
                    # Without gates, don't fail the entire update if tags fail
                    logger.warning(
                        "Contract %s keeps its previous tags: the update's %d tag(s) "
                        "weren't written", contract_id, len(tags_data),
                    )
            
            # Servers (the contract page sends the whole list): replace them,
            # keeping the ODCS id, roles and custom properties of a server the
            # payload names without them (the server form doesn't edit those)
            servers_data = self._servers_payload(contract_data, data_dict)
            if servers_data is not None:
                keep_unsent_server_fields(servers_data, list(updated.servers))
                updated.servers.clear()
                db.flush()
                self._create_servers(db, contract_id, servers_data)

            # SLA: ODCS slaProperties replace all of them; the SLA form's four
            # values are SLA properties of their own (see utils/contract_sla.py)
            if data_dict.get('slaProperties') is not None:
                from src.db_models.data_contracts import DataContractSlaPropertyDb
                check_sla_values(data_dict['slaProperties'])  # before the rows go
                db.query(DataContractSlaPropertyDb).filter(
                    DataContractSlaPropertyDb.contract_id == contract_id
                ).delete(synchronize_session=False)
                self._create_sla_properties(db, contract_id, data_dict['slaProperties'])
            if 'sla' in data_dict:
                from src.utils.contract_sla import apply_legacy_sla
                db.flush()  # the form's values replace the rows just added (no autoflush)
                apply_legacy_sla(db, contract_id, data_dict['sla'],
                                 data_dict.get('slaProperties'))
            if 'slaDefaultElement' in data_dict:
                updated.sla_default_element = data_dict['slaDefaultElement']

            # Handle custom properties if provided
            if data_dict.get('customProperties') is not None:
                from src.db_models.data_contracts import DataContractCustomPropertyDb
                existing = db.query(DataContractCustomPropertyDb).filter(
                    DataContractCustomPropertyDb.contract_id == contract_id
                )
                previous = {cp.property: (cp.stable_id, cp.value) for cp in existing}
                # Remove existing custom properties
                existing.delete()

                # Add new custom properties (handles both ODCS array and legacy dict formats)
                if data_dict['customProperties']:
                    self._create_custom_properties(
                        db, contract_id, data_dict['customProperties'],
                        previous=previous)
            
            # The tag changes of the before_update gates' tag steps, on top of the
            # update's tags (as the gates saw them) and in its commit; a failed
            # write refuses the update (UpdateGateTagWriteError)
            if gate_executions:
                from src.common.workflow_executor import apply_deferred_tag_writes
                apply_deferred_tag_writes(db, gate_executions, current_user)

            # Handle contract-level semantic links if provided, in the update's
            # commit (their graph changes once it committed)
            if data_dict.get('authoritativeDefinitions') is not None:
                from src.controller.semantic_links_manager import SemanticLinksManager
                semantic_manager = semantic_manager or SemanticLinksManager(db)
                
                # Remove existing contract-level semantic links
                existing_links = semantic_manager.list_for_entity(entity_id=contract_id, entity_type='data_contract')
                for link in existing_links:
                    semantic_manager.remove(link.id, removed_by=current_user, commit=False)
                
                # Process new semantic links
                if data_dict['authoritativeDefinitions']:
                    self._process_semantic_links(
                        db, contract_id, data_dict, current_user,
                        semantic_manager=semantic_manager, commit=False,
                    )

            if quality_links:
                from src.controller.quality_item_links import restore_links
                restore_links(db, contract_id, quality_links)

            db.commit()
            if semantic_manager is not None:
                semantic_manager.apply_graph_changes()
            db.refresh(updated)
            
            # Log to change log for timeline
            try:
                from src.controller.change_log_manager import change_log_manager
                change_log_manager.log_change_with_details(
                    db,
                    entity_type="data_contract",
                    entity_id=str(updated.id),
                    action="UPDATE",
                    username=current_user,
                    details={
                        "name": updated.name,
                        "version": updated.version,
                        "status": updated.status,
                        "summary": f"Contract '{updated.name}' updated" + (f" by {current_user}" if current_user else ""),
                    },
                )
            except Exception as log_err:
                logger.warning(f"Failed to log change for contract update: {log_err}")
            
            # Queue delivery for active modes
            self._queue_delivery(
                entity=updated,
                change_type=DeliveryChangeType.CONTRACT_UPDATE,
                user=current_user,
                background_tasks=background_tasks,
            )
            
            self._update_search_index(updated, db)
            return updated
            
        except ValueError:
            db.rollback()
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating contract with relations: {e}", exc_info=True)
            raise
    
    def delete_contract_from_db(
        self,
        db,
        contract_id: str,
        current_user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
    ) -> bool:
        """
        Delete a contract from the database with change logging.
        
        Args:
            db: Database session
            contract_id: ID of the contract to delete
            current_user: Username of the user performing the deletion
            
        Returns:
            True if deletion was successful
            
        Raises:
            ValueError: If contract not found
        """
        from src.repositories.data_contracts_repository import data_contract_repo
        
        # Get contract info before deletion for logging
        db_obj = data_contract_repo.get(db, id=contract_id)
        if not db_obj:
            raise ValueError(f"Contract {contract_id} not found")
        
        contract_name = db_obj.name

        # Its Git file name, read while the contract is there
        delivery_snapshot = self._delivery_snapshot(db_obj)

        # Remove domain assignments, then perform deletion
        entity_domain_repo.remove_all_for_entity(db, entity_type="data_contract", entity_id=contract_id)
        removed = remove_entity_data(db, entity_type="data_contract", entity_id=contract_id, user=current_user)
        data_contract_repo.remove(db=db, id=contract_id)

        # The file goes once the delete is committed
        from src.controller.delivery_service import DeliveryChangeType
        self._queue_delivery(
            entity=delivery_snapshot, change_type=DeliveryChangeType.CONTRACT_DELETE,
            user=current_user, db=db, background_tasks=background_tasks,
        )
        
        # Log to change log for timeline
        try:
            from src.controller.change_log_manager import change_log_manager
            change_log_manager.log_change_with_details(
                db,
                entity_type="data_contract",
                entity_id=contract_id,
                action="DELETE",
                username=current_user,
                details={
                    "name": contract_name,
                    "summary": f"Contract '{contract_name}' deleted" + (f" by {current_user}" if current_user else ""),
                    "removed": removed,
                },
            )
        except Exception as log_err:
            logger.warning(f"Failed to log change for contract deletion: {log_err}")
        
        self._notify_index_remove(f"contract::{contract_id}")
        return True
    
    def parse_uploaded_file(self, file_content: str, filename: str, content_type: str) -> dict:
        """
        Parse uploaded file content into ODCS dictionary.
        
        Args:
            file_content: File content as string
            filename: Original filename
            content_type: MIME content type
            
        Returns:
            Parsed ODCS dictionary
            
        Raises:
            ValueError: If file cannot be parsed
        """
        # Determine format from content type or extension
        format = 'json'  # default
        if content_type == 'application/x-yaml' or filename.endswith(('.yaml', '.yml')):
            format = 'yaml'
        elif content_type and content_type.startswith('text/'):
            format = 'text'
        
        # Parse structured content (JSON/YAML) or handle text
        parsed: dict | None = None
        try:
            if format == 'yaml':
                parsed = yaml.safe_load(file_content) or None
            elif format == 'json':
                parsed = json.loads(file_content) or None
            elif format == 'text':
                # For text format, create a minimal structure
                parsed = {
                    "name": filename.replace('.txt', '').replace('.', '_'),
                    "version": "1.0.0",
                    "status": "draft",
                    "description": {
                        "purpose": file_content[:500] + "..." if len(file_content) > 500 else file_content
                    }
                }
        except Exception:
            # If parsing fails, treat as text
            parsed = {
                "name": filename.replace('.', '_'),
                "version": "1.0.0",
                "status": "draft",
                "description": {
                    "purpose": file_content[:500] + "..." if len(file_content) > 500 else file_content
                }
            }
        
        if not isinstance(parsed, dict):
            raise ValueError("Could not parse uploaded file")
        
        return parsed
    
    def validate_odcs(self, parsed: dict, strict: bool = False) -> List[str]:
        """
        Validate parsed contract against ODCS schema.
        
        Args:
            parsed: Parsed ODCS dictionary
            strict: If True, raise exception on validation errors
            
        Returns:
            List of validation warning messages (empty if valid)
            
        Raises:
            ValueError: If strict=True and validation fails
        """
        warnings = []
        
        try:
            from src.common.odcs_validation import validate_odcs_contract, ODCSValidationError
            
            try:
                validate_odcs_contract(parsed, strict=False)
                logger.info("Contract passes ODCS validation")
            except ODCSValidationError as e:
                # Log validation errors but don't block creation for flexibility
                warning_msg = f"Contract does not fully comply with ODCS specification: {e.message}"
                logger.warning(warning_msg)
                warnings.append(warning_msg)
                
                if e.validation_errors:
                    for error in e.validation_errors[:5]:  # First 5 errors
                        error_msg = f"ODCS validation: {error}"
                        logger.warning(error_msg)
                        warnings.append(error_msg)
                
                if strict:
                    raise ValueError(f"ODCS validation failed: {e.message}")
        except ImportError:
            warnings.append("ODCS validator not available, skipping validation")
        except Exception as e:
            warnings.append(f"ODCS validation error: {str(e)}")
        
        return warnings
    
    def create_from_upload(
        self,
        db,
        parsed_odcs: dict,
        current_user: Optional[str] = None,
        create_missing_domains: bool = False,
        adopt_ids: bool = True,
        import_links: Optional[ImportLinks] = None,
        lifecycle_stage_group_id: Optional[str] = None,
        owner_restorer: Optional[OwnerRestorer] = None,
    ) -> DataContractDb:
        """
        Create a contract from uploaded ODCS file. Manages transaction.

        Args:
            db: Database session
            parsed_odcs: Parsed ODCS dictionary
            current_user: Username of current user
            create_missing_domains: When True, auto-create by name any domain that
                doesn't resolve (the opt-in "Create missing domains" import toggle, #851).
            owner_restorer: whether the importer may assign the business owners
                an Ontos export wrote (``ontosOwners``), and their audit; without
                it they stay a custom property.
            import_links: Replacement links of the batch import
                (``create_contracts_from_files``, which links a replacement
                imported later and notes one that isn't in the target).

        Returns:
            Created DataContractDb instance

        Raises:
            ValueError: If validation fails
            Exception: If creation fails
        """
        audits_before = len(owner_restorer.restored) if owner_restorer else 0
        try:
            # Extract core contract fields with robust fallbacks
            name_val = (
                parsed_odcs.get('name') or
                parsed_odcs.get('dataProduct') or
                parsed_odcs.get('id') or
                'uploaded_contract'
            )
            version_val = parsed_odcs.get('version', '1.0.0')
            group_id, status_val = lifecycle_service.stage_for_new(
                db, 'data_contract', lifecycle_stage_group_id, parsed_odcs.get('status'),
            )
            owner_val = parsed_odcs.get('owner') or current_user or 'system'
            kind_val = parsed_odcs.get('kind', 'DataContract')
            # The ODCS spelling ('3.0.2' -> 'v3.0.2'). A value outside the ODCS versions is
            # refused (a failed import item with its code), as on every create path
            api_version_val = checked_api_version(
                parsed_odcs.get('apiVersion') or parsed_odcs.get('api_version')
                or odcs_versions.DEFAULT_ODCS_VERSION
            )
            
            # Extract description fields
            description = parsed_odcs.get('description', {})
            if isinstance(description, str):
                description = {"purpose": description}
            elif not isinstance(description, dict):
                description = {}

            # v3.1.0 also allows authoritativeDefinitions inside `description` (the export
            # writes them there): they are contract-level definitions too
            desc_auth_defs = description.get('authoritativeDefinitions')
            if isinstance(desc_auth_defs, list) and desc_auth_defs:
                root_auth_defs = parsed_odcs.get('authoritativeDefinitions')
                root_auth_defs = list(root_auth_defs) if isinstance(root_auth_defs, list) else []
                known = {
                    (d.get('url'), d.get('type')) for d in root_auth_defs if isinstance(d, dict)
                }
                root_auth_defs += [
                    d for d in desc_auth_defs
                    if isinstance(d, dict) and (d.get('url'), d.get('type')) not in known
                ]
                parsed_odcs['authoritativeDefinitions'] = root_auth_defs

            # Reconcile the domain assignment from the parsed payload: best-effort ID→name
            # (authoritative ontosDomainId key first, then legacy keys, then the standard
            # `domain` name). No match → unassigned unless create_missing_domains is set (#851).
            import_domain_ids, import_primary_domain_id = domain_export_adapter.parse_odcs(
                parsed_odcs, db, create_missing=create_missing_domains, created_by=current_user,
            )
            # Always preserve the raw incoming domain string(s) as provenance so the original
            # is never lost (and a later export can surface it via ontosOriginalDomain).
            original_domains = domain_export_adapter.extract_original_domain_strings(parsed_odcs)
            if original_domains:
                cprops = parsed_odcs.get('customProperties')
                if not isinstance(cprops, list):
                    cprops = [] if cprops is None else cprops
                if isinstance(cprops, list):
                    cprops = [
                        c for c in cprops
                        if not (isinstance(c, dict) and c.get('property') == ONTOS_ORIGINAL_DOMAIN_PROPERTY)
                    ]
                    cprops.append({"property": ONTOS_ORIGINAL_DOMAIN_PROPERTY, "value": original_domains})
                    parsed_odcs['customProperties'] = cprops

            # The owner team an Ontos export wrote (ontosOwnerTeam), else the
            # owner as a team name
            owner_team_id = (
                pop_owner_team(db, parsed_odcs) or self._resolve_team_name_to_id(db, owner_val)
            )
            # The business owners an Ontos export wrote (ontosOwners) whose role exists
            restored_owners = take_owners(db, parsed_odcs, owner_restorer)

            # Mirror the create() path (see there for the full rationale): a
            # draft contract with no owning team would otherwise be invisible to
            # its own uploader under the PRD #442 role-aware visibility filter,
            # because the family is "elevated" only for the draft_owner or
            # owner_team members. Stamp the uploader as the personal-draft owner
            # so they can find the contract they just uploaded. Team-owned drafts
            # are team-visible from the start, so draft_owner_id stays unset
            # there; it is cleared again on the draft->proposed transition.
            draft_owner_id_val = (
                current_user
                if _is_draft_stage(db, group_id, status_val) and not owner_team_id
                else None
            )

            # Preserve original external ID (e.g. URN) as a custom property
            original_id = parsed_odcs.get('id')
            if original_id and isinstance(original_id, str):
                # ontosOriginalId (#853) records the source id verbatim; legacy sourceId is
                # also written for non-UUID ids during the transition.
                _upsert_custom_property(parsed_odcs, ONTOS_ORIGINAL_ID_PROPERTY, original_id)
                if not _is_valid_uuid(original_id):
                    _upsert_custom_property(parsed_odcs, SOURCE_ID_PROPERTY, original_id)

            # Adopt a valid, non-colliding UUID from the payload as the primary key (#853)
            # so YAML-expressed cross-entity links survive import; else auto-generate.
            # Canonicalize before lookup and storage so an upper/braced/urn spelling
            # cannot bypass the duplicate check and create a second identity for the
            # same logical UUID (#853 review item 2).
            adopted_id = None
            canon_id = _canonical_uuid(original_id) if isinstance(original_id, str) else None
            if (
                adopt_ids
                and canon_id is not None
                and data_contract_repo.get(db, canon_id) is None
            ):
                adopted_id = canon_id

            # Create main contract record (adopt the file id when eligible, else default UUID).
            db_obj = DataContractDb(
                **({"id": adopted_id} if adopted_id else {}),
                name=name_val,
                version=version_val,
                status=status_val,
                lifecycle_stage_group_id=group_id,
                owner_team_id=owner_team_id,
                kind=kind_val,
                api_version=api_version_val,
                draft_owner_id=draft_owner_id_val,
                tenant=parsed_odcs.get('tenant'),
                # Store dataProduct from imported ODCS for reference, but actual linkage is via Output Ports
                data_product=parsed_odcs.get('dataProduct') or parsed_odcs.get('data_product'),
                description_usage=description.get('usage'),
                description_purpose=description.get('purpose'),
                description_limitations=description.get('limitations'),
                sla_default_element=parsed_odcs.get('slaDefaultElement'),
                contract_created_ts=datetime.fromisoformat(parsed_odcs.get('contractCreatedTs').replace('Z', '+00:00')) if parsed_odcs.get('contractCreatedTs') else None,
                created_by=current_user,
                updated_by=current_user,
            )
            created = data_contract_repo.create(db=db, obj_in=db_obj)

            # Assign imported domains via the junction table.
            if import_domain_ids:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="data_contract", entity_id=created.id,
                    domain_ids=import_domain_ids, primary_domain_id=import_primary_domain_id,
                    assigned_by=current_user,
                )

            # Parse and create schema objects if present
            # Accept both ODCS standard 'schema' and Pydantic field name 'contract_schema'
            schema_data = parsed_odcs.get('schema') or parsed_odcs.get('contract_schema', [])
            if isinstance(schema_data, list) and schema_data:
                self._create_schema_objects(
                    db, created.id, schema_data, current_user, include_object_quality=True,
                    from_document=True,
                )
            
            # Create team members and metadata if present (v3.1.0: team can be object or deprecated array)
            team_raw = parsed_odcs.get('team')
            team_data = self._without_restored_owners(
                self._normalize_team_data(team_raw), restored_owners)
            if team_data:
                self._create_team_members(db, created.id, team_data)
            self._create_team_metadata(db, created.id, team_raw)
            restore_owners(db, 'data_contract', created.id, restored_owners, owner_restorer,
                           current_user)
            
            # Create support channels if present
            support_data = parsed_odcs.get('support', [])
            if isinstance(support_data, list) and support_data:
                self._create_support_channels(db, created.id, support_data)
            
            # Create pricing if present
            price_data = parsed_odcs.get('price', {})
            if isinstance(price_data, dict) and price_data:
                self._create_pricing(db, created.id, price_data)
            
            # Create custom properties if present (handles both ODCS array and legacy dict formats)
            custom_props = parsed_odcs.get('customProperties') or parsed_odcs.get('custom_properties')
            lifecycle_columns: Dict[str, Any] = {}
            if custom_props:
                lifecycle_columns = self._create_custom_properties(
                    db, created.id, custom_props, apply_lifecycle=True,
                    import_links=import_links, source_id=original_id,
                )
            
            # Create SLA properties if present
            sla_properties_data = parsed_odcs.get('slaProperties', [])
            if isinstance(sla_properties_data, list) and sla_properties_data:
                self._create_sla_properties(db, created.id, sla_properties_data)
            
            # Create contract-level authoritative definitions if present
            auth_defs_data = parsed_odcs.get('authoritativeDefinitions', [])
            if isinstance(auth_defs_data, list) and auth_defs_data:
                self._create_contract_authoritative_definitions(db, created.id, auth_defs_data)

            # Create contract-level context if present (ODCS v3.2.0)
            context_payload = parsed_odcs.get('context')
            if context_payload:
                self._create_contract_context(db, created.id, context_payload)
            
            # Create servers if present
            servers_data = parsed_odcs.get('servers', [])
            if isinstance(servers_data, list) and servers_data:
                self._create_servers(db, created.id, servers_data)
            
            # Create tags if present: the ODCS tag rows (read by the ODCS export)
            # and the tag assignments the contract page shows (#1484)
            tags = parsed_odcs.get('tags', [])
            if isinstance(tags, list) and tags:
                self._create_tags(db, created.id, tags)
                self._assign_tags_on_create(db, created.id, tags, current_user)
            
            # Create roles if present
            roles = parsed_odcs.get('roles', [])
            if isinstance(roles, list) and roles:
                self._create_roles(db, created.id, roles)
            
            # Handle top-level quality rules (legacy format)
            quality_rules_data = parsed_odcs.get('qualityRules', [])
            if isinstance(quality_rules_data, list) and quality_rules_data:
                self._create_legacy_quality_rules(db, created.id, quality_rules_data)
            
            # Process all semantic assignments from authoritativeDefinitions
            from src.controller.semantic_links_manager import SemanticLinksManager
            from src.utils.semantic_helpers import process_all_semantic_links_from_odcs
            
            semantic_manager = SemanticLinksManager(db)
            total_semantic_links = process_all_semantic_links_from_odcs(
                semantic_manager=semantic_manager,
                contract_id=created.id,
                parsed_odcs=parsed_odcs,
                created_by=current_user
            )
            
            if total_semantic_links > 0:
                logger.info(f"Processed {total_semantic_links} semantic links during upload for contract {created.id}")
            
            db.commit()
            db.refresh(created)
            audit_restored(owner_restorer)
            if import_links is not None:
                import_links.record(original_id, created.id)

            # Log to change log for timeline, with the imported lifecycle fields
            try:
                from src.controller.change_log_manager import change_log_manager
                change_log_manager.log_change_with_details(
                    db,
                    entity_type="data_contract",
                    entity_id=str(created.id),
                    action="CREATE",
                    username=current_user,
                    details={
                        "name": created.name,
                        "version": created.version,
                        "status": created.status,
                        "summary": f"Contract '{created.name}' imported"
                                   + (f" by {current_user}" if current_user else ""),
                        **{
                            column: value.isoformat() if hasattr(value, 'isoformat') else value
                            for column, value in lifecycle_columns.items()
                        },
                    },
                )
            except Exception as log_err:
                logger.warning(f"Failed to log change for contract import: {log_err}")

            db.refresh(created)  # the change log commit expired it
            self._update_search_index(created, db)
            return created
            
        except ValueError:
            db.rollback()
            self._drop_unsaved_owner_audits(owner_restorer, audits_before)
            raise
        except Exception as e:
            db.rollback()
            self._drop_unsaved_owner_audits(owner_restorer, audits_before)
            logger.error(f"Error creating contract from upload: {e}", exc_info=True)
            raise

    @staticmethod
    def _drop_unsaved_owner_audits(owner_restorer, audits_before: int) -> None:
        """Forget the owner audits of an import that rolled back (a batch shares
        one restorer, and the next committed file would log them.)"""
        if owner_restorer is not None:
            del owner_restorer.restored[audits_before:]

    def parse_uploaded_entities(
        self, file_content: str, filename: str, content_type: str
    ) -> List[dict]:
        """Parse an uploaded file into a list of ODCS entity dicts.

        Parity with the products path (`upload_products_batch`): a file may hold a
        single ODCS object or a top-level array of them. A dict yields ``[dict]``;
        a list is returned as-is.

        Only structured ODCS files (``.yaml``/``.yml``/``.json``) are accepted. We
        deliberately do NOT fabricate a contract from free-form text — there is no
        meaningful mapping from arbitrary prose (e.g. a README) to an ODCS entity,
        and doing so previously produced junk contracts. An unsupported extension or
        a non-structured payload raises ``ValueError``, which the batch importer
        records as a failed item.
        """
        name = (filename or '').lower()
        if name.endswith(('.yaml', '.yml')):
            fmt = 'yaml'
        elif name.endswith('.json'):
            fmt = 'json'
        elif content_type == 'application/x-yaml':
            fmt = 'yaml'
        elif content_type and 'json' in content_type:
            fmt = 'json'
        else:
            raise ValueError(
                f"Unsupported file type: {filename}. "
                "Expected an ODCS Data Contract as .yaml, .yml, or .json."
            )

        try:
            parsed = yaml.safe_load(file_content) if fmt == 'yaml' else json.loads(file_content)
        except yaml.YAMLError as e:
            raise UnparseableImportFile(f"Invalid YAML: {e}")
        except json.JSONDecodeError as e:
            raise UnparseableImportFile(f"Invalid JSON: {e}")

        if isinstance(parsed, list):
            return [item for item in parsed]
        if isinstance(parsed, dict):
            return [parsed]
        raise ValueError("File must contain an ODCS object or an array of ODCS objects.")

    @staticmethod
    def _import_replacement_entries(parsed_files):
        """``(id, ontosReplacedBy)`` of every contract in the parsed import files,
        for ``ImportLinks.plan``; files that didn't parse are left out (the
        import reports them)."""
        entries = []
        for _filename, entities, _error in parsed_files:
            for entity in entities or []:
                if isinstance(entity, dict):
                    entries.append((
                        entity.get('id'),
                        peek_lifecycle_replacement(
                            entity.get('customProperties') or entity.get('custom_properties')
                        ),
                    ))
        return entries

    def create_contracts_from_files(
        self,
        db,
        files: List[tuple],
        current_user: Optional[str] = None,
        create_missing_domains: bool = False,
        adopt_ids: bool = True,
        on_duplicate: str = "skip",
        reveal_dup_detail: bool = False,
        owner_restorer: Optional[OwnerRestorer] = None,
    ) -> BatchImportResult:
        """Import ODCS contracts from one or more uploaded files.

        Args:
            db: Database session.
            files: List of ``(filename, content_text, content_type)`` tuples. Each
                file may contain a single ODCS object or an array of them.
            current_user: Username of the uploader.
            create_missing_domains: opt-in "Create missing domains" import toggle (#851),
                applied per-upload to every entity in the batch.
            adopt_ids: "Adopt IDs from file" toggle (#853, default on). A valid, non-colliding
                UUID is adopted as the primary key; otherwise a fresh UUID is generated.
            on_duplicate: what to do when the payload id is a valid UUID that already exists —
                "skip" (default, recorded as skipped) or "new" (import as a new copy with a
                fresh UUID). Import stays create-only either way.

        Returns:
            A :class:`BatchImportResult`. Per-entity failures are captured as failed
            items; one bad entity never aborts the batch (each contract commits in
            its own transaction inside `create_from_upload`).
        """
        result = BatchImportResult()
        # Each file is parsed once: the replacement links of the whole import
        # are planned before any contract is created
        parsed_files = []
        for filename, content_text, content_type in files:
            try:
                parsed_files.append((
                    filename,
                    self.parse_uploaded_entities(content_text, filename, content_type),
                    None,
                ))
            except Exception as e:  # a parser error, or a file type or shape the import refuses
                parsed_files.append((filename, None, e))
        links = ImportLinks('data_contract')
        links.plan(self._import_replacement_entries(parsed_files))
        index = 0
        for filename, entities, parse_error in parsed_files:
            if isinstance(parse_error, UnparseableImportFile):
                # The parser's text stays in the log: it can't be translated
                logger.warning(
                    "Could not parse uploaded contract file %s: %s", filename, parse_error,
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
                    message=f"Could not parse file: {parse_error}",
                ))
                index += 1
                continue

            if not entities:
                result.add(ImportItemResult(
                    index=index, source_file=filename, status="failed",
                    message="File contained no contract entities",
                    code="file_empty", params={"expectedKind": "DataContract"},
                ))
                index += 1
                continue

            for entity in entities:
                source_id = entity.get('id') if isinstance(entity, dict) else None
                if not isinstance(entity, dict):
                    result.add(ImportItemResult(
                        index=index, source_file=filename, status="failed",
                        message="Entity is not an object/mapping", code="entity_not_mapping",
                    ))
                    index += 1
                    continue
                # Only import a recognizable ODCS Data Contract. An ODPS product is
                # routed to the right page; anything unrecognizable is skipped rather
                # than fabricated into a junk contract. Runs before dup-check so a
                # wrong-kind payload is never resolved against the contracts table.
                entity_kind = classify_import_entity(entity)
                if entity_kind != "contract":
                    if entity_kind == "product":
                        skip_msg = (
                            f"Skipped: this is an {describe_import_entity(entity)} "
                            "(kind: DataProduct), not a Data Contract. "
                            "Import it from the Data Products page."
                        )
                        skip_code = {"code": "wrong_entity_kind", "params": {"kind": "DataProduct"}}
                    else:
                        skip_msg = (
                            "Skipped: not a recognizable ODCS Data Contract "
                            "(expected kind: DataContract or a contract schema)."
                        )
                        skip_code = {"code": "not_recognized", "params": {"expectedKind": "DataContract"}}
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=entity.get('name'), status="skipped", message=skip_msg,
                        **skip_code,
                    ))
                    index += 1
                    continue
                # Duplicate-id handling (#853): a valid UUID already present is either
                # skipped (default) or imported as a new copy with a fresh UUID.
                # Canonicalize the source id so case/braced/urn/hyphenless spellings
                # cannot bypass the dup check (#853 review item 2).
                canon_source = _canonical_uuid(source_id) if isinstance(source_id, str) else None
                dup = bool(canon_source and data_contract_repo.get(db, canon_source) is not None)
                if dup and on_duplicate == "skip":
                    # Don't surface the existing row's id/name to a caller who can't
                    # read it — otherwise the skipped-dup message becomes an
                    # existence oracle (#853 review item 5).
                    if reveal_dup_detail:
                        result.add(ImportItemResult(
                            index=index, source_file=filename, source_id=source_id,
                            entity_id=canon_source, name=entity.get('name'), status="skipped",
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
                try:
                    # A status Ontos doesn't have is imported as draft, with a note
                    # The stage and group the file carries (ontosLifecycleStage /
                    # ontosLifecycleStageGroup), else its status mapped by category
                    group_id, status_value, status_note = lifecycle_service.imported_status(
                        db, 'data_contract', entity.get('status'),
                        entity.get('customProperties'),
                    )
                    entity = {**entity, 'status': status_value}
                    created = self.create_from_upload(
                        db=db, parsed_odcs=entity, current_user=current_user,
                        create_missing_domains=create_missing_domains,
                        adopt_ids=adopt_ids and not dup,
                        import_links=links,
                        lifecycle_stage_group_id=group_id,
                        owner_restorer=owner_restorer,
                    )
                    item = ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        entity_id=created.id, name=created.name, status="created",
                        **(status_note or {}),
                    )
                    _note_unexported_features(item, entity, created.api_version)
                    result.add(item)
                except ImportedLifecycleError as e:
                    # The app's own message, naming the lifecycle property
                    logger.warning(
                        "Failed to import contract at batch index %d (file %s): %s",
                        index, filename, e,
                    )
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=entity.get('name'), status="failed", message=str(e),
                        code=e.code, params=e.params,
                    ))
                except CodedValueError as e:
                    # The app's own refusal (e.g. ``certified`` as a status):
                    # its English message is safe to show, and its code lets
                    # the UI translate it.
                    logger.info(
                        "Refused contract at batch index %d (file %s): %s", index, filename, e,
                    )
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=entity.get('name'), status="failed",
                        message=str(e), code=e.code, params=e.params or None,
                    ))
                except Exception as e:
                    # Log full detail (may carry SQL/internal text); keep the
                    # client-facing per-item message generic.
                    logger.warning(
                        "Failed to import contract at batch index %d (file %s): %s",
                        index, filename, e, exc_info=True,
                    )
                    result.add(ImportItemResult(
                        index=index, source_file=filename, source_id=source_id,
                        name=entity.get('name'), status="failed",
                        message="Could not import this contract. See server logs for details.",
                        code="import_failed", params={"expectedKind": "DataContract"},
                    ))
                index += 1

        add_import_notes(result, links.finish(db, username=current_user))
        db.commit()
        logger.info(
            "Contract batch import complete: %d created, %d skipped, %d failed (%d total)",
            result.created, result.skipped, result.failed, result.total,
        )
        return result

    # --- Nested Resource CRUD Methods ---
    
    def create_custom_property(
        self, 
        db, 
        contract_id: str, 
        property_data: dict
    ) -> DataContractCustomPropertyDb:
        """
        Create custom property for a contract. Validates contract exists. Manages transaction.
        
        Args:
            db: Database session
            contract_id: Contract UUID
            property_data: Property data dict with 'property' and 'value'
            
        Returns:
            Created DataContractCustomPropertyDb instance
            
        Raises:
            ValueError: If contract not found or validation fails
        """
        from src.repositories.data_contracts_repository import custom_property_repo
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            new_prop = custom_property_repo.create_property(
                db=db, 
                contract_id=contract_id, 
                property=property_data.get('property'), 
                value=property_data.get('value')
            )
            db.commit()
            db.refresh(new_prop)
            return new_prop
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating custom property: {e}", exc_info=True)
            raise
    
    def update_custom_property(
        self,
        db,
        contract_id: str,
        property_id: str,
        property_data: dict
    ) -> DataContractCustomPropertyDb:
        """
        Update custom property. Validates contract and property exist. Manages transaction.
        
        Args:
            db: Database session
            contract_id: Contract UUID
            property_id: Property UUID
            property_data: Property data dict
            
        Returns:
            Updated DataContractCustomPropertyDb instance
            
        Raises:
            ValueError: If contract or property not found
        """
        from src.repositories.data_contracts_repository import custom_property_repo
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            updated_prop = custom_property_repo.update_property(
                db=db, 
                property_id=property_id, 
                property=property_data.get('property'), 
                value=property_data.get('value')
            )
            if not updated_prop or updated_prop.contract_id != contract_id:
                raise ValueError("Custom property not found")
            
            db.commit()
            db.refresh(updated_prop)
            return updated_prop
        except ValueError:
            db.rollback()
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating custom property: {e}", exc_info=True)
            raise
    
    def delete_custom_property(
        self,
        db,
        contract_id: str,
        property_id: str
    ):
        """
        Delete custom property. Validates contract and property exist. Manages transaction.
        
        Args:
            db: Database session
            contract_id: Contract UUID
            property_id: Property UUID
            
        Raises:
            ValueError: If contract or property not found
        """
        from src.repositories.data_contracts_repository import custom_property_repo
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            prop = db.query(DataContractCustomPropertyDb).filter(
                DataContractCustomPropertyDb.id == property_id
            ).first()
            if not prop or prop.contract_id != contract_id:
                raise ValueError("Custom property not found")
            
            custom_property_repo.delete_property(db=db, property_id=property_id)
            db.commit()
        except ValueError:
            db.rollback()
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Error deleting custom property: {e}", exc_info=True)
            raise
    
    # ============================================================================
    # Support Channels CRUD
    # ============================================================================
    
    def create_support_channel(self, db, contract_id: str, channel_data: dict):
        """Create a support channel for a contract."""
        from src.db_models.data_contracts import DataContractSupportDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            channel = DataContractSupportDb(
                id=str(uuid4()),
                contract_id=contract_id,
                channel=channel_data.get('channel'),
                url=channel_data.get('url')
            )
            db.add(channel)
            db.commit()
            db.refresh(channel)
            return channel
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating support channel: {e}", exc_info=True)
            raise
    
    def update_support_channel(self, db, contract_id: str, channel_id: str, channel_data: dict):
        """Update a support channel."""
        from src.db_models.data_contracts import DataContractSupportDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            channel = db.query(DataContractSupportDb).filter(
                DataContractSupportDb.id == channel_id,
                DataContractSupportDb.contract_id == contract_id
            ).first()
            if not channel:
                raise ValueError("Support channel not found")
            
            if 'channel' in channel_data:
                channel.channel = channel_data['channel']
            if 'url' in channel_data:
                channel.url = channel_data['url']
            
            db.commit()
            db.refresh(channel)
            return channel
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating support channel: {e}", exc_info=True)
            raise
    
    def delete_support_channel(self, db, contract_id: str, channel_id: str):
        """Delete a support channel."""
        from src.db_models.data_contracts import DataContractSupportDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            channel = db.query(DataContractSupportDb).filter(
                DataContractSupportDb.id == channel_id,
                DataContractSupportDb.contract_id == contract_id
            ).first()
            if not channel:
                raise ValueError("Support channel not found")
            
            db.delete(channel)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Error deleting support channel: {e}", exc_info=True)
            raise
    
    # ============================================================================
    # Pricing CRUD
    # ============================================================================
    
    def update_pricing(self, db, contract_id: str, pricing_data: dict):
        """Update or create pricing for a contract."""
        from src.db_models.data_contracts import DataContractPricingDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            # Check if pricing exists
            pricing = db.query(DataContractPricingDb).filter(
                DataContractPricingDb.contract_id == contract_id
            ).first()
            
            if pricing:
                # Update existing
                for key, value in pricing_data.items():
                    if hasattr(pricing, key):
                        setattr(pricing, key, value)
            else:
                # Create new
                pricing = DataContractPricingDb(
                    id=str(uuid4()),
                    contract_id=contract_id,
                    **pricing_data
                )
                db.add(pricing)
            
            db.commit()
            db.refresh(pricing)
            return pricing
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating pricing: {e}", exc_info=True)
            raise
    
    # ============================================================================
    # Roles CRUD
    # ============================================================================
    
    def create_role(self, db, contract_id: str, role_data: dict):
        """Create a role for a contract."""
        from src.db_models.data_contracts import DataContractRoleDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            role = DataContractRoleDb(
                id=str(uuid4()),
                contract_id=contract_id,
                role=role_data.get('role'),
                access=role_data.get('access'),
                first_name=role_data.get('firstName'),
                last_name=role_data.get('lastName'),
                username=role_data.get('username'),
                email=role_data.get('email')
            )
            db.add(role)
            db.commit()
            db.refresh(role)
            return role
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating role: {e}", exc_info=True)
            raise
    
    def update_role(self, db, contract_id: str, role_id: str, role_data: dict):
        """Update a role."""
        from src.db_models.data_contracts import DataContractRoleDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            role = db.query(DataContractRoleDb).filter(
                DataContractRoleDb.id == role_id,
                DataContractRoleDb.contract_id == contract_id
            ).first()
            if not role:
                raise ValueError("Role not found")
            
            field_mapping = {
                'role': 'role',
                'access': 'access',
                'firstName': 'first_name',
                'last_name': 'last_name',
                'username': 'username',
                'email': 'email'
            }
            
            for api_key, db_field in field_mapping.items():
                if api_key in role_data:
                    setattr(role, db_field, role_data[api_key])
            
            db.commit()
            db.refresh(role)
            return role
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating role: {e}", exc_info=True)
            raise
    
    def delete_role(self, db, contract_id: str, role_id: str):
        """Delete a role."""
        from src.db_models.data_contracts import DataContractRoleDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            role = db.query(DataContractRoleDb).filter(
                DataContractRoleDb.id == role_id,
                DataContractRoleDb.contract_id == contract_id
            ).first()
            if not role:
                raise ValueError("Role not found")
            
            db.delete(role)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Error deleting role: {e}", exc_info=True)
            raise
    
    # ============================================================================
    # Tags CRUD
    # ============================================================================
    
    def create_tag(self, db, contract_id: str, tag_data: dict):
        """Create a tag for a contract."""
        from src.db_models.data_contracts import DataContractTagDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            tag = DataContractTagDb(
                id=str(uuid4()),
                contract_id=contract_id,
                tag=tag_data.get('tag')
            )
            db.add(tag)
            db.commit()
            db.refresh(tag)
            return tag
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating tag: {e}", exc_info=True)
            raise
    
    def update_tag(self, db, contract_id: str, tag_id: str, tag_data: dict):
        """Update a tag."""
        from src.db_models.data_contracts import DataContractTagDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            tag = db.query(DataContractTagDb).filter(
                DataContractTagDb.id == tag_id,
                DataContractTagDb.contract_id == contract_id
            ).first()
            if not tag:
                raise ValueError("Tag not found")
            
            if 'tag' in tag_data:
                tag.tag = tag_data['tag']
            
            db.commit()
            db.refresh(tag)
            return tag
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating tag: {e}", exc_info=True)
            raise
    
    def delete_tag(self, db, contract_id: str, tag_id: str):
        """Delete a tag."""
        from src.db_models.data_contracts import DataContractTagDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            tag = db.query(DataContractTagDb).filter(
                DataContractTagDb.id == tag_id,
                DataContractTagDb.contract_id == contract_id
            ).first()
            if not tag:
                raise ValueError("Tag not found")
            
            db.delete(tag)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Error deleting tag: {e}", exc_info=True)
            raise
    
    # ============================================================================
    # Authoritative Definitions CRUD (Contract Level)
    # ============================================================================
    
    def create_contract_authoritative_definition(self, db, contract_id: str, auth_def_data: dict):
        """Create a contract-level authoritative definition."""
        from src.db_models.data_contracts import DataContractAuthoritativeDefinitionDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            auth_def = DataContractAuthoritativeDefinitionDb(
                id=str(uuid4()),
                contract_id=contract_id,
                type=auth_def_data.get('type'),
                url=auth_def_data.get('url')
            )
            db.add(auth_def)
            db.commit()
            db.refresh(auth_def)
            return auth_def
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating authoritative definition: {e}", exc_info=True)
            raise
    
    def update_contract_authoritative_definition(self, db, contract_id: str, definition_id: str, auth_def_data: dict):
        """Update a contract-level authoritative definition."""
        from src.db_models.data_contracts import DataContractAuthoritativeDefinitionDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            auth_def = db.query(DataContractAuthoritativeDefinitionDb).filter(
                DataContractAuthoritativeDefinitionDb.id == definition_id,
                DataContractAuthoritativeDefinitionDb.contract_id == contract_id
            ).first()
            if not auth_def:
                raise ValueError("Authoritative definition not found")
            
            if 'type' in auth_def_data:
                auth_def.type = auth_def_data['type']
            if 'url' in auth_def_data:
                auth_def.url = auth_def_data['url']
            
            db.commit()
            db.refresh(auth_def)
            return auth_def
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating authoritative definition: {e}", exc_info=True)
            raise
    
    def delete_contract_authoritative_definition(self, db, contract_id: str, definition_id: str):
        """Delete a contract-level authoritative definition."""
        from src.db_models.data_contracts import DataContractAuthoritativeDefinitionDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        try:
            auth_def = db.query(DataContractAuthoritativeDefinitionDb).filter(
                DataContractAuthoritativeDefinitionDb.id == definition_id,
                DataContractAuthoritativeDefinitionDb.contract_id == contract_id
            ).first()
            if not auth_def:
                raise ValueError("Authoritative definition not found")
            
            db.delete(auth_def)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Error deleting authoritative definition: {e}", exc_info=True)
            raise
    
    # ============================================================================
    # Authoritative Definitions CRUD (Schema Level)
    # ============================================================================
    
    def create_schema_authoritative_definition(self, db, contract_id: str, schema_id: str, auth_def_data: dict):
        """Create a schema-level authoritative definition."""
        from src.db_models.data_contracts import SchemaObjectAuthoritativeDefinitionDb, SchemaObjectDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        schema = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.id == schema_id,
            SchemaObjectDb.contract_id == contract_id
        ).first()
        if not schema:
            raise ValueError("Schema not found")
        
        try:
            auth_def = SchemaObjectAuthoritativeDefinitionDb(
                id=str(uuid4()),
                schema_object_id=schema_id,
                type=auth_def_data.get('type'),
                url=auth_def_data.get('url')
            )
            db.add(auth_def)
            db.commit()
            db.refresh(auth_def)
            return auth_def
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating schema authoritative definition: {e}", exc_info=True)
            raise
    
    def update_schema_authoritative_definition(self, db, contract_id: str, schema_id: str, definition_id: str, auth_def_data: dict):
        """Update a schema-level authoritative definition."""
        from src.db_models.data_contracts import SchemaObjectAuthoritativeDefinitionDb, SchemaObjectDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        schema = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.id == schema_id,
            SchemaObjectDb.contract_id == contract_id
        ).first()
        if not schema:
            raise ValueError("Schema not found")
        
        try:
            auth_def = db.query(SchemaObjectAuthoritativeDefinitionDb).filter(
                SchemaObjectAuthoritativeDefinitionDb.id == definition_id,
                SchemaObjectAuthoritativeDefinitionDb.schema_object_id == schema_id
            ).first()
            if not auth_def:
                raise ValueError("Authoritative definition not found")
            
            if 'type' in auth_def_data:
                auth_def.type = auth_def_data['type']
            if 'url' in auth_def_data:
                auth_def.url = auth_def_data['url']
            
            db.commit()
            db.refresh(auth_def)
            return auth_def
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating schema authoritative definition: {e}", exc_info=True)
            raise
    
    def delete_schema_authoritative_definition(self, db, contract_id: str, schema_id: str, definition_id: str):
        """Delete a schema-level authoritative definition."""
        from src.db_models.data_contracts import SchemaObjectAuthoritativeDefinitionDb, SchemaObjectDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        schema = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.id == schema_id,
            SchemaObjectDb.contract_id == contract_id
        ).first()
        if not schema:
            raise ValueError("Schema not found")
        
        try:
            auth_def = db.query(SchemaObjectAuthoritativeDefinitionDb).filter(
                SchemaObjectAuthoritativeDefinitionDb.id == definition_id,
                SchemaObjectAuthoritativeDefinitionDb.schema_object_id == schema_id
            ).first()
            if not auth_def:
                raise ValueError("Authoritative definition not found")
            
            db.delete(auth_def)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Error deleting schema authoritative definition: {e}", exc_info=True)
            raise
    
    # ============================================================================
    # Authoritative Definitions CRUD (Property Level)
    # ============================================================================
    
    def create_property_authoritative_definition(self, db, contract_id: str, schema_id: str, property_id: str, auth_def_data: dict):
        """Create a property-level authoritative definition."""
        from src.db_models.data_contracts import SchemaPropertyAuthoritativeDefinitionDb, SchemaObjectDb, SchemaPropertyDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        schema = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.id == schema_id,
            SchemaObjectDb.contract_id == contract_id
        ).first()
        if not schema:
            raise ValueError("Schema not found")
        
        prop = db.query(SchemaPropertyDb).filter(
            SchemaPropertyDb.id == property_id,
            SchemaPropertyDb.schema_object_id == schema_id
        ).first()
        if not prop:
            raise ValueError("Property not found")
        
        try:
            auth_def = SchemaPropertyAuthoritativeDefinitionDb(
                id=str(uuid4()),
                schema_property_id=property_id,
                type=auth_def_data.get('type'),
                url=auth_def_data.get('url')
            )
            db.add(auth_def)
            db.commit()
            db.refresh(auth_def)
            return auth_def
        except Exception as e:
            db.rollback()
            logger.error(f"Error creating property authoritative definition: {e}", exc_info=True)
            raise
    
    def update_property_authoritative_definition(self, db, contract_id: str, schema_id: str, property_id: str, definition_id: str, auth_def_data: dict):
        """Update a property-level authoritative definition."""
        from src.db_models.data_contracts import SchemaPropertyAuthoritativeDefinitionDb, SchemaObjectDb, SchemaPropertyDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        schema = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.id == schema_id,
            SchemaObjectDb.contract_id == contract_id
        ).first()
        if not schema:
            raise ValueError("Schema not found")
        
        prop = db.query(SchemaPropertyDb).filter(
            SchemaPropertyDb.id == property_id,
            SchemaPropertyDb.schema_object_id == schema_id
        ).first()
        if not prop:
            raise ValueError("Property not found")
        
        try:
            auth_def = db.query(SchemaPropertyAuthoritativeDefinitionDb).filter(
                SchemaPropertyAuthoritativeDefinitionDb.id == definition_id,
                SchemaPropertyAuthoritativeDefinitionDb.schema_property_id == property_id
            ).first()
            if not auth_def:
                raise ValueError("Authoritative definition not found")
            
            if 'type' in auth_def_data:
                auth_def.type = auth_def_data['type']
            if 'url' in auth_def_data:
                auth_def.url = auth_def_data['url']
            
            db.commit()
            db.refresh(auth_def)
            return auth_def
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating property authoritative definition: {e}", exc_info=True)
            raise
    
    def delete_property_authoritative_definition(self, db, contract_id: str, schema_id: str, property_id: str, definition_id: str):
        """Delete a property-level authoritative definition."""
        from src.db_models.data_contracts import SchemaPropertyAuthoritativeDefinitionDb, SchemaObjectDb, SchemaPropertyDb
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        schema = db.query(SchemaObjectDb).filter(
            SchemaObjectDb.id == schema_id,
            SchemaObjectDb.contract_id == contract_id
        ).first()
        if not schema:
            raise ValueError("Schema not found")
        
        prop = db.query(SchemaPropertyDb).filter(
            SchemaPropertyDb.id == property_id,
            SchemaPropertyDb.schema_object_id == schema_id
        ).first()
        if not prop:
            raise ValueError("Property not found")
        
        try:
            auth_def = db.query(SchemaPropertyAuthoritativeDefinitionDb).filter(
                SchemaPropertyAuthoritativeDefinitionDb.id == definition_id,
                SchemaPropertyAuthoritativeDefinitionDb.schema_property_id == property_id
            ).first()
            if not auth_def:
                raise ValueError("Authoritative definition not found")
            
            db.delete(auth_def)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Error deleting property authoritative definition: {e}", exc_info=True)
            raise

    # --- Workflow Triggers of a Contract Change ---
    # Run by the REST routes and the assistant tools alike: the blocking
    # before_update gates before an update; on_create / on_update / on_delete
    # once the change succeeded (not blocking, a failing workflow only logged).

    @staticmethod
    def run_update_gates(
        db: Session, contract: Any, changes: Dict[str, Any], user_email: Optional[str]
    ) -> tuple[bool, List[Any]]:
        """Run the before_update gates of an update; ``(passed, executions)``.

        ``changes`` are the fields sent. A gate that raises is logged and
        audited; it refuses the update when it is ``on_error: fail_closed``
        (``UpdateGateEvaluationError``), else the update proceeds
        (``workflow_triggers.run_update_gates``).
        """
        from src.common import workflow_triggers
        from src.models.process_workflows import EntityType
        return workflow_triggers.run_update_gates(
            db,
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=str(contract.id),
            entity_name=getattr(contract, 'name', None),
            entity_data=changes,
            user_email=user_email,
        )

    @staticmethod
    def fire_create_trigger(db: Session, contract: Any, user_email: Optional[str]) -> None:
        """Fire on_create for a contract just created."""
        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_create",
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=str(contract.id),
            entity_name=contract.name,
            entity_data={
                "contract_id": str(contract.id), "name": contract.name,
                "status": getattr(contract, 'status', 'draft'),
            },
            user_email=user_email,
        )

    @staticmethod
    def fire_update_trigger(
        db: Session, contract_id: str, contract: Any, changes: Dict[str, Any],
        user_email: Optional[str],
    ) -> None:
        """Fire on_update for a contract just updated; ``changes`` are the fields sent."""
        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_update",
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            entity_name=getattr(contract, 'name', None),
            entity_data=changes,
            user_email=user_email,
        )

    @staticmethod
    def fire_delete_trigger(db: Session, contract_id: str, user_email: Optional[str]) -> None:
        """Fire on_delete for a contract just deleted."""
        from src.common.workflow_triggers import fire_trigger_safe
        from src.models.process_workflows import EntityType
        fire_trigger_safe(
            db, "on_delete",
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            entity_data={"contract_id": contract_id},
            user_email=user_email,
        )

    # --- Workflow Transition Methods ---
    
    def transition_status(
        self,
        db,
        contract_id: str,
        new_status: str,
        current_user: Optional[str] = None,
        deprecation: Optional[DeprecationDetails] = None,
        also_set: Optional[Dict[str, Any]] = None,
        gates_checked: bool = False,
    ) -> DataContractDb:
        """
        Transition contract status. Validates contract exists and transition is valid.
        Manages transaction.
        
        Args:
            db: Database session
            contract_id: Contract UUID
            new_status: New status value
            current_user: Username of current user
            deprecation: Reason, sunset date and replacement, required when
                moving to ``deprecated`` (see ``lifecycle_fields``)
            also_set: Other fields written in the same commit as the status,
                only once the gates passed (e.g. a review request clears
                ``draft_owner_id`` with its draft -> proposed change)
            gates_checked: the caller already ran the transition's gates
                (``check_transition_gates``) in this request: they don't run
                again, the deprecation fields are still checked
            
        Returns:
            Updated DataContractDb instance
            
        Raises:
            ValueError: If contract not found or invalid status transition
        """
        contract, current_status, new_status = self._transition_target(
            db, contract_id, new_status,
        )
        if gates_checked:
            check_lifecycle_fields(db, 'data_contract', contract_id, new_status, deprecation)
            from src.controller.certified_deprecation_guard import close_open_requests
            close_open_requests(db, 'data_contract', contract_id, new_status, current_user)
        else:
            self._run_transition_gates(
                db, contract, current_status, new_status, current_user, deprecation,
            )
        
        was_personal_draft = self._is_personal_draft(contract)
        try:
            lifecycle_changes = apply_lifecycle_fields(
                contract, 'data_contract', current_status, new_status, deprecation
            )
            obj_in = {**(also_set or {}), "status": new_status, "updated_by": current_user}
            if current_status == 'draft' and new_status != 'draft':
                # A contract that leaves draft is no personal draft (#1372): its draft
                # owner stamp goes in the same write as the status.
                obj_in["draft_owner_id"] = None
            updated = data_contract_repo.update(
                db=db,
                db_obj=contract,
                obj_in=obj_in,
            )
            db.commit()
            db.refresh(updated)
            # A personal draft promoted by the move: delivered now (its creation wasn't)
            from src.controller.delivery_service import DeliveryChangeType
            self._queue_delivery_if_published(
                updated, was_personal_draft, DeliveryChangeType.CONTRACT_UPDATE, user=current_user,
            )

            # Keep the search index in lockstep with the status mutation so
            # list_data_contracts / search_data_contracts can't return the stale
            # pre-transition status (#954 review).
            try:
                self._update_search_index(updated, db)
            except Exception as idx_err:
                logger.warning(
                    "Failed to refresh search index after contract %s status transition: %s",
                    contract_id, idx_err,
                )

            # Fire on_status_change workflow trigger
            from src.common.workflow_triggers import fire_trigger_safe
            from src.models.process_workflows import EntityType
            fire_trigger_safe(
                db, "on_status_change",
                entity_type=EntityType.DATA_CONTRACT,
                entity_id=contract_id,
                from_status=current_status,
                to_status=new_status,
                entity_name=contract.name,
                entity_data={
                    "name": contract.name, "status": new_status, **lifecycle_changes,
                    **lifecycle_trigger_data(db, 'data_contract', updated, new_status),
                },
                user_email=current_user,
            )
        except Exception as e:
            db.rollback()
            logger.error(f"Error transitioning contract status: {e}", exc_info=True)
            raise

        # Outside the try above, whose rollback must not follow a committed transition.
        request_uc_tag_sync_after_transition(
            "data_contract", contract_id, current_status, new_status
        )
        return updated

    @staticmethod
    def _transition_target(db, contract_id: str, new_status: str) -> tuple:
        """``(contract, current status, new status)``; ValueError when missing or not allowed."""
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")

        # The contract's lifecycle stage group allows the move (coded
        # InvalidStatusTransitionError otherwise). Lowercase and strict: a status
        # that isn't a stage of the group allows no transition.
        current_status, new_status = lifecycle_service.check_transition(
            db, 'data_contract', contract, new_status
        )
        return contract, current_status, new_status

    @staticmethod
    def _run_transition_gates(
        db, contract, current_status: str, new_status: str, current_user: Optional[str],
        deprecation: Optional[DeprecationDetails], close_requests: bool = True,
    ) -> None:
        """The before_status_change gates of a transition (``run_status_gates``)."""
        # (a gate that errors refuses the transition when it is fail_closed, #1103);
        # the deprecation fields are checked after the certified guard, before the gates
        from src.common.workflow_triggers import run_status_gates
        from src.models.process_workflows import EntityType as WFEntityType
        contract_id = str(contract.id)
        run_status_gates(
            db,
            entity_type=WFEntityType.DATA_CONTRACT,
            entity_id=contract_id,
            from_status=current_status,
            to_status=new_status,
            entity_name=contract.name,
            entity_data={"name": contract.name, "status": current_status},
            user_email=current_user,
            before_gates=lambda: check_lifecycle_fields(
                db, 'data_contract', contract_id, new_status, deprecation
            ),
            close_requests=close_requests,
        )

    def check_transition_gates(
        self, db, contract_id: str, new_status: str, current_user: Optional[str] = None,
        deprecation: Optional[DeprecationDetails] = None,
    ) -> None:
        """Run a transition's checks and before_status_change gates without writing it.

        For a caller that writes other changes first and the status after them
        (``transition_status(gates_checked=True)``), so a refused transition
        leaves those changes unwritten too. Raises as ``transition_status`` does.
        """
        contract, current_status, new_status = self._transition_target(
            db, contract_id, new_status,
        )
        self._run_transition_gates(
            db, contract, current_status, new_status, current_user, deprecation,
            close_requests=False,
        )

    # --- DQX Profiling Methods ---
    
    def start_profiling(self, db, contract_id: str, schema_names: List[str], 
                       triggered_by: str, jobs_manager) -> Dict[str, Any]:
        """Start DQX profiling for contract schemas.
        
        Args:
            db: Database session
            contract_id: Contract ID to profile
            schema_names: List of schema names to profile
            triggered_by: Username of user who triggered profiling
            jobs_manager: JobsManager instance for running workflows
            
        Returns:
            Dict with profile_run_id, run_id, and message
            
        Raises:
            ValueError: If schema_names is empty or workflow not installed
        """
        from src.repositories.data_profiling_runs_repository import data_profiling_runs_repo
        from src.db_models.data_contracts import DataProfilingRunDb
        from src.repositories.workflow_installations_repository import workflow_installation_repo
        from src.common.config import get_settings
        from uuid import uuid4
        import json
        
        if not schema_names:
            raise ValueError("schema_names is required")
        
        # Verify contract exists
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        # Get jobs manager and workflow installation.
        # Checked BEFORE the run record is created: a failed precondition used to leave
        # behind a 'pending' run that the UI would then poll indefinitely.
        if not jobs_manager:
            raise ValueError("Jobs manager not available")

        workflow_id = "dqx_profile_datasets"
        installation = workflow_installation_repo.get_by_workflow_id(db=db, workflow_id=workflow_id)
        if not installation:
            raise ConflictError(
                "The DQX profiling background job is not enabled. "
                "Ask an administrator to enable it under Settings > Jobs."
            )

        # Create profiling run record
        profile_run_id = str(uuid4())
        run = DataProfilingRunDb(
            id=profile_run_id,
            contract_id=contract_id,
            source='dqx',
            schema_names=json.dumps(schema_names),
            status='pending',
            started_at=utc_now(),
            triggered_by=triggered_by
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        # Trigger workflow with parameters
        # Only pass workflow-specific parameters
        # Database connection params are auto-injected by JobsManager
        job_params = {
            "contract_id": contract_id,
            "schema_names": json.dumps(schema_names),
            "profile_run_id": profile_run_id,
        }
        
        run_id = jobs_manager.run_job(
            job_id=int(installation.job_id),
            job_name=workflow_id,
            workflow_id=workflow_id,  # Enable auto-injection of database params
            job_parameters=job_params
        )
        
        # Update run record with Databricks run_id
        run.run_id = str(run_id)
        run.status = 'running'
        db.commit()
        
        return {
            "profile_run_id": profile_run_id,
            "run_id": run_id,
            "message": "DQX profiling started successfully"
        }
    
    def get_profile_runs(self, db, contract_id: str, jobs_manager=None) -> List[Dict[str, Any]]:
        """Get profiling runs with accurate status from JobsManager.
        
        Args:
            db: Database session
            contract_id: Contract ID to get runs for
            jobs_manager: Optional JobsManager instance for real-time status updates
            
        Returns:
            List of profiling runs with suggestion counts
        """
        from src.repositories.data_profiling_runs_repository import data_profiling_runs_repo
        from sqlalchemy import func
        from src.db_models.data_contracts import SuggestedQualityCheckDb
        from datetime import datetime, timezone
        import json
        
        # Verify contract exists
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        runs = data_profiling_runs_repo.get_by_contract_id(db, contract_id)
        
        result = []
        for run in runs:
            # Update status from JobsManager if available and run is still in progress
            if run.run_id and jobs_manager and run.status == 'running':
                try:
                    job_status = jobs_manager.get_job_status(int(run.run_id))
                    
                    # Update to actual final status if job has terminated
                    if job_status and job_status['life_cycle_state'] == 'TERMINATED':
                        if job_status['result_state'] == 'SUCCESS':
                            run.status = 'completed'
                        else:
                            run.status = 'failed'
                            run.error_message = f"Job failed: {job_status.get('result_state')}"
                        run.completed_at = datetime.now(timezone.utc)
                        db.commit()
                except Exception as e:
                    logger.warning(f"Failed to get job status for run {run.run_id}: {e}")
            
            # Get suggestion counts
            counts = (
                db.query(
                    SuggestedQualityCheckDb.status,
                    func.count(SuggestedQualityCheckDb.id).label('count')
                )
                .filter(SuggestedQualityCheckDb.profile_run_id == run.id)
                .group_by(SuggestedQualityCheckDb.status)
                .all()
            )
            
            count_map = {status: count for status, count in counts}
            
            result.append({
                "id": run.id,
                "contract_id": run.contract_id,
                "source": run.source,
                "schema_names": json.loads(run.schema_names) if run.schema_names else [],
                "status": run.status,
                "summary_stats": run.summary_stats,
                "run_id": run.run_id,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "completed_at": run.completed_at.isoformat() if run.completed_at else None,
                "error_message": run.error_message,
                "triggered_by": run.triggered_by,
                "suggestion_counts": {
                    "pending": count_map.get('pending', 0),
                    "accepted": count_map.get('accepted', 0),
                    "rejected": count_map.get('rejected', 0)
                }
            })
        
        return result
    
    def get_profile_suggestions(self, db, contract_id: str, run_id: str) -> List[Dict[str, Any]]:
        """Get quality check suggestions for a profiling run.
        
        Args:
            db: Database session
            contract_id: Contract ID
            run_id: Profiling run ID
            
        Returns:
            List of quality check suggestions
        """
        from src.repositories.suggested_quality_checks_repository import suggested_quality_checks_repo
        
        # Verify contract exists
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")

        # Only the contract's own runs (the route answers 404 otherwise)
        from src.db_models.data_contracts import DataProfilingRunDb
        run = db.query(DataProfilingRunDb.id).filter(
            DataProfilingRunDb.id == run_id, DataProfilingRunDb.contract_id == contract_id
        ).first()
        if not run:
            raise ValueError("Profile run not found")

        suggestions = suggested_quality_checks_repo.get_by_profile_run_id(db, run_id)
        
        result = []
        for s in suggestions:
            result.append({
                "id": s.id,
                "profile_run_id": s.profile_run_id,
                "contract_id": s.contract_id,
                "source": s.source,
                "schema_name": s.schema_name,
                "property_name": s.property_name,
                "status": s.status,
                "name": s.name,
                "description": s.description,
                "level": s.level,
                "dimension": s.dimension,
                "business_impact": s.business_impact,
                "severity": s.severity,
                "type": s.type,
                "method": s.method,
                "schedule": s.schedule,
                "scheduler": s.scheduler,
                "unit": s.unit,
                "tags": s.tags,
                "rule": s.rule,
                "query": s.query,
                "engine": s.engine,
                "implementation": s.implementation,
                "must_be": s.must_be,
                "must_not_be": s.must_not_be,
                "must_be_gt": s.must_be_gt,
                "must_be_ge": s.must_be_ge,
                "must_be_lt": s.must_be_lt,
                "must_be_le": s.must_be_le,
                "must_be_between_min": s.must_be_between_min,
                "must_be_between_max": s.must_be_between_max,
                "confidence_score": s.confidence_score,
                "rationale": s.rationale,
                "created_at": s.created_at.isoformat() if s.created_at else None
            })
        
        return result
    
    def accept_suggestions(self, db, contract_id: str, suggestion_ids: List[str],
                          bump_version: Optional[Dict[str, str]], current_user: str, 
                          audit_manager) -> Dict[str, Any]:
        """Accept and convert suggestions to quality rules.
        
        Args:
            db: Database session
            contract_id: Contract ID
            suggestion_ids: List of suggestion IDs to accept
            bump_version: Optional dict with new_version if version bump requested
            current_user: Username of current user
            audit_manager: AuditManager instance
            
        Returns:
            Dict with accepted_count and quality_rules_added
        """
        from src.db_models.data_contracts import SuggestedQualityCheckDb, DataQualityCheckDb
        
        if not suggestion_ids:
            raise ValueError("suggestion_ids is required")
        
        # Verify contract exists
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        # Get suggestions
        suggestions = (
            db.query(SuggestedQualityCheckDb)
            .filter(
                SuggestedQualityCheckDb.id.in_(suggestion_ids),
                SuggestedQualityCheckDb.contract_id == contract_id,
                SuggestedQualityCheckDb.status == 'pending'
            )
            .all()
        )
        
        if not suggestions:
            raise ValueError("No pending suggestions found")
        
        # Update version if requested
        if bump_version and bump_version.get('new_version'):
            contract.version = bump_version['new_version']
        
        # Create quality checks from suggestions
        # Build maps of schema objects and their properties for quick lookup
        schema_objects_map = {obj.name: obj for obj in contract.schema_objects}
        added_count = 0
        
        for suggestion in suggestions:
            # Find the schema object for this suggestion
            schema_obj = schema_objects_map.get(suggestion.schema_name)
            if not schema_obj:
                logger.warning(f"Schema object '{suggestion.schema_name}' not found for suggestion {suggestion.id}")
                continue
            
            # For property-level checks, find the matching property
            property_id = None
            if suggestion.property_name:
                # Find property by name within this schema object
                property_obj = next(
                    (prop for prop in schema_obj.properties if prop.name == suggestion.property_name),
                    None
                )
                if property_obj:
                    property_id = property_obj.id
                else:
                    logger.warning(f"Property '{suggestion.property_name}' not found in schema '{suggestion.schema_name}' for suggestion {suggestion.id}")
                    # Continue anyway, will create as object-level check
            
            # Determine level: use suggestion.level if set, otherwise infer from property_name
            level = suggestion.level
            if not level:
                level = 'property' if suggestion.property_name else 'object'
            
            # Create quality check
            quality_check = DataQualityCheckDb(
                object_id=schema_obj.id,
                property_id=property_id,
                level=level,
                name=suggestion.name,
                description=suggestion.description,
                dimension=suggestion.dimension,
                business_impact=suggestion.business_impact,
                severity=suggestion.severity,
                type=suggestion.type,
                method=suggestion.method,
                schedule=suggestion.schedule,
                scheduler=suggestion.scheduler,
                unit=suggestion.unit,
                tags=suggestion.tags,
                rule=suggestion.rule,
                # DQX names a suggestion after its check function (is_not_null ...)
                # and puts an expression in `rule`: either may name the metric
                metric=suggestion_metric(suggestion) if is_library(suggestion.type) else None,
                origin='suggestion',
                query=suggestion.query,
                engine=suggestion.engine,
                implementation=suggestion.implementation,
                must_be=suggestion.must_be,
                must_not_be=suggestion.must_not_be,
                must_be_gt=suggestion.must_be_gt,
                must_be_ge=suggestion.must_be_ge,
                must_be_lt=suggestion.must_be_lt,
                must_be_le=suggestion.must_be_le,
                must_be_between_min=suggestion.must_be_between_min,
                must_be_between_max=suggestion.must_be_between_max
            )
            db.add(quality_check)
            
            # Mark suggestion as accepted
            suggestion.status = 'accepted'
            added_count += 1
        
        db.commit()
        
        # Audit log
        if audit_manager:
            audit_manager.log_action(
                db=db,
                username=current_user,
                ip_address=None,  # Will be set by route if available
                feature="data-contracts",
                action="ACCEPT_SUGGESTIONS",
                success=True,
                details={
                    "contract_id": contract_id,
                    "suggestion_ids": suggestion_ids,
                    "accepted_count": added_count,
                    "version_updated": bump_version is not None
                }
            )
        
        return {
            "accepted_count": added_count,
            "quality_rules_added": added_count
        }
    
    def reject_suggestions(self, db, contract_id: str, suggestion_ids: List[str],
                          current_user: str, audit_manager) -> Dict[str, Any]:
        """Reject quality check suggestions.
        
        Args:
            db: Database session
            contract_id: Contract ID
            suggestion_ids: List of suggestion IDs to reject
            current_user: Username of current user
            audit_manager: AuditManager instance
            
        Returns:
            Dict with rejected_count
        """
        from src.db_models.data_contracts import SuggestedQualityCheckDb
        
        if not suggestion_ids:
            raise ValueError("suggestion_ids is required")
        
        # Verify contract exists
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        # Update suggestions to rejected status
        rejected_count = (
            db.query(SuggestedQualityCheckDb)
            .filter(
                SuggestedQualityCheckDb.id.in_(suggestion_ids),
                SuggestedQualityCheckDb.contract_id == contract_id,
                SuggestedQualityCheckDb.status == 'pending'
            )
            .update({"status": "rejected"}, synchronize_session=False)
        )
        
        db.commit()
        
        # Audit log
        if audit_manager:
            audit_manager.log_action(
                db=db,
                username=current_user,
                ip_address=None,  # Will be set by route if available
                feature="data-contracts",
                action="REJECT_SUGGESTIONS",
                success=True,
                details={
                    "contract_id": contract_id,
                    "suggestion_ids": suggestion_ids,
                    "rejected_count": rejected_count
                }
            )
        
        return {
            "rejected_count": rejected_count
        }
    
    def update_suggestion(self, db, contract_id: str, suggestion_id: str,
                         updates: Dict[str, Any]) -> Dict[str, Any]:
        """Update a quality check suggestion.
        
        Args:
            db: Database session
            contract_id: Contract ID
            suggestion_id: Suggestion ID to update
            updates: Dict of fields to update
            
        Returns:
            Dict with id and message
        """
        from src.db_models.data_contracts import SuggestedQualityCheckDb
        
        # Verify contract exists
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        suggestion = (
            db.query(SuggestedQualityCheckDb)
            .filter(
                SuggestedQualityCheckDb.id == suggestion_id,
                SuggestedQualityCheckDb.contract_id == contract_id
            )
            .first()
        )
        
        if not suggestion:
            raise ValueError("Suggestion not found")
        
        # Update allowed fields
        updatable_fields = [
            'name', 'description', 'dimension', 'business_impact', 'severity',
            'type', 'method', 'schedule', 'scheduler', 'unit', 'tags',
            'rule', 'query', 'engine', 'implementation',
            'must_be', 'must_not_be', 'must_be_gt', 'must_be_ge',
            'must_be_lt', 'must_be_le', 'must_be_between_min', 'must_be_between_max'
        ]
        
        for field in updatable_fields:
            if field in updates:
                setattr(suggestion, field, updates[field])
        
        db.commit()
        db.refresh(suggestion)
        
        return {
            "id": suggestion.id,
            "message": "Suggestion updated successfully"
        }
    
    # ============================================================================
    # Version Management Methods
    # ============================================================================
    
    def _insert_cloned_context(self, db, ctx_data: Optional[Dict[str, Any]]) -> None:
        """Insert a cloned context block (from ContractCloner) with its children."""
        if not ctx_data:
            return
        from src.db_models.data_contracts import (
            DataContractContextDb,
            DataContractContextVerifiedStatementDb,
            DataContractContextConstraintDb,
        )
        verified_statements = ctx_data.pop('verified_statements', [])
        constraints = ctx_data.pop('constraints', [])
        db.add(DataContractContextDb(**ctx_data))
        db.flush()
        for vs_data in verified_statements:
            db.add(DataContractContextVerifiedStatementDb(**vs_data))
        for c_data in constraints:
            db.add(DataContractContextConstraintDb(**c_data))

    def clone_contract_for_new_version(
        self,
        db,
        contract_id: str,
        new_version: str,
        change_summary: Optional[str] = None,
        current_user: Optional[str] = None,
        as_personal_draft: bool = False,
        *,
        api_version: Optional[str] = None,
        commit: bool = True,
    ) -> DataContractDb:
        """Clone a contract to create a new version.
        
        This creates a complete deep copy of the contract including all nested entities:
        - Tags, Servers, Roles, Team members, Support channels, Pricing
        - Custom properties, SLA properties, Authoritative definitions
        - Schemas with properties and their nested entities
        
        Args:
            db: Database session
            contract_id: Source contract ID to clone
            new_version: Semantic version string (e.g., "2.0.0") or placeholder (e.g., "1.0.0-draft")
            change_summary: Optional summary of changes in this version
            current_user: Username creating the clone
            as_personal_draft: If True, creates a personal draft visible only to owner
            api_version: The new version's ODCS apiVersion (default: the source's).
            commit: False flushes the clone without committing (nor indexing it): the
                caller finishes the transaction (an upgrade checks the copy first).
            
        Returns:
            The newly created contract database object
            
        Raises:
            ValueError: If contract not found or version format invalid
        """
        import re
        from src.db_models.data_contracts import (
            DataContractTagDb, DataContractServerDb, DataContractServerPropertyDb,
            DataContractRoleDb, DataContractRolePropertyDb, DataContractTeamDb,
            DataContractSupportDb, DataContractPricingDb, DataContractTeamMetadataDb,
            DataContractCustomPropertyDb, DataContractSlaPropertyDb,
            DataContractAuthoritativeDefinitionDb,
            SchemaObjectDb, SchemaPropertyDb,
            SchemaObjectAuthoritativeDefinitionDb,
            SchemaPropertyAuthoritativeDefinitionDb,
            SchemaObjectCustomPropertyDb, SchemaObjectRelationshipDb,
            SchemaPropertyRelationshipDb, DataQualityCheckDb,
            DataContractTeamMetadataDb, DataContractContextDb,
            DataContractContextVerifiedStatementDb, DataContractContextConstraintDb,
        )
        
        # Validate semantic version format (allow -draft suffix for personal drafts)
        if as_personal_draft:
            if not re.match(r'^\d+\.\d+\.\d+(-draft)?$', new_version):
                raise InvalidVersionFormatError(
                    new_version, "new_version must be in format X.Y.Z or X.Y.Z-draft")
        else:
            if not re.match(r'^\d+\.\d+\.\d+$', new_version):
                raise InvalidVersionFormatError(
                    new_version, "new_version must be in format X.Y.Z (e.g., 2.0.0)")
        
        # Get source contract
        source_contract = data_contract_repo.get(db, id=contract_id)
        if not source_contract:
            raise ValueError("Contract not found")
        
        try:
            from src.utils.contract_cloner import ContractCloner
            cloner = ContractCloner()
            
            # Clone contract metadata
            cloned_data = cloner.clone_for_new_version(
                source_contract_db=source_contract,
                new_version=new_version,
                change_summary=change_summary,
                created_by=current_user or "system"
            )
            
            # The new version keeps the lifecycle and starts in its first stage
            group_id, initial_key = lifecycle_service.initial_stage_of(
                db, 'data_contract', source_contract
            )
            cloned_data['lifecycle_stage_group_id'] = group_id
            cloned_data['status'] = initial_key
            if api_version:
                cloned_data['api_version'] = api_version

            # Set personal draft owner if cloning for editing
            if as_personal_draft:
                cloned_data['draft_owner_id'] = current_user
            
            # Create new contract in database
            new_contract = DataContractDb(**cloned_data)
            db.add(new_contract)
            db.flush()
            db.refresh(new_contract)

            # Copy domain assignments from the source contract.
            src_domains = entity_domain_repo.get_domains_for_entity(
                db, entity_type="data_contract", entity_id=source_contract.id
            )
            if src_domains:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="data_contract", entity_id=new_contract.id,
                    domain_ids=[d.domain_id for d in src_domains],
                    primary_domain_id=next((d.domain_id for d in src_domains if d.is_primary), None),
                    assigned_by=current_user or "system",
                )

            # Clone all nested entities
            # Tags: the ODCS tag rows, and the tag assignments the page shows
            # with their values (#1484)
            if source_contract.tags:
                cloned_tags = cloner.clone_tags(source_contract.tags, new_contract.id)
                for tag_data in cloned_tags:
                    db.add(DataContractTagDb(**tag_data))
            from src.repositories.tags_repository import entity_tag_repo
            entity_tag_repo.copy_tags_for_entity(
                db, source_id=str(source_contract.id), target_id=str(new_contract.id),
                entity_type="data_contract", assigned_by=current_user or "system",
            )
            
            # Servers
            if source_contract.servers:
                cloned_servers = cloner.clone_servers(source_contract.servers, new_contract.id)
                for server_data in cloned_servers:
                    server_id = server_data.pop('id')
                    properties = server_data.pop('properties', [])
                    server = DataContractServerDb(id=server_id, **server_data)
                    db.add(server)
                    db.flush()
                    for prop_data in properties:
                        db.add(DataContractServerPropertyDb(**prop_data))
            
            # Roles
            if source_contract.roles:
                cloned_roles = cloner.clone_roles(source_contract.roles, new_contract.id)
                for role_data in cloned_roles:
                    role_id = role_data.pop('id')
                    properties = role_data.pop('properties', [])
                    role = DataContractRoleDb(id=role_id, **role_data)
                    db.add(role)
                    db.flush()
                    for prop_data in properties:
                        db.add(DataContractRolePropertyDb(**prop_data))
            
            # Team members and the ODCS team object
            if source_contract.team:
                cloned_team = cloner.clone_team_members(source_contract.team, new_contract.id)
                for member_data in cloned_team:
                    db.add(DataContractTeamDb(**member_data))
            cloned_metadata = cloner.clone_team_metadata(
                source_contract.team_metadata, new_contract.id)
            if cloned_metadata:
                db.add(DataContractTeamMetadataDb(**cloned_metadata))
            
            # Support channels
            if source_contract.support:
                cloned_support = cloner.clone_support_channels(source_contract.support, new_contract.id)
                for support_data in cloned_support:
                    db.add(DataContractSupportDb(**support_data))
            
            # Pricing
            if source_contract.pricing:
                cloned_pricing = cloner.clone_pricing(source_contract.pricing, new_contract.id)
                if cloned_pricing:
                    db.add(DataContractPricingDb(**cloned_pricing))
            
            # Custom properties
            if source_contract.custom_properties:
                cloned_custom_props = cloner.clone_custom_properties(source_contract.custom_properties, new_contract.id)
                for prop_data in cloned_custom_props:
                    db.add(DataContractCustomPropertyDb(**prop_data))
            
            # SLA properties
            if source_contract.sla_properties:
                cloned_sla_props = cloner.clone_sla_properties(source_contract.sla_properties, new_contract.id)
                for prop_data in cloned_sla_props:
                    db.add(DataContractSlaPropertyDb(**prop_data))
            
            # Contract-level authoritative definitions
            if source_contract.authoritative_defs:
                cloned_auth_defs = cloner.clone_authoritative_defs(source_contract.authoritative_defs, new_contract.id, 'contract')
                for def_data in cloned_auth_defs:
                    db.add(DataContractAuthoritativeDefinitionDb(**def_data))

            # Contract-level context (ODCS v3.2.0)
            if getattr(source_contract, 'context', None):
                ctx_data = cloner.clone_contract_context(source_contract.context, new_contract.id)
                self._insert_cloned_context(db, ctx_data)

            # Schemas with nested properties
            if source_contract.schema_objects:
                cloned_schemas = cloner.clone_schema_objects(source_contract.schema_objects, new_contract.id)
                for schema_data in cloned_schemas:
                    schema_id = schema_data.pop('id')
                    properties = schema_data.pop('properties', [])
                    authoritative_defs = schema_data.pop('authoritative_defs', [])
                    schema_custom_props = schema_data.pop('custom_properties', [])
                    quality_checks = schema_data.pop('quality_checks', [])
                    schema_relationships = schema_data.pop('relationships', [])
                    schema_context = schema_data.pop('context', None)
                    
                    schema = SchemaObjectDb(id=schema_id, **schema_data)
                    db.add(schema)
                    db.flush()
                    db.add_all(object_custom_property_rows(schema_id, schema_custom_props))
                    
                    # Schema-level authoritative definitions
                    for auth_def_data in authoritative_defs:
                        db.add(SchemaObjectAuthoritativeDefinitionDb(**auth_def_data))

                    # Schema-object-level context (ODCS v3.2.0)
                    self._insert_cloned_context(db, schema_context)

                    # Properties
                    for prop_data in properties:
                        prop_id = prop_data.pop('id')
                        prop_auth_defs = prop_data.pop('authoritative_defs', [])
                        prop_custom_props = prop_data.pop('custom_properties', [])
                        prop_relationships = prop_data.pop('relationships', [])
                        
                        prop = SchemaPropertyDb(id=prop_id, **prop_data)
                        db.add(prop)
                        db.flush()
                        db.add_all(property_custom_property_rows(prop_id, prop_custom_props))
                        
                        # Property-level authoritative definitions
                        for prop_auth_def_data in prop_auth_defs:
                            db.add(SchemaPropertyAuthoritativeDefinitionDb(**prop_auth_def_data))
                        for rel_data in prop_relationships:
                            db.add(SchemaPropertyRelationshipDb(property_id=prop_id, **rel_data))

                    # Quality checks (object- and property-level) and relationships
                    for check_data in quality_checks:
                        db.add(DataQualityCheckDb(object_id=schema_id, **check_data))
                    for rel_data in schema_relationships:
                        db.add(SchemaObjectRelationshipDb(schema_object_id=schema_id, **rel_data))

            if not commit:
                db.flush()
                return new_contract

            db.commit()
            db.refresh(new_contract)

            # A new version is found in search right away, as with create_new_version.
            # A personal draft is left out, as before: only its owner sees it.
            if not as_personal_draft:
                self._update_search_index(new_contract, db)

            return new_contract
            
        except Exception as e:
            db.rollback()
            logger.error(f"Error cloning contract for new version: {e}", exc_info=True)
            raise

    @staticmethod
    def _bump_semver(version: str, bump: str) -> str:
        """Bump an X.Y.Z semver by 'major' | 'minor' | 'patch' (default minor)."""
        import re
        m = re.match(r'^(\d+)\.(\d+)\.(\d+)', version or '')
        major, minor, patch = (
            (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (1, 0, 0))
        if bump == 'major':
            return f"{major + 1}.0.0"
        if bump == 'patch':
            return f"{major}.{minor}.{patch + 1}"
        # default: minor
        return f"{major}.{minor + 1}.0"

    def upgrade_contract_version(
        self,
        db,
        contract_id: str,
        target_api_version: str,
        change_summary: Optional[str] = None,
        current_user: Optional[str] = None,
        version_bump: str = 'minor',
        new_version: Optional[str] = None,
        warnings: Optional[List[Dict[str, Any]]] = None,
    ) -> DataContractDb:
        """Upgrade a contract to a newer ODCS apiVersion as a NEW draft version.

        Reuses the existing versioning machinery: clones the source (same
        version_family_id, parent_contract_id = source, first stage) on the new
        apiVersion. Library rules with a v3.0.x name are stored as the new
        version's metrics (``nullCheck`` -> ``nullValues`` ...); nothing else
        changes. The new draft's export is checked against the target's schema
        and compared with the source's export checked against its own: the
        upgrade is refused, with nothing stored, only when the draft has errors
        the source didn't have. Errors the source already had are kept and
        reported as a warning. It is one commit, and the new draft follows the
        usual review lifecycle.

        Args:
            target_api_version: apiVersion to upgrade to (must be supported and
                strictly newer than the source's current apiVersion).
            version_bump: semver bump when ``new_version`` is not supplied.
            new_version: explicit new semantic version (overrides ``version_bump``).
            warnings: when given, gets the upgrade's coded warnings
                (``{code, message, params}``), e.g. ``odcs_upgrade_preexisting_errors``.

        Raises:
            ContractNotFoundError: no contract has ``contract_id``.
            OdcsVersionUnsupportedError / OdcsUpgradeNotNewerError: a target
                Ontos doesn't support, or one that isn't newer.
            OdcsUpgradeInvalidError: the new draft has schema errors the
                source's document doesn't have.
            OdcsUpgradeVersionTakenError: ``new_version`` exists in the family.
            InvalidVersionFormatError: ``new_version`` isn't X.Y.Z.
        """
        source = data_contract_repo.get(db, id=contract_id)
        if not source:
            raise ContractNotFoundError(contract_id)

        # The ODCS spelling ('3.2.0' and 'V3.2.0' are v3.2.0)
        spelled = (target_api_version or '').strip().lower()
        if spelled[:1].isdigit():
            spelled = f"v{spelled}"
        if spelled in odcs_versions.SUPPORTED_ODCS_VERSIONS:
            target_api_version = spelled

        if not odcs_versions.is_supported(target_api_version):
            raise OdcsVersionUnsupportedError(
                target_api_version, list(odcs_versions.SUPPORTED_ODCS_VERSIONS))

        valid_targets = odcs_versions.upgrade_targets(source.api_version)
        if target_api_version not in valid_targets:
            raise OdcsUpgradeNotNewerError(target_api_version, source.api_version, valid_targets)

        resolved_version = new_version or self._bump_semver(source.version, version_bump)

        # Avoid collision with an existing version in the same family (e.g. the
        # family already has the computed minor bump). Bump the patch until free.
        family_id = source.version_family_id or source.id
        existing_versions = {
            v for (v,) in db.query(DataContractDb.version).filter(
                DataContractDb.version_family_id == family_id
            ).all()
        }
        if new_version and new_version in existing_versions:
            # A version the user asked for is never changed behind their back
            raise OdcsUpgradeVersionTakenError(new_version)
        while resolved_version in existing_versions:
            resolved_version = self._bump_semver(resolved_version, 'patch')

        summary = change_summary or f"Upgrade ODCS {source.api_version} -> {target_api_version}"

        from src.common.odcs_validation import get_odcs_validation_issues, issues_not_in
        # The errors the source's document already has, against its own schema
        source_issues = get_odcs_validation_issues(
            self.build_odcs_from_db(source, db, for_export=True),
            api_version=source.api_version)

        # One transaction: the clone (all nested entities) on the new apiVersion,
        # its library rules renamed to the new version's metrics, and the check
        # that its export has no errors of that version the source didn't have.
        # Nothing is stored when the check fails.
        try:
            new_contract = self.clone_contract_for_new_version(
                db=db,
                contract_id=contract_id,
                new_version=resolved_version,
                change_summary=summary,
                current_user=current_user,
                api_version=target_api_version,
                commit=False,
            )
            new_contract.updated_by = current_user
            self._rename_legacy_library_rules(db, new_contract.id, target_api_version)
            db.flush()
            db.expire(new_contract)

            exported = self.build_odcs_from_db(new_contract, db, for_export=True)
            introduced, kept = issues_not_in(
                get_odcs_validation_issues(exported, api_version=target_api_version),
                source_issues)
            if introduced:
                raise OdcsUpgradeInvalidError(target_api_version, introduced)
            if kept and warnings is not None:
                warnings.append(_preexisting_errors_warning(
                    target_api_version, source.api_version, kept))
            db.commit()
        except Exception:
            db.rollback()
            raise

        db.refresh(new_contract)
        self._update_search_index(new_contract, db)
        return new_contract

    @staticmethod
    def _contract_quality_checks(db, contract_id: str):
        """A contract's quality checks with their target: (check, schema object
        name, property name or None, property ``required`` or None)."""
        from src.db_models.data_contracts import DataQualityCheckDb
        return (
            db.query(DataQualityCheckDb, SchemaObjectDb.name, SchemaPropertyDb.name,
                     SchemaPropertyDb.required)
            .join(SchemaObjectDb, DataQualityCheckDb.object_id == SchemaObjectDb.id)
            .outerjoin(SchemaPropertyDb, DataQualityCheckDb.property_id == SchemaPropertyDb.id)
            .filter(SchemaObjectDb.contract_id == contract_id)
            .order_by(SchemaObjectDb.name, DataQualityCheckDb.property_id.isnot(None),
                      SchemaPropertyDb.name, DataQualityCheckDb.name, DataQualityCheckDb.id)
            .all()
        )

    @staticmethod
    def _quality_rule_api(check, object_name: Optional[str], property_name: Optional[str]) -> 'QualityRule':
        """A stored check as the API's ``QualityRule``, with its origin, rule status
        and fingerprint (#1101)."""
        from src.models.data_contracts_api import QualityRule
        from src.utils.quality_rule_model import (
            DEFAULT_ORIGIN, arguments_value, is_library, rule_fingerprint, rule_status,
        )
        status = None
        if is_library(check.type):
            status = rule_status(check.metric, check.rule)
        return QualityRule(
            id=check.stable_id,
            name=check.name,
            description=check.description,
            level=check.level,
            dimension=check.dimension,
            business_impact=check.business_impact,
            severity=check.severity,
            type=check.type,
            method=check.method,
            schedule=check.schedule,
            scheduler=check.scheduler,
            unit=check.unit,
            tags=check.tags,
            metric=check.metric,
            arguments=arguments_value(check.arguments),
            rule=check.rule,
            query=check.query,
            engine=check.engine,
            # The string, or an object's JSON text, as the forms edit it
            implementation=implementation_page_text(check.implementation),
            must_be=check.must_be,
            must_not_be=check.must_not_be,
            must_be_gt=check.must_be_gt,
            must_be_ge=check.must_be_ge,
            must_be_lt=check.must_be_lt,
            must_be_le=check.must_be_le,
            must_be_between_min=check.must_be_between_min,
            must_be_between_max=check.must_be_between_max,
            must_not_between_min=check.must_not_between_min,
            must_not_between_max=check.must_not_between_max,
            origin=check.origin or DEFAULT_ORIGIN,
            check_id=check.id,
            fingerprint=rule_fingerprint(check, object_name, property_name),
            rule_status=status,
            schema_object=object_name,
            property=property_name,
        )

    def quality_rule_validation(self, db, contract_id: str) -> Dict[str, Any]:
        """Unknown rule names and conflicts between sources on a contract's quality
        rules (#1101), and the rules DQX can't run, with the code of the reason
        (#2235). The caller has checked the contract may be read."""
        from dataclasses import asdict
        from src.utils.odcs_dqx_translator import (
            UNMAPPABLE_METRIC_UNKNOWN, RuleTarget as DqxTarget, translate_rules,
        )
        from src.utils.quality_rule_model import RuleTarget, find_conflicts, unknown_rules

        rows = self._contract_quality_checks(db, contract_id)
        targets = [
            RuleTarget(check=check, schema_object=object_name, property=property_name,
                       property_required=required if property_name is not None else None)
            for check, object_name, property_name, required in rows
        ]
        translation = translate_rules(
            (check, DqxTarget(schema_object=object_name, property=property_name, contract_id=contract_id))
            for check, object_name, property_name, _required in rows
        )
        return {
            'unknown_rules': [asdict(u) for u in unknown_rules(targets)],
            'conflicts': [asdict(c) for c in find_conflicts(targets)],
            # an unknown name is listed above already
            'not_executable': [asdict(u) for u in translation.unmappable if u.code != UNMAPPABLE_METRIC_UNKNOWN],
        }

    @staticmethod
    def _rename_legacy_library_rules(db, contract_id: str, api_version: str) -> None:
        """Store a contract's v3.0.x library rule names (``nullCheck`` ...) as
        the metrics of ``api_version`` when it has them (v3.1.0 on)."""
        from src.db_models.data_contracts import DataQualityCheckDb, SchemaObjectDb
        from src.utils.odcs_quality_operators import uses_metric, library_metric
        from src.utils.quality_rule_model import library_columns

        if not uses_metric(api_version):
            return
        checks = (
            db.query(DataQualityCheckDb)
            .join(SchemaObjectDb, DataQualityCheckDb.object_id == SchemaObjectDb.id)
            .filter(SchemaObjectDb.contract_id == contract_id)
            .filter(DataQualityCheckDb.type == 'library')
            .filter(DataQualityCheckDb.rule.isnot(None))
            .all()
        )
        for check in checks:
            metric = library_metric(check.rule)
            if check.metric and metric != check.metric:
                continue  # its own metric says what it measures; the legacy name stays
            if metric != check.rule:
                check.rule = metric
            known, _ = library_columns(check.metric, check.rule)
            if known and not check.metric:
                check.metric = known

    def commit_personal_draft(
        self,
        db,
        draft_id: str,
        new_version: str,
        change_summary: str,
        current_user: str,
        caller_email: Optional[str] = None,
    ) -> DataContractDb:
        """Commit a personal draft to team/project visibility (tier 2).
        
        This promotes a personal draft from tier 1 (only owner can see) to
        tier 2 (team/project members can see). The draft_owner_id is cleared
        and the version is updated to the final semver.
        
        Args:
            db: Database session
            draft_id: ID of the personal draft to commit
            new_version: Final semantic version (e.g., "1.1.0")
            change_summary: Summary of changes in this version
            current_user: Username of the user committing (must be draft owner)
            caller_email: The same user's email; either one may own the draft
            
        Returns:
            The updated contract database object
            
        Raises:
            ValueError: If draft not found
            PermissionError: If user is not the draft owner
        """
        import re
        
        # Validate semantic version format
        if not re.match(r'^\d+\.\d+\.\d+$', new_version):
            raise ValueError("new_version must be in format X.Y.Z (e.g., 1.1.0)")
        
        # Get the draft
        draft = data_contract_repo.get(db, id=draft_id)
        if not draft:
            raise ValueError("Draft not found")
        
        # Verify user is the draft owner, by username or email (owns_draft)
        if not owns_draft(draft, caller_identities(caller_email, current_user)):
            raise PermissionError("Only the draft owner can commit this draft")
        
        # Verify it's actually a personal draft
        if draft.draft_owner_id is None:
            raise ValueError("This contract is not a personal draft")

        # Only in the first stage of its lifecycle: a stamp left on a contract that
        # moved on (proposed, active, ...) is no personal draft (#2002)
        self._require_personal_draft_stage(db, draft, 'commit')
        
        was_personal_draft = self._is_personal_draft(draft)
        try:
            # Update version and promote to team visibility
            draft.version = new_version
            draft.change_summary = change_summary
            draft.draft_owner_id = None  # Promote from tier 1 (personal) to tier 2 (team)
            # publication_scope stays none until an explicit marketplace publish
            draft.updated_by = current_user
            
            db.commit()
            db.refresh(draft)
            
            logger.info(f"Personal draft {draft_id} committed as version {new_version} by {current_user}")
            # Shared now: delivered (its creation wasn't)
            from src.controller.delivery_service import DeliveryChangeType
            self._queue_delivery_if_published(
                draft, was_personal_draft, DeliveryChangeType.CONTRACT_UPDATE, user=current_user,
            )
        except Exception as e:
            db.rollback()
            logger.error(f"Error committing personal draft {draft_id}: {e}", exc_info=True)
            raise

        # The committed version is visible to the team now, so it is found in
        # search right away, as a version made by the clone is; a personal
        # draft is never indexed.
        self._update_search_index(draft, db)
        return draft

    def get_diff_from_parent(
        self,
        db,
        contract_id: str
    ) -> Dict[str, Any]:
        """Get diff between a contract and its parent, with version suggestion.
        
        Used for the commit flow to show users what changed and suggest
        an appropriate version bump.
        
        Args:
            db: Database session
            contract_id: ID of the contract to compare (typically a personal draft)
            
        Returns:
            Dict with:
            - parent_version: Version of the parent contract
            - parent_status: Status of the parent contract
            - suggested_bump: "major", "minor", or "patch"
            - suggested_version: Calculated next version based on bump
            - analysis: Full change analysis from ContractChangeAnalyzer
            
        Raises:
            ValueError: If contract not found or has no parent
        """
        # Get the contract
        contract = data_contract_repo.get_with_all(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        if not contract.parent_contract_id:
            raise ValueError("Contract has no parent to compare against")
        
        # Get the parent contract
        parent = data_contract_repo.get_with_all(db, id=contract.parent_contract_id)
        if not parent:
            raise ValueError("Parent contract not found")
        
        # Convert both to dicts for comparison
        contract_dict = self._contract_db_to_dict(contract, db)
        parent_dict = self._contract_db_to_dict(parent, db)
        
        # Run change analysis
        analysis_result = self.compare_contracts(parent_dict, contract_dict)
        
        # Calculate suggested version
        suggested_version = self._calculate_next_version(
            parent.version,
            analysis_result.get('version_bump', 'patch')
        )
        
        return {
            'parent_version': parent.version,
            'parent_status': parent.status,
            'suggested_bump': analysis_result.get('version_bump', 'patch'),
            'suggested_version': suggested_version,
            'analysis': analysis_result
        }

    def _calculate_next_version(self, current_version: str, bump_type: str) -> str:
        """Calculate the next version based on bump type.
        
        Args:
            current_version: Current semver (e.g., "1.2.3")
            bump_type: "major", "minor", or "patch"
            
        Returns:
            Next version string
        """
        import re
        match = re.match(r'^(\d+)\.(\d+)\.(\d+)', current_version)
        if not match:
            return "1.0.0"
        
        major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
        
        if bump_type == 'major':
            return f"{major + 1}.0.0"
        elif bump_type == 'minor':
            return f"{major}.{minor + 1}.0"
        else:  # patch
            return f"{major}.{minor}.{patch + 1}"

    def discard_personal_draft(
        self,
        db,
        draft_id: str,
        current_user: str,
        caller_email: Optional[str] = None,
    ) -> bool:
        """Discard a personal draft (delete it and all its child entities).
        
        Args:
            db: Database session
            draft_id: ID of the personal draft to discard
            current_user: Username of the user discarding (must be draft owner)
            caller_email: The same user's email; either one may own the draft
            
        Returns:
            True if successfully discarded
            
        Raises:
            ValueError: If draft not found
            PermissionError: If user is not the draft owner
        """
        # Get the draft
        draft = data_contract_repo.get(db, id=draft_id)
        if not draft:
            raise ValueError("Draft not found")
        
        # Verify user is the draft owner, by username or email (owns_draft)
        if not owns_draft(draft, caller_identities(caller_email, current_user)):
            raise PermissionError("Only the draft owner can discard this draft")
        
        # Verify it's actually a personal draft
        if draft.draft_owner_id is None:
            raise ValueError("This contract is not a personal draft")

        # Only in the first stage of its lifecycle: a stamp left on a contract that
        # moved on (proposed, active, ...) is no personal draft (#2002)
        self._require_personal_draft_stage(db, draft, 'discard')
        
        try:
            # What the draft stores in the polymorphic tables (comments, tags,
            # subscriptions, links, ...) goes with it, in the same transaction, as on
            # a contract delete; a later contract with the same id starts clean (#1483)
            entity_domain_repo.remove_all_for_entity(db, entity_type="data_contract", entity_id=draft_id)
            remove_entity_data(db, entity_type="data_contract", entity_id=draft_id, user=current_user)
            # Delete the draft (cascade will handle child entities)
            db.delete(draft)
            db.commit()

            logger.info(f"Personal draft {draft_id} discarded by {current_user}")
            return True
            
        except Exception as e:
            db.rollback()
            logger.error(f"Error discarding personal draft {draft_id}: {e}", exc_info=True)
            raise
    
    def compare_contracts(
        self,
        old_contract: dict,
        new_contract: dict
    ) -> dict:
        """Analyze changes between two contract versions.
        
        Uses ContractChangeAnalyzer to compare ODCS-format contracts
        and identify breaking changes, new features, and version bump recommendations.
        
        Args:
            old_contract: Old contract version (ODCS format dict)
            new_contract: New contract version (ODCS format dict)
            
        Returns:
            Dict with change analysis including:
            - change_type: Type of change
            - version_bump: Recommended version bump
            - summary: Human-readable summary
            - breaking_changes, new_features, fixes: Lists of changes
            - schema_changes: Detailed schema-level changes
            - quality_rule_changes: Quality rule changes
            
        Raises:
            ValueError: If contracts are invalid
        """
        if not old_contract or not new_contract:
            raise ValueError("Both old_contract and new_contract are required")
        
        try:
            from src.utils.contract_change_analyzer import ContractChangeAnalyzer
            analyzer = ContractChangeAnalyzer()
            
            result = analyzer.analyze(old_contract, new_contract)
            
            return {
                "change_type": result.change_type.value,
                "version_bump": result.version_bump,
                "summary": result.summary,
                "breaking_changes": result.breaking_changes,
                "new_features": result.new_features,
                "fixes": result.fixes,
                "schema_changes": [
                    {
                        "change_type": sc.change_type,
                        "schema_name": sc.schema_name,
                        "field_name": sc.field_name,
                        "old_value": sc.old_value,
                        "new_value": sc.new_value,
                        "severity": sc.severity.value
                    }
                    for sc in result.schema_changes
                ],
                "quality_rule_changes": result.quality_rule_changes
            }
        except Exception as e:
            logger.error(f"Error comparing contracts: {e}", exc_info=True)
            raise
    
    def get_contract_versions(
        self,
        db,
        contract_id: str,
        *,
        user_email: Optional[str] = None,
        is_admin: bool = False,
        user_username: Optional[str] = None,
    ) -> list:
        """Get every visible version of a contract's family, newest first.

        Uses the canonical ``version_family_id`` grouping key (PRD #442):
        one indexed equality lookup returns every member of the family.
        Replaces the old ``base_name``/``name`` heuristic which left
        cross-clone families fragmented depending on which clone path
        produced them.

        Args:
            db: Database session
            contract_id: Any contract ID in the family.
            user_email: Caller email (for personal-draft visibility).
            is_admin: If True, bypasses the personal-draft filter.
            user_username: Caller username; a draft owned by it or by
                ``user_email`` is the caller's (:func:`owns_draft`).

        Returns:
            List of DataContractDb objects ordered by created_at DESC.

        Raises:
            ValueError: If contract not found.
        """
        source_contract = data_contract_repo.get(db, id=contract_id)
        if not source_contract:
            raise ValueError("Contract not found")

        family_id = getattr(source_contract, 'version_family_id', None) or source_contract.id
        return data_contract_repo.get_family_versions(
            db,
            family_id=family_id,
            user_email=user_email,
            is_admin=is_admin,
            user_identities=caller_identities(user_email, user_username),
        )
    
    def get_version_history(
        self,
        db,
        contract_id: str
    ) -> dict:
        """Get version history lineage for a contract.
        
        Returns the full version tree with parent-child relationships:
        - current: The requested contract
        - parent: Parent contract if exists
        - children: All child versions
        - siblings: Other versions from same parent
        
        Args:
            db: Database session
            contract_id: Contract ID to get history for
            
        Returns:
            Dict with current, parent, children, and siblings contracts
            
        Raises:
            ValueError: If contract not found
        """
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        # Build version history
        history = {
            "current": contract,
            "parent": None,
            "children": [],
            "siblings": []
        }
        
        # Get parent
        if contract.parent_contract_id:
            parent = data_contract_repo.get(db, id=contract.parent_contract_id)
            if parent:
                history["parent"] = parent
                
                # Get siblings (other children of same parent)
                siblings = db.query(DataContractDb).filter(
                    DataContractDb.parent_contract_id == parent.id,
                    DataContractDb.id != contract_id
                ).order_by(DataContractDb.created_at.desc()).all()
                history["siblings"] = siblings
        
        # Get children
        children = db.query(DataContractDb).filter(
            DataContractDb.parent_contract_id == contract_id
        ).order_by(DataContractDb.created_at.desc()).all()
        history["children"] = children
        
        return history
    
    def create_new_version(
        self,
        db,
        contract_id: str,
        new_version: str,
        current_user: Optional[str] = None
    ) -> DataContractDb:
        """Create a new version of a contract with basic metadata cloning.
        
        This is a lightweight version creation that clones core metadata, the
        domain assignments and the tag assignments, without nested entities.
        For a complete deep clone, use clone_contract_for_new_version().
        
        Args:
            db: Database session
            contract_id: Source contract ID
            new_version: New version string
            current_user: Username creating the version
            
        Returns:
            The newly created contract database object
            
        Raises:
            ValueError: If contract not found or new_version not provided
        """
        if not new_version:
            raise ValueError("new_version is required")
        
        # Get original contract
        original = data_contract_repo.get(db, id=contract_id)
        if not original:
            raise ValueError("Contract not found")
        
        # Create clone with new version.
        # parent_contract_id encodes lineage; version_family_id is inherited
        # so the whole family is reachable via one indexed equality lookup.
        # Previously neither was set on this lightweight path, which caused
        # the detail-view version selector to hide itself (see PRD #442).
        # The clone keeps the lifecycle and starts in its first stage.
        group_id, initial_key = lifecycle_service.initial_stage_of(
            db, 'data_contract', original
        )
        clone = DataContractDb(
            name=original.name,
            version=new_version,
            status=initial_key,
            owner_team_id=original.owner_team_id,
            kind=original.kind,
            api_version=original.api_version,
            tenant=original.tenant,
            data_product=original.data_product,
            description_usage=original.description_usage,
            description_purpose=original.description_purpose,
            description_limitations=original.description_limitations,
            parent_contract_id=original.id,
            version_family_id=original.version_family_id,
            lifecycle_stage_group_id=group_id,
            created_by=current_user,
            updated_by=current_user,
        )
        db.add(clone)
        db.flush()

        # Copy the original's domain assignments onto the clone.
        original_domains = entity_domain_repo.get_domains_for_entity(
            db, entity_type="data_contract", entity_id=original.id
        )
        if original_domains:
            entity_domain_repo.set_domains_for_entity(
                db, entity_type="data_contract", entity_id=clone.id,
                domain_ids=[d.domain_id for d in original_domains],
                primary_domain_id=next((d.domain_id for d in original_domains if d.is_primary), None),
                assigned_by=current_user,
            )
        # Copy the tags the page shows, with their values, as for domains (#1484).
        from src.repositories.tags_repository import entity_tag_repo
        entity_tag_repo.copy_tags_for_entity(
            db, source_id=str(original.id), target_id=str(clone.id),
            entity_type="data_contract", assigned_by=current_user,
        )

        db.commit()
        db.refresh(clone)

        self._update_search_index(clone, db)
        return clone
    
    # ============================================================================
    # Workflow Request/Response Methods
    # ============================================================================
    
    def request_steward_review(
        self,
        db,
        notifications_manager,
        contract_id: str,
        requester_email: str,
        message: Optional[str] = None,
        current_user: Optional[str] = None
    ) -> dict:
        """Request a data steward review for a contract via workflow.
        
        Transitions DRAFT→PROPOSED, fires ON_REQUEST_REVIEW trigger to execute
        configured workflows for notifications and approvals.
        
        Args:
            db: Database session
            notifications_manager: Notifications manager instance (kept for backward compat)
            contract_id: Contract ID to request review for
            requester_email: Email of user requesting review
            message: Optional message to stewards
            current_user: Username requesting review
            
        Returns:
            Dict with status, message, and workflow execution info
            
        Raises:
            ValueError: If contract not found or invalid status
        """
        from src.common.workflow_triggers import (
            get_trigger_registry, request_submitted_message, request_workflow_outcome,
        )
        from src.models.process_workflows import EntityType

        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        from_status = (contract.status or '').lower()
        if lifecycle_service.category_of(db, 'data_contract', contract) != 'draft':
            raise ValueError(f"Cannot request review from status {contract.status}. Must be DRAFT.")

        # A contract must describe at least one schema object before it can be
        # proposed for review — there is nothing for a steward to review on an
        # empty draft. Block the transition and leave the contract in draft
        # (ONT-NEG-005).
        schema_object_count = (
            db.query(SchemaObjectDb)
            .filter(SchemaObjectDb.contract_id == contract_id)
            .count()
        )
        if schema_object_count == 0:
            raise ReviewSchemaRequiredError()

        # Transition to PROPOSED through transition_status, so the lifecycle
        # check and the before_status_change gates run (a gate refusal raises
        # its coded error here). The same commit clears the personal-draft
        # owner, so the contract is promoted from tier-1 (creator-only) to
        # organisation visibility together with its new status; a contract
        # under steward review must be discoverable by stewards and other team
        # members, not just its author (PRD #442).
        contract = self.transition_status(
            db=db, contract_id=contract_id,
            new_status=lifecycle_service.resolve_action(
                db, 'data_contract', contract, 'submit_review'
            ),
            current_user=current_user, also_set={'draft_owner_id': None},
        )
        self._update_search_index(contract, db)
        
        now = utc_now()
        request_id = str(uuid4())

        # NOTE: a proposed contract surfaces to stewards through two real paths,
        # so we deliberately do NOT create a data-asset review record here:
        #   1. GET /api/approvals/queue lists every contract in proposed/
        #      under_review status (see ApprovalsManager.get_approvals_queue),
        #      and the steward acts on it via the contract approve/reject
        #      endpoints.
        #   2. The ON_REQUEST_REVIEW trigger below runs any configured review
        #      workflow (notifications, approval routing).
        # The /data-asset-reviews surface is for Unity Catalog assets (tables,
        # views, functions) and needs an explicit reviewer; routing a contract
        # there would require a steward-assignment policy that doesn't exist
        # yet. A previous stub here constructed an in-memory ReviewedAsset and
        # logged "Created asset review record" without ever persisting it —
        # misleading dead code that is removed.

        # Fire the ON_REQUEST_REVIEW trigger
        trigger_registry = get_trigger_registry(db)
        executions = trigger_registry.on_request_review(
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            entity_name=contract.name,
            entity_data={
                "contract_id": contract_id,
                "contract_name": contract.name,
                "from_status": from_status,
                "to_status": contract.status,
                "message": message,
                "request_id": request_id,
            },
            user_email=requester_email,
        )
        outcome = request_workflow_outcome(executions)
        
        # Change log entry
        from src.controller.change_log_manager import change_log_manager
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action="review_requested",
            username=current_user,
            details={
                "requester_email": requester_email,
                "message": message,
                "from_status": from_status,
                "to_status": contract.status,
                "timestamp": now.isoformat(),
                "summary": f"Review requested by {requester_email}" + (f": {message}" if message else ""),
                **outcome,
            },
        )
        
        # Build response
        result = {
            "status": contract.status, 
            "message": request_submitted_message("Review", outcome),
            "request_id": request_id,
        }
        result.update({k: v for k, v in outcome.items() if k != "workflow_triggered"})
        
        return result
    
    def set_publication_scope(self, db, contract_id: str, scope: str,
                              current_user: Optional[str] = None):
        """Set a contract's marketplace publication scope and return the contract row.

        Publishing (any scope but ``none``) needs an ``approved`` or ``active``
        contract and fires ``on_publish`` when it wasn't published yet; ``none``
        unpublishes it and fires ``on_unpublish`` when it was published.

        Raises:
            ValueError: If the contract is not found or can't be published
        """
        from datetime import datetime, timezone
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType as WFEntityType

        contract_db = data_contract_repo.get(db, id=contract_id)
        if not contract_db:
            raise ValueError("Contract not found")
        was_published = (contract_db.publication_scope or "none").lower() != "none"

        if scope != "none":
            # An active-category stage or the approve action's stage (approved)
            if not lifecycle_service.contract_publishable(db, contract_db):
                raise ValueError(
                    "Contract must be active or approved to publish. "
                    f"Current status: {contract_db.status}"
                )
            if not was_published:
                # The before_publish gates (#996), before anything is written
                from src.common.workflow_triggers import publish_gate_inputs, run_publish_gates
                run_publish_gates(db, entity_type=WFEntityType.DATA_CONTRACT,
                                  user_email=current_user, **publish_gate_inputs(contract_db))
            contract_db.publication_scope = scope
            if not was_published:
                # A scope change keeps who published it and when
                contract_db.published_at = datetime.now(timezone.utc)
                contract_db.published_by = current_user
        else:
            contract_db.publication_scope = "none"
            contract_db.published_at = None
            contract_db.published_by = None
        db.add(contract_db)
        db.commit()
        db.refresh(contract_db)

        try:
            registry = get_trigger_registry(db)
            if scope != "none" and not was_published:
                registry.on_publish(
                    entity_type=WFEntityType.DATA_CONTRACT,
                    entity_id=contract_id,
                    entity_name=contract_db.name,
                    entity_data={
                        "name": contract_db.name,
                        "status": contract_db.status,
                        "publication_scope": scope,
                        "published_by": current_user,
                    },
                    user_email=current_user,
                )
            elif scope == "none" and was_published:
                registry.on_unpublish(
                    WFEntityType.DATA_CONTRACT,
                    contract_id,
                    entity_name=contract_db.name,
                    user_email=current_user,
                )
        except Exception:
            # The publication is committed; its on_publish / on_unpublish
            # workflows didn't run, so log it as an error
            logger.exception("Publication trigger failed for data contract %s", contract_id)

        return contract_db

    def request_publish(
        self,
        db,
        notifications_manager,
        contract_id: str,
        requester_email: str,
        justification: Optional[str] = None,
        current_user: Optional[str] = None,
        requested_scope: str = "organization",
    ) -> dict:
        """Request to publish an APPROVED contract to the marketplace via workflow.
        
        Fires ON_REQUEST_PUBLISH trigger to execute configured workflows
        for notifications and approvals.
        
        Args:
            db: Database session
            notifications_manager: Notifications manager instance (kept for backward compat)
            contract_id: Contract ID to request publish for
            requester_email: Email of user requesting publish
            justification: Optional justification
            current_user: Username requesting publish
            requested_scope: Target publication scope (e.g. organization, domain)
            
        Returns:
            Dict with message and workflow execution info
            
        Raises:
            ValueError: If contract not found, invalid status, or already published
        """
        from src.common.workflow_triggers import (
            get_trigger_registry, request_submitted_message, request_workflow_outcome,
        )
        from src.models.process_workflows import EntityType
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        current_status = (contract.status or '').lower()
        # The same rule as publishing: an active-category stage or approved
        if not lifecycle_service.contract_publishable(db, contract):
            raise ValueError(
                f"Cannot request publish from status {contract.status}. "
                "Must be approved or active."
            )
        
        pub_scope = (contract.publication_scope or "none").lower()
        if pub_scope != "none":
            raise ValueError("Contract is already published to marketplace.")
        
        now = utc_now()
        request_id = str(uuid4())
        
        # Fire the ON_REQUEST_PUBLISH trigger
        trigger_registry = get_trigger_registry(db)
        executions = trigger_registry.on_request_publish(
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            entity_name=contract.name,
            entity_data={
                "contract_id": contract_id,
                "contract_name": contract.name,
                "current_status": current_status,
                "justification": justification,
                "request_id": request_id,
                "requested_scope": requested_scope,
            },
            user_email=requester_email,
        )
        outcome = request_workflow_outcome(executions)
        
        # Change log entry
        from src.controller.change_log_manager import change_log_manager
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action="publish_requested",
            username=current_user,
            details={
                "requester_email": requester_email,
                "justification": justification,
                "requested_scope": requested_scope,
                "timestamp": now.isoformat(),
                "summary": f"Publish requested by {requester_email}" + (f": {justification}" if justification else ""),
                **outcome,
            },
        )
        
        # Build response
        result = {
            "message": request_submitted_message("Publish", outcome),
            "request_id": request_id,
        }
        result.update({k: v for k, v in outcome.items() if k != "workflow_triggered"})
        
        return result
    
    def request_deploy(
        self,
        db,
        notifications_manager,
        deployment_manager,
        current_user_obj,
        contract_id: str,
        requester_email: str,
        catalog: Optional[str] = None,
        database_schema: Optional[str] = None,
        message: Optional[str] = None,
        current_user: Optional[str] = None
    ) -> dict:
        """Request approval to deploy a contract to Unity Catalog.
        
        Validates deployment policy and creates notifications/change log.
        
        Args:
            db: Database session
            notifications_manager: Notifications manager instance
            deployment_manager: Deployment policy manager instance
            current_user_obj: Current user object (for policy validation)
            contract_id: Contract ID to request deploy for
            requester_email: Email of user requesting deploy
            catalog: Target catalog
            database_schema: Target schema
            message: Optional message
            current_user: Username requesting deploy
            
        Returns:
            Dict with message
            
        Raises:
            ValueError: If contract not found or deployment policy violated
        """
        from src.models.notifications import NotificationType, Notification
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        # Validate deployment target against user's policy
        if catalog:
            user_policy = deployment_manager.get_effective_policy(current_user_obj)
            
            is_valid, error_msg = deployment_manager.validate_deployment_target(
                policy=user_policy,
                catalog=catalog,
                schema=database_schema
            )
            
            if not is_valid:
                logger.warning(
                    f"Deployment request denied for {requester_email} to {catalog}"
                    f"{('.' + database_schema) if database_schema else ''}: {error_msg}"
                )
                raise ValueError(error_msg)
            
            logger.info(
                f"Deployment target validated for {requester_email}: "
                f"{catalog}{('.' + database_schema) if database_schema else ''}"
            )
        
        now = utc_now()
        
        # Change log entry
        from src.controller.change_log_manager import change_log_manager
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action="deploy_requested",
            username=current_user,
            details={
                "requester_email": requester_email,
                "catalog": catalog,
                "schema": database_schema,
                "message": message,
                "timestamp": now.isoformat(),
                "summary": f"Deploy requested by {requester_email}" + 
                          (f" to {catalog}.{database_schema}" if catalog and database_schema else ""),
            },
        )
        
        # --- Trigger workflow for deploy request --- #
        try:
            from src.common.workflow_triggers import get_trigger_registry
            from src.models.process_workflows import EntityType
            
            trigger_registry = get_trigger_registry(db)
            entity_data = {
                "contract_id": contract_id,
                "contract_name": contract.name,
                "requester_email": requester_email,
                "catalog": catalog,
                "schema": database_schema,
                "message": message,
            }
            
            executions = trigger_registry.on_request_deploy(
                entity_type=EntityType.DATA_CONTRACT,
                entity_id=contract_id,
                entity_name=contract.name,
                entity_data=entity_data,
                user_email=requester_email,
                blocking=True,
            )
            
            if executions:
                logger.info(f"Triggered {len(executions)} workflow(s) for deploy request")
                return {"message": "Deploy request submitted. Workflow triggered for approval."}
        except Exception as workflow_err:
            logger.error(f"Failed to trigger workflow for deploy request: {workflow_err}", exc_info=True)
        
        # Fallback to direct notification if no workflow configured
        # Notify requester (receipt)
        requester_note = Notification(
            id=str(uuid4()),
            created_at=now,
            type=NotificationType.INFO,
            title="Deploy Request Submitted",
            subtitle=f"Contract: {contract.name}",
            description=f"Your deployment request has been submitted for approval.{' Target: ' + catalog + '.' + database_schema if catalog and database_schema else ''}",
            recipient=requester_email,
            can_delete=True,
        )
        notifications_manager.create_notification(notification=requester_note, db=db)
        
        # Notify admins
        admin_note = Notification(
            id=str(uuid4()),
            created_at=now,
            type=NotificationType.ACTION_REQUIRED,
            title="Contract Deployment Request",
            subtitle=f"From: {requester_email}",
            description=f"Deploy request for contract '{contract.name}' (ID: {contract_id})" + 
                        (f"\nTarget: {catalog}.{database_schema}" if catalog and database_schema else "") +
                        (f"\nMessage: {message}" if message else ""),
            recipient="Admin",
            action_type="handle_deploy_request",
            action_payload={
                "contract_id": contract_id,
                "contract_name": contract.name,
                "requester_email": requester_email,
                "catalog": catalog,
                "schema": database_schema,
            },
            can_delete=False,
        )
        notifications_manager.create_notification(notification=admin_note, db=db)
        logger.info("No workflow configured; sent direct deploy request notifications")
        
        return {"message": "Deploy request submitted successfully"}
    
    def handle_review_response(
        self,
        db,
        notifications_manager,
        contract_id: str,
        reviewer_email: str,
        decision: str,
        message: Optional[str] = None,
        current_user: Optional[str] = None
    ) -> dict:
        """Handle a steward's review decision (approve/reject/clarify).
        
        Updates contract status, asset review, notifications, and change log.
        
        Args:
            db: Database session
            notifications_manager: Notifications manager instance
            contract_id: Contract ID
            reviewer_email: Email of reviewer
            decision: Decision ('approve', 'reject', or 'clarify')
            message: Optional reviewer message
            current_user: Username handling review
            
        Returns:
            Dict with status and message
            
        Raises:
            ValueError: If contract not found, invalid decision, or invalid status
        """
        from src.models.notifications import NotificationType, Notification
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        decision = decision.lower()
        if decision not in ('approve', 'reject', 'clarify'):
            raise ValueError("Decision must be 'approve', 'reject', or 'clarify'")
        
        from_status = (contract.status or '').lower()
        now = utc_now()
        
        # Update contract status based on decision, through transition_status
        # so the lifecycle check and the before_status_change gates run
        in_review = lifecycle_service.awaits_review_decision(db, 'data_contract', contract)
        if decision == 'approve':
            if not in_review:
                raise ValueError(f"Cannot approve from status {contract.status}")
            contract = self.transition_status(
                db=db, contract_id=contract_id,
                new_status=lifecycle_service.resolve_action(
                    db, 'data_contract', contract, 'approve'
                ),
                current_user=current_user,
            )
            notification_title = "Contract Review Approved"
            notification_desc = f"Your contract '{contract.name}' has been approved by the data steward."
        elif decision == 'reject':
            if not in_review:
                raise ValueError(f"Cannot reject from status {contract.status}")
            # ODCS: rejected contracts return to draft for revisions
            contract = self.transition_status(
                db=db, contract_id=contract_id,
                new_status=lifecycle_service.resolve_action(
                    db, 'data_contract', contract, 'reject'
                ),
                current_user=current_user,
            )
            notification_title = "Contract Review Rejected"
            notification_desc = f"Your contract '{contract.name}' was rejected and needs revisions."
        else:  # clarify
            notification_title = "Contract Review Needs Clarification"
            notification_desc = f"The steward needs more information about your contract '{contract.name}'."
        
        if message:
            notification_desc += f"\n\nReviewer message: {message}"
        
        db.add(contract)
        db.flush()
        
        # Update asset review record
        try:
            logger.info(f"Asset review for contract {contract_id} updated to {decision}")
        except Exception as e:
            logger.warning(f"Failed to update asset review record: {e}")
        
        # Mark actionable notification as handled
        try:
            notifications_manager.handle_actionable_notification(
                db=db,
                action_type="handle_steward_review",
                action_payload={"contract_id": contract_id},
            )
        except Exception:
            pass
        
        # Find requester from change log
        requester_email = None
        try:
            from src.controller.change_log_manager import change_log_manager
            recent_changes = change_log_manager.get_changes_for_entity(db, "data_contract", contract_id, action="review_requested", limit=1)
            for change in recent_changes:
                if change.action == "review_requested":
                    requester_email = change.details.get("requester_email")
                    break
        except Exception:
            pass
        
        # Notify requester
        if requester_email:
            requester_note = Notification(
                id=str(uuid4()),
                created_at=now,
                type=NotificationType.INFO,
                title=notification_title,
                subtitle=f"Contract: {contract.name}",
                description=notification_desc,
                recipient=requester_email,
                can_delete=True,
            )
            notifications_manager.create_notification(notification=requester_note, db=db)
        
        # Change log entry
        from src.controller.change_log_manager import change_log_manager
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action=f"review_{decision}",
            username=current_user,
            details={
                "reviewer_email": reviewer_email,
                "decision": decision,
                "message": message,
                "from_status": from_status,
                "to_status": contract.status,
                "timestamp": now.isoformat(),
                "summary": f"Review {decision} by {reviewer_email}" + (f": {message}" if message else ""),
            },
        )
        
        if decision in ('approve', 'reject'):
            self._update_search_index(contract, db)
        return {"status": contract.status, "message": f"Review decision '{decision}' recorded successfully"}
    
    def handle_publish_response(
        self,
        db,
        notifications_manager,
        contract_id: str,
        approver_email: str,
        decision: str,
        message: Optional[str] = None,
        current_user: Optional[str] = None
    ) -> dict:
        """Handle a publish request decision (approve/deny).
        
        Updates publication_scope, notifications, and change log.
        
        Args:
            db: Database session
            notifications_manager: Notifications manager instance
            contract_id: Contract ID
            approver_email: Email of approver
            decision: Decision ('approve' or 'deny')
            message: Optional approver message
            current_user: Username handling publish request
            
        Returns:
            Dict with message
            
        Raises:
            ValueError: If contract not found, invalid decision, or invalid status
        """
        from datetime import datetime, timezone
        from src.models.notifications import NotificationType, Notification
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        decision = decision.lower()
        if decision not in ('approve', 'deny'):
            raise ValueError("Decision must be 'approve' or 'deny'")
        
        now = datetime.now(timezone.utc)
        
        # Resolve requester and requested publication scope from change log (one pass)
        requester_email = None
        request_open = False  # the latest request isn't decided yet (approved or denied)
        requested_scope = "organization"
        try:
            from src.controller.change_log_manager import change_log_manager
            recent_changes = change_log_manager.get_changes_for_entity(db, "data_contract", contract_id, action="publish_requested", limit=1)
            for change in recent_changes:
                if change.action == "publish_requested":
                    requester_email = change.details.get("requester_email")
                    requested_scope = change.details.get("requested_scope") or "organization"
                    # As for a product (#996): a request decided since (approved or
                    # denied) is closed, so the gates then run for the approver
                    request_open = not any(
                        decided and decided[0].timestamp >= change.timestamp
                        for decided in (
                            change_log_manager.get_changes_for_entity(
                                db, "data_contract", contract_id, action=closing, limit=1,
                            )
                            for closing in ("publish_approve", "publish_deny")
                        )
                    )
                    break
        except Exception:
            pass
        
        # Update publication based on decision
        if decision == 'approve':
            if not lifecycle_service.contract_publishable(db, contract):
                raise ValueError("Contract must be approved or active to publish")
            was_effectively_published = (contract.publication_scope or "none").lower() != "none"
            if not was_effectively_published:
                # The before_publish gates (#996), before anything is written
                from src.common.workflow_triggers import publish_gate_inputs, run_publish_gates
                from src.models.process_workflows import EntityType as WFEntityType
                # For the requester, as if they published it themselves
                gate_user = requester_email if request_open else None
                run_publish_gates(db, entity_type=WFEntityType.DATA_CONTRACT,
                                  user_email=gate_user or approver_email,
                                  **publish_gate_inputs(contract))
            contract.publication_scope = requested_scope
            if not was_effectively_published:
                # Approving a scope change keeps who published it and when
                contract.published_at = now
                contract.published_by = approver_email
            notification_title = "Contract Published to Marketplace"
            notification_desc = f"Your contract '{contract.name}' has been published to the marketplace."
        else:  # deny
            was_effectively_published = None
            notification_title = "Contract Publish Request Denied"
            notification_desc = f"Your publish request for contract '{contract.name}' was denied."
        
        if message:
            notification_desc += f"\n\nApprover message: {message}"
        
        db.add(contract)
        db.flush()

        # Fire on_publish trigger when newly published
        if decision == 'approve' and not was_effectively_published:
            try:
                from src.common.workflow_triggers import get_trigger_registry
                from src.models.process_workflows import EntityType as WFEntityType
                trigger_registry = get_trigger_registry(db)
                trigger_registry.on_publish(
                    entity_type=WFEntityType.DATA_CONTRACT,
                    entity_id=contract_id,
                    entity_name=contract.name,
                    entity_data={
                        "name": contract.name,
                        "status": contract.status,
                        "publication_scope": contract.publication_scope,
                        "published_at": contract.published_at.isoformat() if contract.published_at else None,
                        "published_by": contract.published_by,
                    },
                    user_email=approver_email,
                )
            except Exception:
                logger.exception("on_publish trigger failed for data contract %s", contract_id)
        
        # Mark actionable notification as handled
        try:
            notifications_manager.handle_actionable_notification(
                db=db,
                action_type="handle_publish_request",
                action_payload={"contract_id": contract_id},
            )
        except Exception:
            pass
        
        # Notify requester
        if requester_email:
            requester_note = Notification(
                id=str(uuid4()),
                created_at=now,
                type=NotificationType.INFO,
                title=notification_title,
                subtitle=f"Contract: {contract.name}",
                description=notification_desc,
                recipient=requester_email,
                can_delete=True,
            )
            notifications_manager.create_notification(notification=requester_note, db=db)
        
        # Change log entry
        from src.controller.change_log_manager import change_log_manager
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action=f"publish_{decision}",
            username=current_user,
            details={
                "approver_email": approver_email,
                "decision": decision,
                "message": message,
                "publication_scope": contract.publication_scope,
                "timestamp": now.isoformat(),
                "summary": f"Publish {decision} by {approver_email}" + (f": {message}" if message else ""),
            },
        )
        
        return {"message": f"Publish decision '{decision}' recorded successfully"}
    
    @staticmethod
    def _deploy_request_notifications(db, contract_id: str, *, lock: bool = False) -> List[Any]:
        """The contract's ``handle_deploy_request`` notifications (rows) and
        their payloads, as ``(row, payload)``.

        ``lock`` locks the rows until the transaction ends and reads them
        afresh (``populate_existing``), so two decisions are taken one after
        the other: the second one sees the ``handled`` the first one stored.
        """
        from src.db_models.notifications import NotificationDb

        query = db.query(NotificationDb).filter(
            NotificationDb.action_type == 'handle_deploy_request',
            NotificationDb.action_payload.contains(json.dumps(contract_id)),
        )
        if lock:
            query = query.populate_existing().with_for_update()
        out = []
        for row in query.all():
            try:
                payload = json.loads(row.action_payload or '{}')
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict) and payload.get('contract_id') == contract_id:
                out.append((row, payload))
        return out

    def deploy_request_access(
        self, db, notifications_manager, contract_id: str, user_info,
    ) -> Optional[str]:
        """Whether the user may decide a deployment request of the contract.

        ``'pending'``: the user is a recipient of one of its undecided
        ``handle_deploy_request`` notifications (today the Admin role), by the
        strict recipient check of workflow approvals (no broadcast; a group,
        role or ``user:`` / ``group:`` recipient as delivered; admins).
        ``'decided'``: only of requests already decided (``handled`` in the
        payload). None: of none, or the contract has no such request (one an
        ``on_request_deploy`` workflow handles is decided by its approval step).
        Reading a notification doesn't decide it: the bell marks it read on a
        click.
        """
        from src.models.notifications import Notification

        if not user_info:
            return None
        access = None
        for row, payload in self._deploy_request_notifications(db, contract_id):
            if not (row.recipient or row.recipient_role_id):
                continue
            if not notifications_manager.can_user_access_notification(
                db=db, notification=Notification.model_validate(row), user_info=user_info,
                strict=True,
            ):
                continue
            if not payload.get('handled'):
                return 'pending'
            access = 'decided'
        return access

    def is_own_deploy_request(self, db, contract_id: str, user_info) -> bool:
        """Whether the user requested the contract's undecided deployment request.

        The request goes to the Admin role, which its requester may hold; their
        own decision is refused, as owner approvals on the workflow side
        (``own_owner_approval``), unless they may waive separation of duties
        (the route decides). Email and username compare case-insensitively.
        """
        if not user_info:
            return False
        return self._requested_by(self._deploy_request_notifications(db, contract_id), user_info)

    @staticmethod
    def _requested_by(request_rows, user_info) -> bool:
        """Whether an undecided row of ``request_rows`` was requested by the user."""
        caller = {
            (getattr(user_info, 'email', None) or '').lower(),
            (getattr(user_info, 'username', None) or '').lower(),
        } - {''}
        return bool(caller) and any(
            not payload.get('handled')
            and str(payload.get('requester_email') or '').strip().lower() in caller
            for _, payload in request_rows
        )

    def handle_deploy_response(
        self,
        db,
        notifications_manager,
        contract_id: str,
        approver_email: str,
        decision: str,
        execute_deployment: bool = False,
        message: Optional[str] = None,
        current_user: Optional[str] = None,
        self_approval_override: bool = False,
        approver=None,
        may_waive_self_approval: bool = False,
    ) -> dict:
        """Handle a deploy request decision (approve/deny).

        Records the decision: updates notifications and the change log. Nothing
        is deployed; there is no deployment trigger yet. ``execute_deployment``
        is still accepted from older clients, logged and ignored, and the
        response says so in ``warnings``.

        Args:
            db: Database session
            notifications_manager: Notifications manager instance
            contract_id: Contract ID
            approver_email: Email of approver
            decision: Decision ('approve' or 'deny')
            execute_deployment: Ignored (see above)
            message: Optional approver message
            current_user: Username handling deploy request
            self_approval_override: The approver decides their own request (an
                admin waiving separation of duties). The change log entry
                records it as ``override``. Ignored when ``approver`` is given.
            approver: The deciding user. When given, whether it's their own
                request is decided here from the rows read under the lock
                (the route's check ran before it): their own request is refused
                unless ``may_waive_self_approval``, and a waived one is recorded
                as ``override``. The result's ``self_approval_override`` says
                which it was.
            may_waive_self_approval: The approver may waive separation of
                duties (``can_waive_separation_of_duties``; the route decides).

        Returns:
            Dict with message and, when ``execute_deployment`` was set, warnings

        Raises:
            ValueError: If contract not found or invalid decision
            DeployRequestAlreadyDecidedError: The request's notifications are
                all decided (read under a row lock, so of two concurrent
                decisions the second one gets this)
            DeployRequestOwnRequestError: ``approver`` requested it (read under
                the lock) and may not waive separation of duties
        """
        from src.models.notifications import NotificationType, Notification

        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")

        decision = decision.lower()
        if decision not in ('approve', 'deny'):
            raise ValueError("Decision must be 'approve' or 'deny'")

        # Decided once: lock the request's rows and re-check ``handled`` under
        # the lock (the route's check ran before it)
        request_rows = self._deploy_request_notifications(db, contract_id, lock=True)
        if request_rows and all(payload.get('handled') for _, payload in request_rows):
            raise DeployRequestAlreadyDecidedError()
        if approver is not None:
            self_approval_override = self._requested_by(request_rows, approver)
            if self_approval_override and not may_waive_self_approval:
                raise DeployRequestOwnRequestError()

        now = utc_now()
        response_message = f"Deploy decision '{decision}' recorded successfully"
        result = {"message": response_message}
        if approver is not None:
            result["self_approval_override"] = self_approval_override

        if execute_deployment:
            logger.warning(
                "Deploy decision for contract %s asked to execute the deployment; "
                "ignored, there is no deployment trigger",
                contract_id,
            )
            result["warnings"] = [{
                "code": DEPLOYMENT_NOT_AVAILABLE_CODE,
                "message": "execute_deployment is ignored: approving a deployment request "
                           "records the decision and doesn't deploy anything.",
                "params": {},
            }]

        if decision == 'approve':
            notification_title = "Contract Deployment Approved"
            notification_desc = f"Your contract '{contract.name}' deployment was approved."
        else:  # deny
            notification_title = "Contract Deployment Denied"
            notification_desc = f"Your deployment request for contract '{contract.name}' was denied."

        if message:
            notification_desc += f"\n\nApprover message: {message}"
        
        # The request is decided: its notifications no longer let anyone decide it
        for row, payload in request_rows:
            if payload.get('handled'):
                continue
            payload.update({
                'handled': True, 'decision': decision, 'handled_by': approver_email,
                'handled_at': now.isoformat(),
            })
            row.action_payload = json.dumps(payload)
            row.read = True
            db.add(row)

        # Mark actionable notification as handled
        try:
            notifications_manager.handle_actionable_notification(
                db=db,
                action_type="handle_deploy_request",
                action_payload={"contract_id": contract_id},
            )
        except Exception:
            pass
        
        # Find requester from change log
        requester_email = None
        try:
            from src.controller.change_log_manager import change_log_manager
            recent_changes = change_log_manager.get_changes_for_entity(db, "data_contract", contract_id, action="deploy_requested", limit=1)
            for change in recent_changes:
                if change.action == "deploy_requested":
                    requester_email = change.details.get("requester_email")
                    break
        except Exception:
            pass
        
        # Notify requester
        if requester_email:
            requester_note = Notification(
                id=str(uuid4()),
                created_at=now,
                type=NotificationType.INFO,
                title=notification_title,
                subtitle=f"Contract: {contract.name}",
                description=notification_desc,
                recipient=requester_email,
                can_delete=True,
            )
            notifications_manager.create_notification(notification=requester_note, db=db)
        
        # Change log entry
        from src.controller.change_log_manager import change_log_manager
        summary = f"Deploy {decision} by {approver_email}"
        if self_approval_override:
            summary += " (own request, admin override)"
        details = {
            "approver_email": approver_email,
            "decision": decision,
            "execute_deployment": execute_deployment,
            "message": message,
            "timestamp": now.isoformat(),
            "summary": summary + (f": {message}" if message else ""),
        }
        if self_approval_override:
            details.update({"override": True, "overridden": [OVERRIDE_SELF_APPROVAL]})
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action=f"deploy_{decision}",
            username=current_user,
            details=details,
        )
        
        return result
    
    def request_status_change(
        self,
        db,
        notifications_manager,
        contract_id: str,
        target_status: str,
        justification: str,
        requester_email: str,
        current_user: Optional[str] = None,
        sunset_date: Optional[str] = None,
        replacement_id: Optional[str] = None,
    ) -> dict:
        """Request approval to change the status of a contract via workflow.

        Fires ON_REQUEST_STATUS_CHANGE with the payload a product's request has
        (``from_status``, ``target_status``, ``justification``, ``request_id``),
        so the Status Change Request workflow confirms the request to the
        requester and asks its approvers; its approval applies the status
        (``WorkflowExecutor._apply_requested_status_change``). The request is
        logged in the change log, which ties a decision to it.

        Args:
            db: Database session
            notifications_manager: Unused (kept for backward compat)
            contract_id: Contract ID to request status change for
            target_status: Requested target status
            justification: Justification for the status change
            requester_email: Email of user requesting the change
            current_user: Username requesting the change

        Returns:
            Dict with message, request_id and the workflow outcome

        Raises:
            ValueError: If contract not found or invalid status transition
        """
        from src.common.workflow_triggers import (
            get_trigger_registry, request_submitted_message, request_workflow_outcome,
        )
        from src.models.process_workflows import EntityType

        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        # Validate the transition is allowed
        current_status = (contract.status or 'draft').lower()
        target_status_lower = target_status.lower()
        
        allowed_transitions = self._get_allowed_status_transitions(current_status, contract, db)
        if target_status_lower not in allowed_transitions:
            raise ValueError(f"Invalid transition from '{current_status}' to '{target_status}'")

        # A requested deprecation may carry a sunset date and a replacement,
        # checked now and applied with the justification as the reason
        requested = {}
        if target_status_lower == 'deprecated' and (sunset_date or replacement_id):
            from src.controller.lifecycle_fields import (
                check_requested_deprecation, requested_deprecation_data,
            )
            details = check_requested_deprecation(
                db, 'data_contract', contract_id, justification, sunset_date, replacement_id,
            )
            requested = requested_deprecation_data(db, 'data_contract', details)

        now = utc_now()
        # Ties the decision to this request (certified deprecation guard)
        request_id = str(uuid4())

        executions = get_trigger_registry(db).on_request_status_change(
            entity_type=EntityType.DATA_CONTRACT,
            entity_id=contract_id,
            from_status=current_status,
            to_status=target_status_lower,
            entity_name=contract.name,
            entity_data={
                "contract_id": contract_id,
                "contract_name": contract.name,
                "from_status": current_status,
                "target_status": target_status_lower,
                "justification": justification,
                "request_id": request_id,
                # The approval applies them (the change log entry is written after)
                **requested,
            },
            user_email=requester_email,
        )
        outcome = request_workflow_outcome(executions)
        
        # Log change
        from src.controller.change_log_manager import change_log_manager
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action="status_change_requested",
            username=current_user,
            details={
                "requester_email": requester_email,
                "request_id": request_id,
                "current_status": current_status,
                "target_status": target_status,
                "justification": justification,
                **requested,
                "timestamp": now.isoformat(),
                "summary": f"Status change from '{current_status}' to '{target_status}' requested by {requester_email}",
                **outcome,
            },
        )
        
        result = {
            "message": request_submitted_message("Status change", outcome),
            "request_id": request_id,
        }
        result.update({k: v for k, v in outcome.items() if k != "workflow_triggered"})
        return result
    
    def handle_status_change_response(
        self,
        db,
        notifications_manager,
        contract_id: str,
        approver_email: str,
        decision: str,
        target_status: str,
        requester_email: str,
        message: Optional[str] = None,
        current_user: Optional[str] = None
    ) -> dict:
        """Handle a status change request decision (approve/deny/clarify).
        
        If approved, applies the status change. Notifies requester of decision.
        
        Args:
            db: Database session
            notifications_manager: Notifications manager instance
            contract_id: Contract ID
            approver_email: Email of approver
            decision: Decision ('approve', 'deny', or 'clarify')
            target_status: The target status that was requested
            requester_email: Email of the original requester
            message: Optional approver message
            current_user: Username handling the request
            
        Returns:
            Dict with status and message
            
        Raises:
            ValueError: If contract not found or invalid decision
        """
        from src.models.notifications import NotificationType, Notification
        
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError("Contract not found")
        
        decision = decision.lower()
        if decision not in ('approve', 'deny', 'clarify'):
            raise ValueError("Decision must be 'approve', 'deny', or 'clarify'")
        
        from_status = (contract.status or 'draft').lower()
        now = utc_now()
        
        # Apply status change if approved
        if decision == 'approve':
            target_status_lower = target_status.lower()
            allowed_transitions = self._get_allowed_status_transitions(from_status, contract, db)
            if target_status_lower not in allowed_transitions:
                # Coded: a request decided after the status changed (e.g. a
                # second approval) is explained in the UI language
                from src.common.api_errors import InvalidStatusTransitionError
                raise InvalidStatusTransitionError(
                    f"Invalid transition from '{from_status}' to '{target_status}'",
                    fromStatus=from_status,
                    toStatus=target_status_lower,
                )

            # Through transition_status, like a product's approved request, so
            # the before_status_change gates run and on_status_change fires; a
            # requested deprecation uses the request's justification as its reason.
            request_id, deprecation = requested_deprecation(
                db, 'data_contract', contract_id, target_status_lower
            )
            contract = self.transition_status(
                db=db,
                contract_id=contract_id,
                new_status=target_status_lower,
                current_user=current_user,
                deprecation=deprecation,
            )
            audit_approved_lifecycle_change(
                db, 'data_contract', contract_id, from_status, target_status_lower,
                request_id, current_user or approver_email,
            )
            
            notification_title = "Status Change Approved"
            notification_desc = f"Your request to change status of contract '{contract.name}' from '{from_status}' to '{target_status}' has been approved."
        elif decision == 'deny':
            notification_title = "Status Change Denied"
            notification_desc = f"Your request to change status of contract '{contract.name}' from '{from_status}' to '{target_status}' has been denied."
        else:  # clarify
            notification_title = "Status Change Request Needs Clarification"
            notification_desc = f"Your status change request for contract '{contract.name}' requires additional information."
        
        if message:
            notification_desc += f"\n\nReviewer message: {message}"
        
        # Mark actionable notification as handled (requests made before they
        # went through the Status Change Request workflow)
        try:
            notifications_manager.handle_actionable_notification(
                db=db,
                action_type="handle_status_change_request",
                action_payload={"contract_id": contract_id},
            )
        except Exception:
            pass
        
        # Notify requester
        requester_note = Notification(
            id=str(uuid4()),
            created_at=now,
            type=NotificationType.INFO if decision == 'approve' else NotificationType.WARNING,
            title=notification_title,
            subtitle=f"Contract: {contract.name}",
            description=notification_desc,
            recipient=requester_email,
            can_delete=True,
        )
        notifications_manager.create_notification(notification=requester_note, db=db)
        
        # Change log entry
        from src.controller.change_log_manager import change_log_manager
        change_log_manager.log_change_with_details(
            db,
            entity_type="data_contract",
            entity_id=contract_id,
            action=f"status_change_{decision}",
            username=current_user,
            details={
                "approver_email": approver_email,
                "requester_email": requester_email,
                "decision": decision,
                "from_status": from_status,
                "target_status": target_status,
                "message": message,
                "timestamp": now.isoformat(),
                "summary": f"Status change {decision} by {approver_email}" + (f": {message}" if message else ""),
            },
        )
        
        return {
            "message": f"Status change {decision} processed successfully",
            "status": contract.status if decision == 'approve' else from_status,
            "decision": decision
        }
    
    def _get_allowed_status_transitions(
        self, current_status: str, contract: Any = None, db=None,
    ) -> List[str]:
        """Get allowed status transitions from current status.

        The ones ``transition_status`` applies: the contract's lifecycle stage
        group (the default group without a contract). Certification isn't a status.
        """
        current = (current_status or 'draft').lower()
        group = (
            lifecycle_service.group_for(db, 'data_contract', contract)
            if contract is not None else lifecycle_service.default_group(db, 'data_contract')
        )
        return [stage.key for stage in group.targets(current)]
    
    def get_team_members_for_import(
        self,
        db,
        contract_id: str,
        team_id: str,
        current_user: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Get team members formatted for import into contract ODCS team array.
        
        Business logic:
        - Validates contract exists and user has access
        - Fetches team and validates it exists
        - Maps team members to ODCS-compatible format
        - Enriches with suggested roles from app_role_override
        
        Args:
            db: Database session
            contract_id: Data contract ID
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
            ValueError: If contract or team not found
        """
        # Validate contract exists
        contract = data_contract_repo.get(db, id=contract_id)
        if not contract:
            raise ValueError(f"Contract {contract_id} not found")
        
        # Fetch team with members
        team = team_repo.get_with_members(db, id=team_id)
        if not team:
            raise ValueError(f"Team {team_id} not found")
        
        # Map team members to ODCS-compatible format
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
        
        logger.info(f"Retrieved {len(result)} team members from team {team_id} for contract {contract_id} import")
        return result

    # --- Contract Listing and API Model Building ---

    def _elevated_contract_families(
        self,
        db,
        contracts,
        *,
        caller_email: Optional[str],
        caller_team_ids: Optional[Set[str]],
        caller_username: Optional[str] = None,
    ) -> Set[str]:
        """Family IDs the caller has elevated visibility for.

        Contracts have no subscription table today (per PRD #442 follow-up
        scope), so elevation comes from ownership and authorship:

          * caller is the ``draft_owner_id`` of any row in the family
            (by username or email, see :func:`owns_draft`)
          * caller is a member of the ``owner_team_id`` of any row

        Admins skip this check at the call site; we never need to compute
        the set for them.
        """
        elevated: Set[str] = set()
        identities = caller_identities(caller_email, caller_username)
        if not identities and not caller_team_ids:
            return elevated
        team_ids = caller_team_ids or set()
        for c in contracts:
            fid = c.version_family_id or c.id
            if fid in elevated:
                continue
            if owns_draft(c, identities):
                elevated.add(fid)
                continue
            if c.owner_team_id and c.owner_team_id in team_ids:
                elevated.add(fid)
        return elevated

    @staticmethod
    def _visible_to_non_admin(contract, elevated_families: Set[str]) -> bool:
        """The list's per-row rule for a caller who isn't a feature admin (PRD #442).

        A published row (active/deprecated) is visible to everyone; any other
        status only when the caller is elevated for the row's version family.
        """
        from src.common.version_visibility import is_admin_only_status, is_visible_consumer

        if (contract.version_family_id or contract.id) in elevated_families:
            return True
        return not is_admin_only_status(contract) and is_visible_consumer(contract)

    @staticmethod
    def personal_draft_owner(contract, db=None) -> Optional[str]:
        """The owner of ``contract`` as a personal draft: its ``draft_owner_id`` in the
        first stage of its lifecycle, else None. A stamp left on a contract that moved
        on is not shown, so a reader doesn't get its owner's email and the UI doesn't
        offer Commit / Discard (#2002)."""
        owner = getattr(contract, 'draft_owner_id', None)
        if owner and lifecycle_service.first_stage_of_row(contract, 'data_contract', db=db):
            return owner
        return None

    @staticmethod
    def _require_personal_draft_stage(db, contract, action: str) -> None:
        from src.common.api_errors import PersonalDraftNotInDraftError

        if not lifecycle_service.first_stage_of_row(contract, 'data_contract', db=db):
            raise PersonalDraftNotInDraftError(
                f"Only a personal draft in the draft stage can be "
                f"{'committed' if action == 'commit' else 'discarded'}; this contract "
                f"is '{contract.status}'.",
                action=action, status=contract.status,
            )

    def _creator_reads(contract, identities: Set[str]) -> bool:
        """Whether the caller created ``contract`` and it has no owning team.

        Such a contract has nobody else to elevate: its creator keeps reading it
        in every stage, also after the draft stamp is cleared on leaving draft
        (#1941). A contract with an owning team follows the team rule only.
        """
        created_by = str(getattr(contract, "created_by", None) or "").strip().lower()
        return bool(
            identities
            and not getattr(contract, "owner_team_id", None)
            and created_by
            # ``system`` is the stamp of a contract created without a user
            and created_by not in _SENTINEL_CREATORS
            and created_by in identities
        )

    @classmethod
    def _visible_rows(
        cls, contracts, elevated_families: Set[str], identities: Set[str],
    ) -> Tuple[list, Set[str]]:
        """The rows a non-admin may see, and the families whose in-flight rows are among them.

        Another user's personal draft (:meth:`_is_others_personal_draft`) never
        is; any other row is visible by :meth:`_visible_to_non_admin` or, failing
        that, by :meth:`_creator_reads`. The returned families are
        ``elevated_families`` plus those of the rows the creator rule kept, so
        that :func:`collapse_by_family` ranks those rows like an owner's. The
        creator rule keeps only the row itself, never its siblings.
        """
        kept, creator_families = [], set()
        for c in contracts:
            if cls._is_others_personal_draft(c, identities):
                # Hidden even in an elevated family, as by id (a teammate's
                # personal draft of a team contract, from clone-for-editing)
                continue
            if cls._visible_to_non_admin(c, elevated_families):
                kept.append(c)
            elif cls._creator_reads(c, identities):
                kept.append(c)
                creator_families.add(c.version_family_id or c.id)
        return kept, elevated_families | creator_families

    @classmethod
    def _is_others_personal_draft(cls, contract, identities: Set[str]) -> bool:
        """Whether ``contract`` is another user's personal draft (tier 1, PRD #442).

        A personal draft is a row in ``draft`` status with a ``draft_owner_id``;
        only its owner reads it (by username or email, :func:`owns_draft`),
        even inside an elevated family. The owner stamp
        doesn't hide a row in any other status: an active or deprecated contract
        that still carries it is published, and readable by everyone.
        """
        # The first stage of its lifecycle (``draft`` by default), as the SQL
        # filter ``not_others_personal_draft`` judges it
        # The stamp first: most rows have none, and need no lifecycle lookup
        return bool(
            contract.draft_owner_id
            and not owns_draft(contract, identities)
            and lifecycle_service.first_stage_of_row(contract, 'data_contract')
        )

    def readable_contracts(
        self,
        db,
        contracts,
        *,
        is_admin: bool,
        caller_email: Optional[str],
        caller_team_ids: Optional[Set[str]],
        caller_username: Optional[str] = None,
    ) -> list:
        """The rows of ``contracts`` the caller may read by id, in their order.

        Same rule as the list (:meth:`_query_contracts`): feature admins read
        everything; for anyone else a contract is readable when it is published,
        when the caller is elevated for its version family (draft owner or
        owning-team member of any version), or when the caller created it and it
        has no owning team (:meth:`_creator_reads`). On top of the list, another
        user's personal draft (see :meth:`_is_others_personal_draft`) is never
        readable.
        """
        return self._readable_and_elevated(
            db, contracts, is_admin=is_admin, caller_email=caller_email,
            caller_team_ids=caller_team_ids, caller_username=caller_username,
        )[0]

    def _readable_and_elevated(
        self,
        db,
        contracts,
        *,
        is_admin: bool,
        caller_email: Optional[str],
        caller_team_ids: Optional[Set[str]],
        caller_username: Optional[str] = None,
    ) -> Tuple[list, Set[str]]:
        """:meth:`readable_contracts`, and the family ids whose in-flight rows it returns.

        Those are the families the caller is elevated for, plus the families of
        the unpublished rows the caller reads as their creator (so the
        role-aware rank of :func:`collapse_by_family` keeps those rows). The set
        is computed only when a candidate isn't published (empty for an admin,
        or when every candidate is published: published rows need no elevation).
        """
        if is_admin:
            return list(contracts), set()
        identities = caller_identities(caller_email, caller_username)
        candidates = [
            c for c in contracts if not self._is_others_personal_draft(c, identities)
        ]
        if all(self._visible_to_non_admin(c, set()) for c in candidates):
            return candidates, set()
        family_ids = {c.version_family_id or c.id for c in candidates}
        family_rows = db.query(DataContractDb).filter(
            DataContractDb.version_family_id.in_(family_ids)
            | DataContractDb.id.in_(family_ids)
        ).all()
        elevated = self._elevated_contract_families(
            db, family_rows, caller_email=caller_email, caller_team_ids=caller_team_ids,
            caller_username=caller_username,
        )
        return self._visible_rows(candidates, elevated, identities)

    def can_read_contract(
        self,
        db,
        contract,
        *,
        is_admin: bool,
        caller_email: Optional[str],
        caller_team_ids: Optional[Set[str]],
        caller_username: Optional[str] = None,
    ) -> bool:
        """Whether the caller may read ``contract`` by id (see :meth:`readable_contracts`)."""
        return bool(self.readable_contracts(
            db,
            [contract],
            is_admin=is_admin,
            caller_email=caller_email,
            caller_team_ids=caller_team_ids,
            caller_username=caller_username,
        ))

    def latest_readable_version(
        self,
        db,
        family_id: str,
        *,
        is_admin: bool,
        caller_email: Optional[str],
        caller_team_ids: Optional[Set[str]],
        caller_username: Optional[str] = None,
    ):
        """The family's "latest" version among those the caller may read by id.

        ``None`` when the family is empty or the caller can read none of it.
        The candidates are :meth:`readable_contracts` (the by-id read rule, #1372);
        the pick is the role-aware rank of :func:`collapse_by_family`, with the
        in-flight versions first for an admin or a caller elevated for the family.
        """
        from src.common.version_visibility import collapse_by_family

        family = data_contract_repo.get_family_versions(db, family_id=family_id, is_admin=True)
        # The same elevation as the read rule: judged once, on the same rows. When
        # every readable row is published it isn't computed, and isn't needed: both
        # rank tables put active before deprecated.
        rows, elevated = self._readable_and_elevated(
            db, family, is_admin=is_admin, caller_email=caller_email,
            caller_team_ids=caller_team_ids, caller_username=caller_username,
        )
        if not rows:
            return None
        reps = collapse_by_family(rows, elevated_family_ids=elevated, is_admin=is_admin)
        return reps[0] if reps else None

    def _query_contracts(
        self,
        db,
        domain_id=None,
        project_id=None,
        is_admin=False,
        latest_only=True,
        status=None,
        *,
        domain_ids=None,
        caller_email: Optional[str] = None,
        caller_team_ids: Optional[Set[str]] = None,
        caller_username: Optional[str] = None,
    ):
        """Shared query logic for listing contracts. Returns (contracts, family_counts).

        ``latest_only`` (default True) collapses each ``version_family_id``
        family using the role-aware rank in :mod:`src.common.version_visibility`:
        consumers see only published rows (active/deprecated), owners and
        admins see in-flight versions (draft/proposed/...) first. The
        ``family_counts`` map is keyed by surviving family_id so the route
        can render a "N versions" badge from a single query.
        """
        from src.common.version_visibility import (
            collapse_by_family,
            family_counts as compute_family_counts,
        )

        wanted_domain_ids = list(domain_ids or [])
        if domain_id and domain_id not in wanted_domain_ids:
            wanted_domain_ids.append(domain_id)
        if wanted_domain_ids:
            # Any-of domain filter via the junction table (primary OR additional).
            contract_ids = entity_domain_repo.find_entity_ids_by_domains(
                db, domain_ids=wanted_domain_ids, entity_type="data_contract"
            )
            query = db.query(DataContractDb).filter(DataContractDb.id.in_(contract_ids or ["__none__"]))
            if not is_admin and project_id:
                logger.debug(f"Filtering contracts by project_id: {project_id} and domain_id: {domain_id}")
                query = query.filter(
                    (DataContractDb.project_id == project_id) |
                    (DataContractDb.project_id.is_(None))
                )
            contracts = query.all()
        else:
            contracts = data_contract_repo.get_multi(
                db,
                project_id=project_id,
                is_admin=is_admin
            )

        elevated_families = (
            set()
            if is_admin
            else self._elevated_contract_families(
                db,
                contracts,
                caller_email=caller_email,
                caller_team_ids=caller_team_ids,
                caller_username=caller_username,
            )
        )

        # Pre-filter for the expanded view too. Without this, a consumer
        # who toggles "Show all versions" would see draft rows from
        # families they don't own — which contradicts the PRD's
        # consumer-visibility rule. Admins bypass.
        if not is_admin:
            # A contract without an owning team stays visible to its creator
            # (the read rule, :meth:`_creator_reads`); its family ranks as an
            # elevated one in the collapse below, among the rows kept here.
            contracts, elevated_families = self._visible_rows(
                contracts, elevated_families,
                caller_identities(caller_email, caller_username),
            )

        # Optional status filter (e.g. ?status=draft). Applied after the
        # visibility filter so callers can only ever narrow to statuses they
        # are already allowed to see — a consumer asking for ?status=draft
        # still gets nothing because drafts were dropped above.
        if status:
            wanted = status.strip().lower()
            contracts = [
                c for c in contracts if (c.status or '').lower() == wanted
            ]

        # Family counts are taken from the post-visibility-filter set so
        # the badge reflects what the caller can actually navigate to.
        counts = compute_family_counts(contracts)

        if latest_only:
            original_count = len(contracts)
            contracts = collapse_by_family(
                contracts,
                elevated_family_ids=elevated_families,
                is_admin=is_admin,
            )
            logger.debug(
                f"Collapsed {original_count} → {len(contracts)} rows "
                f"(role-aware rank; elevated={len(elevated_families)} families)"
            )

        return contracts, counts

    def list_contracts_from_db(
        self,
        db,
        domain_id: Optional[str] = None,
        project_id: Optional[str] = None,
        status: Optional[str] = None,
        is_admin: bool = False,
        latest_only: bool = True,
        include_history: bool = False,
        *,
        domain_ids: Optional[List[str]] = None,
        caller_email: Optional[str] = None,
        caller_team_ids: Optional[Set[str]] = None,
        caller_username: Optional[str] = None,
    ):
        """List data contracts as lightweight summaries (no schema/quality/comments).

        When ``include_history`` is True the version-family collapse is
        skipped and every visible row is returned. ``latest_only`` is the
        legacy switch retained for callers that bypass the route layer; the
        route always passes ``latest_only = not include_history``.
        """
        if include_history:
            latest_only = False
        contracts, family_counts = self._query_contracts(
            db,
            domain_id,
            project_id,
            is_admin,
            latest_only,
            status=status,
            domain_ids=domain_ids,
            caller_email=caller_email,
            caller_team_ids=caller_team_ids,
            caller_username=caller_username,
        )
        return self._build_contract_summaries(
            db, contracts, family_counts=family_counts if latest_only else None
        )

    def _build_contract_summaries(self, db, contracts, family_counts=None):
        """Build lightweight summary models for a list of contracts with batched lookups.

        ``family_counts`` (PRD #442): optional ``{version_family_id → int}``
        map. When provided, each summary gets a ``versionCount`` field so the
        list UI can render a "N versions" badge without an extra round-trip.
        Pass ``None`` for the expanded list view to omit the field entirely.
        """
        from src.models.data_contracts_api import ContractDescription, DataContractSummary
        from src.repositories.data_domain_repository import data_domain_repo
        from src.repositories.tags_repository import entity_tag_repo
        from sqlalchemy import func as sa_func

        if not contracts:
            return []

        # Batch-resolve domain assignments via the junction table (any-of, avoids N+1).
        domains_map = entity_domain_repo.get_domains_for_entities(
            db, entity_type="data_contract", entity_ids=[c.id for c in contracts]
        )

        # Batch-resolve team names
        team_ids = {c.owner_team_id for c in contracts if c.owner_team_id}
        team_map = {}
        if team_ids:
            try:
                from src.db_models.teams import TeamDb
                rows = db.query(TeamDb.id, TeamDb.name).filter(TeamDb.id.in_(team_ids)).all()
                team_map = {str(r.id): r.name for r in rows}
            except Exception as e:
                logger.debug(f"Batch team resolution failed: {e}")

        # Batch-resolve project names
        project_ids = {c.project_id for c in contracts if c.project_id}
        project_map = {}
        if project_ids:
            try:
                from src.db_models.projects import ProjectDb
                rows = db.query(ProjectDb.id, ProjectDb.name).filter(ProjectDb.id.in_(project_ids)).all()
                project_map = {str(r.id): r.name for r in rows}
            except Exception as e:
                logger.debug(f"Batch project resolution failed: {e}")

        # Batch count schema objects per contract
        contract_ids = [c.id for c in contracts]
        schema_counts = {}
        try:
            from src.db_models.data_contracts import SchemaObjectDb
            rows = (
                db.query(SchemaObjectDb.contract_id, sa_func.count(SchemaObjectDb.id))
                .filter(SchemaObjectDb.contract_id.in_(contract_ids))
                .group_by(SchemaObjectDb.contract_id)
                .all()
            )
            schema_counts = {r[0]: r[1] for r in rows}
        except Exception as e:
            logger.debug(f"Batch schema count failed: {e}")

        # Batch-load tags for all contracts
        tags_map: dict = {}
        try:
            all_tags = entity_tag_repo.get_assigned_tags_for_entities(
                db,
                entity_ids=contract_ids,
                entity_type="data_contract"
            )
            tags_map = all_tags
        except Exception:
            # Fallback: per-contract tag loading
            for cid in contract_ids:
                try:
                    tags_map[cid] = entity_tag_repo.get_assigned_tags_for_entity(
                        db, entity_id=cid, entity_type="data_contract"
                    )
                except Exception:
                    tags_map[cid] = []

        results = []
        for c in contracts:
            description = None
            if c.description_usage or c.description_purpose or c.description_limitations:
                description = ContractDescription(
                    usage=c.description_usage,
                    purpose=c.description_purpose,
                    limitations=c.description_limitations
                )

            family_id = getattr(c, "version_family_id", None) or c.id
            version_count = (
                family_counts.get(family_id) if family_counts is not None else None
            )

            assigned_domains = domains_map.get(c.id, [])
            primary_domain = next((d for d in assigned_domains if d.is_primary), None)

            results.append(DataContractSummary(
                id=c.id,
                name=c.name,
                version=c.version,
                status=c.status,
                lifecycle_stage_group_id=c.lifecycle_stage_group_id,
                status_category=lifecycle_service.category_of_row(c, db=db),
                owner_team_id=c.owner_team_id,
                owner_team_name=team_map.get(c.owner_team_id),
                project_id=c.project_id,
                project_name=project_map.get(c.project_id) if c.project_id else None,
                kind=c.kind,
                apiVersion=c.api_version,
                tenant=c.tenant,
                domain=primary_domain.domain_name if primary_domain else None,
                domainId=primary_domain.domain_id if primary_domain else None,
                domainIds=[d.domain_id for d in assigned_domains],
                primaryDomainId=primary_domain.domain_id if primary_domain else None,
                dataProduct=c.data_product,
                description=description,
                tags=tags_map.get(c.id, []),
                created=c.created_at.isoformat() if c.created_at else None,
                updated=c.updated_at.isoformat() if c.updated_at else None,
                parent_contract_id=getattr(c, "parent_contract_id", None),
                version_family_id=family_id,
                base_name=getattr(c, "base_name", None),
                change_summary=getattr(c, "change_summary", None),
                draft_owner_id=self.personal_draft_owner(c, db=db),
                version_count=version_count,
                schemaObjectCount=schema_counts.get(c.id, 0),
                publication_scope=getattr(c, "publication_scope", None) or "none",
                published_at=c.published_at.isoformat() if getattr(c, "published_at", None) else None,
                published_by=c.published_by,
                certification_level=c.certification_level,
                inherited_certification_level=getattr(c, "inherited_certification_level", None),
                certified_at=getattr(c, "certified_at", None),
                certified_by=getattr(c, "certified_by", None),
                certification_notes=getattr(c, "certification_notes", None),
            ))
        return results
    
    def _build_contract_api_model(self, db, db_contract) -> 'DataContractRead':
        """Build DataContractRead API model from normalized database models.
        
        Args:
            db: Database session
            db_contract: DataContractDb instance
            
        Returns:
            DataContractRead API model
        """
        from src.models.data_contracts_api import (
            ContractDescription,
            SchemaObject,
            ColumnProperty,
            ServerConfig,
            AuthoritativeDefinition,
            QualityRule,
            DataContractRead,
        )
        from src.repositories.data_domain_repository import data_domain_repo
        from src.repositories.tags_repository import entity_tag_repo
        
        logger.debug(f"[BUILD API] db_contract.project_id = {db_contract.project_id}")
        logger.debug(f"[BUILD API] db_contract.owner_team_id = {db_contract.owner_team_id}")

        # Resolve domain assignments from the junction table.
        assigned_domains = entity_domain_repo.get_domains_for_entity(
            db, entity_type="data_contract", entity_id=db_contract.id
        )
        primary_domain = next((d for d in assigned_domains if d.is_primary), None)
        domain_name = primary_domain.domain_name if primary_domain else None
        contract_domain_ids = [d.domain_id for d in assigned_domains]
        contract_primary_domain_id = primary_domain.domain_id if primary_domain else None

        # Build description
        description = None
        if db_contract.description_usage or db_contract.description_purpose or db_contract.description_limitations:
            description = ContractDescription(
                usage=db_contract.description_usage,
                purpose=db_contract.description_purpose,
                limitations=db_contract.description_limitations
            )
        
        # Build schema objects with their properties included
        schema_objects = []
        schema_obj_rows = (
            db.query(SchemaObjectDb)
            .filter(SchemaObjectDb.contract_id == db_contract.id)
            .order_by(SchemaObjectDb.name)
            .all()
        )
        # Batch-load all properties for all schema objects in one query
        schema_obj_ids = [s.id for s in schema_obj_rows]
        all_props = []
        if schema_obj_ids:
            all_props = (
                db.query(SchemaPropertyDb)
                .filter(SchemaPropertyDb.object_id.in_(schema_obj_ids))
                .order_by(*SCHEMA_PROPERTY_ORDER)
                .all()
            )
        prop_custom_props = custom_properties_by_property(db, [p.id for p in all_props])
        # Group properties by object_id
        props_by_object: Dict[str, list] = {}
        for p in all_props:
            props_by_object.setdefault(p.object_id, []).append(p)

        for schema_obj in schema_obj_rows:
            # Convert DB properties to API dicts
            prop_items = []
            for p in props_by_object.get(schema_obj.id, []):
                options = {}
                if p.logical_type_options_json:
                    try:
                        options = json.loads(p.logical_type_options_json)
                    except Exception:
                        pass
                item = {
                    "name": p.name,
                    "logicalType": p.logical_type or "string",
                    "physicalType": p.physical_type,
                    "required": p.required,
                    "unique": p.unique,
                    # Rows stored before `primary_key` was set only have the position
                    "primaryKey": bool(p.primary_key) or (p.primary_key_position is not None and p.primary_key_position >= 0),
                    "primaryKeyPosition": p.primary_key_position,
                    "partitioned": p.partitioned,
                    "partitionKeyPosition": p.partition_key_position,
                    "classification": p.classification,
                    "description": p.description,
                    "physicalName": p.physical_name,
                    "businessName": p.business_name,
                    "criticalDataElement": p.critical_data_element,
                    "examples": p.examples,
                    "transformLogic": p.transform_logic,
                    "transformSourceObjects": p.transform_source_objects,
                    "transformDescription": p.transform_description,
                    "tags": _json_list(p.tags) if p.tags else None,
                    "encryptedName": p.encrypted_name,
                    # ODCS v3.2.0 semanticType (column|measure|dimension)
                    "semanticType": p.semantic_type,
                    "customProperties": prop_custom_props.get(p.id, {}),
                }
                # Flat keys (existing constraint editors) + nested logicalTypeOptions
                # (v3.2.0 vector/map editors read prop.logicalTypeOptions.*).
                item.update(options)
                if options:
                    item["logicalTypeOptions"] = options
                prop_items.append(item)

            schema_objects.append(SchemaObject(
                name=schema_obj.name,
                stableId=schema_obj.stable_id,
                physicalName=schema_obj.physical_name,
                businessName=schema_obj.business_name,
                physicalType=schema_obj.physical_type,
                description=schema_obj.description,
                # The schema editor loads these and sends them back on save
                dataGranularityDescription=schema_obj.data_granularity_description,
                relationships=[_relationship_read(r) for r in schema_obj.relationships] or None,
                properties=prop_items,
                propertyCount=len(prop_items),
                context=self._build_context_dict(getattr(schema_obj, 'context', None)),
            ))
        
        # Build team (ODCS compliant)
        team = []
        if getattr(db_contract, 'team', None):
            for member in db_contract.team:
                entry = {
                    'username': member.username,
                    'role': member.role or 'member',
                }
                # Add optional fields if present
                if getattr(member, 'name', None):
                    entry['name'] = member.name
                if getattr(member, 'description', None):
                    entry['description'] = member.description
                if getattr(member, 'date_in', None):
                    entry['dateIn'] = member.date_in
                if getattr(member, 'date_out', None):
                    entry['dateOut'] = member.date_out
                if getattr(member, 'replaced_by_username', None):
                    entry['replacedByUsername'] = member.replaced_by_username
                team.append(entry)
        
        # Build support channels (legacy minimal)
        support = None
        if getattr(db_contract, 'support', None):
            support = {}
            for ch in db_contract.support:
                if ch.channel and ch.url:
                    support[ch.channel] = ch.url
        
        # Custom properties
        custom_properties = {}
        if getattr(db_contract, 'custom_properties', None):
            for cp in db_contract.custom_properties:
                # Text without its JSON quoting; other values as JSON text
                custom_properties[cp.property] = page_text(cp.value)
        
        # The SLA form's four values, kept as SLA properties
        from src.utils.contract_sla import legacy_sla_from_rows
        sla = legacy_sla_from_rows(getattr(db_contract, 'sla_properties', None))
        sla_properties = [
            {k: v for k, v in {
                # Typed, as stored, with the ODCS id (a read-modify-write stores the same)
                'id': sp.stable_id, 'property': sp.property, 'value': sla_value(sp.value),
                'valueExt': sla_value(sp.value_ext), 'unit': sp.unit,
                'element': sp.element, 'driver': sp.driver,
            }.items() if v is not None}
            for sp in (getattr(db_contract, 'sla_properties', None) or [])
            if sp.property and sp.value is not None
        ]
        
        # Servers (full ODCS mapping)
        servers = []
        if getattr(db_contract, 'servers', None):
            for s in db_contract.servers:
                # Build properties dict from server properties
                properties = {}
                if getattr(s, 'properties', None):
                    for prop in s.properties:
                        properties[prop.key] = prop.value
                # a port that is no number (`${PORT}`) stays text in `properties`
                port_text = str(properties.get('port') or '').strip()
                named = ['host', 'port', 'database', 'schema', 'catalog', 'project', 'account',
                         'region', 'location']
                if port_text and not port_text.isdigit():
                    named.remove('port')

                # Create ServerConfig object
                server_config = ServerConfig(
                    id=getattr(s, 'stable_id', None),
                    roles=json_list(s.roles_json),
                    customProperties=json_list(s.custom_properties_json),
                    server=s.server,
                    type=s.type,
                    description=s.description,
                    environment=s.environment,
                    host=properties.get('host'),
                    port=int(port_text) if port_text.isdigit() else None,
                    database=properties.get('database'),
                    schema=properties.get('schema'),
                    catalog=properties.get('catalog'),
                    project=properties.get('project'),
                    account=properties.get('account'),
                    region=properties.get('region'),
                    location=properties.get('location'),
                    properties={k: v for k, v in properties.items() if k not in named}
                )
                servers.append(server_config)
        
        # Authoritative definitions
        authoritative_definitions = []
        if getattr(db_contract, 'authoritative_defs', None):
            for auth_def in db_contract.authoritative_defs:
                authoritative_definitions.append(AuthoritativeDefinition(
                    url=auth_def.url,
                    type=auth_def.type
                ))
        
        # Quality rules -- direct query avoids loading all schema_objects + properties
        quality_rules = [
            self._quality_rule_api(check, object_name, property_name)
            for check, object_name, property_name, _ in self._contract_quality_checks(db, db_contract.id)
        ]

        # Load tags for the contract
        tags = []
        try:
            assigned_tags = entity_tag_repo.get_assigned_tags_for_entity(
                db,
                entity_id=db_contract.id,
                entity_type="data_contract"
            )
            tags = assigned_tags
        except Exception as e:
            logger.warning(f"Failed to load tags for contract {db_contract.id}: {e}")
        
        # Resolve owner team name
        owner_team_name = None
        if db_contract.owner_team_id:
            try:
                from src.repositories.teams_repository import team_repo
                from uuid import UUID
                owner_team = team_repo.get(db, id=UUID(db_contract.owner_team_id))
                owner_team_name = owner_team.name if owner_team else None
            except Exception as e:
                logger.debug(f"Could not resolve owner_team: {e}")

        # Resolve project name
        project_name = None
        if db_contract.project_id:
            try:
                from src.repositories.projects_repository import project_repo
                project = project_repo.get(db, id=db_contract.project_id)
                project_name = project.name if project else None
            except Exception as e:
                logger.debug(f"Could not resolve project: {e}")

        # Resolve the referenced data product (#854): the contract's `dataProduct` holds a
        # raw id/name; resolve it to a (name, id) so the detail view can render a navigable
        # link. By id first (the import/round-trip form), then a best-effort name match.
        # Missing/ambiguous → name stays None and the UI falls back to the raw value.
        data_product_name = None
        data_product_id = None
        if db_contract.data_product:
            try:
                from src.repositories.data_products_repository import data_product_repo
                from src.db_models.data_products import DataProductDb
                product = data_product_repo.get(db, id=db_contract.data_product)
                if not product:
                    # Product names are non-unique (versions, drafts): require a UNIQUE
                    # match or leave the resolution empty — otherwise `.first()` picks
                    # an arbitrary row and the UI links to the wrong product (#854 review).
                    name_matches = (
                        db.query(DataProductDb)
                        .filter(DataProductDb.name == db_contract.data_product)
                        .limit(2)
                        .all()
                    )
                    if len(name_matches) == 1:
                        product = name_matches[0]
                    elif len(name_matches) > 1:
                        logger.debug(
                            "dataProduct %r matches multiple products; leaving unresolved",
                            db_contract.data_product,
                        )
                if product:
                    data_product_name = product.name
                    data_product_id = product.id
            except Exception as e:
                logger.debug(f"Could not resolve data product: {e}")

        logger.debug(f"Building API model for contract {db_contract.id}")

        return DataContractRead(
            id=db_contract.id,
            name=db_contract.name,
            version=db_contract.version,
            status=db_contract.status,
            lifecycle_stage_group_id=db_contract.lifecycle_stage_group_id,
            status_category=lifecycle_service.category_of_row(db_contract, db=db),
            certification_level=db_contract.certification_level,
            inherited_certification_level=db_contract.inherited_certification_level,
            certified_at=db_contract.certified_at,
            certified_by=db_contract.certified_by,
            certification_notes=db_contract.certification_notes,
            owner_team_id=db_contract.owner_team_id,
            owner_team_name=owner_team_name,
            project_id=db_contract.project_id,
            project_name=project_name,
            kind=db_contract.kind,
            apiVersion=db_contract.api_version,
            tenant=db_contract.tenant,
            domain=domain_name,  # Primary domain name
            domainId=contract_primary_domain_id,  # Primary domain ID
            domainIds=contract_domain_ids,  # All assigned domain IDs (primary first)
            primaryDomainId=contract_primary_domain_id,
            dataProduct=db_contract.data_product,
            dataProductName=data_product_name,
            dataProductId=data_product_id,
            description=description,
            tags=tags,  # Include tags in response
            context=self._build_context_dict(getattr(db_contract, 'context', None)),
            schema=schema_objects,
            team=team,
            support=support,
            customProperties=custom_properties,
            sla=sla,
            slaProperties=sla_properties,
            slaDefaultElement=getattr(db_contract, 'sla_default_element', None),
            servers=servers,
            authoritativeDefinitions=authoritative_definitions,
            qualityRules=quality_rules,
            created=db_contract.created_at.isoformat() if db_contract.created_at else None,
            updated=db_contract.updated_at.isoformat() if db_contract.updated_at else None,
            # Version lineage and the personal draft's owner (#2002): the details
            # page shows Commit / Discard and the parent link from these
            parentContractId=getattr(db_contract, "parent_contract_id", None),
            versionFamilyId=getattr(db_contract, "version_family_id", None),
            baseName=getattr(db_contract, "base_name", None),
            changeSummary=getattr(db_contract, "change_summary", None),
            draftOwnerId=self.personal_draft_owner(db_contract),
            publication_scope=getattr(db_contract, "publication_scope", None) or "none",
            published_at=db_contract.published_at.isoformat() if getattr(db_contract, "published_at", None) else None,
            published_by=db_contract.published_by,
            deprecation_reason=getattr(db_contract, "deprecation_reason", None),
            sunset_date=_isoformat(getattr(db_contract, "sunset_date", None)),
            replacement_contract_id=getattr(db_contract, "replacement_contract_id", None),
            deprecated_at=_isoformat(getattr(db_contract, "deprecated_at", None)),
        )

    def compare_contracts(self, old_contract: Dict, new_contract: Dict) -> Dict:
        """
        Compare two contract versions and analyze changes.
        
        Args:
            old_contract: Previous version (dict representation)
            new_contract: New version (dict representation)
            
        Returns:
            Dict with change analysis results
        """
        from src.utils.contract_change_analyzer import ContractChangeAnalyzer
        
        analyzer = ContractChangeAnalyzer()
        result = analyzer.analyze(old_contract, new_contract)
        
        return {
            'change_type': result.change_type.value,
            'version_bump': result.version_bump,
            'summary': result.summary,
            'breaking_changes': result.breaking_changes,
            'new_features': result.new_features,
            'fixes': result.fixes,
            'schema_changes': [
                {
                    'change_type': sc.change_type,
                    'schema_name': sc.schema_name,
                    'field_name': sc.field_name,
                    'old_value': sc.old_value,
                    'new_value': sc.new_value,
                    'severity': sc.severity.value
                }
                for sc in result.schema_changes
            ],
            'quality_rule_changes': result.quality_rule_changes
        }

    def analyze_update_impact(
        self,
        contract_id: str,
        proposed_changes: Dict,
        db: Optional[Session] = None
    ) -> Dict:
        """
        Analyze the impact of proposed changes to a contract.
        
        Classifies changes as metadata vs child entities and determines
        if versioning is required based on breaking changes.
        
        Args:
            contract_id: ID of contract being updated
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
        
        # Fetch current contract
        current_contract_db = data_contract_repo.get_with_all(session, id=contract_id)
        if not current_contract_db:
            raise ValueError(f"Contract {contract_id} not found")
        
        # Convert current DB model to dict for comparison
        current_contract_dict = self._contract_db_to_dict(current_contract_db, session)
        
        # Run change analysis
        analysis = self.compare_contracts(current_contract_dict, proposed_changes)
        
        # Classify changes
        metadata_changes = []
        child_entity_changes = []
        
        # Metadata fields (top-level, non-nested)
        metadata_fields = ['name', 'version', 'status', 'domain', 'domainId', 'dataProduct', 'tenant', 'kind']
        for field in metadata_fields:
            if field in proposed_changes and proposed_changes.get(field) != current_contract_dict.get(field):
                metadata_changes.append(field)
        
        # Child entity changes (nested structures)
        child_entity_fields = ['schema', 'qualityRules', 'team', 'support', 'sla', 'servers', 'authoritativeDefinitions', 'customProperties']
        for field in child_entity_fields:
            if field in proposed_changes and proposed_changes.get(field) != current_contract_dict.get(field):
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

    def _contract_db_to_dict(self, contract_db, db: Session) -> Dict:
        """
        Convert contract DB model to dict for comparison.
        
        Args:
            contract_db: DataContractDb instance
            db: Database session
            
        Returns:
            Dict representation of contract
        """
        # Use the existing _build_contract_api_model logic
        contract_api = self._build_contract_api_model(db, contract_db)
        if contract_api:
            return contract_api.model_dump(by_alias=True)
        return {}


# Module-level live-manager hook used by non-manager contexts (e.g.
# workflow_executor) that need to refresh the search index after mutating a
# contract row directly. The live DataContractsManager instance is registered
# at startup once the SearchManager is wired to it.
_live_contracts_manager: Optional["DataContractsManager"] = None


def register_live_contracts_manager(mgr: "DataContractsManager") -> None:
    """Called once at startup after the SearchManager is wired to the manager."""
    global _live_contracts_manager
    _live_contracts_manager = mgr


def get_live_contracts_manager() -> "DataContractsManager":
    """The live manager, or a bare one where startup hasn't registered it
    (tests, early startup): the search index is then not refreshed."""
    if _live_contracts_manager is not None:
        return _live_contracts_manager
    return DataContractsManager(data_dir=Path(__file__).parent.parent / 'data')


def reindex_contract_in_search_index(contract_db_obj, db) -> None:
    """Push a single contract row through the search-index upsert pipeline.
    No-op if the manager hasn't been wired yet (test / early-startup paths)."""
    mgr = _live_contracts_manager
    if mgr is None:
        return
    try:
        mgr._update_search_index(contract_db_obj, db)
    except Exception as exc:
        logger.warning(
            "Failed to reindex contract %s: %s",
            getattr(contract_db_obj, 'id', '<?>'), exc,
        )


class ReviewSchemaRequiredError(CodedValueError):
    """A draft contract without a schema object can't be proposed for review."""

    code = 'review_schema_required'

    def __init__(self):
        super().__init__("A schema is required before a contract can be proposed for review.")
