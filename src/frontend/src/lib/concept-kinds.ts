/**
 * The kind of each linked concept, in one read (#1625).
 *
 * `GET /api/knowledge/concepts/kinds` answers `null` for an IRI that isn't
 * loaded, where `GET /api/knowledge/concepts/by-iri` answers 404: a view that
 * only labels links by kind (concept chips) asks once per page and logs no
 * failed request for a link to a missing concept.
 */
export type ConceptKind = 'class' | 'concept' | 'term' | 'property' | 'individual' | string;

/** The server refuses more IRIs per request than this (422). */
export const MAX_CONCEPT_KIND_IRIS = 200;

export function conceptKindsUrl(iris: string[]): string {
  const params = new URLSearchParams();
  for (const iri of iris) params.append('iri', iri);
  return `/api/knowledge/concepts/kinds?${params.toString()}`;
}

/**
 * Kinds by IRI: a known concept's `concept_type`, `null` for one that isn't loaded.
 * IRIs the server didn't answer (a failed or refused read) are left out, so a caller
 * shows no kind for them. Blank and repeated IRIs are sent once; more than
 * MAX_CONCEPT_KIND_IRIS go in several reads.
 */
export async function fetchConceptKinds(
  iris: string[],
  fetchImpl: typeof fetch = fetch,
): Promise<Record<string, ConceptKind | null>> {
  const unique = [...new Set(iris.map((iri) => iri.trim()).filter(Boolean))];
  const kinds: Record<string, ConceptKind | null> = {};
  for (let i = 0; i < unique.length; i += MAX_CONCEPT_KIND_IRIS) {
    const chunk = unique.slice(i, i + MAX_CONCEPT_KIND_IRIS);
    try {
      const response = await fetchImpl(conceptKindsUrl(chunk));
      if (!response.ok) continue;
      const body = await response.json();
      const answered = body && typeof body.kinds === 'object' && body.kinds ? body.kinds : {};
      for (const iri of chunk) {
        if (iri in answered) kinds[iri] = answered[iri] ?? null;
      }
    } catch {
      // A failed read leaves these IRIs without a kind
    }
  }
  return kinds;
}
