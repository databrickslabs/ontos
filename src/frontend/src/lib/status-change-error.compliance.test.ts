/**
 * Re-activating a product deprecated while published runs the publish compliance
 * check (#731): change-status answers `compliance_incomplete` with the missing
 * fields, shown in the user's language like the publish refusal.
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { apiErrorOf, statusChangeErrorText } from './status-change-error';

const refused = (missing: string, action = 'reactivate') => apiErrorOf({
  detail: {
    code: 'compliance_incomplete',
    message: 'Cannot reactivate the product: required compliance fields are incomplete.',
    params: { missing, action },
  },
}, 'Status change failed');

describe('statusChangeErrorText for compliance_incomplete', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('names the missing compliance fields of a re-activation', () => {
    expect(statusChangeErrorText(refused('Retention period, Owner'), i18n.t, 'data-products')).toBe(
      'Cannot reactivate the product: required compliance fields are missing: Retention period, Owner.',
    );
  });

  it('says publish for a publish refusal', () => {
    expect(statusChangeErrorText(refused('Owner', 'publish'), i18n.t, 'data-products')).toBe(
      'Cannot publish: required compliance fields are missing: Owner.',
    );
  });

  it('is shown in the user language', async () => {
    await i18n.changeLanguage('de');
    const text = statusChangeErrorText(refused('Retention period'), i18n.t, 'data-products');
    expect(text).toContain('Retention period');
    expect(text).toBe('Das Produkt kann nicht reaktiviert werden: Pflichtfelder der Compliance fehlen: Retention period.');
  });

  it('says contract for the refusals of a data contract (#2157)', async () => {
    expect(statusChangeErrorText(refused('Intended usage'), i18n.t, 'data-contracts')).toBe(
      'Cannot reactivate the contract: required compliance fields are missing: Intended usage.',
    );
    const publish = refused('Intended usage', 'publish');
    expect(statusChangeErrorText(publish, i18n.t, 'data-contracts')).toBe(
      'Cannot publish: required compliance fields are missing: Intended usage.',
    );
    await i18n.changeLanguage('pt');
    expect(statusChangeErrorText(refused('Uso previsto'), i18n.t, 'data-contracts')).toBe(
      'Não é possível reativar o contrato: faltam campos de conformidade obrigatórios: '
        + 'Uso previsto.',
    );
  });
});
