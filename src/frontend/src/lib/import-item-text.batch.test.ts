/**
 * Import report lines: the per-item reasons of a batch import, translated by code (#1123).
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import type { ImportItemResult } from '@/types/import-results';
import { importItemLine } from './import-item-text';

const item = (fields: Partial<ImportItemResult>): ImportItemResult => ({
  index: 0, name: 'Orders', status: 'skipped', ...fields,
});

describe('batch import item reasons', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('translates each code in the UI language', async () => {
    await i18n.changeLanguage('de');

    const line = (fields: Partial<ImportItemResult>) => importItemLine(item(fields), i18n.t);
    expect(line({ status: 'failed', message: 'Could not import this data product. See server logs for details.',
      code: 'import_failed', params: { expectedKind: 'DataProduct' } }))
      .toBe('• Orders: Dieses Datenprodukt konnte nicht importiert werden. Details stehen in den Server-Logs.');
    expect(line({ message: 'Skipped: this is an ODCS Data Contract ...',
      code: 'wrong_entity_kind', params: { kind: 'DataContract' } }))
      .toBe('• Orders: Übersprungen: Dies ist ein ODCS-Datenvertrag, kein Datenprodukt. '
        + 'Importieren Sie ihn auf der Seite „Datenverträge“.');
    expect(line({ message: 'Skipped: not a recognizable ODCS Data Contract ...',
      code: 'not_recognized', params: { expectedKind: 'DataContract' } }))
      .toBe('• Orders: Übersprungen: kein erkennbarer ODCS-Datenvertrag '
        + '(erwartet: kind DataContract oder ein Vertragsschema).');
    expect(line({ message: 'already present (same id)', code: 'duplicate_id' }))
      .toBe('• Orders: Übersprungen: bereits vorhanden (gleiche ID).');
    expect(line({ name: undefined, source_id: 'p-1', message: 'Supplied id cannot be adopted ...',
      code: 'id_not_adoptable' }))
      .toBe('• p-1: Übersprungen: Die ID aus der Datei kann nicht übernommen werden '
        + '(die Importoptionen oder eine vorhandene Entität verhindern es).');
    expect(line({ name: undefined, index: 3, status: 'failed', message: 'File contained no contract entities',
      code: 'file_empty', params: { expectedKind: 'DataContract' } }))
      .toBe('• #3: Die Datei enthält keine Verträge.');
    expect(line({ status: 'failed', message: 'Entity is not an object/mapping', code: 'entity_not_mapping' }))
      .toBe('• Orders: Nicht importiert: Der Eintrag ist kein Objekt.');
    expect(line({ name: undefined, source_file: 'broken.yaml', status: 'failed',
      message: 'Could not parse file.', code: 'file_unparseable' }))
      .toBe('• broken.yaml (#0): Die Datei konnte nicht gelesen werden. Details stehen in den Server-Logs.');
    expect(line({ name: undefined, source_file: 'p.json', index: 4, status: 'failed',
      message: 'Entity is not an object/mapping', code: 'entity_not_mapping' }))
      .toBe('• p.json (#4): Nicht importiert: Der Eintrag ist kein Objekt.');
    expect(line({ status: 'failed', message: 'File is not valid UTF-8 text ...', code: 'file_not_utf8' }))
      .toBe('• Orders: Die Datei ist kein gültiger UTF-8-Text '
        + '(erwartet wird eine ODCS-Datei .yaml, .yml oder .json).');
  });

  it('picks the sentence of the entity kind', () => {
    expect(importItemLine(item({ status: 'failed', message: 'x', code: 'import_failed',
      params: { expectedKind: 'DataContract' } }), i18n.t))
      .toBe('• Orders: Could not import this contract. The server logs have the details.');
    expect(importItemLine(item({ message: 'x', code: 'wrong_entity_kind',
      params: { kind: 'DataProduct' } }), i18n.t))
      .toBe('• Orders: Skipped: this is an ODPS Data Product, not a Data Contract. '
        + 'Import it from the Data Products page.');
  });

  it('shows the message for an unknown kind or a missing param', () => {
    expect(importItemLine(item({ message: 'The English text', code: 'wrong_entity_kind',
      params: { kind: 'Pipeline' } }), i18n.t)).toBe('• Orders: The English text');
    expect(importItemLine(item({ message: 'The English text', code: 'file_empty' }), i18n.t))
      .toBe('• Orders: The English text');
  });

  it('labels the status of an item without a message', async () => {
    await i18n.changeLanguage('fr');

    expect(importItemLine(item({ status: 'failed' }), i18n.t)).toBe('• Orders: Échec');
    expect(importItemLine(item({ status: 'skipped' }), i18n.t)).toBe('• Orders: Ignoré');
  });
});
