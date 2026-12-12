/**
 * The kind of each linked concept, in one read (#1625).
 *
 * `GET /api/knowledge/concepts/kinds` answers `null` for an IRI that isn't
 * loaded, where `GET /api/knowledge/concepts/by-iri` answers 404: a view that
 * only labels links by kind (concept chips) asks once per page and logs no
 * failed request for a link to a missing concept.
 */
export type ConceptKind = 'class' | 'concept' | 'term' | 'property' | 'individual' | string;

/** The server refuses more distinct IRIs per request than this (422). */
export const MAX_CONCEPT_KIND_IRIS = 200;

/** Longest request URL sent: well under the 8-16 KB that servers and proxies take. */
export const MAX_CONCEPT_KIND_URL_LENGTH = 6000;

export function conceptKindsUrl(iris: string[]): string {
  const params = new URLSearchParams();
  for (const iri of iris) params.append('iri', iri);
  return `/api/knowledge/concepts/kinds?${params.toString()}`;
}

/** IRIs in groups whose URL stays within the length and count limits (one IRI per group at least). */
function chunksForUrl(iris: string[]): string[][] {
  const chunks: string[][] = [];
  let current: string[] = [];
  for (const iri of iris) {
    const candidate = [...current, iri];
    if (current.length > 0 && (candidate.length > MAX_CONCEPT_KIND_IRIS
        || conceptKindsUrl(candidate).length > MAX_CONCEPT_KIND_URL_LENGTH)) {
      chunks.push(current);
      current = [iri];
    } else {
      current = candidate;
    }
  }
  if (current.length > 0) chunks.push(current);
  return chunks;
}

/**
 * Kinds by IRI: a known concept's `concept_type`, `null` for one that isn't loaded.
 * IRIs the server didn't answer (a failed or refused read) are left out, so a caller
 * shows no kind for them. Blank and repeated IRIs are sent once; they go in several
 * reads when one URL would be longer than MAX_CONCEPT_KIND_URL_LENGTH or hold more
 * than MAX_CONCEPT_KIND_IRIS.
 */
export async function fetchConceptKinds(
  iris: string[],
  fetchImpl: typeof fetch = fetch,
): Promise<Record<string, ConceptKind | null>> {
  const unique = [...new Set(iris.map((iri) => iri.trim()).filter(Boolean))];
  const kinds: Record<string, ConceptKind | null> = {};
  for (const chunk of chunksForUrl(unique)) {
    try {
      const response = await fetchImpl(conceptKindsUrl(chunk));
      if (!response.ok) continue;
      const body = await response.json();
      const answered = body && typeof body.kinds === 'object' && body.kinds ? body.kinds : {};
      for (const iri of chunk) {
        if (Object.prototype.hasOwnProperty.call(answered, iri)) kinds[iri] = answered[iri] ?? null;
      }
    } catch {
      // A failed read leaves these IRIs without a kind
    }
  }
  return kinds;
}
