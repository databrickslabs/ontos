/**
 * #1700: the Owners panel flags a current owner whose business role doesn't make them an
 * owner for owner-routed approvals (`is_owner_role` from the API), as the Assign Owner
 * dialog warns before assigning one.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { OwnershipPanel } from './ownership-panel';
import type { BusinessOwnerRead, OwnerObjectType } from '@/types/business-owner';

// Stable across renders: the panel refetches when they change
const get = vi.fn();
const post = vi.fn();
const toast = vi.fn();

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get, post }),
}));

vi.mock('@/hooks/use-toast', () => ({
  useToast: () => ({ toast }),
}));

function owner(id: string, roleName: string, extra: Partial<BusinessOwnerRead> = {}): BusinessOwnerRead {
  return {
    id, object_type: 'data_product', object_id: 'p-1', user_email: `${id}@example.com`,
    user_name: id, role_id: `r-${id}`, role_name: roleName, is_active: true,
    assigned_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z', ...extra,
  };
}

function renderPanel(objectType: OwnerObjectType = 'data_product') {
  render(<OwnershipPanel objectType={objectType} objectId="p-1" />);
}

describe('OwnershipPanel owner role flag (#1700)', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('flags only the current owners whose role is no owner role', async () => {
    get.mockResolvedValue({
      data: [
        owner('ana', 'Data Owner', { is_owner_role: true }),
        owner('ben', 'Business Sponsor', { is_owner_role: false }),
        owner('cy', 'Business Sponsor', { is_owner_role: false, is_active: false }),
      ],
    });
    renderPanel();

    expect(await screen.findByText('ben')).toBeInTheDocument();
    const flags = screen.getAllByTestId('owner-not-owner-role');
    expect(flags).toHaveLength(1);
    expect(flags[0]).toHaveAccessibleName(/don't receive owner approvals/);
  });

  it("doesn't flag an owner when the API doesn't say (an older backend)", async () => {
    get.mockResolvedValue({ data: [owner('ben', 'Business Sponsor')] });
    renderPanel();

    expect(await screen.findByText('ben')).toBeInTheDocument();
    expect(screen.queryByTestId('owner-not-owner-role')).not.toBeInTheDocument();
  });

  it("doesn't flag on a domain: every domain owner gets the domain's approvals", async () => {
    get.mockResolvedValue({ data: [owner('ben', 'Business Sponsor', { is_owner_role: false })] });
    renderPanel('data_domain');

    expect(await screen.findByText('ben')).toBeInTheDocument();
    expect(screen.queryByTestId('owner-not-owner-role')).not.toBeInTheDocument();
  });
});

describe('OwnershipPanel group owners (#1795)', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('shows a group owner by its name with a Group badge, and no email', async () => {
    get.mockResolvedValue({
      data: [
        owner('ana', 'Data Owner', { is_owner_role: true }),
        owner('ops', 'Data Owner', {
          principal_type: 'group', user_email: null, group_id: 'ws-123',
          user_name: 'Data Platform', is_owner_role: true,
        }),
      ],
    });
    renderPanel();

    expect(await screen.findByText('Data Platform')).toBeInTheDocument();
    expect(screen.getAllByTestId('owner-group-badge')).toHaveLength(1);
    expect(screen.queryByText('null')).not.toBeInTheDocument();
  });
});
