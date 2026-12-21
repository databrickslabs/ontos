/**
 * New run dialog with the real TreeView: a node is highlighted while it is in
 * the selection, so clicking it again (or removing its badge) clears the
 * highlight along with the selection.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import NewRunDialog from './new-run-dialog';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('@/hooks/use-api', () => ({ useApi: () => api }));

const row = (id: string) => document.querySelector(`[data-node-id="${id}"]`) as HTMLElement;

describe('NewRunDialog selection highlight', () => {
  beforeEach(() => {
    api.get.mockReset().mockImplementation(async (url: string) => {
      if (url === '/api/catalogs') return { data: [{ id: 'main', name: 'main', type: 'catalog' }] };
      // The run settings, where the dialog loads them (Metadata Generation hardening)
      if (url.endsWith('/settings')) {
        return { data: { default_endpoint: 'my-endpoint', endpoints: ['my-endpoint'], allow_data_sampling: false } };
      }
      return { data: [] };
    });
  });

  it('highlights a node only while it is selected', async () => {
    render(<NewRunDialog isOpen onOpenChange={vi.fn()} onStarted={vi.fn()} />);
    await screen.findAllByText('main');

    await userEvent.click(row('main'));
    expect(row('main')).toHaveClass('bg-muted');
    expect(screen.getByRole('button', { name: 'Remove main' })).toBeInTheDocument();

    await userEvent.click(row('main'));
    expect(row('main')).not.toHaveClass('bg-muted');
    expect(screen.queryByRole('button', { name: 'Remove main' })).not.toBeInTheDocument();

    await userEvent.click(row('main'));
    await userEvent.click(screen.getByRole('button', { name: 'Remove main' }));
    expect(row('main')).not.toHaveClass('bg-muted');
  });
});
