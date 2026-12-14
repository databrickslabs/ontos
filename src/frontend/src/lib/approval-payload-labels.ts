import { lifecycleStatusLabel, type Translate } from './status-labels';

// Labels of the request details in the approval dialog. The request payload
// comes from the trigger (e.g. a status change request sends product_id,
// from_status, target_status, justification); known fields and the entity
// type are shown in the user's language, any other field as its humanised key.

const ENTITY_TYPE_FALLBACKS: Record<string, string> = {
  data_product: 'Data Product',
  data_contract: 'Data Contract',
  data_domain: 'Data Domain',
  data_asset_review: 'Data Asset Review',
  metadata_generation_run: 'Generation Run',
  access_grant: 'Access Grant',
  asset: 'Asset',
  ontology_concept: 'Concept',
  concept: 'Concept',
};

/** Payload fields whose value is a lifecycle status. */
const STATUS_FIELDS = new Set(['status', 'from_status', 'to_status', 'target_status', 'current_status']);

function humanize(text: string): string {
  return text
    .replace(/_/g, ' ')
    .split(' ')
    .filter(Boolean)
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
    .join(' ');
}

/** The entity type of the request, e.g. "Data Product". */
export function approvalEntityTypeLabel(entityType: string | undefined | null, t: Translate): string {
  if (!entityType) return t('workflows:approvalResponse.entityTypes.entity', { defaultValue: 'Entity' });
  const key = entityType.toLowerCase();
  return t(`workflows:approvalResponse.entityTypes.${key}`, {
    defaultValue: ENTITY_TYPE_FALLBACKS[key] ?? humanize(entityType),
  });
}

/** The label of a payload field, e.g. "Target status" for target_status. */
export function approvalFieldLabel(key: string, t: Translate): string {
  return t(`workflows:approvalResponse.fields.${key}`, {
    defaultValue: key.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase()),
  });
}

/** The value of a payload field as shown; statuses in the user's language. */
export function approvalFieldValue(
  key: string,
  val: unknown,
  entityType: string | undefined | null,
  t: Translate,
): string {
  if (STATUS_FIELDS.has(key) && typeof val === 'string') {
    return lifecycleStatusLabel(val, entityType, t);
  }
  if (Array.isArray(val)) return val.map(approvalListItem).join(', ');
  if (typeof val === 'object' && val !== null) return JSON.stringify(val);
  return String(val);
}

/**
 * One entry of a list value: an object by its name, e.g. an output port by
 * its table name (`fqn`), a principal as "value (type)"; else as JSON.
 */
function approvalListItem(item: unknown): string {
  if (typeof item !== 'object' || item === null) return String(item);
  const o = item as Record<string, unknown>;
  const name = [o.fqn, o.name, o.value, o.label, o.title, o.id].find((v) => typeof v === 'string' && v !== '');
  if (typeof name !== 'string') return JSON.stringify(item);
  return name === o.value && typeof o.type === 'string' && o.type ? `${name} (${o.type})` : name;
}

/** A payload value with nothing to show: empty string, list or object. */
export function isEmptyApprovalValue(val: unknown): boolean {
  if (val === null || val === undefined || val === '') return true;
  if (Array.isArray(val)) return val.length === 0;
  if (typeof val === 'object') return Object.keys(val as object).length === 0;
  return false;
}
