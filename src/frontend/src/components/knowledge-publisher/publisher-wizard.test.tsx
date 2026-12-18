import i18n from '@/i18n/config';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PublisherWizard } from './publisher-wizard';
import type {
  BatchQueueResponse,
  Capabilities,
  EntityType,
  Plan,
  PublicationConfig,
  Publication,
  SourceSnapshot,
} from './types';

const sources: SourceSnapshot[] = ['one', 'two'].map((id) => ({
  ref: { entity_type: 'asset', entity_id: id },
  name: `Table ${id}`,
  version: '1',
  attributes: { name: `Table ${id}` },
}));
const plan: Plan = {
  authorization: {
    mode: 'publisher_service',
    enabled: true,
    writer: {
      principal_id: '424242',
      client_id: 'publisher-client',
      workspace_id: '123',
      account_id: 'account-1',
    },
    requester_verification: 'authenticated_self_and_direct_bindings',
    page_access: 'managed_pages_only',
    per_user_page_acl: false,
    platform_deactivation_revokes_queued_work: false,
    policy_hash: 'policy-current',
  },
  page: { display_name: 'Reviewed title' },
  update_mask: ['display_name'],
  links: [],
  provenance: { display_name: 'asset:one.name' },
  ignored_candidates: {},
  issues: [],
  source_versions: { 'asset:one': '1' },
  config_hash: 'config-1',
  plan_hash: 'plan-1',
};
let calls: { path: string; body: Record<string, unknown> }[];
let previewPlans: Plan[];
let failSuggestion: boolean;
let staleSave: boolean;
let queueFailure: boolean;
let holdSearch: (() => void) | undefined;
let searchPending: boolean;
let verified: boolean;
let allowDestructive: boolean;
let confirmationStatus: string;
let listedStatus: string;
let currentConfig: PublicationConfig;
let adoptionAvailable: boolean;
let adoptionMisbound: boolean;
let artifactCapabilities: boolean;
let checkpoint: Publication['checkpoint'];
let resolvedPublication: Publication | undefined;
let artifactFailure: boolean;
let revisionFailure: boolean;
let partialAcknowledgment: boolean;
let batchResponse: 'mixed' | 'transport' | 'omitted';
let storedConfigs: Record<string, PublicationConfig>;
let sourceResults: SourceSnapshot[];
let templates: Capabilities['templates'];
let destination: Capabilities['destination'];
let capabilitiesPending: boolean;
let releaseCapabilities: (() => void) | undefined;
let publicationRunId: string | undefined;
let retryFailure: string | undefined;
let retryPending: boolean;
let retryNeedsConfirmation: boolean;
let releaseRetry: (() => void) | undefined;
const respond = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

beforeEach(() => {
  i18n.changeLanguage('en');
  localStorage.clear();
  revisionFailure = false;
  partialAcknowledgment = false;
  artifactCapabilities = false;
  artifactFailure = false;
  checkpoint = undefined;
  resolvedPublication = undefined;
  adoptionAvailable = false;
  adoptionMisbound = false;
  batchResponse = 'mixed';
  storedConfigs = {};
  sourceResults = sources;
  templates = [{ id: 'asset_overview', label: 'Asset overview' }, { id: 'operations' }];
  destination = undefined;
  capabilitiesPending = false;
  releaseCapabilities = undefined;
  publicationRunId = undefined;
  retryFailure = undefined;
  retryPending = false;
  retryNeedsConfirmation = false;
  releaseRetry = undefined;
  confirmationStatus = 'confirmed';
  listedStatus = 'partial';
  currentConfig = {
    preset: 'custom',
    destination: { account_id: 'account-1', domain: 'domains/domain-1' },
    sources: [sources[0].ref],
    fields: {},
    body_sections: [],
    links: [],
    grouping: 'individual',
    delivery_modes: ['direct'],
    operation: 'create_or_update',
  };
  verified = true;
  allowDestructive = false;
  calls = [];
  previewPlans = [plan];
  failSuggestion = false;
  staleSave = false;
  queueFailure = false;
  searchPending = false;
  holdSearch = undefined;
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const path = String(input).replace('/api/knowledge-publications', '');
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      calls.push({ path, body });
      if (path === '/api/user/details')
        return respond({
          user: 'Publication reviewer',
          email: 'reviewer@example.invalid',
          username: 'reviewer@directory.example',
        });
      if (path === '/capabilities') {
        if (capabilitiesPending)
          await new Promise<void>((resolve) => {
            releaseCapabilities = resolve;
          });
        return respond({
          authorization: {
            mode: 'publisher_service',
            enabled: true,
            writer: {
              principal_id: '424242',
              client_id: 'publisher-client',
              workspace_id: '123',
              account_id: 'account-1',
            },
            requester_verification: 'authenticated_self_and_direct_bindings',
            page_access: 'managed_pages_only',
            per_user_page_acl: false,
            platform_deactivation_revokes_queued_work: false,
          },
          service_remote_read: { available: true, reason: null },
          user_remote_read: { available: false, reason: null },
          destination,
          templates,
          operations: {
            create_or_update: {
              available: verified,
              reason: verified ? null : 'Destination not verified',
            },
            delete: { available: allowDestructive, reason: 'Delete requires verified API' },
            adopt: {
              available: adoptionAvailable,
              reason: adoptionAvailable ? null : 'Adoption integration pending',
            },
          },
          delivery_modes: {
            direct: { available: verified, reason: verified ? null : 'Direct writer not verified' },
            indirect: { available: artifactCapabilities, reason: 'Export unavailable' },
            manual: { available: artifactCapabilities, reason: 'Task adapter unavailable' },
          },
          workflow: { optional: true, configured: false },
          audience_warning: 'Effective external access is unknown',
          discovery: { available: false, reason: 'Discovery unavailable' },
        });
      }
      if (path.startsWith('/sources?')) {
        if (searchPending)
          await new Promise<void>((resolve) => {
            holdSearch = resolve;
          });
        return respond(sourceResults);
      }
      if (path === '/preview' || path.startsWith('/preview?'))
        return respond(previewPlans.length > 1 ? previewPlans.shift() : previewPlans[0]);
      if (path === '/suggest')
        return failSuggestion
          ? respond({ detail: 'Model timed out' }, 503)
          : respond({
              config: {
                ...body,
                fields: { display_name: { mode: 'resolve', fallback: [], value: 'AI title' } },
              },
              rationale: 'Use source identity',
              warnings: ['Review title'],
            });
      if (path === '/publications' && init?.method === 'POST') {
        currentConfig = body;
        storedConfigs[`pub-${calls.filter((c) => c.path === '/publications').length}`] = body;
        return respond({
          id: `pub-${calls.filter((c) => c.path === '/publications').length}`,
          config: body,
          plan: staleSave ? { ...plan, plan_hash: 'new-hash' } : plan,
          status: 'draft',
        });
      }
      if (path === '/batch/queue') {
        if (batchResponse === 'transport')
          return respond({ detail: 'Batch service unavailable' }, 503);
        const requested = body.items as { publication_id: string; plan_hash: string }[];
        return respond({
          items: requested.flatMap<BatchQueueResponse['items'][number]>((item, index) => {
            if (index === 1 && batchResponse === 'omitted') return [];
            return index === 1
              ? [{ publication_id: item.publication_id, error: 'Workflow approval is pending' }]
              : [
                  {
                    publication_id: item.publication_id,
                    record: {
                      id: item.publication_id,
                      config: storedConfigs[item.publication_id],
                      plan,
                      status: 'queued',
                    },
                  },
                ];
          }),
          run_id: 'batch-run-1',
        });
      }
      if (path.endsWith('/reconcile'))
        return respond([
          {
            field: 'description',
            baseline: 'Baseline text',
            local: 'Local text',
            remote: 'Fresh server value',
            status: 'inbound',
          },
        ]);
      if (path.endsWith('/resolve')) {
        const adopted = body.action === 'adopt';
        resolvedPublication = {
          id: 'pub-1',
          config: {
            ...currentConfig,
            operation: adopted ? 'adopt' : 'create_or_update',
            ...(adopted
              ? {
                  adoption_target: {
                    source: adoptionMisbound
                      ? { entity_type: 'asset', entity_id: 'unselected-source' }
                      : body.target_source,
                    field: body.target_field,
                    remote_field: body.field,
                  },
                }
              : {}),
          },
          plan: { ...plan, page: { description: 'Fresh server value' }, plan_hash: 'inbound-plan' },
          status: 'draft',
        };
        return respond(resolvedPublication);
      }
      if (path === '/publications/pub-1' && init?.method === 'PUT') {
        if (revisionFailure) return respond({ detail: 'Revision conflict' }, 409);
        currentConfig = body;
        storedConfigs['pub-1'] = body;
        return respond({
          id: 'pub-1',
          config: body,
          plan,
          status: 'draft',
          revision: 2,
          remote_name: 'pages/stable-page',
        });
      }
      if (path.endsWith('/apply-adoption'))
        return respond({
          ...(resolvedPublication || { id: 'pub-1', config: currentConfig, plan }),
          status: 'succeeded',
        });
      if (path.includes('/manifest?'))
        return artifactFailure
          ? respond({ detail: 'Manifest is stale' }, 409)
          : respond({
              media_type: 'application/json',
              filename: 'knowledge-pub-1-r1.json',
              sha256: 'manifest-sha',
              content: JSON.stringify({ plan_hash: 'plan-1', remote_applied: false }),
            });
      if (path.endsWith('/acknowledge') && partialAcknowledgment)
        return respond({
          id: 'pub-1',
          revision: 1,
          status: 'acknowledged',
          checkpoint: { modes: { manual: { status: 'acknowledged', notification_id: 'task-1' } } },
        });
      if (path === '/publications/pub-1' && !init?.method)
        return respond({
          id: 'pub-1',
          config: currentConfig,
          plan,
          status: 'acknowledged',
          checkpoint: {
            modes: {
              manual: { status: 'acknowledged', notification_id: 'task-1', remote_applied: false },
            },
          },
        });
      if (path.endsWith('/acknowledge'))
        return artifactFailure
          ? respond({ detail: 'Manual task no longer matches revision' }, 409)
          : respond({
              id: 'pub-1',
              config: currentConfig,
              plan,
              status: 'acknowledged',
              checkpoint: {
                modes: {
                  manual: {
                    status: 'acknowledged',
                    notification_id: 'task-1',
                    remote_applied: false,
                  },
                },
              },
            });
      if (path.endsWith('/confirm'))
        return respond({
          id: path.split('/')[2],
          config: resolvedPublication?.config || storedConfigs[path.split('/')[2]] || currentConfig,
          plan: resolvedPublication?.plan || plan,
          status: confirmationStatus,
        });
      if (path.endsWith('/retry')) {
        if (retryPending)
          await new Promise<void>((resolve) => {
            releaseRetry = resolve;
          });
        if (retryFailure) return respond({ detail: retryFailure }, 409);
        if (retryNeedsConfirmation) {
          listedStatus = 'failed';
          publicationRunId = undefined;
          return respond({
            id: 'pub-1',
            config: currentConfig,
            plan,
            status: 'failed',
            run_id: null,
            error_code: 'actor_reconfirmation_required',
          });
        }
        publicationRunId = 'run-new';
        return respond({
          id: 'pub-1',
          config: currentConfig,
          plan,
          status: 'queued',
          run_id: publicationRunId,
        });
      }
      if (path.endsWith('/queue'))
        return queueFailure
          ? respond({ detail: 'Workflow approval is stale' }, 409)
          : respond({
              id: path.split('/')[2],
              config: storedConfigs[path.split('/')[2]] || currentConfig,
              plan,
              status: 'queued',
            });
      if (path === '/publications')
        return respond([
          {
            id: 'pub-1',
            config: currentConfig,
            plan,
            status: listedStatus,
            run_id: publicationRunId,
            checkpoint,
            remote_name: 'pages/stable-page',
            mode_results: { direct: 'links_failed', indirect: 'exported' },
          },
        ]);
      throw new Error(`Unexpected HTTP call: ${path}`);
    })
  );
});
async function selectSources(bulk = false) {
  const user = userEvent.setup();
  render(<PublisherWizard onClose={vi.fn()} />);
  await user.click(screen.getByRole('button', { name: 'Search sources' }));
  await user.click(await screen.findByLabelText(/Table one/));
  if (bulk) await user.click(screen.getByLabelText(/Table two/));
  await user.type(screen.getByLabelText('Destination account'), 'account-1');
  await user.type(screen.getByLabelText('Destination domain'), 'domain-1');
  await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
  return user;
}
async function review() {
  const user = await selectSources();
  await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
  await screen.findByText('Resolved Page content');
  return user;
}
async function acknowledge(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByLabelText(/I reviewed the exact/));
  await user.click(screen.getByLabelText(/I acknowledge the external/));
}

describe('Knowledge Publisher HTTP user journeys', () => {
  it('explicitly resumes a queued durable intent without a run through the same queue endpoint once', async () => {
    listedStatus = 'queued';
    publicationRunId = undefined;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(
      await screen.findByRole('button', { name: 'Resume or retry reviewed publication' })
    );
    await screen.findByText('Resolved Page content');
    expect(screen.queryByRole('button', { name: 'Retry failed job' })).not.toBeInTheDocument();
    expect(calls.some((call) => /\/(queue|retry)$/.test(call.path))).toBe(false);
    expect(screen.getByRole('button', { name: 'Queue confirmed plans' })).toBeDisabled();
    await acknowledge(user);
    const queueButton = screen.getByRole('button', { name: 'Queue confirmed plans' });
    expect(queueButton).toBeEnabled();
    const originalFetch = globalThis.fetch;
    let releaseQueue!: () => void;
    const pending = new Promise<void>((resolve) => {
      releaseQueue = resolve;
    });
    let attempts = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (...args: Parameters<typeof fetch>) => {
        if (String(args[0]).endsWith('/queue')) {
          attempts++;
          await pending;
        }
        return originalFetch(...args);
      })
    );
    fireEvent.click(queueButton);
    fireEvent.click(queueButton);
    await waitFor(() => expect(attempts).toBe(1));
    expect(queueButton).toBeDisabled();
    await act(async () => {
      releaseQueue();
    });
    await screen.findByText(i18n.t('publisher:queuedNotice'));
    const queued = calls.filter((call) => call.path.endsWith('/queue'));
    expect(queued).toEqual([{ path: '/publications/pub-1/queue', body: { plan_hash: 'plan-1' } }]);
    expect(attempts).toBe(1);
    expect(calls.some((call) => call.path.endsWith('/retry'))).toBe(false);
    expect(calls.some((call) => call.path === '/batch/queue')).toBe(false);
    expect(
      calls.filter((call) => call.path === '/publications' && Object.keys(call.body).length)
    ).toHaveLength(0);
  });

  it('returns a verified legacy failed dispatch to explicit review without an automatic job', async () => {
    listedStatus = 'queued';
    publicationRunId = 'run-failed';
    retryNeedsConfirmation = true;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(await screen.findByRole('button', { name: 'Retry failed job' }));
    await screen.findByText('Resolved Page content');
    expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeDisabled();
    expect(calls.filter((call) => call.path.endsWith('/retry'))).toHaveLength(1);
    expect(calls.some((call) => /\/(confirm|queue)$/.test(call.path))).toBe(false);
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    await screen.findByText('pub-1: Confirmed');
    expect(calls.filter((call) => call.path.endsWith('/confirm'))).toHaveLength(1);
    expect(calls.some((call) => call.path.endsWith('/queue'))).toBe(false);
    expect(
      calls.filter((call) => call.path === '/publications' && Object.keys(call.body).length)
    ).toHaveLength(0);
  });
  it.each(['history', 'active'] as const)(
    'retries the exact queued publication from %s and refreshes canonical history',
    async (surface) => {
      listedStatus = 'queued';
      publicationRunId = 'run-failed';
      const user = userEvent.setup();
      render(<PublisherWizard onClose={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
      await screen.findByRole('button', { name: 'Retry failed job' });
      if (surface === 'active')
        await user.click(
          screen.getByRole('button', { name: 'Resume or retry reviewed publication' })
        );
      await user.click(screen.getByRole('button', { name: 'Retry failed job' }));
      await waitFor(() =>
        expect(calls.filter((call) => call.path === '/publications')).toHaveLength(2)
      );
      const retry = calls.filter((call) => call.path.endsWith('/retry'));
      expect(retry).toEqual([{ path: '/publications/pub-1/retry', body: { plan_hash: 'plan-1' } }]);
      const writes = vi
        .mocked(fetch)
        .mock.calls.filter(([, init]) => ['POST', 'PUT'].includes(init?.method || ''));
      expect(writes).toHaveLength(1);
      expect(writes[0][0]).toBe('/api/knowledge-publications/publications/pub-1/retry');
      expect(writes[0][1]?.method).toBe('POST');
      expect(calls.findIndex((call) => call.path.endsWith('/retry'))).toBeLessThan(
        calls.length - 1
      );
      if (surface === 'active')
        await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
      expect((await screen.findAllByText(/"run_id": "run-new"/)).length).toBeGreaterThan(0);
      expect(screen.queryByText(/pub-1 — Succeeded/)).not.toBeInTheDocument();
    }
  );
  it.each(['Run is still active', 'Plan is stale', 'Run state is unknown'])(
    'shows recoverable retry refusal without another write: %s',
    async (reason) => {
      listedStatus = 'queued';
      publicationRunId = 'run-failed';
      retryFailure = reason;
      const user = userEvent.setup();
      render(<PublisherWizard onClose={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
      await user.click(await screen.findByRole('button', { name: 'Retry failed job' }));
      expect(await screen.findByRole('alert')).toHaveTextContent(reason);
      expect(screen.getByRole('alert')).toHaveTextContent(
        'Refresh status and review the current plan'
      );
      expect(screen.getByRole('button', { name: 'Retry failed job' })).toBeEnabled();
      expect(
        vi
          .mocked(fetch)
          .mock.calls.filter(([, init]) => ['POST', 'PUT'].includes(init?.method || ''))
      ).toHaveLength(1);
      expect(calls.filter((call) => call.path === '/publications')).toHaveLength(1);
      expect(screen.getByText(/"run_id": "run-failed"/)).toBeInTheDocument();
      expect(calls.some((call) => /\/(confirm|queue)$/.test(call.path))).toBe(false);
    }
  );
  it('locks retry while the request is pending to prevent duplicate dispatches', async () => {
    listedStatus = 'queued';
    publicationRunId = 'run-failed';
    retryPending = true;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    const button = await screen.findByRole('button', { name: 'Retry failed job' });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(button).toBeDisabled();
    expect(calls.filter((call) => call.path.endsWith('/retry'))).toHaveLength(1);
    await act(async () => releaseRetry?.());
    await waitFor(() => expect(button).toBeEnabled());
    expect(calls.filter((call) => call.path.endsWith('/retry'))).toHaveLength(1);
  });
  it.each([
    ['queued', undefined],
    ['running', 'run-active'],
    ['succeeded', 'run-complete'],
  ] as const)('does not offer retry for %s with run %s', async (status, runId) => {
    listedStatus = status;
    publicationRunId = runId;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await screen.findByText(new RegExp('pub-1 —'));
    expect(screen.queryByRole('button', { name: 'Retry failed job' })).not.toBeInTheDocument();
  });
  it('keeps job retry disabled for read-only viewers', async () => {
    listedStatus = 'queued';
    publicationRunId = 'run-failed';
    const user = userEvent.setup();
    render(<PublisherWizard canWrite={false} onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    expect(await screen.findByRole('button', { name: 'Retry failed job' })).toBeDisabled();
    expect(calls.some((call) => call.path.endsWith('/retry'))).toBe(false);
  });
  it('prefills the trusted account and sole approved domain for a new draft and sends full identities', async () => {
    destination = { account_id: 'admin-account', domains: ['domains/approved'] };
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await waitFor(() =>
      expect(screen.getByLabelText('Destination account')).toHaveValue('admin-account')
    );
    const domainSelect = screen.getByRole('combobox', { name: 'Destination domain' });
    expect(domainSelect).toHaveValue('domains/approved');
    expect(screen.getByRole('option', { name: 'domains/approved' })).toHaveValue(
      'domains/approved'
    );
    await user.click(screen.getByRole('button', { name: 'Search sources' }));
    await user.click(await screen.findByLabelText(/Table one/));
    await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    expect(calls.find((call) => call.path === '/preview')!.body.destination).toEqual({
      account_id: 'admin-account',
      domain: 'domains/approved',
    });
  });
  it('requires an explicit approved domain when the administrator configured several', async () => {
    destination = { account_id: 'admin-account', domains: ['domains/one', 'domains/two'] };
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    const domainSelect = await screen.findByRole('combobox', { name: 'Destination domain' });
    expect(domainSelect).toHaveValue('');
    expect(domainSelect.querySelectorAll('option')).toHaveLength(3);
    await user.click(screen.getByRole('button', { name: 'Search sources' }));
    await user.click(await screen.findByLabelText(/Table one/));
    expect(screen.getAllByRole('button', { name: 'Configure' })[1]).toBeDisabled();
    await user.selectOptions(domainSelect, 'domains/two');
    await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    expect(calls.find((call) => call.path === '/preview')!.body.destination).toEqual({
      account_id: 'admin-account',
      domain: 'domains/two',
    });
    await user.click(screen.getByRole('button', { name: 'Sources' }));
    expect(screen.getByLabelText('Destination domain')).toHaveValue('domains/two');
  });
  it('does not overwrite typed destinations when capabilities arrive late', async () => {
    destination = { account_id: 'admin-account', domains: ['domains/approved'] };
    capabilitiesPending = true;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.type(screen.getByLabelText('Destination account'), 'typed-account');
    await user.type(screen.getByLabelText('Destination domain'), 'domains/typed');
    await act(async () => releaseCapabilities?.());
    expect(screen.getByLabelText('Destination account')).toHaveValue('typed-account');
    const select = await screen.findByRole('combobox', { name: 'Destination domain' });
    expect(select).toHaveValue('domains/typed');
    expect(screen.getByRole('option', { name: 'domains/approved' })).toBeInTheDocument();
  });
  it('preserves a deliberately cleared field while filling the other untouched field', async () => {
    destination = { account_id: 'admin-account', domains: ['domains/approved'] };
    capabilitiesPending = true;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    const accountInput = screen.getByLabelText('Destination account');
    await user.type(accountInput, 'temporary');
    await user.clear(accountInput);
    await act(async () => releaseCapabilities?.());
    expect(accountInput).toHaveValue('');
    expect(await screen.findByRole('combobox', { name: 'Destination domain' })).toHaveValue(
      'domains/approved'
    );
  });
  it.each(['revise', 'resume'] as const)(
    'keeps saved custom destinations when a late response follows history %s',
    async (action) => {
      destination = { account_id: 'admin-account', domains: ['domains/approved'] };
      capabilitiesPending = true;
      currentConfig.destination = { account_id: 'saved-account', domain: 'domains/saved-custom' };
      const user = userEvent.setup();
      render(<PublisherWizard onClose={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
      await user.click(
        await screen.findByRole('button', {
          name:
            action === 'revise'
              ? 'Review revised configuration'
              : 'Resume or retry reviewed publication',
        })
      );
      await act(async () => releaseCapabilities?.());
      await user.click(screen.getByRole('button', { name: 'Sources' }));
      expect(screen.getByLabelText('Destination account')).toHaveValue('saved-account');
      expect(screen.getByRole('combobox', { name: 'Destination domain' })).toHaveValue(
        'domains/saved-custom'
      );
      expect(screen.getByRole('option', { name: 'domains/approved' })).toBeInTheDocument();
      await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
      await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
      expect(calls.find((call) => call.path.startsWith('/preview'))!.body.destination).toEqual(
        currentConfig.destination
      );
    }
  );
  it('keeps an empty approved domain list unresolved', async () => {
    destination = { account_id: 'admin-account', domains: [] };
    render(<PublisherWizard onClose={vi.fn()} />);
    const select = await screen.findByRole('combobox', { name: 'Destination domain' });
    expect(select).toHaveValue('');
    expect(select.querySelectorAll('option')).toHaveLength(1);
  });
  it('applies a named template without sending administrator recipes or an empty section override', async () => {
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Search sources' }));
    await user.click(await screen.findByLabelText(/Table one/));
    await user.type(screen.getByLabelText('Destination account'), 'account-1');
    await user.type(screen.getByLabelText('Destination domain'), 'domain-1');
    await user.selectOptions(screen.getByLabelText('Publication template'), 'asset_overview');
    await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
    expect(screen.getByLabelText('Publication template')).toHaveValue('asset_overview');
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    const body = calls.find((call) => call.path === '/preview')!.body;
    expect(body.template_id).toBe('asset_overview');
    expect(body.fields).toEqual({});
    expect(body).not.toHaveProperty('body_sections');
    expect(body).not.toHaveProperty('knowledge_templates');
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    expect(
      calls.find((call) => call.path === '/publications' && call.body.sources)?.body.template_id
    ).toBe('asset_overview');
  });
  it('keeps field overrides while changing templates and can explicitly omit inherited sections', async () => {
    const user = await selectSources();
    await user.type(screen.getAllByLabelText(/Custom value/)[0], 'Reviewed title');
    await user.selectOptions(screen.getByLabelText('Publication template'), 'operations');
    await user.click(screen.getByLabelText('Override template body sections'));
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    const body = calls.find((call) => call.path === '/preview')!.body;
    expect(body.template_id).toBe('operations');
    expect(body.body_sections).toEqual([]);
    expect(body.fields).toMatchObject({ display_name: { value: 'Reviewed title' } });
  });
  it('can return from explicit body sections to template inheritance', async () => {
    const user = await selectSources();
    const override = screen.getByLabelText('Override template body sections');
    await user.click(override);
    await user.click(override);
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    expect(calls.find((call) => call.path === '/preview')!.body).not.toHaveProperty(
      'body_sections'
    );
  });
  it('retains a saved template on revision and binds preview to the existing publication', async () => {
    currentConfig.template_id = 'asset_overview';
    delete currentConfig.body_sections;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(await screen.findByRole('button', { name: 'Review revised configuration' }));
    expect(screen.getByLabelText('Publication template')).toHaveValue('asset_overview');
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    const preview = calls.find((call) => call.path.startsWith('/preview'))!;
    expect(preview.path).toBe('/preview?publication_id=pub-1');
    expect(preview.body.template_id).toBe('asset_overview');
    expect(preview.body).not.toHaveProperty('body_sections');
  });
  it('publishes an asset without Concepts only after reviewing exact scope and audience', async () => {
    const user = await review();
    expect(screen.getByRole('button', { name: 'Create drafts' })).toBeDisabled();
    expect(screen.getByText(/asset:one.name/)).toBeInTheDocument();
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await user.click(await screen.findByRole('button', { name: 'Confirm reviewed drafts' }));
    await user.click(await screen.findByRole('button', { name: 'Queue confirmed plans' }));
    await screen.findByText(/Queue acceptance is not publication success/);
    expect(calls.find((c) => c.path.endsWith('/confirm'))?.body).toEqual({
      plan_hash: 'plan-1',
      acknowledge_audience: true,
      reviewed_llm: true,
    });
    expect(calls.find((c) => c.path.endsWith('/queue'))?.body).toEqual({ plan_hash: 'plan-1' });
    const config = calls.find((c) => c.path === '/publications')?.body;
    expect(config?.sources).toEqual([sources[0].ref]);
    expect(JSON.stringify(config)).not.toContain('attributes');
    await user.click(screen.getByRole('button', { name: 'Refresh publication status' }));
    expect(await screen.findByText('pub-1 — Partial completion')).toBeInTheDocument();
    expect(screen.getAllByText(/links_failed/).length).toBeGreaterThan(0);
  });
  it('shows loading while HTTP is pending and permits explicit bulk merge or exclusion', async () => {
    searchPending = true;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Search sources' }));
    expect(screen.getByRole('status')).toHaveTextContent('Loading publication data');
    await act(async () => holdSearch?.());
    await user.click(await screen.findByLabelText(/Table one/));
    await user.click(screen.getByLabelText(/Table two/));
    const groupInputs = screen.getAllByLabelText('Page group');
    groupInputs.forEach((input) => fireEvent.change(input, { target: { value: 'merged' } }));
    await user.type(screen.getByLabelText('Destination account'), 'account-1');
    await user.type(screen.getByLabelText('Destination domain'), 'domain-1');
    await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    expect(
      await screen.findByText('2 selected sources → 1 Pages; 1 plans without blocking issues.')
    ).toBeInTheDocument();
    expect(calls.find((c) => c.path === '/preview')?.body.sources).toEqual(
      sources.map((s) => s.ref)
    );
    expect(screen.queryByText('Loading publication data…')).not.toBeInTheDocument();
  });
  it('requires a human decision on AI proposals and keeps manual edits after model failure', async () => {
    const user = await selectSources();
    await user.type(screen.getAllByLabelText(/Custom value/)[0], 'Manual title');
    failSuggestion = true;
    await user.click(screen.getByRole('button', { name: 'Propose with AI' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Model timed out');
    expect(screen.getAllByLabelText(/Custom value/)[0]).toHaveValue('Manual title');
    failSuggestion = false;
    await user.click(screen.getByRole('button', { name: 'Propose with AI' }));
    expect(await screen.findByRole('region', { name: 'Review AI proposal' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Generate exact preview' })).toBeDisabled();
    expect(calls.some((c) => c.path === '/publications')).toBe(false);
    await user.click(screen.getByRole('button', { name: 'Apply reviewed proposal' }));
    expect(screen.getAllByLabelText(/Custom value/)[0]).toHaveValue('AI title');
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    expect(calls.find((c) => c.path === '/preview')?.body.fields).toEqual({
      display_name: { mode: 'resolve', fallback: [], value: 'AI title' },
    });
  });
  it('prevents confirmation when persistence returns a different immutable plan', async () => {
    staleSave = true;
    const user = await review();
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The saved plan changed');
    expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeDisabled();
    expect(calls.some((c) => c.path.endsWith('/confirm'))).toBe(false);
  });
  it('blocks invalid plans and reports configured workflow failures without success', async () => {
    previewPlans = [
      {
        ...plan,
        issues: [
          {
            code: 'owner_required',
            field: 'owner_ids',
            message: 'Owner is unresolved',
            blocking: true,
          },
        ],
      },
    ];
    const user = await review();
    await acknowledge(user);
    expect(screen.getByRole('alert')).toHaveTextContent('Owner is unresolved');
    expect(screen.getByRole('button', { name: 'Create drafts' })).toBeDisabled();
    expect(calls.some((c) => c.path === '/publications')).toBe(false);
  });
  it('preserves queue errors as per-item exceptions and allows returning to review', async () => {
    queueFailure = true;
    const user = await review();
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('Workflow approval is stale')
    );
    expect(screen.queryByText('pub-1 — Succeeded')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Review and confirm' }));
    expect(screen.getByRole('button', { name: 'Queue confirmed plans' })).toBeEnabled();
  });
  it('keeps queue disabled when destination capabilities have not been verified', async () => {
    verified = false;
    const user = await review();
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    expect(screen.getByRole('button', { name: 'Queue confirmed plans' })).toBeDisabled();
    expect(screen.getAllByText(/Destination not verified/).length).toBeGreaterThan(0);
    expect(calls.some((c) => c.path.endsWith('/queue'))).toBe(false);
  });
  it('edits bounded relations, body placement and link asset scope in the actual preview request', async () => {
    const user = await selectSources();
    await user.click(screen.getByRole('button', { name: 'Add bounded relation rule' }));
    fireEvent.change(screen.getByLabelText('Maximum relation depth (1–10)'), {
      target: { value: '3' },
    });
    fireEvent.change(screen.getByLabelText('Maximum related items (1–1000)'), {
      target: { value: '17' },
    });
    await user.click(screen.getByRole('button', { name: 'Add body section' }));
    await user.type(screen.getByLabelText('Section heading'), 'Quality');
    await user.type(screen.getByLabelText('Custom section text'), 'Reviewed quality notes');
    await user.click(screen.getByRole('button', { name: 'Add link' }));
    await user.type(
      screen.getByLabelText('Stable target identity or HTTPS URL'),
      'https://example.org/source'
    );
    await user.type(screen.getByLabelText('Asset scope ID (when required)'), 'scope-1');
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    const config = calls.find((c) => c.path === '/preview')?.body;
    expect(config?.relation_rules).toEqual([
      { predicates: ['skos:related'], depth: 3, max_items: 17, missing: 'omit' },
    ]);
    expect(config?.links).toEqual([
      {
        category: 'RELATED_ASSETS',
        target_type: 'external_url',
        target: 'https://example.org/source',
        asset_scope_id: 'scope-1',
      },
    ]);
    expect(config?.body_sections).toEqual([
      {
        title: 'Quality',
        rule: { mode: 'resolve', fallback: [], value: 'Reviewed quality notes' },
      },
    ]);
  });
  it('requires a separate deletion acknowledgment for the exact reviewed scope', async () => {
    allowDestructive = true;
    const user = await selectSources();
    await user.selectOptions(screen.getByLabelText('Publication operation'), 'delete');
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    await acknowledge(user);
    expect(screen.getByRole('button', { name: 'Create drafts' })).toBeDisabled();
    await user.click(screen.getByLabelText(/I explicitly authorize the reviewed unlink/));
    expect(screen.getByRole('button', { name: 'Create drafts' })).toBeEnabled();
    expect(calls.find((c) => c.path === '/preview')?.body.operation).toBe('delete');
  });
  it('opens durable status without requiring a new publication selection', async () => {
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    expect(await screen.findByText('pub-1 — Partial completion')).toBeInTheDocument();
    expect(calls.some((c) => c.path === '/preview')).toBe(false);
  });
  it('refreshes an awaiting workflow into the active item and queues the same reviewed revision', async () => {
    confirmationStatus = 'awaiting_approval';
    listedStatus = 'confirmed';
    const user = await review();
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    expect(await screen.findByText('pub-1: Waiting for approval')).toBeInTheDocument();
    queueFailure = true;
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    await screen.findByRole('alert');
    await user.click(screen.getByRole('button', { name: 'Review and confirm' }));
    queueFailure = false;
    await user.click(screen.getByRole('button', { name: 'Refresh publication status' }));
    expect(await screen.findByText('pub-1: Confirmed')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(calls.filter((c) => c.path === '/publications/pub-1/queue')).toHaveLength(2);
    expect(calls.filter((c) => c.path === '/publications' && c.body.sources)).toHaveLength(1);
  });
  it('resumes failed history with its original record and retries without creating another draft', async () => {
    listedStatus = 'failed';
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(
      await screen.findByRole('button', { name: 'Resume or retry reviewed publication' })
    );
    expect(screen.getByRole('button', { name: 'Queue confirmed plans' })).toBeDisabled();
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(calls.find((c) => c.path === '/publications/pub-1/queue')?.body).toEqual({
      plan_hash: 'plan-1',
    });
    expect(calls.some((c) => c.path === '/publications' && c.body.sources)).toBe(false);
  });
  it.each(['rejected', 'stale'])('does not queue %s history', async (status) => {
    listedStatus = status;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(
      await screen.findByRole('button', { name: 'Resume or retry reviewed publication' })
    );
    await acknowledge(user);
    expect(screen.getByRole('button', { name: 'Queue confirmed plans' })).toBeDisabled();
  });
  it('saves only confirmed references and restores them without reusing publication approval', async () => {
    const user = userEvent.setup();
    const rendered = render(<PublisherWizard initialSource={sources[0].ref} onClose={vi.fn()} />);
    await user.type(screen.getByLabelText('Selection name'), 'Asset selection');
    expect(
      screen.getByRole('button', { name: 'Save confirmed reference selection' })
    ).toBeDisabled();
    await user.click(screen.getByLabelText(/I reviewed these exact references/));
    await user.click(screen.getByRole('button', { name: 'Save confirmed reference selection' }));
    const stored = localStorage.getItem('ontos:knowledge-publisher:source-scopes:v1');
    expect(JSON.parse(stored!)).toEqual([{ name: 'Asset selection', refs: [sources[0].ref] }]);
    rendered.unmount();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.selectOptions(
      screen.getByLabelText('Saved source selections (this browser)', { selector: 'select' }),
      '0'
    );
    expect(screen.getByRole('button', { name: 'Restore reviewed references' })).toBeDisabled();
    await user.click(screen.getByLabelText(/I reviewed these exact references/));
    await user.click(screen.getByRole('button', { name: 'Restore reviewed references' }));
    expect(screen.getByText('Selected sources: 1')).toBeInTheDocument();
    expect(calls.some((c) => c.path.endsWith('/confirm') || c.path.endsWith('/queue'))).toBe(false);
  });
  it.each(['de', 'es', 'fr', 'it', 'ja', 'nl', 'pt'])(
    'renders translated audience and acknowledgment copy in %s',
    async (locale) => {
      await i18n.changeLanguage(locale);
      const t = i18n.getFixedT(locale, 'publisher');
      const user = userEvent.setup();
      render(<PublisherWizard initialSource={sources[0].ref} onClose={vi.fn()} />);
      await user.type(screen.getByLabelText(t('account')), 'account-1');
      await user.type(screen.getByLabelText(t('domain')), 'domains/domain-1');
      await user.click(screen.getAllByRole('button', { name: t('configure') })[1]);
      await user.click(screen.getByRole('button', { name: t('preview') }));
      expect(await screen.findByText(t('audienceWarning'))).toBeInTheDocument();
      expect(screen.getByLabelText(t('scopeAck'))).toBeInTheDocument();
      expect(screen.getByLabelText(t('audienceAck'))).toBeInTheDocument();
      expect(
        screen.queryByText(i18n.getFixedT('en', 'publisher')('audienceWarning'))
      ).not.toBeInTheDocument();
      await i18n.changeLanguage('en');
    }
  );
  it('queues bulk items in one batch request, keeps mixed failures confirmed, and retries only the remaining item', async () => {
    const user = await selectSources(true);
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Workflow approval is pending');
    expect(screen.getByText('Batch job run: batch-run-1')).toBeInTheDocument();
    expect(calls.filter((c) => c.path === '/batch/queue')).toEqual([
      {
        path: '/batch/queue',
        body: {
          items: [
            { publication_id: 'pub-1', plan_hash: 'plan-1' },
            { publication_id: 'pub-2', plan_hash: 'plan-1' },
          ],
        },
      },
    ]);
    expect(calls.filter((c) => /^\/publications\/[^/]+\/queue$/.test(c.path))).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: 'Review and confirm' }));
    expect(screen.getByText('pub-1: Queued')).toBeInTheDocument();
    expect(screen.getByText('pub-2: Confirmed')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(
      calls.filter((c) => /^\/publications\/[^/]+\/queue$/.test(c.path)).map((c) => c.path)
    ).toEqual(['/publications/pub-2/queue']);
  });
  it.each(['transport', 'omitted'] as const)(
    'never falls back to per-publication queue requests for %s batch responses',
    async (mode) => {
      batchResponse = mode;
      const user = await selectSources(true);
      await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
      await acknowledge(user);
      await user.click(screen.getByRole('button', { name: 'Create drafts' }));
      await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
      await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
      await screen.findAllByRole('alert');
      expect(calls.filter((c) => c.path === '/batch/queue')).toHaveLength(1);
      expect(calls.filter((c) => /^\/publications\/[^/]+\/queue$/.test(c.path))).toHaveLength(0);
      await user.click(screen.getByRole('button', { name: 'Review and confirm' }));
      expect(screen.getByText('pub-2: Confirmed')).toBeInTheDocument();
    }
  );
  it('blocks 101 queue candidates, then sends exactly one 100-item job after explicit exclusion', async () => {
    sourceResults = Array.from({ length: 101 }, (_, index) => ({
      ...sources[0],
      ref: { entity_type: 'asset' as const, entity_id: `bulk-${index}` },
      name: `Table bulk-${index}`,
    }));
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Search sources' }));
    const sourceChecks = screen
      .getAllByRole('checkbox')
      .filter((input) => input.closest('label')?.textContent?.includes('Table bulk-'));
    expect(sourceChecks).toHaveLength(101);
    for (const input of sourceChecks) fireEvent.click(input);
    await user.type(screen.getByLabelText('Destination account'), 'account-1');
    await user.type(screen.getByLabelText('Destination domain'), 'domains/domain-1');
    await user.click(screen.getAllByRole('button', { name: 'Configure' })[1]);
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Queue at most 100');
    expect(calls.filter((c) => c.path.endsWith('/queue'))).toHaveLength(0);
    await user.click(screen.getAllByRole('button', { name: 'Exclude' })[0]);
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(calls.filter((c) => c.path === '/batch/queue')).toHaveLength(1);
    expect(calls.find((c) => c.path === '/batch/queue')?.body.items).toHaveLength(100);
    expect(calls.filter((c) => /^\/publications\/[^/]+\/queue$/.test(c.path))).toHaveLength(0);
  }, 20000);
  it.each<[EntityType, string]>([
    ['asset', 'description'],
    ['ontology_concept', 'definition'],
    ['data_product', 'description.purpose'],
    ['data_product', 'description.usage'],
    ['data_product', 'description.limitations'],
    ['data_contract', 'description_purpose'],
    ['data_contract', 'description_usage'],
    ['data_contract', 'description_limitations'],
  ])(
    'reviews inbound adoption into %s %s and submits only a selected source',
    async (type, field) => {
      adoptionAvailable = true;
      currentConfig.sources = [{ entity_type: type, entity_id: 'selected-source' }];
      const user = userEvent.setup();
      render(<PublisherWizard onClose={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
      await user.click(await screen.findByRole('button', { name: 'Inspect remote changes' }));
      const adopt = await screen.findByRole('button', {
        name: 'Propose adopting into selected Ontos field',
      });
      expect(adopt).toBeDisabled();
      const sourceSelect = screen.getByLabelText('Target Ontos source');
      expect(sourceSelect.querySelectorAll('option')).toHaveLength(2);
      await user.selectOptions(sourceSelect, `${type}:selected-source`);
      expect(adopt).toBeDisabled();
      await user.selectOptions(screen.getByLabelText('Target entity field'), field);
      await user.click(adopt);
      expect(
        await screen.findByText('Review named inbound target and server-read value')
      ).toBeInTheDocument();
      expect(calls.find((call) => call.path.endsWith('/resolve'))?.body).toEqual({
        field: 'description',
        action: 'adopt',
        target_source: { entity_type: type, entity_id: 'selected-source' },
        target_field: field,
      });
      expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeDisabled();
      expect(
        calls.some((call) => call.path.endsWith('/confirm') || call.path.endsWith('/queue'))
      ).toBe(false);
      await acknowledge(user);
      await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
      expect(calls.find((call) => call.path.endsWith('/confirm'))?.body).toEqual({
        plan_hash: 'inbound-plan',
        acknowledge_audience: true,
        reviewed_llm: true,
      });
      await user.click(
        screen.getByRole('button', { name: 'Apply reviewed adoptions / queue publications' })
      );
      expect(calls.find((call) => call.path.endsWith('/apply-adoption'))?.body).toEqual({
        plan_hash: 'inbound-plan',
      });
      expect(calls.some((call) => call.path.endsWith('/queue'))).toBe(false);
    }
  );
  it('keeps unverified entity adoption disabled while allowing a distinct publication override', async () => {
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(await screen.findByRole('button', { name: 'Inspect remote changes' }));
    await user.selectOptions(screen.getByLabelText('Target Ontos source'), 'asset:one');
    await user.selectOptions(screen.getByLabelText('Target entity field'), 'description');
    expect(
      screen.getByRole('button', { name: 'Propose adopting into selected Ontos field' })
    ).toBeDisabled();
    expect(calls.some((call) => call.path.endsWith('/resolve'))).toBe(false);
    await user.click(screen.getByRole('button', { name: 'Keep external value' }));
    expect(calls.find((call) => call.path.endsWith('/resolve'))?.body).toEqual({
      field: 'description',
      action: 'keep_external',
    });
    expect(
      screen.queryByText('Review named inbound target and server-read value')
    ).not.toBeInTheDocument();
  });
  it('refuses an adoption draft whose server-bound target differs from the explicit selection', async () => {
    adoptionAvailable = true;
    adoptionMisbound = true;
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(await screen.findByRole('button', { name: 'Inspect remote changes' }));
    await user.selectOptions(screen.getByLabelText('Target Ontos source'), 'asset:one');
    await user.selectOptions(screen.getByLabelText('Target entity field'), 'description');
    await user.click(
      screen.getByRole('button', { name: 'Propose adopting into selected Ontos field' })
    );
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The server returned an invalid publication response'
    );
    expect(
      screen.queryByText('Review named inbound target and server-read value')
    ).not.toBeInTheDocument();
    expect(
      calls.some((call) => call.path.endsWith('/confirm') || call.path.endsWith('/queue'))
    ).toBe(false);
  });
  it('downloads the server manifest for the exact plan without claiming remote publication', async () => {
    artifactCapabilities = true;
    listedStatus = 'exported';
    currentConfig.delivery_modes = ['indirect'];
    checkpoint = { modes: { indirect: { status: 'exported', remote_applied: false } } };
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(await screen.findByRole('button', { name: 'Prepare manifest download' }));
    const link = await screen.findByRole('link', { name: 'Download knowledge-pub-1-r1.json' });
    expect(link).toHaveAttribute('download', 'knowledge-pub-1-r1.json');
    const content = decodeURIComponent(link.getAttribute('href')!.split(',')[1]);
    expect(JSON.parse(content)).toEqual({ plan_hash: 'plan-1', remote_applied: false });
    expect(
      calls.some((call) => call.path === '/publications/pub-1/manifest?plan_hash=plan-1')
    ).toBe(true);
    expect(screen.getByText(/A manifest is a versioned export, not evidence/)).toBeInTheDocument();
    expect(
      calls.some((call) => call.path.endsWith('/queue') || call.path.endsWith('/acknowledge'))
    ).toBe(false);
  });
  it.each([false, true])(
    'acknowledges only the durable task after explicit operator attestation (partial response: %s)',
    async (partial) => {
      partialAcknowledgment = partial;
      artifactCapabilities = true;
      listedStatus = 'awaiting_ack';
      currentConfig.delivery_modes = ['manual'];
      checkpoint = {
        modes: {
          manual: { status: 'awaiting_ack', notification_id: 'task-1', remote_applied: false },
        },
      };
      const user = userEvent.setup();
      render(<PublisherWizard onClose={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
      const button = await screen.findByRole('button', {
        name: 'Acknowledge reviewed manual task',
      });
      expect(button).toBeDisabled();
      expect(screen.getByText(/Manual task: task-1/)).toBeInTheDocument();
      await user.click(screen.getByLabelText(/I reviewed this exact plan and durable task/));
      await user.click(button);
      expect(await screen.findByRole('status')).toHaveTextContent('Operator attestation recorded');
      expect(calls.find((call) => call.path.endsWith('/acknowledge'))?.body).toEqual({
        plan_hash: 'plan-1',
        notification_id: 'task-1',
      });
      expect(screen.getByText('pub-1 — Operator acknowledged')).toBeInTheDocument();
      expect(screen.queryByText('pub-1 — Succeeded')).not.toBeInTheDocument();
    }
  );
  it('does not invent a manual task ID when progress is missing', async () => {
    artifactCapabilities = true;
    listedStatus = 'awaiting_ack';
    currentConfig.delivery_modes = ['manual'];
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    expect(
      await screen.findByText(/The durable manual task ID is unavailable/)
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Acknowledge reviewed manual task' })
    ).not.toBeInTheDocument();
    expect(calls.some((call) => call.path.endsWith('/acknowledge'))).toBe(false);
  });
  it('surfaces artifact refusals without offering a stale download', async () => {
    artifactCapabilities = true;
    artifactFailure = true;
    listedStatus = 'exported';
    currentConfig.delivery_modes = ['indirect'];
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(await screen.findByRole('button', { name: 'Prepare manifest download' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Manifest is stale');
    expect(screen.queryByRole('link', { name: /Download knowledge/ })).not.toBeInTheDocument();
  });
  it.each(['create_or_update', 'unpublish', 'delete'] as const)(
    'saves an existing Page %s revision by PUT and never creates a replacement publication',
    async (operation) => {
      allowDestructive = true;
      listedStatus = 'succeeded';
      currentConfig.operation = operation;
      const user = userEvent.setup();
      render(<PublisherWizard onClose={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
      await user.click(await screen.findByRole('button', { name: 'Review revised configuration' }));
      const modeSelects = screen.getAllByLabelText('Field operation');
      await user.selectOptions(modeSelects[0], 'resolve');
      await user.type(screen.getAllByLabelText(/Custom value/)[0], 'Revised existing Page');
      await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
      await acknowledge(user);
      if (operation === 'delete')
        await user.click(screen.getByLabelText(/I explicitly authorize the reviewed unlink/));
      expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeDisabled();
      await user.click(screen.getByRole('button', { name: 'Save reviewed revisions' }));
      expect(
        calls.find((call) => call.path === '/publications/pub-1' && call.body.fields)?.body
      ).toMatchObject({ operation });
      expect(fetch).toHaveBeenCalledWith(
        '/api/knowledge-publications/publications/pub-1',
        expect.objectContaining({ method: 'PUT' })
      );
      expect(calls.some((call) => call.path === '/publications' && call.body.sources)).toBe(false);
      await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
      expect(calls.find((call) => call.path.endsWith('/confirm'))?.path).toBe(
        '/publications/pub-1/confirm'
      );
    }
  );
  it('never falls back to POST or confirms an unsaved existing revision after PUT refusal', async () => {
    revisionFailure = true;
    listedStatus = 'succeeded';
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(await screen.findByRole('button', { name: 'Review revised configuration' }));
    await user.click(screen.getByRole('button', { name: 'Generate exact preview' }));
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Save reviewed revisions' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Revision conflict');
    expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeDisabled();
    expect(calls.some((call) => call.path === '/publications' && call.body.sources)).toBe(false);
    expect(calls.some((call) => call.path.endsWith('/confirm'))).toBe(false);
    expect(fetch).toHaveBeenCalledWith(
      '/api/knowledge-publications/publications/pub-1',
      expect.objectContaining({ method: 'PUT' })
    );
  });
  it('refreshes Page-create/link-failure progress and retries the same partial publication without creating a new row', async () => {
    const user = await review();
    await acknowledge(user);
    await user.click(screen.getByRole('button', { name: 'Create drafts' }));
    await user.click(screen.getByRole('button', { name: 'Confirm reviewed drafts' }));
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    await screen.findByText(/Queue acceptance is not publication success/);
    listedStatus = 'partial';
    checkpoint = {
      page: { name: 'pages/stable-page' },
      links: {},
      modes: { direct: { status: 'partial', remote_applied: true } },
      error_code: 'link_create_failed',
    };
    await user.click(screen.getByRole('button', { name: 'Refresh publication status' }));
    expect(await screen.findByText('pub-1 — Partial completion')).toBeInTheDocument();
    expect(screen.getAllByText(/link_create_failed/).length).toBeGreaterThan(0);
    await user.click(screen.getByRole('button', { name: 'Review and confirm' }));
    expect(screen.getByText('pub-1: Partial completion')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Queue confirmed plans' })).toBeEnabled();
    const draftsBeforeRetry = calls.filter(
      (call) => call.path === '/publications' && call.body.sources
    ).length;
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(
      calls.filter((call) => call.path === '/publications/pub-1/queue').map((call) => call.body)
    ).toEqual([{ plan_hash: 'plan-1' }, { plan_hash: 'plan-1' }]);
    expect(draftsBeforeRetry).toBe(1);
    expect(calls.filter((call) => call.path === '/publications' && call.body.sources)).toHaveLength(
      draftsBeforeRetry
    );
    expect(calls.some((call) => call.path === '/batch/queue')).toBe(false);
    expect(vi.mocked(fetch).mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(false);
  });
  it('resumes a persisted partial publication and requeues its reviewed revision without a new draft', async () => {
    listedStatus = 'partial';
    checkpoint = { page: { name: 'pages/stable-page' }, modes: { direct: { status: 'partial' } } };
    const user = userEvent.setup();
    render(<PublisherWizard onClose={vi.fn()} />);
    await user.click(screen.getByRole('button', { name: 'Status and exceptions' }));
    await user.click(
      await screen.findByRole('button', { name: 'Resume or retry reviewed publication' })
    );
    expect(screen.getByRole('button', { name: 'Queue confirmed plans' })).toBeDisabled();
    await acknowledge(user);
    expect(screen.getByRole('button', { name: 'Confirm reviewed drafts' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Queue confirmed plans' }));
    expect(calls.find((call) => call.path === '/publications/pub-1/queue')?.body).toEqual({
      plan_hash: 'plan-1',
    });
    expect(calls.some((call) => call.path === '/publications' && call.body.sources)).toBe(false);
  });
});
