import { describe, expect, it, vi } from 'vitest';

import {
  conceptKindsUrl, fetchConceptKinds, MAX_CONCEPT_KIND_IRIS, MAX_CONCEPT_KIND_URL_LENGTH,
} from './concept-kinds';

const ok = (kinds: Record<string, string | null>) =>
  ({ ok: true, json: async () => ({ kinds }) }) as unknown as Response;

describe('fetchConceptKinds', () => {
  it('asks once for every IRI and keeps null for one that is not loaded', async () => {
    const fetchImpl = vi.fn(async () => ok({ 'urn:a': 'term', 'urn:b': null }));

    const kinds = await fetchConceptKinds(['urn:a', 'urn:b', 'urn:a', '  '], fetchImpl);

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenCalledWith(conceptKindsUrl(['urn:a', 'urn:b']));
    expect(kinds).toEqual({ 'urn:a': 'term', 'urn:b': null });
  });

  it('encodes IRIs as repeated iri parameters', () => {
    expect(conceptKindsUrl(['http://x.org/a#b', 'urn:c'])).toBe(
      '/api/knowledge/concepts/kinds?iri=http%3A%2F%2Fx.org%2Fa%23b&iri=urn%3Ac',
    );
  });

  it('splits more IRIs than the server takes into several reads', async () => {
    const iris = Array.from({ length: MAX_CONCEPT_KIND_IRIS + 1 }, (_, i) => `urn:${i}`);
    const fetchImpl = vi.fn(async () => ok({}));

    await fetchConceptKinds(iris, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it('keeps every request URL within the length limit', async () => {
    const iris = Array.from({ length: 150 }, (_, i) => `http://example.org/ontology/a-rather-long-concept-name#c${i}`);
    const urls: string[] = [];
    const fetchImpl = vi.fn(async (url: string) => { urls.push(url); return ok({}); });

    await fetchConceptKinds(iris, fetchImpl as unknown as typeof fetch);

    expect(urls.length).toBeGreaterThan(1);
    expect(Math.max(...urls.map((u) => u.length))).toBeLessThanOrEqual(MAX_CONCEPT_KIND_URL_LENGTH);
    expect(urls.flatMap((u) => new URL(u, 'http://x').searchParams.getAll('iri'))).toEqual(iris);
  });

  it('leaves out an IRI the answer lacks, even one named like an object key', async () => {
    const kinds = await fetchConceptKinds(['constructor', 'urn:a'], vi.fn(async () => ok({ 'urn:a': 'class' })));

    expect(kinds).toEqual({ 'urn:a': 'class' });
  });

  it('leaves IRIs out when the read fails or is refused', async () => {
    const refused = vi.fn(async () => ({ ok: false, status: 403 }) as Response);
    const thrown = vi.fn(async () => { throw new Error('offline'); });

    expect(await fetchConceptKinds(['urn:a'], refused)).toEqual({});
    expect(await fetchConceptKinds(['urn:a'], thrown)).toEqual({});
  });

  it('does not ask when there is nothing to ask', async () => {
    const fetchImpl = vi.fn();

    expect(await fetchConceptKinds([], fetchImpl)).toEqual({});
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
