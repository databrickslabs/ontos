/**
 * In-app route for a concept's glossary detail page. The concept browser takes
 * the encoded IRI as a single path segment (see `concepts/browser/*` in app.tsx
 * and concept-detail.tsx), so IRIs containing `/`, `#` or `:` stay intact.
 */
export function conceptDetailPath(iri: string): string {
  return `/concepts/browser/${encodeURIComponent(iri)}`;
}

/**
 * Human-readable label for a linked concept. Falls back to the IRI's last
 * segment when the stored label is missing or is itself an IRI/URN.
 */
export function conceptDisplayLabel(iri: string, label?: string | null): string {
  if (label && !/^https?:\/\//i.test(label) && !/^urn:/i.test(label)) return label;
  return iri.split(/[/#]/).pop() || iri;
}
