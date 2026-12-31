import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const toastMock = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: toastMock }) }));

import JobsSettings from './jobs-settings';

// #238: on a Databricks App the backend refuses to install or start a workflow
// without the Workspace Deployment Path, and warns when saving a new path couldn't
// redeploy an installed workflow. The Jobs screen shows both in the user's language.
const SETTINGS = {
  job_cluster_id: '',
  workspace_deployment_path: '/Workspace/Shared/ontos-workflows',
  enabled_jobs: ['data_quality_checks'],
  available_workflows: [{ id: 'data_quality_checks', name: 'Data Quality Checks' }],
};

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });

const PATH_REQUIRED = {
  detail: {
    code: 'workspace_deployment_path_required',
    message: 'English text from the server',
    params: { workflowId: 'data_quality_checks' },
  },
};

function mockFetch(handlers: { put?: () => Response; start?: () => Response; settings?: object }) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'PUT' && handlers.put) return handlers.put();
    if (url.endsWith('/start') && handlers.start) return handlers.start();
    if (url === '/api/settings') return json(handlers.settings ?? SETTINGS);
    if (url.includes('parameter-definitions')) return json([]);
    if (url.includes('statuses')) {
      return json({ data_quality_checks: { installed: true, is_running: false, supports_pause: false } });
    }
    return json({});
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

const lastToast = () => toastMock.mock.calls[toastMock.mock.calls.length - 1][0];

describe('JobsSettings - Workspace Deployment Path', () => {
  beforeEach(() => toastMock.mockClear());
  afterEach(() => vi.unstubAllGlobals());

  it('explains what the path is for', async () => {
    mockFetch({});
    render(<JobsSettings />);

    expect(await screen.findByText(/uploads each workflow's code to this folder/i)).toBeInTheDocument();
  });

  it('translates the refusal to save without the path', async () => {
    mockFetch({ put: () => json(PATH_REQUIRED, 400), settings: { ...SETTINGS, enabled_jobs: [] } });
    render(<JobsSettings />);

    await userEvent.click(await screen.findByRole('switch'));
    await userEvent.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => expect(toastMock).toHaveBeenCalled());
    expect(lastToast().variant).toBe('destructive');
    expect(lastToast().description).toMatch(/^Set the Workspace Deployment Path above before enabling or starting workflows/);
  });

  it('shows the warning when an installed workflow could not be redeployed', async () => {
    mockFetch({
      put: () => json({
        warnings: [{ code: 'workflows_not_redeployed', params: { workflows: 'data_quality_checks' }, message: 'English' }],
      }),
    });
    render(<JobsSettings />);

    const path = await screen.findByDisplayValue('/Workspace/Shared/ontos-workflows');
    await userEvent.clear(path);
    await userEvent.type(path, '/Workspace/Shared/ontos-v2');
    await userEvent.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => expect(toastMock).toHaveBeenCalled());
    expect(lastToast().description).toContain(
      'these installed workflows could not be redeployed to it: data_quality_checks',
    );
  });
});
