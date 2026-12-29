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
 *
 * The hook reads the links when the entity opens and when the read is granted. `reload`
 * reads them again (after a change); it always uses the current entity and permission, so
 * a caller may hold an older `reload` without clearing a newer read.
 */
export function useEntitySemanticLinks(entityType: string, entityId: string | null | undefined) {
  const { get } = useApi();
  const canRead = useHasFeature(SEMANTIC_FEATURE_ID, FeatureAccessLevel.READ_ONLY);
  const canWrite = useHasFeature(SEMANTIC_FEATURE_ID, FeatureAccessLevel.READ_WRITE);
  const [links, setLinks] = useState<EntitySemanticLink[]>([]);
  const current = useRef({ entityType, entityId, canRead });
  current.current = { entityType, entityId, canRead };
  // Only the newest read may set the links (the entity can change while one is pending)
  const latest = useRef(0);
  // The entity whose links are shown, so another entity's links are not shown meanwhile
  const shownFor = useRef<string | null>(null);

  const reload = useCallback(async () => {
    const { entityType: type, entityId: id, canRead: mayRead } = current.current;
    const call = ++latest.current;
    const key = id && mayRead ? `${type}/${id}` : null;
    if (shownFor.current !== key) {
      shownFor.current = key;
      setLinks([]);
    }
    if (!key) return;
    const url = type === 'data_contract_property'
      ? `/api/semantic-links/entity?entity_type=${type}&entity_id=${encodeURIComponent(id!)}`
      : `/api/semantic-links/entity/${key}`;
    const res = await get<EntitySemanticLink[]>(url);
    if (call === latest.current) setLinks(Array.isArray(res.data) ? res.data : []);
  }, [get]);

  useEffect(() => {
    void reload();
  }, [reload, entityType, entityId, canRead]);

  return { links, canRead, canWrite, reload };
}
