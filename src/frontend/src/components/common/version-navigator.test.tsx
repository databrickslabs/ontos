import { screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import '@/i18n/config';
import { renderWithProviders } from '@/test/utils';
import VersionNavigator from './version-navigator';

/**
 * #1663 review: the navigator's skeleton must not stay on when the versions
 * fetch fails, and the selector inside it reuses the navigator's versions.
 */
describe('VersionNavigator loading', () => {
  const realFetch = window.fetch;
  afterEach(() => {
    window.fetch = realFetch;
  });

  it('hides itself after a failed versions fetch instead of loading for good', async () => {
    window.fetch = vi.fn(() => Promise.reject(new Error('network'))) as unknown as typeof window.fetch;
    const { container } = renderWithProviders(
      <VersionNavigator entityKind="product" currentEntityId="p-1" onVersionChange={vi.fn()} />,
    );
    expect(container.querySelector('[aria-busy="true"]')).not.toBeNull();
    await waitFor(() => expect(container.querySelector('[aria-busy="true"]')).toBeNull());
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('fetches the versions once and shows the selector with them', async () => {
    const rows = [
      { id: 'p-2', version: '2.0.0', status: 'active' },
      { id: 'p-1', version: '1.0.0', status: 'deprecated' },
    ];
    window.fetch = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify(rows), { status: 200 })),
    ) as unknown as typeof window.fetch;
    renderWithProviders(
      <VersionNavigator entityKind="product" currentEntityId="p-1" currentVersion="1.0.0" onVersionChange={vi.fn()} />,
    );
    await waitFor(() => expect(screen.getByText(/1\.0\.0/)).toBeInTheDocument());
    expect(window.fetch).toHaveBeenCalledTimes(1);
  });
});
