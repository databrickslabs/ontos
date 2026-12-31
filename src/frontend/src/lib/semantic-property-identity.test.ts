import { describe, expect, it } from 'vitest'
import { propertyEntityId, propertyIdentityParts, nestedPropertyPrefix } from './semantic-property-identity'

describe('property semantic identity', () => {
  it.each(['id', 'payload.id', 'a/#%.', '/property/s/payload/id', "!()*'ü"])('preserves literal root %s', name => {
    const root = propertyEntityId('c', 's', [name])
    expect(root).toBe(`c#s#${name}`)
    const nested = propertyEntityId('c', 's#/%', [name, 'id/#%.'])
    expect(nested).not.toBe(root)
    expect(propertyIdentityParts(nested)).toEqual(['c', 's#/%', [name, 'id/#%.']])
    expect(propertyIdentityParts(root)).toEqual(['c', 's', [name]])
  })
  it('uses the same RFC3986 bytes as Python and preserves segment boundaries', () => {
    expect(propertyEntityId('c', 's#/%', ["!()*'ü", 'id/#%.'])).toBe('c/property/s%23%2F%25/%21%28%29%2A%27%C3%BC/id%2F%23%25.')
    expect(nestedPropertyPrefix('c', 's#/%')).toBe('c/property/s%23%2F%25/')
    expect(propertyEntityId('c', 's', ['a.b', 'c'])).not.toBe(propertyEntityId('c', 's', ['a', 'b.c']))
    expect(propertyEntityId('c', 's', ['a/b', 'c'])).not.toBe(propertyEntityId('c', 's', ['a', 'b/c']))
  })
  it.each(['c/property/s/id', 'c/property/s/a/%ZZ', 'c/property/s/a/%FF', 'c/property/s/a/%2f'])('refuses malformed nested %s', value => {
    expect(propertyIdentityParts(value)).toBeUndefined()
  })
  it('refuses an empty path', () => expect(() => propertyEntityId('c', 's', [])).toThrow())
})
