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

/** Categories the backend refuses before it looks at an approved status. */
const REFUSED_CATEGORIES = new Set(['deprecated', 'retired']);

/**
 * Whether the candidate may replace: active category, or an approved status
 * whose category isn't deprecated or retired (the backend checks those first).
 */
export function isReplacementCandidate(item: ReplacementCandidate): boolean {
  const status = (item.status ?? '').toLowerCase();
  // A row without the field (or an empty one): an active status is the active
  // category, as in the seeded stages. `null` is a category the backend
  // couldn't resolve, which it refuses, so it isn't inferred.
  const raw = item.status_category;
  const category = (
    raw === undefined || raw === ''
      ? (status === 'active' ? REPLACEMENT_CATEGORY : '')
      : (raw ?? '')
  ).toLowerCase();
  if (category === REPLACEMENT_CATEGORY) return true;
  return status === REPLACEMENT_APPROVED_STATUS && !REFUSED_CATEGORIES.has(category);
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
