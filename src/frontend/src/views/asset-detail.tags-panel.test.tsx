/**
 * Every asset type shows the tags panel on its detail page, including Column, Logical Entity,
 * Logical Attribute and Delivery Channel: the asset dialog, the demo data and the s4 migration
 * give them tags, so the page shows them (matrix: .cursor/rules/10-entity-panel-matrix.mdc).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { TooltipProvider } from '@/components/ui/tooltip';

const get = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get, post: vi.fn(), put: vi.fn(), delete: vi.fn() }),
}));
vi.mock('@/stores/permissions-store', async (orig) => {
  const actual = await orig<Record<string, unknown>>();
  return {
    ...actual,
    usePermissions: () => ({ hasPermission: () => true, isLoading: false }),
  };
});

// Heavy children fetch their own data and are irrelevant here.
const { Stub, TagsPanel, FormDialog, mounts } = vi.hoisted(() => {
  const mounts = { count: 0 };
  return {
    mounts,
    Stub: () => null,
    // Counts its mounts: the panel loads its tags when it mounts
    TagsPanel: ({ entityId, entityType }: { entityId: string; entityType: string }) => {
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const { useEffect } = require('react');
      useEffect(() => { mounts.count += 1; }, []);
      return <div data-testid="tags-panel">{`${entityType}:${entityId}`}</div>;
    },
    // The edit dialog, reduced to its save
    FormDialog: ({ onSuccess }: { onSuccess: () => void }) => (
      <button type="button" onClick={onSuccess}>dialog saved</button>
    ),
  };
});
vi.mock('@/components/assets/asset-delete-dialog', () => ({ AssetDeleteDialog: Stub }));
vi.mock('@/components/common/asset-form-dialog', () => ({ AssetFormDialog: FormDialog }));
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
vi.mock('@/components/metadata/entity-tags-panel', () => ({ default: TagsPanel }));
vi.mock('@/components/quality/entity-quality-panel', () => ({ default: Stub }));
vi.mock('@/components/semantic/concept-select-dialog', () => ({ default: Stub }));
vi.mock('@/components/semantic/linked-concept-chips', () => ({ default: Stub }));
vi.mock('@/components/assets/asset-metric-view-card', () => ({
  default: Stub, mayBeMetricView: () => false,
}));

import AssetDetailView from './asset-detail';

let typeName = 'Table';

function renderPage() {
  return render(
    <TooltipProvider>
      <MemoryRouter initialEntries={['/assets/a1']}>
        <Routes>
          <Route path="/assets/:assetId" element={<AssetDetailView />} />
        </Routes>
      </MemoryRouter>
    </TooltipProvider>,
  );
}

describe('AssetDetailView tags panel', () => {
  beforeEach(() => {
    mounts.count = 0;
    typeName = 'Table';
    get.mockReset();
    get.mockImplementation(async (url: string) => {
      if (url === '/api/assets/a1') {
        return {
          data: {
            id: 'a1', name: 'thing', description: null, asset_type_id: 'tt', asset_type_name: typeName,
            platform: null, location: null, status: 'active', created_at: '2026-11-01T10:00:00Z',
            updated_at: '2026-11-01T10:00:00Z', properties: null, tags: [], domains: [],
          },
        };
      }
      if (url.startsWith('/api/assets/a1/description/history')) {
        return { data: { asset_id: 'a1', total: 0, items: [] } };
      }
      if (url.startsWith('/api/semantic-links')) return { data: [] };
      // No lifecycle loaded: the page shows the stored status
      if (url.startsWith('/api/lifecycle')) return { data: null };
      return { data: {} };
    });
  });

  it.each(['Column', 'Logical Entity', 'Logical Attribute', 'Delivery Channel', 'Table', 'Business Term'])(
    'shows the tags panel on a %s',
    async (name) => {
      typeName = name;
      renderPage();

      expect(await screen.findByTestId('tags-panel')).toHaveTextContent('asset:a1');
    },
  );

  // The panel keeps its own copy of the tags. After a save in the edit dialog the page
  // reloads the asset in the foreground, which remounts the panel, so it reads them again.
  it('reloads the tags panel after the edit dialog saves', async () => {
    renderPage();
    await screen.findByTestId('tags-panel');
    expect(mounts.count).toBe(1);

    await userEvent.click(screen.getByRole('button', { name: 'dialog saved' }));

    await waitFor(() => expect(mounts.count).toBe(2));
    expect(screen.getByTestId('tags-panel')).toBeInTheDocument();
  });
});
