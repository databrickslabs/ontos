import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import i18n from '@/i18n/config';
import type { AgreementForParty } from '@/types/access-policy';
import AccessTerms from './access-terms';

const api = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: api.get, post: vi.fn() }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

const agreement = (status: 'active' | 'expired' | 'revoked', expires_at = '2027-03-01T02:00:00Z'): AgreementForParty => ({
  id: 'a1',
  name: 'Agreement',
  status: 'active',
  policy_type: 'Agreement',
  access: { entity_name: 'Customer data', entity_type: 'data_product', permission_level: 'READ', status, expires_at },
  permissions: [],
  prohibitions: [],
  obligations: [],
  duties: [
    { action: 'ontos:acknowledgeTerms', label: 'Acknowledge terms', fulfilled: false, can_fulfill: true, fulfilled_by_assignee_only: true },
  ],
});

const renderPage = async (data: AgreementForParty) => {
  api.get.mockResolvedValue({ data, error: null });
  render(
    <MemoryRouter initialEntries={['/access/terms/a1']}>
      <Routes>
        <Route path="/access/terms/:agreementId" element={<AccessTerms />} />
      </Routes>
    </MemoryRouter>,
  );
  await screen.findByText(/access to Customer data/);
};

describe('AccessTerms', () => {
  const tz = process.env.TZ;

  beforeEach(async () => {
    await i18n.changeLanguage('en');
  });

  afterEach(() => {
    process.env.TZ = tz;
  });

  it('shows the ended summary, the ended badge and no fulfil action for an expired grant', async () => {
    await renderPage(agreement('expired'));

    expect(screen.getByText('Read access to Customer data has ended')).toBeInTheDocument();
    expect(screen.getByText('Retired')).toBeInTheDocument();
    expect(screen.queryByText('Active')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Accept the terms' })).toBeNull();
  });

  it('formats the end date in the local zone, not UTC', async () => {
    // 2027-03-01 02:00 UTC is still Feb 28 in New York
    process.env.TZ = 'America/New_York';
    await renderPage(agreement('active'));

    expect(screen.getByText('Read access to Customer data until Feb 28, 2027')).toBeInTheDocument();
  });
});
