import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { FeatureAccessLevel } from '@/types/settings';

// The linked concepts of an entity are read only when the caller holds semantic-models
// Read-only, and only once the permissions have loaded (#1957/#1975: a Data Consumer
// had no read and got a 403 on every detail page).

const getMock = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: getMock }),
}));

const ORDER: Record<string, number> = {
  [FeatureAccessLevel.NONE]: 0,
  [FeatureAccessLevel.READ_ONLY]: 1,
  [FeatureAccessLevel.READ_WRITE]: 3,
  [FeatureAccessLevel.ADMIN]: 4,
};
const perms = { level: FeatureAccessLevel.NONE as FeatureAccessLevel, isLoading: false };
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({
    isLoading: perms.isLoading,
    hasPermission: (feature: string, required: FeatureAccessLevel) =>
      feature === 'semantic-models' && ORDER[perms.level] >= ORDER[required],
  }),
}));

import { useEntitySemanticLinks } from './use-entity-semantic-links';

const LINK = { id: 'l1', entity_id: 'p1', entity_type: 'data_product', iri: 'urn:x:Party', label: 'Party' };

beforeEach(() => {
  getMock.mockReset();
  getMock.mockResolvedValue({ data: [LINK] });
  perms.level = FeatureAccessLevel.NONE;
  perms.isLoading = false;
});

describe('useEntitySemanticLinks', () => {
  it('without semantic-models: requests nothing, no links, no read or write', async () => {
    const { result } = renderHook(() => useEntitySemanticLinks('data_product', 'p1'));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getMock).not.toHaveBeenCalled();
    expect(result.current.links).toEqual([]);
    expect(result.current.canRead).toBe(false);
    expect(result.current.canWrite).toBe(false);
  });

  it('with Read-only: reads the links, but may not edit them', async () => {
    perms.level = FeatureAccessLevel.READ_ONLY;
    const { result } = renderHook(() => useEntitySemanticLinks('data_product', 'p1'));
    await waitFor(() => expect(result.current.links).toEqual([LINK]));
    expect(getMock).toHaveBeenCalledTimes(1);
    expect(getMock).toHaveBeenCalledWith('/api/semantic-links/entity/data_product/p1');
    expect(result.current.canRead).toBe(true);
    expect(result.current.canWrite).toBe(false);
  });

  it('with Read/Write: reads the links and may edit them', async () => {
    perms.level = FeatureAccessLevel.READ_WRITE;
    const { result } = renderHook(() => useEntitySemanticLinks('asset', 'a1'));
    await waitFor(() => expect(result.current.links).toEqual([LINK]));
    expect(getMock).toHaveBeenCalledWith('/api/semantic-links/entity/asset/a1');
    expect(result.current.canWrite).toBe(true);
  });

  it('waits for the permissions: nothing while they load, one read once granted', async () => {
    perms.level = FeatureAccessLevel.READ_ONLY;
    perms.isLoading = true;
    const { result, rerender } = renderHook(() => useEntitySemanticLinks('data_contract', 'c1'));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getMock).not.toHaveBeenCalled();
    perms.isLoading = false;
    rerender();
    await waitFor(() => expect(result.current.links).toEqual([LINK]));
    expect(getMock).toHaveBeenCalledTimes(1);
  });

  it('no entity id: requests nothing', async () => {
    perms.level = FeatureAccessLevel.ADMIN;
    renderHook(() => useEntitySemanticLinks('asset', undefined));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getMock).not.toHaveBeenCalled();
  });

  it('reload after the read is revoked clears the links without a request', async () => {
    perms.level = FeatureAccessLevel.READ_ONLY;
    const { result, rerender } = renderHook(() => useEntitySemanticLinks('data_product', 'p1'));
    await waitFor(() => expect(result.current.links).toEqual([LINK]));
    perms.level = FeatureAccessLevel.NONE;
    rerender();
    await waitFor(() => expect(result.current.links).toEqual([]));
    expect(getMock).toHaveBeenCalledTimes(1);
  });

  // #2061 review: a reload held from before the permissions loaded must not clear the read
  // the hook started once they had
  it('a reload from an older render uses the current permission', async () => {
    perms.isLoading = true;
    perms.level = FeatureAccessLevel.READ_ONLY;
    const { result, rerender } = renderHook(() => useEntitySemanticLinks('data_contract', 'c1'));
    const staleReload = result.current.reload;
    perms.isLoading = false;
    rerender();
    await waitFor(() => expect(result.current.links).toEqual([LINK]));
    await act(async () => { await staleReload(); });
    expect(result.current.links).toEqual([LINK]);
    expect(getMock).toHaveBeenCalledTimes(2);
  });

  it('another entity: its links replace the old ones, none shown meanwhile', async () => {
    perms.level = FeatureAccessLevel.READ_ONLY;
    let release: (v: unknown) => void = () => {};
    const { result, rerender } = renderHook(({ id }) => useEntitySemanticLinks('asset', id), {
      initialProps: { id: 'a1' },
    });
    await waitFor(() => expect(result.current.links).toEqual([LINK]));
    getMock.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
    rerender({ id: 'a2' });
    await waitFor(() => expect(result.current.links).toEqual([]));
    const other = { ...LINK, id: 'l2', entity_id: 'a2' };
    await act(async () => { release({ data: [other] }); });
    expect(result.current.links).toEqual([other]);
  });
});

it('transports encoded nested property identities in a query without path decoding', async () => {
  perms.level = FeatureAccessLevel.READ_ONLY;
  const id = 'c/property/s%23%2F%25_/a%2Fb/id%23%25';
  const { result } = renderHook(() => useEntitySemanticLinks('data_contract_property', id));
  await waitFor(() => expect(result.current.links).toEqual([LINK]));
  expect(getMock).toHaveBeenCalledWith(`/api/semantic-links/entity?entity_type=data_contract_property&entity_id=${encodeURIComponent(id)}`);
});
