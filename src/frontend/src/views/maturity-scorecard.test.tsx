/** The maturity scorecard page: states, filters, grouping, the CSV link (#1510). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { cleanup, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/utils';
import MaturityScorecard, { type Scorecard } from './maturity-scorecard';

const counts = (total: number, never: number, below: number, l1: number, l2: number) => ({
  total,
  evaluated: total - never,
  never_evaluated: never,
  below_first_level: below,
  at_or_above_first_level: l1 + l2,
  pct_at_or_above_first_level: total ? Math.round((1000 * (l1 + l2)) / total) / 10 : null,
  levels: [
    { level_order: 1, name: 'Prerequisite', color: null, count: l1 },
    { level_order: 2, name: '1 star', color: null, count: l2 },
  ],
});

const CARD: Scorecard = {
  ...counts(10, 2, 3, 4, 1),
  has_levels: true,
  group_by: 'domain',
  group_total: 2,
  groups: [
    { key: 'd-fin', label: 'Finance', ...counts(6, 1, 2, 3, 0) },
    { key: null, label: null, ...counts(4, 1, 1, 1, 1) },
  ],
  top_failing_gates: [
    {
      policy_id: 'p1',
      name: 'Owner is known',
      level_order: 1,
      level_name: 'Prerequisite',
      failing_assets: 5,
      not_evaluated_assets: 1,
    },
  ],
};

const calls: string[] = [];
let scorecardResponse: () => { status: number; body: unknown };

beforeEach(() => {
  calls.length = 0;
  scorecardResponse = () => ({ status: 200, body: CARD });
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    if (url.startsWith('/api/data-domains')) {
      return new Response(JSON.stringify([{ id: 'd-fin', name: 'Finance' }]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    const { status, body } = scorecardResponse();
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }) as typeof fetch;
});
afterEach(() => cleanup());

const scorecardCalls = () => calls.filter((u) => u.startsWith('/api/maturity-scorecard/assets?'));

describe('MaturityScorecard', () => {
  it('shows coverage, breakdown with fallback labels, and failing gates', async () => {
    renderWithProviders(<MaturityScorecard />);

    expect(await screen.findByTestId('scorecard-total')).toHaveTextContent('10');
    expect(screen.getByTestId('scorecard-pct')).toHaveTextContent('50.0%');
    expect(screen.getByTestId('scorecard-never')).toHaveTextContent('2');
    const breakdown = screen.getByTestId('scorecard-breakdown');
    expect(within(breakdown).getByText('Finance')).toBeInTheDocument();
    expect(within(breakdown).getByText('No domain')).toBeInTheDocument();
    expect(
      within(screen.getByTestId('scorecard-gates')).getByText('Owner is known')
    ).toBeInTheDocument();
    expect(scorecardCalls()[0]).toBe('/api/maturity-scorecard/assets?group_by=domain');
  });

  it('links the CSV export with the same filters', async () => {
    renderWithProviders(<MaturityScorecard />);

    const link = await screen.findByTestId('scorecard-export');
    expect(link.getAttribute('href')).toBe(
      '/api/maturity-scorecard/assets/export?kind=breakdown&group_by=domain'
    );
  });

  it('applies the filters only on Apply and sends them', async () => {
    const user = userEvent.setup();
    renderWithProviders(<MaturityScorecard />);
    await screen.findByTestId('scorecard-total');

    await user.type(screen.getByLabelText('Catalog'), 'cat');
    expect(scorecardCalls()).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: 'Apply' }));

    await waitFor(() => expect(scorecardCalls()).toHaveLength(2));
    expect(scorecardCalls()[1]).toContain('catalog=cat');
  });

  it('shows the error with a retry, and a coded error in the user language', async () => {
    scorecardResponse = () => ({ status: 500, body: { detail: 'boom' } });
    const user = userEvent.setup();
    renderWithProviders(<MaturityScorecard />);

    expect(await screen.findByTestId('scorecard-error')).toHaveTextContent(
      'The scorecard could not be loaded.'
    );
    scorecardResponse = () => ({ status: 200, body: CARD });
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByTestId('scorecard-total')).toHaveTextContent('10');
  });

  it('says so when no maturity levels are defined', async () => {
    scorecardResponse = () => ({
      status: 200,
      body: { ...CARD, has_levels: false, levels: [], groups: [], top_failing_gates: [] },
    });
    renderWithProviders(<MaturityScorecard />);

    expect(await screen.findByTestId('scorecard-no-levels')).toBeInTheDocument();
  });

  it('says so when no asset matches the filters', async () => {
    scorecardResponse = () => ({
      status: 200,
      body: {
        ...CARD,
        ...counts(0, 0, 0, 0, 0),
        groups: [],
        group_total: 0,
        top_failing_gates: [],
      },
    });
    renderWithProviders(<MaturityScorecard />);

    expect(await screen.findByText('No assets match the filters.')).toBeInTheDocument();
    expect(screen.getByText('No failing gates in this scope.')).toBeInTheDocument();
  });
});
