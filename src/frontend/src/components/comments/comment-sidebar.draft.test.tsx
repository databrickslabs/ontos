import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';

import { renderWithProviders } from '@/test/utils';

import CommentSidebar from './comment-sidebar';

const ok = (data: unknown) => Promise.resolve({ data, error: null });
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({
    get: vi.fn((url: string) => ok(url.includes('/timeline') ? { timeline: [], total_count: 0 } : [])),
    post: vi.fn(() => ok({})),
    put: vi.fn(() => ok({})),
    delete: vi.fn(() => ok({})),
    loading: false,
  }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock('@/stores/project-store', () => ({
  useProjectContext: () => ({ currentProject: null, availableProjects: [] }),
}));
// The picker loads principals from the API; render the selected ones as plain chips.
vi.mock('@/components/common/principal-picker', () => ({
  PrincipalPicker: ({ value }: { value: string[] }) => <div data-testid="principals">{value.join(',')}</div>,
}));

describe('CommentSidebar initialDraft (#1829)', () => {
  it('opens the composer with the draft and its audience', async () => {
    const draft = { comment: '@jane@corp.com ', principals: ['jane@corp.com'] };
    renderWithProviders(
      <CommentSidebar entityType="data_product" entityId="p-1" isOpen onToggle={() => {}} fetchCountOnMount={false} initialDraft={draft} />,
    );
    expect(await screen.findByDisplayValue('@jane@corp.com')).toBeInTheDocument();
    expect(screen.getByTestId('principals')).toHaveTextContent('jane@corp.com');
  });

  it('leaves the composer closed without a draft', async () => {
    renderWithProviders(
      <CommentSidebar entityType="data_product" entityId="p-1" isOpen onToggle={() => {}} fetchCountOnMount={false} />,
    );
    await screen.findByRole('dialog');
    expect(screen.queryByDisplayValue('@jane@corp.com')).not.toBeInTheDocument();
  });
});
