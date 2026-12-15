import { useCallback, useEffect, useRef, useState } from 'react';
import { useApi } from '@/hooks/use-api';
import { useHasFeature } from '@/hooks/use-has-feature';
import { FeatureAccessLevel } from '@/types/settings';
import type { EntitySemanticLink } from '@/types/semantic-link';

/** The feature that guards the semantic-links and semantic-models endpoints. */
export const SEMANTIC_FEATURE_ID = 'semantic-models';

/**
 * The business concepts linked to one entity (GET /api/semantic-links/entity/{type}/{id}).
 * The read needs `semantic-models` Read-only: without it nothing is requested and `links`
 * stays empty, so the page hides the section instead of getting a 403. `canWrite`
 * (`semantic-models` Read/Write) is what adding or removing a link needs.
 */
export function useEntitySemanticLinks(entityType: string, entityId: string | null | undefined) {
  const { get } = useApi();
  const canRead = useHasFeature(SEMANTIC_FEATURE_ID, FeatureAccessLevel.READ_ONLY);
  const canWrite = useHasFeature(SEMANTIC_FEATURE_ID, FeatureAccessLevel.READ_WRITE);
  const [links, setLinks] = useState<EntitySemanticLink[]>([]);
  // Only the newest read may set the links (the entity can change while one is pending)
  const latest = useRef(0);

  const reload = useCallback(async () => {
    const call = ++latest.current;
    if (!entityId || !canRead) {
      setLinks([]);
      return;
    }
    const res = await get<EntitySemanticLink[]>(`/api/semantic-links/entity/${entityType}/${entityId}`);
    if (call === latest.current) setLinks(Array.isArray(res.data) ? res.data : []);
  }, [entityType, entityId, canRead, get]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { links, canRead, canWrite, reload };
}
