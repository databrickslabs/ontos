import i18n from '@/i18n/config';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PublisherWizard } from './publisher-wizard';
import type { Plan, Publication, PublicationConfig } from './types';

let record: Publication;
let policyEnabled: boolean | undefined;
let serverPlan: Plan;
let requests: { path: string; method: string; body: Record<string, unknown> }[];
const languages = ['en', 'nl', 'de', 'fr', 'es', 'it', 'ja', 'pt'] as const;
const text = (key: string) => i18n.t(`publisher:${key}`);
const reply = (data: unknown) =>
  new Response(JSON.stringify(data), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });

beforeEach(async () => {
  await i18n.changeLanguage('en');
  localStorage.clear();
  requests = [];
  policyEnabled = true;
  const config: PublicationConfig = {
    preset: 'custom',
    destination: { account_id: 'account', domain: 'domains/operations' },
    sources: [{ entity_type: 'asset', entity_id: 'one' }],
    grouping: 'individual',
    operation: 'create_or_update',
    delivery_modes: ['direct'],
    links: [],
    fields: { description: { mode: 'resolve', fallback: [], value: 'After review' } },
  };
  serverPlan = {
    page: { description: 'After review' },
    update_mask: ['description'],
    links: [],
    provenance: {},
    ignored_candidates: {},
    issues: [],
    source_versions: { 'asset:one': '1' },
    plan_hash: 'reviewed-update-hash',
    config_hash: 'update-config-hash',
    remote_update: {
      remote_name: 'pages/owned-page',
      baseline: { description: null },
      patch: { description: 'After review' },
      update_mask: ['description'],
      diff: [{ field: 'description', before: null, after: 'After review', changed: true }],
      concurrency: 'reviewed_nonatomic',
    },
  };
  record = {
    id: 'pub-1',
    revision: 1,
    config,
    plan: serverPlan,
    status: 'draft',
    remote_name: 'pages/owned-page',
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const path = String(input).replace('/api/knowledge-publications', '');
      const method = init?.method || 'GET';
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      requests.push({ path, method, body });
      if (path === '/capabilities')
        return reply({
          operations: {
            create_or_update: { available: true, reason: null },
            unpublish: { available: false, reason: null },
            unlink: { available: false, reason: null },
            delete: { available: false, reason: null },
            adopt: { available: false, reason: null },
          },
          delivery_modes: {
            direct: { available: true, reason: null },
            indirect: { available: false, reason: null },
            manual: { available: false, reason: null },
          },
          update_policy:
            policyEnabled === undefined
              ? undefined
              : {
                  enabled: policyEnabled,
                  kind: 'reviewed_nonatomic',
                  atomic: false,
                  requires_human_confirmation: true,
                },
          workflow: { optional: true, configured: false },
          discovery: { available: false, reason: null },
          audience_warning: '',
        });
      if (path === '/publications' && method === 'GET') return reply([record]);
      if (path.startsWith('/preview')) return reply(serverPlan);
      if (path === `/publications/${record.id}` && method === 'PUT') {
        record = {
          ...record,
          revision: (record.revision || 0) + 1,
          config: body as PublicationConfig,
          plan: serverPlan,
          status: 'draft',
        };
        return reply(record);
      }
      if (path.endsWith('/confirm')) {
        record = { ...record, status: 'confirmed' };
        return reply(record);
      }
      throw new Error(`Unexpected HTTP call ${method} ${path}`);
    })
  );
});

async function openReview() {
  const user = userEvent.setup();
  render(<PublisherWizard onClose={vi.fn()} />);
  await user.click(screen.getByRole('button', { name: text('results') }));
  await user.click(await screen.findByRole('button', { name: text('resume') }));
  return user;
}
async function acknowledgeBase(user: ReturnType<typeof userEvent.setup>) {
  for (const label of ['scopeAck', 'audienceAck']) {
    const checkbox = screen.getByRole('checkbox', { name: text(label) });
    if (!(checkbox as HTMLInputElement).checked) await user.click(checkbox);
  }
}
const updateAck = () => screen.getByRole('checkbox', { name: text('updates.ack') });
const confirmButton = () => screen.getByRole('button', { name: text('confirm') });

describe('Reviewed non-atomic Page updates over HTTP', () => {
  it('shows the exact owned diff and requires a separate acknowledgement before update confirmation', async () => {
    const user = await openReview();
    const review = screen.getByRole('region', { name: text('updates.title') });
    expect(within(review).getByText('pages/owned-page')).toBeInTheDocument();
    expect(within(review).getByText('null')).toBeInTheDocument();
    expect(within(review).getByText('"After review"')).toBeInTheDocument();
    expect(within(review).getByRole('table')).toHaveAccessibleName(text('updates.diff'));
    expect(within(review).getByText(text('updates.race'))).toBeInTheDocument();
    expect(screen.getByText(text('workflow'))).toBeInTheDocument();
    await acknowledgeBase(user);
    expect(confirmButton()).toBeDisabled();
    await user.click(confirmButton());
    expect(requests.some((r) => r.path.endsWith('/confirm'))).toBe(false);
    await user.click(updateAck());
    expect(confirmButton()).toBeEnabled();
    await user.click(confirmButton());
    expect(requests.find((r) => r.path.endsWith('/confirm'))?.body).toEqual({
      plan_hash: 'reviewed-update-hash',
      acknowledge_audience: true,
      reviewed_llm: true,
      acknowledge_nonatomic_update: true,
    });
  });

  it.each([false, undefined])(
    'blocks update confirmation when administrator policy is %s',
    async (enabled) => {
      policyEnabled = enabled;
      const user = await openReview();
      await acknowledgeBase(user);
      expect(updateAck()).toBeDisabled();
      expect(confirmButton()).toBeDisabled();
      expect(screen.getByRole('alert')).toHaveTextContent(text('updates.policyDisabled'));
      expect(requests.some((r) => r.path.endsWith('/confirm'))).toBe(false);
    }
  );

  it('does not add update acknowledgement or restrict a create when update policy is disabled', async () => {
    policyEnabled = false;
    delete serverPlan.remote_update;
    record.remote_name = null;
    const user = await openReview();
    await acknowledgeBase(user);
    expect(screen.queryByRole('checkbox', { name: text('updates.ack') })).not.toBeInTheDocument();
    expect(confirmButton()).toBeEnabled();
    await user.click(confirmButton());
    expect(requests.find((r) => r.path.endsWith('/confirm'))?.body).toEqual({
      plan_hash: serverPlan.plan_hash,
      acknowledge_audience: true,
      reviewed_llm: true,
    });
  });

  it.each(['revision', 'plan_hash', 'config', 'id'] as const)(
    'resets acknowledgement on changed %s',
    async (change) => {
      const user = await openReview();
      await acknowledgeBase(user);
      await user.click(updateAck());
      expect(confirmButton()).toBeEnabled();
      if (change === 'revision') record = { ...record, revision: 2 };
      if (change === 'plan_hash')
        record = { ...record, plan: { ...record.plan, plan_hash: 'new-reviewed-hash' } };
      if (change === 'config')
        record = { ...record, config: { ...record.config, preset: 'product' } };
      if (change === 'id') {
        record = { ...record, id: 'pub-2' };
        await user.click(screen.getByRole('button', { name: text('results') }));
        await user.click(await screen.findByRole('button', { name: text('resume') }));
      } else await user.click(screen.getByRole('button', { name: text('refresh') }));
      await waitFor(() => expect(updateAck()).not.toBeChecked());
      await acknowledgeBase(user);
      expect(confirmButton()).toBeDisabled();
      expect(requests.some((r) => r.path.endsWith('/confirm'))).toBe(false);
    }
  );

  it('resets acknowledgement after editing configuration, previewing and saving a new revision', async () => {
    const user = await openReview();
    await acknowledgeBase(user);
    await user.click(updateAck());
    await user.click(screen.getByRole('button', { name: text('configure') }));
    const advanced = screen.getByLabelText(text('advancedConfig'));
    fireEvent.blur(advanced, {
      target: { value: JSON.stringify({ ...record.config, preset: 'product' }) },
    });
    serverPlan = { ...serverPlan, plan_hash: 'edited-preview-hash', config_hash: 'edited-config' };
    await user.click(screen.getByRole('button', { name: text('preview') }));
    expect(updateAck()).not.toBeChecked();
    expect(updateAck()).toBeDisabled();
    await acknowledgeBase(user);
    await user.click(screen.getByRole('button', { name: text('saveRevisions') }));
    expect(updateAck()).not.toBeChecked();
    expect(confirmButton()).toBeDisabled();
    await user.click(updateAck());
    await user.click(confirmButton());
    expect(requests.find((r) => r.path.endsWith('/confirm'))?.body).toMatchObject({
      plan_hash: 'edited-preview-hash',
      acknowledge_nonatomic_update: true,
    });
    expect(record.revision).toBe(2);
  });

  it('does not accept update acknowledgement without a saved revision identity', async () => {
    delete record.revision;
    const user = await openReview();
    await acknowledgeBase(user);
    expect(updateAck()).toBeDisabled();
    expect(confirmButton()).toBeDisabled();
  });

  it.each(languages)('renders update review, risk and acknowledgement in %s', async (language) => {
    await i18n.changeLanguage(language);
    const user = await openReview();
    const panel = screen.getByRole('region', { name: text('updates.title') });
    expect(within(panel).getByText(text('updates.race'))).toBeInTheDocument();
    expect(within(panel).getByRole('table')).toHaveAccessibleName(text('updates.diff'));
    expect(updateAck()).toHaveAccessibleName(text('updates.ack'));
    expect(panel.textContent).not.toContain('publisher:updates');
    await acknowledgeBase(user);
    expect(confirmButton()).toBeDisabled();
    await user.click(updateAck());
    expect(confirmButton()).toBeEnabled();
  });
});

it('supplies every update-review message in all eight locale bundles', () => {
  const reference = i18n.getResourceBundle('en', 'publisher').updates;
  for (const language of languages) {
    const messages = i18n.getResourceBundle(language, 'publisher').updates;
    expect(Object.keys(messages).sort()).toEqual(Object.keys(reference).sort());
    expect(
      Object.values(messages).every((value) => typeof value === 'string' && value.trim())
    ).toBe(true);
  }
});
