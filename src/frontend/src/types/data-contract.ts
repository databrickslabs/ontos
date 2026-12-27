// Simplified type for list view
export type DataContractListItem = {
  id: string
  name: string
  version: string
  status: string
  /** Lifecycle Stage Group; null = the default data contract group */
  lifecycle_stage_group_id?: string | null
  /** Stage Category of `status` */
  status_category?: string | null
  publication_scope?: string | null
  published_at?: string | null
  published_by?: string | null
  certification_level?: number | null
  inherited_certification_level?: number | null
  certified_at?: string | null
  certified_by?: string | null
  owner_team_id?: string // UUID of the owning team
  owner_team_name?: string // Resolved owner team name
  project_id?: string // Project association
  project_name?: string // Resolved project name
  tags?: any[] // Tags assigned to the contract
  created?: string
  updated?: string
  // Semantic versioning fields
  parentContractId?: string
  versionFamilyId?: string // PRD #442 — every member of a version family carries this same UUID
  baseName?: string
  // Personal draft visibility
  draftOwnerId?: string // If set, this is a personal draft
  // Number of visible versions in this row's family — only populated on the
  // collapsed list view (include_history=false). See PRD #442.
  versionCount?: number
  // Summary field from list endpoint
  schemaObjectCount?: number
  // Fields returned by summary endpoint for compatibility
  domain?: string // Primary domain name
  domainId?: string // Legacy single-domain (primary) id
  domainIds?: string[] // Multi-domain assignment (primary first)
  primaryDomainId?: string | null
  kind?: string
  apiVersion?: string
  tenant?: string
  description?: ContractDescription
}

// ODCS v3.1.0 relationship (foreign key) at schema or property level
export type SchemaRelationship = {
  id?: string
  type: string
  from?: string | string[] // schema-level only; absent for property-level
  to: string | string[]
  customProperties?: { property: string; value: any }[]
}

// ODCS v3.1.0 Team object metadata
export type TeamMetadata = {
  id?: string
  contract_id?: string
  stable_id?: string
  name?: string
  description?: string
  tags?: string[]
  customProperties?: { property: string; value: any }[]
  authoritativeDefinitions?: { url: string; type: string }[]
}

// ODCS compliant column property
export type ColumnProperty = {
  name: string
  logicalType: string
  stableId?: string // ODCS v3.1.0 StableId
  physicalType?: string // Physical data type (VARCHAR(50), INT, etc.)
  physicalName?: string // Physical column name
  required?: boolean
  unique?: boolean
  primaryKey?: boolean // Primary key flag
  primaryKeyPosition?: number // PK position for composite keys (-1 if not part of PK)
  partitioned?: boolean // Partition column flag
  partitionKeyPosition?: number // Partition position (-1 if not partitioned)
  classification?: string // Data classification (confidential/restricted/public/PII/1-5)
  examples?: string // Sample values (comma-separated or JSON string)
  description?: string
  // ODCS-compatible logical type options and semantics
  logicalTypeOptions?: Record<string, any>
  authoritativeDefinitions?: { url: string; type: string }[]
  // Optional local helper used by wizard/editor to collect concepts
  semanticConcepts?: { iri: string; label?: string }[]
  // String constraints
  minLength?: number
  maxLength?: number
  pattern?: string
  // Number/Integer constraints
  minimum?: number
  maximum?: number
  multipleOf?: number
  precision?: number
  // Date constraints
  format?: string
  timezone?: string | boolean
  customFormat?: string
  // Array constraints
  itemType?: string
  minItems?: number
  maxItems?: number
  // ODCS additional property fields
  businessName?: string
  encryptedName?: string
  criticalDataElement?: boolean
  transformLogic?: string
  transformSourceObjects?: string
  transformDescription?: string
  // ODCS quality checks, tags, and custom properties
  quality?: QualityRule[]  // Property-level quality checks
  tags?: string[]  // ODCS tags for categorization
  customProperties?: Record<string, any>  // ODCS custom properties
  // ODCS v3.1.0 relationships (property-level FKs)
  relationships?: SchemaRelationship[]
  // ODCS v3.2.0 property semanticType
  semanticType?: SemanticType
}

// ODCS v3.2.0 property semanticType (RFC-0038 / measures & dimensions)
export type SemanticType = 'column' | 'measure' | 'dimension'

// ODCS v3.2.0 vector logicalTypeOptions (RFC-0042)
export type VectorLogicalTypeOptions = {
  dimensions: number
  elementType?: 'bfloat16' | 'binary' | 'float16' | 'float32' | 'float64' | 'int8' | 'uint8'
  distanceMetric?: 'cosine' | 'dotProduct' | 'euclidean' | 'hamming' | 'manhattan'
  embeddingModel?: string
  embeddingModelVersion?: string
  normalized?: boolean
}

// ODCS v3.2.0 map logicalTypeOptions (RFC-0030)
export type MapLogicalTypeOptions = {
  map: {
    key: Record<string, any>
    value: Record<string, any>
  }
}

// ODCS v3.2.0 context block (RFC-0038): AI/semantic guidance
export type ContextVerifiedStatement = {
  id?: string
  question: string
  answer?: string
  tags?: string[]
  authoritativeDefinitions?: { url: string; type: string }[]
  customProperties?: Record<string, any>[]
}

export type ContextConstraint = {
  id?: string
  constraint: string
  tags?: string[]
  authoritativeDefinitions?: { url: string; type: string }[]
  customProperties?: Record<string, any>[]
}

export type ContextBlock = {
  instructions?: string
  verifiedStatements?: ContextVerifiedStatement[]
  constraints?: ContextConstraint[]
}

// `context` may be a shorthand string or the full object.
export type OdcsContext = string | ContextBlock

// ODCS compliant schema object
export type SchemaObject = {
  name: string
  stableId?: string // ODCS v3.1.0 StableId
  physicalName?: string
  properties: ColumnProperty[]
  propertyCount?: number
  // Extended UC metadata
  description?: string
  tableType?: string
  owner?: string
  createdAt?: string
  updatedAt?: string
  tableProperties?: Record<string, any>
  // ODCS fields
  businessName?: string
  physicalType?: string
  dataGranularityDescription?: string
  // Semantics
  authoritativeDefinitions?: { url: string; type: string }[]
  // Optional local helper used by wizard/editor to collect concepts
  semanticConcepts?: { iri: string; label?: string }[]
  // ODCS v3.1.0 relationships (schema-level FKs)
  relationships?: SchemaRelationship[]
  // ODCS v3.2.0 schema-object-level context block
  context?: OdcsContext
}

// Lightweight schema summary for listing (no properties loaded)
export type SchemaSummary = {
  id: string
  name: string
  physicalName?: string
  businessName?: string
  physicalType?: string
  description?: string
  propertyCount: number
}

// Paginated properties response
export type PaginatedProperties = {
  items: ColumnProperty[]
  total: number
  skip: number
  limit: number
}

// ODCS compliant description
export type ContractDescription = {
  usage?: string
  purpose?: string
  limitations?: string
}

// ODCS compliant team member
export type TeamMember = {
  username: string // Required by ODCS - maps to email/identifier
  role: string
  name?: string
  description?: string
  dateIn?: string // ISO date format
  dateOut?: string // ISO date format
  replacedByUsername?: string
  email?: string // Legacy/convenience field (aliased to username)
}

// ODCS compliant access control
export type AccessControl = {
  readGroups?: string[]
  writeGroups?: string[]
  adminGroups?: string[]
  classification?: string
  containsPii?: boolean
  requiresEncryption?: boolean
}

// ODCS compliant support channels
export type SupportChannels = {
  email?: string
  slack?: string
  documentation?: string
  [key: string]: string | undefined
}

// ODCS compliant SLA requirements
export type SLARequirements = {
  uptimeTarget?: number
  maxDowntimeMinutes?: number
  queryResponseTimeMs?: number
  dataFreshnessMinutes?: number
}

export const ODCS_QUALITY_METRICS = ['nullValues', 'missingValues', 'invalidValues', 'duplicateValues', 'rowCount'] as const
export const QUALITY_RULE_ORIGINS = ['contract', 'ontology', 'suggestion', 'profiling'] as const
export type QualityRuleOrigin = typeof QUALITY_RULE_ORIGINS[number]
/** metric: an ODCS metric; alias: a legacy name with a metric; legacy: a known name without one; unknown */
export type QualityRuleStatus = 'metric' | 'alias' | 'legacy' | 'unknown'

/** `GET /api/data-contracts/{id}/quality-rules/validation` */
export type QualityRuleUnknown = {
  check_id: string | null
  name: string | null
  rule: string | null
  status: 'unknown'
  schema_object: string | null
  property: string | null
}
export type QualityRuleConflictingCheck = {
  check_id: string | null
  name: string | null
  origin: QualityRuleOrigin
  severity: string | null
  thresholds: { operators: Record<string, unknown>; unit: string }
}
export type QualityRuleConflict = {
  kind: 'threshold' | 'required_nullable'
  schema_object: string | null
  property: string | null
  metric: string | null
  checks: QualityRuleConflictingCheck[]
  /** The contract's rules (all tiers), used for gating */
  winner_check_ids: string[]
  contract_required: boolean | null
}
/** A run of a contract's authored quality rules (#2236) */
export type QualityCheckRun = {
  id: string
  contract_id: string
  source: string | null
  status: 'pending' | 'running' | 'succeeded' | 'failed'
  /** The Databricks job run */
  job_run_id: string | null
  started_at: string | null
  finished_at: string | null
  /** Why the run failed (`quality_job_failed` ...), for the UI */
  error_code: string | null
  error_message: string | null
  checks_passed: number
  checks_failed: number
  score: number
  triggered_by: string | null
  /** The job run's life cycle state while in progress */
  job_state: string | null
}

/** A rule DQX can't run, with the code of the reason (`dqx_*`, #2235) */
export type QualityRuleNotExecutable = {
  check_id: string | null
  name: string | null
  schema_object: string | null
  property: string | null
  code: string
  params: Record<string, unknown>
}
export type QualityRuleValidation = {
  unknown_rules: QualityRuleUnknown[]
  conflicts: QualityRuleConflict[]
  /** Absent from servers before #2235 */
  not_executable?: QualityRuleNotExecutable[]
}

// ODCS compliant quality rule (matches backend QualityRule model)
export type QualityRule = {
  name?: string
  description?: string
  level?: string // 'contract', 'object', 'property'
  dimension?: string // 'accuracy', 'completeness', 'conformity', 'consistency', 'coverage', 'timeliness', 'uniqueness'
  businessImpact?: string // 'operational', 'regulatory'
  business_impact?: string // as the API sends it
  severity?: string // 'info', 'warning', 'error'
  type?: string // 'text', 'library', 'sql', 'custom'
  method?: string
  schedule?: string
  scheduler?: string
  unit?: string
  tags?: string
  /** ODCS v3.1.0+ library metric: nullValues, missingValues, invalidValues, duplicateValues, rowCount */
  metric?: string | null
  /** ODCS library arguments, e.g. `{ validValues: [...] }` or a reference table and column */
  arguments?: Record<string, unknown> | null
  /** Legacy free-text rule name (ODCS v3.0.x `rule`) */
  rule?: string
  query?: string
  engine?: string
  implementation?: string
  /** Who produced the rule; set at creation, send back what was read */
  origin?: QualityRuleOrigin | null
  // Read-only, from the API
  check_id?: string | null
  fingerprint?: string | null
  rule_status?: QualityRuleStatus | null
  schema_object?: string | null
  property?: string | null
  mustBe?: string
  mustNotBe?: string
  mustBeGt?: number
  mustBeGe?: number
  mustBeLt?: number
  mustBeLe?: number
  mustBeBetweenMin?: number
  mustBeBetweenMax?: number
}

// Server configuration (ODCS compliant)
export type ServerConfig = {
  /** ODCS id of the server, kept when it is edited */
  id?: string
  server?: string
  type?: string
  description?: string
  environment?: string
  host?: string
  // ODCS v3.2.0 (RFC-0050): port may be an integer or a runtime variable string like "${DB_PORT}"
  port?: number | string
  database?: string
  schema?: string
  catalog?: string
  project?: string
  account?: string
  region?: string
  location?: string
  properties?: Record<string, string>
}

// Full ODCS compliant data contract
export interface DataContract {
  id: string
  kind: string
  apiVersion: string
  version: string
  status: string
  /** Lifecycle Stage Group; null = the default data contract group */
  lifecycle_stage_group_id?: string | null
  /** Stage Category of `status` */
  status_category?: string | null
  name: string
  // Set when the contract moves to `deprecated`
  deprecation_reason?: string | null
  sunset_date?: string | null // YYYY-MM-DD
  replacement_contract_id?: string | null
  deprecated_at?: string | null
  tenant?: string
  domain?: string // Primary domain name
  domainId?: string // Legacy single-domain (primary) id
  domainIds?: string[] // Multi-domain assignment (primary first)
  primaryDomainId?: string | null
  dataProduct?: string
  dataProductName?: string // Resolved product name at query time (#854)
  dataProductId?: string // Resolved product id at query time, for linking (#854)
  owner_team_id?: string // UUID of the owning team
  owner_team_name?: string // Display name of the owning team
  project_id?: string // Project association
  project_name?: string // Resolved project name
  description?: ContractDescription
  tags?: any[] // Tags assigned to the contract
  // ODCS v3.2.0 contract-level context block (RFC-0038)
  context?: OdcsContext
  schema?: SchemaObject[]
  qualityRules?: QualityRule[]
  team?: TeamMember[]
  accessControl?: AccessControl
  support?: SupportChannels
  sla?: SLARequirements
  servers?: ServerConfig | ServerConfig[]
  customProperties?: Record<string, any>
  created?: string
  updated?: string
  // Semantic versioning fields
  parentContractId?: string // Parent version reference (lineage edge)
  versionFamilyId?: string // PRD #442 — canonical family grouping key
  baseName?: string // Legacy base name; superseded by versionFamilyId
  changeSummary?: string // Summary of changes in this version
  // Publication & Certification
  publication_scope?: string | null
  published_at?: string | null
  published_by?: string | null
  certification_level?: number | null
  inherited_certification_level?: number | null
  certified_at?: string | null
  certified_by?: string | null
  certification_expires_at?: string | null
  certification_notes?: string | null
  draftOwnerId?: string
}

// Response from diff-from-parent endpoint
export interface DiffFromParentResponse {
  parent_version: string
  parent_status: string
  suggested_bump: 'major' | 'minor' | 'patch'
  suggested_version: string
  analysis: {
    change_type: string
    version_bump: string
    summary: string
    breaking_changes: string[]
    new_features: string[]
    fixes: string[]
    schema_changes?: Array<{
      change_type: string
      schema_name: string
      field_name?: string
      old_value?: string
      new_value?: string
      severity: string
    }>
  }
}

// Request to commit a personal draft
export interface CommitDraftRequest {
  new_version: string
  change_summary: string
}

// DQX Profiling types
export type DataProfilingRun = {
  id: string
  contract_id: string
  source: 'dqx' | 'llm' | 'manual'
  schema_names: string[]
  status: 'pending' | 'running' | 'completed' | 'failed'
  summary_stats?: string
  run_id?: string
  started_at: string
  completed_at?: string
  error_message?: string
  triggered_by?: string
  suggestion_counts?: {
    pending: number
    accepted: number
    rejected: number
  }
}

export type SuggestedQualityCheck = {
  id: string
  profile_run_id: string
  contract_id: string
  source: 'dqx' | 'llm' | 'manual'
  schema_name: string
  property_name?: string
  status: 'pending' | 'accepted' | 'rejected'
  confidence_score?: number
  rationale?: string
  // Quality rule fields
  name?: string
  description?: string
  level?: string
  dimension?: string
  business_impact?: string
  severity?: string
  type: string
  method?: string
  schedule?: string
  scheduler?: string
  unit?: string
  tags?: string
  rule?: string
  query?: string
  engine?: string
  implementation?: string
  must_be?: string
  must_not_be?: string
  must_be_gt?: string
  must_be_ge?: string
  must_be_lt?: string
  must_be_le?: string
  must_be_between_min?: string
  must_be_between_max?: string
  created_at?: string
}

// For local draft storage (UI state)
export type DataContractDraft = {
  name: string
  version: string
  status: string
  owner: string
  kind: string
  apiVersion: string
  contract_text: string
  format: 'json' | 'yaml' | 'text'
}

// For creating new contracts
export type DataContractCreate = {
  name: string
  version?: string
  status?: string
  /** Lifecycle Stage Group; omitted = the default data contract group */
  lifecycle_stage_group_id?: string
  owner_team_id?: string // UUID of the owning team
  project_id?: string // Project association
  kind?: string
  apiVersion?: string
  domain?: string
  domainId?: string
  domainIds?: string[] // Multi-domain assignment (primary included)
  primaryDomainId?: string | null
  tenant?: string
  dataProduct?: string
  description?: ContractDescription
  tags?: any[] // Tags to assign to the contract
  schema?: SchemaObject[]
  qualityRules?: QualityRule[]
  team?: TeamMember[]
  accessControl?: AccessControl
  support?: SupportChannels
  sla?: SLARequirements
  servers?: ServerConfig | ServerConfig[]
  customProperties?: Record<string, any>
}

// Team member for import (from app teams to ODCS team array)
export type TeamMemberForImport = {
  member_identifier: string
  member_name: string
  member_type: 'user' | 'group'
  suggested_role: string
} 