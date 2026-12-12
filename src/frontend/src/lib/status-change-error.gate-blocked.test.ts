/**
 * A creation or an update refused by a blocking gate (before_create /
 * before_update, #1158) shows the failing step's reason, translated, from the
 * coded `create_blocked` / `update_blocked` error the API sends.
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { apiErrorOf, statusChangeErrorText } from './status-change-error';

const blocked = (code: string, params: Record<string, unknown>) =>
  apiErrorOf(
    { detail: { code, message: 'Update blocked by workflow: PII gate: Column x is not allowed', params } },
    'Update failed',
  );

describe('statusChangeErrorText for before_update and before_create gates', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('shows the update reasons in English', () => {
    expect(statusChangeErrorText(
      blocked('update_blocked', {
        reasons: [{ workflow: 'PII gate', text: 'Column x is not allowed' }],
      }),
      i18n.t, 'data-contracts',
    )).toBe('Update blocked by a workflow: PII gate: Column x is not allowed');
  });

  it('translates a coded reason of the gate', async () => {
    await i18n.changeLanguage('de');
    expect(statusChangeErrorText(
      blocked('update_blocked', {
        reasons: [{ workflow: 'Freigabe', text: 'waiting for approval (approve)',
          code: 'waiting_for_approval', params: { step: 'approve' } }],
      }),
      i18n.t, 'data-contracts',
    )).toBe(
      'Die Aktualisierung wurde von einem Workflow blockiert: Freigabe: wartet auf Genehmigung (approve)',
    );
  });

  it('says the creation was blocked when a creation gate refused it', () => {
    expect(statusChangeErrorText(
      blocked('create_blocked', { reasons: [] }), i18n.t, 'data-contracts',
    )).toBe('Creation blocked by a workflow: the workflow validation failed');
  });
});
