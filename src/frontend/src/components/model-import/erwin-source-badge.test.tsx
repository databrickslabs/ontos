import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ErwinSourceBadge from './erwin-source-badge';
import { erwinModelId } from '@/lib/erwin-source';

const get = vi.fn();
const navigate = vi.fn();
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get }) }));
vi.mock('react-router-dom', async (orig) => ({
  ...(await orig<typeof import('react-router-dom')>()),
  useNavigate: () => navigate,
}));

const SOURCE = 'erwin:{M-1}+00000001/{E-1}+00000000';

describe('erwinModelId', () => {
  it('parses the model id', () => {
    expect(erwinModelId(SOURCE)).toBe('{M-1}+00000001');
    expect(erwinModelId('tableau:x/y')).toBeNull();
    expect(erwinModelId(undefined)).toBeNull();
  });
});

describe('ErwinSourceBadge', () => {
  beforeEach(() => { get.mockReset(); navigate.mockReset(); });

  it('names the model and opens its latest completed run', async () => {
    get.mockResolvedValue({ data: [
      { id: 'r-failed', status: 'failed', source_model_id: '{M-1}+00000001', source_model_name: 'Workforce' },
      { id: 'r-ok', status: 'completed', source_model_id: '{M-1}+00000001', source_model_name: 'Workforce' },
    ] });
    render(<MemoryRouter><ErwinSourceBadge sourceId={SOURCE} /></MemoryRouter>);
    const badge = await screen.findByText(/Workforce/);
    fireEvent.click(badge);
    expect(navigate).toHaveBeenCalledWith('/model-imports/r-ok');
    expect(get.mock.calls[0][0]).toContain('source_model_id=%7BM-1%7D%2B00000001')
  });

  it('falls back to the import history when the lookup fails', async () => {
    get.mockRejectedValue(new Error('403'));
    render(<MemoryRouter><ErwinSourceBadge sourceId={SOURCE} /></MemoryRouter>);
    await waitFor(() => expect(get).toHaveBeenCalled());
    fireEvent.click(screen.getByText(/erwin model/));
    expect(navigate).toHaveBeenCalledWith('/model-imports');
  });

  it('falls back to the import history when no run is visible', async () => {
    get.mockResolvedValue({ data: [] });
    render(<MemoryRouter><ErwinSourceBadge sourceId={SOURCE} /></MemoryRouter>);
    await waitFor(() => expect(get).toHaveBeenCalled());
    fireEvent.click(screen.getByText(/erwin model/));
    expect(navigate).toHaveBeenCalledWith('/model-imports');
  });
});
