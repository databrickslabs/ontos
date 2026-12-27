import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const toastMock = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: toastMock }) }));

import JobsSettings from './jobs-settings';

// #1239: a workflow Ontos no longer ships (Data Product Sync) can still be
// installed. The Jobs screen doesn't list it among the workflows, so it says so
// and removes its job on request.
const settings = (retired: { id: string; name: string }[]) => ({
  job_cluster_id: 'cl-1',
  workspace_deployment_path: '/Workspace/ontos',
  enabled_jobs: ['data_quality_checks', ...retired.map(w => w.id)],
  available_workflows: [{ id: 'data_quality_checks', name: 'Data Quality Checks' }],
  retired_workflows: retired,
});

let fetchMock: ReturnType<typeof vi.fn>;

function mockFetch(body: Record<string, unknown>) {
  const json = (data: unknown) =>
    new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } });
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'PUT') return json({});
    if (url === '/api/settings') return json(body);
    if (url.includes('parameter-definitions')) return json([]);
    return json({});
  });
  vi.stubGlobal('fetch', fetchMock);
}

function putBodies() {
  return fetchMock.mock.calls
    .filter(([, init]) => init?.method === 'PUT')
    .map(([, init]) => JSON.parse(init!.body as string));
}

describe('JobsSettings - workflows that are no longer packaged', () => {
  beforeEach(() => toastMock.mockClear());
  afterEach(() => vi.unstubAllGlobals());

  it('names an installed retired workflow and removes its job on request', async () => {
    mockFetch(settings([{ id: 'data_product_sync', name: 'Data Product Sync' }]));
    render(<JobsSettings />);

    const notice = await screen.findByTestId('retired-workflows-notice');
    expect(notice).toHaveTextContent('Data Product Sync');

    await userEvent.click(screen.getByRole('button', { name: 'Remove jobs' }));

    await waitFor(() => expect(putBodies()).toHaveLength(1));
    // The saved settings without the retired workflow: the backend removes its job.
    expect(putBodies()[0]).toEqual({
      job_cluster_id: 'cl-1',
      workspace_deployment_path: '/Workspace/ontos',
      enabled_jobs: ['data_quality_checks'],
    });
    await waitFor(() => expect(screen.queryByTestId('retired-workflows-notice')).toBeNull());
    expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({
      description: 'Removed the jobs of workflows that are no longer available',
    }));
  });

  it('shows no notice when no retired workflow is installed', async () => {
    mockFetch(settings([]));
    render(<JobsSettings />);

    await screen.findByText('Data Quality Checks');
    expect(screen.queryByTestId('retired-workflows-notice')).toBeNull();
  });
});
