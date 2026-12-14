import { describe, expect, it } from 'vitest';
import { omitTags, tagsForCreate, tagsForUpdate } from './tag-payload';
import { toTagSelections } from '@/components/ui/tag-selector';

const loaded = (fqn: string, value: string | null = null) => ({
  tag_id: `id-${fqn}`, fully_qualified_name: fqn, assigned_value: value,
});
const stored = (fqn: string, value?: string) => ({ fqn, storedValue: value });

describe('tagsForUpdate', () => {
  it('sends an empty list when the user removed every tag (#1435)', () => {
    expect(tagsForUpdate([], [stored('ns/a')])).toEqual([]);
  });

  it('leaves tags out when they were not changed', () => {
    expect(tagsForUpdate([stored('ns/a', 'x')], [stored('ns/a', 'x')])).toBeUndefined();
  });

  it('treats a re-selected tag as unchanged whatever its order', () => {
    expect(tagsForUpdate([stored('ns/b'), stored('ns/a')], [stored('ns/a'), stored('ns/b')])).toBeUndefined();
  });

  it('sends the new set by FQN, without the stored values, when a tag was added or removed', () => {
    expect(tagsForUpdate([stored('ns/a', 'x'), { fqn: 'ns/c' }], [stored('ns/a', 'x'), stored('ns/b')])).toEqual([
      { tag_fqn: 'ns/a' }, { tag_fqn: 'ns/c' },
    ]);
  });

  it('sends the set when only a value was edited, with the edited value', () => {
    expect(tagsForUpdate([{ fqn: 'ns/a', storedValue: 'x', value: 'y' }], [stored('ns/a', 'x')])).toEqual([
      { tag_fqn: 'ns/a', assigned_value: 'y' },
    ]);
  });

  it('treats a value edited back to the stored one as unchanged', () => {
    expect(tagsForUpdate([{ fqn: 'ns/a', storedValue: 'x', value: 'x' }], [stored('ns/a', 'x')])).toBeUndefined();
  });

  it('compares selections built from FQN strings', () => {
    expect(tagsForUpdate(toTagSelections(['ns/a']), toTagSelections(['ns/a']))).toBeUndefined();
  });

  it('leaves tags out when the entity had none and still has none', () => {
    expect(tagsForUpdate([], [])).toBeUndefined();
    expect(tagsForUpdate([], undefined)).toBeUndefined();
  });
});

describe('tagsForCreate', () => {
  it('omits an empty selection on create', () => {
    expect(tagsForCreate([])).toBeUndefined();
    expect(tagsForCreate([{ fqn: 'ns/a' }])).toEqual([{ tag_fqn: 'ns/a' }]);
    expect(tagsForCreate([{ fqn: 'ns/a', value: 'v' }])).toEqual([{ tag_fqn: 'ns/a', assigned_value: 'v' }]);
  });
});

describe('omitTags', () => {
  it('drops tags so a whole-entity PUT keeps the stored tags (#1435)', () => {
    const body = omitTags({ id: 'p1', name: 'Port', tags: [loaded('ns/a', 'x')] });
    expect(body).not.toHaveProperty('tags');
    expect(body).toEqual({ id: 'p1', name: 'Port' });
  });

  it('does not drop an empty tag list into the body', () => {
    expect(omitTags({ id: 'p1', tags: [] })).not.toHaveProperty('tags');
  });

  it('leaves the entity it was given unchanged', () => {
    const entity = { id: 'p1', tags: ['ns/a'] };
    omitTags(entity);
    expect(entity.tags).toEqual(['ns/a']);
  });
});
