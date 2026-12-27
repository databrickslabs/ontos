import { AssignedTag } from '@/components/ui/tag-chip';
import { AssignedDomain } from '@/types/data-domain';

/**
 * ODPS v1.0.0 (Open Data Product Standard) TypeScript Types
 *
 * Based on: https://github.com/bitol-io/open-data-product-standard/blob/main/schema/odps-json-schema-v1.0.0.json
 */

// ============================================================================
// Consumer Principal (typed identity reference)
// ============================================================================

// Default `type` is "group" today — extensible to non-group identity methods
// (service principals, IdP roles, OAuth scopes) without a breaking migration.
export interface ConsumerPrincipal {
  type: string;
  value: string;
}

// ============================================================================
// ODPS v1.0.0 Enums
// ============================================================================

export enum DataProductStatus {
  DRAFT = 'draft',
  SANDBOX = 'sandbox',
  PROPOSED = 'proposed',
  UNDER_REVIEW = 'under_review',
  APPROVED = 'approved',
  ACTIVE = 'active',
  DEPRECATED = 'deprecated',
  RETIRED = 'retired'
}

// ============================================================================
// ODPS v1.0.0 Shared Models
// ============================================================================

export interface AuthoritativeDefinition {
  type: string; // businessDefinition, transformationImplementation, videoTutorial, tutorial, implementation
  url: string;
  description?: string;
}

export interface CustomProperty {
  property: string; // camelCase name
  value: any; // Can be any type
  description?: string;
}

export interface Description {
  purpose?: string;
  limitations?: string;
  usage?: string;
  authoritativeDefinitions?: AuthoritativeDefinition[];
  customProperties?: CustomProperty[];
}

// ============================================================================
// ODPS v1.0.0 Port Models
// ============================================================================

// Databricks extension - Connection details for output ports
export interface Server {
  project?: string;
  dataset?: string;
  account?: string;
  database?: string;
  schema?: string; // Use 'schema' to match API (not schema_name)
  host?: string;
  topic?: string;
  location?: string;
  delimiter?: string;
  format?: string;
  table?: string;
  view?: string;
  share?: string;
  additionalProperties?: string;
}

export interface InputPort {
  // UI fields
  id?: string; // For form tracking
  links?: Record<string, string>; // Port-level links
  custom?: Record<string, any>; // Port-level custom properties

  // ODPS required fields
  name: string;
  version?: string; // optional since ODPS v1.1.0
  contractId?: string; // optional since ODPS v1.1.0
  contractName?: string; // Resolved at query time (#854)

  // ODPS optional fields
  tags?: string[];
  customProperties?: CustomProperty[];
  authoritativeDefinitions?: AuthoritativeDefinition[];

  // Databricks extensions
  // null clears them on update (an omitted field is kept)
  assetType?: string | null; // table, notebook, job
  assetIdentifier?: string | null; // catalog.schema.table, /path/to/notebook, job_id
  sourceSystemId?: string;
  type?: string;
  description?: string;
}

export interface SBOM {
  type: string; // Default: "external"
  url: string;
}

export interface InputContract {
  id: string; // Contract ID
  version: string; // Contract version
}

export interface OutputPort {
  // Stable ID (preserved across updates for entity relationship support)
  id?: string;
  links?: Record<string, string>;
  custom?: Record<string, any>;

  // ODPS required fields
  name: string;
  version: string;

  // ODPS optional fields
  description?: string | null; // null clears it on update (an omitted field is kept)
  type?: string;
  contractId?: string;
  contractName?: string;
  sbom?: SBOM[];
  inputContracts?: InputContract[];
  tags?: string[];
  customProperties?: CustomProperty[];
  authoritativeDefinitions?: AuthoritativeDefinition[];

  // Delivery method
  deliveryMethodId?: string;
  deliveryMethodName?: string;

  // Databricks extensions
  assetType?: string;
  assetIdentifier?: string;
  status?: string | null; // null clears it on update
  server?: Server;
  containsPii?: boolean;
  autoApprove?: boolean;
}

// ============================================================================
// ODPS v1.0.0 Management Port (NEW)
// ============================================================================

export interface ManagementPort {
  // ODPS required fields
  name: string; // Endpoint identifier or unique name
  content: string; // discoverability, observability, control, dictionary

  // ODPS optional fields
  type?: string; // rest or topic (default: "rest")
  // null clears these on update (an omitted field is kept)
  url?: string | null;
  channel?: string | null;
  description?: string | null;
  tags?: string[];
  customProperties?: CustomProperty[];
  authoritativeDefinitions?: AuthoritativeDefinition[];
}

// ============================================================================
// ODPS v1.0.0 Support Channel
// ============================================================================

export interface Support {
  // ODPS required fields
  channel: string;
  url: string;

  // ODPS optional fields
  description?: string;
  tool?: string; // email, slack, teams, discord, ticket, other
  scope?: string; // interactive, announcements, issues
  invitationUrl?: string;
  tags?: string[];
  customProperties?: CustomProperty[];
  authoritativeDefinitions?: AuthoritativeDefinition[];
}

// ============================================================================
// ODPS v1.0.0 Team
// ============================================================================

export interface TeamMember {
  // ODPS required fields
  username: string; // User's username or email

  // ODPS optional fields
  name?: string;
  description?: string;
  role?: string; // owner, data steward, contributor, etc.
  dateIn?: string; // ISO date string
  dateOut?: string; // ISO date string
  replacedByUsername?: string;
  tags?: string[];
  customProperties?: CustomProperty[];
  authoritativeDefinitions?: AuthoritativeDefinition[];
}

export interface Team {
  name?: string;
  description?: string;
  members?: TeamMember[];
  tags?: string[];
  customProperties?: CustomProperty[];
  authoritativeDefinitions?: AuthoritativeDefinition[];
}

// ============================================================================
// ODPS v1.0.0 Link Type
// ============================================================================

export interface Link {
  url: string;
  description?: string;
}

// ============================================================================
// ODPS v1.0.0 Info Type
// ============================================================================

export interface Info {
  title?: string;
  owner?: string;
  domain?: string;
  archetype?: string;
  description?: string;
  status?: string;
}

// ============================================================================
// ODPS v1.0.0 Data Product (Main Model)
// ============================================================================

export interface DataProduct {
  // ODPS v1.0.0 required fields
  apiVersion: string; // "v1.0.0"
  
  // Extensions
  owner_team_id?: string // UUID of the owning team
  owner_team_name?: string // Display name of the owning team
  kind: string; // "DataProduct"
  id: string;
  status: string; // a stage key of the product's lifecycle stage group
  /** Lifecycle Stage Group; null = the default data product group */
  lifecycleStageGroupId?: string | null;
  /** Stage Category of `status` (draft, review, active, deprecated, retired) */
  statusCategory?: string | null;
  // Set when the product moves to `deprecated`
  deprecation_reason?: string | null;
  sunset_date?: string | null; // YYYY-MM-DD
  replacement_product_id?: string | null;
  deprecated_at?: string | null;

  // ODPS v1.0.0 optional fields
  name?: string;
  version?: string;
  domain?: string; // Primary domain name (populated by backend); prefer domain_ids
  domain_ids?: string[]; // Multi-domain assignment (primary included)
  primary_domain_id?: string | null;
  domains?: AssignedDomain[]; // Assigned domains with names + primary flag
  tenant?: string;
  authoritativeDefinitions?: AuthoritativeDefinition[];
  description?: Description;
  customProperties?: CustomProperty[];
  tags?: (string | AssignedTag)[]; // Support both formats for flexibility
  inputPorts?: InputPort[];
  outputPorts?: OutputPort[];
  managementPorts?: ManagementPort[];
  support?: Support[];
  team?: Team;
  productCreatedTs?: string; // ISO timestamp

  // Audit fields (not in ODPS, but useful)
  created_at?: string;
  updated_at?: string;

  // Typed list of principals representing the expected consumers of this
  // product. Default `type: "group"` covers the common case; the shape is
  // extensible to service principals, roles, scopes, etc. Surfaced in
  // publish/edit form and exposed to webhook bodies via
  // `${entity.consumer_principals}`.
  consumer_principals?: ConsumerPrincipal[];

  // Databricks extension
  project_id?: string;
  project_name?: string; // Resolved project name

  // Versioning fields
  draftOwnerId?: string; // Personal draft owner - if set, visible only to owner
  parentProductId?: string; // Parent version ID for version lineage (edge)
  versionFamilyId?: string; // PRD #442 — canonical family grouping key carried unchanged on every clone
  baseName?: string; // Legacy base name; superseded by versionFamilyId
  changeSummary?: string; // Summary of changes in this version
  // Number of visible versions in this row's family — only populated on the
  // collapsed list view (include_history=false). See PRD #442.
  versionCount?: number;

  publication_scope?: string | null;
  published_at?: string | null;
  published_by?: string | null;

  // Certification
  certification_level?: number | null;
  inherited_certification_level?: number | null;
  certified_at?: string | null;
  certified_by?: string | null;
  certification_expires_at?: string | null;
  certification_notes?: string | null;

  // UI form fields (for form handling)
  dataProductSpecification?: string; // Spec version
  productType?: string; // Product type
  info?: Info; // Basic info object
  links?: Record<string, Link>; // Named links
  custom?: Record<string, any>; // Custom key-value pairs
}

// ============================================================================
// Request/Response Models
// ============================================================================

export interface CommitDraftRequest {
  new_version: string;
  change_summary: string;
}

export interface CommitDraftResponse {
  id: string;
  name?: string;
  version?: string;
  status: string;
  draftOwnerId?: string;
}

export interface DiffFromParentResponse {
  parent_version: string;
  suggested_bump: string;
  suggested_version: string;
  analysis: Record<string, any>;
}

export interface ChangeStatusPayload {
  new_status: string;
}

export interface RequestStatusChangePayload {
  target_status: string;
  justification: string;
  current_status?: string;
}

export interface HandleStatusChangePayload {
  decision: string;
  target_status: string;
  requester_email: string;
  message?: string;
}

export interface GenieSpaceRequest {
  product_ids: string[];
}

export interface NewVersionRequest {
  new_version: string;
}

// ============================================================================
// Legacy type aliases for backward compatibility (can be removed later)
// ============================================================================

export type DataProductArchetype = string;
export type DataProductOwner = string;

// ============================================================================
// Helper Types
// ============================================================================

// Type for metastore table info from the backend
export interface MetastoreTableInfo {
  catalog_name: string;
  schema_name: string;
  table_name: string;
  full_name: string;
}

// Form data types for creating/updating products
export interface DataProductFormData extends Partial<DataProduct> {
  // Additional form-specific fields if needed
}

// ============================================================================
// Subscription Types
// ============================================================================

export interface Subscription {
  id: string;
  product_id: string;
  subscriber_email: string;
  subscribed_at: string;  // ISO date string
  subscription_reason?: string;
}

export interface SubscriptionCreate {
  reason?: string;
}

export interface SubscriptionResponse {
  subscribed: boolean;
  subscription?: Subscription;
}

export interface SubscriberInfo {
  email: string;
  subscribed_at: string;  // ISO date string
  reason?: string;
}

export interface SubscribersListResponse {
  product_id: string;
  subscriber_count: number;
  subscribers: SubscriberInfo[];
}

export interface SubscriberCountResponse {
  product_id: string;
  subscriber_count: number;
}
