/**
 * The import messages of an ODPS file: an apiVersion Ontos doesn't support, and the fields of
 * a newer version in an older document, which Ontos keeps but doesn't export.
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { importItemLine } from './import-item-text';

const params = { apiVersion: 'v1.0.0', fields: 'context, synonyms', latestVersion: 'v1.1.0' };

describe('the import messages of an ODPS file', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('translates the fields a version does not export', async () => {
    await i18n.changeLanguage('pt');

    expect(importItemLine({
      index: 0, name: 'Orders', status: 'created', entity_id: 'p1',
      message: 'Kept, but ...', code: 'odps_fields_not_exported', params,
    }, i18n.t)).toBe(
      '• Orders: Importado. O Ontos mantém context, synonyms, mas não fazem parte do ODPS '
      + 'v1.0.0, por isso a exportação omite-os. Defina o apiVersion como v1.1.0 no ficheiro '
      + 'para os exportar.');
  });

  it('translates an unsupported apiVersion', async () => {
    await i18n.changeLanguage('de');

    expect(importItemLine({
      index: 0, name: 'Orders', status: 'failed', message: 'apiVersion v9 ...',
      code: 'odps_api_version_unsupported', params: { apiVersion: 'v9.9.9' },
    }, i18n.t)).toBe(
      '• Orders: Nicht importiert: Die ODPS-apiVersion v9.9.9 wird nicht unterstützt '
      + '(verwenden Sie v1.0.0 oder v1.1.0).');
  });

  it('has both messages in every language', async () => {
    for (const lng of ['en', 'pt', 'de', 'fr', 'es', 'it', 'nl', 'ja']) {
      await i18n.changeLanguage(lng);
      for (const code of ['odps_api_version_unsupported', 'odps_fields_not_exported']) {
        expect(i18n.exists(`common:importItem.${code}`)).toBe(true);
      }
    }
  });
});
