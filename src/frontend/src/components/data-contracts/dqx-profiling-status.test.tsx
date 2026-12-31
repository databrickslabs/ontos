/**
 * The state of a contract's latest DQX profiling run (#72): waiting or running
 * since when, with a cancel button, or why the last run failed.
 */
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import i18n from '@/i18n/config'
import { DqxProfilingStatus } from './dqx-profiling-status'
import type { DataProfilingRun } from '@/types/data-contract'

const run = (over: Partial<DataProfilingRun>): DataProfilingRun => ({
  id: 'r1', contract_id: 'c1', source: 'dqx', schema_names: ['orders'], status: 'running',
  started_at: '2026-12-27T10:00:00Z', ...over,
})

function show(r: DataProfilingRun | null, isRunning: boolean, canCancel = true, onCancel = vi.fn()) {
  render(<DqxProfilingStatus run={r} isRunning={isRunning} canCancel={canCancel} isCancelling={false} onCancel={onCancel} />)
  return onCancel
}

describe('DqxProfilingStatus', () => {
  afterEach(async () => { await i18n.changeLanguage('en') })

  it('says a running run is in progress since when, and cancels it', () => {
    const onCancel = show(run({ job_state: 'RUNNING' }), true)
    expect(screen.getByTestId('dqx-profiling-in-progress').textContent).toMatch(/in progress since .*2026/)
    fireEvent.click(screen.getByTestId('dqx-profiling-cancel'))
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('says a queued or pending run is waiting to start', () => {
    show(run({ job_state: 'QUEUED' }), true)
    expect(screen.getByTestId('dqx-profiling-in-progress').textContent).toMatch(/waiting to start/)
  })

  it('has no cancel button for a reader', () => {
    show(run({}), true, false)
    expect(screen.queryByTestId('dqx-profiling-cancel')).toBeNull()
  })

  it('says why the app ended the run, in the UI language', async () => {
    await i18n.changeLanguage('de')
    show(run({ status: 'failed', error_code: 'profiling_run_lost', error_message: 'Databricks no longer reports job run 9.' }), false)
    expect(screen.getByTestId('dqx-profiling-failed').textContent).toBe(
      'Der letzte DQX-Profilerstellungslauf ist fehlgeschlagen: Databricks meldet seinen Joblauf nicht mehr.')
  })

  it("shows the job's own message when the job ended the run", () => {
    show(run({ status: 'failed', error_code: null, error_message: 'No schemas found for contract c1' }), false)
    expect(screen.getByTestId('dqx-profiling-failed').textContent).toContain('No schemas found for contract c1')
  })

  it('shows nothing for a completed run or none', () => {
    show(run({ status: 'completed' }), false)
    show(null, false)
    expect(screen.queryByTestId('dqx-profiling-failed')).toBeNull()
    expect(screen.queryByTestId('dqx-profiling-in-progress')).toBeNull()
  })
})
