import type { DataDomain } from '@/types/data-domain';
import { FeatureAccessLevel } from '@/types/settings';

/** What the domain info header shows, derived from the domain and the readable entities. */
export interface DomainHeaderModel {
  description: string | null;
  parent: { id: string; name: string } | null;
  children: { id: string; name: string }[];
  tags: string[];
  ownerTeamName: string | null;
  teamNames: string[];
  counts: { products: number; contracts: number; assets: number };
}

interface DomainAssignable {
  id?: string | null;
  domain?: string | null;
  primary_domain_id?: string | null;
  domain_ids?: string[] | null;
  status?: string | null;
}

/** Contract summaries use camelCase keys (DataContractSummary). */
interface ContractAssignable {
  primaryDomainId?: string | null;
  domainIds?: string[] | null;
  status?: string | null;
}

function contractInDomain(domainId: string, c: ContractAssignable): boolean {
  return c.primaryDomainId === domainId || !!c.domainIds?.includes(domainId);
}

/**
 * Products assigned to a domain, as primary or additional domain. The caller passes
 * the published list (the Marketplace's read rule), so unpublished products never count.
 */
export function countProductsInDomain(domainId: string, products: DomainAssignable[]): number {
  return products.filter((p) => {
    if (p.primary_domain_id === domainId) return true;
    if (p.domain_ids?.includes(domainId)) return true;
    return false;
  }).length;
}

/** Active contracts assigned to the domain (primary or additional). */
export function countActiveContractsInDomain(domainId: string, contracts: ContractAssignable[]): number {
  return contracts.filter((c) => contractInDomain(domainId, c) && (c.status ?? '').toLowerCase() === 'active').length;
}

export function buildDomainHeaderModel(
  domain: DataDomain,
  input: {
    teamNames?: string[];
    ownerTeamName?: string | null;
    counts?: Partial<DomainHeaderModel['counts']>;
  } = {},
): DomainHeaderModel {
  const parent = domain.parent_info
    ? { id: domain.parent_info.id, name: domain.parent_info.name }
    : null;
  return {
    description: domain.description?.trim() ? domain.description.trim() : null,
    parent,
    children: (domain.children_info ?? []).map((c) => ({ id: c.id, name: c.name })),
    tags: (domain.tags ?? []).map((tag) => (tag.assigned_value
      ? `${tag.tag_name}: ${tag.assigned_value}`
      : tag.tag_name)),
    ownerTeamName: input.ownerTeamName ?? null,
    teamNames: input.teamNames ?? [],
    counts: {
      products: input.counts?.products ?? 0,
      contracts: input.counts?.contracts ?? 0,
      assets: input.counts?.assets ?? 0,
    },
  };
}

/**
 * "Go to details" leads to the Settings page, so it shows only for users who can open
 * that page: the Settings layout and the Data Domains page (the same rule as
 * SettingsPageWrapper).
 */
export function canOpenDomainDetails(
  hasPermission: (feature: string, level: FeatureAccessLevel) => boolean,
): boolean {
  return hasPermission('settings', FeatureAccessLevel.READ_ONLY)
    && hasPermission('data-domains', FeatureAccessLevel.READ_ONLY);
}
