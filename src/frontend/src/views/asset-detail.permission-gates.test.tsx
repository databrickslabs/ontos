/**
 * The asset page requests only what the caller may read: the linked concepts need
 * semantic-models Read-only, the description history assets Read-only, the Unity Catalog
 * drift assets Read/Write. A Data Consumer (none of them) got a 403 for each before.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { FeatureAccessLevel } from '@/types/settings';

const get = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get, post: vi.fn(), put: vi.fn(), delete: vi.fn() }),
}));

const ORDER: Record<string, number> = {
  [FeatureAccessLevel.NONE]: 0,
  [FeatureAccessLevel.READ_ONLY]: 1,
  [FeatureAccessLevel.READ_WRITE]: 3,
  [FeatureAccessLevel.ADMIN]: 4,
};
const perms: { levels: Record<string, FeatureAccessLevel> } = { levels: {} };
vi.mock('@/stores/permissions-store', async (orig) => {
  const actual = await orig<Record<string, unknown>>();
  return {
    ...actual,
    usePermissions: () => ({
      isLoading: false,
      hasPermission: (feature: string, required: FeatureAccessLevel) =>
        ORDER[perms.levels[feature] ?? FeatureAccessLevel.NONE] >= ORDER[required],
    }),
  };
});

const { Stub } = vi.hoisted(() => ({ Stub: () => null }));
vi.mock('@/components/assets/asset-delete-dialog', () => ({ AssetDeleteDialog: Stub }));
vi.mock('@/components/common/asset-form-dialog', () => ({ AssetFormDialog: Stub }));
vi.mock('@/components/common/business-lineage-graph', () => ({ BusinessLineageGraph: Stub }));
vi.mock('@/components/common/impact-analysis-panel', () => ({ ImpactAnalysisPanel: Stub }));
vi.mock('@/components/lineage', () => ({ BusinessLineageView: Stub }));
vi.mock('@/components/common/lineage-editor', () => ({ LineageEditor: Stub }));
vi.mock('@/components/data-products/maturity-panel', () => ({ MaturityPanel: Stub }));
vi.mock('@/components/common/entity-tree-panel', () => ({ EntityTreePanel: Stub }));
vi.mock('@/components/common/ownership-panel', () => ({ OwnershipPanel: Stub }));
vi.mock('@/components/comments', () => ({ CommentSidebar: Stub }));
vi.mock('@/components/ratings', () => ({ RatingPanel: Stub }));
vi.mock('@/components/metadata/entity-metadata-panel', () => ({ default: Stub }));
vi.mock('@/components/metadata/entity-tags-panel', () => ({ default: Stub }));
vi.mock('@/components/quality/entity-quality-panel', () => ({ default: Stub }));
vi.mock('@/components/assets/asset-metric-view-card', () => ({
  default: Stub, mayBeMetricView: () => false,
}));

import AssetDetailView from './asset-detail';

const ASSET = '/api/assets/a1';
const LINK = { id: 'l1', entity_id: 'a1', entity_type: 'asset', iri: 'urn:x:Order', label: 'Order' };

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/assets/a1']}>
      <Routes>
        <Route path="/assets/:assetId" element={<AssetDetailView />} />
      </Routes>
    </MemoryRouter>,
  );
}

const urls = () => get.mock.calls.map(([url]) => url as string);

beforeEach(() => {
  get.mockReset();
  get.mockImplementation(async (url: string) => {
    if (url === ASSET) {
      return {
        data: {
          id: 'a1', name: 'orders', description: 'Orders', asset_type_id: 'tt',
          asset_type_name: 'Table', platform: 'databricks', location: 'main.sales.orders',
          status: 'active', created_at: '2026-11-01T10:00:00Z',
          updated_at: '2026-11-20T10:00:00Z', properties: null, tags: [], domains: [],
        },
      };
    }
    if (url.startsWith(`${ASSET}/description/history`)) {
      return { data: { asset_id: 'a1', total: 0, items: [] } };
    }
    if (url === `${ASSET}/description/drift`) return { data: null };
    if (url.startsWith('/api/semantic-links')) return { data: [LINK] };
    if (url.startsWith('/api/lifecycle')) return { data: null };
    return { data: {} };
  });
});

describe('AssetDetailView permission gates', () => {
  it('Data Consumer: no concepts, history, drift or concept-list request; sections hidden', async () => {
    perms.levels = { 'data-catalog': FeatureAccessLevel.READ_ONLY };
    renderPage();
    expect(await screen.findByRole('heading', { name: 'orders' })).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(urls().filter((u) => /semantic-|description\/(history|drift)/.test(u))).toEqual([]);
    expect(screen.queryByText('Order')).not.toBeInTheDocument();
    expect(screen.queryByTestId('asset-description-history')).not.toBeInTheDocument();
  });

  it('semantic-models Read-only (after #1975): reads and shows the concepts, cannot edit', async () => {
    perms.levels = { 'semantic-models': FeatureAccessLevel.READ_ONLY };
    renderPage();
    await waitFor(() => expect(urls()).toContain('/api/semantic-links/entity/asset/a1'));
    const section = await screen.findByTestId('asset-linked-concepts');
    expect(await within(section).findByText('Order')).toBeInTheDocument();
    // Adding or removing a link needs Read/Write
    expect(within(section).queryByRole('button')).not.toBeInTheDocument();
    expect(urls().some((u) => u.includes('/description/'))).toBe(false);
  });

  it('semantic-models Read/Write: the section offers Add', async () => {
    perms.levels = { 'semantic-models': FeatureAccessLevel.READ_WRITE };
    renderPage();
    const section = await screen.findByTestId('asset-linked-concepts');
    expect(await within(section).findByRole('button', { name: 'Add' })).toBeInTheDocument();
  });

  it('assets and semantic-models Read/Write: reads concepts, history and drift', async () => {
    perms.levels = {
      assets: FeatureAccessLevel.READ_WRITE,
      'semantic-models': FeatureAccessLevel.READ_WRITE,
    };
    renderPage();
    await waitFor(() => {
      expect(urls()).toContain('/api/semantic-links/entity/asset/a1');
      expect(urls().some((u) => u.startsWith(`${ASSET}/description/history`))).toBe(true);
      expect(urls()).toContain(`${ASSET}/description/drift`);
    });
    // The closed concept picker still requests no concept list
    expect(urls().some((u) => u.startsWith('/api/semantic-models/'))).toBe(false);
  });
});
