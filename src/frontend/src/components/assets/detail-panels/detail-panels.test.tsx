import { describe, it, expect } from 'vitest';
import '@/i18n/config';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { assetDetailHandlerFor, unclaimedProperties } from './registry';
import { GenericPropertiesPanel, StoragePropertiesPanel } from './generic-properties-panel';
import { humanizeKey } from './property-value';

const IMPORTED_VIEW = {
  schema: {
    column_count: 2,
    columns: [
      { name: 'Brand', data_type: 'string', nullable: true, description: null },
      { name: 'Units Sold', data_type: 'bigint', nullable: false, description: null },
    ],
  },
  ownership: { owner: 'someone@example.com' },
  source_path: 'main.sales.orders_mv',
  connector_type: 'databricks',
  source_tags: { domain: 'sales' },
  storage_properties: { 'delta.enableChangeDataFeed': 'true' },
};

describe('the registry', () => {
  it('gives types without a handler no panels', () => {
    const handler = assetDetailHandlerFor('Stream');
    expect(handler.claims).toEqual([]);
    expect(handler.panels({ asset: {} as never, ontologyTypeName: 'Stream', canWrite: false })).toEqual([]);
    expect(assetDetailHandlerFor(undefined).claims).toEqual([]);
  });

  it('leaves the keys a handler claims, and the storage properties, to their panels', () => {
    const policy = assetDetailHandlerFor('Policy');
    const rest = unclaimedProperties(
      { policyType: 'access', policyContent: 'x', owner: 'a@b.c', storage_properties: {} },
      policy,
    );
    expect(rest).toEqual({ owner: 'a@b.c' });
  });
});

describe('the generic Properties panel', () => {
  it('lays out nested properties without any JSON', () => {
    const { container } = render(
      <GenericPropertiesPanel
        properties={unclaimedProperties(IMPORTED_VIEW, assetDetailHandlerFor('Stream'))}
        raw={IMPORTED_VIEW}
      />,
    );

    // A list of objects is a table; an object is labelled rows
    const table = screen.getByRole('table');
    expect(within(table).getByText('Units Sold')).toBeInTheDocument();
    expect(within(table).getByText('Data Type')).toBeInTheDocument();
    expect(screen.getByText('Owner')).toBeInTheDocument();
    expect(screen.getByText('someone@example.com')).toBeInTheDocument();
    expect(screen.getByText('Source Path')).toBeInTheDocument();
    // Storage properties have their own panel
    expect(screen.queryByText('Storage Properties')).toBeNull();
    expect(container.querySelector('pre')).toBeNull();
    expect(container.textContent).not.toContain('{');
  });

  it('shows the raw properties only on request', () => {
    render(<GenericPropertiesPanel properties={{ a: 1 }} raw={{ a: 1 }} />);

    expect(screen.queryByTestId('asset-properties-raw')).toBeNull();
    fireEvent.click(screen.getByText('View raw'));
    expect(screen.getByTestId('asset-properties-raw')).toHaveTextContent('"a": 1');
  });

  it('renders nothing without properties', () => {
    const { container } = render(<GenericPropertiesPanel properties={{}} raw={{}} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('the Storage properties panel', () => {
  it('is collapsed, and lists the settings as the platform spells them when opened', () => {
    render(<StoragePropertiesPanel storage={IMPORTED_VIEW.storage_properties} />);

    expect(screen.queryByText('delta.enableChangeDataFeed')).toBeNull();
    fireEvent.click(screen.getByText('Storage properties'));
    expect(screen.getByText('delta.enableChangeDataFeed')).toBeInTheDocument();
  });

  it('renders nothing without settings', () => {
    const { container } = render(<StoragePropertiesPanel storage={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('humanizeKey', () => {
  it.each([
    ['source_path', 'Source Path'],
    ['columnCount', 'Column Count'],
    ['is_partition_key', 'Is Partition Key'],
  ])('%s → %s', (key, label) => expect(humanizeKey(key)).toBe(label));
});
