import type { TFunction } from 'i18next';
import type { BatchImportResult, ImportItemResult } from '@/types/import-results';
import { ODCS_API_VERSION_UNSUPPORTED } from '@/lib/odcs-api-version-error';

/** Codes of the lifecycle import messages (`common:deprecation.import.<code>`). */
const IMPORT_CODES = new Set([
  'imported_date_invalid',
  'replacement_is_self',
  'replacement_leads_back',
  'imported_replacement_dropped',
  'imported_replacement_leads_back',
  'imported_status_mapped',
  'imported_legacy_status',
  'imported_certified_as_active',
  'imported_lifecycle_group_unknown',
]);

/** Codes of status checks an import can fail, with the keys the status change dialogs use. */
const STATUS_CODE_KEYS: Record<string, string> = {
  certified_is_not_a_status: 'workflow-gates:certifiedIsNotAStatus',
};

/** Codes of the reasons a delivery failed (`common:importDelivery.reason.<code>`). */
const DELIVERY_CODES = new Set([
  'delivery_git_unavailable',
  'delivery_git_write_failed',
  'delivery_entity_not_found',
  'delivery_failed',
]);

/** Codes of the per-item batch import messages (`common:importItem.<code>`). */
const ITEM_CODES = new Set([
  'duplicate_id',
  'id_not_adoptable',
  'entity_not_mapping',
  'file_unparseable',
  'file_not_utf8',
  'odcs_fields_not_exported',
  // Compliance template values an ODPS import didn't write (count / referenceIds / maxKeys, maxKb)
  'compliance_values_unmatched',
  'compliance_values_not_owner',
  'compliance_values_no_permission',
  'compliance_values_too_large',
  'compliance_values_not_stored',
  // Unmatched values an ODCS import didn't keep: over the cap together (count, maxKeys, maxKb)
  'compliance_values_unmatched_too_large',
]);

/**
 * Codes whose sentence depends on an entity kind, with the param naming it
 * (`common:importItem.<code>.<kind>`).
 */
const KIND_CODE_PARAMS: Record<string, string> = {
  import_failed: 'expectedKind',
  wrong_entity_kind: 'kind',
  not_recognized: 'expectedKind',
  file_empty: 'expectedKind',
};

const ENTITY_KINDS = new Set(['DataProduct', 'DataContract']);

const ITEM_STATUSES = new Set(['created', 'skipped', 'failed']);

/** The key of an item's coded batch import message, or null for another code. */
function itemCodeKey(item: ImportItemResult): string | null {
  if (!item.code) return null;
  if (ITEM_CODES.has(item.code)) return `common:importItem.${item.code}`;
  const param = KIND_CODE_PARAMS[item.code];
  const kind = param ? item.params?.[param] : undefined;
  if (typeof kind === 'string' && ENTITY_KINDS.has(kind)) {
    return `common:importItem.${item.code}.${kind}`;
  }
  return null;
}

/** What an import report line names: the entity, else its id, else its file and position. */
function itemName(item: ImportItemResult): string {
  if (item.name || item.source_id) return (item.name || item.source_id) as string;
  return item.source_file ? `${item.source_file} (#${item.index})` : `#${item.index}`;
}

/** An item's English message, else its status, translated when it's a known one. */
function fallbackText(item: ImportItemResult, t: TFunction): string {
  if (item.message) return item.message;
  return ITEM_STATUSES.has(item.status)
    ? t(`common:importItem.status.${item.status}`, { defaultValue: item.status })
    : item.status;
}

/**
 * The items an import report lists: those not created, and created ones with a
 * note or whose delivery failed or is still queued.
 */
export function reportedImportItems(result: BatchImportResult): ImportItemResult[] {
  return result.items.filter(
    (i) => i.status !== 'created' || !!i.message || i.delivery?.status === 'failed'
      || i.delivery?.status === 'pending',
  );
}

/** Why a created item wasn't delivered, or null when it was (or nothing was to be). */
function deliveryText(item: ImportItemResult, t: TFunction): string | null {
  if (item.delivery?.status === 'pending') return t('common:importDeliveryOutbox.pending');
  if (item.delivery?.status !== 'failed') return null;
  const code = item.delivery.code && DELIVERY_CODES.has(item.delivery.code)
    ? item.delivery.code : 'delivery_failed';
  return t(`common:importDelivery.reason.${code}`, { ...(item.delivery.params ?? {}) });
}

/** One line of an import report, translated when the backend sent a known code. */
export function importItemLine(item: ImportItemResult, t: TFunction): string {
  const delivery = deliveryText(item, t);
  if (delivery && !item.message) {
    return `• ${itemName(item)}: ${delivery}`;
  }
  const line = noteLine(item, t);
  return delivery ? `${line} ${delivery}` : line;
}

function noteLine(item: ImportItemResult, t: TFunction): string {
  const name = itemName(item);
  const notes = item.notes ?? [];
  if (notes.length && item.code && (IMPORT_CODES.has(item.code) || ITEM_CODES.has(item.code))) {
    // Several notes: each one translated on its own (the message joins their English texts)
    const texts = [{ code: item.code, params: item.params, message: null }, ...notes]
      .map((note) => noteText(note, t))
      .filter((text): text is string => !!text);
    if (texts.length === notes.length + 1) return `• ${name}: ${texts.join(' ')}`;
  }
  const fallback = fallbackText(item, t);
  // Refused by a status check shared with the status change dialogs
  const statusKey = item.code ? STATUS_CODE_KEYS[item.code] : undefined;
  if (item.code === ODCS_API_VERSION_UNSUPPORTED) {
    // Refused for an apiVersion outside ODCS, as the create and edit dialogs explain it
    return `• ${name}: ${t('data-contracts:apiVersionErrors.unsupported', {
      apiVersion: String(item.params?.api_version ?? ''), defaultValue: fallback,
    })}`;
  }
  if (statusKey) {
    return `• ${name}: ${t(statusKey, { ...(item.params ?? {}), defaultValue: fallback })}`;
  }
  const itemKey = itemCodeKey(item);
  if (itemKey) {
    return `• ${name}: ${t(itemKey, { ...(item.params ?? {}), defaultValue: fallback })}`;
  }
  const text = item.code && IMPORT_CODES.has(item.code)
    ? t(`common:deprecation.import.${item.code}`, {
      ...(item.params ?? {}), defaultValue: fallback,
    })
    : fallback;
  return `• ${name}: ${text}`;
}

type ImportNote = NonNullable<ImportItemResult['notes']>[number];

function noteText(note: ImportNote, t: TFunction): string | null {
  if (note.code && ITEM_CODES.has(note.code)) {
    return t(`common:importItem.${note.code}`, {
      ...(note.params ?? {}), defaultValue: note.message ?? '',
    });
  }
  if (note.code && IMPORT_CODES.has(note.code)) {
    return t(`common:deprecation.import.${note.code}`, {
      ...(note.params ?? {}), defaultValue: note.message ?? '',
    });
  }
  return note.message ?? null;
}
