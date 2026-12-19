/**
 * A product fetch that finishes after the user has left the page must not
 * overwrite the next page's breadcrumb title (#883).
 *
 * How it happens: the details fetch starts while permissions are still
 * loading and runs again once they load. When the first run finishes after
 * the second has started, its `finally` clears the loading state, so the page
 * (linked-concept chips included) shows while the second run is still waiting
 * on the subscription lookup. Clicking a chip then leaves the page, and the
 * second run used to set "<product name>" over the concept page's title.
 *
 * A page that doesn't fetch the same product again once permissions load (the
 * skeleton stack's stale-response guard, #1661) reads the subscription once.
 * The test accepts either: in both cases the title must stay the concept's.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { useEffect, useSyncExternalStore } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { TooltipProvider } from '@/components/ui/tooltip';
import useBreadcrumbStore from '@/stores/breadcrumb-store';

const mocks = vi.hoisted(() => {
  const gate = () => {
    let release: () => void = () => {};
    const promise = new Promise<void>((resolve) => { release = resolve; });
    return { promise, release: () => release() };
  };
  // One gate per details run: each waits on its subscription lookup
  const gates = [gate(), gate()];
  const listeners = new Set<() => void>();
  const state = { permissionsLoading: true, subscriptionCalls: 0 };
  return {
    toast: vi.fn(),
    gates,
    listeners,
    state,
    finishPermissions: () => {
      state.permissionsLoading = false;
      listeners.forEach((l) => l());
    },
  };
});

const IRI = 'urn:glossary:sales/customer';
const PRODUCT = { id: 'p-1', name: 'Orders Product', version: '1.0.0', status: 'draft', apiVersion: 'v1.0.0', kind: 'DataProduct' };

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mocks.toast }) }));
// One stable API object: effects depend on `get`, so a new one per render
// would refetch forever.
const api = vi.hoisted(() => ({
  get: async (url: string) => {
    if (url === '/api/data-products/p-1') return { data: PRODUCT };
    if (url === '/api/semantic-links/entity/data_product/p-1') {
      return { data: [{ id: 'l-1', entity_id: 'p-1', entity_type: 'data_product', iri: IRI, label: 'Customer' }] };
    }
    if (url === '/api/data-products/p-1/subscription') {
      const run = mocks.state.subscriptionCalls;
      mocks.state.subscriptionCalls += 1;
      await mocks.gates[run].promise;
      return { data: { subscribed: false } };
    }
    return { data: null };
  },
  post: vi.fn(async () => ({ data: {} })),
  put: vi.fn(async () => ({ data: {} })),
  delete: vi.fn(async () => ({ data: {} })),
}));
vi.mock('@/hooks/use-api', () => ({ useApi: () => api }));
// Panels around the page fetch their own data; they are irrelevant here.
const { Stub } = vi.hoisted(() => ({ Stub: () => null }));
vi.mock('@/components/common/maturity-inline', () => ({ MaturityInline: Stub, default: Stub }));
vi.mock('@/components/lineage', () => ({ BusinessLineageView: Stub }));
vi.mock('@/components/common/lineage-editor', () => ({ LineageEditor: Stub }));
vi.mock('@/components/common/entity-tree-panel', () => ({ EntityTreePanel: Stub }));
vi.mock('@/components/metadata/entity-metadata-panel', () => ({ default: Stub }));
vi.mock('@/components/costs/entity-costs-panel', () => ({ default: Stub }));
vi.mock('@/components/quality/entity-quality-panel', () => ({ default: Stub }));
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => {
    const isLoading = useSyncExternalStore(
      (l) => { mocks.listeners.add(l); return () => mocks.listeners.delete(l); },
      () => mocks.state.permissionsLoading,
    );
    return { hasPermission: () => true, getPermissionLevel: () => 'Admin', isLoading, availableRoles: [], appliedRoleId: null };
  },
}));

import DataProductDetails from './data-product-details';

function ConceptPage() {
  const setDynamicTitle = useBreadcrumbStore((s) => s.setDynamicTitle);
  // Stands in for the concept page setting its own title
  useEffect(() => { setDynamicTitle('Concept: Customer'); }, [setDynamicTitle]);
  return <div>concept page</div>;
}

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

afterEach(() => vi.unstubAllGlobals());

describe('DataProductDetails breadcrumb', () => {
  it('does not set its title after the user navigated away', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } })));
    render(
      <TooltipProvider>
        <MemoryRouter initialEntries={['/data-products/p-1']}>
          <Routes>
            <Route path="/data-products/:productId" element={<DataProductDetails />} />
            <Route path="/concepts/browser/*" element={<ConceptPage />} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>,
    );
    await flush();
    // Permissions arrive while the first run waits: the fetch may run again
    // (2 subscription reads), or not when the page skips a refetch of the
    // same product (1)
    await act(async () => { mocks.finishPermissions(); });
    await flush();
    expect([1, 2]).toContain(mocks.state.subscriptionCalls);
    // The first run finishes first and shows the page; a second one still waits
    await act(async () => { mocks.gates[0].release(); });

    const chip = await screen.findByRole('link', { name: 'Customer' });
    expect(chip).toHaveAttribute('href', `/concepts/browser/${encodeURIComponent(IRI)}`);
    fireEvent.click(chip);
    expect(await screen.findByText('concept page')).toBeInTheDocument();
    expect(useBreadcrumbStore.getState().dynamicTitle).toBe('Concept: Customer');

    // Any pending product fetch now finishes; it must leave the title alone
    await act(async () => { mocks.gates.forEach((g) => g.release()); });
    await flush();
    expect(useBreadcrumbStore.getState().dynamicTitle).toBe('Concept: Customer');
  });
});
