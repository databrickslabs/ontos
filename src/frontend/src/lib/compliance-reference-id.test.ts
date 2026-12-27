import { describe, it, expect } from 'vitest';
import { editorFieldIds, toReferenceSlug } from './compliance-reference-id';

describe('toReferenceSlug', () => {
  it.each([
    ['Limitações conhecidas', 'limitacoes-conhecidas'],
    ['Área Responsável', 'area-responsavel'],
    ['Über die Daten', 'uber-die-daten'],
    ['Niño & Ñandú', 'nino-nandu'],
    ['Crème brûlée', 'creme-brulee'],
    ['  Owner (team)  ', 'owner-team'],
    ['already-a-slug_1', 'already-a-slug-1'],
    ['Straße', 'strasse'],
    ['Łódź', 'lodz'],
    ['Søren Ærø', 'soren-aero'],
    ['Đorđe', 'dorde'],
    ['Œuvre', 'oeuvre'],
    ['Kırklareli', 'kirklareli'],
    ['Ðoð', 'dod'],
    ['Ħal Għaxaq', 'hal-ghaxaq'],
    ['Ŋaŋ', 'nan'],
  ])('%s -> %s', (input, expected) => {
    expect(toReferenceSlug(input)).toBe(expected);
  });

  it('returns an empty string when nothing is left (callers fall back to field-N)', () => {
    expect(toReferenceSlug('データ')).toBe('');
    expect(toReferenceSlug('---')).toBe('');
  });

  it('matches the backend reference id rule', () => {
    expect(toReferenceSlug('Ação de Correção 2')).toMatch(/^[a-z0-9][a-z0-9_-]*$/);
  });
});

describe('editorFieldIds', () => {
  it('keeps the stored ids of existing fields', () => {
    const { ids, duplicateReferenceIds } = editorFieldIds([
      {
        label: 'Limitações', referenceId: 'limita-es',
        stored: { key: 'limita-es', referenceId: 'limita-es' },
      },
    ]);
    expect(ids).toEqual([{ key: 'limita-es', referenceId: 'limita-es' }]);
    expect(duplicateReferenceIds.size).toBe(0);
  });

  it('gives new fields unique keys when their labels slug the same', () => {
    const { ids } = editorFieldIds([
      { label: 'Pais', referenceId: '', stored: { key: 'pais', referenceId: 'pais' } },
      { label: 'País', referenceId: 'country' },
      { label: 'PAÍS', referenceId: 'country-2' },
    ]);
    expect(ids.map((i) => i.key)).toEqual(['pais', 'pais-2', 'pais-3']);
  });

  it('reports every field whose reference id another field has', () => {
    const { ids, duplicateReferenceIds } = editorFieldIds([
      { label: 'Area', referenceId: '', stored: { key: 'area', referenceId: 'area' } },
      { label: 'Owner', referenceId: '' },
      { label: 'Área', referenceId: '' },
    ]);
    expect(ids.map((i) => i.referenceId)).toEqual(['area', 'owner', 'area']);
    expect([...duplicateReferenceIds].sort()).toEqual([0, 2]);
  });

  it('falls back to field-N for a label with nothing left', () => {
    const { ids } = editorFieldIds([{ label: 'データ', referenceId: '' }]);
    expect(ids).toEqual([{ key: 'field-1', referenceId: 'field-1' }]);
  });
});
