import { describe, it, expect, beforeEach } from 'vitest';
import {
  useLineagePreferencesStore,
  defaultLineageDepth,
  lineageUserKey,
  DEFAULT_LINEAGE_DEPTH,
  DEFAULT_LINEAGE_DETAIL,
  DEFAULT_LINEAGE_PREFERENCES,
} from './lineage-preferences-store';

describe('lineage preferences (#1623)', () => {
  beforeEach(() => {
    localStorage.clear();
    useLineagePreferencesStore.setState({ ...DEFAULT_LINEAGE_PREFERENCES, byUser: {} });
  });

  it('opens in Entities mode at a depth that reaches sources for the type', () => {
    expect(DEFAULT_LINEAGE_DETAIL).toBe('entities');
    expect(defaultLineageDepth('DataProduct')).toBe(4);
    expect(defaultLineageDepth('Table')).toBe(DEFAULT_LINEAGE_DEPTH);
  });

  it('keys choices by email, then username, case-insensitively', () => {
    expect(lineageUserKey({ email: 'Ann@Example.com', username: 'ann' })).toBe('ann@example.com');
    expect(lineageUserKey({ email: null, username: 'Bob' })).toBe('bob');
    expect(lineageUserKey(null)).toBeNull();
    expect(lineageUserKey({ email: '', username: null })).toBeNull();
  });

  it('remembers depth and detail per user', () => {
    const s = useLineagePreferencesStore.getState();
    s.setUserMaxDepth('ann@example.com', 3);
    s.setUserDetail('ann@example.com', 'fields');
    s.setUserDetail('bob@example.com', 'structure');

    const { byUser } = useLineagePreferencesStore.getState();
    expect(byUser['ann@example.com']).toEqual({ maxDepth: 3, detail: 'fields' });
    expect(byUser['bob@example.com']).toEqual({ detail: 'structure' });

    const stored = JSON.parse(localStorage.getItem('lineage-preferences') || '{}');
    expect(stored.version).toBe(2);
    expect(stored.state.byUser['ann@example.com']).toEqual({ maxDepth: 3, detail: 'fields' });
  });

  it('drops the shared v1 depth/detail and keeps the other preferences', async () => {
    localStorage.setItem(
      'lineage-preferences',
      JSON.stringify({
        state: { direction: 'upstream', maxDepth: 2, detail: 'structure', focusMode: false },
        version: 1,
      }),
    );
    await useLineagePreferencesStore.persist.rehydrate();

    const s = useLineagePreferencesStore.getState() as unknown as Record<string, unknown>;
    expect(s.direction).toBe('upstream');
    expect(s.focusMode).toBe(false);
    expect(s.maxDepth).toBeUndefined();
    expect(s.detail).toBeUndefined();
    expect(s.byUser).toEqual({});
  });

  it('ignores malformed stored choices', async () => {
    localStorage.setItem(
      'lineage-preferences',
      JSON.stringify({
        state: {
          byUser: {
            'ok@example.com': { maxDepth: 3, detail: 'fields' },
            'bad@example.com': { maxDepth: 'x', detail: 'nope' },
            'half@example.com': { maxDepth: 42, detail: 'structure' },
          },
        },
        version: 2,
      }),
    );
    await useLineagePreferencesStore.persist.rehydrate();
    expect(useLineagePreferencesStore.getState().byUser).toEqual({
      'ok@example.com': { maxDepth: 3, detail: 'fields' },
      'half@example.com': { detail: 'structure' },
    });
  });
});
