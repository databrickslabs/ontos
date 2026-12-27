/**
 * Auto-commit on the delivery settings (#259): a toggle and an interval, shown
 * with the indirect mode, saved with the delivery modes.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

const toast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({ hasPermission: () => true }),
}));
vi.mock('@/components/settings/delivery-outbox-list', () => ({ default: () => null }));

import '@/i18n/config';
import DeliverySettings from './delivery-settings';

// The button shares its label key with the save toast (an existing quirk)
const SAVE = /Save Delivery Settings|Delivery settings saved successfully/;

let saved: Record<string, unknown> | null;

function respond(settings: Record<string, unknown>) {
  saved = null;
  globalThis.fetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'PUT') {
      saved = JSON.parse(String(init.body));
      return { ok: true, json: async () => ({}) } as Response;
    }
    return { ok: true, json: async () => settings } as Response;
  }) as unknown as typeof fetch;
}

describe('DeliverySettings auto-commit', () => {
  beforeEach(() => toast.mockReset());

  it('is hidden until the indirect mode is on, and off by default', async () => {
    respond({ delivery_mode_indirect: false });
    render(<DeliverySettings />);
    await screen.findByText('Indirect Mode');
    expect(screen.queryByLabelText('Auto-commit')).toBeNull();

    fireEvent.click(screen.getByRole('switch', { name: 'Indirect Mode' }));
    const toggle = await screen.findByRole('switch', { name: 'Auto-commit' });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(screen.queryByLabelText('Interval (seconds)')).toBeNull();
  });

  it('saves the toggle and the interval with the delivery modes', async () => {
    respond({ delivery_mode_indirect: true, git_auto_commit: false, git_auto_commit_interval: 60 });
    render(<DeliverySettings />);

    fireEvent.click(await screen.findByRole('switch', { name: 'Auto-commit' }));
    fireEvent.change(screen.getByLabelText('Interval (seconds)'), { target: { value: '300' } });
    fireEvent.click(screen.getByRole('button', { name: SAVE }));

    await waitFor(() => expect(saved).toMatchObject({
      delivery_mode_indirect: true, git_auto_commit: true, git_auto_commit_interval: 300,
    }));
  });

  it('refuses an interval out of range', async () => {
    respond({ delivery_mode_indirect: true, git_auto_commit: true, git_auto_commit_interval: 60 });
    render(<DeliverySettings />);

    fireEvent.change(await screen.findByLabelText('Interval (seconds)'), { target: { value: '5' } });

    expect(await screen.findByText('Enter a whole number of seconds from 10 to 86400.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: SAVE })).toBeDisabled();
  });

  it('does not send an interval while auto-commit is off', async () => {
    respond({ delivery_mode_indirect: true, git_auto_commit: true, git_auto_commit_interval: 60 });
    render(<DeliverySettings />);

    fireEvent.change(await screen.findByLabelText('Interval (seconds)'), { target: { value: '5' } });
    fireEvent.click(screen.getByRole('switch', { name: 'Auto-commit' }));
    fireEvent.click(screen.getByRole('button', { name: SAVE }));

    await waitFor(() => expect(saved).toMatchObject({ git_auto_commit: false }));
    expect(saved).not.toHaveProperty('git_auto_commit_interval');
  });

  it('does not block the save with an interval hidden by turning the indirect mode off', async () => {
    respond({ delivery_mode_indirect: true, git_auto_commit: true, git_auto_commit_interval: 60 });
    render(<DeliverySettings />);

    fireEvent.change(await screen.findByLabelText('Interval (seconds)'), { target: { value: '5' } });
    fireEvent.click(screen.getByRole('switch', { name: 'Indirect Mode' }));

    const save = screen.getByRole('button', { name: SAVE });
    expect(save).not.toBeDisabled();
    fireEvent.click(save);
    await waitFor(() => expect(saved).toMatchObject({ delivery_mode_indirect: false }));
    expect(saved).not.toHaveProperty('git_auto_commit_interval');
  });
});
