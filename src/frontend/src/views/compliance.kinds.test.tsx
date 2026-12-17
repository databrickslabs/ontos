/**
 * The Compliance page lists General policies by default, keeps the kind tab in
 * the URL, and only the General policies feed the overall score (#1630).
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';

const get = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get, post: vi.fn(), put: vi.fn(), delete: vi.fn(), loading: false }),
}));

import i18n from '@/i18n/config';
import Compliance from './compliance';

const GENERAL = {
  id: 'g-1', name: 'Owner is set', description: 'd', rule: 'r', compliance: 40,
  history: [], created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
  is_active: true, severity: 'high', category: 'Governance', kind: 'general',
};
const MATURITY = {
  id: 'm-1', name: '[Maturity L1] Name is defined', description: 'd', rule: 'r', compliance: null,
  history: [], created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
  is_active: true, severity: 'high', category: 'Maturity', kind: 'maturity',
};

function payloadFor(url: string) {
  const kind = new URL(url, 'http://x').searchParams.get('kind') ?? 'all';
  const policies = kind === 'general' ? [GENERAL] : kind === 'maturity' ? [MATURITY] : [GENERAL, MATURITY];
  return {
    data: {
      policies,
      stats: {
        overall_compliance: kind === 'maturity' ? null : 40,
        active_policies: policies.length,
        critical_issues: 0,
        scored_policies: kind === 'maturity' ? 0 : 1,
        not_yet_run: 0,
      },
      kind_counts: { general: 1, maturity: 1 },
    },
  };
}

function Location() {
  const { search } = useLocation();
  return <div data-testid="location-search">{search}</div>;
}

function renderPage(path = '/compliance') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/compliance" element={<><Compliance /><Location /></>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('Compliance kind tabs', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
    get.mockReset();
  });

  it('opens on General and asks the API for general policies only', async () => {
    get.mockImplementation(async (url: string) => payloadFor(url));
    renderPage();

    expect(await screen.findByText('Owner is set')).toBeInTheDocument();
    expect(screen.queryByText('[Maturity L1] Name is defined')).not.toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('/api/compliance/policies?kind=general');
    expect(screen.getByTestId('kind-count-general')).toHaveTextContent('1');
    expect(screen.getByTestId('kind-count-maturity')).toHaveTextContent('1');
    expect(screen.getByTestId('overall-score')).toHaveTextContent('40%');
  });

  it('switching to Maturity lists its checks, keeps the tab in the URL and shows no score', async () => {
    get.mockImplementation(async (url: string) => payloadFor(url));
    renderPage();
    await screen.findByText('Owner is set');

    await userEvent.click(screen.getByTestId('kind-tab-maturity'));

    expect(await screen.findByText('[Maturity L1] Name is defined')).toBeInTheDocument();
    expect(screen.queryByText('Owner is set')).not.toBeInTheDocument();
    expect(get).toHaveBeenLastCalledWith('/api/compliance/policies?kind=maturity');
    expect(screen.getByTestId('location-search')).toHaveTextContent('kind=maturity');
    expect(screen.getByTestId('overall-score')).toHaveTextContent('Not scored');
  });

  it('reads the kind from the URL on load', async () => {
    get.mockImplementation(async (url: string) => payloadFor(url));
    renderPage('/compliance?kind=all');

    expect(await screen.findByText('[Maturity L1] Name is defined')).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('/api/compliance/policies?kind=all');
  });

  it('says what the score is based on', async () => {
    get.mockImplementation(async (url: string) => ({
      data: {
        ...payloadFor(url).data,
        stats: { overall_compliance: 40, active_policies: 3, critical_issues: 0, scored_policies: 1, not_yet_run: 2 },
      },
    }));
    renderPage();

    await waitFor(() =>
      expect(screen.getByTestId('score-basis')).toHaveTextContent(
        'Based on 1 active policies with a score; 2 not yet run are not counted.',
      ),
    );
  });
});
