import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { DataProduct } from '@/types/data-product';
import type { DataProductType } from '@/types/data-product-type';
import DataProductGraphView from './data-product-graph-view';

const PRODUCTS = [
  {
    id: 'p1',
    name: 'Orders',
    version: '1.0.0',
    customProperties: [{ property: 'productType', value: 'golden-record' }],
  },
] as unknown as DataProduct[];

const TYPES: DataProductType[] = [
  {
    id: 'golden-record',
    key: 'golden-record',
    label: 'Golden Record',
    color: 'emerald',
    sort_order: 1,
    is_active: true,
    is_default: false,
    is_imported: false,
    is_seeded: false,
    has_seeded_label: false,
    usage_count: 0,
  },
];

const renderGraph = (productTypes: DataProductType[]) => (
  <DataProductGraphView
    products={PRODUCTS}
    productTypes={productTypes}
    viewMode="graph"
    setViewMode={vi.fn()}
    navigate={vi.fn()}
  />
);

describe('DataProductGraphView', () => {
  it('updates a node badge when the types arrive after the graph opened', () => {
    // The graph opens before /api/data-product-types has answered.
    const { rerender } = render(renderGraph([]));
    expect(screen.getByText('golden-record')).toBeInTheDocument();

    rerender(renderGraph(TYPES));

    const badge = screen.getByText('Golden Record');
    expect(badge.className).toContain('bg-emerald-100');
    expect(screen.queryByText('golden-record')).not.toBeInTheDocument();
  });
});
