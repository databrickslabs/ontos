import * as React from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, History, Import, UserMinus, UserPlus, Users2 } from 'lucide-react';

import { AssignOwnerDialog, defaultOwnerRole } from '@/components/common/assign-owner-dialog';
import { ContentSkeleton } from '@/components/common/content-skeleton';
import { ActionSpinner } from '@/components/ui/action-spinner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Separator } from '@/components/ui/separator';
import { useApi } from '@/hooks/use-api';
import { useEntityOwners, useTeamMembers, type TeamMemberRead } from '@/hooks/use-entity-people';
import { useToast } from '@/hooks/use-toast';
import type { ViewMode } from '@/lib/detail-sections';
import { isEmail, samePrincipal, type PrincipalInfo } from '@/lib/principal-display';
import type { BusinessOwnerRead, OwnerObjectType } from '@/types/business-owner';
import type { BusinessRoleRead } from '@/types/business-role';
import { ownerToPrincipal } from '@/lib/owners-glance';

import { PrincipalAvatar, PrincipalCard, type PrincipalCardAction } from './principal-card';

/** DOM id the owners column scrolls to ("Show in Teams & Owners"). */
export const TEAMS_OWNERS_ANCHOR_ID = 'teams-owners';

export interface ImportedPerson extends PrincipalInfo {
  description?: string | null;
  dateIn?: string | null;
  dateOut?: string | null;
}

interface TeamsOwnersPanelProps {
  objectType: OwnerObjectType;
  objectId: string;
  viewMode: ViewMode;
  /** Can assign/remove owners (the entity's edit rights). */
  canAssign: boolean;
  /** Write access to the entity; shows the team members block in M even without a team. */
  canWrite: boolean;
  /** Entities without an owner team (domain, asset, concept) hide the Team sub-section. */
  showTeam?: boolean;
  ownerTeamId?: string | null;
  ownerTeamName?: string | null;
  /** The original ODCS/ODPS team, read-only provenance. */
  importedContacts?: ImportedPerson[];
  importedSource?: 'ODCS' | 'ODPS';
  importedTeamName?: string | null;
  importedTeamDescription?: string | null;
  onSendMessage?: (person: PrincipalInfo) => void;
}

// Stand in for owners and team members while they load (see ContentSkeleton)
const sampleOwner = (id: string, name: string, role: string): BusinessOwnerRead => ({
  id, object_type: 'data_product', object_id: 'sample', user_email: `${id}@example.com`,
  user_name: name, role_id: role, role_name: role, is_active: true,
  assigned_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
});
const OWNERS_SAMPLE = [sampleOwner('o1', 'Sample Owner Name', 'Data Owner'), sampleOwner('o2', 'Another Owner', 'Steward')];
const MEMBERS_SAMPLE: TeamMemberRead[] = ['Sample Member Name', 'Another Member', 'Third Member'].map((name, i) => ({
  id: `m${i}`, team_id: 'sample', member_type: 'user', member_identifier: `m${i}@example.com`, member_name: name,
}));

function memberToPrincipal(m: TeamMemberRead, owners: BusinessOwnerRead[]): PrincipalInfo {
  const isGroup = m.member_type === 'group';
  return {
    name: m.member_name || null,
    email: m.member_identifier,
    role: m.app_role_override || null,
    isGroup,
    membership: 'in_team',
    since: owners.find((o) => samePrincipal(o.user_email, m.member_identifier))?.assigned_at ?? null,
  };
}

/**
 * Teams & Owners (#1829): the people behind an entity in one panel.
 * Owners are assigned principals with a business role (often not team members), the
 * team is the Ontos team working on the entity, and the imported team is the
 * original ODCS/ODPS provenance, never changed here.
 */
export function TeamsOwnersPanel({
  objectType,
  objectId,
  viewMode,
  canAssign,
  canWrite,
  showTeam = true,
  ownerTeamId,
  ownerTeamName,
  importedContacts,
  importedSource,
  importedTeamName,
  importedTeamDescription,
  onSendMessage,
}: TeamsOwnersPanelProps) {
  const { t } = useTranslation(['common', 'business-owners']);
  const { toast } = useToast();
  const { get: apiGet, post: apiPost } = useApi();
  const { current, previous, loading, refresh } = useEntityOwners(objectType, objectId);
  const { members, loading: membersLoading, failed: membersFailed } = useTeamMembers(ownerTeamId);

  const [assign, setAssign] = React.useState<{ email?: string; name?: string } | null>(null);
  const [removeTarget, setRemoveTarget] = React.useState<BusinessOwnerRead | null>(null);
  const [removeReason, setRemoveReason] = React.useState('');
  const [isRemoving, setIsRemoving] = React.useState(false);
  const [showPrevious, setShowPrevious] = React.useState(false);
  const [importedOpen, setImportedOpen] = React.useState(false);
  const [adopting, setAdopting] = React.useState(false);

  const memberIds = ownerTeamId && members ? members.map((m) => m.member_identifier) : null;
  const isOwner = (id: string | null | undefined) => current.some((o) => samePrincipal(o.user_email, id));
  const imported = (importedContacts ?? []).filter((c) => c.name || c.email);
  const showTeamMembers = viewMode !== 'minimal' && (!!ownerTeamId || canWrite || viewMode === 'large');
  const showImported = viewMode !== 'minimal' && imported.length > 0;

  const makeOwnerAction = (p: PrincipalInfo): PrincipalCardAction[] =>
    canAssign && !p.isGroup && isEmail(p.email) && !isOwner(p.email)
      ? [{ key: 'make-owner', label: t('common:people.makeOwner'), icon: <UserPlus className="h-4 w-4" />, onSelect: () => setAssign({ email: p.email ?? undefined, name: p.name ?? undefined }) }]
      : [];

  const handleRemove = async () => {
    if (!removeTarget) return;
    setIsRemoving(true);
    try {
      const res = await apiPost(`/api/business-owners/${removeTarget.id}/remove`, { removal_reason: removeReason.trim() || null });
      if (res.error) throw new Error(res.error);
      toast({ title: t('business-owners:messages.removed'), description: t('business-owners:messages.removedSuccess') });
      setRemoveTarget(null);
      setRemoveReason('');
      refresh();
    } catch (err) {
      toast({ variant: 'destructive', title: t('business-owners:messages.errorRemoving'), description: err instanceof Error ? err.message : String(err) });
    } finally {
      setIsRemoving(false);
    }
  };

  /** Adopts every imported person with an email who isn't an owner yet, with the default owner role. */
  const adoptAll = async () => {
    const candidates = imported.filter((p) => isEmail(p.email) && !isOwner(p.email));
    if (candidates.length === 0) return;
    setAdopting(true);
    try {
      const rolesRes = await apiGet<BusinessRoleRead[]>('/api/business-roles');
      const role = defaultOwnerRole((rolesRes.data ?? []).filter((r) => r.status === 'active'));
      if (!role) throw new Error(t('common:people.noOwnerRole'));
      let added = 0;
      for (const p of candidates) {
        const res = await apiPost('/api/business-owners', {
          object_type: objectType, object_id: objectId, user_email: p.email, user_name: p.name || null, role_id: role.id,
        });
        if (!res.error) added++;
      }
      toast({ title: t('common:people.adopted', { count: added }) });
      refresh();
    } catch (err) {
      toast({ variant: 'destructive', title: t('common:people.adoptFailed'), description: err instanceof Error ? err.message : String(err) });
    } finally {
      setAdopting(false);
    }
  };

  const ownerRow = (o: BusinessOwnerRead, removable: boolean) => {
    const p = ownerToPrincipal(o, memberIds);
    const actions: PrincipalCardAction[] = removable && canAssign
      ? [{ key: 'remove-owner', label: t('common:people.removeOwner'), icon: <UserMinus className="h-4 w-4" />, destructive: true, onSelect: () => setRemoveTarget(o) }]
      : [];
    return (
      <li key={o.id} className="flex items-center gap-3 text-sm">
        <PrincipalAvatar person={p} />
        <div className="min-w-0 flex-1">
          <PrincipalCard person={p} onSendMessage={removable ? onSendMessage : undefined} actions={actions}>
            {p.name || p.email}
          </PrincipalCard>
          {p.name && <div className="truncate text-xs text-muted-foreground">{p.email}</div>}
        </div>
        {p.role && <Badge variant="outline" className="text-xs">{p.role}</Badge>}
        {p.membership && <Badge variant="secondary" className="text-xs">{t(`common:people.membership.${p.membership}`)}</Badge>}
      </li>
    );
  };

  return (
    <Card id={TEAMS_OWNERS_ANCHOR_ID} className="scroll-mt-20" data-testid="teams-owners-panel">
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center justify-between text-base">
          <span className="flex items-center gap-2"><Users2 className="h-4 w-4" /> {t('common:people.panelTitle')}</span>
          {canAssign && (
            <Button size="sm" variant="outline" onClick={() => setAssign({})}>
              <UserPlus className="mr-2 h-4 w-4" /> {t('business-owners:addNew')}
            </Button>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* Owners */}
        <section aria-labelledby="teams-owners-owners" className="space-y-2">
          <div className="flex items-center justify-between">
            <h3 id="teams-owners-owners" className="text-sm font-medium">{t('common:people.owners')}</h3>
            {previous.length > 0 && (
              <Button size="sm" variant="ghost" className="h-7" onClick={() => setShowPrevious((v) => !v)}>
                <History className="mr-1 h-3.5 w-3.5" /> {t('common:people.previousOwners', { count: previous.length })}
              </Button>
            )}
          </div>
          <ContentSkeleton
            data={loading ? null : current}
            sample={OWNERS_SAMPLE}
            empty={current.length === 0}
            emptyMessage={<p className="text-sm text-muted-foreground">{t('common:people.noOwners')}</p>}
          >
            {(owners) => <ul className="space-y-2">{owners.map((o) => ownerRow(o, true))}</ul>}
          </ContentSkeleton>
          {showPrevious && previous.length > 0 && (
            <ul className="space-y-2 opacity-70">{previous.map((o) => ownerRow(o, false))}</ul>
          )}
        </section>

        {/* Team */}
        {showTeam && (
          <>
            <Separator />
            <section aria-labelledby="teams-owners-team" className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <h3 id="teams-owners-team" className="text-sm font-medium">{t('common:people.team')}</h3>
                {ownerTeamName ? (
                  <Link to="/settings/teams" className="truncate text-sm hover:underline">{ownerTeamName}</Link>
                ) : (
                  <span className="text-sm text-muted-foreground">{t('common:people.noTeam')}</span>
                )}
              </div>
              {showTeamMembers && ownerTeamId && (
                membersFailed ? (
                  <p className="text-sm text-muted-foreground">{t('common:people.membersUnavailable')}</p>
                ) : (
                  <ContentSkeleton
                    data={membersLoading ? null : members}
                    sample={MEMBERS_SAMPLE}
                    empty={!membersLoading && members?.length === 0}
                    emptyMessage={<p className="text-sm text-muted-foreground">{t('common:people.noTeamMembers')}</p>}
                  >
                    {(ms) => (
                      <ul className="space-y-2" data-testid="teams-owners-members">
                        {ms.map((m) => {
                          const p = memberToPrincipal(m, current);
                          return (
                            <li key={m.id} className="flex items-center gap-3 text-sm">
                              <PrincipalAvatar person={p} />
                              <div className="min-w-0 flex-1">
                                <PrincipalCard person={p} onSendMessage={onSendMessage} actions={makeOwnerAction(p)}>
                                  {p.name || p.email}
                                </PrincipalCard>
                              </div>
                              {isOwner(m.member_identifier) && <Badge variant="secondary" className="text-xs">{t('common:people.owner')}</Badge>}
                              {p.isGroup && <Badge variant="outline" className="text-xs">{t('common:people.group')}</Badge>}
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </ContentSkeleton>
                )
              )}
              {showTeamMembers && !ownerTeamId && canWrite && (
                <p className="text-sm text-muted-foreground">{t('common:people.assignTeamHint')}</p>
              )}
            </section>
          </>
        )}

        {/* Imported (ODCS/ODPS) */}
        {showImported && (
          <>
            <Separator />
            <Collapsible open={importedOpen} onOpenChange={setImportedOpen}>
              <div className="flex items-center justify-between gap-2">
                <CollapsibleTrigger asChild>
                  <Button size="sm" variant="ghost" className="-ml-2 h-7">
                    {importedOpen ? <ChevronDown className="mr-1 h-4 w-4" /> : <ChevronRight className="mr-1 h-4 w-4" />}
                    {t('common:people.importedTitle', { source: importedSource ?? 'ODCS', count: imported.length })}
                  </Button>
                </CollapsibleTrigger>
                {canAssign && !loading && imported.some((p) => isEmail(p.email) && !isOwner(p.email)) && (
                  <Button size="sm" variant="outline" className="h-7" onClick={adoptAll} disabled={adopting}>
                    {adopting ? <ActionSpinner className="mr-1 h-3.5 w-3.5" /> : <Import className="mr-1 h-3.5 w-3.5" />}
                    {t('common:people.adoptAll')}
                  </Button>
                )}
              </div>
              <CollapsibleContent className="space-y-2 pt-2">
                <p className="text-xs text-muted-foreground">{t('common:people.importedHint', { source: importedSource ?? 'ODCS' })}</p>
                {(importedTeamName || importedTeamDescription) && (
                  <div className="text-sm">
                    {importedTeamName && <div className="font-medium">{importedTeamName}</div>}
                    {importedTeamDescription && <div className="text-muted-foreground">{importedTeamDescription}</div>}
                  </div>
                )}
                <ul className="space-y-2" data-testid="teams-owners-imported">
                  {imported.map((p, i) => {
                    const person = { ...p, membership: 'imported' as const };
                    return (
                      <li key={`${p.email ?? p.name}-${i}`} className="flex items-center gap-3 text-sm">
                        <PrincipalAvatar person={person} />
                        <div className="min-w-0 flex-1">
                          <PrincipalCard person={person} onSendMessage={onSendMessage} actions={makeOwnerAction(person)}>
                            {p.name || p.email}
                          </PrincipalCard>
                          {(p.dateIn || p.dateOut) && (
                            <div className="text-xs text-muted-foreground">
                              {[p.dateIn, p.dateOut].map((d) => d || '…').join(' – ')}
                            </div>
                          )}
                        </div>
                        {p.role && <Badge variant="outline" className="text-xs">{p.role}</Badge>}
                        {isOwner(p.email) && <Badge variant="secondary" className="text-xs">{t('common:people.owner')}</Badge>}
                      </li>
                    );
                  })}
                </ul>
              </CollapsibleContent>
            </Collapsible>
          </>
        )}
      </CardContent>

      <AssignOwnerDialog
        open={assign !== null}
        onOpenChange={(open) => { if (!open) setAssign(null); }}
        objectType={objectType}
        objectId={objectId}
        onSuccess={() => { setAssign(null); refresh(); }}
        initialEmail={assign?.email}
        initialName={assign?.name}
      />

      <Dialog open={!!removeTarget} onOpenChange={(open) => { if (!open) { setRemoveTarget(null); setRemoveReason(''); } }}>
        <DialogContent className="sm:max-w-[400px]">
          <DialogHeader>
            <DialogTitle>{t('business-owners:removeDialog.title')}</DialogTitle>
            <DialogDescription>{t('business-owners:removeDialog.description')}</DialogDescription>
          </DialogHeader>
          <div className="py-4">
            <Label htmlFor="teams-owners-remove-reason">{t('business-owners:removeDialog.reasonLabel')}</Label>
            <Input
              id="teams-owners-remove-reason"
              className="mt-2"
              placeholder={t('business-owners:removeDialog.reasonPlaceholder')}
              value={removeReason}
              onChange={(e) => setRemoveReason(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => { setRemoveTarget(null); setRemoveReason(''); }} disabled={isRemoving}>
              {t('business-owners:removeDialog.cancel')}
            </Button>
            <Button variant="destructive" onClick={handleRemove} disabled={isRemoving}>
              {isRemoving && <ActionSpinner className="mr-2" />}
              {t('business-owners:removeDialog.remove')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
