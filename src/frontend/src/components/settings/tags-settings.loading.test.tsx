/**
 * The tags and permissions tables used to show their empty state for a frame:
 * while the namespaces loaded, and between selecting the first namespace and
 * the effect that starts its fetch. They now stay in their loading state.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, act } from '@testing-library/react';

const mockGet = vi.fn();

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: vi.fn(), put: vi.fn(), delete: vi.fn(), loading: false }),
}));

// Stable like the real hooks: the fetch callbacks depend on them
const mockToast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));

const mockT = (key: string) => key;
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: mockT, i18n: { language: 'en' } }),
  Trans: ({ i18nKey }: { i18nKey: string }) => i18nKey,
}));

import TagsSettings from './tags-settings';

const NAMESPACE = { id: 'ns-1', name: 'default', description: '' };

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

describe('TagsSettings loading', () => {
  beforeEach(() => vi.clearAllMocks());

  it('never shows the empty tables while namespaces and tags load', async () => {
    const namespaces = deferred<{ data: unknown }>();
    const tags = deferred<{ data: unknown }>();
    const permissions = deferred<{ data: unknown }>();
    mockGet.mockImplementation((url: string) => {
      if (url === '/api/tags/namespaces') return namespaces.promise;
      if (url.startsWith('/api/tags?')) return tags.promise;
      if (url.endsWith('/permissions')) return permissions.promise;
      return Promise.resolve({ data: {} });
    });

    render(<TagsSettings />);

    // The cards are there from the start, with placeholder rows and Add disabled
    expect(screen.getByRole('button', { name: /settings:tags.list.add/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /settings:tags.permissions.add/ })).toBeDisabled();
    expect(screen.queryByText(/noResults/)).not.toBeInTheDocument();

    await act(async () => { namespaces.resolve({ data: [NAMESPACE] }); });
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/tags?namespace_id=ns-1'));
    expect(screen.queryByText(/noResults/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /settings:tags.list.add/ })).toBeEnabled();

    await act(async () => {
      tags.resolve({ data: [] });
      permissions.resolve({ data: [] });
    });
    // Only an actually empty namespace shows the empty state
    expect(await screen.findAllByText(/noResults/)).toHaveLength(2);
  });

  it('hides the tables when there are no namespaces', async () => {
    mockGet.mockImplementation((url: string) => Promise.resolve(
      { data: url === '/api/tags/namespaces' ? [] : {} },
    ));

    render(<TagsSettings />);

    await waitFor(() => expect(
      screen.queryByRole('button', { name: /settings:tags.list.add/ }),
    ).not.toBeInTheDocument());
  });
});
