import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';

const getMock = vi.fn();
const postMock = vi.fn();

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts && 'count' in opts ? `${key}:${opts.count}` : key,
    i18n: { language: 'en' },
  }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: getMock, post: postMock, put: vi.fn(), delete: vi.fn() }),
}));

import MaturityLevelsSettings from './maturity-levels-settings';

const level = {
  id: 'l1', level_order: 1, name: 'Accessible', description: null, icon: null, color: null,
  entity_type: 'all', gates: [],
};

describe('MaturityLevelsSettings loading state', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('shows the grouped sample as a skeleton on the first load', async () => {
    let resolve: (v: unknown) => void = () => {};
    getMock.mockImplementation((url: string) =>
      url === '/api/maturity-levels' ? new Promise((r) => { resolve = r; }) : Promise.resolve({ data: [] }),
    );
    const { container } = render(<MaturityLevelsSettings />);

    expect(container.querySelector('[data-skeleton]')).not.toBeNull();
    resolve({ data: [level] });
    expect(await screen.findByText('Accessible')).toBeTruthy();
    expect(container.querySelector('[data-skeleton]')).toBeNull();
  });

  it('keeps the loaded list on a refetch', async () => {
    let calls = 0;
    getMock.mockImplementation((url: string) => {
      if (url !== '/api/maturity-levels') return Promise.resolve({ data: [] });
      calls += 1;
      // The refetch after loading the asset defaults never answers
      return calls === 1 ? Promise.resolve({ data: [level] }) : new Promise(() => {});
    });
    postMock.mockResolvedValue({ data: { created: 4, levels: [] } });
    const { container } = render(<MaturityLevelsSettings />);

    fireEvent.click(await screen.findByText('maturityLevels.assetDefaults.load'));

    await waitFor(() => expect(calls).toBe(2));
    expect(screen.getByText('Accessible')).toBeTruthy();
    expect(container.querySelector('[data-skeleton]')).toBeNull();
  });
});
