import { useTranslation } from 'react-i18next';
import { ArrowDown } from 'lucide-react';

import { ContentSkeleton } from '@/components/common/content-skeleton';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useEntityOwners, useTeamMembers } from '@/hooks/use-entity-people';
import { ownerToPrincipal, resolveOwnersGlance, type OwnersGlance } from '@/lib/owners-glance';
import type { PrincipalInfo } from '@/lib/principal-display';
import type { OwnerObjectType } from '@/types/business-owner';

import { PrincipalAvatar, PrincipalCard } from './principal-card';

/** How many owners the column lists before "+N more". */
export const OWNERS_COLUMN_LIMIT = 4;

// Stands in for the owners while they load (see ContentSkeleton)
const GLANCE_SAMPLE: OwnersGlance = {
  kind: 'owners',
  people: [
    { name: 'Sample Owner Name', email: 'owner@example.com', role: 'Data Owner' },
    { name: 'Another Owner', email: 'another@example.com', role: 'Steward' },
  ],
};

interface EntityOwnersColumnProps {
  objectType: OwnerObjectType;
  objectId: string;
  /** Imported ODCS/ODPS team, shown (marked imported) when the entity has no owners. */
  importedContacts?: PrincipalInfo[];
  ownerTeamId?: string | null;
  ownerTeamName?: string | null;
  /** DOM id of the Teams & Owners (or ownership) panel; enables "Show in Teams & Owners". */
  panelAnchorId?: string;
  /** Opens the Comments sidebar for this person; leave unset when the viewer can't comment. */
  onSendMessage?: (person: PrincipalInfo) => void;
}

/**
 * Read-only owners glance for the right-hand column of an entity's info card (#1829).
 * Shared by every entity with owners; owner management lives in the panel.
 */
export function EntityOwnersColumn({
  objectType,
  objectId,
  importedContacts,
  ownerTeamId,
  ownerTeamName,
  panelAnchorId,
  onSendMessage,
}: EntityOwnersColumnProps) {
  const { t } = useTranslation('common');
  const { current, loading } = useEntityOwners(objectType, objectId);
  const { members } = useTeamMembers(ownerTeamId);
  // Unknown membership (no team, still loading, or not readable) shows no in-team/external badge.
  const teamMemberIds = ownerTeamId && members ? members.map((m) => m.member_identifier) : null;
  const glance = resolveOwnersGlance(current.map((o) => ownerToPrincipal(o, teamMemberIds)), importedContacts, ownerTeamName);

  const scrollToPanel = () => {
    if (!panelAnchorId) return;
    document.getElementById(panelAnchorId)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };
  const showInPanel = panelAnchorId ? (
    <Button size="sm" variant="link" className="h-auto px-0" onClick={scrollToPanel}>
      <ArrowDown className="mr-1 h-3.5 w-3.5" /> {t('common:people.showInPanel')}
    </Button>
  ) : undefined;

  const renderGlance = (g: OwnersGlance) => {
    const hasMore = (g.kind === 'owners' || g.kind === 'imported') && g.people.length > OWNERS_COLUMN_LIMIT;
    return (
      <div className="space-y-2">
        {g.kind === 'owners' || g.kind === 'imported' ? (
          <ul className="space-y-1.5">
            {g.people.slice(0, OWNERS_COLUMN_LIMIT).map((p, i) => (
              <li key={`${p.email ?? p.name}-${i}`} className="flex items-center gap-2 text-sm">
                <PrincipalAvatar person={p} />
                <div className="min-w-0 flex-1">
                  <PrincipalCard person={p} onSendMessage={onSendMessage} footer={showInPanel}>
                    {p.name || p.email}
                  </PrincipalCard>
                  {p.role && <div className="truncate text-xs text-muted-foreground">{p.role}</div>}
                </div>
              </li>
            ))}
            {hasMore && (
              <li>
                <Button size="sm" variant="link" className="h-auto px-0" onClick={scrollToPanel} disabled={!panelAnchorId}>
                  {t('common:people.moreOwners', { count: g.people.length - OWNERS_COLUMN_LIMIT })}
                </Button>
              </li>
            )}
          </ul>
        ) : g.kind === 'team' ? (
          <p className="text-sm text-muted-foreground">{t('common:people.teamFallback', { name: g.teamName })}</p>
        ) : (
          <p className="text-sm text-muted-foreground">{t('common:people.noOwners')}</p>
        )}
        {g.kind !== 'none' && !hasMore && showInPanel}
      </div>
    );
  };

  return (
    <div className="space-y-2" data-testid="entity-owners-column">
      <div className="flex items-center gap-2 text-sm font-medium">
        {t('common:people.owners')}
        {!loading && glance.kind === 'imported' && <Badge variant="secondary" className="text-xs">{t('common:people.membership.imported')}</Badge>}
      </div>
      <ContentSkeleton data={loading ? null : glance} sample={GLANCE_SAMPLE}>
        {(g) => renderGlance(g)}
      </ContentSkeleton>
    </div>
  );
}
