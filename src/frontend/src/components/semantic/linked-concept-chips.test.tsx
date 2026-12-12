import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

import i18n from '@/i18n/config';
import LinkedConceptChips from './linked-concept-chips';
import type { EntitySemanticLink } from '@/types/semantic-link';

const TERM_IRI = 'urn:glossary:business-glossary/customer';
const CLASS_IRI = 'urn:ontology:retail-ontology/customer';

const links: EntitySemanticLink[] = [
  { id: 'l1', entity_id: 'd1', entity_type: 'data_domain', iri: TERM_IRI, label: 'Customer' },
  { id: 'l2', entity_id: 'd1', entity_type: 'data_domain', iri: CLASS_IRI, label: 'Customer' },
];

function mockFetch(kindByIri: Record<string, string>) {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/knowledge/concepts/by-iri')) {
      const iri = decodeURIComponent(url.split('iri=')[1] ?? '');
      const concept_type = kindByIri[iri];
      return concept_type
        ? { ok: true, json: async () => ({ iri, concept_type }) }
        : { ok: false, status: 404, json: async () => ({}) };
    }
    // Label lookups: the exact match carries the label only
    return { ok: true, json: async () => [] };
  }));
}

describe('LinkedConceptChips kind marker', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('names a glossary term and an ontology class that share a label', async () => {
    await i18n.changeLanguage('en');
    mockFetch({ [TERM_IRI]: 'term', [CLASS_IRI]: 'class' });
    render(<MemoryRouter><LinkedConceptChips links={links} /></MemoryRouter>);

    expect(await screen.findByRole('img', { name: 'Term' })).toBeInTheDocument();
    expect(await screen.findByRole('img', { name: 'Class' })).toBeInTheDocument();
    expect(screen.getAllByText('Customer')).toHaveLength(2);
  });

  it('names an imported glossary entry (a SKOS concept) as a concept, not a class', async () => {
    await i18n.changeLanguage('en');
    mockFetch({ [TERM_IRI]: 'concept', [CLASS_IRI]: 'class' });
    render(<MemoryRouter><LinkedConceptChips links={links} /></MemoryRouter>);

    expect(await screen.findByRole('img', { name: 'Concept' })).toBeInTheDocument();
    expect(await screen.findByRole('img', { name: 'Class' })).toBeInTheDocument();
  });

  it('shows no marker when the concept details cannot be read', async () => {
    await i18n.changeLanguage('en');
    mockFetch({});
    render(<MemoryRouter><LinkedConceptChips links={links} /></MemoryRouter>);

    expect(await screen.findAllByText('Customer')).toHaveLength(2);
    expect(screen.queryByRole('img', { name: 'Term' })).toBeNull();
    expect(screen.queryByRole('img', { name: 'Class' })).toBeNull();
  });
});
