/**
 * Approving the last asset approves the request on the backend (#181). The
 * details view says so, and re-reads the request so it shows the new status.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

const getMock = vi.fn();
const toast = vi.fn();

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: getMock, put: vi.fn(), patch: vi.fn() }),
}));
vi.mock('@/components/ui/toaster', () => ({ Toaster: () => null }));
vi.mock('@/components/common/relative-date', () => ({ RelativeDate: () => null }));
vi.mock('@/components/ui/data-table', () => ({
  DataTable: ({ columns, data }: any) => (
    <div>
      {data.map((row: any) => (
        <div key={row.id}>
          {columns.find((c: any) => c.id === 'actions').cell({ row: { original: row } })}
        </div>
      ))}
    </div>
  ),
}));
// The editor saves the asset as approved
vi.mock('@/components/data-asset-reviews/asset-review-editor', () => ({
  default: ({ asset, onReviewSave }: any) => (
    <button onClick={() => onReviewSave({ ...asset, status: 'approved' })}>approve-asset</button>
  ),
}));

import DataAssetReviewDetails from './data-asset-review-details';

const asset = (id: string, status: string) => ({
  id, asset_fqn: `main.s.${id}`, asset_type: 'table', status, updated_at: '2026-12-10T10:00:00Z',
});
const request = (status: string, assets: any[]) => ({
  id: 'r1', title: 'Review', requester_email: 'req@x.com', reviewer_email: 'rev@x.com',
  status, created_at: '2026-12-10T09:00:00Z', updated_at: '2026-12-10T10:00:00Z', assets,
});

function renderDetails() {
  render(
    <MemoryRouter initialEntries={['/data-asset-reviews/r1']}>
      <Routes>
        <Route path="/data-asset-reviews/:requestId" element={<DataAssetReviewDetails />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('DataAssetReviewDetails when every asset is approved', () => {
  beforeEach(() => vi.clearAllMocks());

  it('re-reads the request after the last asset is approved and says so', async () => {
    getMock
      .mockResolvedValueOnce({ data: request('queued', [asset('a1', 'approved'), asset('a2', 'pending')]) })
      .mockResolvedValueOnce({ data: request('approved', [asset('a1', 'approved'), asset('a2', 'approved')]) });
    renderDetails();
    expect(screen.queryByText('data-asset-reviews:details.allAssetsApproved')).toBeNull();

    fireEvent.click((await screen.findAllByText('data-asset-reviews:details.review'))[1]);
    fireEvent.click(await screen.findByText('approve-asset'));

    expect(await screen.findByText('data-asset-reviews:details.allAssetsApproved')).toBeTruthy();
    await waitFor(() => expect(getMock).toHaveBeenCalledTimes(2));
    expect(getMock).toHaveBeenLastCalledWith('/api/data-asset-reviews/r1');
  });

  it('says nothing when the request was not approved with its assets', async () => {
    getMock
      .mockResolvedValueOnce({ data: request('denied', [asset('a1', 'approved'), asset('a2', 'pending')]) })
      .mockResolvedValueOnce({ data: request('denied', [asset('a1', 'approved'), asset('a2', 'approved')]) });
    renderDetails();

    fireEvent.click((await screen.findAllByText('data-asset-reviews:details.review'))[1]);
    fireEvent.click(await screen.findByText('approve-asset'));

    await waitFor(() => expect(getMock).toHaveBeenCalledTimes(2));
    expect(screen.queryByText('data-asset-reviews:details.allAssetsApproved')).toBeNull();
  });

  it('does not re-read the request while an asset is still open', async () => {
    getMock.mockResolvedValueOnce({
      data: request('queued', [asset('a1', 'pending'), asset('a2', 'pending')]),
    });
    renderDetails();

    fireEvent.click((await screen.findAllByText('data-asset-reviews:details.review'))[0]);
    fireEvent.click(await screen.findByText('approve-asset'));

    await waitFor(() => expect(screen.queryByText('approve-asset')).toBeTruthy());
    expect(screen.queryByText('data-asset-reviews:details.allAssetsApproved')).toBeNull();
    expect(getMock).toHaveBeenCalledTimes(1);
  });
});
