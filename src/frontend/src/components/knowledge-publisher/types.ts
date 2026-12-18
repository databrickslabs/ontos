export type EntityType =
  'asset' | 'data_product' | 'data_contract' | 'ontology_concept' | 'data_domain';
export interface SourceRef {
  entity_type: EntityType;
  entity_id: string;
}
export interface SourceSnapshot {
  ref: SourceRef;
  name: string;
  version: string;
  attributes: Record<string, unknown>;
}
export interface FieldRule {
  source?: string;
  fallback: string[];
  value?: unknown;
  mode: 'resolve' | 'clear' | 'preserve' | 'omit';
  format?: string;
  aggregation?: 'first' | 'join' | 'unique';
  separator?: string;
}
export type Operation = 'create_or_update' | 'unpublish' | 'unlink' | 'delete' | 'adopt';
export type DeliveryMode = 'direct' | 'indirect' | 'manual';
export interface BodySection {
  title: string;
  rule: FieldRule;
}
export interface PublicationLink {
  category: 'SOURCE' | 'RELATED_ASSETS';
  target_type:
    | 'external_url'
    | 'page'
    | 'table'
    | 'dashboard'
    | 'genie_space'
    | 'notebook'
    | 'app'
    | 'query'
    | 'user';
  target: string;
  asset_scope_id?: string;
}
export interface PublicationConfig {
  preset: 'concept' | 'product' | 'combined' | 'custom';
  template_id?: string | null;
  destination: { account_id: string; domain: string };
  sources: SourceRef[];
  fields: Record<string, FieldRule>;
  body_sections?: BodySection[];
  links: PublicationLink[];
  grouping: 'individual' | 'combined';
  operation?: Operation;
  adoption_target?: { source: SourceRef; field: string; remote_field: string };
  delivery_modes?: DeliveryMode[];
  relation_rules?: {
    predicates: string[];
    depth: number;
    max_items: number;
    missing: 'omit' | 'external_url' | 'review_candidate';
  }[];
}
export interface RemoteUpdate {
  remote_name: string;
  baseline: Record<string, unknown>;
  patch: Record<string, unknown>;
  update_mask: string[];
  diff: { field: string; before: unknown; after: unknown; changed: boolean }[];
  concurrency: 'reviewed_nonatomic';
}
export interface Plan {
  authorization?: Capabilities['authorization'] & { policy_hash: string };
  remote_update?: RemoteUpdate;
  page: Record<string, unknown>;
  update_mask: string[];
  links: unknown[];
  provenance: Record<string, unknown>;
  ignored_candidates: Record<string, unknown>;
  issues: { code: string; field?: string; message: string; blocking: boolean }[];
  source_versions: Record<string, string>;
  config_hash: string;
  plan_hash: string;
}
export interface Publication {
  id: string;
  revision?: number;
  remote_name?: string | null;
  config: PublicationConfig;
  plan: Plan;
  status: string;
  run_id?: string | null;
  checkpoint?: {
    modes?: Partial<
      Record<
        DeliveryMode,
        {
          status?: string;
          notification_id?: string;
          manifest_sha256?: string;
          remote_applied?: boolean;
          writer?: string;
        }
      >
    >;
    [key: string]: unknown;
  } | null;
  [key: string]: unknown;
}
export interface Proposal {
  config: PublicationConfig;
  rationale: unknown;
  warnings: unknown[];
}
export const fields = [
  'display_name',
  'description',
  'body',
  'synonyms',
  'owner_ids',
  'state',
  'domain',
] as const;
export const sourceKey = (ref: SourceRef) => `${ref.entity_type}:${ref.entity_id}`;

export interface PublisherAuthorization {
  mode: 'disabled' | 'publisher_service';
  enabled: boolean;
  writer: {
    principal_id: string | number;
    client_id: string;
    workspace_id: string | number;
    account_id: string;
  } | null;
  requester_verification: 'authenticated_self_and_direct_bindings';
  page_access: 'managed_pages_only';
  per_user_page_acl: false;
  platform_deactivation_revokes_queued_work: false;
}

export interface Capabilities {
  authorization?: PublisherAuthorization;
  service_remote_read?: { available: boolean; reason: string | null };
  user_remote_read?: { available: boolean; reason: string | null };
  update_policy?: {
    enabled: boolean;
    kind: 'reviewed_nonatomic';
    atomic: false;
    requires_human_confirmation: true;
  };
  destination?: { account_id: string | null; domains: string[] };
  templates?: { id: string; label?: string }[];
  operations: Record<Operation, { available: boolean; reason: string | null }>;
  delivery_modes: Record<DeliveryMode, { available: boolean; reason: string | null }>;
  workflow: { optional: true; configured: boolean | null };
  audience_warning: string;
  discovery: { available: boolean; reason: string | null };
}

export interface BatchQueueResponse {
  items: { publication_id: string; record?: Publication; error?: string }[];
  run_id?: string | null;
}

export interface ManifestArtifact {
  media_type: string;
  filename: string;
  sha256: string;
  content: string;
}
