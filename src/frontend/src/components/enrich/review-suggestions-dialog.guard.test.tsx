/**
 * #482: the bulk accept leaves low-confidence matches out unless the user ticks
 * them, and asks first, calling out the low-confidence matches.
 */
import { describe, it, expect, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/utils';
import ReviewSuggestionsDialog, { type LiveSchemeSuggestion } from './review-suggestions-dialog';

vi.mock('@/components/term-mapping/suggestion-review', () => ({
  default: () => <div data-testid="shared-reviewer" />,
}));

const LIVE: LiveSchemeSuggestion[] = [
  { id: 'h1', runId: 'r1', concept: 'Customer', target: 'crm.customers', reason: 'exact', confidence: 0.95, bucket: 'high' },
  { id: 'm1', runId: 'r1', concept: 'Order', target: 'sales.orders', reason: 'close', confidence: 0.75, bucket: 'medium' },
  { id: 'l1', runId: 'r1', concept: 'Product', target: 'sales.transaction_id', reason: 'weak', confidence: 0.55, bucket: 'low' },
  { id: 'l2', runId: 'r1', concept: 'Order', target: 'sales.store_id', reason: 'weak', confidence: 0.5, bucket: 'low' },
];

function renderDialog(onAccept = vi.fn().mockResolvedValue(undefined), live = LIVE) {
  renderWithProviders(
    <ReviewSuggestionsDialog
      open
      onOpenChange={vi.fn()}
      schemeName="Sales"
      liveSuggestions={live}
      onAcceptAndApply={onAccept}
    />,
  );
  return onAccept;
}

describe('ReviewSuggestionsDialog bulk-accept guard', () => {
  it('leaves low-confidence matches out of the count by default', () => {
    renderDialog();
    expect(screen.getByRole('button', { name: 'Accept & apply 2' })).toBeEnabled();
    expect(screen.getByTestId('review-low-left-out')).toHaveTextContent(
      '2 low-confidence matches are left out.',
    );
    expect(screen.getByRole('checkbox', { name: 'Include Customer → crm.customers' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Include Product → sales.transaction_id' })).not.toBeChecked();
  });

  it('confirms with the bucket counts; cancel sends nothing', async () => {
    const user = userEvent.setup();
    const onAccept = renderDialog();
    await user.click(screen.getByRole('button', { name: 'Accept & apply 2' }));

    const confirm = await screen.findByRole('alertdialog');
    expect(within(confirm).getByText('Accept 2 matches?')).toBeInTheDocument();
    expect(within(confirm).getByTestId('review-confirm-summary')).toHaveTextContent('High: 1 · Medium: 1 · Low: 0');
    expect(within(confirm).getByText('2 low-confidence matches are left out and stay pending.')).toBeInTheDocument();

    await user.click(within(confirm).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(onAccept).not.toHaveBeenCalled();
  });

  it('proceeding accepts only the ticked matches', async () => {
    const user = userEvent.setup();
    const onAccept = renderDialog();
    await user.click(screen.getByRole('button', { name: 'Accept & apply 2' }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Accept 2' }));

    await waitFor(() => expect(onAccept).toHaveBeenCalledWith(['h1', 'm1']));
    expect(await screen.findByText(/Applied 2 match/)).toBeInTheDocument();
  });

  it('a low-confidence match the user ticks is included and called out', async () => {
    const user = userEvent.setup();
    const onAccept = renderDialog();
    await user.click(screen.getByRole('checkbox', { name: 'Include Product → sales.transaction_id' }));
    expect(screen.getByTestId('review-low-left-out')).toHaveTextContent('1 low-confidence match is left out.');
    await user.click(screen.getByRole('button', { name: 'Accept & apply 3' }));

    const confirm = await screen.findByRole('alertdialog');
    expect(within(confirm).getByTestId('review-confirm-summary')).toHaveTextContent('High: 1 · Medium: 1 · Low: 1');
    expect(within(confirm).getByText('1 low-confidence match is included. Check it before you accept.')).toBeInTheDocument();
    await user.click(within(confirm).getByRole('button', { name: 'Accept 3' }));
    await waitFor(() => expect(onAccept).toHaveBeenCalledWith(['h1', 'm1', 'l1']));
  });

  it('without low-confidence matches it accepts straight away', async () => {
    const user = userEvent.setup();
    const onAccept = renderDialog(undefined, LIVE.slice(0, 2));
    expect(screen.queryByTestId('review-low-left-out')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Accept & apply 2' }));
    await waitFor(() => expect(onAccept).toHaveBeenCalledWith(['h1', 'm1']));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  });

  it('with only low-confidence matches nothing is selected and the button is disabled', () => {
    renderDialog(undefined, LIVE.slice(2));
    expect(screen.getByRole('button', { name: 'Accept & apply 0' })).toBeDisabled();
  });

  it('buckets by the scoring cutoffs when the API sends no bucket', () => {
    renderDialog(undefined, [
      { id: 'a', runId: 'r1', concept: 'A', target: 't.a', reason: '', confidence: 0.69 },
      { id: 'b', runId: 'r1', concept: 'B', target: 't.b', reason: '', confidence: 0.7 },
    ]);
    expect(screen.getByRole('checkbox', { name: 'Include A → t.a' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Include B → t.b' })).toBeChecked();
  });
});
