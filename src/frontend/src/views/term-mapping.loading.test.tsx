/**
 * Loading states of the term mapping view: no "no runs" hint before the first
 * fetch, and a run that fails to load gets an error with a retry instead of a
 * skeleton that never resolves.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { renderToStaticMarkup } from 'react-dom/server';

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  toast: vi.fn(),
}));

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mocks.get, post: vi.fn(), put: vi.fn(), delete: vi.fn(), loading: false }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mocks.toast }) }));
vi.mock('@/stores/permissions-store', () => ({ usePermissions: () => ({ hasPermission: () => true }) }));

import TermMappingView from './term-mapping';

const RUN = {
  id: 'run-1234-abcd',
  status: 'suggested',
  comment: 'Orders mapping',
  stats: { suggestions_total: 3 },
  created_at: '2026-12-01T00:00:00Z',
};

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

function renderView() {
  return render(
    <MemoryRouter>
      <TermMappingView />
    </MemoryRouter>,
  );
}

describe('TermMappingView loading', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows no "no runs" hint while the runs load', async () => {
    const runs = deferred<{ data: unknown }>();
    mocks.get.mockImplementation(() => runs.promise);

    // The first paint, before any effect starts the fetch (render() would
    // already have run the effects)
    const firstPaint = renderToStaticMarkup(
      <MemoryRouter>
        <TermMappingView />
      </MemoryRouter>,
    );
    expect(firstPaint).not.toMatch(/No runs yet/);
    expect(firstPaint).toMatch(/aria-busy="true"/);

    renderView();
    const emptyHint = () => screen.queryByText(/No runs yet/);
    expect(emptyHint()).toBeNull();

    await act(async () => { runs.resolve({ data: [] }); });
    await waitFor(() => expect(emptyHint()).not.toBeNull());
  });

  it('shows an error with a retry when a run fails to load', async () => {
    let detailCalls = 0;
    mocks.get.mockImplementation((url: string) => {
      if (url.startsWith('/api/term-mappings/runs?')) return Promise.resolve({ data: [RUN] });
      detailCalls += 1;
      return Promise.resolve(detailCalls === 1 ? { error: 'boom' } : { data: { ...RUN, created_by: 'a@b.c', ontology_contexts: [], include_shipped: [] } });
    });
    renderView();

    fireEvent.click(await screen.findByText('Orders mapping'));

    const retry = await screen.findByRole('button', { name: /retry/i });
    expect(screen.getByText(/boom/)).toBeInTheDocument();
    expect(mocks.toast).toHaveBeenCalled();

    fireEvent.click(retry);
    await waitFor(() => expect(screen.queryByRole('button', { name: /retry/i })).toBeNull());
    expect(detailCalls).toBe(2);
  });
});
