/**
 * An archived asset type (Legacy Business Term, #970) has no ontology IRI, so the
 * dialog used to render no property inputs and an edit silently dropped the
 * definition, synonyms and examples from the form. Edit now reads the schema the
 * type row kept; creating an asset of that type still has no fields to fill.
 *
 * The Radix Select hangs in jsdom and the domain selector fetches, so both are stubbed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockPut = vi.fn();

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: mockPost, put: mockPut, delete: vi.fn(), loading: false }),
}));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key, i18n: { language: 'en', changeLanguage: vi.fn() },
  }),
}));

vi.mock('@/components/ui/domain-multi-selector', () => ({ default: () => null }));

vi.mock('@/components/ui/select', () => ({
  Select: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectTrigger: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectValue: () => null,
  SelectContent: () => null,
  SelectItem: () => null,
}));

import { AssetFormDialog } from './asset-form-dialog';
import type { AssetRead } from '@/types/asset';

const LEGACY_TYPE_ID = 'type-legacy-term';

// What the ontology sync wrote on the BusinessTerm type before it was archived
const LEGACY_TYPE = {
  id: LEGACY_TYPE_ID,
  name: 'Legacy Business Term',
  status: 'retired',
  is_system: true,
  asset_count: 1,
  required_fields: {
    termDefinition: { type: 'string', title: 'definition', field_type: 'textarea', field_order: 10, field_group: 'basic' },
  },
  optional_fields: {
    synonyms: { type: 'string', title: 'synonyms', field_type: 'text', field_order: 11, field_group: 'basic' },
    examples: { type: 'string', title: 'examples', field_type: 'textarea', field_order: 12, field_group: 'basic' },
  },
};

const archivedTerm = {
  id: 'term-1',
  name: 'Net Revenue',
  description: 'Revenue after returns',
  status: 'active',
  platform: '',
  location: '',
  asset_type_id: LEGACY_TYPE_ID,
  asset_type_name: 'Legacy Business Term',
  properties: {
    termDefinition: 'Revenue after returns and discounts',
    synonyms: 'Net sales',
    examples: 'Q3 net revenue by region',
  },
  domains: [],
} as unknown as AssetRead;

/**
 * The properties an update leaves stored: the PUT may send all of them (they replace
 * the stored ones), only the edited ones with `properties_mode: 'merge'` (#1987,
 * merged into the stored ones), or none (the stored ones are kept).
 */
function savedProperties(payload: Record<string, any>, stored: Record<string, any>) {
  if (payload.properties === undefined) return stored;
  return payload.properties_mode === 'merge'
    ? { ...stored, ...payload.properties }
    : payload.properties;
}

describe('AssetFormDialog for an archived asset type', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGet.mockImplementation(async (url: string) => (
      url === `/api/asset-types/${LEGACY_TYPE_ID}` ? { data: LEGACY_TYPE } : { data: null }
    ));
    mockPut.mockResolvedValue({ data: archivedTerm });
  });

  it('edits the archived term with the definition, synonyms and examples, and saves them', async () => {
    render(
      <AssetFormDialog
        isOpen
        onOpenChange={vi.fn()}
        onSuccess={vi.fn()}
        assetTypeId={LEGACY_TYPE_ID}
        assetTypeName="Legacy Business Term"
        assetTypeIri={null}
        asset={archivedTerm}
      />,
    );

    const definition = await screen.findByLabelText(/definition/i);
    await waitFor(() => expect(definition).toHaveValue('Revenue after returns and discounts'));
    expect(screen.getByLabelText(/synonyms/i)).toHaveValue('Net sales');
    expect(screen.getByLabelText(/examples/i)).toHaveValue('Q3 net revenue by region');
    expect(mockGet).toHaveBeenCalledWith(`/api/asset-types/${LEGACY_TYPE_ID}`);

    await userEvent.clear(definition);
    await userEvent.type(definition, 'Revenue after returns, discounts and allowances');
    await userEvent.clear(screen.getByLabelText(/synonyms/i));
    await userEvent.type(screen.getByLabelText(/synonyms/i), 'Net sales, net revenue');
    await userEvent.click(screen.getByRole('button', { name: 'common:actions.saveChanges' }));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    const [url, payload] = mockPut.mock.calls[0];
    expect(url).toBe('/api/assets/term-1');
    expect(savedProperties(payload, archivedTerm.properties as Record<string, any>)).toEqual({
      termDefinition: 'Revenue after returns, discounts and allowances',
      synonyms: 'Net sales, net revenue',
      examples: 'Q3 net revenue by region',
    });
  });

  it('saves an edit of a term that stores other keys than the kept schema', async () => {
    // The retail demo terms store `definition`, not `termDefinition`: nothing is required
    const otherKeys = { ...archivedTerm, properties: { definition: 'Revenue after returns' } } as AssetRead;
    mockPut.mockResolvedValue({ data: otherKeys });
    render(
      <AssetFormDialog
        isOpen
        onOpenChange={vi.fn()}
        onSuccess={vi.fn()}
        assetTypeId={LEGACY_TYPE_ID}
        assetTypeName="Legacy Business Term"
        assetTypeIri={null}
        asset={otherKeys}
      />,
    );

    await screen.findByLabelText(/synonyms/i);
    await userEvent.click(screen.getByRole('button', { name: 'common:actions.saveChanges' }));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    expect(savedProperties(mockPut.mock.calls[0][1], otherKeys.properties as Record<string, any>))
      .toMatchObject({ definition: 'Revenue after returns' });
  });

  it('does not apply a kept schema to an active type without an ontology IRI', async () => {
    mockGet.mockImplementation(async (url: string) => (
      url === `/api/asset-types/${LEGACY_TYPE_ID}`
        ? { data: { ...LEGACY_TYPE, status: 'active' } }
        : { data: null }
    ));
    render(
      <AssetFormDialog
        isOpen
        onOpenChange={vi.fn()}
        onSuccess={vi.fn()}
        assetTypeId={LEGACY_TYPE_ID}
        assetTypeName="Legacy Business Term"
        assetTypeIri={null}
        asset={archivedTerm}
      />,
    );

    await screen.findByRole('button', { name: 'common:actions.saveChanges' });
    expect(screen.queryByLabelText(/definition/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/synonyms/i)).not.toBeInTheDocument();
  });

  it('shows no property fields and reads no type schema when creating an archived-type asset', async () => {
    render(
      <AssetFormDialog
        isOpen
        onOpenChange={vi.fn()}
        onSuccess={vi.fn()}
        assetTypeId={LEGACY_TYPE_ID}
        assetTypeName="Legacy Business Term"
        assetTypeIri={null}
      />,
    );

    await screen.findByRole('button', { name: 'common:assetForm.createTitle' });
    expect(screen.queryByLabelText(/definition/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/synonyms/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/examples/i)).not.toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith(`/api/asset-types/${LEGACY_TYPE_ID}`);
  });
});
