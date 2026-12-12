/**
 * Editing an asset in its form dialog sends only the properties the user
 * edited, for the server to merge (#1629): the stored ones the form doesn't
 * show (a column's data_type, nullable, ...) are kept by the server.
 */
import { describe, it, expect } from 'vitest'
import { editedProperties, newAssetProperties } from './asset-form-properties'

describe('editedProperties', () => {
  it('sends only the field the user changed', () => {
    const defaults = { prop_isNullable: false, prop_isPrimaryKey: false, prop_classification: '' }
    const values = { ...defaults, prop_isPrimaryKey: true }

    expect(editedProperties(values, defaults)).toEqual({ isPrimaryKey: true })
  })

  it('sends nothing when no property was touched', () => {
    const defaults = { prop_isNullable: false, prop_classification: '' }

    expect(editedProperties({ ...defaults }, defaults)).toBeUndefined()
  })

  it('sends a cleared property as null, so the server removes it', () => {
    const defaults = { prop_classification: 'internal' }

    expect(editedProperties({ prop_classification: '' }, defaults)).toEqual({
      classification: null,
    })
  })

  it('changes an edited property and ignores non-property fields', () => {
    const defaults = { name: 'a', prop_classification: 'internal' }
    const values = { name: 'b', prop_classification: 'restricted' }

    expect(editedProperties(values, defaults)).toEqual({ classification: 'restricted' })
  })

  it('keeps false as a value', () => {
    expect(editedProperties({ prop_isPrimaryKey: false }, { prop_isPrimaryKey: true })).toEqual({
      isPrimaryKey: false,
    })
  })
})

describe('newAssetProperties', () => {
  it('keeps the non-empty property fields, false included', () => {
    const values = { name: 'a', prop_owner: 'x', prop_note: '', prop_isPrimaryKey: false }
    expect(newAssetProperties(values)).toEqual({ owner: 'x', isPrimaryKey: false })
  })
})
