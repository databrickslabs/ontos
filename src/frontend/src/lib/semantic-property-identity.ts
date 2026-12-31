// Keep this contract identical to backend/utils/semantic_property_identity.py.
const MARKER = '/property/'
const encodeSegment = (value: string) => encodeURIComponent(value).replace(/[!'()*]/g,
  char => `%${char.charCodeAt(0).toString(16).toUpperCase()}`)

export function nestedPropertyPrefix(contractId: string, schemaName?: string): string {
  const prefix = `${contractId}${MARKER}`
  return schemaName === undefined ? prefix : `${prefix}${encodeSegment(schemaName)}/`
}

export function propertyEntityId(contractId: string, schemaName: string, path: string[]): string {
  if (!path.length) throw new Error('A property path must contain a name')
  return path.length === 1 ? `${contractId}#${schemaName}#${path[0]}`
    : nestedPropertyPrefix(contractId, schemaName) + path.map(encodeSegment).join('/')
}

export function propertyIdentityParts(entityId: string): [string, string, string[]] | undefined {
  const marker = entityId.indexOf(MARKER)
  if (marker >= 0 && !entityId.slice(0, marker).includes('#')) {
    const parts = entityId.slice(marker + MARKER.length).split('/')
    try {
      const decoded = parts.map(decodeURIComponent)
      if (parts.length >= 3 && decoded.every((value, index) => encodeSegment(value) === parts[index])) {
        return [entityId.slice(0, marker), decoded[0], decoded.slice(1)]
      }
    } catch { return undefined }
    return undefined
  }
  const first = entityId.indexOf('#')
  const second = entityId.indexOf('#', first + 1)
  if (first < 0 || second < 0) return undefined
  return [entityId.slice(0, first), entityId.slice(first + 1, second), [entityId.slice(second + 1)]]
}
