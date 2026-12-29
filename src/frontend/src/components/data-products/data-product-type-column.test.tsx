import { useMemo } from 'react';
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { useTranslation } from 'react-i18next';
import i18n from '@/i18n/config';
import { DataTable } from '@/components/ui/data-table';
import type { DataProduct } from '@/types/data-product';
import type { DataProductType } from '@/types/data-product-type';
import { dataProductTypeColumn, useDataProductTypeTableData } from './data-product-type-column';

const seeded = (key: string, label: string): DataProductType => ({
  id: key,
  key,
  label,
  sort_order: 1,
  is_active: true,
  is_default: false,
  is_imported: false,
  is_seeded: true,
  has_seeded_label: true,
  usage_count: 0,
});

const TYPES = [seeded('source', 'Source'), seeded('sink', 'Sink')];

const product = (id: string, typeKey?: string) =>
  ({
    id,
    name: id,
    customProperties: typeKey ? [{ property: 'productType', value: typeKey }] : [],
  }) as unknown as DataProduct;

// Sink sorts before Source in English, but Quelle before Senke in German.
const PRODUCTS = [product('a', 'source'), product('b', 'sink'), product('c')];

/** The list view's wiring of the Type column, without the rest of the page. */
function TypeTable({ types }: { types: DataProductType[] }) {
  const { t } = useTranslation(['data-products', 'common']);
  const columns = useMemo(() => [dataProductTypeColumn(types, t)], [types, t]);
  const data = useDataProductTypeTableData(PRODUCTS, types);
  return <DataTable columns={columns} data={data} />;
}

const shownTypes = () =>
  screen
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell').slice(-1)[0].textContent);

describe('dataProductTypeColumn', () => {
  afterEach(async () => {
    await act(() => i18n.changeLanguage('en'));
  });

  it('sorts by the current labels after a language change', async () => {
    const user = userEvent.setup();
    render(<TypeTable types={TYPES} />);

    await user.click(screen.getByRole('button', { name: /^Type/ }));
    expect(shownTypes()).toEqual(['Sink', 'Source', 'N/A']);

    await act(() => i18n.changeLanguage('de'));
    expect(shownTypes()).toEqual(['Quelle', 'Senke', 'N/V']);

    // Toggling the sort keeps using the German labels.
    await user.click(screen.getByRole('button', { name: /^Typ/ }));
    expect(shownTypes()).toEqual(['Senke', 'Quelle', 'N/V']);
  });

  it('sorts by the type labels once the types arrive', async () => {
    const user = userEvent.setup();
    const custom = (key: string, label: string) => ({ ...seeded(key, label), has_seeded_label: false });
    // Keys and labels sort in opposite orders.
    const types = [custom('sink', 'Zulu'), custom('source', 'Alpha')];

    const { rerender } = render(<TypeTable types={[]} />);
    await user.click(screen.getByRole('button', { name: /^Type/ }));
    // Before the types load, the badges show the keys and sort by them.
    expect(shownTypes()).toEqual(['sink', 'source', 'N/A']);

    rerender(<TypeTable types={types} />);
    expect(shownTypes()).toEqual(['Alpha', 'Zulu', 'N/A']);
  });
});
