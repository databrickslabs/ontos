/**
 * Coded Authority Resolution errors map to translated text; unknown codes keep the server message.
 */
import { describe, it, expect } from 'vitest';
import i18n from '@/i18n/config';
import { authorityErrorMessage } from './authority-errors';

const t = (key: string, options?: any) => i18n.t(key, { ns: 'authority-resolution', ...options }) as string;

describe('authorityErrorMessage', () => {
  it('maps the 409 codes to their translated text', () => {
    expect(authorityErrorMessage(t, 'raw', 'authority_immutable')).toBe(i18n.t('authority-resolution:errors.immutable'));
    expect(authorityErrorMessage(t, 'raw', 'authority_has_history')).toBe(i18n.t('authority-resolution:errors.hasHistory'));
    expect(authorityErrorMessage(t, 'raw', 'authority_duplicate_version', { version: '2.0.0' }))
      .toContain('2.0.0');
  });

  it('maps every status conflict reason and never shows the raw text for a known reason', () => {
    for (const reason of [
      'no_enabled_checks', 'not_measured', 'dna_stale', 'ceiling_exceeded',
      'affirmations_missing', 'affirmations_stale', 'policy_changed', 'transition_not_allowed',
    ]) {
      const text = authorityErrorMessage(t, 'server text', 'authority_status_conflict', { reason });
      expect(text).toBe(i18n.t(`authority-resolution:errors.statusConflict.${reason}`));
      expect(text).not.toBe('server text');
    }
  });

  it('lists the missing functions of an activation refused for three functions', () => {
    const text = authorityErrorMessage(t, 'server text', 'authority_status_conflict',
      { reason: 'functions_missing', missing_functions: ['technical', 'governance'] });
    expect(text).toContain('technical');
    expect(text).toContain('governance');
    expect(text).not.toBe('server text');
  });

  it('maps the cron codes of the recompute schedule to translated text', () => {
    const invalid = authorityErrorMessage(t, 'server text', 'cron_field_count');
    expect(invalid).toBe(i18n.t('authority-resolution:schedule.errors.invalid'));
    expect(authorityErrorMessage(t, 'server text', 'cron_interval_too_short'))
      .toBe(i18n.t('authority-resolution:schedule.errors.tooShort'));
    expect(authorityErrorMessage(t, 'server text', 'cron_no_upcoming_runs'))
      .toBe(i18n.t('authority-resolution:schedule.errors.noUpcoming'));
  });

  it('maps the ADM schema and evidence slice codes to their translated text', () => {
    for (const code of [
      'adm_schema_not_configured', 'adm_nonconformant', 'adm_query_failed', 'adm_query_timeout',
      'adm_no_warehouse', 'adm_schema_invalid', 'adm_schema_not_found', 'adm_warehouse_unavailable', 'evidence_slice_empty', 'evidence_slice_invalid',
    ]) {
      const text = authorityErrorMessage(t, 'server text', code);
      expect(text).not.toBe('server text');
      expect(text).toBe(i18n.t(`authority-resolution:adm.errors.${ {
        adm_schema_not_configured: 'notConfigured', adm_nonconformant: 'nonconformant',
        adm_query_failed: 'queryFailed', adm_query_timeout: 'queryTimeout', adm_no_warehouse: 'noWarehouse',
        adm_schema_invalid: 'schemaInvalid', adm_schema_not_found: 'notFound', adm_warehouse_unavailable: 'warehouseUnavailable', evidence_slice_empty: 'evidenceSliceEmpty', evidence_slice_invalid: 'evidenceSliceInvalid',
      }[code] }`));
    }
  });

  it('maps a second affirmation by the same person to translated text', () => {
    const text = authorityErrorMessage(t, 'raw', 'authority_duplicate_affirmer');
    expect(text).toBe(i18n.t('authority-resolution:errors.duplicateAffirmer'));
    expect(text).not.toBe('raw');
  });

  it('falls back to the server message for an unknown status reason or code', () => {
    expect(authorityErrorMessage(t, 'server text', 'authority_status_conflict', { reason: 'new_reason' })).toBe('server text');
    expect(authorityErrorMessage(t, 'server text', 'authority_invalid')).toBe('server text');
    expect(authorityErrorMessage(t, 'server text', null)).toBe('server text');
  });

  it('uses the generic text when there is neither a code nor a message', () => {
    expect(authorityErrorMessage(t, null, null)).toBe(i18n.t('authority-resolution:errors.generic'));
  });
});
