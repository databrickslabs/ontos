/**
 * Concept badges on a contract (column-level and schema-level) open the
 * concept's glossary page, not a Data Catalog search (#883).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { TooltipProvider } from '@/components/ui/tooltip';

import DataContractDetails from './data-contract-details';

const mocks = vi.hoisted(() => ({
  toast: vi.fn(),
  // The lifecycle reads of the status badge answer nothing here
  get: vi.fn(async (url?: string) => (
    url?.startsWith('/api/lifecycle') ? { data: null, error: 'not found' } : { data: [] }
  )),
  permissions: { hasPermission: () => true, getPermissionLevel: () => 'Admin', isLoading: false, availableRoles: [], appliedRoleId: null },
}));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mocks.toast }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mocks.get, post: vi.fn(async () => ({ data: {} })), put: vi.fn(async () => ({ data: {} })), delete: vi.fn() }),
}));
vi.mock('@/stores/permissions-store', () => ({ usePermissions: () => mocks.permissions }));
vi.mock('@/components/common/maturity-inline', () => ({ MaturityInline: () => null, default: () => null }));

const PROPERTY_IRI = 'urn:glossary:sales/customer-email';
const SCHEMA_IRI = 'http://example.com/ontology#Customer';

const CONTRACT = {
  id: 'c-1',
  name: 'Customers Contract',
  version: '1.0.0',
  status: 'draft',
  apiVersion: 'v3.0.2',
  kind: 'DataContract',
  schema: [{ name: 'customers', physicalName: 'customers', propertyCount: 1, properties: [] }],
};
const COLUMNS = [{ name: 'email', logicalType: 'string' }];

function json(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));
}

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{location.pathname + location.search}</div>;
}

function renderContract() {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url === '/api/data-contracts/c-1') return json(CONTRACT);
    if (url.startsWith('/api/data-contracts/c-1/schemas/customers/properties')) return json({ items: COLUMNS, total: 1 });
    if (url.startsWith('/api/semantic-links/entity-prefix/data_contract_property/')) {
      return json([{ id: 'l-1', entity_id: 'c-1#customers#email', entity_type: 'data_contract_property', iri: PROPERTY_IRI, label: 'Customer Email' }]);
    }
    if (url.startsWith('/api/semantic-links/entity/data_contract_schema/')) {
      // Label is an IRI here, so the badge falls back to the IRI's tail
      return json([{ id: 'l-2', entity_id: 'c-1#customers', entity_type: 'data_contract_schema', iri: SCHEMA_IRI, label: SCHEMA_IRI }]);
    }
    return json([]);
  }));
  const openSpy = vi.fn();
  vi.stubGlobal('open', openSpy);

  render(
    <TooltipProvider>
      <MemoryRouter initialEntries={['/data-contracts/c-1']}>
        <Routes>
          <Route path="/data-contracts/:contractId" element={<DataContractDetails />} />
          <Route path="/concepts/browser/*" element={<div>concept page</div>} />
          <Route path="/data-catalog" element={<div>data catalog</div>} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </TooltipProvider>,
  );
  return { openSpy };
}

afterEach(() => vi.unstubAllGlobals());

describe('DataContractDetails concept badges', () => {
  it('a column concept badge opens the concept page', async () => {
    const { openSpy } = renderContract();
    const cell = (await screen.findByText('email')).closest('td')!;
    const badge = await within(cell).findByText('Customer Email');
    expect(badge.closest('a')).toHaveAttribute('href', `/concepts/browser/${encodeURIComponent(PROPERTY_IRI)}`);

    fireEvent.click(badge);

    expect(await screen.findByText('concept page')).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(`/concepts/browser/${encodeURIComponent(PROPERTY_IRI)}`);
    expect(openSpy).not.toHaveBeenCalled();
  });

  it('a schema concept badge opens the concept page', async () => {
    const { openSpy } = renderContract();
    const badge = await screen.findByText('Customer');
    expect(badge).toHaveAttribute('title', SCHEMA_IRI);

    fireEvent.click(badge);

    expect(await screen.findByText('concept page')).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(`/concepts/browser/${encodeURIComponent(SCHEMA_IRI)}`);
    expect(openSpy).not.toHaveBeenCalled();
  });
});
