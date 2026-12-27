/**
 * Slug for a compliance template field key or reference id.
 *
 * The backend accepts ``^[a-z0-9][a-z0-9_-]*$``. Accented letters are
 * transliterated first (a few letters by a table, e.g. ß -> ss, ł -> l; then
 * NFKD, then the combining marks are dropped), so
 * "Limitações conhecidas" becomes ``limitacoes-conhecidas`` instead of
 * ``limita-es-conhecidas``. Any other run of characters outside ``a-z0-9``
 * becomes one ``-``; leading and trailing dashes are trimmed.
 */
// Letters NFKD doesn't decompose into a base letter plus marks.
const LETTERS: Record<string, string> = {
  ß: 'ss', ẞ: 'ss', ł: 'l', Ł: 'l', ø: 'o', Ø: 'o', æ: 'ae', Æ: 'ae', đ: 'd', Đ: 'd',
  œ: 'oe', Œ: 'oe', þ: 'th', Þ: 'th', ı: 'i', ð: 'd', Ð: 'd', ħ: 'h', Ħ: 'h', ŋ: 'n', Ŋ: 'n',
};
const LETTER_RE = new RegExp(`[${Object.keys(LETTERS).join('')}]`, 'g');

export function toReferenceSlug(value: string): string {
  return value
    .replace(LETTER_RE, (c) => LETTERS[c])
    .normalize('NFKD')
    .replace(/\p{M}+/gu, '')
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
}

/** A field of the template editor: its label and reference id input, and the ids it
 *  is stored with (an existing field). */
export interface EditorField {
  label: string;
  referenceId: string;
  stored?: { key: string; referenceId: string };
}

export interface FieldIds {
  key: string;
  referenceId: string;
}

/**
 * The ids each field is saved with, and the fields whose reference id another
 * field already has (the backend refuses them: the editor shows an error first).
 *
 * An existing field keeps its stored key and reference id (the backend never
 * changes them). A new field's reference id is its input, else its label, as a
 * slug (``field-N`` when nothing is left); its key, which the editor doesn't show,
 * is the label's slug made unique with ``-2``, ``-3``... (e.g. ``País`` and ``Pais``).
 */
export function editorFieldIds(fields: EditorField[]): {
  ids: FieldIds[];
  duplicateReferenceIds: Set<number>;
} {
  const takenKeys = new Set(fields.flatMap((f) => (f.stored ? [f.stored.key] : [])));
  const ids = fields.map((f, idx) => {
    if (f.stored) return { ...f.stored };
    const fallback = `field-${idx + 1}`;
    const referenceId = (f.referenceId.trim() && toReferenceSlug(f.referenceId))
      || toReferenceSlug(f.label) || fallback;
    const base = toReferenceSlug(f.label) || fallback;
    let key = base;
    for (let n = 2; takenKeys.has(key); n++) key = `${base}-${n}`;
    takenKeys.add(key);
    return { key, referenceId };
  });
  const rowsByReferenceId = new Map<string, number[]>();
  ids.forEach((id, idx) => {
    rowsByReferenceId.set(id.referenceId, [...(rowsByReferenceId.get(id.referenceId) ?? []), idx]);
  });
  const duplicateReferenceIds = new Set(
    [...rowsByReferenceId.values()].filter((rows) => rows.length > 1).flat(),
  );
  return { ids, duplicateReferenceIds };
}
