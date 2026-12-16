"""
Contract Cloner for Semantic Versioning
Clones data contracts to create new versions while maintaining lineage.
"""

from uuid import uuid4
from typing import Dict, Optional, List
from datetime import datetime
from copy import deepcopy


def _stored_fields(row, exclude) -> Dict:
    """The column values of an ORM row, without the given columns."""
    from sqlalchemy import inspect as sa_inspect
    return {
        attr.key: getattr(row, attr.key)
        for attr in sa_inspect(type(row)).column_attrs
        if attr.key not in exclude
    }


def _parents_first(properties: List) -> List:
    """Properties ordered so a nested property comes after its parent (the
    parent's row must exist first); otherwise in their stored order."""
    ids = {p.id for p in properties}
    placed: set = set()
    ordered: List = []
    pending = list(properties)
    while pending:
        rest = []
        for prop in pending:
            parent = prop.parent_property_id
            if parent is None or parent not in ids or parent in placed:
                ordered.append(prop)
                placed.add(prop.id)
            else:
                rest.append(prop)
        if len(rest) == len(pending):  # a cycle: keep the remaining order
            ordered.extend(rest)
            break
        pending = rest
    return ordered


class ContractCloner:
    """
    Clones data contracts for versioning.

    Features:
    - Clones contract with new ID and version
    - Maintains parent-child relationship
    - Regenerates IDs for all nested entities
    - Preserves structure and content
    - Sets version metadata (version_family_id, parent_contract_id, change_summary)
    """

    def clone_for_new_version(
        self,
        source_contract_db,
        new_version: str,
        change_summary: Optional[str] = None,
        created_by: Optional[str] = None
    ) -> Dict:
        """
        Clone a contract for a new version.

        Args:
            source_contract_db: Source contract database model
            new_version: New semantic version (e.g., "2.0.0")
            change_summary: Optional summary of changes
            created_by: User creating the new version

        Returns:
            Dict with cloned contract data ready for database insertion
        """
        # Generate new ID for cloned contract
        new_contract_id = str(uuid4())

        # Keep the legacy base_name populated for back-compat (it's not the
        # primary grouping key anymore — version_family_id is — but other
        # readers may still inspect it).
        base_name = self._extract_base_name(source_contract_db.name, source_contract_db.version)

        # The clone inherits the source's family id. Roots (which lacked
        # the column historically) were backfilled in migration j1 to
        # self.id, so source_contract_db.version_family_id is always set.
        family_id = getattr(source_contract_db, 'version_family_id', None) or source_contract_db.id

        # Build cloned contract data. Note: we no longer rewrite `name` to
        # "<base>_v<version>" — the version is its own column, and the
        # human-readable name should stay stable across the family.
        cloned_data = {
            'id': new_contract_id,
            'name': source_contract_db.name,
            'version': new_version,
            'status': 'draft',  # New versions start as draft
            'publication_scope': 'none',

            # Semantic versioning fields
            'parent_contract_id': source_contract_db.id,
            'version_family_id': family_id,
            'base_name': base_name,
            'change_summary': change_summary,

            # Copy metadata
            'kind': source_contract_db.kind,
            'api_version': source_contract_db.api_version,
            'owner_team_id': source_contract_db.owner_team_id,
            'tenant': source_contract_db.tenant,
            'data_product': source_contract_db.data_product,
            # domain assignment is copied separately via entity_domain_associations
            'project_id': source_contract_db.project_id,

            # Copy descriptions
            'description_usage': source_contract_db.description_usage,
            'description_purpose': source_contract_db.description_purpose,
            'description_limitations': source_contract_db.description_limitations,

            # Copy ODCS fields
            'sla_default_element': source_contract_db.sla_default_element,
            'contract_created_ts': source_contract_db.contract_created_ts,

            # Set timestamps
            'created_by': created_by,
            'updated_by': created_by,
        }

        return cloned_data

    def clone_schema_objects(self, source_schemas: List, new_contract_id: str) -> List[Dict]:
        """
        Clone schema objects for new contract version.

        Every stored field of a schema object and of its properties is copied
        (ODCS ids, granularity, keys, examples, logical type options ...),
        with their quality checks and relationships. Only the row ids change.

        Args:
            source_schemas: List of source schema objects
            new_contract_id: ID of the new contract

        Returns:
            List of cloned schema dictionaries
        """
        cloned_schemas = []

        for schema in source_schemas:
            new_schema_id = str(uuid4())

            cloned_schema = _stored_fields(schema, exclude={'id', 'contract_id'})
            cloned_schema.update({'id': new_schema_id, 'contract_id': new_contract_id})

            # Clone properties for this schema (old row id -> new row id, for
            # nested properties and property-level quality checks)
            property_ids: Dict[str, str] = {}
            if hasattr(schema, 'properties') and schema.properties:
                cloned_schema['properties'] = self.clone_schema_properties(
                    schema.properties, new_schema_id, property_ids
                )

            # Clone authoritative definitions for this schema (the relationship
            # is `authoritative_definitions`; nothing was copied under the old name)
            schema_defs = getattr(schema, 'authoritative_definitions', None)
            if schema_defs:
                cloned_schema['authoritative_defs'] = self.clone_authoritative_defs(
                    schema_defs, new_schema_id, 'schema'
                )

            # Schema-level customProperties, in the ODCS list form
            if getattr(schema, 'custom_properties', None):
                from src.utils.property_custom_properties import odcs_custom_properties
                cloned_schema['custom_properties'] = odcs_custom_properties(schema.custom_properties)

            # Quality checks: object-level ones and those of its properties
            checks = []
            for check in getattr(schema, 'quality_checks', None) or []:
                if check.property_id is not None and check.property_id not in property_ids:
                    continue
                cloned_check = _stored_fields(check, exclude={'id', 'object_id', 'property_id'})
                cloned_check['property_id'] = property_ids.get(check.property_id)
                checks.append(cloned_check)
            if checks:
                cloned_schema['quality_checks'] = checks

            # Schema-object-level context (ODCS v3.2.0)
            cloned_schema['context'] = self._clone_context(
                getattr(schema, 'context', None), owner_kind='schema_object', owner_id=new_schema_id
            )

            relationships = [
                _stored_fields(rel, exclude={'id', 'schema_object_id'})
                for rel in getattr(schema, 'relationships', None) or []
            ]
            if relationships:
                cloned_schema['relationships'] = relationships

            cloned_schemas.append(cloned_schema)

        return cloned_schemas

    def clone_schema_properties(
        self, source_properties: List, new_schema_id: str,
        property_ids: Optional[Dict[str, str]] = None,
    ) -> List[Dict]:
        """
        Clone schema properties.

        Args:
            source_properties: List of source properties
            new_schema_id: ID of the new schema
            property_ids: filled with old row id -> new row id

        Returns:
            List of cloned property dictionaries, parents before their
            nested properties
        """
        property_ids = {} if property_ids is None else property_ids
        for prop in source_properties:
            property_ids[prop.id] = str(uuid4())

        cloned_properties = []

        for prop in _parents_first(source_properties):
            new_prop_id = property_ids[prop.id]

            cloned_prop = _stored_fields(prop, exclude={'id', 'object_id', 'parent_property_id'})
            cloned_prop.update({
                'id': new_prop_id,
                'object_id': new_schema_id,
                'parent_property_id': property_ids.get(prop.parent_property_id),
            })

            # Property-level customProperties, in the ODCS list form
            if getattr(prop, 'custom_properties', None):
                from src.utils.property_custom_properties import odcs_custom_properties
                cloned_prop['custom_properties'] = odcs_custom_properties(prop.custom_properties)

            # Clone authoritative definitions for this property
            prop_defs = getattr(prop, 'authoritative_definitions', None)
            if prop_defs:
                cloned_prop['authoritative_defs'] = self.clone_authoritative_defs(
                    prop_defs, new_prop_id, 'property'
                )

            relationships = [
                _stored_fields(rel, exclude={'id', 'property_id'})
                for rel in getattr(prop, 'relationships', None) or []
            ]
            if relationships:
                cloned_prop['relationships'] = relationships

            cloned_properties.append(cloned_prop)

        return cloned_properties

    def clone_tags(self, source_tags: List, new_contract_id: str) -> List[Dict]:
        """Clone contract tags"""
        return [
            {
                'id': str(uuid4()),
                'contract_id': new_contract_id,
                'name': tag.name
            }
            for tag in source_tags
        ]

    def clone_servers(self, source_servers: List, new_contract_id: str) -> List[Dict]:
        """Clone server configurations"""
        cloned_servers = []

        for server in source_servers:
            new_server_id = str(uuid4())

            # Every stored field (ODCS id, roles, custom properties ...)
            cloned_server = _stored_fields(server, exclude={'id', 'contract_id'})
            cloned_server.update({'id': new_server_id, 'contract_id': new_contract_id})

            # Clone server properties
            if hasattr(server, 'properties') and server.properties:
                cloned_server['properties'] = [
                    {
                        'id': str(uuid4()),
                        'server_id': new_server_id,
                        'key': prop.key,
                        'value': prop.value
                    }
                    for prop in server.properties
                ]

            cloned_servers.append(cloned_server)

        return cloned_servers

    @staticmethod
    def _child_rows(rows: List, new_contract_id: str) -> List[Dict]:
        """Every stored field of the contract's child rows, with new row ids."""
        out = []
        for row in rows or []:
            cloned = _stored_fields(row, exclude={'id', 'contract_id'})
            cloned.update({'id': str(uuid4()), 'contract_id': new_contract_id})
            out.append(cloned)
        return out

    def clone_roles(self, source_roles: List, new_contract_id: str) -> List[Dict]:
        """Clone contract roles, with their custom properties (as `properties`)"""
        cloned_roles = self._child_rows(source_roles, new_contract_id)
        for cloned_role, role in zip(cloned_roles, source_roles):
            cloned_role['properties'] = [
                {**_stored_fields(prop, exclude={'id', 'role_id'}),
                 'id': str(uuid4()), 'role_id': cloned_role['id']}
                for prop in getattr(role, 'custom_properties', None) or []
            ]
        return cloned_roles

    def clone_team_members(self, source_team: List, new_contract_id: str) -> List[Dict]:
        """Clone team members"""
        return self._child_rows(source_team, new_contract_id)

    def _clone_context(self, source_context, owner_kind: str, owner_id: str) -> Optional[Dict]:
        """Clone an ODCS v3.2.0 context block (contract- or schema-object-level).

        owner_kind is 'contract' or 'schema_object'; returns a dict with the
        matching owner FK plus nested verified_statements/constraints, or None.
        """
        if not source_context:
            return None
        new_ctx_id = str(uuid4())
        ctx: Dict = {
            'id': new_ctx_id,
            'instructions': getattr(source_context, 'instructions', None),
            'contract_id': owner_id if owner_kind == 'contract' else None,
            'schema_object_id': owner_id if owner_kind == 'schema_object' else None,
        }
        ctx['verified_statements'] = [
            {
                'id': str(uuid4()),
                'context_id': new_ctx_id,
                'stable_id': getattr(vs, 'stable_id', None),
                'question': vs.question,
                'answer': getattr(vs, 'answer', None),
                'position': getattr(vs, 'position', 0),
                'tags_json': getattr(vs, 'tags_json', None),
                'authoritative_definitions_json': getattr(
                    vs, 'authoritative_definitions_json', None),
                'custom_properties_json': getattr(vs, 'custom_properties_json', None),
            }
            for vs in (getattr(source_context, 'verified_statements', None) or [])
        ]
        ctx['constraints'] = [
            {
                'id': str(uuid4()),
                'context_id': new_ctx_id,
                'stable_id': getattr(c, 'stable_id', None),
                'constraint': c.constraint,
                'position': getattr(c, 'position', 0),
                'tags_json': getattr(c, 'tags_json', None),
                'authoritative_definitions_json': getattr(
                    c, 'authoritative_definitions_json', None),
                'custom_properties_json': getattr(c, 'custom_properties_json', None),
            }
            for c in (getattr(source_context, 'constraints', None) or [])
        ]
        return ctx

    def clone_contract_context(self, source_context, new_contract_id: str) -> Optional[Dict]:
        """Clone the contract-level context block for a new contract version."""
        return self._clone_context(source_context, owner_kind='contract', owner_id=new_contract_id)

    def clone_team_metadata(self, source_metadata, new_contract_id: str) -> Optional[Dict]:
        """Clone the ODCS team object (name, description, tags ...)"""
        if not source_metadata:
            return None
        return self._child_rows([source_metadata], new_contract_id)[0]

    def clone_support_channels(self, source_support: List, new_contract_id: str) -> List[Dict]:
        """Clone support channels"""
        return self._child_rows(source_support, new_contract_id)

    def clone_pricing(self, source_pricing, new_contract_id: str) -> Optional[Dict]:
        """Clone pricing information"""
        if not source_pricing:
            return None
        return self._child_rows([source_pricing], new_contract_id)[0]

    def clone_custom_properties(self, source_props: List, new_contract_id: str) -> List[Dict]:
        """Clone custom properties"""
        return self._child_rows(source_props, new_contract_id)

    def clone_authoritative_defs(
        self,
        source_defs: List,
        parent_id: str,
        level: str  # 'contract', 'schema', or 'property'
    ) -> List[Dict]:
        """Clone authoritative definitions"""
        cloned_defs = []

        for auth_def in source_defs:
            cloned_def = {
                'id': str(uuid4()),
                'url': auth_def.url,
                'type': auth_def.type,
                'stable_id': getattr(auth_def, 'stable_id', None),
            }

            # Set appropriate parent ID based on level
            if level == 'contract':
                cloned_def['contract_id'] = parent_id
            elif level == 'schema':
                cloned_def['schema_object_id'] = parent_id
            elif level == 'property':
                cloned_def['property_id'] = parent_id

            cloned_defs.append(cloned_def)

        return cloned_defs

    def clone_sla_properties(self, source_sla_props: List, new_contract_id: str) -> List[Dict]:
        """Clone SLA properties"""
        return self._child_rows(source_sla_props, new_contract_id)

    def _extract_base_name(self, name: str, version: str) -> str:
        """
        Extract base name from contract name (remove version suffix).

        Examples:
            "customer_data_v1.0.0", "1.0.0" → "customer_data"
            "sales_report_v2.1.0", "2.1.0" → "sales_report"
            "product_catalog", "1.0.0" → "product_catalog"
        """
        # Try to remove version suffix patterns
        version_patterns = [
            f"_v{version}",
            f"_{version}",
            f"-v{version}",
            f"-{version}",
        ]

        base = name
        for pattern in version_patterns:
            if base.endswith(pattern):
                base = base[:-len(pattern)]
                break

        return base
