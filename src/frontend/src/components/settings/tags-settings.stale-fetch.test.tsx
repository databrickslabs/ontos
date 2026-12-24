/**
 * #1664 review: switching namespaces while the first namespace's tags load.
 * The earlier response must not overwrite the current namespace's rows, and
 * its finally must not end the current loading state.
 */
import { describe, it, expect, vi, beforeAll } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

const mockGet = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: vi.fn(), put: vi.fn(), delete: vi.fn(), loading: false }),
}));
const mockToast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));
const mockT = (key: string) => key;
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: mockT, i18n: { language: 'en' } }),
  Trans: ({ i18nKey }: { i18nKey: string }) => i18nKey,
}));

import TagsSettings from './tags-settings';

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

const tag = (id: string, name: string, ns: string) => ({
  id, name, namespace_id: ns, namespace_name: ns, status: 'active', possible_values: [],
});

describe('TagsSettings namespace switch', () => {
  beforeAll(() => {
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};
  });

  it('ignores the earlier namespace response', async () => {
    const first = deferred<{ data: unknown }>();
    const second = deferred<{ data: unknown }>();
    mockGet.mockImplementation((url: string) => {
      if (url === '/api/tags/namespaces') {
        return Promise.resolve({ data: [{ id: 'ns-a', name: 'alpha' }, { id: 'ns-b', name: 'beta' }] });
      }
      if (url === '/api/tags?namespace_id=ns-a') return first.promise;
      if (url === '/api/tags?namespace_id=ns-b') return second.promise;
      return Promise.resolve({ data: [] });
    });
    render(<TagsSettings />);
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/tags?namespace_id=ns-a'));

    // Switch to beta while alpha's tags are still loading
    const trigger = document.getElementById('namespace-select')!;
    fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' });
    fireEvent.click(trigger);
    fireEvent.click(await screen.findByRole('option', { name: 'beta' }));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/tags?namespace_id=ns-b'));

    // Alpha answers late: ignored
    await act(async () => { first.resolve({ data: [tag('t-a', 'alpha-tag', 'ns-a')] }); });
    expect(screen.queryByText('alpha-tag')).not.toBeInTheDocument();

    await act(async () => { second.resolve({ data: [tag('t-b', 'beta-tag', 'ns-b')] }); });
    expect(await screen.findByText('beta-tag')).toBeInTheDocument();
    expect(screen.queryByText('alpha-tag')).not.toBeInTheDocument();
  });
});
