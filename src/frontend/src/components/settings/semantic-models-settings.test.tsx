/**
 * Settings → RDF Sources (#882): bundled ontologies sit in a System section with
 * an enable switch; a required one has none.
 */
import { screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderWithProviders } from '@/test/utils';
import SemanticModelsSettings from './semantic-models-settings';
import type { SemanticModel } from '@/types/ontology';

const toast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({
  useToast: () => ({ toast }),
}));

let canWrite = true;
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({
    isLoading: false,
    hasPermission: (_id: string, level: string) => level !== 'Read/Write' || canWrite,
  }),
}));

const mockGet = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: vi.fn(), delete: vi.fn() }),
}));

const MODELS: SemanticModel[] = [
  {
    id: 'u-1', name: 'my-upload.ttl', display_name: 'My Upload', enabled: true,
    created_by: 'someone@example.com', is_system: false, required: false,
  },
  {
    id: 'file-odcs-ontology', name: 'odcs-ontology', display_name: 'ODCS Ontology', enabled: true,
    created_by: 'system@file', is_system: true, required: false,
  },
  {
    id: 'file-ontos-ontology', name: 'ontos-ontology', display_name: 'Ontos Application Ontology', enabled: true,
    created_by: 'system@file', is_system: true, required: true,
  },
];

const systemSection = () => screen.getByRole('region', { name: 'System ontologies' });

describe('SemanticModelsSettings System section', () => {
  beforeEach(() => {
    canWrite = true;
    toast.mockReset();
    mockGet.mockReset();
    mockGet.mockResolvedValue({ data: { semantic_models: MODELS } });
    global.fetch = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify({ model: {} }), { status: 200 })),
    ) as unknown as typeof fetch;
  });

  it('lists bundled ontologies in the System section, not with the uploads', async () => {
    renderWithProviders(<SemanticModelsSettings />);
    const section = await screen.findByRole('region', { name: 'System ontologies' });
    await waitFor(() => expect(within(section).getByText('ODCS Ontology')).toBeInTheDocument());
    expect(within(section).getByText('Ontos Application Ontology')).toBeInTheDocument();
    expect(within(section).queryByText('My Upload')).not.toBeInTheDocument();
    // The upload is in the main table.
    expect(screen.getAllByText('My Upload')).toHaveLength(1);
    expect(screen.getAllByText('ODCS Ontology')).toHaveLength(1);
  });

  it('switches a bundled ontology off; a required one has no switch', async () => {
    renderWithProviders(<SemanticModelsSettings />);
    await screen.findByRole('region', { name: 'System ontologies' });
    const toggle = await within(systemSection()).findByRole('switch', { name: 'Enable ODCS Ontology' });
    expect(within(systemSection()).queryByRole('switch', { name: 'Enable Ontos Application Ontology' })).not.toBeInTheDocument();
    expect(within(systemSection()).getByText('Required')).toBeInTheDocument();

    fireEvent.click(toggle);
    await waitFor(() => expect(global.fetch).toHaveBeenCalled());
    const [url, init] = (global.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(url).toBe('/api/semantic-models/file-odcs-ontology');
    expect(init.method).toBe('PATCH');
    expect(JSON.parse(init.body)).toEqual({ enabled: false });
  });

  it('read-only users see the switch disabled', async () => {
    canWrite = false;
    renderWithProviders(<SemanticModelsSettings />);
    await screen.findByRole('region', { name: 'System ontologies' });
    const toggle = await within(systemSection()).findByRole('switch', { name: 'Enable ODCS Ontology' });
    expect(toggle).toBeDisabled();
  });
});
