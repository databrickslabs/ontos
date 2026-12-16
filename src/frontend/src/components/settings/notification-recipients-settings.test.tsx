/**
 * #1500 review: a directory group picked as a Notification Recipient's target
 * is saved as `group:<name>`. Saved bare (`stewards`), the notifier reads it
 * as an app role, finds none and refuses it with notify_unknown_recipient.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '@/i18n/config';

import type { Principal } from '@/types/directory';
import NotificationRecipientsSettings, { groupName } from './notification-recipients-settings';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn(), toast: vi.fn() }));

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: api.get, post: api.post, put: api.put, delete: api.delete }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: api.toast }) }));

// Picking from the directory, without the directory: one button per principal
vi.mock('@/components/common/principal-picker', () => ({
  PrincipalPicker: ({ value, onChange, pickValue }: {
    value: string[];
    onChange: (next: string[]) => void;
    pickValue?: (p: Principal) => string;
  }) => {
    const pick = (p: Principal) => onChange([...value, pickValue ? pickValue(p) : p.id]);
    const group: Principal = { type: 'group', id: 'stewards', display_name: 'stewards' };
    const user: Principal = { type: 'user', id: 'rita@x.com', display_name: 'Rita' };
    return (
      <div>
        <button type="button" onClick={() => pick(group)}>pick group</button>
        <button type="button" onClick={() => pick(user)}>pick user</button>
      </div>
    );
  },
}));

const SAVED = {
  id: 'r-1', name: 'Stewards', description: null, targets: ['group:stewards', 'rita@x.com', 'role-1'],
  allowed_role_ids: [], is_active: true,
};

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.get.mockImplementation((url: string) =>
    Promise.resolve({ data: url.includes('/roles') ? [{ id: 'role-1', name: 'Data Steward' }] : [] }),
  );
  api.post.mockResolvedValue({ data: SAVED });
});

describe('NotificationRecipientsSettings group targets', () => {
  it('saves a picked group with the group: prefix', async () => {
    render(<NotificationRecipientsSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /add/i }));
    fireEvent.change(screen.getByLabelText(i18n.t('settings:notificationRecipients.fields.name')), {
      target: { value: 'Stewards' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'pick group' }));
    fireEvent.click(screen.getByRole('button', { name: 'pick user' }));
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common:actions.save') }));

    await waitFor(() => expect(api.post).toHaveBeenCalled());
    expect(api.post.mock.calls[0][1].targets).toEqual(['group:stewards', 'rita@x.com']);
  });

  it('lists a group target by its name, marked as a group', async () => {
    api.get.mockImplementation((url: string) =>
      Promise.resolve({ data: url.includes('/roles') ? [{ id: 'role-1', name: 'Data Steward' }] : [SAVED] }),
    );
    render(<NotificationRecipientsSettings />);

    expect(await screen.findByText('stewards (group), rita@x.com, Data Steward')).toBeInTheDocument();
  });

  it('reads a group name back as the picker wrote it', () => {
    expect(groupName('group:a%2Cb%25c')).toBe('a,b%c');
  });
});
