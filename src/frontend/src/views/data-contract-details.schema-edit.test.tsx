/**
 * Saving the schema edit dialog keeps the contract's columns on the page: the
 * schema cache is cleared after the contract reloads, and the columns must
 * load again (they vanished before).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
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
// Panels around the schema that need their own data
vi.mock('@/components/common/maturity-inline', () => ({ MaturityInline: () => null, default: () => null }));
// The dialog itself is tested on its own; here it only submits what it got
vi.mock('@/components/data-contracts/schema-form-dialog', () => ({
  default: ({ isOpen, initial, onSubmit }: { isOpen: boolean; initial?: unknown; onSubmit: (s: unknown) => Promise<void> }) =>
    isOpen ? <button onClick={() => onSubmit(initial)}>submit-schema</button> : null,
}));

const CONTRACT = {
  id: 'c-1',
  name: 'Orders Contract',
  version: '1.0.0',
  status: 'draft',
  apiVersion: 'v3.0.2',
  kind: 'DataContract',
  schema: [{ name: 'orders', physicalName: 'orders', propertyCount: 2, properties: [] }],
};
const COLUMNS = [
  { name: 'order_id', logicalType: 'string' },
  { name: 'amount', logicalType: 'number' },
];

function json(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));
}

afterEach(() => vi.unstubAllGlobals());

describe('DataContractDetails schema edit', () => {
  it('shows the columns again after the schema edit is saved', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/data-contracts/c-1' && init?.method === 'PUT') return json(CONTRACT);
      if (url === '/api/data-contracts/c-1') return json(CONTRACT);
      if (url.startsWith('/api/data-contracts/c-1/schemas/orders/properties')) return json({ items: COLUMNS, total: COLUMNS.length });
      return json([]);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <TooltipProvider>
        <MemoryRouter initialEntries={['/data-contracts/c-1']}>
          <Routes>
            <Route path="/data-contracts/:contractId" element={<DataContractDetails />} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>,
    );

    expect(await screen.findByText('order_id')).toBeInTheDocument();

    // Open the schema edit dialog (the pencil next to the schema) and save it
    const editButton = (await screen.findAllByRole('button')).find((b) =>
      b.querySelector('svg.lucide-pencil') && b.closest('[class*="card"], div')?.textContent?.includes('orders'),
    );
    expect(editButton).toBeDefined();
    fireEvent.click(editButton!);
    fireEvent.click(await screen.findByText('submit-schema'));

    await waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(true));
    // The contract reloads and the columns come back
    await waitFor(() => expect(screen.getByText('order_id')).toBeInTheDocument(), { timeout: 3000 });
    expect(screen.getByText('amount')).toBeInTheDocument();
  });
});
