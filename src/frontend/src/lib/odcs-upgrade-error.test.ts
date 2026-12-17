import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { odcsUpgradeErrorText, odcsUpgradeWarningTexts } from './odcs-upgrade-error';

describe('odcsUpgradeErrorText', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('says a coded refusal with its parameters in the UI language', async () => {
    await i18n.changeLanguage('fr');
    expect(odcsUpgradeErrorText({ detail: {
      code: 'odcs_upgrade_invalid', message: 'English',
      params: { targetVersion: 'v3.2.0', count: 2, firstError: "'nullCheck' is not one of [...]" },
    } }, i18n.t)).toBe("Rien n'a été créé : la mise à niveau vers ODCS v3.2.0 ajouterait 2 "
      + "erreurs de schéma que le document actuel du contrat n'a pas. Première : "
      + "'nullCheck' is not one of [...]");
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
    // A counted refusal without a count
    expect(odcsUpgradeErrorText({ detail: {
      code: 'odcs_upgrade_invalid', params: { targetVersion: 'v3.2.0' } } }, i18n.t))
      .toBe('Failed to upgrade the contract.');
  });
});

describe('odcsUpgradeWarningTexts', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('says each known warning with its parameters in the UI language', async () => {
    await i18n.changeLanguage('de');
    expect(odcsUpgradeWarningTexts({ id: 'x', upgradeWarnings: [{
      code: 'odcs_upgrade_preexisting_errors', message: 'English',
      params: { targetVersion: 'v3.2.0', currentVersion: 'v3.1.0', count: 1, firstError: 'decimal' },
    }, { code: 'unknown_warning', params: {} }, null] }, i18n.t)).toEqual([
      'Der Vertrag hatte in seinem ODCS-v3.1.0-Dokument bereits 1 Schemafehler; der neue '
      + 'ODCS-v3.2.0-Entwurf übernimmt ihn. Beheben Sie ihn im Entwurf. Der Fehler: decimal',
    ]);
  });

  it('says one error in the singular and more in the plural', () => {
    const warning = (count: number) => ({ upgradeWarnings: [{
      code: 'odcs_upgrade_preexisting_errors',
      params: { targetVersion: 'v3.2.0', currentVersion: 'v3.1.0', count, firstError: 'x' },
    }] });
    expect(odcsUpgradeWarningTexts(warning(1), i18n.t)).toEqual([
      'The contract already had 1 schema error in its ODCS v3.1.0 document; the new ODCS '
      + 'v3.2.0 draft keeps it. Fix it in the draft. The error: x']);
    expect(odcsUpgradeWarningTexts(warning(21), i18n.t)).toEqual([
      'The contract already had 21 schema errors in its ODCS v3.1.0 document; the new ODCS '
      + 'v3.2.0 draft keeps them. Fix them in the draft. First: x']);
  });

  it('leaves out a counted warning without a count', () => {
    expect(odcsUpgradeWarningTexts({ upgradeWarnings: [{
      code: 'odcs_upgrade_preexisting_errors', params: { targetVersion: 'v3.2.0' } }] }, i18n.t))
      .toEqual([]);
  });

  it('gives none for an answer without warnings', () => {
    expect(odcsUpgradeWarningTexts({ id: 'x', upgradeWarnings: [] }, i18n.t)).toEqual([]);
    expect(odcsUpgradeWarningTexts({ id: 'x' }, i18n.t)).toEqual([]);
    expect(odcsUpgradeWarningTexts(null, i18n.t)).toEqual([]);
  });
});
