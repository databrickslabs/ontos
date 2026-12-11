/**
 * #1732: typing in the tag picker's search must keep the picker open when it is
 * rendered inside a modal Dialog (Edit Metadata). The picker's popover used to be
 * portaled to <body>, outside the Dialog's focus trap, so focus bounced back to the
 * trigger and the popover dismissed on the first keystroke.
 */
import { screen, waitFor, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderWithProviders } from '@/test/utils';
import TagSelector, { type TagSelection } from './tag-selector';
import { Dialog, DialogContent, DialogTitle } from './dialog';
import { useState } from 'react';

const apiGet = vi.hoisted(() => vi.fn());
vi.mock('@/hooks/use-api', () => ({
  // Stable `get`, as the real useApi returns (useCallback)
  useApi: () => ({ get: apiGet }),
}));

vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({ hasPermission: () => true }),
}));

const TAGS = [
  { id: '1', name: 'pii', namespace_name: 'gov', fully_qualified_name: 'gov/pii', status: 'active' },
  { id: '2', name: 'gdpr', namespace_name: 'gov', fully_qualified_name: 'gov/gdpr', status: 'active' },
  { id: '3', name: 'finance', namespace_name: 'biz', fully_qualified_name: 'biz/finance', status: 'active' },
];

function DialogHarness() {
  const [tags, setTags] = useState<TagSelection[]>([]);
  return (
    <Dialog open={true} onOpenChange={() => {}}>
      <DialogContent>
        <DialogTitle>Edit Contract Metadata</DialogTitle>
        <TagSelector value={tags} onChange={setTags} />
      </DialogContent>
    </Dialog>
  );
}

const openPicker = async (user: ReturnType<typeof userEvent.setup>) => {
  // The trigger is the only button-role combobox; the CommandInput is an input (also combobox-ish)
  await user.click(document.querySelector('button[role="combobox"]') as HTMLElement);
  const search = await screen.findByPlaceholderText(/search/i);
  await waitFor(() => expect(screen.getByText('gov/gdpr')).toBeInTheDocument());
  return search;
};

describe('TagSelector inside a Dialog (#1732)', () => {
  beforeEach(() => {
    apiGet.mockReset();
    apiGet.mockResolvedValue({ data: TAGS });
  });

  it('keeps the popover open while typing in the search', async () => {
    const user = userEvent.setup();
    renderWithProviders(<DialogHarness />);

    const search = await openPicker(user);
    await user.type(search, 'gdpr');

    expect(search).toHaveValue('gdpr');
    expect(screen.getByText('gov/gdpr')).toBeInTheDocument();
    expect(screen.queryByText('biz/finance')).not.toBeInTheDocument();
  });

  it('selects a tag found by search', async () => {
    const user = userEvent.setup();
    renderWithProviders(<DialogHarness />);

    const search = await openPicker(user);
    await user.type(search, 'gdpr');
    await act(async () => {
      await user.click(screen.getByText('gov/gdpr'));
    });

    expect(document.querySelector('button[role="combobox"]')).toHaveTextContent('1 tag');
  });
});
