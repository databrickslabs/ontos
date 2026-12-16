import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { odcsUpgradeErrorText } from './odcs-upgrade-error';

describe('odcsUpgradeErrorText', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('says a coded refusal with its parameters in the UI language', async () => {
    await i18n.changeLanguage('fr');
    expect(odcsUpgradeErrorText({ detail: {
      code: 'odcs_upgrade_invalid', message: 'English',
      params: { targetVersion: 'v3.2.0', count: 2, firstError: "'nullCheck' is not one of [...]" },
    } }, i18n.t)).toBe("Rien n'a été créé : le contrat mis à niveau ne serait pas un document "
      + "ODCS v3.2.0 valide (2 erreurs). Première : 'nullCheck' is not one of [...]");
    expect(odcsUpgradeErrorText({ detail: {
      code: 'contract_not_found', params: { contractId: 'c1' } } }, i18n.t))
      .toBe("Le contrat n'existe plus.");
  });

  it('gives the generic message for anything else', () => {
    expect(odcsUpgradeErrorText({ detail: 'Failed to upgrade contract' }, i18n.t))
      .toBe('Failed to upgrade the contract.');
    expect(odcsUpgradeErrorText({ detail: { code: 'internal_error' } }, i18n.t))
      .toBe('Failed to upgrade the contract.');
    expect(odcsUpgradeErrorText(null, i18n.t)).toBe('Failed to upgrade the contract.');
  });
});
