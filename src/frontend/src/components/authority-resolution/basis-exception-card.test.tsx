/**
 * The policy-basis card: an Admin records an exception with a reason and withdraws it; others see the
 * problems and the recorded exception only.
 */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import i18n from '@/i18n/config';
import BasisExceptionCard from './basis-exception-card';
import type { AuthorityRelation } from '@/types/authority-resolution';

const mockPost = vi.fn();
const mockDelete = vi.fn();
const mockToast = vi.fn();
const mockChanged = vi.fn();

vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ post: mockPost, delete: mockDelete }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));

const base = { id: 'ar-1', basis_problems: ['uncited'], basis_exception: null } as unknown as AuthorityRelation;
const tr = (key: string) => i18n.t(`authority-resolution:${key}`);

describe('BasisExceptionCard', () => {
  beforeEach(() => {
    mockPost.mockReset().mockResolvedValue({ data: {} });
    mockDelete.mockReset().mockResolvedValue({ data: {} });
    mockChanged.mockReset();
  });

  it('lets an Admin record an exception only with a reason, then posts it', async () => {
    render(<BasisExceptionCard relation={base} isAdmin onChanged={mockChanged} />);
    expect(screen.getByText(tr('basisException.problems.uncited'))).toBeInTheDocument();
    const button = screen.getByRole('button', { name: tr('basisException.record') });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText(tr('basisException.reasonLabel')), { target: { value: 'Legacy DoA, citation pending.' } });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith(
      '/api/authority/relations/ar-1/basis-exception', { notes: 'Legacy DoA, citation pending.' }));
    await waitFor(() => expect(mockChanged).toHaveBeenCalled());
  });

  it('shows the form to no one but an Admin', () => {
    render(<BasisExceptionCard relation={base} isAdmin={false} onChanged={mockChanged} />);
    expect(screen.queryByLabelText(tr('basisException.reasonLabel'))).toBeNull();
    expect(screen.getByText(tr('basisException.adminOnly'))).toBeInTheDocument();
  });

  it('shows who recorded the exception and lets an Admin withdraw it', async () => {
    const withException = {
      ...base,
      basis_exception: { policy_id: 'p-1', problems: ['uncited'], recorded_by: 'ada@x.com',
        recorded_at: '2026-12-01T10:00:00+00:00', notes: 'Interim DoA.' },
    } as unknown as AuthorityRelation;
    render(<BasisExceptionCard relation={withException} isAdmin onChanged={mockChanged} />);
    expect(screen.getByText(tr('basisException.recordedBy').replace('{{who}}', 'ada@x.com'), { exact: false })).toBeInTheDocument();
    expect(screen.getByText('Interim DoA.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: tr('basisException.withdraw') }));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith('/api/authority/relations/ar-1/basis-exception'));
  });
});
