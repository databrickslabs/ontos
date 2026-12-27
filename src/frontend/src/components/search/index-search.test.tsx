import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n/config';
import IndexSearch from './index-search';

/**
 * #1664 review: the index search's loading state.
 * - Clearing an initial query before the debounce fired cancelled its search
 *   but left the skeleton rows on for good.
 * - The skeleton that replaced the "Loading..." text tells screen readers.
 */

function renderSearch(initialQuery = '') {
  return render(
    <MemoryRouter initialEntries={['/search/index']}>
      <IndexSearch initialQuery={initialQuery} />
    </MemoryRouter>,
  );
}

describe('IndexSearch loading state', () => {
  const realFetch = window.fetch;

  afterEach(async () => {
    window.fetch = realFetch;
    await i18n.changeLanguage('en');
  });

  it('ends loading when the initial query is cleared before the debounce', async () => {
    window.fetch = vi.fn(() => new Promise<Response>(() => {})) as unknown as typeof window.fetch;
    renderSearch('orders');
    expect(screen.getByRole('status')).toBeInTheDocument();

    fireEvent.change(screen.getByRole('textbox'), { target: { value: '' } });

    await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument(), { timeout: 2000 });
    expect(document.querySelector('[aria-busy="true"]')).toBeNull();
    expect(screen.getByText(i18n.t('search:noResults'))).toBeInTheDocument();
    expect(window.fetch).not.toHaveBeenCalled();
  });

  it('announces a pending search in the user language, then shows the results', async () => {
    await i18n.changeLanguage('fr');
    let respond: (r: Response) => void = () => {};
    window.fetch = vi.fn(
      () => new Promise<Response>((resolve) => { respond = resolve; }),
    ) as unknown as typeof window.fetch;
    renderSearch('orders');

    await waitFor(() => expect(window.fetch).toHaveBeenCalled(), { timeout: 2000 });
    const status = screen.getByRole('status');
    expect(status).toHaveTextContent(i18n.t('common:labels.loading'));
    expect(status.closest('[aria-busy="true"]')).not.toBeNull();

    await act(async () => {
      respond(new Response(JSON.stringify([
        { id: 'p1', type: 'data-product', title: 'Orders', description: 'All orders', link: '/data-products/p1' },
      ]), { status: 200 }));
    });

    expect(await screen.findByText('Orders')).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});
