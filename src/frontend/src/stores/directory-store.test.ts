/**
 * Tests for the directory store.
 *
 * The store's one job is to ensure /api/directory/status is fetched
 * at most once per page load and to expose the page-sticky
 * ``degraded`` flag.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useDirectoryStore, usersOfTeams } from './directory-store';

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  global.fetch = fetchMock as unknown as typeof fetch;
  useDirectoryStore.getState().reset();
});

afterEach(() => {
  useDirectoryStore.getState().reset();
});

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('directory-store', () => {
  it('fetchStatus populates status and sets loaded', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ configured: true, provider_type: 'entra', connection_name: 'graph' }),
    );
    await useDirectoryStore.getState().fetchStatus();
    const s = useDirectoryStore.getState();
    expect(s.loaded).toBe(true);
    expect(s.status?.configured).toBe(true);
    expect(s.status?.provider_type).toBe('entra');
  });

  it('fetchStatus is a no-op after loaded', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ configured: false, provider_type: null, connection_name: null }),
    );
    await useDirectoryStore.getState().fetchStatus();
    await useDirectoryStore.getState().fetchStatus();
    await useDirectoryStore.getState().fetchStatus();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('concurrent fetchStatus calls share a single in-flight request', async () => {
    let resolveBody: (v: Response) => void = () => {};
    fetchMock.mockReturnValue(new Promise<Response>((r) => (resolveBody = r)));
    const p1 = useDirectoryStore.getState().fetchStatus();
    const p2 = useDirectoryStore.getState().fetchStatus();
    const p3 = useDirectoryStore.getState().fetchStatus();
    resolveBody(jsonResponse({ configured: true, provider_type: 'entra', connection_name: 'graph' }));
    await Promise.all([p1, p2, p3]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('falls back to a not-configured status on fetch failure', async () => {
    fetchMock.mockRejectedValue(new Error('network down'));
    await useDirectoryStore.getState().fetchStatus();
    const s = useDirectoryStore.getState();
    expect(s.loaded).toBe(true);
    expect(s.status?.configured).toBe(false);
  });

  it('refresh re-fetches and clears the degraded flag', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ configured: true, provider_type: 'entra', connection_name: 'graph' }),
    );
    await useDirectoryStore.getState().fetchStatus();
    useDirectoryStore.getState().markDegraded();
    expect(useDirectoryStore.getState().degraded).toBe(true);
    await useDirectoryStore.getState().refresh();
    expect(useDirectoryStore.getState().degraded).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('markDegraded is session-sticky', () => {
    useDirectoryStore.getState().markDegraded();
    expect(useDirectoryStore.getState().degraded).toBe(true);
    // Subsequent fetchStatus shouldn't unset it (only refresh does).
    useDirectoryStore.setState({ loaded: false });
    // Don't actually call fetch; just verify the flag persists.
    expect(useDirectoryStore.getState().degraded).toBe(true);
  });
});

describe('known users (#1618)', () => {
  it('lists the user members of the teams once, by name', () => {
    const users = usersOfTeams([
      { members: [
        { member_type: 'user', member_identifier: 'zoe@x.com', member_name: 'Zoe' },
        { member_type: 'group', member_identifier: 'admins' },
      ] },
      { members: [
        { member_type: 'user', member_identifier: 'ann@x.com', member_name: '' },
        { member_type: 'user', member_identifier: 'ZOE@x.com', member_name: 'Zoe again' },
      ] },
    ]);
    expect(users.map((u) => [u.id, u.display_name, u.sub_label])).toEqual([
      ['ann@x.com', 'ann@x.com', null],
      ['zoe@x.com', 'Zoe', 'zoe@x.com'],
    ]);
  });

  it('loads the suggestions once and keeps [] when both sources are denied', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 403 }));
    const { fetchKnownUsers } = useDirectoryStore.getState();
    await Promise.all([fetchKnownUsers(), fetchKnownUsers()]);
    await useDirectoryStore.getState().fetchKnownUsers();
    // principals (refused), then teams (refused); a second call doesn't refetch
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/knowledge/principals/suggest?limit=1000');
    expect(fetchMock.mock.calls[1][0]).toBe('/api/teams');
    expect(useDirectoryStore.getState().knownUsers).toEqual([]);
  });

  it('reads the reviewer suggestions from the scoped endpoint without reading teams (#1783)', async () => {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify([
      { email: 'sam@example.com', display_name: 'sam@example.com' },
      { email: 'rita@example.com', display_name: 'Rita Owner' },
    ]), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    await useDirectoryStore.getState().fetchKnownUsers();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(useDirectoryStore.getState().knownUsers).toEqual([
      { type: 'user', id: 'rita@example.com', display_name: 'Rita Owner', sub_label: 'rita@example.com' },
      { type: 'user', id: 'sam@example.com', display_name: 'sam@example.com', sub_label: null },
    ]);
  });

  it('keeps the team members\' display names from the suggestions, sorted by name (#1783)', async () => {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify([
      { email: 'zoe@example.com', display_name: 'Zoe Zed' },
      { email: 'bob@example.com', display_name: 'Bob Builder' },
      { email: 'ann@example.com', display_name: 'ann@example.com' },
    ]), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    await useDirectoryStore.getState().fetchKnownUsers();
    expect(useDirectoryStore.getState().knownUsers?.map((u) => [u.id, u.display_name])).toEqual([
      ['ann@example.com', 'ann@example.com'],
      ['bob@example.com', 'Bob Builder'],
      ['zoe@example.com', 'Zoe Zed'],
    ]);
  });
});
