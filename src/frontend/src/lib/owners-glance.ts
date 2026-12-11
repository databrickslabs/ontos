import { samePrincipal, type PrincipalInfo } from '@/lib/principal-display';
import type { BusinessOwnerRead } from '@/types/business-owner';

/** Pure helpers behind the owners column and the Teams & Owners panel (#1829). */

export function ownerToPrincipal(owner: BusinessOwnerRead, teamMemberIds: string[] | null): PrincipalInfo {
  return {
    name: owner.user_name || null,
    email: owner.user_email,
    role: owner.role_name || null,
    since: owner.assigned_at,
    membership: teamMemberIds === null
      ? undefined
      : teamMemberIds.some((id) => samePrincipal(id, owner.user_email)) ? 'in_team' : 'external',
  };
}

export type OwnersGlance =
  | { kind: 'owners'; people: PrincipalInfo[] }
  | { kind: 'imported'; people: PrincipalInfo[] }
  | { kind: 'team'; teamName: string }
  | { kind: 'none' };

/** Owners → imported contacts → team name → nothing. */
export function resolveOwnersGlance(
  owners: PrincipalInfo[],
  importedContacts: PrincipalInfo[] | undefined,
  ownerTeamName: string | null | undefined,
): OwnersGlance {
  if (owners.length > 0) return { kind: 'owners', people: owners };
  const imported = (importedContacts ?? []).filter((c) => c.name || c.email);
  if (imported.length > 0) return { kind: 'imported', people: imported.map((c) => ({ ...c, membership: 'imported' as const })) };
  if (ownerTeamName) return { kind: 'team', teamName: ownerTeamName };
  return { kind: 'none' };
}
