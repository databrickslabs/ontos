import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import i18n from '@/i18n/config';

/**
 * Schema Importer and Ontology Generator: while /api/connections is pending,
 * the connection select's skeleton tells screen readers it is loading, in the
 * user's language (it replaced a "Loading…" text), and stops once it resolved.
 */

let resolveConnections: (value: { data: unknown[] }) => void = () => {};
const get = vi.fn((url: string) => {
  if (url === '/api/connections') {
    return new Promise((resolve) => {
      resolveConnections = resolve;
    });
  }
  return Promise.resolve({ data: [] });
});
const stableApi = { get, post: vi.fn(), put: vi.fn(), delete: vi.fn() };
vi.mock('@/hooks/use-api', () => ({ useApi: () => stableApi }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock('@/stores/breadcrumb-store', () => ({
  default: (selector: (s: unknown) => unknown) =>
    selector({ setStaticSegments: vi.fn(), setDynamicTitle: vi.fn() }),
}));
vi.mock('@/stores/ui-customization-store', () => ({
  useUICustomizationStore: (selector: (s: unknown) => unknown) =>
    selector({ getAppName: () => 'Ontos' }),
}));
vi.mock('@/components/schema-importer/schema-browser', () => ({ default: () => null }));
vi.mock('@/components/schema-importer/import-preview-dialog', () => ({ default: () => null }));

import SchemaImporterView from './schema-importer';
import OntologyGeneratorView from './ontology-generator';

const VIEWS = [
  ['Schema Importer', SchemaImporterView],
  ['Ontology Generator', OntologyGeneratorView],
] as const;

describe.each(VIEWS)('%s connection loading state', (_name, View) => {
  beforeEach(() => {
    get.mockClear();
  });

  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('announces the pending connections and stops once they resolve', async () => {
    render(
      <MemoryRouter>
        <View />
      </MemoryRouter>,
    );
    await waitFor(() => expect(get).toHaveBeenCalledWith('/api/connections'));

    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('Loading...');
    expect(status.closest('[aria-busy="true"]')).not.toBeNull();

    await act(async () => {
      resolveConnections({ data: [] });
    });

    await waitFor(() => expect(screen.queryByText('Loading...')).not.toBeInTheDocument());
    expect(document.querySelector('[aria-busy="true"]')).toBeNull();
  });

  it('announces it in the user language', async () => {
    await i18n.changeLanguage('de');
    render(
      <MemoryRouter>
        <View />
      </MemoryRouter>,
    );
    await waitFor(() => expect(get).toHaveBeenCalledWith('/api/connections'));

    expect(screen.getByRole('status')).toHaveTextContent(i18n.t('common:states.loading'));
    expect(i18n.t('common:states.loading')).not.toBe('Loading...');
    await act(async () => {
      resolveConnections({ data: [] });
    });
  });
});
