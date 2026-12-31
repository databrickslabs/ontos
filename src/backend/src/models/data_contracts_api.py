from datetime import date, datetime
from typing import Optional, List, Dict, Any, Union, TYPE_CHECKING

from pydantic import BaseModel, Field, field_validator, model_validator

from .tags import AssignedTag, AssignedTagCreate
from src.common.payload_spellings import CamelCaseSpellingWins
from src.common.odcs_api_version import normalize_odcs_api_version, normalized_api_version

if TYPE_CHECKING:
    pass  # Used to avoid circular imports if needed


# ODCS v3.1.0 relationship model (schema-level and property-level)
class SchemaRelationship(BaseModel):
    """ODCS v3.1.0 relationship (foreign key) at schema or property level."""
    id: Optional[str] = None  # internal DB id (populated on read)
    stableId: Optional[str] = None  # ODCS id (v3.2.0)
    type: str = "foreignKey"
    # from is a reserved word in Python; use Field alias
    from_value: Optional[Union[str, List[str]]] = Field(None, alias='from')
    to: Union[str, List[str]] = ""
    customProperties: Optional[List[Dict[str, Any]]] = None

    class Config:
        populate_by_name = True


# ODCS-compliant schema models
class ColumnProperty(BaseModel):
    name: str
    logicalType: str = Field(alias='logical_type')
    stableId: Optional[str] = None  # ODCS v3.1.0 StableId
    required: Optional[bool] = False
    unique: Optional[bool] = False
    primaryKey: Optional[bool] = Field(False, alias='primary_key')
    primaryKeyPosition: Optional[int] = Field(-1, alias='primary_key_position')
    partitioned: Optional[bool] = False
    partitionKeyPosition: Optional[int] = Field(-1, alias='partition_key_position')
    description: Optional[str] = None
    physicalType: Optional[str] = Field(None, alias='physical_type')
    classification: Optional[str] = None
    logicalTypeOptions: Optional[Dict[str, Any]] = Field(None, alias='logical_type_options')

    # String constraints
    minLength: Optional[int] = None
    maxLength: Optional[int] = None
    pattern: Optional[str] = None

    # Number/Integer constraints
    # (on a date / timestamp / time column ODCS bounds are date-time text)
    minimum: Optional[Union[int, float, str]] = None
    maximum: Optional[Union[int, float, str]] = None
    multipleOf: Optional[Union[int, float]] = None
    precision: Optional[int] = None

    # Date constraints
    format: Optional[str] = None
    # a zone name on a date; ODCS v3.1 types it as a boolean on timestamp / time
    timezone: Optional[Union[bool, str]] = None
    customFormat: Optional[str] = None

    # Array constraints
    itemType: Optional[str] = None
    minItems: Optional[int] = None
    maxItems: Optional[int] = None

    # Other ODCS logicalTypeOptions (the editors don't show them; utils/odcs_type_options)
    exclusiveMinimum: Optional[Union[bool, int, float, str]] = None
    exclusiveMaximum: Optional[Union[bool, int, float, str]] = None
    uniqueItems: Optional[bool] = None
    minProperties: Optional[int] = None
    maxProperties: Optional[int] = None
    requiredProperties: Optional[List[str]] = None  # an object's logicalTypeOptions.required
    defaultTimezone: Optional[str] = None

    # Semantic concepts for business glossary integration
    semanticConcepts: Optional[List[Dict[str, Any]]] = Field(
        default_factory=list,
        description="Accepted for the editors but not stored; concepts are "
        "stored and exported as authoritativeDefinitions of type semanticAssignment."
    )
    authoritativeDefinitions: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    # ODCS customProperties of the column: the ODCS list form on input, or the
    # {name: value} form the schema property editor sends; returned as a dict
    customProperties: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None

    # ODCS additional property fields
    businessName: Optional[str] = None
    encryptedName: Optional[str] = None
    semanticType: Optional[str] = None  # ODCS v3.2.0: column|measure|dimension
    criticalDataElement: Optional[bool] = None
    transformLogic: Optional[str] = None
    # ODCS v3.1.0 defines transformSourceObjects as an array of strings; accept a
    # plain string for backward compatibility with earlier Ontos uploads.
    transformSourceObjects: Optional[Union[List[str], str]] = None
    transformDescription: Optional[str] = None

    # ODCS v3.1.0 relationships (property-level FKs)
    relationships: Optional[List[SchemaRelationship]] = None

    # ODCS quality checks nested under the column. Declared explicitly (rather
    # than relying on extra="allow") so the rules survive model_dump and are
    # persisted by the manager — column-level rules were previously dropped on
    # save because nothing read this field.
    quality: Optional[List['QualityRule']] = Field(default_factory=list)

    class Config:
        # Accept both JSON keys: "logicalType" (field name) and "logical_type" (alias)
        populate_by_name = True
        extra = "allow"  # Allow extra fields from wizard that we don't explicitly define


class SchemaObject(BaseModel):
    name: str
    stableId: Optional[str] = None  # ODCS v3.1.0 StableId
    physicalName: Optional[str] = None
    properties: List[ColumnProperty] = Field(default_factory=list)
    propertyCount: Optional[int] = Field(0, description="Total number of properties (columns) in this schema object")

    # ODCS additional schema object fields
    businessName: Optional[str] = None
    physicalType: Optional[str] = None  # table, view, etc.
    description: Optional[str] = None
    dataGranularityDescription: Optional[str] = None
    tags: Optional[List[AssignedTagCreate]] = Field(default_factory=list)
    authoritativeDefinitions: Optional[List['AuthoritativeDefinition']] = Field(default_factory=list)
    customProperties: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    quality: Optional[List['QualityRule']] = Field(default_factory=list)  # ODCS quality rules are schema-nested

    # ODCS v3.1.0 relationships (schema-level FKs)
    relationships: Optional[List[SchemaRelationship]] = None

    # ODCS v3.2.0 context block (RFC-0038); string shorthand or full object
    context: Optional[Union[str, 'ContextBlock']] = None

    class Config:
        populate_by_name = True
        by_alias = False  # Use field names (physicalName) not aliases (physical_name) for serialization
        extra = "allow"  # Allow extra fields from wizard


class ContractDescription(BaseModel):
    usage: Optional[str] = None
    purpose: Optional[str] = None
    limitations: Optional[str] = None


class ContextVerifiedStatement(BaseModel):
    """ODCS v3.2.0 context verifiedStatement (RFC-0038)."""
    id: Optional[str] = None
    question: str
    answer: Optional[str] = None
    tags: Optional[List[str]] = None
    authoritativeDefinitions: Optional[List[Dict[str, Any]]] = None
    customProperties: Optional[List[Dict[str, Any]]] = None

    class Config:
        extra = "allow"


class ContextConstraint(BaseModel):
    """ODCS v3.2.0 context constraint (RFC-0038)."""
    id: Optional[str] = None
    constraint: str
    tags: Optional[List[str]] = None
    authoritativeDefinitions: Optional[List[Dict[str, Any]]] = None
    customProperties: Optional[List[Dict[str, Any]]] = None

    class Config:
        extra = "allow"


class ContextBlock(BaseModel):
    """ODCS v3.2.0 context block (RFC-0038): AI/semantic guidance."""
    instructions: Optional[str] = None
    verifiedStatements: Optional[List[ContextVerifiedStatement]] = None
    constraints: Optional[List[ContextConstraint]] = None

    class Config:
        extra = "allow"


def context_orm_to_odcs(ctx) -> Optional[Dict[str, Any]]:
    """Serialize a DataContractContextDb ORM row to an ODCS context dict.

    Passthrough for a dict/string/None (so it is safe as a Pydantic before-
    validator that may receive already-serialized values).
    """
    if ctx is None or isinstance(ctx, (dict, str)):
        return ctx
    import json as _json

    def _load(value):
        if not value:
            return None
        try:
            return _json.loads(value)
        except (ValueError, TypeError):
            return None

    out: Dict[str, Any] = {}
    if getattr(ctx, 'instructions', None):
        out['instructions'] = ctx.instructions
    verified = []
    for s in (getattr(ctx, 'verified_statements', None) or []):
        item: Dict[str, Any] = {'question': s.question}
        if getattr(s, 'stable_id', None):
            item['id'] = s.stable_id
        if s.answer is not None:
            item['answer'] = s.answer
        for key, raw in (
                ('tags', s.tags_json),
                ('authoritativeDefinitions', s.authoritative_definitions_json),
                ('customProperties', s.custom_properties_json)):
            loaded = _load(raw)
            if loaded:
                item[key] = loaded
        verified.append(item)
    if verified:
        out['verifiedStatements'] = verified
    constraints = []
    for c in (getattr(ctx, 'constraints', None) or []):
        item = {'constraint': c.constraint}
        if getattr(c, 'stable_id', None):
            item['id'] = c.stable_id
        for key, raw in (
                ('tags', c.tags_json),
                ('authoritativeDefinitions', c.authoritative_definitions_json),
                ('customProperties', c.custom_properties_json)):
            loaded = _load(raw)
            if loaded:
                item[key] = loaded
        constraints.append(item)
    if constraints:
        out['constraints'] = constraints
    return out or None


class QualityRule(BaseModel):
    # Core fields
    id: Optional[str] = None  # ODCS StableId of the check
    name: Optional[str] = None
    description: Optional[str] = None
    level: Optional[str] = None  # 'object' or 'property'
    enabled: bool = Field(
        default=True,
        description="Not stored or used. All quality rules are treated as enabled."
    )

    # ODCS quality framework fields
    dimension: Optional[str] = None  # accuracy, completeness, conformity, consistency, coverage, timeliness, uniqueness
    business_impact: Optional[str] = None  # operational, regulatory
    severity: Optional[str] = None  # info, warning, error

    # Type and engine configuration
    type: str = "library"  # text, library, sql, custom
    method: Optional[str] = None
    schedule: Optional[str] = None
    scheduler: Optional[str] = None
    unit: Optional[str] = None
    # Text from the quality rule form, or the ODCS list (stored as JSON); read back as stored
    tags: Optional[Union[str, List[str]]] = None

    # Type-specific fields
    # library: the ODCS v3.1.0+ metric (nullValues, missingValues, invalidValues,
    # duplicateValues, rowCount) and its arguments (e.g. {"validValues": [...]})
    metric: Optional[str] = None
    # An object; anything else is refused on save with `quality_rule_arguments_invalid`
    arguments: Optional[Any] = None
    rule: Optional[str] = None  # library: legacy free-text name (ODCS v3.0.x `rule`)
    query: Optional[str] = None  # for sql type
    engine: Optional[str] = None  # for custom type
    # for custom type: a string or, as ODCS allows, an object (stored as JSON)
    implementation: Optional[Union[str, Dict[str, Any], List[Any]]] = None

    # Comparators for all types
    must_be: Optional[str] = None
    must_not_be: Optional[str] = None
    must_be_gt: Optional[str] = None
    must_be_ge: Optional[str] = None
    must_be_lt: Optional[str] = None
    must_be_le: Optional[str] = None
    must_be_between_min: Optional[str] = None
    must_be_between_max: Optional[str] = None
    must_not_between_min: Optional[str] = None
    must_not_between_max: Optional[str] = None

    # Legacy support
    threshold: Optional[float] = None

    # Who produced the rule: contract (default), ontology, suggestion, profiling.
    # Set at creation; send back what was read to keep it.
    origin: Optional[str] = None

    # Read-only (ignored on save)
    check_id: Optional[str] = Field(
        None, description="Stored row id; a list read from the API and saved back keeps it")
    fingerprint: Optional[str] = Field(
        None, description="SHA-256 of the target (object, column) and the normalized rule; "
                          "the same rule from two sources has the same fingerprint")
    rule_status: Optional[str] = Field(
        None, description="library rules: metric | alias (legacy name with a metric) | "
                          "legacy (known name, no single metric) | unknown")
    schema_object: Optional[str] = None
    property: Optional[str] = None


class TeamMember(BaseModel):
    """ODCS Team Member"""
    # Core ODCS fields
    username: str  # Required by ODCS - maps to email/identifier
    role: str  # 'steward', 'consumer', 'expert', 'admin', etc.
    name: Optional[str] = None
    description: Optional[str] = None
    dateIn: Optional[str] = None  # ISO date format
    dateOut: Optional[str] = None  # ISO date format
    replacedByUsername: Optional[str] = None
    
    # Legacy/convenience field (will be aliased to username for backward compatibility)
    email: Optional[str] = None
    
    class Config:
        populate_by_name = True
        
    def __init__(self, **data):
        # If email is provided but not username, copy email to username
        if 'email' in data and 'username' not in data:
            data['username'] = data['email']
        # If username is provided but not email, copy username to email (for backward compatibility)
        elif 'username' in data and 'email' not in data:
            data['email'] = data['username']
        super().__init__(**data)


class AccessControl(BaseModel):
    read_groups: List[str] = Field(default_factory=list, alias='readGroups')
    write_groups: List[str] = Field(default_factory=list, alias='writeGroups') 
    admin_groups: List[str] = Field(default_factory=list, alias='adminGroups')
    classification: Optional[str] = 'internal'
    contains_pii: bool = Field(False, alias='containsPii')
    requires_encryption: bool = Field(False, alias='requiresEncryption')


class SupportChannel(BaseModel):
    """ODCS Support Channel"""
    channel: str
    url: str
    description: Optional[str] = None
    tool: Optional[str] = None  # slack, email, etc.
    scope: Optional[str] = None
    invitationUrl: Optional[str] = None

    class Config:
        populate_by_name = True


class SupportChannels(BaseModel):
    """Legacy support structure - kept for backward compatibility"""
    email: Optional[str] = None
    slack: Optional[str] = None
    documentation: Optional[str] = None


class PricingInfo(BaseModel):
    """ODCS Pricing Information"""
    priceAmount: Optional[Union[int, float]] = None
    priceCurrency: Optional[str] = None  # USD, EUR, etc.
    priceUnit: Optional[str] = None  # megabyte, record, etc.

    class Config:
        populate_by_name = True


class ContractRole(BaseModel):
    """ODCS Role Definition"""
    role: str
    description: Optional[str] = None
    access: Optional[str] = None  # read, write, etc.
    firstLevelApprovers: Optional[str] = None
    secondLevelApprovers: Optional[str] = None
    customProperties: Optional[Dict[str, Any]] = Field(default_factory=dict)

    class Config:
        populate_by_name = True


class AuthoritativeDefinition(BaseModel):
    url: str
    type: str  # businessDefinition, transformationImplementation, videoTutorial, tutorial, implementation


class SLAProperty(BaseModel):
    """ODCS SLA Property"""
    id: Optional[str] = None  # ODCS v3.1.0 StableId
    property: str
    value: Any  # any JSON value (ODCS AnyNonCollectionType; kept with its type)
    valueExt: Optional[Any] = None
    unit: Optional[str] = None
    element: Optional[str] = None
    driver: Optional[str] = None  # regulatory, analytics, operational

    class Config:
        populate_by_name = True


class SLARequirements(BaseModel):
    """Legacy SLA structure - kept for backward compatibility"""
    uptime_target: Optional[float] = Field(None, alias='uptimeTarget')  # percentage
    max_downtime_minutes: Optional[int] = Field(None, alias='maxDowntimeMinutes')
    query_response_time_ms: Optional[int] = Field(None, alias='queryResponseTimeMs')
    data_freshness_minutes: Optional[int] = Field(None, alias='dataFreshnessMinutes')


# ODCS Server Types
ODCS_SERVER_TYPES = [
    "api", "athena", "azure", "bigquery", "clickhouse", "databricks", "denodo", "dremio",
    "duckdb", "glue", "cloudsql", "db2", "informix", "kafka", "kinesis", "local",
    "mysql", "oracle", "postgresql", "postgres", "presto", "pubsub",
    "redshift", "s3", "sftp", "snowflake", "sqlserver", "synapse", "trino", "vertica", "custom"
]

class ServerConfig(BaseModel):
    # ODCS StableId of the server (stored as `stable_id`, not the row's primary key)
    id: Optional[str] = None
    server: Optional[str] = None  # identifier
    type: str  # ODCS server type
    description: Optional[str] = None
    environment: Optional[str] = None  # prod, dev, staging, test

    # Common server properties (stored as key-value pairs)
    host: Optional[str] = None
    # ODCS v3.2.0 (RFC-0050): port may be an integer or a runtime variable
    # reference string such as "${DB_PORT}".
    port: Optional[Union[int, str]] = None
    database: Optional[str] = None
    database_schema: Optional[str] = Field(None, alias="schema")
    catalog: Optional[str] = None
    project: Optional[str] = None
    account: Optional[str] = None
    region: Optional[str] = None
    location: Optional[str] = None

    # Additional properties for specific server types
    properties: Dict[str, Any] = Field(default_factory=dict)
    # ODCS roles and customProperties of the server (lists, as in ODCS)
    roles: Optional[List[Dict[str, Any]]] = None
    customProperties: Optional[List[Dict[str, Any]]] = None

    @model_validator(mode='before')
    @classmethod
    def _stable_id_from_orm(cls, data):
        """Read an ORM server row's ODCS id from ``stable_id``, not its primary key ``id``."""
        if data is None or isinstance(data, dict) or not hasattr(data, 'stable_id'):
            return data
        values = {name: getattr(data, name, None) for name in cls.model_fields if name != 'id'}
        values['id'] = getattr(data, 'stable_id', None)
        from src.utils.contract_servers import NAMED_FIELDS, json_list
        # The key/value rows: the fields ServerConfig names are its own fields (as
        # the contract API returns them), the others the `properties` map
        rows = {getattr(r, 'key', None): getattr(r, 'value', None)
                for r in getattr(data, 'properties', None) or []}
        port = str(rows.get('port') or '').strip()
        if port and not port.isdigit():
            named = tuple(k for k in NAMED_FIELDS if k != 'port')  # `${PORT}`: kept as text
        else:
            named = NAMED_FIELDS
        values['properties'] = {k: v for k, v in rows.items()
                                if k is not None and k not in named}
        for key in named:
            if rows.get(key) is not None:
                values['database_schema' if key == 'schema' else key] = (
                    int(port) if key == 'port' else rows[key])
        values['roles'] = json_list(getattr(data, 'roles_json', None))
        values['customProperties'] = json_list(getattr(data, 'custom_properties_json', None))
        return values

    @field_validator('properties', mode='before')
    @classmethod
    def _coerce_properties_from_orm(cls, value):
        """Allow ORM-row collections to be validated alongside plain dicts.

        ``DataContractServerDb.properties`` is a SQLAlchemy relationship
        returning a list of ``DataContractServerPropertyDb`` rows (each with
        ``key``/``value``), whereas ``ServerConfig.properties`` is a
        ``Dict[str, Any]``. Without this coercion, calls like
        ``DataContractRead.model_validate(orm_row, from_attributes=True)``
        (used by the clone endpoint, history endpoint, personal-drafts list,
        etc.) fail with ``Input should be a valid dictionary``. See #455.

        Accepts:
          * dict / mapping -> passed through
          * iterable of objects with ``.key``/``.value`` attributes
          * iterable of ``{"key": ..., "value": ...}`` mappings
          * ``None`` -> empty dict
        """
        if value is None:
            return {}
        if isinstance(value, dict):
            return value
        # Treat anything else as an iterable of property rows / dicts.
        try:
            iterator = iter(value)
        except TypeError:
            return value  # let Pydantic raise the usual error
        result: Dict[str, Any] = {}
        for item in iterator:
            if isinstance(item, dict):
                key = item.get('key')
                val = item.get('value')
            else:
                key = getattr(item, 'key', None)
                val = getattr(item, 'value', None)
            if key is None:
                continue
            result[key] = val
        return result

    class Config:
        populate_by_name = True
        from_attributes = True


# Full ODCS Contract Structure
class ODCSContract(BaseModel):
    """ODCS-compliant contract structure (supports up to v3.2.0)"""
    kind: str = 'DataContract'  # Required by ODCS
    apiVersion: str = Field('v3.2.0', alias='api_version')  # Required by ODCS
    id: str  # Required by ODCS
    version: str  # Required by ODCS
    status: str  # Required by ODCS

    # Metadata section
    name: str  # Required for app usability
    tenant: Optional[str] = None
    domain: Optional[str] = None
    dataProduct: Optional[str] = Field(None, alias='data_product')
    owner_team_id: Optional[str] = None  # No alias - always serializes as owner_team_id
    description: Optional[ContractDescription] = None

    # ODCS top-level fields
    tags: Optional[List[AssignedTag]] = Field(default_factory=list)
    contractCreatedTs: Optional[str] = None  # ISO datetime string
    # ODCS v3.2.0 context block (RFC-0038); string shorthand or full object
    context: Optional[Union[str, 'ContextBlock']] = None

    # Schema section
    contract_schema: List[SchemaObject] = Field(default_factory=list, alias="schema")

    # SLA section (ODCS structure)
    slaDefaultElement: Optional[str] = None
    slaProperties: Optional[List[SLAProperty]] = Field(default_factory=list)
    sla: Optional[SLARequirements] = None  # Legacy structure

    # Pricing section
    price: Optional[PricingInfo] = None

    # Team and Roles section
    team: List[TeamMember] = Field(default_factory=list)
    roles: Optional[List[ContractRole]] = Field(default_factory=list)  # ODCS roles
    access_control: Optional[AccessControl] = Field(None, alias='accessControl')  # Legacy

    # Support section (ODCS structure)
    support: Union[List[SupportChannel], SupportChannels, None] = None

    # Infrastructure section
    servers: List[ServerConfig] = Field(default_factory=list)

    # Authoritative definitions
    authoritativeDefinitions: Optional[List[AuthoritativeDefinition]] = Field(default_factory=list)

    # Custom properties
    customProperties: Optional[Dict[str, Any]] = Field(default_factory=dict)

    class Config:
        populate_by_name = True


class DataContractBase(CamelCaseSpellingWins):
    """Create body. A field sent as camelCase and snake_case reads camelCase (as on update)."""

    name: str  # Required for app usability
    version: str = Field('1.0.0')
    status: str = Field('draft')
    # Lifecycle Stage Group (#1213); None = the default data contract group
    lifecycle_stage_group_id: Optional[str] = None
    owner_team_id: Optional[str] = None  # No alias - always serializes as owner_team_id
    project_id: Optional[str] = None  # Project association
    kind: str = Field('DataContract')  # Required by ODCS
    # Required by ODCS. Read as ``apiVersion`` (the documented spelling) or ``api_version``
    # (the camelCase one wins when both are sent); refused outside the ODCS versions,
    # null included (coded 422 odcs_api_version_unsupported)
    apiVersion: str = Field('v3.2.0', alias='api_version')  # odcs_versions.DEFAULT_ODCS_VERSION
    domainId: Optional[str] = Field(None, alias='domain_id')  # Legacy single-domain (primary)
    # Multi-domain assignment (primary included). The create dialogs send the fields by
    # name: every aliased field is read by its name as well as its alias
    # (``populate_by_name``); when both spellings are sent, the camelCase one wins, as on
    # update (``CamelCaseSpellingWins``)
    domainIds: Optional[List[str]] = Field(None, alias='domain_ids')
    primaryDomainId: Optional[str] = Field(None, alias='primary_domain_id')
    tenant: Optional[str] = None
    dataProduct: Optional[str] = Field(None, alias='data_product')
    descriptionUsage: Optional[str] = Field(None, alias='description_usage')
    descriptionPurpose: Optional[str] = Field(None, alias='description_purpose')
    descriptionLimitations: Optional[str] = Field(None, alias='description_limitations')
    # ODCS v3.2.0 contract-level context block (RFC-0038), as the wizard sends it
    context: Optional[Union[str, ContextBlock]] = None

    _api_version = field_validator('apiVersion', mode='before')(normalize_odcs_api_version)

    class Config:
        # The create dialogs and the wizard send the field names (dataProduct, tenant,
        # domainIds, ...), the documented camelCase input
        populate_by_name = True


class DataContractCreate(DataContractBase):
    # Additional ODCS fields for wizard
    domain: Optional[str] = None
    domainId: Optional[str] = None  # Domain ID for direct domain assignment
    tenant: Optional[str] = None
    dataProduct: Optional[str] = Field(None, alias='data_product')
    description: Optional[ContractDescription] = None
    contract_schema: Optional[List[SchemaObject]] = Field(None, alias="schema")

    # ODCS top-level fields
    tags: Optional[List[AssignedTagCreate]] = Field(default_factory=list)
    contractCreatedTs: Optional[str] = None

    # SLA section (ODCS structure)
    slaDefaultElement: Optional[str] = None
    slaProperties: Optional[List[SLAProperty]] = Field(default_factory=list)
    sla: Optional[SLARequirements] = None  # Legacy structure

    # Pricing section
    price: Optional[PricingInfo] = None

    # Team and Roles section
    team: Optional[List[TeamMember]] = Field(None)
    roles: Optional[List[ContractRole]] = Field(default_factory=list)
    access_control: Optional[AccessControl] = Field(None, alias='accessControl')  # Legacy

    # Support section (ODCS structure)
    support: Union[List[SupportChannel], SupportChannels, None] = None

    # Infrastructure section
    servers: List[ServerConfig] = Field(default_factory=list)

    # Authoritative definitions
    authoritativeDefinitions: Optional[List[AuthoritativeDefinition]] = Field(default_factory=list)

    # Custom properties
    customProperties: Optional[Dict[str, Any]] = Field(default_factory=dict)

    # Legacy fields (kept for backward compatibility)
    quality_rules: Optional[List[QualityRule]] = Field(None, alias='qualityRules')
    
    def to_odcs_contract(self) -> ODCSContract:
        """Convert to full ODCS contract structure"""
        return ODCSContract(
            name=self.name,
            version=self.version,
            status=self.status,
            owner_team_id=self.owner_team_id,
            domain=self.domain,
            tenant=self.tenant,
            dataProduct=self.dataProduct,
            description=self.description,
            contract_schema=self.contract_schema or [],
        )


_KEEP_IF_NULL = "Omitted or null: the stored value is kept."
_DOMAINS_NOTE = (
    " A non-null domainIds or domainId replaces the whole assignment; domainIds []"
    " clears it. primaryDomainId alone makes one of the stored domains primary."
    " Precedence: domainIds (and primaryDomainId) win over the legacy domainId, which"
    " is then ignored. An empty string is refused (400, invalid_domain_identifier), and so"
    " is a primaryDomainId that is not one of the domainIds (400,"
    " primary_domain_not_in_domains)."
)


class DataContractUpdate(CamelCaseSpellingWins):
    """Contract update. ``apiVersion`` and the domain fields omitted or sent as null
    keep the stored value.

    Domains: when ``domainIds`` or ``domainId`` is sent with a non-null value, the
    domain assignment is replaced as a whole (with ``primaryDomainId`` as its primary),
    so ``domainIds: []`` clears it; ``primaryDomainId`` alone makes one of the stored
    domains primary (another domain is refused); all of them null or omitted keep it.
    Precedence: ``domainIds`` / ``primaryDomainId`` win over the legacy ``domainId``
    (``domainIds: []`` with a ``domainId`` clears the domains). A blank identifier
    (``""``) is refused with a 400 and the code ``invalid_domain_identifier``, never
    read as "not sent"; so is a ``primaryDomainId`` that is not one of the ``domainIds``
    (``primary_domain_not_in_domains``), as when it is sent alone. The legacy ``domain``
    (a name, not an id) is checked the same way where a caller can send it.

    A field sent under both spellings (``domainIds`` and ``domain_ids``) reads the camelCase
    one, as on create.
    """
    name: Optional[str] = None
    version: Optional[str] = None
    status: Optional[str] = None
    owner_team_id: Optional[str] = None  # No alias - always serializes as owner_team_id
    project_id: Optional[str] = None  # Project association
    kind: Optional[str] = None
    apiVersion: Optional[str] = Field(None, alias='api_version', description=_KEEP_IF_NULL)
    # Legacy single-domain (primary)
    domainId: Optional[str] = Field(
        None, alias='domain_id', description=_KEEP_IF_NULL + _DOMAINS_NOTE,
    )
    # Multi-domain replace-all
    domainIds: Optional[List[str]] = Field(
        None, alias='domain_ids', description=_KEEP_IF_NULL + _DOMAINS_NOTE,
    )
    primaryDomainId: Optional[str] = Field(
        None, alias='primary_domain_id', description=_KEEP_IF_NULL + _DOMAINS_NOTE,
    )
    tenant: Optional[str] = None
    dataProduct: Optional[str] = Field(None, alias='data_product')
    description: Optional[ContractDescription] = None  # Nested description object (flattened in manager)
    descriptionUsage: Optional[str] = Field(None, alias='description_usage')
    descriptionPurpose: Optional[str] = Field(None, alias='description_purpose')
    descriptionLimitations: Optional[str] = Field(None, alias='description_limitations')
    tags: Optional[List[AssignedTagCreate]] = Field(None)  # Tags to assign to the contract
    # Add schema and semantic links support for updates from wizard
    contract_schema: Optional[List[SchemaObject]] = Field(None, alias="schema")
    authoritativeDefinitions: Optional[List[AuthoritativeDefinition]] = Field(None)
    qualityRules: Optional[List[QualityRule]] = Field(None)
    serverConfigs: Optional[List[ServerConfig]] = Field(None)
    servers: Optional[List[ServerConfig]] = None  # replace-all, as sent by the contract page
    sla: Optional[SLARequirements] = None
    slaDefaultElement: Optional[str] = None
    slaProperties: Optional[List[SLAProperty]] = None  # replace-all
    team: Optional[List[TeamMember]] = None  # ODCS team members
    customProperties: Optional[Dict[str, Any]] = None  # Custom properties for team assignment metadata
    # ODCS v3.2.0 contract-level context block (RFC-0038): replaces the stored one
    # when sent; omitted or null keeps it
    context: Optional[Union[str, ContextBlock]] = None

    # Semantic versioning fields
    parent_contract_id: Optional[str] = Field(None, alias='parentContractId')
    # Canonical family grouping key. Defaults to self.id on initial create;
    # carried forward unchanged on every clone. Optional here so the
    # initial-create path can omit it (repo will default it).
    version_family_id: Optional[str] = Field(None, alias='versionFamilyId')
    base_name: Optional[str] = Field(None, alias='baseName')
    change_summary: Optional[str] = Field(None, alias='changeSummary')

    class Config:
        populate_by_name = True

    # Spelling only: the manager refuses a change to a value outside ODCS
    _api_version = field_validator('apiVersion', mode='before')(normalized_api_version)


class DataContractRead(BaseModel):
    id: str  # Required by ODCS
    name: str  # Required for app usability
    version: str  # Required by ODCS
    status: str  # Required by ODCS
    # Lifecycle Stage Group (#1213); ``status`` is a stage key of it
    lifecycle_stage_group_id: Optional[str] = None
    # Stage Category of ``status`` (draft, review, active, deprecated, retired)
    status_category: Optional[str] = None
    owner_team_id: Optional[str] = None  # No alias - always serializes as owner_team_id
    owner_team_name: Optional[str] = None  # Resolved at query time
    project_id: Optional[str] = None  # Project association
    project_name: Optional[str] = None  # Resolved at query time
    kind: str = Field('DataContract')  # Required by ODCS
    # Ensure JSON uses camelCase key 'apiVersion' so frontend reads it
    apiVersion: str = Field('v3.2.0', alias='apiVersion')  # Required by ODCS
    tenant: Optional[str] = None
    domain: Optional[str] = None  # Primary domain name
    domainId: Optional[str] = None  # Primary domain ID
    domainIds: List[str] = Field(default_factory=list)  # All assigned domain IDs (primary first)
    primaryDomainId: Optional[str] = None
    dataProduct: Optional[str] = Field(None, alias='data_product')
    dataProductName: Optional[str] = None  # Resolved product name at query time (#854)
    dataProductId: Optional[str] = None  # Resolved product id at query time, for linking (#854)
    description: Optional[ContractDescription] = None

    # Certification fields, as on DataProduct: a certify writes them on the row
    certification_level: Optional[int] = Field(None, description="Ordinal of assigned certification level")
    inherited_certification_level: Optional[int] = Field(None, description="Inherited certification level via relationships")
    certified_at: Optional[datetime] = Field(None, description="When certification was granted")
    certified_by: Optional[str] = Field(None, description="Who granted certification")
    certification_notes: Optional[str] = Field(None, description="Certification notes")

    # ODCS top-level fields
    tags: Optional[List[AssignedTag]] = Field(default_factory=list)  # Read model returns AssignedTag, not AssignedTagCreate
    contractCreatedTs: Optional[str] = None
    # ODCS v3.2.0 context block (RFC-0038); serialized from the ORM context row.
    context: Optional[Dict[str, Any]] = None

    @field_validator('context', mode='before')
    @classmethod
    def _coerce_context(cls, v):
        return context_orm_to_odcs(v)

    # Schema section
    contract_schema: List[SchemaObject] = Field(default_factory=list, alias="schema")

    # SLA section (ODCS structure)
    slaDefaultElement: Optional[str] = None
    slaProperties: Optional[List[SLAProperty]] = Field(default_factory=list)
    sla: Optional[SLARequirements] = None  # Legacy structure

    # Pricing section
    price: Optional[PricingInfo] = None

    # Team and Roles section
    team: List[TeamMember] = Field(default_factory=list)
    roles: Optional[List[ContractRole]] = Field(default_factory=list)
    access_control: Optional[AccessControl] = Field(None, alias='accessControl')  # Legacy

    # Support section (ODCS structure)
    support: Union[List[SupportChannel], SupportChannels, None] = None

    # Infrastructure section
    servers: List[ServerConfig] = Field(default_factory=list)

    # Authoritative definitions
    authoritativeDefinitions: Optional[List[AuthoritativeDefinition]] = Field(default_factory=list)

    # Custom properties
    customProperties: Optional[Dict[str, Any]] = Field(default_factory=dict)

    # Legacy fields (kept for backward compatibility)
    quality_rules: List[QualityRule] = Field(default_factory=list, alias='qualityRules')

    # Timestamps
    created: Optional[str] = None
    updated: Optional[str] = None

    # Semantic versioning fields. ``alias`` maps the ORM columns
    # (from_attributes); ``serialization_alias`` keeps camelCase on the wire,
    # as the UI types and ``DataContractSummary`` (#2002).
    parentContractId: Optional[str] = Field(
        None, alias='parent_contract_id', serialization_alias='parentContractId'
    )
    versionFamilyId: Optional[str] = Field(
        None, alias='version_family_id', serialization_alias='versionFamilyId'
    )
    baseName: Optional[str] = Field(None, alias='base_name', serialization_alias='baseName')
    changeSummary: Optional[str] = Field(
        None, alias='change_summary', serialization_alias='changeSummary'
    )

    # Personal draft visibility (three-tier model)
    # Tier 1: draft_owner_id set = personal draft, only owner can see
    # Tier 2: draft_owner null, publication_scope none = team/project visible
    # Tier 3: publication_scope not none = marketplace visible to all
    draftOwnerId: Optional[str] = Field(
        None, alias='draft_owner_id', serialization_alias='draftOwnerId'
    )

    # Publication (canonical; replaces legacy boolean `published` column)
    publication_scope: str = "none"
    published_at: Optional[str] = None
    published_by: Optional[str] = None

    # Deprecation lifecycle fields (set when the contract moves to `deprecated`)
    deprecation_reason: Optional[str] = None
    sunset_date: Optional[str] = None
    replacement_contract_id: Optional[str] = None
    deprecated_at: Optional[str] = None

    @field_validator('published_at', 'sunset_date', 'deprecated_at', mode='before')
    @classmethod
    def _isoformat_dates(cls, value):
        # Validating ORM rows (from_attributes, e.g. version history) passes
        # date / datetime columns, not the strings the builder produces.
        return value.isoformat() if isinstance(value, (date, datetime)) else value

    class Config:
        populate_by_name = True
        # Allow validating directly from ORM rows. Pre-existing endpoints
        # (e.g. POST /data-contracts/{id}/clone) call
        # ``DataContractRead.model_validate(db_row)`` and were returning 400
        # under Pydantic v2 because this flag was missing.
        from_attributes = True

    @model_validator(mode='wrap')
    @classmethod
    def _fill_status_category(cls, data: Any, handler: Any):
        # Through the session of the ORM row validated from, when there is one
        from src.controller.lifecycle_service import lifecycle_service
        model = lifecycle_service.fill_status_category(handler(data), data)
        # A draft owner stamp outside the first stage is no personal draft (#2002)
        return lifecycle_service.mask_stale_draft_owner(model, data)



class DataContractSummary(BaseModel):
    """Lightweight contract model for list endpoints -- no schema, quality, or comments."""
    id: str
    name: str
    version: str
    status: str
    # Lifecycle Stage Group (#1213); ``status`` is a stage key of it
    lifecycle_stage_group_id: Optional[str] = None
    # Stage Category of ``status`` (draft, review, active, deprecated, retired)
    status_category: Optional[str] = None
    owner_team_id: Optional[str] = None
    owner_team_name: Optional[str] = None
    project_id: Optional[str] = None
    project_name: Optional[str] = None
    kind: str = Field('DataContract')
    apiVersion: str = Field('v3.1.0', alias='apiVersion')
    tenant: Optional[str] = None
    domain: Optional[str] = None  # Primary domain name
    domainId: Optional[str] = None  # Primary domain ID
    domainIds: List[str] = Field(default_factory=list)  # All assigned domain IDs (primary first)
    primaryDomainId: Optional[str] = None
    dataProduct: Optional[str] = Field(None, alias='data_product')
    description: Optional[ContractDescription] = None
    tags: Optional[List[AssignedTag]] = Field(default_factory=list)
    # Certification fields, as on DataProduct (the list shows the same badge as the detail)
    certification_level: Optional[int] = None
    inherited_certification_level: Optional[int] = None
    certified_at: Optional[datetime] = None
    certified_by: Optional[str] = None
    certification_notes: Optional[str] = None
    created: Optional[str] = None
    updated: Optional[str] = None
    # The ``serialization_alias`` here forces camelCase on the wire while
    # ``alias`` (used as the validation alias by Pydantic v2 when no
    # explicit ``validation_alias`` is given) keeps the snake_case ORM
    # attribute mapping working via ``from_attributes=True``. Without
    # this, FastAPI's default ``response_model_by_alias=True`` would
    # emit snake_case and the camelCase FE types would silently see
    # ``undefined`` — see PRD #442 follow-up.
    parentContractId: Optional[str] = Field(
        None, alias='parent_contract_id', serialization_alias='parentContractId'
    )
    versionFamilyId: Optional[str] = Field(
        None, alias='version_family_id', serialization_alias='versionFamilyId'
    )
    baseName: Optional[str] = Field(
        None, alias='base_name', serialization_alias='baseName'
    )
    changeSummary: Optional[str] = Field(
        None, alias='change_summary', serialization_alias='changeSummary'
    )
    draftOwnerId: Optional[str] = Field(
        None, alias='draft_owner_id', serialization_alias='draftOwnerId'
    )
    # Count of versions in this row's family that are visible to the caller.
    # Only emitted on the collapsed list view (include_history=False); on the
    # expanded list view it is omitted because every row is its own family
    # member. See PRD #442.
    versionCount: Optional[int] = Field(
        None, alias='version_count', serialization_alias='versionCount'
    )
    schema_object_count: int = Field(0, alias='schemaObjectCount')
    publication_scope: str = "none"
    published_at: Optional[str] = None
    published_by: Optional[str] = None

    class Config:
        populate_by_name = True

    @model_validator(mode='wrap')
    @classmethod
    def _fill_status_category(cls, data: Any, handler: Any):
        # Through the session of the ORM row validated from, when there is one
        from src.controller.lifecycle_service import lifecycle_service
        model = lifecycle_service.fill_status_category(handler(data), data)
        # A draft owner stamp outside the first stage is no personal draft (#2002)
        return lifecycle_service.mask_stale_draft_owner(model, data)



class DataContractCommentCreate(BaseModel):
    message: str


class DataContractCommentRead(BaseModel):
    id: str
    author: str
    message: str
    created_at: Optional[str] = None


# ===== Data Contract Tag Models (ODCS Top-Level Tags) =====
class ContractTagCreate(BaseModel):
    """Create a simple tag for a data contract (ODCS top-level tags)"""
    name: str = Field(..., min_length=1, max_length=255, description="Tag name")


class ContractTagUpdate(BaseModel):
    """Update a contract tag"""
    name: Optional[str] = Field(None, min_length=1, max_length=255, description="New tag name")


class ContractTagRead(BaseModel):
    """Response model for contract tag"""
    id: str
    contract_id: str
    name: str

    class Config:
        from_attributes = True


# ===== Custom Properties Models (ODCS customProperties) =====
class CustomPropertyCreate(BaseModel):
    """Create a custom property for a data contract"""
    property: str = Field(..., min_length=1, max_length=255, description="Property key")
    value: Optional[str] = Field(None, description="Property value")


class CustomPropertyUpdate(BaseModel):
    """Update a custom property"""
    property: Optional[str] = Field(None, min_length=1, max_length=255, description="Property key")
    value: Optional[str] = Field(None, description="Property value")


class CustomPropertyRead(BaseModel):
    """Response model for custom property"""
    id: str
    contract_id: str
    property: str
    value: Optional[str] = None

    class Config:
        from_attributes = True


# ===== Support Channel Models (ODCS support[]) =====
class SupportChannelCreate(BaseModel):
    """Create a support channel for a data contract"""
    channel: str = Field(..., min_length=1, max_length=255, description="Support channel type (e.g., email, slack, teams)")
    url: str = Field(..., min_length=1, description="Support channel URL")
    description: Optional[str] = Field(None, description="Channel description")
    tool: Optional[str] = Field(None, max_length=255, description="Tool name (e.g., Slack, JIRA)")
    scope: Optional[str] = Field(None, max_length=255, description="Support scope (e.g., technical, business)")
    invitation_url: Optional[str] = Field(None, description="Invitation or join URL")


class SupportChannelUpdate(BaseModel):
    """Update a support channel"""
    channel: Optional[str] = Field(None, min_length=1, max_length=255, description="Support channel type")
    url: Optional[str] = Field(None, min_length=1, description="Support channel URL")
    description: Optional[str] = Field(None, description="Channel description")
    tool: Optional[str] = Field(None, max_length=255, description="Tool name")
    scope: Optional[str] = Field(None, max_length=255, description="Support scope")
    invitation_url: Optional[str] = Field(None, description="Invitation or join URL")


class SupportChannelRead(BaseModel):
    """Response model for support channel"""
    id: str
    contract_id: str
    channel: str
    url: str
    description: Optional[str] = None
    tool: Optional[str] = None
    scope: Optional[str] = None
    invitation_url: Optional[str] = None

    class Config:
        from_attributes = True


# ===== Pricing Models (ODCS price) - Singleton Pattern =====
class PricingUpdate(BaseModel):
    """Update pricing for a data contract (singleton - one per contract)"""
    price_amount: Optional[str] = Field(None, description="Price amount")
    price_currency: Optional[str] = Field(None, max_length=10, description="Currency code (e.g., USD, EUR)")
    price_unit: Optional[str] = Field(None, max_length=50, description="Price unit (e.g., per GB, per query)")


class PricingRead(BaseModel):
    """Response model for pricing"""
    id: str
    contract_id: str
    price_amount: Optional[str] = None
    price_currency: Optional[str] = None
    price_unit: Optional[str] = None

    class Config:
        from_attributes = True


# ===== Role Models (ODCS roles[]) - With Nested Properties =====
class RolePropertyCreate(BaseModel):
    """Create a custom property for a role"""
    property: str = Field(..., min_length=1, max_length=255, description="Property key")
    value: Optional[str] = Field(None, description="Property value")


class RolePropertyRead(BaseModel):
    """Response model for role property"""
    id: str
    role_id: str
    property: str
    value: Optional[str] = None

    class Config:
        from_attributes = True


class RoleCreate(BaseModel):
    """Create a role for a data contract (with optional nested properties)"""
    role: str = Field(..., min_length=1, max_length=255, description="Role name (e.g., Data Steward, Consumer)")
    description: Optional[str] = Field(None, description="Role description")
    access: Optional[str] = Field(None, max_length=255, description="Access level or permissions")
    first_level_approvers: Optional[str] = Field(None, description="Comma-separated list of first-level approvers")
    second_level_approvers: Optional[str] = Field(None, description="Comma-separated list of second-level approvers")
    custom_properties: Optional[List[RolePropertyCreate]] = Field(default_factory=list, description="Custom properties for the role")


class RoleUpdate(BaseModel):
    """Update a role"""
    role: Optional[str] = Field(None, min_length=1, max_length=255, description="Role name")
    description: Optional[str] = Field(None, description="Role description")
    access: Optional[str] = Field(None, max_length=255, description="Access level or permissions")
    first_level_approvers: Optional[str] = Field(None, description="First-level approvers")
    second_level_approvers: Optional[str] = Field(None, description="Second-level approvers")
    custom_properties: Optional[List[RolePropertyCreate]] = Field(None, description="Custom properties (replaces existing)")


class RoleRead(BaseModel):
    """Response model for role (with nested properties)"""
    id: str
    contract_id: str
    role: str
    description: Optional[str] = None
    access: Optional[str] = None
    first_level_approvers: Optional[str] = None
    second_level_approvers: Optional[str] = None
    custom_properties: List[RolePropertyRead] = []

    class Config:
        from_attributes = True


# ===== Authoritative Definition Models (ODCS authoritativeDefinitions[]) - 3 Levels =====
class AuthoritativeDefinitionCreate(BaseModel):
    """Create an authoritative definition (works for all 3 levels: contract, schema, property)"""
    url: str = Field(..., min_length=1, description="URL to the authoritative source")
    type: str = Field(..., min_length=1, max_length=255, description="Type of authority (e.g., glossary, standard, documentation)")


class AuthoritativeDefinitionUpdate(BaseModel):
    """Update an authoritative definition"""
    url: Optional[str] = Field(None, min_length=1, description="URL to the authoritative source")
    type: Optional[str] = Field(None, min_length=1, max_length=255, description="Type of authority")


class AuthoritativeDefinitionRead(BaseModel):
    """Response model for authoritative definition (universal for all 3 levels)"""
    id: str
    url: str
    type: str
    # Context fields (only one will be populated depending on level)
    contract_id: Optional[str] = None  # For contract-level
    schema_object_id: Optional[str] = None  # For schema-level
    property_id: Optional[str] = None  # For property-level

    class Config:
        from_attributes = True


# ===== Personal Draft Commit Models =====
class CommitDraftRequest(BaseModel):
    """Request to commit a personal draft to team/project visibility"""
    new_version: str = Field(..., description="New semver version (e.g., '1.1.0')")
    change_summary: str = Field(..., description="Summary of changes in this version")


class CommitDraftResponse(BaseModel):
    """Response after committing a personal draft"""
    id: str
    name: str
    version: str
    status: str
    message: str = "Draft committed successfully"


class DiffFromParentResponse(BaseModel):
    """Response from diff-from-parent endpoint"""
    parent_version: str
    parent_status: str
    suggested_bump: str  # "major", "minor", "patch"
    suggested_version: str
    analysis: Dict[str, Any]  # Full analysis from ContractChangeAnalyzer


# ===== ODCS v3.1.0 Team Metadata Models =====
class TeamMetadataUpdate(BaseModel):
    """Update team-level metadata (ODCS v3.1.0 Team object fields)."""
    name: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    customProperties: Optional[List[Dict[str, Any]]] = None
    authoritativeDefinitions: Optional[List[Dict[str, Any]]] = None


class TeamMetadataRead(BaseModel):
    """Response model for team metadata."""
    id: str
    contract_id: str
    stable_id: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    customProperties: Optional[List[Dict[str, Any]]] = None
    authoritativeDefinitions: Optional[List[Dict[str, Any]]] = None

    class Config:
        from_attributes = True


# ===== ODCS v3.1.0 Relationship CRUD Models =====
class SchemaRelationshipCreate(BaseModel):
    """Create a schema-level or property-level relationship."""
    type: str = "foreignKey"
    from_value: Optional[Union[str, List[str]]] = Field(None, alias='from')
    to: Union[str, List[str]] = ""
    customProperties: Optional[List[Dict[str, Any]]] = None

    class Config:
        populate_by_name = True


class SchemaRelationshipUpdate(BaseModel):
    """Update a relationship."""
    type: Optional[str] = None
    from_value: Optional[Union[str, List[str]]] = Field(None, alias='from')
    to: Optional[Union[str, List[str]]] = None
    customProperties: Optional[List[Dict[str, Any]]] = None

    class Config:
        populate_by_name = True


class SchemaRelationshipRead(BaseModel):
    """Response model for a relationship."""
    id: str
    type: str
    from_value: Optional[Union[str, List[str]]] = Field(None, alias='from')
    to: Union[str, List[str]] = ""
    customProperties: Optional[List[Dict[str, Any]]] = None
    schema_object_id: Optional[str] = None
    property_id: Optional[str] = None

    class Config:
        populate_by_name = True
        from_attributes = True


# Rebuild models to resolve forward references
SchemaObject.model_rebuild()
ODCSContract.model_rebuild()
DataContractCreate.model_rebuild()
DataContractRead.model_rebuild()
DataContractSummary.model_rebuild()