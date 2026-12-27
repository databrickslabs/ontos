import type { QualityRule } from '@/types/data-contract'

/**
 * The legacy rule names the backend's alias table maps to an ODCS metric
 * (`src/backend/src/utils/quality_rule_model.py`, documented in the handbook,
 * "Rule names"). Used only for the live hint while the name is typed; the
 * stored `rule_status` from the API decides otherwise.
 */
const ALIASES: Record<string, string> = {
  nullcheck: 'nullValues',
  nullcount: 'nullValues',
  notnull: 'nullValues',
  not_null: 'nullValues',
  is_not_null: 'nullValues',
  duplicatecount: 'duplicateValues',
  unique: 'duplicateValues',
  is_unique: 'duplicateValues',
  validvalues: 'invalidValues',
  rowcountcheck: 'rowCount',
}
const LEGACY = new Set(['enumvalues', 'regex', 'pattern', 'rangecheck', 'min_max', 'is_in', 'is_not_null_or_empty'])
const METRICS = new Set(['nullvalues', 'missingvalues', 'invalidvalues', 'duplicatevalues', 'rowcount'])

export type LegacyRuleHint =
  | { kind: 'alias'; name: string; metric: string }
  | { kind: 'legacy'; name: string }
  | { kind: 'unknown'; name: string }

/**
 * The hint the rule form shows under a library rule's legacy name: an alias
 * (with its metric), a known legacy name without one, or an unknown name.
 * None when a metric is chosen (other than the alias's own) or no name is set.
 */
export function legacyRuleHint(
  initial: QualityRule | undefined,
  rule: string,
  metric: string | null,
): LegacyRuleHint | null {
  const name = rule.trim()
  if (!name) return null
  const key = name.toLowerCase()
  if (METRICS.has(key)) return null
  const aliasMetric = ALIASES[key]
  if (aliasMetric) {
    return metric && metric !== aliasMetric ? null : { kind: 'alias', name, metric: aliasMetric }
  }
  if (metric) return null
  if (LEGACY.has(key)) return { kind: 'legacy', name }
  // A stored rule the backend knows better than this list (a newer alias)
  if (initial?.rule === rule && initial?.rule_status && initial.rule_status !== 'unknown') return null
  return { kind: 'unknown', name }
}

/** The arguments textarea as an object (null when empty), or an error. */
export function parseRuleArguments(text: string): { value: Record<string, unknown> | null } | { error: true } {
  if (!text.trim()) return { value: null }
  try {
    const value = JSON.parse(text)
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      return { value: Object.keys(value).length ? (value as Record<string, unknown>) : null }
    }
  } catch {
    // falls through
  }
  return { error: true }
}
