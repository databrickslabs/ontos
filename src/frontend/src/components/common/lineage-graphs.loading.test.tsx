import { screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n/config';
import { renderWithProviders } from '@/test/utils';
import { BusinessLineageGraph } from './business-lineage-graph';
import { LineageFlowGraph } from './lineage-flow-graph';

/**
 * #1663 review: the graph skeletons replaced the "Loading lineage…" texts,
 * so while the graph loads they tell screen readers, in the user's language.
 */
describe('lineage graph skeletons', () => {
  const realFetch = window.fetch;

  afterEach(async () => {
    window.fetch = realFetch;
    await i18n.changeLanguage('en');
  });

  const pending = () => {
    window.fetch = vi.fn(() => new Promise<Response>(() => {})) as unknown as typeof window.fetch;
  };

  it('Business lineage announces its loading text', async () => {
    pending();
    await i18n.changeLanguage('de');
    renderWithProviders(<BusinessLineageGraph entityType="data_product" entityId="p-1" />);
    const status = await screen.findByRole('status');
    expect(status).toHaveTextContent(i18n.t('common:businessLineage.loadingRelationships'));
    expect(status.closest('[aria-busy="true"]')).not.toBeNull();
  });

  it('Lineage flow announces its loading text', async () => {
    pending();
    renderWithProviders(<LineageFlowGraph entityType="data_product" entityId="p-1" />);
    const status = await screen.findByRole('status');
    expect(status).toHaveTextContent(i18n.t('common:lineageFlow.loadingLineage'));
  });
});
