/**
 * A function's or notebook's definition is highlighted in the language the
 * backend reports (`X-Definition-Language`), so a SQL function isn't shown as
 * Python.
 */
import { afterEach, describe, it, expect, vi } from 'vitest';
import { render, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AssetReviewEditor from './asset-review-editor';
import { AssetType, ReviewedAsset, ReviewedAssetStatus } from '@/types/data-asset-review';

const asset = (asset_type: AssetType): ReviewedAsset => ({
  id: 'a-1', asset_fqn: 'main.s.add_one', asset_type, status: ReviewedAssetStatus.PENDING,
  updated_at: new Date().toISOString(),
});

function renderWithDefinition(reviewed: ReviewedAsset, headers: Record<string, string>) {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('SELECT x + 1', { status: 200, headers })));
  const get = vi.fn().mockResolvedValue({ data: { enabled: false }, error: null });
  const api = { get, post: vi.fn(), put: vi.fn(), delete: vi.fn() } as any;
  return render(
    <MemoryRouter>
      <AssetReviewEditor requestId="r-1" asset={reviewed} api={api} onReviewSave={vi.fn()} />
    </MemoryRouter>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('AssetReviewEditor definition language', () => {
  it('highlights a SQL function as SQL', async () => {
    const { container } = renderWithDefinition(asset(AssetType.FUNCTION), { 'X-Definition-Language': 'sql' });

    await waitFor(() => expect(container.querySelector('code.language-sql')).not.toBeNull());
  });

  it('falls back to Python for a function when no language is reported', async () => {
    const { container } = renderWithDefinition(asset(AssetType.FUNCTION), {});

    await waitFor(() => expect(container.querySelector('code.language-python')).not.toBeNull());
  });
});
