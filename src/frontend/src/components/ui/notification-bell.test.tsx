import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import i18n from '@/i18n/config';
import { renderWithProviders } from '@/test/utils';
import { useNotificationsStore } from '@/stores/notifications-store';
import type { Notification } from '@/types/notification';
import NotificationBell from './notification-bell';

const translated: Notification = {
  id: 'n-1',
  type: 'warning',
  title: 'Status change not applied',
  subtitle: 'Stale Request Demo',
  description: "The request to change the status from 'draft' to 'proposed' was approved, but ...",
  created_at: '2026-10-16T12:00:00Z',
  read: false,
  can_delete: true,
  data: {
    i18n: {
      title: 'notifications:statusChangeNotApplied.title',
      description: 'notifications:statusChangeNotApplied.statusChanged',
      params: { fromStatus: 'draft', toStatus: 'proposed', currentStatus: 'sandbox' },
    },
  },
};

const plain: Notification = {
  id: 'n-2',
  type: 'info',
  title: 'Job finished',
  description: 'The sync job finished.',
  created_at: '2026-10-16T12:01:00Z',
  read: false,
  can_delete: true,
};

async function openBell() {
  const user = userEvent.setup();
  renderWithProviders(<NotificationBell />);
  await user.click(screen.getByRole('button', { name: /2/ }));
}

describe('NotificationBell', () => {
  beforeEach(() => {
    useNotificationsStore.setState({
      notifications: [translated, plain],
      unreadCount: 2,
      isLoading: false,
      error: null,
      fetchNotifications: vi.fn(),
    } as never);
  });

  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('shows a notification sent with i18n keys in the user language', async () => {
    await i18n.changeLanguage('pt');
    await openBell();

    expect(await screen.findByText('Mudança de status não aplicada')).toBeInTheDocument();
    expect(screen.getByText(/o status agora é "sandbox"/)).toBeInTheDocument();
    // Subtitle (an entity name) and notifications without keys are shown as stored
    expect(screen.getByText('Stale Request Demo')).toBeInTheDocument();
    expect(screen.getByText('Job finished')).toBeInTheDocument();
    expect(screen.getByText('The sync job finished.')).toBeInTheDocument();
  });

  it('shows the English texts in English', async () => {
    await openBell();

    expect(await screen.findByText('Status change not applied')).toBeInTheDocument();
    expect(screen.getByText(/the status is now 'sandbox'/)).toBeInTheDocument();
  });

  it('labels its own controls in the user language', async () => {
    await i18n.changeLanguage('pt');
    await openBell();

    expect(await screen.findAllByRole('button', { name: 'Excluir notificação' })).toHaveLength(2);
  });

  it('shows the empty state in the user language', async () => {
    useNotificationsStore.setState({ notifications: [], unreadCount: 0 } as never);
    await i18n.changeLanguage('pt');
    const user = userEvent.setup();
    renderWithProviders(<NotificationBell />);
    await user.click(screen.getByRole('button'));

    expect(await screen.findByText('Nenhuma notificação')).toBeInTheDocument();
  });

  it('shows a translated message, not the API text, when a delete is refused', async () => {
    useNotificationsStore.setState({
      deleteError: {
        code: 'notification_not_deletable',
        message: 'This notification requires a response and cannot be dismissed.',
      },
    } as never);
    await i18n.changeLanguage('pt');
    await openBell();

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Esta notificação exige uma resposta e não pode ser descartada.',
    );
    expect(screen.queryByText(/requires a response/)).not.toBeInTheDocument();
  });

  it('shows a generic translated message for an unknown refusal', async () => {
    useNotificationsStore.setState({ deleteError: { message: 'Whatever' } } as never);
    await openBell();

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The notification could not be deleted.',
    );
  });

  it('shows no delete button on a notification that cannot be deleted', async () => {
    useNotificationsStore.setState({
      notifications: [{ ...translated, can_delete: false }, plain],
    } as never);
    await openBell();

    expect(await screen.findAllByRole('button', { name: 'Delete notification' })).toHaveLength(1);
  });

  it('clears the refusal when the dropdown closes', async () => {
    const clearDeleteError = vi.fn();
    useNotificationsStore.setState({
      deleteError: { code: 'notification_not_deletable' }, clearDeleteError,
    } as never);
    const user = userEvent.setup();
    renderWithProviders(<NotificationBell />);
    await user.click(screen.getByRole('button', { name: /2/ }));
    expect(clearDeleteError).not.toHaveBeenCalled();

    await user.keyboard('{Escape}');

    expect(clearDeleteError).toHaveBeenCalled();
  });

  it.each([
    ['/x', true],
    ['/\\host/evil', false],
    ['//host/evil', false],
  ])('treats %s as in-app: %s', async (link, inApp) => {
    useNotificationsStore.setState({
      notifications: [{ ...plain, link }],
      unreadCount: 1,
    } as never);
    const user = userEvent.setup();
    renderWithProviders(<NotificationBell />);
    await user.click(screen.getByRole('button', { name: /1/ }));

    const open = await screen.findByRole('link', { name: 'Open' });
    if (inApp) expect(open).not.toHaveAttribute('target');
    else expect(open).toHaveAttribute('target', '_blank');
  });

  it('closes the menu when an Open link is followed', async () => {
    useNotificationsStore.setState({
      notifications: [{ ...plain, link: '/x' }],
      unreadCount: 1,
    } as never);
    const user = userEvent.setup();
    renderWithProviders(<NotificationBell />);
    await user.click(screen.getByRole('button', { name: /1/ }));
    await user.click(await screen.findByRole('link', { name: 'Open' }));

    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull());
  });
});
