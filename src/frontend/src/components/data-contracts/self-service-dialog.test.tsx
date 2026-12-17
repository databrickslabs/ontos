import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import SelfServiceDialog from './self-service-dialog';

vi.mock('@/stores/project-store', () => ({
  useProjectContext: () => ({ currentProject: null }),
}));

vi.mock('@/lib/workflow-default-texts', () => ({
  useDefaultWorkflowText: () => (text: string | undefined | null) => text ?? undefined,
}));

vi.mock('@/components/data-contracts/schema-property-editor', () => ({
  default: () => null,
}));

const jsonResponse = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('SelfServiceDialog bootstrap defaults', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('POSTs to the bootstrap route and fills the default catalog', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(200, { defaults: { catalog: 'user_jdoe', schema: 'sandbox' } }),
    );

    render(<SelfServiceDialog isOpen onOpenChange={() => {}} initialType="catalog" />);

    await waitFor(() => {
      expect(screen.getByPlaceholderText('e.g. user_jdoe')).toHaveValue('user_jdoe');
    });
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/self-service/bootstrap',
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('shows an error when the bootstrap request fails instead of swallowing it', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
    fetchMock.mockResolvedValue(jsonResponse(500, { detail: 'Failed to bootstrap self-service' }));

    render(<SelfServiceDialog isOpen onOpenChange={() => {}} initialType="catalog" />);

    expect(
      await screen.findByText('Failed to load default catalog and schema'),
    ).toBeInTheDocument();
    expect(screen.getByPlaceholderText('e.g. user_jdoe')).toHaveValue('');
    expect(consoleError).toHaveBeenCalled();
    consoleError.mockRestore();
  });
});
