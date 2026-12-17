/**
 * The shared library is data-domains (#1887): the metadata panel's picker only
 * fetches it for a user who can read data-domains, so a compliance-only user
 * doesn't get a 403 on every policy page.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { FeatureAccessLevel } from '@/types/settings';

const perms = vi.hoisted(() => ({
  hasPermission: vi.fn(),
  isLoading: false,
}));
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => perms,
}));

import { useSharedAssets } from './use-entity-metadata';

describe('useSharedAssets permission gate', () => {
  beforeEach(() => {
    perms.isLoading = false;
    perms.hasPermission.mockReset();
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ rich_texts: [], links: [], documents: [] }),
    }) as any;
  });

  it('does not fetch the shared library without data-domains READ', async () => {
    perms.hasPermission.mockReturnValue(false);
    const { result } = renderHook(() => useSharedAssets());

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(perms.hasPermission).toHaveBeenCalledWith('data-domains', FeatureAccessLevel.READ_ONLY);
    expect(global.fetch).not.toHaveBeenCalled();
    expect(result.current.error).toBeNull();
  });

  it('fetches the shared library with data-domains READ', async () => {
    perms.hasPermission.mockReturnValue(true);
    renderHook(() => useSharedAssets());

    await waitFor(() => expect(global.fetch).toHaveBeenCalledWith('/api/metadata/shared'));
  });

  it('waits for permissions before deciding', async () => {
    perms.isLoading = true;
    perms.hasPermission.mockReturnValue(true);
    renderHook(() => useSharedAssets());

    await new Promise((r) => setTimeout(r, 0));
    expect(global.fetch).not.toHaveBeenCalled();
  });
});
