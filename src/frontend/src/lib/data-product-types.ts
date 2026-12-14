import type { TFunction } from 'i18next';
import type { DataProductType } from '@/types/data-product-type';

/**
 * The label to show for a data product type. Labels are user data and aren't
 * translated, except a built-in type's label while an admin hasn't changed it:
 * that one renders through `data-products:dataProductType.<key>`.
 */
export const dataProductTypeLabel = (
  type: Pick<DataProductType, 'key' | 'label' | 'has_seeded_label'>,
  t: TFunction,
): string =>
  type.has_seeded_label
    ? t(`data-products:dataProductType.${type.key}`, { defaultValue: type.label })
    : type.label;

/**
 * The types to offer in a picker: the active ones, plus `currentKey` when it's
 * inactive so editing a product doesn't drop its type.
 */
export const pickableDataProductTypes = (
  types: DataProductType[],
  currentKey?: string | null,
): DataProductType[] =>
  types.filter((type) => type.is_active || type.key === currentKey);

/** The key of the default type, if an active one is set. */
export const defaultDataProductTypeKey = (types: DataProductType[]): string | undefined =>
  types.find((type) => type.is_default && type.is_active)?.key;

/** The property a product's type key travels in (`customProperties`), as in ODPS. */
export const PRODUCT_TYPE_PROPERTY = 'productType';

/** The type key a data product carries, if any. */
export const productTypeKeyOf = (
  product: { customProperties?: { property: string; value?: unknown }[] | null },
): string | undefined => {
  const value = product.customProperties?.find((p) => p.property === PRODUCT_TYPE_PROPERTY)?.value;
  return typeof value === 'string' && value ? value : undefined;
};

/** Badge colours a data product type can have; unknown or unset falls back to slate. */
export const DATA_PRODUCT_TYPE_COLOR_CLASSES: Record<string, string> = {
  slate: 'bg-slate-100 text-slate-800 dark:bg-slate-800 dark:text-slate-200',
  blue: 'bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-200',
  green: 'bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200',
  emerald: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900 dark:text-emerald-200',
  amber: 'bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200',
  purple: 'bg-purple-100 text-purple-800 dark:bg-purple-900 dark:text-purple-200',
  red: 'bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-200',
};

export const dataProductTypeColorClass = (color?: string | null): string =>
  DATA_PRODUCT_TYPE_COLOR_CLASSES[color || 'slate'] || DATA_PRODUCT_TYPE_COLOR_CLASSES.slate;
