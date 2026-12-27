import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import i18n from '@/i18n/config';
import QualityChecksRun from './quality-checks-run';

const run = (over: Record<string, unknown>) => ({
  id: 'r1', contract_id: 'k1', source: 'dqx', status: 'succeeded', job_run_id: '901',
  started_at: '2026-12-27T06:00:00Z', finished_at: '2026-12-27T06:05:00Z', error_code: null,
  error_message: null, checks_passed: 3, checks_failed: 1, score: 75, triggered_by: 'me', job_state: null, ...over,
});

const ok = (body: unknown, status = 200) => ({
  ok: status < 400, status, headers: new Headers({ 'content-type': 'application/json' }), json: async () => body,
});

function mockApi(handlers: { list: () => unknown[]; post?: () => ReturnType<typeof ok> }) {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) =>
    (init?.method === 'POST' && handlers.post ? handlers.post() : ok(handlers.list())));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('QualityChecksRun (#2236)', () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

  it('shows the latest run and its result', async () => {
    mockApi({ list: () => [run({}), run({ id: 'r0', status: 'failed' })] });
    render(<QualityChecksRun contractId="k1" canRun />);
    expect((await screen.findByTestId('quality-run-summary')).textContent).toBe('3 of 4 rules passed');
    expect(screen.getByTestId('quality-run-latest').getAttribute('data-status')).toBe('succeeded');
  });

  it('says why a run failed, from its code', async () => {
    mockApi({ list: () => [run({ status: 'failed', error_code: 'quality_job_canceled', error_message: 'x' })] });
    render(<QualityChecksRun contractId="k1" canRun />);
    expect((await screen.findByTestId('quality-run-summary')).textContent).toBe('The job run was cancelled.');
  });

  it('hides the button from readers', async () => {
    mockApi({ list: () => [] });
    render(<QualityChecksRun contractId="k1" canRun={false} />);
    expect(await screen.findByTestId('quality-run-none')).toBeTruthy();
    expect(screen.queryByTestId('run-quality-checks')).toBeNull();
  });

  it('starts a run with the button and shows it running', async () => {
    const fetchMock = mockApi({ list: () => [], post: () => ok(run({ status: 'running', finished_at: null })) });
    render(<QualityChecksRun contractId="k1" canRun />);
    await screen.findByTestId('quality-run-none');
    fireEvent.click(screen.getByTestId('run-quality-checks'));
    await waitFor(() => expect(screen.getByTestId('quality-run-latest').getAttribute('data-status')).toBe('running'));
    expect(fetchMock.mock.calls.some(([url, init]) => String(url).endsWith('/api/data-contracts/k1/quality-runs')
      && (init as RequestInit | undefined)?.method === 'POST')).toBe(true);
    expect((screen.getByTestId('run-quality-checks') as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows the failed run when a start is refused', async () => {
    let failed = false;
    mockApi({
      list: () => (failed ? [run({ status: 'failed', error_code: 'quality_start_failed', finished_at: null })] : []),
      post: () => { failed = true; return ok({ detail: { code: 'quality_run_job_start_failed', message: 'no' } }, 502); },
    });
    render(<QualityChecksRun contractId="k1" canRun />);
    await screen.findByTestId('quality-run-none');
    fireEvent.click(screen.getByTestId('run-quality-checks'));
    await waitFor(() => expect(screen.getByTestId('quality-run-summary').textContent).toBe('The job could not be started.'));
  });

  it('polls a run in progress until it ends, then says so', async () => {
    let calls = 0;
    mockApi({ list: () => [run(++calls < 2 ? { status: 'running', finished_at: null } : {})] });
    const onRunEnded = vi.fn();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<QualityChecksRun contractId="k1" canRun onRunEnded={onRunEnded} />);
    await waitFor(() => expect(screen.getByTestId('quality-run-latest').getAttribute('data-status')).toBe('running'));
    await vi.advanceTimersByTimeAsync(5100);
    await waitFor(() => expect(screen.getByTestId('quality-run-latest').getAttribute('data-status')).toBe('succeeded'));
    expect(onRunEnded).toHaveBeenCalledTimes(1);
  });

  it('has its texts and the codes in all locales', () => {
    const keys = [
      'quality.runs.run', 'quality.runs.result', 'quality.runs.none', 'quality.runs.status.running',
      ...['quality_run_not_started', 'quality_start_failed', 'quality_job_failed', 'quality_job_canceled',
        'quality_run_lost', 'quality_run_failed'].map((code) => `quality.runs.endCodes.${code}`),
    ];
    const errors = ['qualityRunNoExecutableRules', 'qualityRunInProgress', 'qualityRunJobNotEnabled',
      'qualityRunJobsUnavailable', 'qualityRunJobStartFailed'];
    for (const lng of ['en', 'de', 'es', 'fr', 'it', 'ja', 'nl', 'pt']) {
      for (const key of keys) expect(i18n.exists(`data-contracts:${key}`, { lng }), `${lng} ${key}`).toBe(true);
      for (const key of errors) expect(i18n.exists(`errors:${key}`, { lng }), `${lng} ${key}`).toBe(true);
    }
  });
});
