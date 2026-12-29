/**
 * Concept badges on a contract (column-level and schema-level) open the
 * concept's glossary page, not a Data Catalog search (#883).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { TooltipProvider } from '@/components/ui/tooltip';

import DataContractDetails from './data-contract-details';

const mocks = vi.hoisted(() => ({
  toast: vi.fn(),
  canReadSemantic: true,
  // The lifecycle reads of the status badge answer nothing here
  get: vi.fn(async (url?: string) => (
    url?.startsWith('/api/lifecycle') ? { data: null, error: 'not found' } : { data: [] }
  )),
  permissions: { hasPermission: (feature: string) => feature !== 'semantic-models' || mocks.canReadSemantic, getPermissionLevel: () => 'Admin', isLoading: false, availableRoles: [], appliedRoleId: null },
}));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mocks.toast }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mocks.get, post: vi.fn(async () => ({ data: {} })), put: vi.fn(async () => ({ data: {} })), delete: vi.fn() }),
}));
vi.mock('@/stores/permissions-store', () => ({ usePermissions: () => mocks.permissions }));
vi.mock('@/components/common/maturity-inline', () => ({ MaturityInline: () => null, default: () => null }));

vi.mock('@/components/data-contracts/schema-form-dialog', () => ({
  default: ({ isOpen, initial, onSubmit }: any) => isOpen ? <div>
    <pre data-testid="schema-initial">{JSON.stringify(initial)}</pre>
    <button onClick={() => onSubmit(initial)}>Save schema test</button>
  </div> : null,
}));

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

function renderContract(columns: any[] = COLUMNS, links?: any[], linkResult: 'success' | 'failure' | 'pending' | 'partial-failure' | 'malformed' = 'success') {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url === '/api/data-contracts/c-1') return json(CONTRACT);
    if (url.startsWith('/api/data-contracts/c-1/schemas/customers/properties')) return json({ items: columns, total: columns.length });
    if (url.startsWith('/api/semantic-links/entity-prefix?entity_type=data_contract_property&')) {
      if (linkResult === 'pending') return new Promise<Response>(() => {});
      if (linkResult === 'malformed') return json({ items: [] });
      if (linkResult === 'failure' || (linkResult === 'partial-failure' && decodeURIComponent(url).includes('/property/'))) {
        return Promise.resolve(new Response('Unavailable', { status: 503 }));
      }
      return json(links || [{ id: 'l-1', entity_id: 'c-1#customers#email', entity_type: 'data_contract_property', iri: PROPERTY_IRI, label: 'Customer Email' }]);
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

beforeEach(() => { mocks.canReadSemantic = true; });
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


it('keys root badges and recursively enriches editor paths without mixing documentation', async () => {
  const semanticType = 'http://databricks.com/ontology/uc/semanticAssignment';
  const doc = { url: 'urn:test:documentation', type: 'documentation' };
  const columns = [{ name: 'id', logicalType: 'string' }, {
    name: 'payload', logicalType: 'object', properties: [{
      name: 'id', logicalType: 'string', authoritativeDefinitions: [doc],
      properties: [{ name: 'id', logicalType: 'string' }],
    }],
  }, { name: 'payload.id', logicalType: 'string' }];
  const links = [
    ['c-1#customers#id', 'Root concept'],
    ['c-1/property/customers/payload/id', 'Nested concept'],
    ['c-1/property/customers/payload/id/id', 'Deep concept'],
    ['c-1#customers#payload.id', 'Literal concept'],
  ].map(([entity_id, label], index) => ({ id: String(index), entity_id, label, iri: `urn:test:${index}`, entity_type: 'data_contract_property' }));
  renderContract(columns, links);
  const cell = (await screen.findByText('id')).closest('td')!;
  expect(await within(cell).findByText('Root concept')).toBeInTheDocument();
  expect(within(cell).queryByText('Nested concept')).not.toBeInTheDocument();
  expect(within(cell).queryByText('Deep concept')).not.toBeInTheDocument();
  const literalCell = screen.getByText('payload.id').closest('td')!;
  expect(await within(literalCell).findByText('Literal concept')).toBeInTheDocument();
  const editButton = screen.getAllByRole('button', { name: '' }).find(button => button.querySelector('svg.lucide-pencil'))!;
  expect(editButton).toBeDefined();
  fireEvent.click(editButton);
  const initial = JSON.parse((await screen.findByTestId('schema-initial')).textContent!);
  expect(initial.properties[0].semanticConcepts).toEqual([{ iri: 'urn:test:0', label: 'Root concept' }]);
  expect(initial.properties[1].properties[0].authoritativeDefinitions).toEqual([doc, { url: 'urn:test:1', type: semanticType }]);
  expect(initial.properties[1].properties[0].properties[0].semanticConcepts).toEqual([{ iri: 'urn:test:2', label: 'Deep concept' }]);
  expect(initial.properties[2].semanticConcepts).toEqual([{ iri: 'urn:test:3', label: 'Literal concept' }]);
  fireEvent.click(screen.getByText('Save schema test'));
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'PUT')).toBe(true));
  const save = vi.mocked(fetch).mock.calls.find(([, options]) => options?.method === 'PUT')!;
  expect(JSON.parse(String(save[1]?.body)).schema[0].properties).toEqual(initial.properties);
});


it.each(['no-read', 'failed-read', 'pending', 'partial-failure', 'malformed', 'successful-empty'] as const)(
  'schema editor preserves API semantics unless an authoritative read succeeds: %s', async mode => {
    mocks.canReadSemantic = mode !== 'no-read';
    const semantic = { url: 'urn:test:stored', type: 'http://databricks.com/ontology/uc/semanticAssignment' };
    const documentation = { url: 'urn:test:documentation', type: 'documentation' };
    const columns = [{ name: 'payload', logicalType: 'object', authoritativeDefinitions: [semantic],
      properties: [{ name: 'id', logicalType: 'string', authoritativeDefinitions: [documentation, semantic] }] }];
    renderContract(columns, [], mode === 'failed-read' ? 'failure'
      : mode === 'no-read' || mode === 'successful-empty' ? 'success' : mode);
    await screen.findByText('payload');
    const editButton = screen.getAllByRole('button', { name: '' }).find(button => button.querySelector('svg.lucide-pencil'))!;
    fireEvent.click(editButton);
    const initial = JSON.parse((await screen.findByTestId('schema-initial')).textContent!);
    const expectedRoot = mode === 'successful-empty' ? [] : [semantic];
    const expectedChild = mode === 'successful-empty' ? [documentation] : [documentation, semantic];
    expect(initial.properties[0].authoritativeDefinitions).toEqual(expectedRoot);
    expect(initial.properties[0].properties[0].authoritativeDefinitions).toEqual(expectedChild);
    fireEvent.click(screen.getByText('Save schema test'));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'PUT')).toBe(true));
    const save = vi.mocked(fetch).mock.calls.find(([, options]) => options?.method === 'PUT')!;
    expect(JSON.parse(String(save[1]?.body)).schema[0].properties).toEqual(initial.properties);
    if (mode === 'no-read') expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).startsWith('/api/semantic-links/entity-prefix'))).toBe(false);
  },
);
