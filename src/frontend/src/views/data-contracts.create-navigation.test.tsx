/**
 * #1731: after "Create Contract" the app must open the created contract's detail
 * page. The list is sorted by name and paged, so staying on the list can leave the
 * new draft on another page with nothing pointing to it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import type { DataContractCreate } from '@/types/data-contract';

const { mockSubmit } = vi.hoisted(() => ({
  mockSubmit: { current: null as null | ((payload: DataContractCreate) => Promise<void>) },
}));

// The dialog exposes its onSubmit so the test can submit a payload like the real form does.
vi.mock('@/components/data-contracts/data-contract-basic-form-dialog', () => ({
  default: ({ isOpen, onSubmit }: { isOpen: boolean; onSubmit: (p: DataContractCreate) => Promise<void> }) => {
    mockSubmit.current = onSubmit;
    return isOpen ? <div data-testid="create-dialog" /> : null;
  },
}));

vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({ hasPermission: () => true, isLoading: false }),
}));

const { mockT, mockI18n } = vi.hoisted(() => ({
  mockT: (key: string, options?: any) =>
    options && typeof options === 'object' && 'defaultValue' in options
      ? (options.defaultValue as string)
      : key,
  mockI18n: { language: 'en', changeLanguage: () => undefined },
}));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: mockT, i18n: mockI18n }),
}));

vi.mock('@/hooks/use-toast', () => ({
  useToast: () => ({ toast: vi.fn() }),
}));

vi.mock('@/hooks/use-domains', () => ({
  useDomains: () => ({ getDomainName: () => undefined }),
}));

const { mockStableGet } = vi.hoisted(() => ({
  mockStableGet: vi.fn(async () => ({ data: [] })),
}));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockStableGet }),
}));

// Setters are in the page's effect deps; keep them stable or the list refetches forever.
const { mockBreadcrumbSetter } = vi.hoisted(() => ({
  mockBreadcrumbSetter: () => undefined,
}));
vi.mock('@/stores/breadcrumb-store', () => ({
  default: () => mockBreadcrumbSetter,
}));

vi.mock('@/stores/project-store', () => ({
  useProjectContext: () => ({ currentProject: null, hasProjectContext: false }),
}));

// Render the "New Contract" toolbar action directly so the test can open the dialog.
vi.mock('@/components/ui/data-table', () => ({
  DataTable: ({ toolbarActions }: { toolbarActions?: React.ReactNode }) => (
    <div data-testid="data-table">{toolbarActions}</div>
  ),
}));

vi.mock('@/components/metadata/entity-info-dialog', () => ({
  default: () => null,
}));

vi.mock('@/components/ui/tooltip', () => ({
  TooltipProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  Tooltip: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  TooltipTrigger: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  TooltipContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

import DataContracts from './data-contracts';

const CREATED_ID = 'c-42';

function mockFetch(listRows: unknown[]) {
  global.fetch = vi.fn(async (_url: string, init?: RequestInit) => {
    const isPost = init?.method === 'POST';
    const body = isPost ? { id: CREATED_ID, name: 'Zeta Contract', version: '0.0.1', status: 'draft' } : listRows;
    return {
      ok: true,
      status: 200,
      json: async () => body,
      text: async () => JSON.stringify(body),
      headers: { get: () => 'application/json' },
    } as unknown as Response;
  }) as unknown as typeof fetch;
}

function renderApp() {
  return render(
    <MemoryRouter initialEntries={['/data-contracts']}>
      <Routes>
        <Route path="/data-contracts" element={<DataContracts />} />
        <Route path="/data-contracts/:contractId" element={<div data-testid="contract-detail">detail</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

async function createContractFromList() {
  // The toolbar (and its New Contract action) renders once the list has loaded.
  await waitFor(() => expect(screen.getByTestId('data-table')).toBeInTheDocument(), { timeout: 5000 });
  fireEvent.click(screen.getByRole('button', { name: 'newContract' }));
  await waitFor(() => expect(mockSubmit.current).not.toBeNull());
  await mockSubmit.current!({ name: 'Zeta Contract', version: '0.0.1', status: 'draft', kind: 'DataContract' } as DataContractCreate);
}

describe('DataContracts create navigation (#1731)', () => {
  beforeEach(() => {
    mockStableGet.mockImplementation(async () => ({ data: [] }));
    mockSubmit.current = null;
  });

  it('opens the created contract after create when the list has many contracts', async () => {
    // A full first page of other contracts, so the new one would sit on a later page.
    const rows = Array.from({ length: 10 }, (_, i) => ({ id: `c-${i}`, name: `Alpha ${i}`, version: '1.0.0', status: 'active' }));
    mockFetch(rows);
    renderApp();

    await createContractFromList();

    expect(await screen.findByTestId('contract-detail')).toBeInTheDocument();
  });

  it('opens the created contract after create from an empty list', async () => {
    mockFetch([]);
    renderApp();

    await createContractFromList();

    expect(await screen.findByTestId('contract-detail')).toBeInTheDocument();
  });
});
