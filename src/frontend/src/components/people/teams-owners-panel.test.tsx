import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';

import { renderWithProviders } from '@/test/utils';

import { TeamsOwnersPanel } from './teams-owners-panel';

const apiGet = vi.fn();
const apiPost = vi.fn();
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: apiGet, post: apiPost }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));
// The assign dialog has its own tests; here it only needs to open with the prefill.
vi.mock('@/components/common/assign-owner-dialog', async (orig) => ({
  ...(await orig<typeof import('@/components/common/assign-owner-dialog')>()),
  AssignOwnerDialog: ({ open, initialEmail }: { open: boolean; initialEmail?: string }) =>
    open ? <div role="dialog">assign {initialEmail ?? '(empty)'}</div> : null,
}));

const OWNER = {
  id: 'o-1', object_type: 'data_contract', object_id: 'c-1', user_email: 'ann@corp.com', user_name: 'Ann Owner',
  role_id: 'r-1', role_name: 'Data Owner', is_active: true, assigned_at: '2026-01-01T00:00:00Z',
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
};
const MEMBERS = [
  { id: 'm-1', team_id: 't-1', member_type: 'user', member_identifier: 'ann@corp.com', member_name: 'Ann Owner' },
  { id: 'm-2', team_id: 't-1', member_type: 'user', member_identifier: 'tom@corp.com', member_name: 'Tom Member' },
  { id: 'm-3', team_id: 't-1', member_type: 'group', member_identifier: 'data-engineers', member_name: null },
];
const IMPORTED = [
  { name: 'Ivy Imported', email: 'ivy@corp.com', role: 'steward', dateIn: '2025-01-01' },
  { name: 'Ann Owner', email: 'ann@corp.com', role: 'owner' },
  { name: 'No Mail', email: 'nomail', role: 'consumer' },
];

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    const body = url.startsWith('/api/business-owners/by-object/') ? [OWNER] : url.startsWith('/api/teams/') ? MEMBERS : [];
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  }));
  apiGet.mockResolvedValue({ data: [{ id: 'r-1', name: 'Data Owner', status: 'active' }] });
  apiPost.mockResolvedValue({ data: {} });
});
afterEach(() => vi.unstubAllGlobals());

const panel = (overrides: Partial<React.ComponentProps<typeof TeamsOwnersPanel>> = {}) => (
  <TeamsOwnersPanel
    objectType="data_contract"
    objectId="c-1"
    viewMode="medium"
    canAssign
    canWrite
    ownerTeamId="t-1"
    ownerTeamName="Data Eng"
    importedContacts={IMPORTED}
    importedSource="ODCS"
    {...overrides}
  />
);

describe('TeamsOwnersPanel', () => {
  it('shows owners, the team and its members, and the imported team', async () => {
    renderWithProviders(panel());
    expect(await screen.findByText('Tom Member')).toBeInTheDocument();
    expect(screen.getAllByText('Ann Owner').length).toBeGreaterThan(0);
    expect(screen.getByRole('link', { name: 'Data Eng' })).toHaveAttribute('href', '/settings/teams');
    expect(screen.getByText('Imported ODCS team (3)')).toBeInTheDocument();
    // Owners who are team members are marked as such.
    await waitFor(() => expect(screen.getByText('In team')).toBeInTheDocument());
  });

  it("keeps team members and the imported team out of 'minimal'", async () => {
    renderWithProviders(panel({ viewMode: 'minimal' }));
    expect(await screen.findByText('Ann Owner')).toBeInTheDocument();
    expect(screen.getByText('Data Eng')).toBeInTheDocument();
    expect(screen.queryByText('Tom Member')).not.toBeInTheDocument();
    expect(screen.queryByText(/Imported ODCS team/)).not.toBeInTheDocument();
  });

  it('only offers owner management to users who can assign', async () => {
    renderWithProviders(panel({ canAssign: false }));
    fireEvent.click(await screen.findByRole('button', { name: /show details for tom member/i }));
    expect(screen.queryByRole('button', { name: 'Make owner' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /assign owner/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /adopt all/i })).not.toBeInTheDocument();
  });

  it('prefills the assign dialog with a team member', async () => {
    renderWithProviders(panel());
    fireEvent.click(await screen.findByRole('button', { name: /show details for tom member/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Make owner' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('assign tom@corp.com');
  });

  it('adopts imported people with an email who are not owners yet', async () => {
    renderWithProviders(panel());
    await screen.findByText('Tom Member');
    fireEvent.click(screen.getByRole('button', { name: /adopt all as owners/i }));
    await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(1));
    expect(apiPost).toHaveBeenCalledWith('/api/business-owners', {
      object_type: 'data_contract', object_id: 'c-1', user_email: 'ivy@corp.com', user_name: 'Ivy Imported', role_id: 'r-1',
    });
  });

  it('offers Adopt all only once the owners are known', () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})));
    renderWithProviders(panel());
    expect(screen.queryByRole('button', { name: /adopt all/i })).not.toBeInTheDocument();
  });

  it('hides the imported block when there is no imported team', async () => {
    renderWithProviders(panel({ importedContacts: [] }));
    await screen.findByText('Tom Member');
    expect(screen.queryByText(/Imported ODCS team/)).not.toBeInTheDocument();
  });

  it('hides the Team sub-section for entities without an owner team', async () => {
    renderWithProviders(panel({ objectType: 'data_domain', showTeam: false, ownerTeamId: null, ownerTeamName: null, importedContacts: [] }));
    expect(await screen.findByText('Ann Owner')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Team' })).not.toBeInTheDocument();
    expect(screen.queryByText('No team assigned')).not.toBeInTheDocument();
  });

  it("doesn't mistake an unreadable team for an empty one", async () => {
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/teams/')) return Promise.resolve(new Response('{"detail":"forbidden"}', { status: 403 }));
      return Promise.resolve(new Response(JSON.stringify(url.includes('/by-object/') ? [OWNER] : []), { status: 200 }));
    }));
    renderWithProviders(panel());
    expect(await screen.findByText("Team members couldn't be loaded")).toBeInTheDocument();
    expect(screen.queryByText('This team has no members')).not.toBeInTheDocument();
    expect(screen.queryByText('External')).not.toBeInTheDocument();
  });
});
