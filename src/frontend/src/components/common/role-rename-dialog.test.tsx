/**
 * #1872: an Ontos admin's rename of a role is confirmed first, with the old and new name and
 * what the rename touches. Confirm waits until the usage has loaded.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { RoleRenameDialog } from './role-rename-dialog';

function renderDialog(props: Partial<Parameters<typeof RoleRenameDialog>[0]> = {}) {
  const onConfirm = vi.fn();
  render(
    <RoleRenameDialog
      open
      oldName="Data Steward"
      newName="Curator"
      usage={['2 active owner assignments', '1 workflow: Access approval']}
      onOpenChange={vi.fn()}
      onConfirm={onConfirm}
      {...props}
    />,
  );
  return { onConfirm };
}

describe('RoleRenameDialog', () => {
  it('shows the old name, the new name and what uses the role', () => {
    renderDialog();

    expect(screen.getByText('Rename role?')).toBeInTheDocument();
    expect(screen.getByTestId('rename-old-name')).toHaveTextContent('Data Steward');
    expect(screen.getByTestId('rename-new-name')).toHaveTextContent('Curator');
    expect(screen.getByTestId('rename-usage')).toHaveTextContent('2 active owner assignments');
    expect(screen.getByTestId('rename-usage')).toHaveTextContent('1 workflow: Access approval');
  });

  it('says so when nothing in the usage list refers to the role', () => {
    renderDialog({ usage: [] });

    expect(screen.getByTestId('rename-usage')).toHaveTextContent('Nothing in this list refers to the role yet.');
  });

  it('does not allow confirming while the usage is loading', () => {
    renderDialog({ usage: null });

    expect(screen.getByRole('button', { name: 'Rename' })).toBeDisabled();
  });

  it('confirms the rename', async () => {
    const { onConfirm } = renderDialog();

    await userEvent.click(screen.getByRole('button', { name: 'Rename' }));

    expect(onConfirm).toHaveBeenCalledTimes(1);
  });
});
