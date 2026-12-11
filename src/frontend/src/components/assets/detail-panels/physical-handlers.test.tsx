import { describe, it, expect, vi, beforeEach } from 'vitest';
import '@/i18n/config';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { AssetRead } from '@/types/asset';
import { assetDetailHandlerFor, unclaimedProperties } from './registry';

const getMock = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: getMock, post: vi.fn(), delete: vi.fn() }),
}));

function asset(typeName: string, properties: Record<string, unknown>): AssetRead {
  return {
    id: 'a1', name: 'orders', asset_type_id: 't1', asset_type_name: typeName,
    platform: 'databricks', location: 'main.sales.orders', properties,
    status: 'active', relationships: [], created_at: '', updated_at: '',
  } as unknown as AssetRead;
}

function renderPanels(a: AssetRead, ontologyTypeName: string) {
  const handler = assetDetailHandlerFor(a.asset_type_name);
  return render(
    <MemoryRouter>
      {handler.panels({ asset: a, ontologyTypeName, canWrite: false }).map((p) => (
        <div key={p.id}>{p.node}</div>
      ))}
    </MemoryRouter>,
  );
}

const TABLE = {
  schema: {
    column_count: 2,
    columns: [
      { name: 'sku', data_type: 'string', nullable: false, description: 'Stock keeping unit' },
      { name: 'units_sold', data_type: 'bigint', nullable: true, is_partition_key: true },
    ],
  },
  ownership: { owner: 'owner@example.com' },
  source_tags: { domain: 'sales', certified: '' },
  statistics: { row_count: 1234 },
  source_path: 'main.sales.orders',
  connector_type: 'databricks',
  tableRole: 'fact',
};

describe('the Table and View panels', () => {
  beforeEach(() => {
    getMock.mockReset();
    getMock.mockResolvedValue({
      data: {
        entity_type: 'Table', entity_id: 'a1', name: 'orders', child_count: 1,
        children: [{
          entity_type: 'Column', entity_id: 'c1', name: 'sku', child_count: 0, children: [],
          relationship_type: 'hasColumn',
        }],
      },
    });
  });

  it('lists the columns, each linked to its Column asset when imported', async () => {
    renderPanels(asset('Table', TABLE), 'Table');

    expect(screen.getByText('Columns (2)')).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: 'sku' })).toHaveAttribute('href', '/assets/c1');
    expect(screen.getByText('units_sold')).toBeInTheDocument();
    expect(screen.getByText('Stock keeping unit')).toBeInTheDocument();
    expect(screen.getByText('partition')).toBeInTheDocument();
    expect(getMock).toHaveBeenCalledWith('/api/entity-hierarchy/Table/a1?max_depth=1');
  });

  it('shows where the asset comes from', () => {
    renderPanels(asset('View', TABLE), 'View');

    expect(screen.getByText('owner@example.com')).toBeInTheDocument();
    expect(screen.getByText('1,234')).toBeInTheDocument();
    expect(screen.getByText('domain: sales')).toBeInTheDocument();
    expect(screen.getByText('certified')).toBeInTheDocument();
  });

  it('leaves only the ontology properties to the generic panel', () => {
    expect(unclaimedProperties(TABLE, assetDetailHandlerFor('Table'))).toEqual({ tableRole: 'fact' });
  });
});

describe('the Column panel', () => {
  it("shows a metric view column's role and expression", () => {
    renderPanels(asset('Column', {
      data_type: 'bigint', nullable: false, metric_role: 'measure', expression: 'SUM(units_sold)',
    }), 'Column');

    expect(screen.getByText('Measure')).toBeInTheDocument();
    expect(screen.getByText('SUM(units_sold)')).toBeInTheDocument();
    expect(screen.getByText('bigint')).toBeInTheDocument();
  });
});
