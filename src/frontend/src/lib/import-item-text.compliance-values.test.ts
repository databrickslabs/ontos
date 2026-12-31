/**
 * The import notes of compliance template values an ODPS import didn't write
 * (kept apart with the product, or dropped): listed and translated.
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { importItemLine, reportedImportItems } from './import-item-text';

const created = { index: 0, name: 'Orders', status: 'created' as const, entity_id: 'p1' };

describe('the import notes of compliance values', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('lists a created product with a note', () => {
    const item = {
      ...created, message: 'Imported, but ...', code: 'compliance_values_not_owner',
      params: { count: 2 },
    };
    expect(reportedImportItems({
      created: 1, skipped: 0, failed: 0, total: 1, items: [item], created_ids: ['p1'],
    } as any)).toEqual([item]);
  });

  it.each([
    ['compliance_values_unmatched', { count: 1, referenceIds: 'tier' },
      'Imported, but 1 compliance value was not written (tier): no field of the active '
      + "template takes it. It's kept with the product."],
    ['compliance_values_unmatched', { count: 2, referenceIds: 'tier, pii' },
      'Imported, but 2 compliance values were not written (tier, pii): no field of the '
      + "active template takes them. They're kept with the product."],
    ['compliance_values_not_owner', { count: 2 },
      "Imported, but its 2 compliance values were not written: only the product's owners or "
      + "an admin can fill them. They're kept with the product."],
    ['compliance_values_no_permission', { count: 1 },
      "Imported without its compliance value: you can't edit compliance values."],
    ['compliance_values_too_large', { maxKeys: 200, maxKb: 64 },
      'Imported without its compliance values: the entry is over the limit of 200 fields '
      + 'or 64 KB.'],
    ['compliance_values_not_stored', { count: 3 },
      'Imported, but its 3 compliance values could not be stored. The server logs have the '
      + 'details.'],
    ['compliance_values_unmatched_too_large', { count: 1, maxKeys: 200, maxKb: 64 },
      'Imported, but 1 compliance value was neither written nor kept: it is over the limit '
      + 'of 200 fields or 64 KB.'],
    ['compliance_values_unmatched_too_large', { count: 202, maxKeys: 200, maxKb: 64 },
      'Imported, but 202 compliance values were neither written nor kept: together they are '
      + 'over the limit of 200 fields or 64 KB.'],
  ])('translates %s', (code, params, text) => {
    expect(importItemLine({ ...created, message: 'fallback', code, params }, i18n.t))
      .toBe(`• Orders: ${text}`);
  });

  it('is translated in the user language, after a lifecycle note', async () => {
    await i18n.changeLanguage('pt');
    expect(importItemLine({
      ...created, message: 'both', code: 'imported_status_mapped',
      params: { status: 'production', mappedTo: 'draft' },
      notes: [{
        code: 'compliance_values_not_owner', params: { count: 1 }, message: 'Imported, but ...',
      }],
    }, i18n.t)).toContain(
      'Importado, mas seu valor de conformidade não foi gravado: só os proprietários do '
      + 'produto ou um administrador podem preenchê-lo. Ele é mantido com o produto.');
  });
});
