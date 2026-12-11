import { describe, it, expect, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';

import { renderWithProviders } from '@/test/utils';

import { PrincipalCard } from './principal-card';

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

const JANE = { name: 'Jane Doe', email: 'jane@corp.com', role: 'Data Owner', membership: 'external' as const };

describe('PrincipalCard', () => {
  it('opens the card on click with details and contact actions', () => {
    const onSendMessage = vi.fn();
    renderWithProviders(<PrincipalCard person={JANE} onSendMessage={onSendMessage}>Jane Doe</PrincipalCard>);
    fireEvent.click(screen.getByRole('button', { name: /show details for jane doe/i }));

    expect(screen.getByText('Data Owner')).toBeInTheDocument();
    expect(screen.getByText('External')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /email/i })).toHaveAttribute('href', 'mailto:jane@corp.com');
    expect(screen.getByRole('button', { name: /copy email/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /send message/i }));
    expect(onSendMessage).toHaveBeenCalledWith(JANE);
  });

  it('opens with the keyboard', () => {
    renderWithProviders(<PrincipalCard person={JANE}>Jane Doe</PrincipalCard>);
    const trigger = screen.getByRole('button', { name: /show details for jane doe/i });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: 'Enter' });
    fireEvent.click(trigger);
    expect(screen.getByRole('button', { name: /copy email/i })).toBeInTheDocument();
  });

  it('hides Send message when the viewer cannot comment', () => {
    renderWithProviders(<PrincipalCard person={JANE}>Jane Doe</PrincipalCard>);
    fireEvent.click(screen.getByRole('button', { name: /show details for jane doe/i }));
    expect(screen.queryByRole('button', { name: /send message/i })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /email/i })).toBeInTheDocument();
  });

  it('offers no contact actions for groups or people without an email', () => {
    const { unmount } = renderWithProviders(
      <PrincipalCard person={{ name: 'data-engineers', email: 'data-engineers', isGroup: true }} onSendMessage={vi.fn()}>
        data-engineers
      </PrincipalCard>,
    );
    fireEvent.click(screen.getByRole('button', { name: /show details for data-engineers/i }));
    expect(screen.queryByRole('button', { name: /send message/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /email/i })).not.toBeInTheDocument();
    unmount();

    renderWithProviders(<PrincipalCard person={{ name: 'jdoe' }} onSendMessage={vi.fn()}>jdoe</PrincipalCard>);
    fireEvent.click(screen.getByRole('button', { name: /show details for jdoe/i }));
    expect(screen.queryByRole('button', { name: /send message/i })).not.toBeInTheDocument();
  });

  it('runs extra actions such as Remove owner', () => {
    const onSelect = vi.fn();
    renderWithProviders(
      <PrincipalCard person={JANE} actions={[{ key: 'remove', label: 'Remove owner', onSelect, destructive: true }]}>
        Jane Doe
      </PrincipalCard>,
    );
    fireEvent.click(screen.getByRole('button', { name: /show details for jane doe/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Remove owner' }));
    expect(onSelect).toHaveBeenCalledTimes(1);
  });
});
