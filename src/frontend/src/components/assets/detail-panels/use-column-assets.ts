import { useEffect, useState } from 'react';
import { useApi } from '@/hooks/use-api';
import type { InstanceHierarchyNode } from '@/types/ontology-schema';

/**
 * The Column assets of a table, view or metric view, by column name (their
 * asset ids), from the asset's `hasColumn` children. Empty until loaded, and
 * when the columns were not imported as assets.
 */
export function useColumnAssets(
  ontologyTypeName: string | undefined, assetId: string | undefined,
): Map<string, string> {
  const { get } = useApi();
  const [columns, setColumns] = useState<Map<string, string>>(() => new Map());

  useEffect(() => {
    if (!ontologyTypeName || !assetId) return;
    let cancelled = false;
    (async () => {
      const res = await get<InstanceHierarchyNode>(
        `/api/entity-hierarchy/${encodeURIComponent(ontologyTypeName)}/${assetId}?max_depth=1`,
      );
      if (cancelled || res.error || !res.data) return;
      setColumns(new Map(
        (res.data.children ?? [])
          .filter((c) => c.entity_type === 'Column' || c.relationship_type === 'hasColumn')
          .map((c) => [c.name, c.entity_id]),
      ));
    })();
    return () => { cancelled = true; };
  }, [ontologyTypeName, assetId, get]);

  return columns;
}
