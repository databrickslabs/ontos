import { useMemo } from 'react';
import type { Column, ColumnDef, Row } from '@tanstack/react-table';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { ChevronDown } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { DataProductTypeBadge } from '@/components/data-products/data-product-type-badge';
import { dataProductTypeLabel, productTypeKeyOf } from '@/lib/data-product-types';
import type { DataProduct } from '@/types/data-product';
import type { DataProductType } from '@/types/data-product-type';

/**
 * The list's Type column: the product's type as a badge, sorted by the label
 * the badge shows. Products without a type sort last.
 *
 * The accessor returns the type key, not the label: TanStack caches accessor
 * values per row, so a label there would go stale on a language change. The
 * sort compares the current labels instead.
 */
export const dataProductTypeColumn = (
  productTypes: DataProductType[],
  t: TFunction,
): ColumnDef<DataProduct> => {
  const labelOf = (row: Row<DataProduct>): string => {
    const key = row.getValue<string | undefined>('productType') ?? '';
    const type = productTypes.find((candidate) => candidate.key === key);
    return type ? dataProductTypeLabel(type, t) : key;
  };

  return {
    id: 'productType',
    accessorFn: (row) => productTypeKeyOf(row),
    sortUndefined: 'last',
    sortingFn: (a, b) => labelOf(a).localeCompare(labelOf(b)),
    header: ({ column }: { column: Column<DataProduct, unknown> }) => (
      <Button variant="ghost" onClick={() => column.toggleSorting(column.getIsSorted() === 'asc')}>
        {t('data-products:table.type')} <ChevronDown className="ml-2 h-4 w-4" />
      </Button>
    ),
    cell: ({ row }) => {
      const typeKey = productTypeKeyOf(row.original);
      return typeKey ? (
        <DataProductTypeBadge typeKey={typeKey} types={productTypes} />
      ) : (
        t('common:states.notAvailable')
      );
    },
  };
};

/**
 * The products to hand the table, as a new array whenever the language or the
 * types change. TanStack sorts again only when its data or sort state changes,
 * so without this the Type order would keep the previous labels' order.
 */
export const useDataProductTypeTableData = (
  products: DataProduct[],
  productTypes: DataProductType[],
): DataProduct[] => {
  const { i18n } = useTranslation();
  const language = i18n.language;
  return useMemo(
    () => [...products],
    // eslint-disable-next-line react-hooks/exhaustive-deps -- language and types only force a new array
    [products, productTypes, language],
  );
};
