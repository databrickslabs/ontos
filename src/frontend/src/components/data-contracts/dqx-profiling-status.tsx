import { useTranslation } from 'react-i18next'
import { AlertTriangle } from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { ActionSpinner } from '@/components/ui/action-spinner'
import type { DataProfilingRun } from '@/types/data-contract'

// Job run states before the job runs (Databricks life cycle states)
const WAITING_STATES = new Set(['PENDING', 'QUEUED', 'BLOCKED', 'WAITING_FOR_RETRY'])

function fmtTime(iso: string | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString()
}

type Props = {
  /** The contract's latest profiling run, or null */
  run: DataProfilingRun | null
  /** Whether the run is in progress and polled (the page decides, e.g. job installed) */
  isRunning: boolean
  /** Whether the user may cancel (data-contracts read/write) */
  canCancel: boolean
  isCancelling: boolean
  onCancel: () => void
}

/** Why the app or the job ended a run (#72), in the UI language. */
export function profilingFailureReason(run: DataProfilingRun, t: (key: string, options?: any) => string): string {
  if (run.error_code) {
    return t(`data-contracts:detailsView.schemas.profilingRunErrors.${run.error_code}`, {
      defaultValue: run.error_message || run.error_code,
    })
  }
  return run.error_message || t('data-contracts:detailsView.schemas.profilingRunErrors.unknown')
}

/**
 * The state of the contract's latest DQX profiling run (#72): in progress (waiting
 * for its job run or running, since when, with a cancel button), or why the last
 * run failed. Nothing for a completed run or none.
 */
export function DqxProfilingStatus({ run, isRunning, canCancel, isCancelling, onCancel }: Props) {
  const { t } = useTranslation(['data-contracts'])
  if (!run) return null
  if (isRunning) {
    const waiting = run.status === 'pending' || WAITING_STATES.has(run.job_state ?? '')
    const time = fmtTime(run.started_at)
    return (
      <Alert className="mb-4" data-testid="dqx-profiling-in-progress">
        <ActionSpinner />
        <AlertDescription className="flex items-center justify-between gap-2">
          <span>
            {waiting
              ? t('data-contracts:detailsView.schemas.profilingWaiting', { time })
              : t('data-contracts:detailsView.schemas.profilingRunningSince', { time })}
          </span>
          {canCancel && (
            <Button size="sm" variant="outline" onClick={onCancel} disabled={isCancelling}
              data-testid="dqx-profiling-cancel">
              {isCancelling && <ActionSpinner className="h-3 w-3 mr-1" />}
              {isCancelling
                ? t('data-contracts:detailsView.schemas.cancellingProfiling')
                : t('data-contracts:detailsView.schemas.cancelProfiling')}
            </Button>
          )}
        </AlertDescription>
      </Alert>
    )
  }
  if (run.status === 'failed') {
    return (
      <Alert className="mb-4" variant="destructive" data-testid="dqx-profiling-failed">
        <AlertTriangle className="h-4 w-4" />
        <AlertDescription title={run.error_message || undefined}>
          {t('data-contracts:detailsView.schemas.profilingFailed', { reason: profilingFailureReason(run, t) })}
        </AlertDescription>
      </Alert>
    )
  }
  return null
}
