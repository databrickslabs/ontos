/**
 * Workflow label utilities.
 * 
 * Provides consistent, localized labels for workflow trigger types,
 * entity types, and step types throughout the application.
 */

import { TFunction } from 'i18next';
import { GROUP_PRINCIPAL_PREFIX, workflowPrincipalLabel } from './workflow-principals';
import {
  Shield,
  UserCheck,
  Bell,
  Tag,
  Code,
  CheckCircle,
  XCircle,
  ClipboardCheck,
  Truck,
  GitBranch,
  FileSearch,
  Globe,
  MessageSquare,
  Zap,
  FileText,
  ListChecks,
  Users,
  Database,
  Send,
  KeyRound,
  Activity,
  type LucideIcon,
} from 'lucide-react';
import { TriggerType, EntityType, StepType } from '@/types/process-workflow';

/**
 * Icons for each step type.
 */
export const STEP_ICONS: Record<StepType, LucideIcon> = {
  validation: Shield,
  approval: UserCheck,
  notification: Bell,
  assign_tag: Tag,
  remove_tag: Tag,
  conditional: GitBranch,
  script: Code,
  pass: CheckCircle,
  fail: XCircle,
  policy_check: ClipboardCheck,
  delivery: Truck,
  create_asset_review: FileSearch,
  webhook: Globe,
  user_action: MessageSquare,
  entity_action: Zap,
  legal_document: FileText,
  acknowledgement_checklist: ListChecks,
  co_signers: Users,
  persist_agreement: Database,
  generate_pdf: FileText,
  deliver: Send,
  grant_permissions: KeyRound,
  evaluate_asset_maturity: Activity,
  on_behalf_of: Users,
};

/**
 * Colors for each step type (Tailwind color names without prefix).
 */
export const STEP_COLORS: Record<StepType, string> = {
  validation: 'blue',
  approval: 'amber',
  notification: 'green',
  assign_tag: 'violet',
  remove_tag: 'rose',
  conditional: 'slate',
  script: 'cyan',
  pass: 'emerald',
  fail: 'red',
  policy_check: 'orange',
  delivery: 'indigo',
  create_asset_review: 'teal',
  webhook: 'orange',
  user_action: 'sky',
  entity_action: 'lime',
  legal_document: 'indigo',
  acknowledgement_checklist: 'teal',
  co_signers: 'violet',
  persist_agreement: 'slate',
  generate_pdf: 'orange',
  deliver: 'cyan',
  grant_permissions: 'emerald',
  evaluate_asset_maturity: 'teal',
  on_behalf_of: 'pink',
};

/**
 * Get the icon for a step type with fallback.
 */
export function getStepIcon(type: StepType | string): LucideIcon {
  return STEP_ICONS[type as StepType] || Code;
}

/**
 * Get the color for a step type with fallback.
 */
export function getStepColor(type: StepType | string): string {
  return STEP_COLORS[type as StepType] || 'slate';
}

/**
 * Get a human-readable label for a trigger type.
 */
export function getTriggerTypeLabel(type: TriggerType, t: TFunction): string {
  return t(`common:workflows.triggerTypes.${type}`, { defaultValue: formatFallback(type) });
}

/**
 * Canonical, user-approved labels for every TriggerType — the same strings
 * the backend GET /api/workflows/trigger-types endpoint returns. Used by:
 *
 *  - The new workflow trigger picker, as an offline fallback if the
 *    endpoint is unavailable.
 *  - Anywhere we render a trigger label without an i18n context (the
 *    legacy getTriggerTypeLabel needs a TFunction).
 *
 * Keep in sync with _TRIGGER_LABELS in
 * src/backend/src/routes/workflows_routes.py.
 */
export const TRIGGER_LABELS: Record<string, string> = {
  for_subscribe: 'When a user subscribes',
  on_subscribe: 'After a subscription is created',
  for_request_access: 'When a user requests access',
  on_request_access: 'After an access request is submitted',
  for_request_review: 'When a user requests review',
  on_request_review: 'After a review request is submitted',
  for_request_publish: 'When a user requests publish',
  on_request_publish: 'After a publish request is submitted',
  on_request_deploy: 'After a deploy request is submitted',
  for_request_certify: 'When a user requests certification',
  on_request_certify: 'After a certification request is submitted',
  for_request_status_change: 'When a user requests status change',
  on_request_status_change: 'After a status change request is submitted',
  on_request_definition_change: 'After a definition change request is submitted',
  for_approval_response: 'Approval response dialog',
  before_create: 'Before entity is created (validation)',
  before_update: 'Before entity is updated (validation)',
  before_status_change: 'Before status changes (validation)',
  before_publish: 'Before entity is published (gate)',
  on_create: 'After entity is created',
  on_update: 'After entity is updated',
  on_delete: 'After entity is deleted',
  on_status_change: 'After status changes',
  on_publish: 'After entity is published',
  on_unpublish: 'After entity is unpublished',
  on_revoke: 'After access is revoked',
  on_expiring: 'When access is about to expire',
  on_first_access: 'First time a user accesses (consent)',
  on_unsubscribe: 'After a user unsubscribes',
  on_job_success: 'After a background job succeeds',
  on_job_failure: 'After a background job fails',
  scheduled: 'On a schedule (cron)',
  // Fallback labels for enum members not in the user-approved table.
  manual: 'Manually triggered',
  on_certify: 'After entity is certified',
  on_decertify: 'After entity is decertified',
};

/**
 * Get the user-facing label for a trigger value. Doesn't require i18n —
 * uses the canonical TRIGGER_LABELS table that mirrors the backend
 * trigger-types endpoint. Falls back to a Title-Cased version of the raw
 * value if not found (handles future enum members gracefully).
 */
export function getTriggerLabel(value: string): string {
  return TRIGGER_LABELS[value] ?? formatFallback(value);
}

/**
 * Required feature permission per wizard trigger type.
 *
 * TEMPORARY: this mirrors the backend WIZARD_PERMISSION_DISPATCH constant
 * defined in src/backend/src/routes/workflows_routes.py. Once the backend
 * extends GET /api/workflows/trigger-types to expose `required_permission`
 * per row (planned follow-up to the dispatch PR), replace this constant
 * with reads from that endpoint response. KEEP IN SYNC with the backend
 * table until then.
 *
 * `null` = authenticated-only (no feature permission required).
 */
export const TRIGGER_REQUIRED_PERMISSION: Record<string, { feature: string; level: string } | null> = {
  for_request_access:        { feature: 'access-grants',  level: 'Read-only' },
  for_subscribe:             { feature: 'data-products',  level: 'Read-only' },
  for_request_review:        { feature: 'data-contracts', level: 'Read-only' },
  for_request_publish:       { feature: 'data-products',  level: 'Read/Write' },
  for_request_certify:       { feature: 'data-contracts', level: 'Read/Write' },
  for_request_status_change: { feature: 'data-products',  level: 'Read/Write' },
  on_first_access:           null,
  for_approval_response:     { feature: 'settings',       level: 'Read-only' },
};

/**
 * Helper for component use. Returns the required permission for a wizard
 * trigger, or null if the trigger has no requirement (authenticated-only)
 * or is not in the dispatch table.
 */
export function getRequiredPermission(
  triggerValue: string,
): { feature: string; level: string } | null {
  return TRIGGER_REQUIRED_PERMISSION[triggerValue] ?? null;
}

/**
 * Get a human-readable label for an entity type.
 */
export function getEntityTypeLabel(type: EntityType, t: TFunction): string {
  return t(`common:workflows.entityTypes.${type}`, { defaultValue: formatFallback(type) });
}

/**
 * Get a human-readable label for a step type.
 */
export function getStepTypeLabel(type: StepType, t: TFunction): string {
  return t(`common:workflows.stepTypes.${type}`, { defaultValue: formatFallback(type) });
}

/**
 * Get a formatted trigger display string including entity types.
 * Example: "On Create (Table, View)"
 */
export function getTriggerDisplay(
  trigger: { type: TriggerType; entity_types: EntityType[] },
  t: TFunction
): string {
  const typeLabel = getTriggerTypeLabel(trigger.type, t);
  
  if (!trigger.entity_types || trigger.entity_types.length === 0) {
    return typeLabel;
  }
  
  const entityLabels = trigger.entity_types
    .map(et => getEntityTypeLabel(et, t))
    .join(', ');
  
  return `${typeLabel} (${entityLabels})`;
}

/**
 * Format a snake_case or kebab-case string as a fallback label.
 * Example: "on_request_review" -> "On Request Review"
 */
function formatFallback(value: string): string {
  return value
    .replace(/[_-]/g, ' ')
    .replace(/\b\w/g, char => char.toUpperCase());
}

/**
 * All trigger types for use in selectors/dropdowns.
 */
export const ALL_TRIGGER_TYPES: TriggerType[] = [
  'on_create',
  'on_update',
  'on_delete',
  'on_status_change',
  'scheduled',
  'manual',
  'before_create',
  'before_update',
  'before_status_change',
  'before_publish',
  'on_request_review',
  'on_request_access',
  'on_request_publish',
  'on_request_deploy',
  'on_request_status_change',
  'on_request_definition_change',
  'on_request_certify',
  'on_certify',
  'on_decertify',
  'on_job_success',
  'on_job_failure',
  'on_subscribe',
  'on_unsubscribe',
  'on_publish',
  'on_unpublish',
  'on_expiring',
  'on_revoke',
  // User session triggers
  'on_first_access',
  // App-known UI actions (approval workflows, 1:1 match with ON_*)
  'for_approval_response',
  'for_subscribe',
  'for_request_review',
  'for_request_access',
  'for_request_publish',
  'for_request_certify',
  'for_request_status_change',
];

/**
 * All entity types for use in selectors/dropdowns.
 */
export const ALL_ENTITY_TYPES: EntityType[] = [
  'catalog',
  'schema',
  'table',
  'view',
  'data_contract',
  'data_product',
  'domain',
  'project',
  'access_grant',
  'role',
  'data_asset_review',
  'job',
  'subscription',
  'user',
  'ontology_concept',
  'ontology_collection',
  'concept_changeset',
  'metric_view',
  'metadata_generation_run',
];

/**
 * Maps workflow trigger EntityType values to the backend ApprovalEntity key
 * used in `approval_privileges`. Only entity types that have a corresponding
 * approval privilege are listed here; types that are absent (e.g. 'table',
 * 'catalog') do not carry approval semantics and are not filtered.
 */
export const ENTITY_TYPE_TO_APPROVAL_ENTITY: Partial<Record<EntityType, string>> = {
  data_contract: 'CONTRACTS',
  data_product: 'PRODUCTS',
  domain: 'DOMAINS',
  data_asset_review: 'ASSET_REVIEWS',
  metadata_generation_run: 'ASSET_REVIEWS',
};

/**
 * Given the workflow's entity types, returns an approval-entity key set
 * representing the intersection of required privileges. Returns null when
 * no entity type maps to an approval privilege (all-roles case).
 */
export function getApprovalEntityKeys(entityTypes: EntityType[]): string[] | null {
  const keys = entityTypes
    .map(et => ENTITY_TYPE_TO_APPROVAL_ENTITY[et])
    .filter((k): k is string => k !== undefined);
  return keys.length > 0 ? keys : null;
}

/**
 * All step types for use in selectors/dropdowns.
 */
export const ALL_STEP_TYPES: StepType[] = [
  'validation',
  'approval',
  'notification',
  'assign_tag',
  'remove_tag',
  'conditional',
  'script',
  'pass',
  'fail',
  'policy_check',
  'delivery',
  'create_asset_review',
  'webhook',
  'user_action',
  'entity_action',
  'legal_document',
  'acknowledgement_checklist',
  'co_signers',
  'persist_agreement',
  'generate_pdf',
  'deliver',
  'grant_permissions',
  'evaluate_asset_maturity',
  'on_behalf_of',
];

/**
 * Maps each trigger type to the entity types it is wired to fire for in the backend.
 * Used to warn users when they configure a workflow with an unwired combination.
 *
 * Updated for issue #200 — reflects all wired triggers as of this commit.
 */
export const SUPPORTED_TRIGGER_ENTITY_MAP: Record<string, string[]> = {
  // CRUD triggers
  on_create: ['catalog', 'schema', 'table', 'data_contract', 'data_product', 'domain'],
  on_update: ['data_contract', 'data_product', 'domain'],
  on_delete: ['data_contract', 'data_product', 'domain'],
  before_create: ['catalog', 'schema', 'table'],
  before_update: ['data_contract'],
  // Status & lifecycle
  before_status_change: ['data_contract', 'data_product'],
  before_publish: ['data_contract', 'data_product'],
  on_status_change: ['data_contract', 'data_product', 'data_asset_review', 'ontology_concept'],
  on_publish: ['data_contract', 'data_product'],
  on_unpublish: ['data_contract', 'data_product'],
  // Certification
  on_request_certify: ['data_contract', 'data_product'],
  on_certify: ['data_contract', 'data_product'],
  on_decertify: ['data_contract', 'data_product'],
  // Request triggers
  on_request_review: ['data_contract', 'data_product', 'data_asset_review', 'metadata_generation_run', 'authority_relation'],
  on_request_access: ['access_grant', 'role', 'project'],
  on_request_publish: ['data_contract', 'data_product'],
  on_request_deploy: ['data_contract'],
  // Metric view definition change requests (#1124)
  on_request_definition_change: ['metric_view'],
  // Concept curation: single-concept review ping-pong. concept_changeset (bulk-
  // upload gate) is NOT selectable — Scenario D (2026-08-18) disabled the gate; all
  // file uploads land as Draft and follow per-concept review. Kept in the
  // EntityType union / ALL_ENTITY_TYPES so existing data + labels still resolve.
  on_request_status_change: ['data_product', 'data_contract', 'ontology_concept'],
  // Job triggers
  on_job_success: ['job'],
  on_job_failure: ['job'],
  // Subscription triggers
  on_subscribe: ['subscription'],
  on_unsubscribe: ['subscription'],
  // Access lifecycle
  on_expiring: ['access_grant'],
  on_revoke: ['access_grant'],
  // Wizard (user-action-triggered) variants — PR #353
  // These triggers fire on user action (button click), not platform event,
  // and the workflow runs *before* the underlying record is created. Entity
  // types reflect the contexts from which the action can be invoked today.
  for_subscribe: ['data_product'],
  for_request_access: ['data_product', 'access_grant'],
  for_request_review: ['data_product', 'data_contract', 'data_asset_review', 'metadata_generation_run'],
  for_request_publish: ['data_product', 'data_contract'],
  for_request_certify: ['data_product', 'data_contract'],
  // Concept review gate: `ontology_concept` lets an approval wizard be authored
  // in the designer for the concept draft->under_review submit (mirrors the
  // process gate on_request_status_change, which already lists it). The wizard
  // runs BEFORE submit; the process gate holds the concept AFTER submit.
  for_request_status_change: ['data_product', 'ontology_concept'],
  // User session triggers — fire on app mount for terms-of-use / disclaimers
  on_first_access: ['user'],
  // Manual/scheduled — always supported (no entity dependency)
  scheduled: [],
  manual: [],
};

/**
 * Check if a trigger-entity combination is wired in the backend.
 * Returns true if supported, false if the combination will silently do nothing.
 */
export function isTriggerEntitySupported(triggerType: string, entityType: string): boolean {
  const supported = SUPPORTED_TRIGGER_ENTITY_MAP[triggerType];
  if (!supported) return false;
  // Empty array means all entities are valid (scheduled, manual)
  if (supported.length === 0) return true;
  return supported.includes(entityType);
}

/**
 * Entity types that carry concept-curation semantics. A trigger whose
 * entity_types include any of these can drive concept workflows (review
 * ping-pong, changeset gate). Used to surface a subtle "supports concepts"
 * hint in the trigger picker.
 */
export const CONCEPT_ENTITY_TYPES = ['ontology_concept', 'ontology_collection', 'concept_changeset'];

export function triggerSupportsConcepts(entityTypes: string[] | undefined): boolean {
  if (!entityTypes) return false;
  return entityTypes.some((et) => CONCEPT_ENTITY_TYPES.includes(et));
}

/**
 * Valid lifecycle statuses per entity type — powers the From/To Status
 * dropdowns on status-change triggers so authors pick real statuses instead of
 * typing free text. Ordered by lifecycle progression. An entity type absent
 * here has no known status vocabulary; callers fall back to a free-text input.
 */
export const ENTITY_STATUS_VALUES: Record<string, string[]> = {
  ontology_concept: [
    'draft', 'under_review', 'approved', 'published', 'certified', 'deprecated', 'archived',
  ],
  ontology_collection: [
    'draft', 'under_review', 'approved', 'published', 'certified', 'deprecated', 'archived',
  ],
  data_product: [
    'draft', 'sandbox', 'proposed', 'under_review', 'approved', 'active', 'deprecated', 'retired',
  ],
  data_contract: ['draft', 'proposed', 'active', 'deprecated', 'retired'],
};

/**
 * Union of valid statuses across the given entity types (deduped, first-seen
 * order). Empty array = no known vocabulary (caller should allow free text).
 *
 * `lifecycleStages` (entity type -> the stage keys of its Lifecycle Stage
 * Groups, from the API) replaces the seeded statuses of products, contracts
 * and assets, so custom stages can be picked too.
 */
export function statusValuesForEntities(
  entityTypes: string[] | undefined,
  lifecycleStages: Record<string, string[]> = {},
): string[] {
  if (!entityTypes || entityTypes.length === 0) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const et of entityTypes) {
    const values = lifecycleStages[et]?.length ? lifecycleStages[et] : ENTITY_STATUS_VALUES[et];
    for (const s of values ?? []) {
      if (!seen.has(s)) {
        seen.add(s);
        out.push(s);
      }
    }
  }
  return out;
}

/** Entity type -> the stage keys of its Lifecycle Stage Groups (deduped, in stage order). */
export function stageKeysByEntityType(
  groups: { entity_type: string; stages: { key: string; order: number }[] }[],
): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const group of groups) {
    const keys = (out[group.entity_type] ??= []);
    for (const stage of [...group.stages].sort((a, b) => a.order - b.order)) {
      if (!keys.includes(stage.key)) keys.push(stage.key);
    }
  }
  return out;
}

/**
 * Special recipient values that are not role UUIDs.
 */
export const SPECIAL_RECIPIENTS: Record<string, string> = {
  'requester': 'Requester',
  'owner': 'Owner',
  'domain_owners': 'Domain Owners',
  'project_owners': 'Project Owners',
  'data_stewards': 'Data Stewards',
  'admins': 'Administrators',
};

/**
 * Resolve an approver/recipient identifier to a display name.
 *
 * Handles three identifier shapes:
 *  - special keys (`requester`, `owner`, `admins`, …) → human label
 *  - `business:<uuid>` → business role name (with " (business role)" suffix)
 *  - bare UUID / `business:<uuid>` lookup in `rolesMap` (the workflow designer's
 *    flat map populated from `/api/workflows/roles`, which already namespaces
 *    business role IDs with the `business:` prefix on the backend)
 *
 * The optional `businessRolesMap` is a fallback for call sites that hold a map
 * keyed by raw business role UUIDs (e.g., loaded from `/api/business-roles`
 * directly). It lets the same helper resolve a `business:<uuid>` value even
 * when the unified `rolesMap` is not available.
 */
export function resolveRecipientDisplay(
  value: string | undefined,
  rolesMap: Record<string, string>,
  businessRolesMap?: Record<string, string>
): string {
  if (!value) return 'Not configured';

  // Check special values first
  if (value in SPECIAL_RECIPIENTS) {
    return SPECIAL_RECIPIENTS[value];
  }

  // Check the unified rolesMap (which already includes `business:<uuid>` keys
  // when populated from /api/workflows/roles)
  if (value in rolesMap) {
    return rolesMap[value];
  }

  // Explicit business: prefix handling — works even if only a flat
  // businessRolesMap (keyed by raw UUID) was provided.
  if (value.startsWith('business:')) {
    const uuid = value.slice('business:'.length);
    const name = businessRolesMap?.[uuid];
    if (name) return `${name} (business role)`;
    return value;
  }

  // Fallback: the raw value (an email, a legacy role name, a list), with the ids a
  // group principal is stored with left out (``group:<name>;id=..``, #1789)
  return value.includes(GROUP_PRINCIPAL_PREFIX)
    ? value.split(',').map((segment) => {
        const trimmed = segment.trim();
        return trimmed.startsWith(GROUP_PRINCIPAL_PREFIX)
          ? segment.replace(trimmed, workflowPrincipalLabel(trimmed))
          : segment;
      }).join(',')
    : value;
}

