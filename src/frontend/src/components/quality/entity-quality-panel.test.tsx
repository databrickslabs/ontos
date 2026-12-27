import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@/i18n/config';
import EntityQualityPanel from './entity-quality-panel';

const item = (over: Record<string, unknown>) => ({
  id: String(Math.random()), entity_id: 'c1', entity_type: 'data_contract', title: 't', dimension: 'completeness',
  source: 'dqx', score_percent: 99, measured_at: '2026-12-27T06:00:00Z', created_at: '2026-12-27T06:00:00Z',
  updated_at: '2026-12-27T06:00:00Z', ...over,
});

function mockApi(items: unknown[], bySource: Record<string, number> = {}, summary: Record<string, unknown> = {}) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: true,
    json: async () => (url.includes('/summary')
      ? { overall_score_percent: 99, items_count: items.length, by_dimension: {}, by_source: bySource, measured_at: null, ...summary }
      : items),
  })));
}

describe('EntityQualityPanel measured rule and column (#898)', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('names the rule and the column a measurement measured', async () => {
    mockApi([
      item({ title: 'column rule', check_id: 'r1', check_name: 'no nulls', property_id: 'p1', property_name: 'order_id', check_fingerprint: 'f' }),
      item({ title: 'rule removed', check_id: null, check_fingerprint: 'f', property_id: 'p1', property_name: 'order_id' }),
      item({ title: 'plain' }),
    ]);
    render(<EntityQualityPanel entityId="c1" entityType="data_contract" />);
    const targets = await screen.findAllByTestId('quality-item-target');
    expect(targets.map(t => t.textContent)).toEqual([
      'Rule: no nulls · Column: order_id',
      'Rule removed · Column: order_id',
    ]);
  });
});

describe('EntityQualityPanel by source (#1102)', () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows each source's score", async () => {
    mockApi([item({ title: 'm' })], { dqx: 90, dbt: 70 });
    render(<EntityQualityPanel entityId="c1" entityType="data_contract" />);
    expect((await screen.findByTestId('quality-by-source')).textContent).toBe('By source: dqx 90.0% · dbt 70.0%');
  });

  it('shows nothing without sources', async () => {
    mockApi([]);
    render(<EntityQualityPanel entityId="c1" entityType="data_contract" />);
    // the summary has loaded (its overall score shows), and no sources are listed
    await screen.findByText('99.0%');
    expect(screen.queryByTestId('quality-by-source')).toBeNull();
  });
});

describe('EntityQualityPanel last DQ run of an asset (#2125)', () => {
  afterEach(() => vi.unstubAllGlobals());
  const last = { measured_at: '2026-12-24T06:00:00Z', measured_source: 'dqx' };

  it('shows the last run and its source', async () => {
    mockApi([item({ entity_type: 'asset' })], { dqx: 99 }, last);
    render(<EntityQualityPanel entityId="a1" entityType="asset" />);
    const line = await screen.findByTestId('quality-last-dq-run');
    expect(line.textContent).toMatch(/^Last DQ run: .+ \(dqx\)$/);
    expect(screen.queryByTestId('quality-dq-stale')).toBeNull();
  });

  it('says the run is stale when a gate on it failed', async () => {
    mockApi([item({ entity_type: 'asset' })], { dqx: 99 }, last);
    render(<EntityQualityPanel entityId="a1" entityType="asset" dqRunGate={{ code: 'maturity_dq_run_stale', days: 9 }} />);
    expect((await screen.findByTestId('quality-dq-stale')).textContent).toBe('Stale: last data quality run 9 days ago');
  });

  it('says no run was found', async () => {
    mockApi([]);
    render(<EntityQualityPanel entityId="a1" entityType="asset" dqRunGate={{ code: 'maturity_dq_no_run' }} />);
    expect((await screen.findByTestId('quality-dq-stale')).textContent).toBe('Stale: no data quality run found');
  });

  it('keeps "last measured" for other entities', async () => {
    mockApi([item({})], { dqx: 99 }, last);
    render(<EntityQualityPanel entityId="c1" entityType="data_contract" dqRunGate={{ code: 'maturity_dq_no_run' }} />);
    expect(await screen.findByText(/^Last measured /)).toBeTruthy();
    expect(screen.queryByTestId('quality-last-dq-run')).toBeNull();
    expect(screen.queryByTestId('quality-dq-stale')).toBeNull();
  });
});

describe('EntityQualityPanel tells the asset page about changes (#2125)', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('calls onItemsChanged after a delete', async () => {
    mockApi([item({ entity_type: 'asset', entity_id: 'a1', title: 'completeness run' })]);
    const onItemsChanged = vi.fn();
    render(<EntityQualityPanel entityId="a1" entityType="asset" onItemsChanged={onItemsChanged} />);
    await screen.findByText('completeness run');
    expect(onItemsChanged).not.toHaveBeenCalled();  // not for the first load
    const remove = document.querySelector('button.text-destructive') as HTMLButtonElement;
    remove.click();
    await vi.waitFor(() => expect(onItemsChanged).toHaveBeenCalledTimes(1));
  });
});
