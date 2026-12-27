import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@/i18n/config';
import EntityQualityPanel from './entity-quality-panel';

const item = (over: Record<string, unknown>) => ({
  id: String(Math.random()), entity_id: 'c1', entity_type: 'data_contract', title: 't', dimension: 'completeness',
  source: 'dqx', score_percent: 99, measured_at: '2026-12-27T06:00:00Z', created_at: '2026-12-27T06:00:00Z',
  updated_at: '2026-12-27T06:00:00Z', ...over,
});

function mockApi(items: unknown[]) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: true,
    json: async () => (url.includes('/summary')
      ? { overall_score_percent: 99, items_count: items.length, by_dimension: {}, by_source: {}, measured_at: null }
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
