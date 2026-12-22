/**
 * Maps the coded Authority Resolution errors (`detail: {code, message, params}`)
 * to translated text. Unknown codes fall back to the server message.
 */
type Translate = (key: string, options?: any) => string;

// Reasons of a 409 authority_status_conflict (params.reason).
export const STATUS_CONFLICT_REASONS = [
  'no_enabled_checks',
  'not_measured',
  'dna_stale',
  'ceiling_exceeded',
  'affirmations_missing',
  'affirmations_stale',
  'functions_missing',
  'policy_changed',
  'transition_not_allowed',
] as const;

export function authorityErrorMessage(
  t: Translate,
  error: string | null | undefined,
  code?: string | null,
  params?: Record<string, unknown> | null,
): string {
  const fallback = error || t('errors.generic');
  switch (code) {
    case 'authority_immutable':
      return t('errors.immutable');
    case 'authority_has_history':
      return t('errors.hasHistory');
    case 'authority_duplicate_version':
      return t('errors.duplicateVersion', { version: String(params?.version ?? '') });
    case 'authority_invalid_version':
      return t('errors.invalidVersion');
    case 'authority_self_affirmation':
      return t('errors.selfAffirmation');
    case 'authority_policy_author_sod':
      return t('errors.policyAuthorSoD');
    case 'authority_duplicate_affirmer':
      return t('errors.duplicateAffirmer');
    case 'authority_permission_denied':
      return t('errors.permissionDenied');
    case 'adm_schema_not_configured':
      return t('adm.errors.notConfigured');
    case 'adm_nonconformant':
      return t('adm.errors.nonconformant');
    case 'adm_query_failed':
      return t('adm.errors.queryFailed');
    case 'adm_query_timeout':
      return t('adm.errors.queryTimeout');
    case 'adm_no_warehouse':
      return t('adm.errors.noWarehouse');
    case 'adm_schema_invalid':
      return t('adm.errors.schemaInvalid');
    case 'adm_schema_not_found':
      return t('adm.errors.notFound');
    case 'adm_warehouse_unavailable':
      return t('adm.errors.warehouseUnavailable');
    case 'cron_invalid':
    case 'cron_invalid_field':
    case 'cron_field_count':
    case 'cron_seconds_not_zero':
    case 'cron_unsupported_character':
    case 'cron_day_fields_conflict':
      return t('schedule.errors.invalid');
    case 'cron_interval_too_short':
      return t('schedule.errors.tooShort');
    case 'cron_no_upcoming_runs':
      return t('schedule.errors.noUpcoming');
    case 'evidence_slice_empty':
      return t('adm.errors.evidenceSliceEmpty');
    case 'evidence_slice_invalid':
      return t('adm.errors.evidenceSliceInvalid');
    case 'authority_policy_in_use':
      return t('policy.errors.inUse', { names: Array.isArray(params?.cited_by) ? params.cited_by.join(', ') : '' });
    case 'authority_policy_not_found':
      return t('policy.errors.notFound');
    case 'authority_policy_conflict':
      return t('policy.errors.conflict', { field: typeof params?.field === 'string' ? params.field : 'key or version' });
    case 'authority_policy_invalid':
      return t('policy.errors.invalid', { field: typeof params?.field === 'string' ? params.field : 'a field' });
    case 'authority_status_conflict': {
      const reason = typeof params?.reason === 'string' ? params.reason : '';
      if (reason === 'functions_missing') {
        const missing = Array.isArray(params?.missing_functions) ? params.missing_functions : [];
        const functions = missing.map((f) => t(`details.functionNames.${String(f)}`)).join(', ');
        return t('errors.statusConflict.functions_missing', { functions });
      }
      return (STATUS_CONFLICT_REASONS as readonly string[]).includes(reason)
        ? t(`errors.statusConflict.${reason}`)
        : fallback;
    }
    default:
      return fallback;
  }
}
