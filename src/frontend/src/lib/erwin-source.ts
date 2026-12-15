/** The erwin model ID of a concept's ``source_id`` ("erwin:<model>/<object>"), or null. */
export function erwinModelId(sourceId?: string | null): string | null {
  if (!sourceId || !sourceId.startsWith('erwin:')) return null;
  const rest = sourceId.slice('erwin:'.length);
  const slash = rest.indexOf('/');
  return slash > 0 ? rest.slice(0, slash) : null;
}
