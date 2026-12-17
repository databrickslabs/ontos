/**
 * The import note of an older ODCS document with fields of a newer version
 * (context, semanticType, vector/map), which Ontos keeps but doesn't export.
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { importItemLine, reportedImportItems } from './import-item-text';

const params = { apiVersion: 'v3.0.2', fields: 'context, semanticType', latestVersion: 'v3.2.0' };

describe('the import note of fields a version does not export', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('is listed and translated with its fields and versions', async () => {
    await i18n.changeLanguage('de');
    const item = {
      index: 0, name: 'Legacy', status: 'created' as const, entity_id: 'c1',
      message: 'Kept, but left out ...', code: 'odcs_fields_not_exported', params,
    };

    expect(reportedImportItems({
      created: 1, skipped: 0, failed: 0, total: 1, items: [item], created_ids: ['c1'],
    } as any)).toEqual([item]);
    expect(importItemLine(item, i18n.t)).toBe(
      '• Legacy: Importiert. Ontos behält context, semanticType, aber diese Felder gehören '
      + 'nicht zu ODCS v3.0.2, daher lässt der Export sie weg. Aktualisieren Sie den Vertrag '
      + 'auf v3.2.0, um sie zu exportieren.');
  });

  it('is translated after a lifecycle note of the same item', async () => {
    await i18n.changeLanguage('de');

    expect(importItemLine({
      index: 0, name: 'Legacy', status: 'created', message: 'both',
      code: 'imported_status_mapped', params: { status: 'production', mappedTo: 'draft' },
      notes: [{ code: 'odcs_fields_not_exported', params, message: 'Kept, but ...' }],
    }, i18n.t)).toBe(
      "• Legacy: 'production' ist kein Lebenszyklus-Status und wurde daher als 'draft' "
      + 'importiert. Importiert. Ontos behält context, semanticType, aber diese Felder '
      + 'gehören nicht zu ODCS v3.0.2, daher lässt der Export sie weg. Aktualisieren Sie '
      + 'den Vertrag auf v3.2.0, um sie zu exportieren.');
  });
});
