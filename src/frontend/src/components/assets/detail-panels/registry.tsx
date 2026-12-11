import type { ReactNode } from 'react';
import type { AssetRead } from '@/types/asset';
import { businessTermHandler, logicalEntityHandler, policyHandler } from './ontology-handlers';
import { columnHandler, metricViewHandler, tableHandler } from './physical-handlers';

/** What a handler's panels get to render with. */
export interface AssetDetailPanelContext {
  asset: AssetRead;
  /** The asset type's ontology name (e.g. MetricView), as the entity APIs take it */
  ontologyTypeName: string;
  canWrite: boolean;
}

/** One readable, type-specific section of an asset's detail view (GLOSSARY.md: Asset Detail Panel). */
export interface AssetDetailPanel {
  /** Stable id: the section key once panels are configurable (#1828) */
  id: string;
  node: ReactNode;
}

/**
 * The Asset Detail Panels of one asset type: its panels in display order, and the
 * property keys they show, so the generic Properties panel leaves those out.
 */
export interface AssetDetailHandler {
  claims: readonly string[];
  panels: (ctx: AssetDetailPanelContext) => AssetDetailPanel[];
}

/** Property keys no panel lays out as business metadata (they have panels of their own:
 * Storage properties, and the Downstream Use hint under Relationships). */
export const ALWAYS_CLAIMED = ['storage_properties', 'downstream_unresolved'] as const;

// Keyed by the asset type's name (AssetRead.asset_type_name)
const HANDLERS: Record<string, AssetDetailHandler> = {
  'Business Term': businessTermHandler,
  'Logical Entity': logicalEntityHandler,
  Policy: policyHandler,
  Table: tableHandler,
  View: tableHandler,
  'Metric View': metricViewHandler,
  Column: columnHandler,
};

const NO_PANELS: AssetDetailHandler = { claims: [], panels: () => [] };

/** The handler of an asset type; types without one get only the generic panels. */
export function assetDetailHandlerFor(typeName?: string | null): AssetDetailHandler {
  return (typeName && HANDLERS[typeName]) || NO_PANELS;
}

/** The properties the type's panels don't show: what the generic Properties panel lists. */
export function unclaimedProperties(
  properties: Record<string, unknown> | null | undefined,
  handler: AssetDetailHandler,
): Record<string, unknown> {
  const claimed = new Set<string>([...handler.claims, ...ALWAYS_CLAIMED]);
  return Object.fromEntries(
    Object.entries(properties ?? {}).filter(([key]) => !claimed.has(key)),
  );
}
