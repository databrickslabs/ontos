/**
 * Which entities a deprecation may name as its replacement. Mirrors the backend
 * check (`_check_replacement` in controller/lifecycle_fields.py): the same
 * entity type, not the entity itself, and only an entity whose resolved Stage
 * Category is active (so custom stages count), or whose status is approved.
 * Drafts and other in-review stages are dropped, deprecated and retired too.
 */

/** The resolved Stage Category a replacement must have. */
export const REPLACEMENT_CATEGORY = 'active';

/** The seeded stage key that may replace besides an active category (backend rule). */
export const REPLACEMENT_APPROVED_STATUS = 'approved';

export interface ReplacementCandidate {
  id: string;
  name?: string;
  version?: string;
  status?: string;
  /** Resolved Stage Category, as the list endpoints return it. */
  status_category?: string | null;
}

function normalizedName(name: string | undefined): string {
  return (name ?? '').trim().toLowerCase();
}

/** Whether the candidate may replace: active category (or approved status). */
export function isReplacementCandidate(item: ReplacementCandidate): boolean {
  const status = (item.status ?? '').toLowerCase();
  // Without a category, an active status is the same as the active category
  const category = (item.status_category ?? (status === 'active' ? REPLACEMENT_CATEGORY : ''))
    .toLowerCase();
  return category === REPLACEMENT_CATEGORY || status === REPLACEMENT_APPROVED_STATUS;
}

/**
 * The entities to offer as the replacement of ``entityId``: see
 * ``isReplacementCandidate``, and not the entity itself. Entities sharing the
 * entity's name (its other versions) come first, then the rest by name.
 */
export function replacementCandidates<T extends ReplacementCandidate>(
  items: readonly T[],
  entityId: string,
): T[] {
  const self = items.find((item) => item.id === entityId);
  const ownName = normalizedName(self?.name);
  const eligible = items.filter((item) => item.id !== entityId && isReplacementCandidate(item));
  const sameName = (item: T) => ownName !== '' && normalizedName(item.name) === ownName;
  return [...eligible].sort((a, b) => {
    const bySameName = Number(sameName(b)) - Number(sameName(a));
    if (bySameName !== 0) return bySameName;
    return (a.name ?? a.id).localeCompare(b.name ?? b.id);
  });
}
