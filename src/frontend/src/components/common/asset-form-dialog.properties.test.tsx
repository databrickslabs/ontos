/**
 * Editing a column in the asset dialog keeps its stored properties: the form
 * shows only the ontology fields (is nullable, is primary key, ...), and saving
 * used to replace `properties` with them, dropping `data_type` and the rest.
 *
 * The Radix Select hangs in jsdom and the domain selector fetches, so both are stubbed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const mockGet = vi.fn();
// The status picker's lifecycle reads answer nothing here (tested on their own)
const mockApiGet = (url: string, ...rest: unknown[]) => (
  url.startsWith('/api/lifecycle')
    ? Promise.resolve({ data: null, error: 'not found' })
    : mockGet(url, ...rest)
);
const mockPost = vi.fn();
const mockPut = vi.fn();

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({
    get: mockApiGet, post: mockPost, put: mockPut, delete: vi.fn(), loading: false,
  }),
}));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key, i18n: { language: 'en', changeLanguage: vi.fn() },
  }),
}));

vi.mock('@/components/ui/domain-multi-selector', () => ({ default: () => null }));

vi.mock('@/components/ui/select', () => ({
  Select: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectTrigger: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectValue: () => null,
  SelectContent: () => null,
  SelectItem: () => null,
}));

import { AssetFormDialog } from './asset-form-dialog';
import type { AssetRead } from '@/types/asset';

const field = (name: string, label: string, order: number) => ({
  iri: `http://ontos.app/ontology#${name}`, name, label, range_type: 'boolean',
  field_type: 'boolean', field_order: order, is_required: false, field_group: 'technical',
});

const COLUMN_SCHEMA = {
  type_iri: 'http://ontos.app/ontology#Column',
  type_label: 'Column',
  fields: [field('isNullable', 'is nullable', 11), field('isPrimaryKey', 'is primary key', 12)],
};

const column = {
  id: 'col-1',
  name: 'order_date',
  description: 'Order day',
  status: 'active',
  platform: 'Databricks',
  location: 'main.sales.orders.order_date',
  asset_type_id: 'type-column',
  properties: { data_type: 'DATE', nullable: true, comment: 'Order day' },
  domains: [],
} as unknown as AssetRead;

describe('AssetFormDialog edit', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGet.mockResolvedValue({ data: COLUMN_SCHEMA });
    mockPut.mockResolvedValue({ data: column });
  });

  it('keeps the stored properties the form does not show', async () => {
    render(
      <AssetFormDialog
        isOpen
        onOpenChange={vi.fn()}
        onSuccess={vi.fn()}
        assetTypeId="type-column"
        assetTypeName="Column"
        assetTypeIri="http://ontos.app/ontology#Column"
        asset={column}
      />,
    );

    const primaryKey = await screen.findByRole('checkbox', { name: /primary key/i });
    await userEvent.click(primaryKey);
    await userEvent.click(screen.getByRole('button', { name: 'common:actions.saveChanges' }));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    const [url, payload] = mockPut.mock.calls[0];
    expect(url).toBe('/api/assets/col-1');
    // Only the edited field, for the server to merge: data_type & co. are kept there
    expect(payload.properties).toEqual({ isPrimaryKey: true });
    expect(payload.properties_mode).toBe('merge');
  });

  it('sends nothing for the properties when none was edited', async () => {
    render(
      <AssetFormDialog
        isOpen onOpenChange={vi.fn()} onSuccess={vi.fn()}
        assetTypeId="type-column" assetTypeName="Column"
        assetTypeIri="http://ontos.app/ontology#Column"
        asset={column}
      />,
    );

    await screen.findByRole('checkbox', { name: /primary key/i });
    await userEvent.click(screen.getByRole('button', { name: 'common:actions.saveChanges' }));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    const payload = mockPut.mock.calls[0][1];
    expect(payload).not.toHaveProperty('properties');
    expect(payload).not.toHaveProperty('properties_mode');
  });

  it('sends a cleared property as null when the last property is cleared', async () => {
    const note = {
      ...column, id: 'col-2', properties: { classification: 'internal' },
    } as unknown as AssetRead;
    mockGet.mockResolvedValue({
      data: {
        ...COLUMN_SCHEMA,
        fields: [{
          ...field('classification', 'classification', 13), range_type: 'string',
          field_type: 'text',
        }],
      },
    });
    render(
      <AssetFormDialog
        isOpen
        onOpenChange={vi.fn()}
        onSuccess={vi.fn()}
        assetTypeId="type-column"
        assetTypeName="Column"
        assetTypeIri="http://ontos.app/ontology#Column"
        asset={note}
      />,
    );

    const input = await screen.findByDisplayValue('internal');
    await userEvent.clear(input);
    await userEvent.click(screen.getByRole('button', { name: 'common:actions.saveChanges' }));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    // Merged on the server: null removes the key, the others (internal ones too) stay
    expect(mockPut.mock.calls[0][1].properties).toEqual({ classification: null });
    expect(mockPut.mock.calls[0][1].properties_mode).toBe('merge');
  });

  it('reads the stored properties of a list row (Asset Explorer) to show them', async () => {
    // A list row (AssetSummary) has no properties: the dialog reads the asset
    const { properties: _omit, ...row } = column as unknown as Record<string, unknown>;
    mockGet.mockImplementation(async (url: string) => (
      url === '/api/assets/col-1' ? { data: column } : { data: COLUMN_SCHEMA }
    ));
    render(
      <AssetFormDialog
        isOpen onOpenChange={vi.fn()} onSuccess={vi.fn()}
        assetTypeId="type-column" assetTypeName="Column"
        assetTypeIri="http://ontos.app/ontology#Column"
        asset={row as unknown as AssetRead}
      />,
    );

    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/assets/col-1'));
    const primaryKey = await screen.findByRole('checkbox', { name: /primary key/i });
    await userEvent.click(primaryKey);
    await userEvent.click(screen.getByRole('button', { name: 'common:actions.saveChanges' }));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    expect(mockPut.mock.calls[0][1].properties).toEqual({ isPrimaryKey: true });
  });

  it('keeps the form closed until the stored properties are read', async () => {
    const { properties: _omit, ...row } = column as unknown as Record<string, unknown>;
    let resolveRead: (value: unknown) => void = () => {};
    mockGet.mockImplementation((url: string) => (
      url === '/api/assets/col-1'
        ? new Promise((resolve) => { resolveRead = resolve; })
        : Promise.resolve({ data: COLUMN_SCHEMA })
    ));
    render(
      <AssetFormDialog
        isOpen onOpenChange={vi.fn()} onSuccess={vi.fn()}
        assetTypeId="type-column" assetTypeName="Column"
        assetTypeIri="http://ontos.app/ontology#Column"
        asset={row as unknown as AssetRead}
      />,
    );

    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/assets/col-1'));
    // Nothing to edit yet, so a late read can't reset the user's edits
    expect(screen.queryByRole('checkbox', { name: /primary key/i })).not.toBeInTheDocument();
    resolveRead({ data: column });
    expect(await screen.findByRole('checkbox', { name: /primary key/i })).toBeInTheDocument();
  });

  it('announces the properties read as a status until it resolves', async () => {
    const { properties: _omit, ...row } = column as unknown as Record<string, unknown>;
    let resolveRead: (value: unknown) => void = () => {};
    mockGet.mockImplementation((url: string) => (
      url === '/api/assets/col-1'
        ? new Promise((resolve) => { resolveRead = resolve; })
        : Promise.resolve({ data: COLUMN_SCHEMA })
    ));
    render(
      <AssetFormDialog
        isOpen onOpenChange={vi.fn()} onSuccess={vi.fn()}
        assetTypeId="type-column" assetTypeName="Column"
        assetTypeIri="http://ontos.app/ontology#Column"
        asset={row as unknown as AssetRead}
      />,
    );

    // The schema has loaded; only the properties read is pending, and it is announced
    const status = screen.getByRole('status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    await waitFor(() => expect(status).toHaveTextContent('common:assetForm.loadingSchema'));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/assets/col-1'));

    resolveRead({ data: column });
    await screen.findByRole('checkbox', { name: /primary key/i });
    // The region stays mounted (the same node) and is empty once the read is done
    expect(screen.getByRole('status')).toBe(status);
    expect(status).toBeEmptyDOMElement();
  });

  it('says so and blocks Save when the stored properties cannot be read', async () => {
    const { properties: _omit, ...row } = column as unknown as Record<string, unknown>;
    mockGet.mockImplementation(async (url: string) => (
      url === '/api/assets/col-1' ? { error: 'boom' } : { data: COLUMN_SCHEMA }
    ));
    render(
      <AssetFormDialog
        isOpen onOpenChange={vi.fn()} onSuccess={vi.fn()}
        assetTypeId="type-column" assetTypeName="Column"
        assetTypeIri="http://ontos.app/ontology#Column"
        asset={row as unknown as AssetRead}
      />,
    );

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'common:assetFormStoredProperties.loadError',
    );
    expect(screen.getByRole('button', { name: 'common:actions.saveChanges' })).toBeDisabled();
    expect(mockPut).not.toHaveBeenCalled();
  });

  it('ignores a late read of the previous row when the dialog moves to another one', async () => {
    const { properties: _omit, ...row1 } = column as unknown as Record<string, unknown>;
    const row2 = { ...row1, id: 'col-2', name: 'order_id' };
    let resolveFirst: (value: unknown) => void = () => {};
    mockGet.mockImplementation((url: string) => {
      if (url === '/api/assets/col-1') return new Promise((resolve) => { resolveFirst = resolve; });
      if (url === '/api/assets/col-2') {
        return Promise.resolve({
          data: { ...row2, properties: { data_type: 'BIGINT', isPrimaryKey: true } },
        });
      }
      return Promise.resolve({ data: COLUMN_SCHEMA });
    });
    const props = {
      isOpen: true, onOpenChange: vi.fn(), onSuccess: vi.fn(),
      assetTypeId: 'type-column', assetTypeName: 'Column',
      assetTypeIri: 'http://ontos.app/ontology#Column',
    };
    const { rerender } = render(
      <AssetFormDialog {...props} asset={row1 as unknown as AssetRead} />,
    );
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/assets/col-1'));

    rerender(<AssetFormDialog {...props} asset={row2 as unknown as AssetRead} />);
    const primaryKey = await screen.findByRole('checkbox', { name: /primary key/i });
    resolveFirst({ data: column });
    await userEvent.click(primaryKey);
    await userEvent.click(screen.getByRole('button', { name: 'common:actions.saveChanges' }));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    const [url, payload] = mockPut.mock.calls[0];
    expect(url).toBe('/api/assets/col-2');
    // The form opened with col-2's stored true (col-1 has none): the click unticks it
    expect(payload.properties).toEqual({ isPrimaryKey: false });
  });
});
