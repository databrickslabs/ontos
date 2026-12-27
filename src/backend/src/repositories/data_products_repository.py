"""
ODPS v1.0.0 Data Product Repository

This module implements the repository layer for ODPS v1.0.0 Data Products.
Handles mapping between API models (Pydantic) and DB models (SQLAlchemy).
"""

from sqlalchemy.orm import Session, selectinload, joinedload, subqueryload
from sqlalchemy import select, distinct, or_, and_
from typing import Iterable, List, Optional, Any, Dict, Set, Tuple, Union
import json

from src.common.read_projection import ReadProjection
from src.common.database import ManagerSession
from src.common.repository import CRUDBase, coerce_uuid
from src.common.version_visibility import not_others_personal_draft
from src.common.product_read_rule import (
    caller_identities,
    draft_owner_clause,
    identity_clause,
    owns_draft,
)
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.repositories.entity_domain_association_repository import entity_domain_repo
from src.models.data_products import COMPLIANCE_UNMATCHED_PROPERTY
from src.models.data_products import (
    DataProduct as DataProductApi,
    DataProductCreate,
    DataProductUpdate,
    Description,
    AuthoritativeDefinition,
    CustomProperty,
    InputPort,
    OutputPort,
    ManagementPort,
    Support,
    Team,
    TeamMember,
    SBOM,
    InputContract
)
from src.db_models.data_products import (
    DataProductDb,
    DescriptionDb,
    AuthoritativeDefinitionDb,
    CustomPropertyDb,
    InputPortDb,
    OutputPortDb,
    ManagementPortDb,
    SupportDb,
    DataProductTeamDb,
    DataProductTeamMemberDb,
    SBOMDb,
    InputContractDb,
    DataProductSubscriptionDb
)
from src.common.logging import get_logger
from src.utils.odcs_values import typed_text
from src.common.odps_extras import extras_json, merge_extras, mentions_extras, ID_KEY

logger = get_logger(__name__)


def _serialize_custom_property_value(value: Any) -> Optional[str]:
    """Serialize an ODPS custom-property value for the TEXT column.

    A null value is persisted as SQL NULL rather than the literal string
    ``"null"`` (e.g. UNRESOLVED placeholders imported with ``value: null``).
    Plain text is stored as is; every other value, and text that would read
    back as another type (``"42"``, ``"true"``), as JSON (``typed_text``, as
    for contracts), so the value keeps its JSON type through the round-trip.
    """
    return typed_text(value)


def _port_type_of(port: Dict[str, Any], default: Optional[str]) -> Optional[str]:
    """Port type from an update payload.

    ``model_dump(by_alias=True)`` names the key ``port_type``; plain dict payloads
    may use ``type``.
    """
    value = port.get('port_type', port.get('type'))
    return default if value is None else value


def _nth_name(seen: Dict[str, int], name: str) -> Tuple[str, int]:
    """(name, n) for the n-th port of that name in a list, counting from 0."""
    n = seen.get(name, 0)
    seen[name] = n + 1
    return name, n


def _ports_by_name(
    ports, keys: Iterable[str], name_attr: str = 'name',
) -> Dict[Tuple[str, int], Dict[str, Any]]:
    """The stored ports' values of ``keys``, read before the ports are replaced."""
    seen: Dict[str, int] = {}
    return {
        _nth_name(seen, getattr(port, name_attr)): {key: getattr(port, key) for key in keys}
        for port in ports
    }


ROOT_EXTRA_FIELDS = {'deprecated', 'synonyms', 'context'}
_EXTRA_FIELDS = {
    'elementId', 'tags', 'customProperties', 'authoritativeDefinitions', 'deprecated',
    'synonyms', 'context',
}


def _dump(model, fields: Iterable[str]) -> Dict[str, Any]:
    """The ``fields`` an API model was sent with, as the plain dict extras are stored from."""
    return model.model_dump(
        include=set(fields), by_alias=True, mode='json', exclude_unset=True,
    )


def _extras_of(model) -> Optional[str]:
    """``extra_json`` of an element sent as an API model: its id, tags, custom properties,
    definitions and the v1.1.0 fields it names."""
    return extras_json(_dump(model, _EXTRA_FIELDS))


def _extras_after(stored: Optional[str], payload: Dict[str, Any]) -> Optional[str]:
    """``extra_json`` of an updated element: the stored one, with what the payload names."""
    return merge_extras(stored, payload) if mentions_extras(payload) else stored


def _nested_extras(item: Any) -> Optional[str]:
    """``extra_json`` of a custom property or authoritative definition: its ODPS id and vendor."""
    data = item if isinstance(item, dict) else _dump(item, {'elementId', 'vendor'})
    element_id = data.get(ID_KEY, data.get('elementId'))
    found = {}
    if element_id not in (None, ''):
        found['id'] = str(element_id)
    if data.get('vendor') not in (None, ''):
        found['vendor'] = data['vendor']
    return json.dumps(found) if found else None


def _sent_or_stored(
    port_dict: Dict[str, Any], key: str, stored: Optional[Dict[str, Any]],
) -> Any:
    """The sent value (null included), else the stored port's, else None."""
    if key in port_dict:
        return port_dict[key]
    return (stored or {}).get(key)


def _sbom_of(sbom_dict: Dict[str, Any]) -> SBOMDb:
    return SBOMDb(
        type=sbom_dict.get('type') or 'external', url=sbom_dict.get('url'),
        extra_json=_extras_after(None, sbom_dict),
    )


class DataProductRepository(CRUDBase[DataProductDb, DataProductCreate, DataProductUpdate]):
    """Repository for ODPS v1.0.0 DataProduct CRUD operations."""

    def create(self, db: Session, *, obj_in: DataProductCreate) -> DataProductDb:
        """Create a new ODPS v1.0.0 Data Product with all relationships."""
        logger.debug(f"Creating ODPS v1.0.0 DataProduct: {obj_in.id}")

        try:
            # 1. Create core DataProduct
            # Persist consumer_principals as JSON-encoded TEXT for portability
            # across SQLite/Postgres. None / empty list -> None. Each principal
            # is dumped via model_dump() so we get plain {type, value} dicts.
            cp_value = getattr(obj_in, 'consumer_principals', None)
            cp_serializable = (
                [p.model_dump() if hasattr(p, 'model_dump') else p for p in cp_value]
                if cp_value
                else None
            )
            cp_json: Optional[str] = json.dumps(cp_serializable) if cp_serializable else None

            # Default version_family_id to self.id on initial creates
            # (callers that clone new versions pass source.version_family_id
            # explicitly so the whole family shares one key).
            family_id = getattr(obj_in, 'version_family_id', None) or obj_in.id
            db_obj = self.model(
                id=obj_in.id,
                api_version=obj_in.apiVersion,
                kind=obj_in.kind,
                status=obj_in.status,
                lifecycle_stage_group_id=getattr(obj_in, 'lifecycle_stage_group_id', None),
                name=obj_in.name,
                version=obj_in.version,
                tenant=obj_in.tenant,
                owner_team_id=obj_in.owner_team_id,
                # Preserve project_id from the input schema. Historic
                # comment claimed "Set via manager if needed", but the
                # manager never populated it from this path, so any DP
                # POSTed with a project_id silently lost it on create.
                # (DataProductCreate / DataProduct both declare the
                # field, so reading via attribute is safe.)
                project_id=getattr(obj_in, 'project_id', None),
                max_level_inheritance=obj_in.max_level_inheritance,
                parent_product_id=getattr(obj_in, 'parent_product_id', None),
                version_family_id=family_id,
                base_name=getattr(obj_in, 'base_name', None),
                change_summary=getattr(obj_in, 'change_summary', None),
                draft_owner_id=getattr(obj_in, 'draft_owner_id', None),
                consumer_principals=cp_json,
                extra_json=extras_json(_dump(obj_in, ROOT_EXTRA_FIELDS)),
            )
            # An imported ODPS document carries its own creation timestamp; without
            # one the column's server default (now) applies.
            created_ts = getattr(obj_in, 'productCreatedTs', None)
            if created_ts is not None:
                db_obj.product_created_ts = created_ts

            # 2. Create Structured Description (One-to-One)
            if obj_in.description:
                desc_obj = DescriptionDb(
                    purpose=obj_in.description.purpose,
                    limitations=obj_in.description.limitations,
                    usage=obj_in.description.usage,
                    extra_json=_extras_of(obj_in.description),
                )
                db_obj.description = desc_obj

            # 3. Create Authoritative Definitions (One-to-Many)
            if obj_in.authoritativeDefinitions:
                for auth_def in obj_in.authoritativeDefinitions:
                    auth_obj = AuthoritativeDefinitionDb(
                        type=auth_def.type,
                        url=auth_def.url,
                        description=auth_def.description,
                        extra_json=_nested_extras(auth_def),
                    )
                    db_obj.authoritative_definitions.append(auth_obj)

            # 4. Create Custom Properties (One-to-Many)
            if obj_in.customProperties:
                for custom_prop in obj_in.customProperties:
                    # Store value as JSON string to support any type. A null value
                    # is stored as SQL NULL rather than the literal string "null"
                    # (json.dumps(None) == "null"), so absent values round-trip as
                    # null instead of a bogus "null" string.
                    value_str = _serialize_custom_property_value(custom_prop.value)
                    prop_obj = CustomPropertyDb(
                        property=custom_prop.property,
                        value=value_str,
                        description=custom_prop.description,
                        extra_json=_nested_extras(custom_prop),
                    )
                    db_obj.custom_properties.append(prop_obj)

            # 5. Create Input Ports (One-to-Many)
            if obj_in.inputPorts:
                for port in obj_in.inputPorts:
                    port_obj = InputPortDb(
                        name=port.name,
                        version=port.version,
                        contract_id=port.contractId,
                        asset_type=port.assetType,
                        asset_identifier=port.assetIdentifier,
                        extra_json=_extras_of(port),
                    )
                    db_obj.input_ports.append(port_obj)

            # 6. Create Output Ports (One-to-Many) with SBOM and InputContracts
            if obj_in.outputPorts:
                for port in obj_in.outputPorts:
                    # Serialize server as JSON string
                    server_json = None
                    if port.server:
                        server_json = json.dumps(port.server.model_dump(exclude_none=True))

                    port_obj = OutputPortDb(
                        name=port.name,
                        version=port.version,
                        description=port.description,
                        port_type=port.type,
                        contract_id=port.contractId,
                        delivery_method_id=coerce_uuid(port.deliveryMethodId),
                        asset_type=port.assetType,
                        asset_identifier=port.assetIdentifier,
                        status=port.status,
                        server=server_json,
                        contains_pii=port.containsPii,
                        auto_approve=port.autoApprove,
                        extra_json=_extras_of(port),
                    )

                    # Create SBOM entries for this output port
                    if port.sbom:
                        for sbom in port.sbom:
                            sbom_obj = SBOMDb(
                                type=sbom.type,
                                url=sbom.url,
                                extra_json=_extras_of(sbom),
                            )
                            port_obj.sbom.append(sbom_obj)

                    # Create InputContract entries for this output port
                    if port.inputContracts:
                        for input_contract in port.inputContracts:
                            contract_obj = InputContractDb(
                                contract_id=input_contract.id,
                                contract_version=input_contract.version
                            )
                            port_obj.input_contracts.append(contract_obj)

                    db_obj.output_ports.append(port_obj)

            # 7. Create Management Ports (One-to-Many) - NEW in ODPS v1.0.0
            if obj_in.managementPorts:
                for mgmt_port in obj_in.managementPorts:
                    mgmt_obj = ManagementPortDb(
                        name=mgmt_port.name,
                        content=mgmt_port.content,
                        port_type=mgmt_port.type,
                        url=mgmt_port.url,
                        channel=mgmt_port.channel,
                        description=mgmt_port.description,
                        extra_json=_extras_of(mgmt_port),
                    )
                    db_obj.management_ports.append(mgmt_obj)

            # 8. Create Support Channels (One-to-Many)
            if obj_in.support:
                for support in obj_in.support:
                    support_obj = SupportDb(
                        channel=support.channel,
                        url=support.url,
                        description=support.description,
                        tool=support.tool,
                        scope=support.scope,
                        invitation_url=support.invitationUrl,
                        extra_json=_extras_of(support),
                    )
                    db_obj.support_channels.append(support_obj)

            # 9. Create Team (One-to-One) with Members (One-to-Many)
            if obj_in.team:
                team_obj = DataProductTeamDb(
                    name=obj_in.team.name,
                    description=obj_in.team.description,
                    extra_json=_extras_of(obj_in.team),
                )

                # Create Team Members
                if obj_in.team.members:
                    for member in obj_in.team.members:
                        member_obj = DataProductTeamMemberDb(
                            username=member.username,
                            name=member.name,
                            description=member.description,
                            role=member.role,
                            date_in=member.dateIn,
                            date_out=member.dateOut,
                            replaced_by_username=member.replacedByUsername,
                            extra_json=_extras_of(member),
                        )
                        team_obj.members.append(member_obj)

                db_obj.team = team_obj

            # 10. Persist to database
            db.add(db_obj)
            db.flush()
            db.refresh(db_obj)
            logger.info(f"Successfully created ODPS v1.0.0 DataProduct: {db_obj.id}")
            return db_obj

        except Exception as e:
            logger.error(f"Database error creating ODPS DataProduct: {e}", exc_info=True)
            db.rollback()
            raise

    def update(self, db: Session, *, db_obj: DataProductDb, obj_in: Union[DataProductUpdate, Dict[str, Any]]) -> DataProductDb:
        """Update an ODPS v1.0.0 Data Product with all relationships."""
        logger.debug(f"Updating ODPS v1.0.0 DataProduct: {db_obj.id}")

        # Convert Pydantic model to dict if necessary
        if not isinstance(obj_in, dict):
            update_data = obj_in.model_dump(exclude_unset=True, by_alias=True)
        else:
            update_data = obj_in

        try:
            # 1. Update core fields
            if 'apiVersion' in update_data:
                db_obj.api_version = update_data['apiVersion']
            if 'kind' in update_data:
                db_obj.kind = update_data['kind']
            if 'status' in update_data:
                db_obj.status = update_data['status']
            if 'name' in update_data:
                db_obj.name = update_data['name']
            if 'version' in update_data:
                db_obj.version = update_data['version']
            # domain assignment handled via entity_domain_associations (see manager)
            if 'tenant' in update_data:
                db_obj.tenant = update_data['tenant']
            if 'owner_team_id' in update_data:
                db_obj.owner_team_id = update_data['owner_team_id']
            if 'project_id' in update_data:
                db_obj.project_id = update_data['project_id']
            if 'max_level_inheritance' in update_data:
                db_obj.max_level_inheritance = update_data['max_level_inheritance']
            # consumer_principals — incoming list-of-dicts from
            # model_dump(by_alias=True) above; serialize as JSON TEXT.
            if 'consumer_principals' in update_data:
                cp_value = update_data['consumer_principals']
                cp_serializable = (
                    [p.model_dump() if hasattr(p, 'model_dump') else p for p in cp_value]
                    if cp_value
                    else None
                )
                db_obj.consumer_principals = json.dumps(cp_serializable) if cp_serializable else None
            if any(k in update_data for k in ROOT_EXTRA_FIELDS):
                db_obj.extra_json = merge_extras(db_obj.extra_json, update_data)

            # 2. Update Structured Description
            if 'description' in update_data:
                if db_obj.description:
                    # Update existing
                    desc_data = update_data['description']
                    db_obj.description.purpose = desc_data.get('purpose', db_obj.description.purpose)
                    db_obj.description.limitations = desc_data.get('limitations', db_obj.description.limitations)
                    db_obj.description.usage = desc_data.get('usage', db_obj.description.usage)
                    db_obj.description.extra_json = _extras_after(
                        db_obj.description.extra_json, desc_data)
                else:
                    # Create new
                    desc_data = update_data['description']
                    desc_obj = DescriptionDb(
                        purpose=desc_data.get('purpose'),
                        limitations=desc_data.get('limitations'),
                        usage=desc_data.get('usage'),
                        extra_json=_extras_after(None, desc_data),
                    )
                    db_obj.description = desc_obj

            # 3. Update Authoritative Definitions (replace all)
            if 'authoritativeDefinitions' in update_data:
                db_obj.authoritative_definitions.clear()
                for auth_def_dict in update_data['authoritativeDefinitions'] or []:
                    auth_obj = AuthoritativeDefinitionDb(
                        type=auth_def_dict['type'],
                        url=auth_def_dict['url'],
                        description=auth_def_dict.get('description'),
                        extra_json=_nested_extras(auth_def_dict),
                    )
                    db_obj.authoritative_definitions.append(auth_obj)

            # 4. Update Custom Properties (replace all)
            if 'customProperties' in update_data:
                # The product API hides the compliance values an import couldn't
                # write, so an edit doesn't send them back, and the manager drops
                # them from an edit by a caller who may not write values: keep the
                # stored ones unless the payload has them.
                incoming = {p.get('property') for p in update_data['customProperties'] or []}
                kept = [
                    p for p in db_obj.custom_properties
                    if p.property == COMPLIANCE_UNMATCHED_PROPERTY
                    and COMPLIANCE_UNMATCHED_PROPERTY not in incoming
                ]
                db_obj.custom_properties.clear()
                db_obj.custom_properties.extend(
                    CustomPropertyDb(property=p.property, value=p.value, description=p.description)
                    for p in kept
                )
                for prop_dict in update_data['customProperties'] or []:
                    value_str = _serialize_custom_property_value(prop_dict.get('value'))
                    prop_obj = CustomPropertyDb(
                        property=prop_dict['property'],
                        value=value_str,
                        description=prop_dict.get('description'),
                        extra_json=_nested_extras(prop_dict),
                    )
                    db_obj.custom_properties.append(prop_obj)

            # 5. Update Input Ports (replace all). A port left out of the list is
            # removed; a field left out of a port keeps the value of the stored port
            # of that name (the n-th of a repeated name), as for output ports.
            if 'input_ports' in update_data:
                stored_ports = _ports_by_name(
                    db_obj.input_ports,
                    ('version', 'contract_id', 'asset_type', 'asset_identifier', 'extra_json'))
                db_obj.input_ports.clear()
                incoming_names: Dict[str, int] = {}
                for port_dict in update_data['input_ports'] or []:
                    stored = stored_ports.get(_nth_name(incoming_names, port_dict['name']))
                    port_obj = InputPortDb(
                        name=port_dict['name'],
                        version=_sent_or_stored(port_dict, 'version', stored),
                        contract_id=_sent_or_stored(port_dict, 'contract_id', stored),
                        asset_type=_sent_or_stored(port_dict, 'asset_type', stored),
                        asset_identifier=_sent_or_stored(port_dict, 'asset_identifier', stored),
                        extra_json=_extras_after((stored or {}).get('extra_json'), port_dict),
                    )
                    db_obj.input_ports.append(port_obj)

            # 6. Update Output Ports (upsert to preserve IDs for entity relationships)
            if 'output_ports' in update_data:
                incoming_ports = update_data['output_ports'] or []
                existing_by_id = {p.id: p for p in db_obj.output_ports}
                incoming_ids = set()

                for port_dict in incoming_ports:
                    port_id = port_dict.get('id')
                    server_json = None
                    if port_dict.get('server'):
                        server_json = json.dumps(port_dict['server']) if isinstance(port_dict['server'], dict) else port_dict['server']

                    if port_id and port_id in existing_by_id:
                        # Update existing port in place
                        port_obj = existing_by_id[port_id]
                        port_obj.name = port_dict['name']
                        port_obj.version = port_dict['version']
                        # A field the caller leaves out keeps its stored value (the
                        # port dialog sends only what it edits); null or [] clears it.
                        # The contract is the exception: an omitted one is an unlink,
                        # as the versioning check reads it.
                        if 'description' in port_dict:
                            port_obj.description = port_dict.get('description')
                        if 'port_type' in port_dict or 'type' in port_dict:
                            port_obj.port_type = _port_type_of(port_dict, None)
                        port_obj.contract_id = port_dict.get('contract_id')
                        # Preserve existing delivery_method_id on partial updates: only
                        # write if the caller explicitly included the key. Caller can still
                        # clear the FK by sending an explicit null. Without this guard, any
                        # update payload built from a UI that does not surface the delivery
                        # method field (e.g. a name/description edit) would silently NULL
                        # the FK on every save.
                        if 'delivery_method_id' in port_dict:
                            port_obj.delivery_method_id = coerce_uuid(
                                port_dict.get('delivery_method_id'))
                        if 'asset_type' in port_dict:
                            port_obj.asset_type = port_dict.get('asset_type')
                        if 'asset_identifier' in port_dict:
                            port_obj.asset_identifier = port_dict.get('asset_identifier')
                        if 'status' in port_dict:
                            port_obj.status = port_dict.get('status')
                        if 'server' in port_dict:
                            port_obj.server = server_json
                        if 'contains_pii' in port_dict:
                            port_obj.contains_pii = bool(port_dict.get('contains_pii'))
                        if 'auto_approve' in port_dict:
                            port_obj.auto_approve = bool(port_dict.get('auto_approve'))
                        port_obj.extra_json = _extras_after(port_obj.extra_json, port_dict)

                        # Replace SBOM
                        if 'sbom' in port_dict:
                            port_obj.sbom.clear()
                            for sbom_dict in port_dict['sbom'] or []:
                                port_obj.sbom.append(_sbom_of(sbom_dict))
                        # Replace InputContracts
                        if 'input_contracts' in port_dict:
                            port_obj.input_contracts.clear()
                            for contract_dict in port_dict['input_contracts'] or []:
                                port_obj.input_contracts.append(InputContractDb(contract_id=contract_dict['id'], contract_version=contract_dict['version']))

                        incoming_ids.add(port_id)
                    else:
                        # Create new port
                        port_obj = OutputPortDb(
                            name=port_dict['name'],
                            version=port_dict['version'],
                            description=port_dict.get('description'),
                            port_type=_port_type_of(port_dict, None),
                            contract_id=port_dict.get('contract_id'),
                            delivery_method_id=coerce_uuid(port_dict.get('delivery_method_id')),
                            asset_type=port_dict.get('asset_type'),
                            asset_identifier=port_dict.get('asset_identifier'),
                            status=port_dict.get('status'),
                            server=server_json,
                            contains_pii=port_dict.get('contains_pii', False),
                            auto_approve=port_dict.get('auto_approve', False),
                            extra_json=_extras_after(None, port_dict),
                        )
                        if port_dict.get('sbom'):
                            for sbom_dict in port_dict['sbom']:
                                port_obj.sbom.append(_sbom_of(sbom_dict))
                        if port_dict.get('input_contracts'):
                            for contract_dict in port_dict['input_contracts']:
                                port_obj.input_contracts.append(InputContractDb(contract_id=contract_dict['id'], contract_version=contract_dict['version']))
                        db_obj.output_ports.append(port_obj)
                        if port_obj.id:
                            incoming_ids.add(port_obj.id)

                # Remove ports that are no longer in the payload
                for old_id, old_port in existing_by_id.items():
                    if old_id not in incoming_ids:
                        db_obj.output_ports.remove(old_port)
                        db.delete(old_port)

            # 7. Update Management Ports (replace all), as input ports: a port left
            # out of the list is removed, a field left out of a port is kept.
            if 'management_ports' in update_data:
                stored_ports = _ports_by_name(
                    db_obj.management_ports,
                    ('port_type', 'url', 'channel', 'description', 'extra_json'))
                db_obj.management_ports.clear()
                incoming_names = {}
                for mgmt_dict in update_data['management_ports'] or []:
                    stored = stored_ports.get(_nth_name(incoming_names, mgmt_dict['name']))
                    if 'port_type' in mgmt_dict or 'type' in mgmt_dict or not stored:
                        port_type = _port_type_of(mgmt_dict, 'rest')
                    else:
                        port_type = stored['port_type']
                    mgmt_obj = ManagementPortDb(
                        name=mgmt_dict['name'],
                        content=mgmt_dict['content'],
                        port_type=port_type,
                        url=_sent_or_stored(mgmt_dict, 'url', stored),
                        channel=_sent_or_stored(mgmt_dict, 'channel', stored),
                        description=_sent_or_stored(mgmt_dict, 'description', stored),
                        extra_json=_extras_after((stored or {}).get('extra_json'), mgmt_dict),
                    )
                    db_obj.management_ports.append(mgmt_obj)

            # 8. Update Support Channels (replace all)
            if 'support_channels' in update_data:
                stored_support = _ports_by_name(db_obj.support_channels, ('extra_json',), 'channel')
                db_obj.support_channels.clear()
                incoming_names = {}
                for support_dict in update_data['support_channels'] or []:
                    stored = stored_support.get(_nth_name(incoming_names, support_dict['channel']))
                    support_obj = SupportDb(
                        channel=support_dict['channel'],
                        url=support_dict['url'],
                        description=support_dict.get('description'),
                        tool=support_dict.get('tool'),
                        scope=support_dict.get('scope'),
                        invitation_url=support_dict.get('invitation_url'),
                        extra_json=_extras_after((stored or {}).get('extra_json'), support_dict),
                    )
                    db_obj.support_channels.append(support_obj)

            # 9. Update Team with Members (replace all)
            if 'team' in update_data:
                team_dict = update_data['team']
                # Only process team if team_dict is not None
                if team_dict is not None:
                    if db_obj.team:
                        # Update existing team
                        db_obj.team.name = team_dict.get('name', db_obj.team.name)
                        db_obj.team.description = team_dict.get('description', db_obj.team.description)
                        db_obj.team.extra_json = _extras_after(db_obj.team.extra_json, team_dict)

                        # Replace members
                        stored_members = _ports_by_name(
                            db_obj.team.members, ('extra_json',), 'username')
                        db_obj.team.members.clear()
                        incoming_names = {}
                        if team_dict.get('members'):
                            for member_dict in team_dict['members']:
                                stored = stored_members.get(
                                    _nth_name(incoming_names, member_dict['username']))
                                member_obj = DataProductTeamMemberDb(
                                    username=member_dict['username'],
                                    name=member_dict.get('name'),
                                    description=member_dict.get('description'),
                                    role=member_dict.get('role'),
                                    date_in=member_dict.get('date_in'),
                                    date_out=member_dict.get('date_out'),
                                    replaced_by_username=member_dict.get('replaced_by_username'),
                                    extra_json=_extras_after(
                                        (stored or {}).get('extra_json'), member_dict),
                                )
                                db_obj.team.members.append(member_obj)
                    else:
                        # Create new team
                        team_obj = DataProductTeamDb(
                            name=team_dict.get('name'),
                            description=team_dict.get('description'),
                            extra_json=_extras_after(None, team_dict),
                        )

                        if team_dict.get('members'):
                            for member_dict in team_dict['members']:
                                member_obj = DataProductTeamMemberDb(
                                    username=member_dict['username'],
                                    name=member_dict.get('name'),
                                    description=member_dict.get('description'),
                                    role=member_dict.get('role'),
                                    date_in=member_dict.get('date_in'),
                                    date_out=member_dict.get('date_out'),
                                    replaced_by_username=member_dict.get('replaced_by_username'),
                                    extra_json=_extras_after(None, member_dict),
                                )
                                team_obj.members.append(member_obj)

                        db_obj.team = team_obj

            # 10. Persist changes
            db.add(db_obj)
            db.flush()
            db.refresh(db_obj)
            logger.info(f"Successfully updated ODPS v1.0.0 DataProduct: {db_obj.id}")
            return db_obj

        except Exception as e:
            logger.error(f"Database error updating ODPS DataProduct {db_obj.id}: {e}", exc_info=True)
            db.rollback()
            raise

    def get(self, db: Session, id: Any) -> Optional[DataProductDb]:
        """Get a single ODPS v1.0.0 Data Product with all relationships eagerly loaded."""
        logger.debug(f"Fetching ODPS v1.0.0 DataProduct: {id}")
        try:
            return db.query(self.model).options(
                selectinload(self.model.description),
                selectinload(self.model.authoritative_definitions),
                selectinload(self.model.custom_properties),
                selectinload(self.model.input_ports),
                selectinload(self.model.output_ports).selectinload(OutputPortDb.sbom),
                selectinload(self.model.output_ports).selectinload(OutputPortDb.input_contracts),
                selectinload(self.model.management_ports),
                selectinload(self.model.support_channels),
                selectinload(self.model.team).selectinload(DataProductTeamDb.members)
            ).filter(self.model.id == id).first()
        except Exception as e:
            logger.error(f"Database error fetching ODPS DataProduct {id}: {e}", exc_info=True)
            db.rollback()
            raise

    def get_multi(
        self,
        db: Session,
        *,
        skip: int = 0,
        limit: Optional[int] = None,
        project_id: Optional[str] = None,
        is_admin: bool = False,
        caller_email: Optional[str] = None,
        caller_team_ids: Optional[List[str]] = None,
        caller_project_ids: Optional[List[str]] = None,
        caller_username: Optional[str] = None,
        read_projection: bool = False,
    ) -> List[DataProductDb]:
        """Get multiple ODPS v1.0.0 Data Products with all relationships eagerly loaded.

        Authorization cascade for non-admins (any condition grants visibility):
          - ``project_id`` IN ``caller_project_ids``
          - ``owner_team_id`` IN ``caller_team_ids``
          - ``draft_owner_id`` is ``caller_email`` or ``caller_username``,
            trimmed and case-insensitive  (creator ownership — works
            for drafts AND non-drafts, so the same field serves "single-user
            ownership" without a separate column)

        If the caller is not admin AND none of the scope inputs are provided
        (no email, no teams, no projects), this returns an empty list — i.e.
        fail-closed. The same applies transitively to legacy / orphan rows
        (no project_id, no owner_team_id, no draft_owner_id): a non-admin
        never sees them. They can be promoted by an admin later.

        Args:
            db: Database session
            skip: Number of records to skip
            limit: Maximum number of records to return (``None`` = no limit)
            project_id: Optional query-param project filter (applied AFTER
                scoping, as a narrowing filter). Ignored when ``is_admin``.
            is_admin: If True, return all products regardless of scope.
            caller_email: Caller's email (matched against ``draft_owner_id``).
            caller_team_ids: Caller's team memberships (matched against
                ``owner_team_id``).
            caller_project_ids: Caller's accessible project IDs (matched
                against ``project_id``).
            caller_username: Caller's username, matched with the email against
                ``draft_owner_id`` (the routes stamp the username, the tools the email).

        Returns:
            List of DataProductDb objects
        """
        logger.debug(
            f"Fetching multiple ODPS v1.0.0 DataProducts (skip: {skip}, limit: {limit}, "
            f"project_id: {project_id}, is_admin: {is_admin}, caller_email: {caller_email}, "
            f"teams: {len(caller_team_ids) if caller_team_ids else 0}, "
            f"projects: {len(caller_project_ids) if caller_project_ids else 0})"
        )
        try:
            # A LIMIT/OFFSET without unique ordering can select different parents
            # in subquery eager loads. Keep ID-based select-in loading for pages.
            collection_loader = subqueryload if not skip and limit is None else selectinload
            query = db.query(self.model)

            if not is_admin:
                # Build ownership-scope filter from caller context. Each clause
                # is appended only when the corresponding input is populated so
                # we never produce a SQL-level ``IN ()`` (which Postgres rejects
                # and SQLite treats as always-false anyway).
                scope_clauses = []
                if caller_project_ids:
                    scope_clauses.append(self.model.project_id.in_(caller_project_ids))
                if caller_team_ids:
                    scope_clauses.append(self.model.owner_team_id.in_(caller_team_ids))
                identities = caller_identities(caller_email, caller_username)
                if identities:
                    scope_clauses.append(draft_owner_clause(self.model.draft_owner_id, identities))

                if not scope_clauses:
                    # Fail-closed: non-admin with no resolvable scope sees
                    # nothing. This is the safe behavior when route hasn't
                    # plumbed scope through (back-compat call sites), or when
                    # the caller genuinely owns no project/team/draft.
                    logger.debug(
                        "Non-admin caller has no scope (no email/teams/projects); "
                        "returning empty list (fail-closed)"
                    )
                    return []

                query = query.filter(or_(*scope_clauses))

                # Optional fast-path narrowing by query-param project_id.
                # Applied ON TOP of the scope filter (an AND), not in place of
                # it. We keep the legacy "null project_id" allowance so users
                # can still see legacy products they own via team/email even
                # when filtering by a specific project.
                if project_id:
                    logger.debug(f"Additionally filtering products by project_id query param: {project_id}")
                    query = query.filter(
                        or_(
                            self.model.project_id == project_id,
                            self.model.project_id.is_(None),
                        )
                    )
            elif project_id:
                # Admin with explicit project filter — keep prior semantics
                logger.debug(f"Admin filtering products by project_id: {project_id}")
                query = query.filter(
                    or_(
                        self.model.project_id == project_id,
                        self.model.project_id.is_(None),
                    )
                )

            if read_projection and not skip and limit is None:
                return self._read_projections(db, query)
            query = query.options(
                joinedload(self.model.description),
                collection_loader(self.model.authoritative_definitions),
                collection_loader(self.model.custom_properties),
                collection_loader(self.model.input_ports),
                collection_loader(self.model.output_ports).selectinload(OutputPortDb.sbom),
                collection_loader(self.model.output_ports).selectinload(OutputPortDb.input_contracts),
                collection_loader(self.model.management_ports),
                collection_loader(self.model.support_channels),
                joinedload(self.model.team).selectinload(DataProductTeamDb.members)
            )
            return query.offset(skip).limit(limit).all()
        except Exception as e:
            logger.error(f"Database error fetching multiple ODPS DataProducts: {e}", exc_info=True)
            db.rollback()
            raise

    def _read_projections(self, db, query):
        """Read parent values without allocating instrumented parent collections."""
        session = db.current() if isinstance(db, ManagerSession) else db
        rows = query.with_entities(*self.model.__table__.c).all()
        products = {
            str(row.id): ReadProjection(dict(row._mapping), session=session,
                                       table=self.model.__table__)
            for row in rows
        }
        if not products:
            return []
        ids = list(products)
        for name in ("description", "authoritative_definitions", "custom_properties",
                     "input_ports", "output_ports", "management_ports", "support_channels", "team"):
            relationship = getattr(self.model, name).property
            child = relationship.mapper.class_
            for product in products.values():
                setattr(product, name, [] if relationship.uselist else None)
            for offset in range(0, len(ids), 500):
                children = db.query(child).filter(child.product_id.in_(ids[offset:offset + 500]))
                if name == "output_ports":
                    children = children.options(selectinload(child.sbom), selectinload(child.input_contracts))
                elif name == "team":
                    children = children.options(selectinload(child.members))
                for row in children.all():
                    product = products[str(row.product_id)]
                    if relationship.uselist:
                        getattr(product, name).append(row)
                    else:
                        setattr(product, name, row)
        type_model = self.model.product_type.property.mapper.class_
        type_ids = list({p.product_type_id for p in products.values()
                         if p.product_type_id is not None})
        types = {}
        for offset in range(0, len(type_ids), 500):
            types.update({str(row.id): row for row in db.query(type_model).filter(
                type_model.id.in_(type_ids[offset:offset + 500])).all()})
        for product in products.values():
            product.product_type = types.get(str(product.product_type_id))
        return list(products.values())

    # --- ODPS-specific queries ---

    def get_distinct_statuses(self, db: Session) -> List[str]:
        """Get distinct status values from ODPS Data Products."""
        logger.debug("Querying distinct ODPS statuses...")
        try:
            result = db.execute(
                select(distinct(self.model.status)).where(self.model.status.isnot(None))
            ).scalars().all()
            return sorted(list(result))
        except Exception as e:
            logger.error(f"Error querying distinct ODPS statuses: {e}", exc_info=True)
            return []

    def get_distinct_domains(self, db: Session) -> List[str]:
        """Get distinct domain IDs assigned to Data Products (via the junction table)."""
        logger.debug("Querying distinct data-product domain IDs...")
        try:
            result = db.execute(
                select(distinct(EntityDomainAssociationDb.domain_id)).where(
                    EntityDomainAssociationDb.entity_type == "data_product"
                )
            ).scalars().all()
            return sorted([r for r in result if r])
        except Exception as e:
            logger.error(f"Error querying distinct data-product domains: {e}", exc_info=True)
            return []

    def get_distinct_tenants(self, db: Session) -> List[str]:
        """Get distinct tenant values from ODPS Data Products."""
        logger.debug("Querying distinct ODPS tenants...")
        try:
            result = db.execute(
                select(distinct(self.model.tenant)).where(self.model.tenant.isnot(None))
            ).scalars().all()
            return sorted(list(result))
        except Exception as e:
            logger.error(f"Error querying distinct ODPS tenants: {e}", exc_info=True)
            return []

    def get_distinct_product_types(self, db: Session) -> List[str]:
        """Get distinct output port type values from ODPS Data Products."""
        from src.db_models.data_products import OutputPortDb
        logger.debug("Querying distinct ODPS product types (output port types)...")
        try:
            result = db.execute(
                select(distinct(OutputPortDb.port_type)).where(OutputPortDb.port_type.isnot(None))
            ).scalars().all()
            return sorted(list(result))
        except Exception as e:
            logger.error(f"Error querying distinct ODPS product types: {e}", exc_info=True)
            return []

    def get_output_port_ids_for_products(
        self, db: Session, *, product_ids: Iterable[str]
    ) -> Set[str]:
        """Return the set of OutputPort IDs belonging to the given DataProducts."""
        pids = list(product_ids)
        if not pids:
            return set()
        try:
            rows = (
                db.query(OutputPortDb.id)
                .filter(OutputPortDb.product_id.in_(pids))
                .all()
            )
            return {str(r[0]) for r in rows}
        except Exception:
            logger.exception("Failed to fetch output port IDs for product scoping")
            return set()

    def get_distinct_owners(self, db: Session) -> List[str]:
        """Get distinct owner names from ODPS Data Product teams."""
        from src.db_models.data_products import DataProductTeamMemberDb
        logger.debug("Querying distinct ODPS product owners...")
        try:
            result = db.execute(
                select(distinct(DataProductTeamMemberDb.name))
                .where(DataProductTeamMemberDb.role == 'owner')
                .where(DataProductTeamMemberDb.name.isnot(None))
            ).scalars().all()
            return sorted(list(result))
        except Exception as e:
            logger.error(f"Error querying distinct ODPS product owners: {e}", exc_info=True)
            return []

    def get_by_status(self, db: Session, status: str, skip: int = 0, limit: int = 100) -> List[DataProductDb]:
        """Get ODPS Data Products filtered by status."""
        logger.debug(f"Fetching ODPS DataProducts with status '{status}' (skip: {skip}, limit: {limit})")
        try:
            return db.query(self.model).options(
                selectinload(self.model.description),
                selectinload(self.model.input_ports),
                selectinload(self.model.output_ports),
                selectinload(self.model.team).selectinload(DataProductTeamDb.members)
            ).filter(self.model.status == status).offset(skip).limit(limit).all()
        except Exception as e:
            logger.error(f"Database error fetching ODPS DataProducts by status: {e}", exc_info=True)
            db.rollback()
            raise

    def get_by_domain(self, db: Session, domain: str, skip: int = 0, limit: int = 100) -> List[DataProductDb]:
        """Get Data Products assigned to a domain (primary OR additional; any-of via junction).

        ``domain`` is a domain ID.
        """
        logger.debug(f"Fetching DataProducts for domain '{domain}' (skip: {skip}, limit: {limit})")
        try:
            product_ids = entity_domain_repo.find_entity_ids_by_domain(
                db, domain_id=domain, entity_type="data_product"
            )
            if not product_ids:
                return []
            return db.query(self.model).options(
                selectinload(self.model.description),
                selectinload(self.model.input_ports),
                selectinload(self.model.output_ports),
                selectinload(self.model.team).selectinload(DataProductTeamDb.members)
            ).filter(self.model.id.in_(product_ids)).offset(skip).limit(limit).all()
        except Exception as e:
            logger.error(f"Database error fetching DataProducts by domain: {e}", exc_info=True)
            db.rollback()
            raise

    # --- Project filtering methods (Databricks extension) ---

    def get_by_project(self, db: Session, project_id: str, skip: int = 0, limit: int = 100) -> List[DataProductDb]:
        """Get ODPS Data Products filtered by project_id (Databricks extension)."""
        logger.debug(f"Fetching ODPS DataProducts for project {project_id} (skip: {skip}, limit: {limit})")
        try:
            return db.query(self.model).options(
                selectinload(self.model.description),
                selectinload(self.model.input_ports),
                selectinload(self.model.output_ports),
                selectinload(self.model.team).selectinload(DataProductTeamDb.members)
            ).filter(self.model.project_id == project_id).offset(skip).limit(limit).all()
        except Exception as e:
            logger.error(f"Database error fetching ODPS DataProducts by project: {e}", exc_info=True)
            db.rollback()
            raise

    def get_without_project(self, db: Session, skip: int = 0, limit: int = 100) -> List[DataProductDb]:
        """Get ODPS Data Products not assigned to any project."""
        logger.debug(f"Fetching ODPS DataProducts without project (skip: {skip}, limit: {limit})")
        try:
            return db.query(self.model).options(
                selectinload(self.model.description),
                selectinload(self.model.input_ports),
                selectinload(self.model.output_ports),
                selectinload(self.model.team).selectinload(DataProductTeamDb.members)
            ).filter(self.model.project_id.is_(None)).offset(skip).limit(limit).all()
        except Exception as e:
            logger.error(f"Database error fetching ODPS DataProducts without project: {e}", exc_info=True)
            db.rollback()
            raise

    def count_by_project(self, db: Session, project_id: str) -> int:
        """Count ODPS Data Products for a specific project."""
        logger.debug(f"Counting ODPS DataProducts for project {project_id}")
        try:
            return db.query(self.model).filter(self.model.project_id == project_id).count()
        except Exception as e:
            logger.error(f"Database error counting ODPS DataProducts by project: {e}", exc_info=True)
            db.rollback()
            raise

    # ==================== Visibility Methods ====================

    def get_visible_products(
        self,
        db: Session,
        current_user: str,
        user_projects: List[str],
        caller_email: Optional[str] = None,
    ) -> List[DataProductDb]:
        """Get products visible to user based on three-tier visibility model.
        
        Visibility tiers:
        - Tier 3: Published to marketplace (everyone can see)
        - Tier 2: Team/project versions (no personal owner, in user's projects)
        - Tier 1: User's own personal drafts
        
        Args:
            db: Database session
            current_user: Username of current user
            user_projects: List of project IDs the user has access to
            caller_email: The same user's email; a draft stamped with either
                (trimmed, case-insensitive) is theirs
            
        Returns:
            List of visible DataProductDb objects
        """
        logger.debug(f"Getting visible products for user {current_user}")
        try:
            return db.query(self.model).filter(
                or_(
                    # Tier 3: Published to marketplace (everyone can see)
                    self.model.publication_scope != "none",
                    # Tier 2: Team/project versions (no personal owner, in user's projects)
                    and_(
                        self.model.draft_owner_id.is_(None),
                        self.model.project_id.in_(user_projects) if user_projects else False
                    ),
                    # Tier 1: User's own personal drafts
                    draft_owner_clause(
                        self.model.draft_owner_id, caller_identities(current_user, caller_email),
                    ),
                )
            ).all()
        except Exception as e:
            logger.error(f"Error getting visible products: {e}", exc_info=True)
            raise

    def get_user_personal_drafts(
        self,
        db: Session,
        current_user: str,
        caller_email: Optional[str] = None,
    ) -> List[DataProductDb]:
        """Get all personal drafts owned by the current user.
        
        Args:
            db: Database session
            current_user: Username of current user
            caller_email: The same user's email; a draft stamped with either
                (trimmed, case-insensitive) is theirs
            
        Returns:
            List of personal draft DataProductDb objects (none without a caller:
            never the rows with no ``draft_owner_id``)
        """
        logger.debug(f"Getting personal drafts for user {current_user}")
        identities = caller_identities(current_user, caller_email)
        if not identities:
            return []
        try:
            return db.query(self.model).filter(
                draft_owner_clause(self.model.draft_owner_id, identities)
            ).all()
        except Exception as e:
            logger.error(f"Error getting personal drafts: {e}", exc_info=True)
            raise

    def is_visible_to_user(
        self,
        db: Session,
        product_id: str,
        current_user: str,
        user_projects: List[str],
        caller_email: Optional[str] = None,
    ) -> bool:
        """Check if a specific product is visible to the current user.
        
        Args:
            db: Database session
            product_id: ID of the product to check
            current_user: Username of current user
            user_projects: List of project IDs the user has access to
            caller_email: The same user's email; a draft stamped with either
                (trimmed, case-insensitive) is theirs
            
        Returns:
            True if visible, False otherwise
        """
        logger.debug(f"Checking visibility of product {product_id} for user {current_user}")
        try:
            product = db.query(self.model).filter(self.model.id == product_id).first()
            if not product:
                return False

            # Tier 3: Published to marketplace
            if (product.publication_scope or "none") != "none":
                return True
            # Tier 1: User's own personal draft
            if owns_draft(product, caller_identities(current_user, caller_email)):
                return True
            # Tier 2: Team/project version
            if product.draft_owner_id is None and product.project_id in user_projects:
                return True
            return False
        except Exception as e:
            logger.error(f"Error checking product visibility: {e}", exc_info=True)
            raise

    def get_all_versions(
        self,
        db: Session,
        base_name: str
    ) -> List[DataProductDb]:
        """Get all versions of a product by base name.

        DEPRECATED: kept for back-compat. Prefer ``get_family_versions``
        which uses the canonical ``version_family_id`` grouping key (PRD #442).

        Args:
            db: Database session
            base_name: Base name without version

        Returns:
            List of DataProductDb objects representing all versions
        """
        logger.debug(f"Getting all versions for base_name {base_name}")
        try:
            return db.query(self.model).filter(
                self.model.base_name == base_name
            ).order_by(self.model.created_at.desc()).all()
        except Exception as e:
            logger.error(f"Error getting product versions: {e}", exc_info=True)
            raise

    # ---- Version-family lookups (PRD #442) ----

    def get_family_versions(
        self,
        db: Session,
        *,
        family_id: str,
        user_email: Optional[str] = None,
        is_admin: bool = False,
        user_identities: Optional[Set[str]] = None,
    ) -> List[DataProductDb]:
        """Return every version in a family that's visible to the caller, newest first.

        Visibility rules:
          - Personal drafts (``draft`` status with a draft_owner_id) are
            visible only to their owner, regardless of role.
          - The owner stamp hides no row in any other status: an active or
            deprecated version that still carries another user's
            draft_owner_id is listed for everyone.
          - Admins see everything; other users see all non-personal-draft rows.

        Args:
            db: Database session
            family_id: version_family_id to look up.
            user_email: Caller's email/username (personal-draft owner check).
            is_admin: If True, bypasses the personal-draft filter entirely.
            user_identities: The caller's trimmed, lower-cased username and
                email (``product_read_rule.caller_identities``); when given, a
                draft owned by either is the caller's (instead of matching
                ``user_email`` only).

        Returns:
            List of DataProductDb rows ordered by created_at DESC.
        """
        try:
            query = db.query(self.model).filter(self.model.version_family_id == family_id)
            if not is_admin:
                # Hide other users' personal drafts.
                query = query.filter(not_others_personal_draft(
                    self.model, user_email, db, identities=user_identities,
                ))
            return query.order_by(self.model.created_at.desc()).all()
        except Exception as e:
            logger.error(f"Error fetching family versions for {family_id}: {e}", exc_info=True)
            db.rollback()
            raise

    def list_family_representatives(
        self,
        db: Session,
        *,
        user_email: Optional[str] = None,
        is_admin: bool = False,
        project_id: Optional[str] = None,
        include_history: bool = False,
        skip: int = 0,
        limit: int = 100,
        user_username: Optional[str] = None,
    ) -> List[DataProductDb]:
        """List one row per family (latest visible representative), or all
        rows if include_history is True.

        Representative-pick rules: for each family, choose the most recently
        created row that passes the visibility filter (personal drafts hidden
        from non-owners; project filter applied for non-admins).

        Args:
            db: Database session
            user_email: Caller's email for personal-draft visibility
            is_admin: If True, bypasses visibility filters
            project_id: Optional project scope (non-admins see only project +
                        unassigned rows)
            include_history: If True, returns all visible rows flat
            skip / limit: Pagination
            user_username: Caller's username; with ``user_email``, a draft
                stamped with either (trimmed, case-insensitive) is theirs
        """
        from sqlalchemy import func

        try:
            base_filters = []
            if not is_admin:
                base_filters.append(
                    or_(
                        self.model.draft_owner_id.is_(None),
                        draft_owner_clause(
                            self.model.draft_owner_id,
                            caller_identities(user_email, user_username),
                        ),
                    )
                )
                if project_id:
                    base_filters.append(
                        or_(
                            self.model.project_id == project_id,
                            self.model.project_id.is_(None),
                        )
                    )

            if include_history:
                query = db.query(self.model)
                if base_filters:
                    query = query.filter(*base_filters)
                return (
                    query.order_by(
                        self.model.version_family_id,
                        self.model.created_at.desc(),
                    )
                    .offset(skip)
                    .limit(limit)
                    .all()
                )

            rn = (
                func.row_number()
                .over(
                    partition_by=self.model.version_family_id,
                    order_by=self.model.created_at.desc(),
                )
                .label("_family_rn")
            )
            ranked = db.query(self.model.id.label("_id"), rn)
            if base_filters:
                ranked = ranked.filter(*base_filters)
            ranked_sq = ranked.subquery()
            query = (
                db.query(self.model)
                .join(ranked_sq, self.model.id == ranked_sq.c._id)
                .filter(ranked_sq.c._family_rn == 1)
            )
            return (
                query.order_by(self.model.created_at.desc())
                .offset(skip)
                .limit(limit)
                .all()
            )
        except Exception as e:
            logger.error(f"Error listing family representatives: {e}", exc_info=True)
            db.rollback()
            raise


# ============================================================================
# Subscription Repository
# ============================================================================

class DataProductSubscriptionRepository:
    """Repository for Data Product Subscription CRUD operations."""

    def __init__(self, model):
        self.model = model

    def create(
        self,
        db: Session,
        *,
        product_id: str,
        subscriber_email: str,
        reason: Optional[str] = None,
        on_behalf_of_type: Optional[str] = None,
        on_behalf_of_value: Optional[str] = None,
    ) -> DataProductSubscriptionDb:
        """Create a new subscription.

        : when ``on_behalf_of_type`` is set, the
        subscription was requested on behalf of a different principal (group
        or service principal). Caller is responsible for validating the
        principal exists in the workspace SCIM directory before calling.
        """
        from uuid import uuid4
        logger.debug(f"Creating subscription for {subscriber_email} to product {product_id}")
        try:
            db_obj = self.model(
                id=str(uuid4()),
                product_id=product_id,
                subscriber_email=subscriber_email,
                subscription_reason=reason,
                on_behalf_of_type=on_behalf_of_type,
                on_behalf_of_value=on_behalf_of_value,
            )
            db.add(db_obj)
            db.flush()
            db.refresh(db_obj)
            logger.info(f"Created subscription: {db_obj.id}")
            return db_obj
        except Exception as e:
            logger.error(f"Error creating subscription: {e}", exc_info=True)
            db.rollback()
            raise

    def get(self, db: Session, id: str) -> Optional[DataProductSubscriptionDb]:
        """Get a subscription by ID."""
        return db.query(self.model).filter(self.model.id == id).first()

    def _subscriber_clause(
        self, subscriber_email: Optional[str], subscriber_identities: Optional[Iterable[str]]
    ) -> Any:
        """``subscriber_email`` is the caller: the subscribe route stamps the
        username, the agreement wizard the email, so the column matches either
        identity (``subscriber_email`` plus ``subscriber_identities``), trimmed
        and case-insensitive (#2084)."""
        return identity_clause(
            self.model.subscriber_email,
            caller_identities(subscriber_email, *(subscriber_identities or ())),
        )

    def get_by_product_and_user(
        self,
        db: Session,
        *,
        product_id: str,
        subscriber_email: Optional[str],
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> Optional[DataProductSubscriptionDb]:
        """The caller's subscription to a product (either identity, see ``_subscriber_clause``)."""
        return db.query(self.model).filter(
            self.model.product_id == product_id,
            self._subscriber_clause(subscriber_email, subscriber_identities),
        ).order_by(self.model.subscribed_at, self.model.id).first()

    def subscribed_product_ids(
        self,
        db: Session,
        *,
        product_ids: Iterable[str],
        subscriber_identities: Iterable[str],
    ) -> Set[str]:
        """Which of ``product_ids`` the caller (either identity) is subscribed to."""
        product_ids = list(product_ids)
        if not product_ids:
            return set()
        rows = db.query(self.model.product_id).filter(
            self.model.product_id.in_(product_ids),
            self._subscriber_clause(None, subscriber_identities),
        ).all()
        return {row[0] for row in rows}

    def get_subscribers_for_product(
        self,
        db: Session,
        *,
        product_id: str,
        skip: int = 0,
        limit: Optional[int] = None
    ) -> List[DataProductSubscriptionDb]:
        """Get all subscribers for a product."""
        logger.debug(f"Fetching subscribers for product {product_id}")
        return db.query(self.model).filter(
            self.model.product_id == product_id
        ).offset(skip).limit(limit).all()

    def count_subscribers_for_product(self, db: Session, *, product_id: str) -> int:
        """Count subscribers for a product."""
        return db.query(self.model).filter(
            self.model.product_id == product_id
        ).count()

    def get_subscriptions_for_user(
        self,
        db: Session,
        *,
        subscriber_email: Optional[str],
        skip: int = 0,
        limit: Optional[int] = None,
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> List[DataProductSubscriptionDb]:
        """Get all subscriptions for a user (either identity)."""
        logger.debug(f"Fetching subscriptions for user {subscriber_email}")
        return db.query(self.model).filter(
            self._subscriber_clause(subscriber_email, subscriber_identities)
        ).order_by(self.model.subscribed_at, self.model.id).offset(skip).limit(limit).all()

    def get_product_ids_for_user(
        self,
        db: Session,
        *,
        subscriber_email: Optional[str],
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> List[str]:
        """The product IDs a user (either identity) is subscribed to, each once,
        oldest subscription first."""
        subscriptions = db.query(self.model.product_id).filter(
            self._subscriber_clause(subscriber_email, subscriber_identities)
        ).order_by(self.model.subscribed_at, self.model.id).all()
        return list(dict.fromkeys(s[0] for s in subscriptions))

    def delete(self, db: Session, *, id: str) -> bool:
        """Delete a subscription by ID."""
        logger.debug(f"Deleting subscription {id}")
        try:
            obj = db.query(self.model).filter(self.model.id == id).first()
            if obj:
                db.delete(obj)
                db.flush()
                logger.info(f"Deleted subscription {id}")
                return True
            return False
        except Exception as e:
            logger.error(f"Error deleting subscription {id}: {e}", exc_info=True)
            db.rollback()
            raise

    def delete_by_product_and_user(
        self,
        db: Session,
        *,
        product_id: str,
        subscriber_email: Optional[str],
        subscriber_identities: Optional[Iterable[str]] = None,
    ) -> List[str]:
        """Delete the caller's subscription to a product: every row stamped with
        either identity (a username row and a wizard's email row can both exist).
        Returns the removed rows' stamps (empty when there was none)."""
        logger.debug(f"Deleting subscription for {subscriber_email} from product {product_id}")
        try:
            objs = db.query(self.model).filter(
                self.model.product_id == product_id,
                self._subscriber_clause(subscriber_email, subscriber_identities),
            ).all()
            removed = sorted(obj.subscriber_email for obj in objs)
            for obj in objs:
                db.delete(obj)
            if objs:
                db.flush()
                logger.info(
                    f"Deleted {len(objs)} subscription(s) for {subscriber_email} "
                    f"from product {product_id}"
                )
            return removed
        except Exception as e:
            logger.error(f"Error deleting subscription: {e}", exc_info=True)
            db.rollback()
            raise

    def get_subscriber_emails_for_product(self, db: Session, *, product_id: str) -> List[str]:
        """Get all subscriber emails for a product (for notifications)."""
        subscriptions = db.query(self.model.subscriber_email).filter(
            self.model.product_id == product_id
        ).all()
        return [s[0] for s in subscriptions]


# Create singleton instances of the repositories for use
data_product_repo = DataProductRepository(DataProductDb)
subscription_repo = DataProductSubscriptionRepository(DataProductSubscriptionDb)
