import { describe, it, expect, beforeEach } from 'vitest';
import {
  useLineagePreferencesStore,
  defaultLineageDepth,
  lineageUserKey,
  DEFAULT_LINEAGE_DEPTH,
  DEFAULT_LINEAGE_DETAIL,
  DEFAULT_LINEAGE_PREFERENCES,
} from './lineage-preferences-store';

const stored = () => JSON.parse(localStorage.getItem('lineage-preferences') || '{}');

describe('lineage preferences (#1623)', () => {
  beforeEach(() => {
    localStorage.clear();
    useLineagePreferencesStore.setState({ ...DEFAULT_LINEAGE_PREFERENCES, byUser: {} });
  });

  it('opens in Entities mode at a depth that reaches sources for the type', () => {
    expect(DEFAULT_LINEAGE_DETAIL).toBe('entities');
    expect(defaultLineageDepth('DataProduct')).toBe(4);
    expect(defaultLineageDepth('Table')).toBe(DEFAULT_LINEAGE_DEPTH);
    expect(DEFAULT_LINEAGE_DEPTH).toBe(2);
  });

  it('keys choices by email, then username, case-insensitively', () => {
    expect(lineageUserKey({ email: 'Ann@Example.com', username: 'ann' })).toBe('ann@example.com');
    expect(lineageUserKey({ email: null, username: 'Bob' })).toBe('bob');
    expect(lineageUserKey(null)).toBeNull();
    expect(lineageUserKey({ email: '', username: null })).toBeNull();
  });

  it('remembers depth and detail per user and entity type', () => {
    const s = useLineagePreferencesStore.getState();
    s.setUserMaxDepth('ann@example.com', 'Table', 1);
    s.setUserDetail('ann@example.com', 'Table', 'fields');
    s.setUserMaxDepth('ann@example.com', 'DataProduct', 3);
    s.setUserDetail('bob@example.com', 'Table', 'structure');

    const { byUser } = useLineagePreferencesStore.getState();
    expect(byUser['ann@example.com']).toEqual({
      Table: { maxDepth: 1, detail: 'fields' },
      DataProduct: { maxDepth: 3 },
    });
    expect(byUser['bob@example.com']).toEqual({ Table: { detail: 'structure' } });

    expect(stored().version).toBe(3);
    expect(stored().state.byUser['ann@example.com'].Table).toEqual({ maxDepth: 1, detail: 'fields' });
  });

  it('a depth picked on one type leaves the other types at their defaults', () => {
    useLineagePreferencesStore.getState().setUserMaxDepth('ann@example.com', 'Table', 1);
    const { byUser } = useLineagePreferencesStore.getState();
    expect(byUser['ann@example.com'].DataProduct).toBeUndefined();
  });

  it.each([
    ['v1 (shared)', 1, { direction: 'upstream', maxDepth: 2, detail: 'structure', focusMode: false }],
    [
      'v2 (per user, all types)',
      2,
      { direction: 'upstream', focusMode: false, byUser: { 'ann@example.com': { maxDepth: 1, detail: 'fields' } } },
    ],
    [
      // Shaped like v3 on purpose: only the migration (not the shape check) can drop it.
      'v2 whatever its shape',
      2,
      { direction: 'upstream', focusMode: false, byUser: { 'ann@example.com': { Table: { maxDepth: 1 } } } },
    ],
  ])('drops %s depth/detail and keeps the other preferences', async (_label, version, state) => {
    localStorage.setItem('lineage-preferences', JSON.stringify({ state, version }));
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
            'ok@example.com': { Table: { maxDepth: 3, detail: 'fields' }, Junk: 'x' },
            'bad@example.com': { Table: { maxDepth: 'x', detail: 'nope' } },
            'half@example.com': { DataProduct: { maxDepth: 42, detail: 'structure' }, View: { maxDepth: 7 } },
            'flat@example.com': { maxDepth: 3 },
          },
        },
        version: 3,
      }),
    );
    await useLineagePreferencesStore.persist.rehydrate();
    expect(useLineagePreferencesStore.getState().byUser).toEqual({
      'ok@example.com': { Table: { maxDepth: 3, detail: 'fields' } },
      'half@example.com': { DataProduct: { detail: 'structure' } },
    });
  });
});
