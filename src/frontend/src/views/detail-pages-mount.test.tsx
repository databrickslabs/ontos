/**
 * Detail pages mount their panels at once (#1661): the panels request their
 * data while the entity request is still open, and a missing entity (404)
 * shows the not-found state, with no error toasts from the panels.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { TooltipProvider } from '@/components/ui/tooltip';

import DataProductDetails from './data-product-details';
import DataContractDetails from './data-contract-details';
import DataDomainDetailsView from './data-domain-details';

type ApiResult = { data?: unknown; error?: string | null; status?: number };

const mocks = vi.hoisted(() => ({
  toast: vi.fn(),
  get: vi.fn(),
  permissions: {
    hasPermission: (() => true) as () => boolean,
    getPermissionLevel: () => 'Admin',
    isLoading: false,
    availableRoles: [],
    appliedRoleId: null,
  },
}));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mocks.toast }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({
    get: mocks.get,
    post: vi.fn(async () => ({ data: {} })),
    put: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(async () => ({ data: {} })),
  }),
}));
vi.mock('@/stores/permissions-store', () => ({ usePermissions: () => mocks.permissions }));
// Its report is a structured object; this test is about when the panels mount
vi.mock('@/components/common/maturity-inline', () => ({ MaturityInline: () => null, default: () => null }));
vi.mock('@/hooks/use-domains', () => ({ useDomains: () => ({ domains: [], refetch: vi.fn(), getDomainName: () => '' }) }));

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

/** URLs requested through useApi().get and fetch, in order. */
let requested: string[] = [];

/**
 * Routes requests: the entity URL answers once `resolveEntity` is called;
 * everything else answers at once, with a server error when `panelsFail`.
 */
function stubRequests(entityUrl: string, panelsFail = false) {
  requested = [];
  const entity = deferred<ApiResult>();
  const entityFetch = deferred<Response>();
  mocks.get.mockImplementation(async (url: string): Promise<ApiResult> => {
    requested.push(url);
    if (url === entityUrl) return entity.promise;
    if (panelsFail) return { data: null, error: 'Server error', status: 500 };
    // No data: the panels show their empty states
    return { data: null };
  });
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requested.push(url);
      if (url === entityUrl) return entityFetch.promise;
      if (panelsFail) return jsonResponse({ detail: 'Server error' }, 500);
      if (url.startsWith('/api/business-lineage/')) return jsonResponse({ nodes: [], edges: [] });
      return jsonResponse([]);
    }),
  );
  return {
    /** Answer the entity request (useApi or fetch, whichever the page used) */
    resolveEntity: (body: unknown, status = 200) => {
      entity.resolve(status === 200 ? { data: body } : { data: null, error: 'Not found', status });
      entityFetch.resolve(jsonResponse(status === 200 ? body : { detail: 'Not found' }, status));
    },
  };
}

function renderAt(path: string, route: string, element: React.ReactNode) {
  return render(
    <TooltipProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={route} element={element} />
        </Routes>
      </MemoryRouter>
    </TooltipProvider>,
  );
}

const requestedStartingWith = (prefix: string) => requested.some((u) => u.startsWith(prefix));

beforeEach(() => {
  // Large view: every panel the page has
  localStorage.setItem('data-product-view-mode', 'large');
  localStorage.setItem('data-contract-view-mode', 'large');
});

afterEach(() => {
  mocks.permissions.isLoading = false;
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('DataProductDetails (#1661)', () => {
  const ENTITY = '/api/data-products/p-1';

  it('mounts its panels before the product has loaded', async () => {
    const { resolveEntity } = stubRequests(ENTITY);
    renderAt('/data-products/p-1', '/data-products/:productId', <DataProductDetails />);

    // Panel requests go out while the product request is still open
    await waitFor(() => {
      expect(requestedStartingWith('/api/business-owners/by-object/data_product?object_id=p-1')).toBe(true);
      expect(requestedStartingWith('/api/entities/data_product/rich-texts?entity_id=p-1')).toBe(true);
      expect(requestedStartingWith('/api/entities/data_product/p-1/cost-items')).toBe(true);
    });
    expect(requested).toContain(ENTITY);
    // The header shows the sample in skeleton mode, not the product
    expect(screen.queryByText('Orders product')).not.toBeInTheDocument();
    expect(document.querySelector('[data-skeleton]')).not.toBeNull();

    resolveEntity({ id: 'p-1', name: 'Orders product', status: 'draft', apiVersion: 'v1.0.0', kind: 'DataProduct' });
    expect(await screen.findByText('Orders product')).toBeInTheDocument();
  });

  it('keeps the product actions as bones until the permissions are known', async () => {
    mocks.permissions.isLoading = true;
    const { resolveEntity } = stubRequests(ENTITY);
    const view = renderAt('/data-products/p-1', '/data-products/:productId', <DataProductDetails />);
    resolveEntity({ id: 'p-1', name: 'Orders product', status: 'draft', apiVersion: 'v1.0.0', kind: 'DataProduct' });
    expect(await screen.findByText('Orders product')).toBeInTheDocument();
    // Loaded, but the permissions aren't: no action can be reached
    expect(screen.queryByRole('button', { name: /^Edit$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Delete$/ })).not.toBeInTheDocument();

    mocks.permissions.isLoading = false;
    view.rerender(
      <TooltipProvider>
        <MemoryRouter initialEntries={['/data-products/p-1']}>
          <Routes>
            <Route path="/data-products/:productId" element={<DataProductDetails />} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>,
    );
    expect(await screen.findByRole('button', { name: /^Edit$/ })).toBeEnabled();
  });

  it('offers Manage lineage only once the product has loaded', async () => {
    const { resolveEntity } = stubRequests(ENTITY);
    renderAt('/data-products/p-1', '/data-products/:productId', <DataProductDetails />);
    await waitFor(() => expect(requested).toContain(ENTITY));
    expect(screen.queryByRole('button', { name: /Manage Lineage/i })).not.toBeInTheDocument();

    resolveEntity({ id: 'p-1', name: 'Orders product', status: 'draft', apiVersion: 'v1.0.0', kind: 'DataProduct' });
    expect(await screen.findByText('Orders product')).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /Manage Lineage/i })).toBeInTheDocument();
  });

  it('loads the product once reading is granted after a denial', async () => {
    const allowed = mocks.permissions.hasPermission;
    mocks.permissions.hasPermission = () => false;
    try {
      const { resolveEntity } = stubRequests(ENTITY);
      const view = renderAt('/data-products/p-1', '/data-products/:productId', <DataProductDetails />);
      expect(await screen.findByText(/permission/i)).toBeInTheDocument();
      const before = requested.filter((u) => u === ENTITY).length;

      // E.g. a role switch grants reading
      mocks.permissions.hasPermission = allowed;
      view.rerender(
        <TooltipProvider>
          <MemoryRouter initialEntries={['/data-products/p-1']}>
            <Routes>
              <Route path="/data-products/:productId" element={<DataProductDetails />} />
            </Routes>
          </MemoryRouter>
        </TooltipProvider>,
      );
      await waitFor(() => expect(requested.filter((u) => u === ENTITY).length).toBeGreaterThan(before));
      resolveEntity({ id: 'p-1', name: 'Orders product', status: 'draft', apiVersion: 'v1.0.0', kind: 'DataProduct' });
      expect(await screen.findByText('Orders product')).toBeInTheDocument();
    } finally {
      mocks.permissions.hasPermission = allowed;
    }
  });

  it('shows not found for a missing product, with no toasts from the panels', async () => {
    const { resolveEntity } = stubRequests(ENTITY, true);
    renderAt('/data-products/p-1', '/data-products/:productId', <DataProductDetails />);
    // The panels fail first, while the product is still loading
    await waitFor(() => expect(requestedStartingWith('/api/business-owners/by-object/data_product')).toBe(true));

    resolveEntity(null, 404);
    expect(await screen.findByText('Data product not found')).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 0));
    expect(mocks.toast).not.toHaveBeenCalled();
  });
});

describe('DataContractDetails (#1661)', () => {
  const ENTITY = '/api/data-contracts/c-1';

  it('mounts its panels before the contract has loaded', async () => {
    const { resolveEntity } = stubRequests(ENTITY);
    renderAt('/data-contracts/c-1', '/data-contracts/:contractId', <DataContractDetails />);

    await waitFor(() => {
      expect(requestedStartingWith('/api/business-owners/by-object/data_contract?object_id=c-1')).toBe(true);
      expect(requestedStartingWith('/api/entities/data_contract/rich-texts?entity_id=c-1')).toBe(true);
      expect(requestedStartingWith('/api/entities/data_contract/c-1/quality-items')).toBe(true);
    });
    expect(requested).toContain(ENTITY);
    expect(screen.queryByText('Orders contract')).not.toBeInTheDocument();
    expect(document.querySelector('[data-skeleton]')).not.toBeNull();

    resolveEntity({ id: 'c-1', name: 'Orders contract', version: '1.0.0', status: 'draft', apiVersion: 'v3.0.2', kind: 'DataContract', schema: [] });
    expect(await screen.findByText('Orders contract')).toBeInTheDocument();
  });

  it('switches to another version while a later schema is selected', async () => {
    requested = [];
    const v2 = deferred<Response>();
    const schemas = ['orders', 'customers', 'returns'].map((name) => ({ name, physicalName: name, properties: [] }));
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === '/api/data-contracts/c-1') {
          return jsonResponse({ id: 'c-1', name: 'Orders contract', version: '1.0.0', status: 'draft', apiVersion: 'v3.0.2', kind: 'DataContract', schema: schemas });
        }
        if (url === '/api/data-contracts/c-2') return v2.promise;
        return jsonResponse([]);
      }),
    );
    mocks.get.mockImplementation(async () => ({ data: null }));
    function Switch() {
      const navigate = useNavigate();
      return <button onClick={() => navigate('/data-contracts/c-2')}>to-v2</button>;
    }
    render(
      <TooltipProvider>
        <MemoryRouter initialEntries={['/data-contracts/c-1']}>
          <Switch />
          <Routes>
            <Route path="/data-contracts/:contractId" element={<DataContractDetails />} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: /^returns/ }));
    fireEvent.click(screen.getByRole('button', { name: 'to-v2' }));
    // The sample (two schemas) renders while version 2 loads, without crashing
    await waitFor(() => expect(document.querySelector('[data-skeleton]')).not.toBeNull());
    v2.resolve(jsonResponse({ id: 'c-2', name: 'Orders contract v2', version: '2.0.0', status: 'draft', apiVersion: 'v3.0.2', kind: 'DataContract', schema: schemas }));
    expect(await screen.findByText('Orders contract v2')).toBeInTheDocument();
    // Version 2 opens on its first schema
    expect(screen.getByRole('button', { name: /^orders/ }).className).toContain('border-primary');
  });

  it('shows not found for a missing contract, with no toasts from the panels', async () => {
    const { resolveEntity } = stubRequests(ENTITY, true);
    renderAt('/data-contracts/c-1', '/data-contracts/:contractId', <DataContractDetails />);
    await waitFor(() => expect(requestedStartingWith('/api/business-owners/by-object/data_contract')).toBe(true));

    resolveEntity(null, 404);
    expect(await screen.findByText('Contract not found.')).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 0));
    expect(mocks.toast).not.toHaveBeenCalled();
  });
});

describe('DataDomainDetailsView (#1661)', () => {
  const ENTITY = '/api/data-domains/d-1';

  it('mounts its panels before the domain has loaded', async () => {
    const { resolveEntity } = stubRequests(ENTITY);
    renderAt('/settings/data-domains/d-1', '/settings/data-domains/:domainId', <DataDomainDetailsView />);

    await waitFor(() => {
      expect(requestedStartingWith('/api/business-owners/by-object/data_domain?object_id=d-1')).toBe(true);
      expect(requestedStartingWith('/api/entities/data_domain/rich-texts?entity_id=d-1')).toBe(true);
    });
    expect(requested).toContain(ENTITY);
    expect(screen.queryByText('Reporting domain')).not.toBeInTheDocument();
    expect(document.querySelector('[data-skeleton]')).not.toBeNull();

    resolveEntity({ id: 'd-1', name: 'Reporting domain' });
    expect(await screen.findByText('Reporting domain')).toBeInTheDocument();
  });

  it('shows not found for a missing domain, with no toasts from the panels', async () => {
    const { resolveEntity } = stubRequests(ENTITY, true);
    renderAt('/settings/data-domains/d-1', '/settings/data-domains/:domainId', <DataDomainDetailsView />);
    await waitFor(() => expect(requestedStartingWith('/api/business-owners/by-object/data_domain')).toBe(true));

    resolveEntity(null, 404);
    expect(await screen.findByText('Data domain not found or could not be loaded.')).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 0));
    expect(mocks.toast).not.toHaveBeenCalled();
  });
});
