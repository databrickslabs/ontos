/**
 * The column editor's dirty check sees the ODCS v3.2.0 fields: a change of
 * only the semantic type or the vector / map options is an unsaved edit, and a
 * stored property equals the form's unedited state (its defaults filled in).
 */
import { describe, expect, it } from 'vitest'
import type { ColumnProperty } from '@/types/data-contract'
import { normalizePropertyForCompare as norm } from './property-compare'

const vector: ColumnProperty = {
  name: 'embedding',
  logicalType: 'vector',
  logicalTypeOptions: { dimensions: 768, distanceMetric: 'cosine' },
} as ColumnProperty

describe('normalizePropertyForCompare', () => {
  it('sees a changed semantic type', () => {
    expect(norm({ ...vector, semanticType: 'measure' } as ColumnProperty)).not.toBe(norm(vector))
  })

  it('reads the column semantic type as none', () => {
    expect(norm({ ...vector, semanticType: 'column' } as ColumnProperty)).toBe(norm(vector))
  })

  it.each([
    ['dimensions', { dimensions: 1536 }],
    ['element type', { elementType: 'int8' }],
    ['distance metric', { distanceMetric: 'dot' }],
    ['embedding model', { embeddingModel: 'bge-large' }],
    ['normalized', { normalized: true }],
  ])('sees a changed vector %s', (_label, change) => {
    const edited = { ...vector, logicalTypeOptions: { ...vector.logicalTypeOptions, ...change } }
    expect(norm(edited as ColumnProperty)).not.toBe(norm(vector))
  })

  it('fills in the form defaults, so an unedited vector is not dirty', () => {
    const asTheFormBuildsIt = {
      ...vector,
      logicalTypeOptions: { dimensions: 768, elementType: 'float32', distanceMetric: 'cosine' },
    }
    expect(norm(asTheFormBuildsIt as ColumnProperty)).toBe(norm(vector))
  })

  it('sees changed map key and value types', () => {
    const map = (key: string, value: string) => ({
      name: 'attrs',
      logicalType: 'map',
      logicalTypeOptions: { map: { key: { logicalType: key }, value: { logicalType: value } } },
    }) as ColumnProperty
    expect(norm(map('string', 'integer'))).not.toBe(norm(map('string', 'string')))
    expect(norm(map('integer', 'string'))).not.toBe(norm(map('string', 'string')))
    expect(norm({ name: 'attrs', logicalType: 'map' } as ColumnProperty))
      .toBe(norm(map('string', 'string')))
  })

  it('ignores the options of other logical types, which the form keeps in other fields', () => {
    const date = { name: 'day', logicalType: 'date', format: 'yyyy-MM-dd' } as ColumnProperty
    const withOptions = { ...date, logicalTypeOptions: { format: 'yyyy-MM-dd' } } as ColumnProperty
    expect(norm(withOptions)).toBe(norm(date))
  })
})
