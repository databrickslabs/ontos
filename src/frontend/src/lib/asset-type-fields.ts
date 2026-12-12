import type { AssetTypeRead } from '@/types/asset';
import type { EntityFieldDefinition } from '@/types/ontology-schema';

/** JSON Schema type (as the ontology sync writes it) back to the ontology range type */
const RANGE_BY_JSON_TYPE: Record<string, string> = {
  boolean: 'boolean',
  integer: 'integer',
  number: 'number',
};

/** One field as the ontology sync stores it in required_fields / optional_fields */
interface StoredFieldSpec {
  type?: string;
  title?: string;
  description?: string;
  field_type?: string;
  field_order?: number;
  field_group?: string;
  enum?: string[];
}

/**
 * Form fields of an asset type the ontology no longer defines (an archived type, #970).
 *
 * Such a type has no ontology IRI, so the edit dialog cannot read its schema from the
 * ontology. The sync wrote that schema onto the type row as `required_fields` and
 * `optional_fields`: JSON-Schema-like specs keyed by field name. This turns them back
 * into the field definitions the dialog renders. Used for edit only; creating an asset
 * of a retired type stays refused by the backend.
 *
 * No field is required: an archived asset may store other keys than the kept schema
 * (e.g. `definition` instead of `termDefinition`), and the backend doesn't require
 * them, so a required field would block every edit, a description-only one too.
 * The fields are in `field_order`.
 */
export function fieldsFromAssetType(
  type: Pick<AssetTypeRead, 'required_fields' | 'optional_fields'>,
): EntityFieldDefinition[] {
  const fields: EntityFieldDefinition[] = [];
  const add = (specs: Record<string, StoredFieldSpec> | null | undefined) => {
    for (const [name, spec] of Object.entries(specs ?? {})) {
      fields.push({
        iri: '',
        name,
        label: spec?.title || name,
        comment: spec?.description ?? null,
        range_type: RANGE_BY_JSON_TYPE[spec?.type ?? ''] ?? 'string',
        field_type: spec?.field_type || 'text',
        field_order: typeof spec?.field_order === 'number' ? spec.field_order : 0,
        is_required: false,
        field_group: spec?.field_group || 'basic',
        select_options: Array.isArray(spec?.enum) ? spec.enum : null,
      });
    }
  };
  add(type.required_fields);
  add(type.optional_fields);
  return fields.sort((a, b) => a.field_order - b.field_order);
}
