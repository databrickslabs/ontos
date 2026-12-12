import * as React from 'react';

import type { BusinessOwnerRead, OwnerObjectType } from '@/types/business-owner';

/** Fired after owners of an entity change, so every owners view of it reloads (#1829). */
export const OWNERS_CHANGED_EVENT = 'ontos:owners-changed';

export interface OwnersChangedDetail {
  objectType: string;
  objectId: string;
}

export function notifyOwnersChanged(objectType: string, objectId: string) {
  window.dispatchEvent(new CustomEvent<OwnersChangedDetail>(OWNERS_CHANGED_EVENT, { detail: { objectType, objectId } }));
}

/** Current and previous business owners of an entity. */
export function useEntityOwners(objectType: OwnerObjectType, objectId: string | null | undefined) {
  const [state, setState] = React.useState<{ key: string; owners: BusinessOwnerRead[] } | null>(null);
  const [version, setVersion] = React.useState(0);
  const key = `${objectType}:${objectId ?? ''}`;

  React.useEffect(() => {
    const onChanged = (e: Event) => {
      const { detail } = e as CustomEvent<OwnersChangedDetail>;
      if (detail?.objectType === objectType && detail?.objectId === objectId) setVersion((v) => v + 1);
    };
    window.addEventListener(OWNERS_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(OWNERS_CHANGED_EVENT, onChanged);
  }, [objectType, objectId]);

  React.useEffect(() => {
    if (!objectId) return;
    let cancelled = false;
    const k = `${objectType}:${objectId}`;
    fetch(`/api/business-owners/by-object/${objectType}?object_id=${encodeURIComponent(objectId)}&active_only=false`)
      .then((r) => (r.ok ? r.json() : []))
      .then((data) => { if (!cancelled) setState({ key: k, owners: Array.isArray(data) ? data : [] }); })
      .catch(() => { if (!cancelled) setState({ key: k, owners: [] }); });
    return () => { cancelled = true; };
  }, [objectType, objectId, version]);

  const owners = React.useMemo(() => (state?.key === key ? state.owners : []), [state, key]);
  const loading = !!objectId && state?.key !== key;
  const current = React.useMemo(() => owners.filter((o) => o.is_active), [owners]);
  const previous = React.useMemo(() => owners.filter((o) => !o.is_active), [owners]);
  const refresh = React.useCallback(() => {
    if (objectId) notifyOwnersChanged(objectType, objectId);
  }, [objectType, objectId]);

  return { current, previous, loading, refresh };
}

export interface TeamMemberRead {
  id: string;
  team_id: string;
  member_type: 'user' | 'group';
  member_identifier: string;
  member_name?: string | null;
  app_role_override?: string | null;
}

/**
 * Members of the Ontos team assigned to an entity. `members` is `null` while loading
 * and when the request fails (e.g. no teams permission), so callers don't mistake an
 * unknown team for an empty one; it's `[]` when no team is assigned.
 */
export function useTeamMembers(teamId: string | null | undefined) {
  const [state, setState] = React.useState<{ teamId: string; members: TeamMemberRead[] | null } | null>(null);

  React.useEffect(() => {
    if (!teamId) return;
    let cancelled = false;
    fetch(`/api/teams/${encodeURIComponent(teamId)}/members`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => { if (!cancelled) setState({ teamId, members: Array.isArray(data) ? data : null }); })
      .catch(() => { if (!cancelled) setState({ teamId, members: null }); });
    return () => { cancelled = true; };
  }, [teamId]);

  if (!teamId) return { members: [] as TeamMemberRead[], loading: false, failed: false };
  const loaded = state?.teamId === teamId;
  return { members: loaded ? state.members : null, loading: !loaded, failed: loaded && state.members === null };
}
