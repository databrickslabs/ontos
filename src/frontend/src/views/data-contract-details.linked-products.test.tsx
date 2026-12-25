/**
 * Switching to another contract without leaving the page (e.g. from global
 * search) must not keep showing the previous contract's linked products while
 * the new ones load, and a late response for the previous contract is dropped.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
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

function contract(id: string, name: string) {
  return { id, name, version: '1.0.0', status: 'draft', apiVersion: 'v3.0.2', kind: 'DataContract', schema: [] };
}

function json(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
}

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

function GoTo({ to }: { to: string }) {
  const navigate = useNavigate();
  return <button onClick={() => navigate(to)}>go-{to}</button>;
}

afterEach(() => vi.unstubAllGlobals());

function setup(c1Products: Promise<Response>, c2Products: Promise<Response>) {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url === '/api/data-contracts/c-1') return Promise.resolve(json(contract('c-1', 'Orders Contract')));
    if (url === '/api/data-contracts/c-2') return Promise.resolve(json(contract('c-2', 'Returns Contract')));
    if (url === '/api/data-products/by-contract/c-1') return c1Products;
    if (url === '/api/data-products/by-contract/c-2') return c2Products;
    return Promise.resolve(json([]));
  });
  vi.stubGlobal('fetch', fetchMock);
  render(
    <TooltipProvider>
      <MemoryRouter initialEntries={['/data-contracts/c-1']}>
        <GoTo to="/data-contracts/c-2" />
        <Routes>
          <Route path="/data-contracts/:contractId" element={<DataContractDetails />} />
        </Routes>
      </MemoryRouter>
    </TooltipProvider>,
  );
  return fetchMock;
}

async function switchToC2(fetchMock: ReturnType<typeof vi.fn>) {
  // Wait for c-1 to render, so the switch happens on a loaded page
  expect((await screen.findAllByText('Orders Contract', undefined, { timeout: 3000 })).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByText('go-/data-contracts/c-2'));
  await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/data-products/by-contract/c-2'));
}

describe('DataContractDetails linked products', () => {
  it("drops the previous contract's products while the next ones load", async () => {
    const c2Products = deferred<Response>();
    const fetchMock = setup(Promise.resolve(json([{ id: 'p-1', name: 'Alpha Product' }])), c2Products.promise);

    expect(await screen.findByText('Alpha Product')).toBeInTheDocument();
    await switchToC2(fetchMock);
    expect(screen.queryByText('Alpha Product')).toBeNull();

    await act(async () => { c2Products.resolve(json([{ id: 'p-2', name: 'Beta Product' }])); });
    expect(await screen.findByText('Beta Product')).toBeInTheDocument();
  });

  it("ignores a late answer for the previous contract", async () => {
    const c1Products = deferred<Response>();
    const fetchMock = setup(c1Products.promise, Promise.resolve(json([{ id: 'p-2', name: 'Beta Product' }])));

    await switchToC2(fetchMock);
    expect(await screen.findByText('Beta Product')).toBeInTheDocument();

    await act(async () => { c1Products.resolve(json([{ id: 'p-1', name: 'Alpha Product' }])); });
    expect(screen.queryByText('Alpha Product')).toBeNull();
    expect(screen.getByText('Beta Product')).toBeInTheDocument();
  });
});
