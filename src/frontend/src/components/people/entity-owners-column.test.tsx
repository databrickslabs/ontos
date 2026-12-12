import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';

import { act } from '@testing-library/react';

import { renderWithProviders } from '@/test/utils';
import { notifyOwnersChanged } from '@/hooks/use-entity-people';
import type { BusinessOwnerRead } from '@/types/business-owner';

import { EntityOwnersColumn } from './entity-owners-column';
import { ownerToPrincipal, resolveOwnersGlance } from '@/lib/owners-glance';

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

const owner = (email: string, name: string, extra: Partial<BusinessOwnerRead> = {}): BusinessOwnerRead => ({
  id: email, object_type: 'data_product', object_id: 'p-1', user_email: email, user_name: name,
  role_id: 'r-1', role_name: 'Data Owner', is_active: true, assigned_at: '2026-01-01T00:00:00Z',
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', ...extra,
});

function mockFetch(routes: Record<string, unknown>) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    const hit = Object.keys(routes).find((k) => url.startsWith(k));
    return Promise.resolve(new Response(JSON.stringify(hit ? routes[hit] : []), { status: 200 }));
  }));
}

describe('resolveOwnersGlance', () => {
  it('prefers owners, then imported contacts, then the team name', () => {
    const jane = { name: 'Jane', email: 'jane@corp.com' };
    expect(resolveOwnersGlance([jane], [{ name: 'Imp' }], 'Team A')).toEqual({ kind: 'owners', people: [jane] });
    expect(resolveOwnersGlance([], [{ name: 'Imp' }], 'Team A')).toEqual({
      kind: 'imported', people: [{ name: 'Imp', membership: 'imported' }],
    });
    expect(resolveOwnersGlance([], [{}], 'Team A')).toEqual({ kind: 'team', teamName: 'Team A' });
    expect(resolveOwnersGlance([], undefined, null)).toEqual({ kind: 'none' });
  });
});

describe('ownerToPrincipal', () => {
  it('marks owners as in team or external only when a team is assigned', () => {
    const o = owner('jane@corp.com', 'Jane');
    expect(ownerToPrincipal(o, ['JANE@corp.com']).membership).toBe('in_team');
    expect(ownerToPrincipal(o, ['max@corp.com']).membership).toBe('external');
    expect(ownerToPrincipal(o, null).membership).toBeUndefined();
  });
});

describe('EntityOwnersColumn', () => {
  beforeEach(() => vi.unstubAllGlobals());
  afterEach(() => vi.unstubAllGlobals());

  it('lists the first owners and links the rest to the panel', async () => {
    mockFetch({
      '/api/business-owners/by-object/data_product': [
        owner('a@corp.com', 'Ann'), owner('b@corp.com', 'Bob'), owner('c@corp.com', 'Cid'),
        owner('d@corp.com', 'Dee'), owner('e@corp.com', 'Eve'),
        owner('old@corp.com', 'Old', { is_active: false }),
      ],
    });
    renderWithProviders(<EntityOwnersColumn objectType="data_product" objectId="p-1" panelAnchorId="teams-owners" />);

    expect(await screen.findByText('Ann')).toBeInTheDocument();
    expect(screen.getByText('Dee')).toBeInTheDocument();
    expect(screen.queryByText('Eve')).not.toBeInTheDocument();
    expect(screen.queryByText('Old')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '+1 more' })).toBeInTheDocument();
  });

  it('falls back to the imported team, then the team name', async () => {
    mockFetch({ '/api/business-owners/by-object/data_contract': [] });
    const { unmount } = renderWithProviders(
      <EntityOwnersColumn objectType="data_contract" objectId="c-1" importedContacts={[{ name: 'Imported Ivy', role: 'owner' }]} />,
    );
    expect(await screen.findByText('Imported Ivy')).toBeInTheDocument();
    expect(screen.getByText('Imported')).toBeInTheDocument();
    unmount();

    renderWithProviders(<EntityOwnersColumn objectType="data_contract" objectId="c-1" ownerTeamName="Data Eng" />);
    await waitFor(() => expect(screen.getByText('Team: Data Eng')).toBeInTheDocument());
  });

  it("doesn't call owners imported while they are still loading", () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})));
    renderWithProviders(
      <EntityOwnersColumn objectType="data_contract" objectId="c-1" importedContacts={[{ name: 'Imported Ivy', role: 'owner' }]} />,
    );
    expect(screen.queryByText('Imported')).not.toBeInTheDocument();
  });

  it('says so when there is nobody', async () => {
    mockFetch({ '/api/business-owners/by-object/asset': [] });
    renderWithProviders(<EntityOwnersColumn objectType="asset" objectId="a-1" />);
    expect(await screen.findByText('No owners assigned')).toBeInTheDocument();
  });

  it('reloads when the owners of its entity change elsewhere', async () => {
    mockFetch({ '/api/business-owners/by-object/asset': [] });
    renderWithProviders(<EntityOwnersColumn objectType="asset" objectId="a-1" />);
    expect(await screen.findByText('No owners assigned')).toBeInTheDocument();

    mockFetch({ '/api/business-owners/by-object/asset': [owner('new@corp.com', 'New Owner', { object_type: 'asset' })] });
    act(() => notifyOwnersChanged('asset', 'a-other'));
    expect(screen.getByText('No owners assigned')).toBeInTheDocument();
    act(() => notifyOwnersChanged('asset', 'a-1'));
    expect(await screen.findByText('New Owner')).toBeInTheDocument();
  });
});
