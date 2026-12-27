/**
 * #1732 (domain selector): typing in the domain picker's search must keep the typed
 * text when the picker is rendered inside a modal Dialog. The popover used to be
 * portaled to <body>, outside the Dialog's focus trap, so focus bounced back to the
 * trigger and the typed text was lost.
 */
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi } from 'vitest';
import { renderWithProviders } from '@/test/utils';
import DomainMultiSelector from './domain-multi-selector';
import { Dialog, DialogContent, DialogTitle } from './dialog';
import { useState } from 'react';

const DOMAINS = [
  { id: 'd1', name: 'Retail Operations', description: '' },
  { id: 'd2', name: 'Finance', description: '' },
];

vi.mock('@/hooks/use-domains', () => ({
  useDomains: () => ({
    domains: DOMAINS,
    loading: false,
    getDomainName: (id: string) => DOMAINS.find((d) => d.id === id)?.name,
  }),
}));

function DialogHarness() {
  const [value, setValue] = useState<string[]>([]);
  return (
    <Dialog open={true} onOpenChange={() => {}}>
      <DialogContent>
        <DialogTitle>Edit Asset</DialogTitle>
        <DomainMultiSelector value={value} onChange={setValue as any} />
      </DialogContent>
    </Dialog>
  );
}

describe('DomainMultiSelector inside a Dialog (#1732)', () => {
  it('keeps typed search text and the popover open', async () => {
    const user = userEvent.setup();
    renderWithProviders(<DialogHarness />);

    await user.click(document.querySelector('button[role="combobox"]') as HTMLElement);
    const search = await screen.findByPlaceholderText(/search/i);
    await waitFor(() => expect(screen.getByText('Finance')).toBeInTheDocument());

    await user.click(search);
    await user.keyboard('ret');

    expect(search).toHaveValue('ret');
    expect(document.querySelector('button[role="combobox"]')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Retail Operations')).toBeInTheDocument();
  });
});
