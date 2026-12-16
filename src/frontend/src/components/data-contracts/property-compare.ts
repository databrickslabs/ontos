/**
 * The column editor's dirty check: a column property as a stable string, so the
 * form state and the stored property compare equal when nothing was edited.
 */
import type { ColumnProperty } from '@/types/data-contract'
import { timezoneForType } from './odcs-logical-types'

// ODCS v3.2.0 vector / map logicalTypeOptions as the form reads and writes them,
// with the form's defaults, so a stored property compares equal to its unedited
// form state (other logical types keep their options in other fields).
function logicalTypeOptionsForCompare(
  logicalType: string, prop: ColumnProperty): Record<string, unknown> | undefined {
  const lto = (prop.logicalTypeOptions || {}) as Record<string, any>
  if (logicalType === 'vector') {
    return {
      dimensions: lto.dimensions !== undefined && lto.dimensions !== null
        && lto.dimensions !== '' ? Number(lto.dimensions) : undefined,
      elementType: lto.elementType || 'float32',
      distanceMetric: lto.distanceMetric || undefined,
      embeddingModel: String(lto.embeddingModel || '').trim() || undefined,
      normalized: !!lto.normalized,
    }
  }
  if (logicalType === 'map') {
    return {
      key: lto.map?.key?.logicalType || 'string',
      value: lto.map?.value?.logicalType || 'string',
    }
  }
  return undefined
}

// Normalize a column property for stable comparison (dirty check).
// Compare semantics by URL set only (authoritativeDefinitions vs semanticConcepts are equivalent).
// Normalize optional fields so empty string and undefined are treated the same.
export function normalizePropertyForCompare(prop: ColumnProperty): string {
  const logicalType = prop.logicalType || (prop as any).logical_type || 'string'
  const semanticType = (prop as any).semanticType
  const semanticsUrls = [
    ...(prop.authoritativeDefinitions || []).map(d => d.url || ''),
    ...((prop as any).semanticConcepts || []).map((c: { iri: string }) => c.iri || ''),
  ].filter(Boolean).sort()
  const tags = ((prop as any).tags || []).slice().sort()
  const o: Record<string, unknown> = {
    name: (prop.name || '').trim(),
    logicalType,
    semanticType: semanticType && semanticType !== 'column' ? semanticType : undefined,
    logicalTypeOptions: logicalTypeOptionsForCompare(logicalType, prop),
    description: (prop.description || '').trim() || undefined,
    physicalType: (prop.physicalType || (prop as any).physical_type || '').trim() || undefined,
    physicalName: (prop.physicalName || '').trim() || undefined,
    required: !!prop.required,
    unique: !!prop.unique,
    primaryKey: !!prop.primaryKey,
    primaryKeyPosition: prop.primaryKeyPosition !== undefined
      && prop.primaryKeyPosition !== -1 ? prop.primaryKeyPosition : undefined,
    partitioned: !!prop.partitioned,
    partitionKeyPosition: prop.partitionKeyPosition !== undefined
      && prop.partitionKeyPosition !== -1 ? prop.partitionKeyPosition : undefined,
    minLength: prop.minLength,
    maxLength: prop.maxLength,
    pattern: (prop.pattern || '').trim() || undefined,
    minimum: prop.minimum,
    maximum: prop.maximum,
    multipleOf: prop.multipleOf,
    precision: prop.precision,
    format: (prop.format || '').trim() || undefined,
    timezone: timezoneForType(prop.logicalType, prop.timezone),
    customFormat: (prop.customFormat || '').trim() || undefined,
    itemType: (prop.itemType || '').trim() || undefined,
    minItems: prop.minItems,
    maxItems: prop.maxItems,
    classification: (prop.classification || '').trim() || undefined,
    examples: (prop.examples || '').trim() || undefined,
    businessName: (prop.businessName || '').trim() || undefined,
    encryptedName: (prop.encryptedName || '').trim() || undefined,
    criticalDataElement: !!prop.criticalDataElement,
    transformLogic: (prop.transformLogic || '').trim() || undefined,
    transformSourceObjects: (prop.transformSourceObjects || '').trim() || undefined,
    transformDescription: (prop.transformDescription || '').trim() || undefined,
    semanticsUrls,
    tags,
    qualityCount: ((prop as any).quality || []).length,
    customPropsKeys: Object.keys((prop as any).customProperties || {}).sort(),
  }
  return JSON.stringify(o)
}
