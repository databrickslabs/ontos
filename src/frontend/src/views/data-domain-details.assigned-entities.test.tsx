/**
 * An asset listed under the domain's "Assigned entities" opens the asset's
 * detail page (#1496).
 */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom';

import DataDomainDetailsView from './data-domain-details';
import { TooltipProvider } from '@/components/ui/tooltip';

const api = vi.hoisted(() => ({
  get: vi.fn(),
  toast: vi.fn(),
}));

vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: api.get, post: vi.fn(), delete: vi.fn() }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: api.toast }) }));
vi.mock('@/hooks/use-domains', () => ({ useDomains: () => ({ domains: [], refetch: vi.fn() }) }));

function AssetPage() {
  const { assetId } = useParams();
  return <p data-testid="asset-page">{assetId}</p>;
}

describe('DataDomainDetailsView assigned entities', () => {
  it('keeps semantic concepts separate from primary and additional entity assignments', async () => {
    const contractsUrl = '/api/data-contracts?domain_id=d-1';
    const conceptIri = 'urn:concept:reporting';
    const responses: Record<string, unknown> = {
      '/api/data-domains/d-1': { id: 'd-1', name: 'Reporting domain' },
      '/api/semantic-links/entity/data_domain/d-1': [
        { id: 'link-1', entity_id: 'd-1', entity_type: 'data_domain', iri: conceptIri, label: 'Reporting concept' },
      ],
      '/api/data-products?domain_id=d-1': [
        { id: 'product-1', name: 'Primary product', primary_domain_id: 'd-1' },
        { id: 'product-2', name: 'Additional product', primary_domain_id: 'd-2' },
      ],
      [contractsUrl]: [
        { id: 'contract-1', name: 'Primary contract', primaryDomainId: 'd-1' },
        { id: 'contract-2', name: 'Additional contract', primaryDomainId: 'd-2' },
      ],
      '/api/assets?domain_id=d-1&limit=1000': { items: [
        { id: 'asset-1', name: 'Primary asset', primary_domain_id: 'd-1' },
        { id: 'asset-2', name: 'Additional asset', primary_domain_id: 'd-2' },
      ] },
    };
    api.get.mockImplementation(async (url: string) => ({ data: responses[url] ?? [] }));

    render(
      // The app root provides tooltips; panels render theirs while loading too
      <TooltipProvider>
        <MemoryRouter initialEntries={['/settings/data-domains/d-1']}>
          <Routes>
            <Route path="/settings/data-domains/:domainId" element={<DataDomainDetailsView />} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>,
    );

    expect(await screen.findByRole('link', { name: 'Reporting concept' })).toHaveAttribute(
      'href', `/concepts/search?tab=kg&path=${encodeURIComponent(conceptIri)}`,
    );
    expect(screen.getByText('Linked Business Concepts')).toBeInTheDocument();
    expect(screen.getByText('Assigned Entities')).toBeInTheDocument();
    expect(screen.queryAllByText('Linked Assets')).toHaveLength(0);
    expect(api.get.mock.calls.filter(([url]) => url === contractsUrl)).toHaveLength(1);

    for (const [kind, icon] of [['product', 'package'], ['contract', 'file-text'], ['asset', 'box']]) {
      const primary = await screen.findByText(`Primary ${kind}`);
      const additional = await screen.findByText(`Additional ${kind}`);
      expect(primary).toHaveAttribute('title', 'Primary domain');
      expect(additional).toHaveAttribute('title', 'Additional domain');
      expect(primary.querySelector('svg.lucide-star')).toBeInTheDocument();
      expect(additional.querySelector('svg.lucide-star')).not.toBeInTheDocument();
      for (const badge of [primary, additional]) {
        expect(badge.querySelector(`svg.lucide-${icon}`)).toHaveAttribute('aria-hidden', 'true');
      }
    }
  });

  it('opens an assigned asset on its detail page', async () => {
    api.get.mockImplementation(async (url: string) => {
      if (url === '/api/data-domains/d-1') return { data: { id: 'd-1', name: 'Finance' } };
      if (url.startsWith('/api/assets?')) return { data: [{ id: 'a-1', name: 'Ledger', primary_domain_id: 'd-1' }] };
      return { data: [] };
    });
    render(
      // The app root provides tooltips; panels render theirs while loading too
      <TooltipProvider>
        <MemoryRouter initialEntries={['/settings/data-domains/d-1']}>
          <Routes>
            <Route path="/settings/data-domains/:domainId" element={<DataDomainDetailsView />} />
            <Route path="/assets/:assetId" element={<AssetPage />} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>,
    );

    fireEvent.click(await screen.findByText('Ledger'));

    expect(await screen.findByTestId('asset-page')).toHaveTextContent('a-1');
  });
});
