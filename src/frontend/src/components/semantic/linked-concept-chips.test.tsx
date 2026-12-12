/**
 * "Linked concepts" chips (contracts, products, domains, assets) open the
 * concept's page in the same tab (#883).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';

import LinkedConceptChips from './linked-concept-chips';

const IRI = 'urn:glossary:sales/customer';

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{location.pathname}</div>;
}

afterEach(() => vi.unstubAllGlobals());

describe('LinkedConceptChips', () => {
  it('links each chip to /concepts/browser/{iri} and navigates in place', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('[]', { status: 200 })));
    const openSpy = vi.fn();
    vi.stubGlobal('open', openSpy);
    render(
      <MemoryRouter initialEntries={['/data-products/p-1']}>
        <Routes>
          <Route path="/data-products/:id" element={
            <LinkedConceptChips links={[{ id: 'l-1', entity_id: 'p-1', entity_type: 'data_product', iri: IRI, label: 'Customer' }]} />
          } />
          <Route path="/concepts/browser/*" element={<div>concept page</div>} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>,
    );

    const chip = screen.getByRole('link', { name: 'Customer' });
    expect(chip).toHaveAttribute('href', `/concepts/browser/${encodeURIComponent(IRI)}`);
    expect(chip).toHaveAttribute('title', IRI);
    fireEvent.click(chip);

    expect(await screen.findByText('concept page')).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(`/concepts/browser/${encodeURIComponent(IRI)}`);
    expect(openSpy).not.toHaveBeenCalled();
  });
});
