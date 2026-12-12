import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test/utils';
import RunConfigDialog from './run-config-dialog';

const mockGet = vi.fn();
const mockPost = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: mockPost }),
}));

// The shipped-taxonomy section is only rendered in advanced mode.
vi.mock('@/components/concepts/mode-switch', () => ({
  useConceptMode: () => ['advanced', vi.fn()],
  ConceptModeSwitch: () => null,
}));

function mockApi(shipped: string[] | { error: string }) {
  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('/api/term-mappings/shipped-contexts')) {
      return Promise.resolve(Array.isArray(shipped) ? { data: shipped } : { error: shipped.error });
    }
    return Promise.resolve({ data: [] });
  });
}

describe('RunConfigDialog shipped taxonomies', () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPost.mockReset();
  });

  it('offers only the shipped taxonomies that are switched on', async () => {
    mockApi(['urn:taxonomy:databricks_ontology']);
    renderWithProviders(<RunConfigDialog isOpen onOpenChange={vi.fn()} onCreated={vi.fn()} />);

    expect(await screen.findByText('urn:taxonomy:databricks_ontology')).toBeInTheDocument();
    expect(screen.queryByText('urn:taxonomy:odcs-ontology')).not.toBeInTheDocument();
  });

  it('hides the section when every shipped taxonomy is switched off', async () => {
    mockApi([]);
    renderWithProviders(<RunConfigDialog isOpen onOpenChange={vi.fn()} onCreated={vi.fn()} />);

    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith('/api/term-mappings/shipped-contexts'),
    );
    expect(screen.queryByText('urn:taxonomy:databricks_ontology')).not.toBeInTheDocument();
    expect(screen.queryByText('urn:taxonomy:odcs-ontology')).not.toBeInTheDocument();
  });

  it('offers all of them when the list cannot be read', async () => {
    mockApi({ error: 'boom' });
    renderWithProviders(<RunConfigDialog isOpen onOpenChange={vi.fn()} onCreated={vi.fn()} />);

    expect(await screen.findByText('urn:taxonomy:odcs-ontology')).toBeInTheDocument();
    expect(screen.getByText('urn:taxonomy:databricks_ontology')).toBeInTheDocument();
  });
});
