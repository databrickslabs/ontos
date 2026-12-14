import { useTranslation } from 'react-i18next';
import {
  ArrowDownToLine,
  ArrowUpFromLine,
  Database,
  Layers,
  Users,
  type LucideIcon,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { cn } from '@/lib/utils';
import { dataProductTypeColorClass, dataProductTypeLabel } from '@/lib/data-product-types';
import type { DataProductType } from '@/types/data-product-type';

/** Icons a data product type can name; the seeded types use these. Others show no icon. */
const TYPE_ICONS: Record<string, LucideIcon> = {
  database: Database,
  layers: Layers,
  users: Users,
  'arrow-down-to-line': ArrowDownToLine,
  'arrow-up-from-line': ArrowUpFromLine,
};

interface DataProductTypeBadgeProps {
  /** The product's type key (`productType`), if it has one. */
  typeKey?: string | null;
  /** The configured types, as from `useDataProductTypes`. */
  types: DataProductType[];
  className?: string;
}

/**
 * A data product's Type as a badge in the type's colour, with its icon. A key
 * that isn't among `types` (not loaded, or the types couldn't be fetched) shows
 * as the plain key. Renders nothing without a key.
 */
export function DataProductTypeBadge({ typeKey, types, className }: DataProductTypeBadgeProps) {
  const { t } = useTranslation('data-products');
  if (!typeKey) return null;

  const type = types.find((candidate) => candidate.key === typeKey);
  if (!type) {
    return (
      <Badge variant="outline" className={className}>
        {typeKey}
      </Badge>
    );
  }

  const Icon = type.icon ? TYPE_ICONS[type.icon] : undefined;
  return (
    <Badge
      variant="outline"
      className={cn(dataProductTypeColorClass(type.color), className)}
      title={type.description || undefined}
    >
      {Icon && <Icon className="h-3 w-3 mr-1" aria-hidden="true" />}
      {dataProductTypeLabel(type, t)}
    </Badge>
  );
}
