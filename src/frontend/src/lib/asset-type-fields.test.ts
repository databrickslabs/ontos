import { describe, it, expect } from 'vitest';
import { fieldsFromAssetType } from './asset-type-fields';

// The shape the ontology sync writes onto an asset type row (BusinessTerm, before #970)
const LEGACY_TERM_TYPE = {
  required_fields: {
    termDefinition: { type: 'string', title: 'definition', field_type: 'textarea', field_order: 10, field_group: 'basic' },
  },
  optional_fields: {
    synonyms: { type: 'string', title: 'synonyms', field_type: 'text', field_order: 11, field_group: 'basic' },
    examples: { type: 'string', title: 'examples', field_type: 'textarea', field_order: 12, field_group: 'basic' },
  },
};

describe('fieldsFromAssetType', () => {
  it('turns the kept schema back into the form fields, in field order, none required', () => {
    const fields = fieldsFromAssetType(LEGACY_TERM_TYPE);

    expect(fields.map((f) => f.name)).toEqual(['termDefinition', 'synonyms', 'examples']);
    expect(fields[0]).toMatchObject({
      name: 'termDefinition', label: 'definition', field_type: 'textarea',
      is_required: false, field_group: 'basic', range_type: 'string',
    });
    expect(fields[1]).toMatchObject({ name: 'synonyms', is_required: false, field_type: 'text' });
    expect(fields[2]).toMatchObject({ name: 'examples', is_required: false, field_type: 'textarea' });
  });

  it('maps JSON types, enums and descriptions, with defaults for missing keys', () => {
    const fields = fieldsFromAssetType({
      required_fields: null,
      optional_fields: {
        isNullable: { type: 'boolean', title: 'is nullable', field_order: 2 },
        size: { type: 'integer', title: 'size', description: 'bytes', field_order: 1 },
        level: { type: 'string', title: 'level', field_type: 'select', enum: ['low', 'high'], field_order: 3 },
      },
    });

    expect(fields.map((f) => [f.name, f.range_type, f.field_type, f.field_group])).toEqual([
      ['size', 'integer', 'text', 'basic'],
      ['isNullable', 'boolean', 'text', 'basic'],
      ['level', 'string', 'select', 'basic'],
    ]);
    expect(fields[0].comment).toBe('bytes');
    expect(fields[2].select_options).toEqual(['low', 'high']);
  });

  it('orders by field_order whichever list a field comes from', () => {
    const fields = fieldsFromAssetType({
      required_fields: { late: { title: 'late', field_order: 20 } },
      optional_fields: { early: { title: 'early', field_order: 5 } },
    });
    expect(fields.map((f) => f.name)).toEqual(['early', 'late']);
  });

  it('returns no fields for a type without a kept schema', () => {
    expect(fieldsFromAssetType({ required_fields: null, optional_fields: null })).toEqual([]);
  });
});
