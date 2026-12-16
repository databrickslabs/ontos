import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { FeatureAccessLevel } from '@/types/settings';

// The tag display format comes from GET /api/settings, which needs settings-general
// Read-only. A caller without it (a Data Consumer) must not request it (a 403 on every page
// with a tag); the chip then shows the default format.

const fetchSettings = vi.fn();
vi.mock('@/stores/app-settings-store', () => ({
  useAppSettingsStore: () => ({ tagDisplayFormat: 'short', fetchSettings }),
}));

const perms = { level: FeatureAccessLevel.NONE as FeatureAccessLevel, isLoading: false };
const ORDER: Record<string, number> = {
  [FeatureAccessLevel.NONE]: 0,
  [FeatureAccessLevel.READ_ONLY]: 1,
  [FeatureAccessLevel.READ_WRITE]: 3,
  [FeatureAccessLevel.ADMIN]: 4,
};
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({
    isLoading: perms.isLoading,
    hasPermission: (feature: string, required: FeatureAccessLevel) =>
      feature === 'settings-general' && ORDER[perms.level] >= ORDER[required],
  }),
}));

import TagChip from './tag-chip';

const renderChip = () => render(<MemoryRouter><TagChip tag="pii" /></MemoryRouter>);

beforeEach(() => {
  fetchSettings.mockReset();
  perms.level = FeatureAccessLevel.NONE;
  perms.isLoading = false;
});

describe('TagChip settings read', () => {
  it('without settings-general: reads no settings, still renders', () => {
    renderChip();
    expect(screen.getByText('pii')).toBeInTheDocument();
    expect(fetchSettings).not.toHaveBeenCalled();
  });

  it('while the permissions load: reads no settings', () => {
    perms.level = FeatureAccessLevel.ADMIN;
    perms.isLoading = true;
    renderChip();
    expect(fetchSettings).not.toHaveBeenCalled();
  });

  it('with settings-general Read-only: reads the settings', () => {
    perms.level = FeatureAccessLevel.READ_ONLY;
    renderChip();
    expect(fetchSettings).toHaveBeenCalled();
  });
});
