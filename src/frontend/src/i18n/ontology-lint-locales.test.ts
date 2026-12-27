/**
 * The ontology lint texts exist in every locale: the same keys as English, one
 * message and one suggested fix for each rule and fix code the backend sends.
 */
import { describe, expect, it } from 'vitest';

type Messages = Record<string, unknown>;

const FILES = import.meta.glob('./locales/*/semantic-models.json', { eager: true }) as Record<
  string,
  { default: { lint: Messages } }
>;

// The rule ids and fix codes of src/backend/src/controller/ontology_lint.py.
const RULES = [
  'missing_label', 'missing_comment', 'property_missing_domain', 'property_missing_range',
  'property_unknown_domain', 'property_unknown_range', 'subclass_cycle', 'unconnected_class',
  'invalid_datatype', 'contradictory_characteristics', 'disjoint_subclass', 'duplicate_label',
];
const FIXES = [
  'add_label', 'add_comment', 'add_domain', 'add_range', 'declare_or_fix_domain',
  'declare_or_fix_range', 'break_cycle', 'connect_class', 'fix_datatype',
  'drop_characteristic', 'remove_disjointness_or_subclass', 'rename_or_merge',
];
const ERROR_CODES = [
  'collection_not_found', 'semantic_model_not_found', 'unknown_lint_rule',
  'unknown_lint_action', 'lint_finding_not_found', 'ontology_lint_failed', 'generic',
];

function keys(messages: Messages, prefix = ''): string[] {
  return Object.entries(messages).flatMap(([key, value]) => {
    const path = prefix ? `${prefix}.${key}` : key;
    return value && typeof value === 'object' ? keys(value as Messages, path) : [path];
  });
}

const byLocale: Record<string, Messages> = {};
for (const [path, module] of Object.entries(FILES)) {
  byLocale[/\.\/locales\/([^/]+)\//.exec(path)![1]] = module.default.lint;
}
const english = byLocale.en as Record<string, Record<string, string>>;
const OTHER_LOCALES = Object.keys(byLocale).filter((l) => l !== 'en');

const valueAt = (messages: Messages, path: string): unknown =>
  path.split('.').reduce<unknown>((node, part) => (node as Messages)[part], messages);

describe('ontology lint locales', () => {
  it('covers the eight supported locales', () => {
    expect(Object.keys(byLocale).sort()).toEqual(['de', 'en', 'es', 'fr', 'it', 'ja', 'nl', 'pt']);
  });

  it('has a title, message and fix for every rule and error code', () => {
    expect(Object.keys(english.rules)).toEqual(RULES);
    // One message per rule, plus the second wording of the disjointness rule.
    expect(Object.keys(english.messages)).toEqual([
      ...RULES.slice(0, 11),
      'disjoint_parents',
      'duplicate_label',
    ]);
    expect(Object.keys(english.fixes)).toEqual(FIXES);
    expect(Object.keys(english.errors)).toEqual(ERROR_CODES);
  });

  it.each(OTHER_LOCALES)('%s has the same keys as English', (locale) => {
    expect(keys(byLocale[locale]).sort()).toEqual(keys(byLocale.en).sort());
  });

  it.each(OTHER_LOCALES)('%s keeps the {{placeholders}} of English', (locale) => {
    const placeholders = (text: unknown) => (String(text).match(/\{\{\w+\}\}/g) ?? []).sort();
    const flat = (messages: Messages) =>
      Object.fromEntries(keys(messages).map((k) => [k, valueAt(messages, k)]));
    const mine = flat(byLocale[locale]);
    for (const [key, text] of Object.entries(flat(byLocale.en))) {
      expect(placeholders(mine[key]), `${locale}:${key}`).toEqual(placeholders(text));
    }
  });
});
