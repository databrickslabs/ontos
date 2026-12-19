/**
 * The contract details page: the Context section saves the contract's context
 * with the update API (`{}` clears it), and only for those who may edit; and
 * Infer from Asset adds the inferred tables as the contract's schemas (both
 * were covered only by the tests of the deleted contract wizard).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { TooltipProvider } from '@/components/ui/tooltip';
import type { InferredSchemaObject } from '@/components/data-contracts/infer-from-asset-dialog';

import DataContractDetails from './data-contract-details';

const mocks = vi.hoisted(() => ({
  toast: vi.fn(),
  get: vi.fn(async (url?: string) => (
    url?.startsWith('/api/lifecycle') ? { data: null, error: 'not found' } : { data: [] }
  )),
  permissions: {
    hasPermission: (_f: string, _l: string): boolean => true,
    getPermissionLevel: (): string => 'Admin',
    isLoading: false, availableRoles: [], appliedRoleId: null,
  },
  inferred: [] as InferredSchemaObject[],
}));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mocks.toast }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mocks.get, post: vi.fn(async () => ({ data: {} })), put: vi.fn(async () => ({ data: {} })), delete: vi.fn() }),
}));
vi.mock('@/stores/permissions-store', () => ({ usePermissions: () => mocks.permissions }));
vi.mock('@/components/common/maturity-inline', () => ({ MaturityInline: () => null, default: () => null }));
// The asset picker is tested on its own; here it hands over the inferred tables
vi.mock('@/components/data-contracts/infer-from-asset-dialog', () => ({
  default: ({ isOpen, onInfer }: { isOpen: boolean; onInfer: (s: InferredSchemaObject[]) => void }) =>
    isOpen ? <button onClick={() => onInfer(mocks.inferred)}>select-asset</button> : null,
}));

const CONTEXT = {
  instructions: 'Use for churn only.',
  constraints: [{ id: 'c-1', constraint: 'Do not join to marketing_events.' }],
};

function contract(overrides: Record<string, unknown> = {}) {
  return {
    id: 'c-1', name: 'Orders Contract', version: '1.0.0', status: 'draft',
    apiVersion: 'v3.2.0', kind: 'DataContract', schema: [], context: CONTEXT, ...overrides,
  };
}

function json(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));
}

function renderPage(body: Record<string, unknown>) {
  let current = body;
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === '/api/data-contracts/c-1' && init?.method === 'PUT') {
      const update = JSON.parse(String(init.body));
      current = { ...current, ...update, context: Object.keys(update.context ?? {}).length ? update.context : undefined };
      return json(current);
    }
    if (url === '/api/data-contracts/c-1') return json(current);
    if (url === '/api/data-contracts/c-1/schemas' && init?.method === 'POST') return json({});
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
  return fetchMock;
}

const puts = (fetchMock: ReturnType<typeof vi.fn>) => fetchMock.mock.calls
  .filter(([url, init]) => String(url) === '/api/data-contracts/c-1' && init?.method === 'PUT')
  .map(([, init]) => JSON.parse(String(init!.body)));

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.removeItem('data-contract-view-mode');
  mocks.permissions.hasPermission = () => true;
  mocks.permissions.getPermissionLevel = () => 'Admin';
});

describe('DataContractDetails context', () => {
  it('clears the context with {} through the update API', async () => {
    const fetchMock = renderPage(contract());

    const section = (await screen.findByText('Use for churn only.')).closest('[data-section="context"]') as HTMLElement;
    expect(section).not.toBeNull();
    fireEvent.click(within(section).getByRole('button', { name: 'Edit Context' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByDisplayValue('Use for churn only.'), { target: { value: '' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(puts(fetchMock)).toEqual([{ context: {} }]));
    expect(await screen.findByText('No context defined.')).toBeInTheDocument();
  });

  it('saves an edited context through the update API', async () => {
    const fetchMock = renderPage(contract());

    fireEvent.click(await screen.findByRole('button', { name: 'Edit Context' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByDisplayValue('Use for churn only.'), { target: { value: 'Use for LTV.' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(puts(fetchMock)).toEqual([{
      context: { ...CONTEXT, instructions: 'Use for LTV.', verifiedStatements: [] },
    }]));
    expect(await screen.findByText('Use for LTV.')).toBeInTheDocument();
  });

  it('shows the context read-only to a reader', async () => {
    mocks.permissions.hasPermission = (_f: string, level: string) => level === 'Read-only';
    mocks.permissions.getPermissionLevel = () => 'Read-only';
    // A reader's default view is S, which has no Context section
    localStorage.setItem('data-contract-view-mode', 'large');
    renderPage(contract());

    expect(await screen.findByText('Use for churn only.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Edit Context' })).not.toBeInTheDocument();
  });

  it('shows the context read-only on a contract not editable in place', async () => {
    mocks.permissions.getPermissionLevel = () => 'Read/Write';
    renderPage(contract({ status: 'active' }));

    expect(await screen.findByText('Use for churn only.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Edit Context' })).not.toBeInTheDocument();
  });
});

describe('DataContractDetails infer from asset', () => {
  it('adds each inferred table as a schema with its columns', async () => {
    mocks.inferred = [{
      name: 'table_a', physicalName: 's3://bucket/tables/a', description: 'Entries.',
      physicalType: 'DELTA',
      properties: [
        { name: 'id', physicalType: 'int', logicalType: 'integer', required: true, description: 'Id.', partitioned: false },
        { name: 'day', physicalType: 'date', logicalType: '', required: false, description: '', partitioned: true },
      ],
    }, {
      name: 'table_b', physicalName: '', description: '', physicalType: '', properties: [],
    }];
    const fetchMock = renderPage(contract({ context: undefined }));

    // The header's button (the empty state repeats it)
    fireEvent.click((await screen.findAllByRole('button', { name: /Infer from Asset/ }))[0]);
    fireEvent.click(await screen.findByText('select-asset'));

    await waitFor(() => expect(mocks.toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Schema inferred successfully',
    })));
    const added = fetchMock.mock.calls
      .filter(([url, init]) => String(url) === '/api/data-contracts/c-1/schemas' && init?.method === 'POST')
      .map(([, init]) => JSON.parse(String(init!.body)));
    expect(added).toEqual([{
      name: 'table_a', physicalName: 's3://bucket/tables/a', description: 'Entries.',
      physicalType: 'DELTA',
      properties: [
        { name: 'id', physicalType: 'int', logicalType: 'integer', required: true, description: 'Id.', partitioned: false },
        // no logical type: string
        { name: 'day', physicalType: 'date', logicalType: 'string', required: false, description: '', partitioned: true },
      ],
    }, {
      // no physical type: a table
      name: 'table_b', physicalName: '', physicalType: 'table', properties: [],
    }]);
  });
});
