/**
 * A compliance result's object links to its entity's page where one exists, and its
 * type is a translated label with an icon (#1582). Unknown types fall back to "Other".
 */
import { describe, it, expect, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import i18n from '@/i18n/config';
import { ComplianceObjectName, ComplianceObjectType } from './result-object';
import { complianceObjectRoute, complianceObjectLabelKey } from '@/lib/compliance-result-entities';

function renderIn(node: React.ReactNode) {
  return render(<MemoryRouter>{node}</MemoryRouter>);
}

describe('complianceObjectRoute', () => {
  it('links Ontos entities to their pages', () => {
    expect(complianceObjectRoute('data_product', 'p1')).toBe('/data-products/p1');
    expect(complianceObjectRoute('data_contract', 'c1')).toBe('/data-contracts/c1');
    expect(complianceObjectRoute('review', 'r1')).toBe('/data-asset-reviews/r1');
    expect(complianceObjectRoute('domain', 'd 1')).toBe('/settings/data-domains/d%201');
  });

  it('has no page for catalog objects or unknown types', () => {
    for (const type of ['catalog', 'schema', 'table', 'view', 'function', 'volume', 'mystery']) {
      expect(complianceObjectRoute(type, 'main.sales')).toBeNull();
    }
    expect(complianceObjectRoute('data_product', '')).toBeNull();
  });

  it('keys labels by type and falls back for unknown types', () => {
    expect(complianceObjectLabelKey('data_contract')).toBe('compliance:objectTypes.data_contract');
    expect(complianceObjectLabelKey('mystery')).toBe('compliance:objectTypes.unknown');
  });
});

describe('ComplianceObjectName', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('renders a link to the product page', () => {
    renderIn(<ComplianceObjectName objectType="data_product" objectId="p1" objectName="Orders" />);

    expect(screen.getByRole('link', { name: 'Orders' })).toHaveAttribute('href', '/data-products/p1');
  });

  it('renders plain text for a catalog object, named by its id when unnamed', () => {
    renderIn(<ComplianceObjectName objectType="volume" objectId="main.raw.landing" />);

    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getByText('main.raw.landing')).toBeInTheDocument();
  });
});

describe('ComplianceObjectType', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('shows the translated label for the current language', async () => {
    await i18n.changeLanguage('pt');
    renderIn(<ComplianceObjectType objectType="data_contract" />);

    expect(screen.getByText('Contrato de dados')).toBeInTheDocument();
  });

  it('shows the generic label, with the raw type as a tooltip, for an unknown type', () => {
    renderIn(<ComplianceObjectType objectType="mystery_kind" />);

    expect(screen.getByText('Other').parentElement).toHaveAttribute('title', 'mystery_kind');
  });
});
