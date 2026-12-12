import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { FeatureAccessLevel } from '@/types/settings';

let canAdmin = true;
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({
    hasPermission: (_feature: string, level: FeatureAccessLevel) =>
      level === FeatureAccessLevel.ADMIN ? canAdmin : true,
  }),
}));

const toastMock = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: toastMock }) }));

import SearchConfigEditor from './search-config-editor';

const field = (stemming?: boolean | null) => ({
  indexed: true, match_type: 'substring', priority: 1, boost: 1.0, source: null,
  ...(stemming === undefined ? {} : { stemming }),
});

const config = {
  version: '1.0',
  defaults: { fields: { title: field(), description: field(true), tags: field() } },
  asset_types: {
    team: { enabled: true, inherit_defaults: true, fields: {}, extra_fields: { name: field(false) }, stemming: null },
  },
  ranking: { primary_sort: 'match_priority', secondary_sort: 'boost_score', tertiary_sort: 'title_asc' },
  hybrid: {
    mode: 'lexical', lexical_weight: 0.7, bm25_weight: 0, vector_weight: 1, rrf_k: 20,
    candidate_limit: 50, min_vector_similarity: 0.55,
  },
  stemming: { enabled: false, weight: 0.5 },
  search_status: null,
};

let fetchMock: ReturnType<typeof vi.fn>;

function mockFetch() {
  fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'PUT') {
      return { ok: true, json: async () => JSON.parse(init.body as string) } as Response;
    }
    return { ok: true, json: async () => config } as Response;
  });
  vi.stubGlobal('fetch', fetchMock);
}

function lastPutBody() {
  const puts = fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT');
  const call = puts[puts.length - 1];
  return call ? JSON.parse(call[1].body as string) : undefined;
}

describe('SearchConfigEditor - stemming (#1851)', () => {
  beforeEach(() => {
    canAdmin = true;
    toastMock.mockClear();
    mockFetch();
  });
  afterEach(() => vi.unstubAllGlobals());

  it('shows the stemming tab off by default with the trade-off explained', async () => {
    render(<SearchConfigEditor />);
    await userEvent.click(await screen.findByRole('tab', { name: /stemming/i }));
    expect(screen.getByText(/lowers recall slightly, so it is off by default/i)).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: /stem query terms by default/i })).not.toBeChecked();
    expect(screen.getByLabelText(/weight of a stem-only match/i)).toHaveValue(0.5);
  });

  it('labels the hybrid tab', async () => {
    render(<SearchConfigEditor />);
    expect(await screen.findByRole('tab', { name: /^hybrid$/i })).toBeInTheDocument();
  });

  it('saves the global switch and weight, keeping per-type and per-field flags', async () => {
    render(<SearchConfigEditor />);
    await userEvent.click(await screen.findByRole('tab', { name: /stemming/i }));
    await userEvent.click(screen.getByRole('switch', { name: /stem query terms by default/i }));
    const weight = screen.getByLabelText(/weight of a stem-only match/i);
    await userEvent.clear(weight);
    await userEvent.type(weight, '0.75{Enter}');
    await userEvent.click(screen.getByRole('button', { name: /save configuration/i }));
    await waitFor(() => expect(lastPutBody()).toBeDefined());
    const body = lastPutBody();
    expect(body.stemming).toEqual({ enabled: true, weight: 0.75 });
    expect(body.defaults.fields.description.stemming).toBe(true);
    expect(body.asset_types.team.extra_fields.name.stemming).toBe(false);
    expect(body.asset_types.team.stemming).toBeNull();
  });

  it('clamps the weight to 0-1', async () => {
    render(<SearchConfigEditor />);
    await userEvent.click(await screen.findByRole('tab', { name: /stemming/i }));
    const weight = screen.getByLabelText(/weight of a stem-only match/i);
    await userEvent.clear(weight);
    await userEvent.type(weight, '3{Enter}');
    expect(weight).toHaveValue(1);
  });

  it('is read-only without admin access', async () => {
    canAdmin = false;
    render(<SearchConfigEditor />);
    await userEvent.click(await screen.findByRole('tab', { name: /stemming/i }));
    expect(screen.getByRole('switch', { name: /stem query terms by default/i })).toBeDisabled();
    expect(screen.getByLabelText(/weight of a stem-only match/i)).toBeDisabled();
  });

  it('shows a stemming choice per field, inherit when unset', async () => {
    render(<SearchConfigEditor />);
    expect(await screen.findByTestId('title-stemming')).toHaveTextContent(/inherit/i);
    expect(screen.getByTestId('description-stemming')).toHaveTextContent(/^on$/i);
  });
});
