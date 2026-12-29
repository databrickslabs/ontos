/**
 * The rename confirmation shows the usage of its own request: the answer to a confirmation
 * the user cancelled arrives late and must not fill the next one.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { act } from 'react';

type Usage = { owner_assignments: number; past_owner_assignments: number; workflows: { id: string; name: string }[] };
const pending: Array<(value: { data: Usage }) => void> = [];
const get = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get, post: vi.fn(), put: vi.fn(), delete: vi.fn() }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock('@/hooks/use-is-ontos-admin', () => ({ useIsOntosAdmin: () => true }));

import { BusinessRoleFormDialog } from './business-role-form-dialog';

const role = {
  id: 'r1', name: 'Steward', description: '', category: null, status: 'active', is_approver: false,
  is_system: false, created_by: 'x', created_at: '2026-11-01T10:00:00Z', updated_at: '2026-11-01T10:00:00Z',
};

async function askRename(newName: string) {
  const dialog = screen.getAllByRole('dialog')[0];
  const input = within(dialog).getByDisplayValue(/Steward|Curator/);
  await userEvent.clear(input);
  await userEvent.type(input, newName);
  await userEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));
  return screen.findByRole('alertdialog');
}

describe('BusinessRoleFormDialog rename usage', () => {
  beforeEach(() => {
    pending.length = 0;
    get.mockReset();
    get.mockImplementation((url: string) => {
      if (url.endsWith('/usage')) return new Promise((resolve) => pending.push(resolve));
      return Promise.resolve({ data: { count: 0, used_in_workflows: [] } });
    });
  });

  it('drops the answer of a cancelled confirmation', async () => {
    render(<BusinessRoleFormDialog isOpen onOpenChange={() => {}} role={role as never} onSubmitSuccess={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Edit name' }));

    const first = await askRename('Curator');
    await userEvent.click(within(first).getByRole('button', { name: 'Cancel' }));
    const second = await askRename('Keeper');
    expect(pending).toHaveLength(2);

    // The cancelled request answers last-but-one, with other numbers
    await act(async () => {
      pending[0]({ data: { owner_assignments: 7, past_owner_assignments: 7, workflows: [] } });
    });
    expect(within(second).queryByText(/7 active owner assignments/)).not.toBeInTheDocument();

    await act(async () => {
      pending[1]({ data: { owner_assignments: 1, past_owner_assignments: 0, workflows: [] } });
    });
    expect(within(second).getByText('1 active owner assignment')).toBeInTheDocument();
  });
});
