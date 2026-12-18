/**
 * Tags in entity create/update payloads (data products, data contracts).
 *
 * On update, `tags` replaces the entity's tags: `[]` removes them all and a
 * missing field keeps them (#1435). So an edit sends tags only when the user
 * changed the selection; that also keeps tags a workflow changed while the
 * dialog was open. Loaded tags go by FQN, without their value: the backend
 * keeps the stored value of a tag that stays, unless its value was edited (#1420).
 */

import { toTagPayload, type TagPayload, type TagSelection } from '@/components/ui/tag-selector';

export type { TagPayload, TagSelection };

// A tag's value as the picker shows it: the edited value, else the stored one.
function tagKey(tag: TagSelection): string {
  return `${tag.fqn}=${tag.value ?? tag.storedValue ?? ''}`;
}

/**
 * Tags for an update: the new selection if a tag was added, removed or its value
 * edited, otherwise undefined. Untouched tags carry no value, so the backend keeps
 * the stored one (#1420).
 */
export function tagsForUpdate(
  current: TagSelection[] | undefined | null,
  initial: TagSelection[] | undefined | null,
): TagPayload[] | undefined {
  const before = new Set((initial || []).map(tagKey));
  const after = new Set((current || []).map(tagKey));
  const unchanged = before.size === after.size && [...after].every((key) => before.has(key));
  return unchanged ? undefined : toTagPayload(current || []);
}

/** Tags for a create: omitted when none are selected. */
export function tagsForCreate(current: TagSelection[] | undefined | null): TagPayload[] | undefined {
  const payload = toTagPayload(current || []);
  return payload.length > 0 ? payload : undefined;
}

/**
 * A whole-entity update body without `tags`. A loaded entity carries its tags, and
 * sending them back would replace the stored set with a stale copy (a tag added while
 * the page was open would go), or remove them all when the loaded list is `[]` (#1435).
 */
export function omitTags<T extends { tags?: unknown }>(entity: T): Omit<T, 'tags'> {
  const body: Partial<T> = { ...entity };
  delete body.tags;
  return body as Omit<T, 'tags'>;
}
