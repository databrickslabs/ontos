/**
 * What a compliance result's object is: its type label and icon, and the page of
 * the entity (#1582). The types are the backend's object_type values
 * (common/compliance_entities.py). Catalog objects (UC) have no detail page here,
 * so they show as plain text.
 */
import {
  Box, ClipboardCheck, Database, Eye, FileText, FolderTree, HardDrive, HelpCircle, Layers,
  Library, Table2, type LucideIcon,
} from 'lucide-react';
import { getEntityRoute, TYPE_ROUTE_MAP } from '@/components/lineage/constants';

export const COMPLIANCE_OBJECT_TYPES = [
  'data_product', 'data_contract', 'domain', 'review', 'catalog', 'schema', 'table', 'view', 'function', 'volume',
] as const;

export const COMPLIANCE_OBJECT_ICONS: Record<string, LucideIcon> = {
  data_product: Database,
  data_contract: FileText,
  domain: Layers,
  review: ClipboardCheck,
  catalog: Library,
  schema: FolderTree,
  table: Table2,
  view: Eye,
  function: Box,
  volume: HardDrive,
};

/** Route of the entity's page, or null when it has none here. */
export function complianceObjectRoute(objectType: string, objectId: string): string | null {
  if (!objectId) return null;
  if (objectType === 'domain') return `/settings/data-domains/${encodeURIComponent(objectId)}`;
  if (objectType in TYPE_ROUTE_MAP) return getEntityRoute(objectType, encodeURIComponent(objectId));
  return null;
}

export function complianceObjectIcon(objectType: string): LucideIcon {
  return COMPLIANCE_OBJECT_ICONS[objectType] ?? HelpCircle;
}

/** The translation key of the type's label; unknown types get the generic label. */
export function complianceObjectLabelKey(objectType: string): string {
  return (COMPLIANCE_OBJECT_TYPES as readonly string[]).includes(objectType)
    ? `compliance:objectTypes.${objectType}`
    : 'compliance:objectTypes.unknown';
}
