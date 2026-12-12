import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '@/test/utils';
import DqxSuggestionsDialog from './dqx-suggestions-dialog';

/**
 * #1663 review: the schema tabs mount (empty) under the loading skeleton and
 * stay mounted when the suggestions arrive, so an uncontrolled `defaultValue`
 * never picked a schema: no tab was selected and no rows were shown.
 */

const suggestion = (id: string, schema: string, name: string) => ({
  id,
  profile_run_id: 'run-1',
  contract_id: 'c-1',
  schema_name: schema,
  property_name: `${name}_col`,
  status: 'pending',
  name,
  dimension: 'completeness',
  severity: 'error',
  rule: 'is_not_null',
});

const SUGGESTIONS = [
  suggestion('s1', 'orders', 'orders_not_null'),
  suggestion('s2', 'customers', 'customers_not_null'),
];

describe('DqxSuggestionsDialog schema tabs', () => {
  const realFetch = window.fetch;

  beforeAll(() => {
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};
  });

  afterEach(() => {
    window.fetch = realFetch;
  });

  it('selects the first schema and shows its rows once the suggestions load', async () => {
    let respond: (r: Response) => void = () => {};
    window.fetch = vi.fn(
      () => new Promise<Response>((resolve) => { respond = resolve; }),
    ) as unknown as typeof window.fetch;

    renderWithProviders(
      <DqxSuggestionsDialog
        isOpen
        onOpenChange={vi.fn()}
        contractId="c-1"
        contract={null}
        profileRunId="run-1"
        onSuccess={vi.fn()}
      />,
    );
    await waitFor(() => expect(window.fetch).toHaveBeenCalled());

    await act(async () => {
      respond(new Response(JSON.stringify(SUGGESTIONS), { status: 200 }));
    });

    const orders = await screen.findByRole('tab', { name: /orders/ });
    expect(orders).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByText('orders_not_null')).toBeInTheDocument();

    // Picking another schema still works
    fireEvent.mouseDown(screen.getByRole('tab', { name: /customers/ }), { button: 0 });
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /customers/ })).toHaveAttribute('aria-selected', 'true'),
    );
    expect(screen.getByText('customers_not_null')).toBeInTheDocument();
  });
});

describe('DqxSuggestionsDialog schema tab on reopen', () => {
  const realFetch = window.fetch;

  afterEach(() => {
    window.fetch = realFetch;
  });

  it('starts on the first schema each time it opens', async () => {
    window.fetch = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify(SUGGESTIONS), { status: 200 })),
    ) as unknown as typeof window.fetch;
    const props = {
      onOpenChange: vi.fn(), contractId: 'c-1', contract: null, profileRunId: 'run-1', onSuccess: vi.fn(),
    };
    const { rerender } = renderWithProviders(<DqxSuggestionsDialog isOpen {...props} />);
    fireEvent.mouseDown(await screen.findByRole('tab', { name: /customers/ }), { button: 0 });
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /customers/ })).toHaveAttribute('aria-selected', 'true'),
    );

    rerender(<DqxSuggestionsDialog isOpen={false} {...props} />);
    rerender(<DqxSuggestionsDialog isOpen {...props} />);

    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /orders/ })).toHaveAttribute('aria-selected', 'true'),
    );
  });
});
