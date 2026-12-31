import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { JobRunsDialog } from './job-runs-dialog';
import type { WorkflowJobRun } from '@/types/workflow-job-run';

// #238: a run that failed because the job couldn't read its code says how to fix it.
const run = (id: string, state_message: string): WorkflowJobRun => ({
  id, workflow_installation_id: 'wi', run_id: Number(id.replace(/\D/g, '')) || 1, run_name: 'dq',
  life_cycle_state: 'TERMINATED', result_state: 'FAILED', state_message,
  start_time: 1700000000000, end_time: 1700000060000, duration_ms: 60000,
  notified_at: null, discovered_at: '2026-01-01T00:00:00Z', last_updated_at: '2026-01-01T00:00:00Z',
});

function mockRuns(runs: WorkflowJobRun[]) {
  vi.stubGlobal('fetch', vi.fn(async () =>
    new Response(JSON.stringify(runs), { status: 200, headers: { 'Content-Type': 'application/json' } })));
}

describe('JobRunsDialog - code not found', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('explains a run that could not read its python file', async () => {
    mockRuns([run('r1', 'Cannot read the python file /app/python/source_code/backend/src/workflows/dq/dq.py. '
      + 'Either it does not exist, or the identity used to run this job lacks the required permissions.')]);
    render(<JobRunsDialog workflowId="dq" workflowName="DQ" open onOpenChange={() => {}} />);

    await userEvent.click(await screen.findByRole('button', { name: /expand/i }));

    expect(screen.getByTestId('code-not-found-hint')).toHaveTextContent(
      'Set the Workspace Deployment Path under Settings → Jobs and save');
  });

  it('shows no hint for other failures', async () => {
    mockRuns([run('r2', 'Cluster terminated')]);
    render(<JobRunsDialog workflowId="dq" workflowName="DQ" open onOpenChange={() => {}} />);

    await userEvent.click(await screen.findByRole('button', { name: /expand/i }));

    expect(screen.getByText('Cluster terminated')).toBeInTheDocument();
    expect(screen.queryByTestId('code-not-found-hint')).toBeNull();
  });
});
