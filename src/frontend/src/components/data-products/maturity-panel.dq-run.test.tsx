/**
 * Gates on an asset's last data quality run (#2125) fail with a code: no run
 * found, or the run's age. The panel shows them in the UI language and hands
 * the report to its caller (the asset page's quality panel shows a stale hint).
 */
import { screen, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { renderWithProviders } from '@/test/utils';
import { MaturityPanel } from './maturity-panel';
import type { GateResult, MaturityReport } from '@/types/maturity';

function report(gate: Partial<GateResult>): MaturityReport {
  return {
    entity_type: 'Asset', entity_id: 'a-1', entity_name: 'orders', achieved_level_order: null,
    achieved_level_name: null, total_levels: 1, gates_passed: 0, gates_total: 1,
    levels: [{
      level_order: 1, level_name: 'Monitored', level_icon: null, level_color: null, achieved: false,
      gates: [{ gate_id: 'g-1', policy_id: 'p-1', policy_name: 'DQ ran this week', required: true,
        passed: false, message: 'english', ...gate }],
    }],
    evaluated_at: '2026-12-27T10:00:00Z', evaluated_by: null, notices: [],
  };
}

async function renderPanel(r: MaturityReport, lng = 'en', onReport = vi.fn()) {
  await i18n.changeLanguage(lng);
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async (url: string) => ({
    ok: true, json: async () => (url.includes('/history') ? [] : r),
  })));
  renderWithProviders(<MaturityPanel entityType="Asset" entityId="a-1" onReport={onReport} />);
  await screen.findByTestId('maturity-summary');
  return onReport;
}

describe('MaturityPanel last DQ run gates', () => {
  afterEach(async () => {
    vi.unstubAllGlobals();
    await i18n.changeLanguage('en');
  });

  it('says no run was found', async () => {
    await renderPanel(report({ message_code: 'maturity_dq_no_run', message_params: {} }));
    expect(await screen.findByText('No data quality run was found for this asset.')).toBeTruthy();
  });

  it("gives the run's age and source in the UI language", async () => {
    await renderPanel(report({ message_code: 'maturity_dq_run_stale', message_params: { days: 9, source: 'dqx' } }), 'de');
    expect(await screen.findByText('Der letzte Datenqualitätslauf war vor 9 Tag(en) (dqx).')).toBeTruthy();
  });

  it("prefers the policy's own failure text", async () => {
    await renderPanel(report({ message_code: 'maturity_dq_run_stale', message_params: { days: 9, source: 'dqx' },
      failure_message: 'Run the DQX checks weekly' }));
    expect(await screen.findByText('Run the DQX checks weekly')).toBeTruthy();
    expect(screen.queryByText(/9 day/)).toBeNull();
  });

  it('does not reload for a new callback, and reloads for a new reload key', async () => {
    const r = report({ message_code: 'maturity_dq_no_run' });
    await i18n.changeLanguage('en');
    const fetchMock = vi.fn().mockImplementation(async (url: string) => ({
      ok: true, json: async () => (url.includes('/history') ? [] : r),
    }));
    vi.stubGlobal('fetch', fetchMock);
    const reports = () => fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/maturity')).length;
    const view = renderWithProviders(<MaturityPanel entityType="Asset" entityId="a-1" onReport={() => {}} reloadKey={0} />);
    await screen.findByTestId('maturity-summary');
    await waitFor(() => expect(reports()).toBe(1));
    view.rerender(<MaturityPanel entityType="Asset" entityId="a-1" onReport={() => {}} reloadKey={0} />);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(reports()).toBe(1);
    view.rerender(<MaturityPanel entityType="Asset" entityId="a-1" onReport={() => {}} reloadKey={1} />);
    await waitFor(() => expect(reports()).toBe(2));
  });

  it('tells its caller when the report fails to load', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 500, json: async () => ({}) }));
    const onReport = vi.fn();
    renderWithProviders(<MaturityPanel entityType="Asset" entityId="a-1" onReport={onReport} />);
    await waitFor(() => expect(onReport).toHaveBeenCalledWith(null));
  });

  it('hands the report to its caller', async () => {
    const r = report({ message_code: 'maturity_dq_no_run' });
    const onReport = await renderPanel(r);
    await waitFor(() => expect(onReport).toHaveBeenCalledWith(r));
  });
});
