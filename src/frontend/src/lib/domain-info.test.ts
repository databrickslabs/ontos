import { describe, expect, it } from 'vitest';
import {
  buildDomainHeaderModel,
  canOpenDomainDetails,
  countActiveContractsInDomain,
  countProductsInDomain,
} from './domain-info';
import { FeatureAccessLevel } from '@/types/settings';
import type { DataDomain } from '@/types/data-domain';

const domain = {
  id: 'd-analytics',
  name: 'Retail Analytics',
  description: '  Sales and forecasting data  ',
  parent_info: { id: 'd-retail', name: 'Retail' },
  children_info: [{ id: 'd-forecast', name: 'Forecasting' }],
  tags: [
    { tag_id: 't1', tag_name: 'tier', assigned_value: 'gold', namespace_id: 'n', namespace_name: 'ns', status: 'active', fully_qualified_name: 'ns.tier' },
    { tag_id: 't2', tag_name: 'pii', namespace_id: 'n', namespace_name: 'ns', status: 'active', fully_qualified_name: 'ns.pii' },
  ],
} as unknown as DataDomain;

describe('buildDomainHeaderModel', () => {
  it('maps description, hierarchy and tags', () => {
    const model = buildDomainHeaderModel(domain);
    expect(model.description).toBe('Sales and forecasting data');
    expect(model.parent).toEqual({ id: 'd-retail', name: 'Retail' });
    expect(model.children).toEqual([{ id: 'd-forecast', name: 'Forecasting' }]);
    expect(model.tags).toEqual(['tier: gold', 'pii']);
  });

  it('carries teams, owner team and counts, defaulting counts to zero', () => {
    const model = buildDomainHeaderModel(domain, {
      teamNames: ['Analytics'],
      ownerTeamName: 'Analytics',
      counts: { products: 3, assets: 12 },
    });
    expect(model.teamNames).toEqual(['Analytics']);
    expect(model.ownerTeamName).toBe('Analytics');
    expect(model.counts).toEqual({ products: 3, contracts: 0, assets: 12 });
  });

  it('shows no description and no hierarchy for a root domain without text', () => {
    const model = buildDomainHeaderModel({ id: 'r', name: 'Core', description: '   ' } as DataDomain);
    expect(model.description).toBeNull();
    expect(model.parent).toBeNull();
    expect(model.children).toEqual([]);
    expect(model.tags).toEqual([]);
  });
});

describe('entity counts', () => {
  const products = [
    { id: 'p1', primary_domain_id: 'd-analytics', domain_ids: ['d-analytics'] },
    { id: 'p2', primary_domain_id: 'd-retail', domain_ids: ['d-retail', 'd-analytics'] },
    { id: 'p3', primary_domain_id: 'd-finance', domain_ids: ['d-finance'] },
  ];

  it('counts products whose primary or additional domain is the domain', () => {
    expect(countProductsInDomain('d-analytics', products)).toBe(2);
    expect(countProductsInDomain('d-finance', products)).toBe(1);
    expect(countProductsInDomain('d-empty', products)).toBe(0);
  });

  it('counts only active contracts in the domain', () => {
    // Contract summaries are camelCase (DataContractSummary)
    const contracts = [
      { id: 'c1', status: 'active', primaryDomainId: 'd-analytics' },
      { id: 'c2', status: 'draft', primaryDomainId: 'd-analytics' },
      { id: 'c3', status: 'ACTIVE', domainIds: ['d-analytics'] },
      { id: 'c4', status: 'active', primaryDomainId: 'd-finance' },
    ];
    expect(countActiveContractsInDomain('d-analytics', contracts)).toBe(2);
  });
});

describe('canOpenDomainDetails', () => {
  const allow = (...granted: string[]) => (feature: string, level: FeatureAccessLevel) =>
    granted.includes(feature) && level === FeatureAccessLevel.READ_ONLY;

  it('needs both the Settings layout and the Data Domains page', () => {
    expect(canOpenDomainDetails(allow('settings', 'data-domains'))).toBe(true);
    expect(canOpenDomainDetails(allow('data-domains'))).toBe(false);
    expect(canOpenDomainDetails(allow('settings'))).toBe(false);
    expect(canOpenDomainDetails(allow())).toBe(false);
  });
});
