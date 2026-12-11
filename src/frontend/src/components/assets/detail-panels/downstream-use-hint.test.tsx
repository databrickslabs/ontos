import { describe, it, expect, vi, beforeEach } from 'vitest';
import '@/i18n/config';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { AssetRead } from '@/types/asset';
import { DownstreamUseHint } from './downstream-use-hint';

const postMock = vi.fn();
const toastMock = vi.fn();
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ post: postMock }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: toastMock }) }));

function asset(properties: Record<string, unknown> = {}, type = 'Metric View'): AssetRead {
  return {
    id: 'a1', name: 'mv', asset_type_name: type, platform: 'databricks', properties,
  } as unknown as AssetRead;
}

function renderHint(a: AssetRead, canWrite = false, onRefreshed = vi.fn()) {
  return render(
    <MemoryRouter><DownstreamUseHint asset={a} canWrite={canWrite} onRefreshed={onRefreshed} /></MemoryRouter>,
  );
}

describe('DownstreamUseHint', () => {
  beforeEach(() => { postMock.mockReset(); toastMock.mockReset(); });

  it('says how many Downstream Uses are not in Ontos, with a way to import them', () => {
    renderHint(asset({ downstream_unresolved: { count: 3, items: [] } }));

    expect(screen.getByText(/3 more Downstream Uses not in Ontos/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Import' })).toHaveAttribute('href', '/schema-importer');
    expect(screen.queryByText('Refresh from lineage')).toBeNull();
  });

  it('renders nothing for readers when lineage found nothing, or for other types', () => {
    const { container } = renderHint(asset());
    expect(container).toBeEmptyDOMElement();
    const other = renderHint(asset({ downstream_unresolved: { count: 1 } }, 'Dashboard'));
    expect(other.container).toBeEmptyDOMElement();
  });

  it('lets writers refresh from lineage', async () => {
    postMock.mockResolvedValue({ data: { linked: 1, unresolved: 2 } });
    const onRefreshed = vi.fn();
    renderHint(asset(), true, onRefreshed);

    fireEvent.click(screen.getByText('Refresh from lineage'));

    await waitFor(() => expect(onRefreshed).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith('/api/assets/a1/downstream-use/refresh', {});
    expect(toastMock).toHaveBeenCalledWith({ title: 'Lineage read: 1 linked, 2 not in Ontos' });
  });

  it('explains when lineage is not available', async () => {
    postMock.mockResolvedValue({ data: null, error: 'x', errorCode: 'lineage_unavailable' });
    renderHint(asset(), true);

    fireEvent.click(screen.getByText('Refresh from lineage'));

    await waitFor(() => expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive', description: expect.stringMatching(/system.access.table_lineage/),
    })));
  });
});
