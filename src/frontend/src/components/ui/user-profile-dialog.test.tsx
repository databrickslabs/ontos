import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test/utils';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

import UserProfileDialog from './user-profile-dialog';

const DETAILS = {
  email: 'alice@example.com',
  username: 'alice',
  user: 'alice',
  ip: null,
  groups: ['alice@example.com'],
};

function mockFetch(details: Record<string, unknown>) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/user/details') {
      return new Response(JSON.stringify(details), { status: 200 });
    }
    if (url === '/api/user/actual-role') {
      return new Response(JSON.stringify({ role: null }), { status: 200 });
    }
    if (url === '/api/user/projects') {
      return new Response(
        JSON.stringify({ owned_projects: [], member_projects: [], accessible_projects: [] }),
        { status: 200 },
      );
    }
    return new Response(JSON.stringify([]), { status: 200 });
  }));
}

describe('UserProfileDialog identity issues', () => {
  beforeEach(() => vi.restoreAllMocks());
  afterEach(() => vi.unstubAllGlobals());

  it('explains a missing-scope identity instead of failing', async () => {
    mockFetch({ ...DETAILS, identity_issue: 'scope_missing' });

    renderWithProviders(<UserProfileDialog open onOpenChange={() => {}} />);

    const alert = await screen.findByTestId('identity-issue-alert');
    expect(alert).toHaveTextContent('common:userProfile.identityIssue.scope_missing.title');
    expect(alert).toHaveTextContent('common:userProfile.identityIssue.scope_missing.description');
    expect(screen.queryByText('common:userProfile.detailsFailed')).not.toBeInTheDocument();
  });

  it('shows no identity warning for a fully resolved user', async () => {
    mockFetch({ ...DETAILS, groups: ['admins'], identity_issue: null });

    renderWithProviders(<UserProfileDialog open onOpenChange={() => {}} />);

    await waitFor(() => expect(screen.getByText('alice@example.com')).toBeInTheDocument());
    expect(screen.queryByTestId('identity-issue-alert')).not.toBeInTheDocument();
  });
});
