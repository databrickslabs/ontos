import i18n from '@/i18n/config';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { PublisherWizard } from './publisher-wizard';
import type { Capabilities, Plan, PublicationConfig } from './types';

const base = '/api/knowledge-publications';
const languages = ['en', 'nl', 'de', 'fr', 'es', 'it', 'ja', 'pt'] as const;
let caps: Capabilities;
let profileFailure: boolean;
let requests: string[];
const plan: Plan = {
  page: { display_name: 'Inventory' },
  update_mask: ['display_name'],
  links: [],
  provenance: {},
  ignored_candidates: {},
  issues: [],
  source_versions: {},
  config_hash: 'config',
  plan_hash: 'plan',
};
const config: PublicationConfig = {
  preset: 'custom',
  destination: { account_id: 'account-42', domain: 'domains/operations' },
  sources: [{ entity_type: 'asset', entity_id: 'one' }],
  fields: {},
  links: [],
  grouping: 'individual',
};
const reply = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });

beforeEach(async () => {
  await i18n.changeLanguage('en');
  localStorage.clear();
  profileFailure = false;
  requests = [];
  caps = {
    authorization: {
      mode: 'publisher_service',
      enabled: true,
      writer: {
        principal_id: '424242',
        client_id: 'service-client-7',
        workspace_id: '123',
        account_id: 'account-42',
      },
      requester_verification: 'authenticated_self_and_direct_bindings',
      page_access: 'managed_pages_only',
      per_user_page_acl: false,
      platform_deactivation_revokes_queued_work: false,
    },
    service_remote_read: { available: true, reason: null },
    user_remote_read: { available: false, reason: null },
    destination: {
      account_id: config.destination.account_id,
      domains: [config.destination.domain],
    },
    operations: {
      create_or_update: { available: true, reason: null },
    } as Capabilities['operations'],
    delivery_modes: {
      direct: { available: true, reason: null },
      indirect: { available: false, reason: null },
      manual: { available: false, reason: null },
    },
    workflow: { optional: true, configured: false },
    discovery: { available: false, reason: null },
    audience_warning: 'Review the audience.',
  };
  plan.authorization = {
    ...caps.authorization!,
    writer: { ...caps.authorization!.writer! },
    policy_hash: 'policy-current',
  };
  plan.plan_hash = 'plan';
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const path = String(input);
      requests.push(path);
      if (path === '/api/user/details')
        return profileFailure
          ? reply({ detail: 'unavailable' }, 503)
          : reply({
              user: 'Human Reviewer',
              email: 'reviewer@primary.example',
              username: 'reviewer@directory.example',
              groups: ['group-only-grant'],
            });
      if (path === base + '/capabilities') return reply(caps);
      if (path.startsWith(base + '/sources?'))
        return reply([
          { ref: config.sources[0], name: 'Inventory source', version: '1', attributes: {} },
        ]);
      if (path === base + '/preview') return reply(plan);
      if (path.endsWith('/reconcile')) return reply([]);
      if (path.endsWith('/confirm'))
        return reply({ id: 'pub-1', config, plan, status: 'confirmed' });
      if (path === base + '/publications')
        return init?.method === 'POST'
          ? reply({ id: 'pub-1', config, plan, status: 'draft' })
          : reply([{ id: 'pub-1', config, plan, status: 'draft', remote_name: 'pages/managed' }]);
      throw new Error(`Unexpected HTTP call: ${path}`);
    })
  );
});

async function review() {
  const user = userEvent.setup();
  render(<PublisherWizard onClose={vi.fn()} />);
  await user.click(screen.getByRole('button', { name: 'Search sources' }));
  await user.click(await screen.findByLabelText(/Inventory source/));
  await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
  await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
  await screen.findByText('Resolved Page content');
  return user;
}

it('shows writer and HTTP requester separately during review and actions without approving work', async () => {
  const user = await review();
  const panel = screen.getByRole('region', { name: 'Publisher service mode' });
  await within(panel).findByText('reviewer@primary.example');
  for (const value of [
    '424242',
    'service-client-7',
    '123',
    'account-42',
    'Human Reviewer',
    'reviewer@directory.example',
  ])
    expect(within(panel).getByText(value)).toBeVisible();
  for (const key of ['permissions', 'managed', 'revocation', 'review'])
    expect(within(panel).getByText(i18n.t(`publisher:service.${key}`))).toBeVisible();
  expect(screen.getByRole('button', { name: 'Create drafts' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeDisabled();
  expect(requests.some((path) => path.endsWith('/confirm'))).toBe(false);
  await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
  expect(screen.getByRole('region', { name: 'Publisher service mode' })).toBeVisible();
});

it.each(['disabled', 'unset'] as const)(
  'truthfully discloses %s authorization without inventing requester or enabling reads',
  async (mode) => {
    caps.authorization =
      mode === 'unset'
        ? undefined
        : { ...caps.authorization!, mode: 'disabled', enabled: false, writer: null };
    plan.authorization = caps.authorization
      ? { ...caps.authorization, policy_hash: 'disabled-policy' }
      : undefined;
    caps.operations.create_or_update.available = false;
    caps.delivery_modes.direct.available = false;
    const user = await review();
    const panel = screen.getByRole('region', { name: 'Publishing authorization' });
    if (mode === 'unset') {
      expect(within(panel).getByText(/does not report its publishing authorization/)).toBeVisible();
    } else {
      expect(within(panel).getByText(/disabled or has not been reported/)).toBeVisible();
      expect(
        within(panel).getByRole('link', { name: 'Configure publishing authorization' })
      ).toHaveAttribute('href', '/settings/jobs');
    }
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    expect(await screen.findByRole('button', { name: 'Inspect remote changes' })).toBeDisabled();
    expect(requests).not.toContain('/api/user/details');
    expect(requests.some((p) => p.endsWith('/reconcile'))).toBe(false);
  }
);

it('service mode does not override a disabled server operation', async () => {
  caps.operations.create_or_update.available = false;
  const user = await review();
  await user.click(screen.getByLabelText(/I reviewed the exact/));
  await user.click(screen.getByLabelText(/I acknowledge the external/));
  await user.click(screen.getByRole('button', { name: 'Create drafts' }));
  await screen.findByText(/pub-1:/);
  await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
  expect(screen.getByRole('button', { name: i18n.t('publisher:queue') })).toBeDisabled();
});

it.each([true, false, undefined])(
  'requires explicit service read capability (%s) even if user read is unexpectedly true',
  async (available) => {
    caps.service_remote_read = available === undefined ? undefined : { available, reason: null };
    caps.user_remote_read = { available: true, reason: null };
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await screen.findByText('reviewer@primary.example');
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    const inspect = await screen.findByRole('button', { name: 'Inspect remote changes' });
    if (available === true) {
      expect(inspect).toBeEnabled();
      await user.click(inspect);
      await waitFor(() => expect(requests.some((p) => p.endsWith('/reconcile'))).toBe(true));
    } else {
      expect(inspect).toBeDisabled();
      expect(requests.some((p) => p.endsWith('/reconcile'))).toBe(false);
    }
  }
);

it('never fabricates missing service or requester identities', async () => {
  caps.authorization!.writer = null;
  profileFailure = true;
  render(<PublisherWizard onClose={vi.fn()} />);
  const panel = await screen.findByRole('region', { name: 'Publisher service mode' });
  await within(panel).findByText(/Requester details could not be loaded/);
  expect(within(panel).getAllByText('Not supplied')).toHaveLength(7);
  expect(within(panel).queryByText('Human Reviewer')).not.toBeInTheDocument();
  expect(within(panel).queryByText('424242')).not.toBeInTheDocument();
});

it.each(languages)(
  'renders the complete translated disclosure with key parity in %s',
  async (language) => {
    await i18n.changeLanguage(language);
    render(<PublisherWizard onClose={vi.fn()} />);
    const t = (key: string) => i18n.t(`publisher:service.${key}`);
    const panel = await screen.findByRole('region', { name: t('title') });
    await within(panel).findByText('reviewer@primary.example');
    for (const key of ['permissions', 'managed', 'revocation', 'review'])
      expect(within(panel).getByText(t(key))).toBeVisible();
    const english = i18n.getResourceBundle('en', 'publisher').service;
    const translated = i18n.getResourceBundle(language, 'publisher').service;
    expect(Object.keys(translated).sort()).toEqual(Object.keys(english).sort());
    for (const value of Object.values(translated))
      expect(typeof value === 'string' && value.trim().length > 0).toBe(true);
    if (language !== 'en') expect(t('permissions')).not.toBe(english.permissions);
  }
);

it('reviews planned writer and policy even when capabilities report another identity', async () => {
  plan.authorization = {
    ...plan.authorization!,
    writer: {
      principal_id: '919191',
      client_id: 'planned-client',
      workspace_id: '789',
      account_id: 'planned-account',
    },
    policy_hash: 'planned-policy-hash',
  };
  await review();
  const panel = screen.getByRole('region', { name: 'Publisher service mode' });
  for (const text of [
    '919191',
    'planned-client',
    '789',
    'planned-account',
    'planned-policy-hash',
    'Authorization recorded in this preview',
  ])
    expect(within(panel).getByText(text)).toBeVisible();
  expect(within(panel).queryByText('424242')).not.toBeInTheDocument();
  expect(within(panel).queryByText('service-client-7')).not.toBeInTheDocument();
});

it('does not substitute capability identity for a preview missing authorization', async () => {
  plan.authorization = undefined;
  await review();
  const panel = screen.getByRole('region', { name: 'Publishing authorization' });
  expect(within(panel).getByText(/does not report its publishing authorization/)).toBeVisible();
  expect(within(panel).queryByText('424242')).not.toBeInTheDocument();
});

it('a newly previewed policy hash clears standard review acknowledgments', async () => {
  const user = await review();
  await user.click(screen.getByLabelText(/I reviewed the exact/));
  await user.click(screen.getByLabelText(/I acknowledge the external/));
  expect(screen.getByRole('button', { name: 'Create drafts' })).toBeEnabled();
  plan.authorization = {
    ...plan.authorization!,
    policy_hash: 'new-policy-hash',
    writer: { ...plan.authorization!.writer!, principal_id: '919191' },
  };
  plan.plan_hash = 'new-plan-hash';
  await user.click(screen.getByRole('button', { name: 'Configure' }));
  await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
  await screen.findByText('new-policy-hash');
  expect(screen.getByLabelText(/I reviewed the exact/)).not.toBeChecked();
  expect(screen.getByLabelText(/I acknowledge the external/)).not.toBeChecked();
  expect(screen.getByRole('button', { name: 'Create drafts' })).toBeDisabled();
});

it.each(['disabled', 'false', 'unset', 'planned_disabled'] as const)(
  'cannot queue with %s authorization even when operation capabilities permit it',
  async (mode) => {
    if (mode === 'disabled') caps.authorization!.mode = 'disabled';
    if (mode === 'false') caps.authorization!.enabled = false;
    if (mode === 'unset') caps.authorization = undefined;
    if (mode === 'planned_disabled') plan.authorization!.enabled = false;
    const user = await review();
    await user.click(screen.getByLabelText(/I reviewed the exact/));
    await user.click(screen.getByLabelText(/I acknowledge the external/));
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await screen.findByText(/pub-1:/);
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    expect(screen.getByRole('button', { name: i18n.t('publisher:queue') })).toBeDisabled();
    expect(requests.some((path) => path.endsWith('/queue'))).toBe(false);
  }
);
