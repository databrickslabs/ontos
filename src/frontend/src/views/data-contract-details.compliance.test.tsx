/**
 * The contract details page: the Compliance button opens the template form of the
 * contract (#2157) only when a template is active for contracts, shows how many
 * mandatory fields are missing, and offers writing only to those who may edit.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { TooltipProvider } from '@/components/ui/tooltip';

import DataContractDetails from './data-contract-details';

const mocks = vi.hoisted(() => ({
  completeness: { applicable: true, passed: false, missing: ['Intended usage', 'Sensitivity'] } as
    { applicable: boolean; passed: boolean; missing: string[] } | 'denied' | 'pending',
  permissions: {
    hasPermission: (_f: string, _l: string): boolean => true,
    getPermissionLevel: (): string => 'Admin',
    isLoading: false, availableRoles: [], appliedRoleId: null,
  },
  get: vi.fn(),
  toast: vi.fn(),
}));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mocks.toast }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({
    get: mocks.get, post: vi.fn(async () => ({ data: {} })),
    put: vi.fn(async () => ({ data: {} })), delete: vi.fn(),
  }),
}));
vi.mock('@/stores/permissions-store', () => ({ usePermissions: () => mocks.permissions }));
vi.mock('@/components/common/maturity-inline', () => ({
  MaturityInline: () => null, default: () => null,
}));
// The form has its own behaviour; here only what the page hands to it matters
vi.mock('@/components/compliance/compliance-modal', () => ({
  default: ({ open, entityType, entityId, canWrite }: {
    open: boolean; entityType: string; entityId: string; canWrite: boolean;
  }) => (open
    ? <div role="dialog">{`${entityType}|${entityId}|${canWrite ? 'write' : 'read'}`}</div>
    : null),
}));

const COMPLETENESS_URL = '/api/compliance-templates/entities/data_contract/c-1/completeness';

function json(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), {
    status: 200, headers: { 'Content-Type': 'application/json' },
  }));
}

function renderPage() {
  mocks.get.mockImplementation(async (url?: string) => {
    if (url === COMPLETENESS_URL) {
      if (mocks.completeness === 'pending') return new Promise(() => {});
      return mocks.completeness === 'denied'
        ? { data: null, error: 'forbidden' }
        : { data: mocks.completeness };
    }
    return url?.startsWith('/api/lifecycle') ? { data: null, error: 'not found' } : { data: [] };
  });
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => (
    String(input) === '/api/data-contracts/c-1'
      ? json({ id: 'c-1', name: 'Orders Contract', version: '1.0.0', status: 'draft',
               apiVersion: 'v3.2.0', kind: 'DataContract', schema: [] })
      : json([])
  )));
  render(
    <TooltipProvider>
      <MemoryRouter initialEntries={['/data-contracts/c-1']}>
        <Routes>
          <Route path="/data-contracts/:contractId" element={<DataContractDetails />} />
        </Routes>
      </MemoryRouter>
    </TooltipProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  mocks.get.mockReset();
  mocks.completeness = {
    applicable: true, passed: false, missing: ['Intended usage', 'Sensitivity'],
  };
  mocks.permissions.hasPermission = () => true;
  mocks.permissions.getPermissionLevel = () => 'Admin';
});

describe('DataContractDetails compliance', () => {
  it('opens the contract form from the Compliance button, with the missing count', async () => {
    renderPage();

    const button = await screen.findByRole('button', { name: /Compliance/ });
    expect(button).toHaveTextContent('2');
    fireEvent.click(button);

    expect(await screen.findByRole('dialog')).toHaveTextContent('data_contract|c-1|write');
  });

  it('shows no count when the mandatory fields are complete', async () => {
    mocks.completeness = { applicable: true, passed: true, missing: [] };
    renderPage();

    const button = await screen.findByRole('button', { name: /Compliance/ });
    expect(button).not.toHaveTextContent(/\d/);
  });

  it('has no button when no template is active for contracts', async () => {
    mocks.completeness = { applicable: false, passed: true, missing: [] };
    renderPage();

    await screen.findByText('Orders Contract');
    await waitFor(() => expect(mocks.get).toHaveBeenCalledWith(COMPLETENESS_URL));
    expect(screen.queryByRole('button', { name: /Compliance/ })).not.toBeInTheDocument();
  });

  it('has no button for a user who may not read the values', async () => {
    mocks.completeness = 'denied';
    renderPage();

    await screen.findByText('Orders Contract');
    await waitFor(() => expect(mocks.get).toHaveBeenCalledWith(COMPLETENESS_URL));
    expect(screen.queryByRole('button', { name: /Compliance/ })).not.toBeInTheDocument();
  });

  it('shows the contract before the compliance status has loaded', async () => {
    mocks.completeness = 'pending';
    renderPage();

    expect(await screen.findByText('Orders Contract')).toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledWith(COMPLETENESS_URL);
  });

  it.each(['data-contracts', 'compliance-template-values'])(
    'opens the form read-only without write rights on %s', async (writable) => {
      mocks.permissions.hasPermission = (feature: string, level: string) =>
        level === 'Read-only' || feature !== writable;
      mocks.permissions.getPermissionLevel = () => 'Read-only';
      renderPage();

      fireEvent.click(await screen.findByRole('button', { name: /Compliance/ }));
      expect(await screen.findByRole('dialog')).toHaveTextContent('data_contract|c-1|read');
    },
  );
});
