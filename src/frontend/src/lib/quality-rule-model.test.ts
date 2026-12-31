import { describe, expect, it } from 'vitest'
import { legacyRuleHint, parseRuleArguments } from '@/lib/quality-rule-model'
import { qualityRuleErrorText } from '@/lib/server-error-text'

describe('legacyRuleHint', () => {
  it('names the metric of an alias', () => {
    expect(legacyRuleHint(undefined, 'notNull', null)).toEqual({ kind: 'alias', name: 'notNull', metric: 'nullValues' })
    expect(legacyRuleHint(undefined, 'is_unique', 'duplicateValues')).toEqual({ kind: 'alias', name: 'is_unique', metric: 'duplicateValues' })
  })

  it('marks a known legacy name without a metric', () => {
    expect(legacyRuleHint(undefined, 'enumValues', null)).toEqual({ kind: 'legacy', name: 'enumValues' })
  })

  it('marks an unknown name', () => {
    expect(legacyRuleHint(undefined, 'amount > 0', null)).toEqual({ kind: 'unknown', name: 'amount > 0' })
  })

  it('says nothing once a metric is chosen, for an ODCS metric name or for no name', () => {
    expect(legacyRuleHint(undefined, 'enumValues', 'invalidValues')).toBeNull()
    expect(legacyRuleHint(undefined, 'notNull', 'rowCount')).toBeNull()
    expect(legacyRuleHint(undefined, 'nullValues', null)).toBeNull()
    expect(legacyRuleHint(undefined, '  ', null)).toBeNull()
  })

  it('trusts the stored status for a name the backend knows', () => {
    const stored = { rule: 'someNewAlias', rule_status: 'alias' as const }
    expect(legacyRuleHint(stored, 'someNewAlias', null)).toBeNull()
  })
})

describe('parseRuleArguments', () => {
  it('reads an object', () => {
    expect(parseRuleArguments('{"validValues": ["a"]}')).toEqual({ value: { validValues: ['a'] } })
  })
  it('reads nothing as null', () => {
    expect(parseRuleArguments('  ')).toEqual({ value: null })
    expect(parseRuleArguments('{}')).toEqual({ value: null })
  })
  it('refuses anything else', () => {
    expect(parseRuleArguments('[1, 2]')).toEqual({ error: true })
    expect(parseRuleArguments('nope')).toEqual({ error: true })
  })
})

describe('qualityRuleErrorText', () => {
  it('translates the coded refusals and ignores other errors', () => {
    const origin = { detail: { code: 'quality_rule_origin_invalid', message: 'Unknown origin', params: { origin: 'robot', allowed: ['contract', 'ontology'] } } }
    expect(qualityRuleErrorText(origin)).toBeTruthy()
    expect(qualityRuleErrorText({ detail: { code: 'quality_rule_arguments_invalid', message: 'x' } })).toBeTruthy()
    expect(qualityRuleErrorText({ detail: { code: 'something_else', message: 'x' } })).toBeNull()
    expect(qualityRuleErrorText({ detail: 'plain' })).toBeNull()
  })
})
