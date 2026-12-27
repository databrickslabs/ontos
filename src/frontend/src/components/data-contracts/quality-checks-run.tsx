import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { PlayCircle } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ActionSpinner } from '@/components/ui/action-spinner'
import { ContentSkeleton } from '@/components/common/content-skeleton'
import { useApi } from '@/hooks/use-api'
import { useToast } from '@/hooks/use-toast'
import type { QualityCheckRun } from '@/types/data-contract'

const SAMPLE: QualityCheckRun[] = [{
  id: 'sample', contract_id: 'sample', source: 'dqx', status: 'succeeded', job_run_id: null,
  started_at: '2026-01-01T00:00:00Z', finished_at: '2026-01-01T00:05:00Z', error_code: null, error_message: null,
  checks_passed: 1, checks_failed: 1, score: 50, triggered_by: null, job_state: null,
}]
const POLL_MS = 5000
const IN_PROGRESS = new Set(['pending', 'running'])

type Props = {
  contractId: string
  /** Write access to contracts: may start a run */
  canRun: boolean
  /** Called when a run ended (to reload the contract's measurements) */
  onRunEnded?: () => void
}

/**
 * "Run checks" for a contract's authored quality rules (#2236): starts the Data
 * Quality Checks job (`POST /api/data-contracts/{id}/quality-runs`) and shows
 * the latest run, polled while it is in progress (`GET .../quality-runs`).
 */
export default function QualityChecksRun({ contractId, canRun, onRunEnded }: Props) {
  const { t } = useTranslation(['data-contracts'])
  const { get, post } = useApi()
  const { toast } = useToast()
  const [runs, setRuns] = useState<QualityCheckRun[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const wasInProgress = useRef(false)
  const onRunEndedRef = useRef(onRunEnded)
  onRunEndedRef.current = onRunEnded

  const load = useCallback(async () => {
    const response = await get<QualityCheckRun[]>(`/api/data-contracts/${contractId}/quality-runs`)
    if (response.error || !response.data) {
      setError(response.error || t('data-contracts:quality.runs.loadFailed', 'Could not load the quality check runs.'))
      return
    }
    setError(null)
    setRuns(response.data)
  }, [contractId, get, t])

  useEffect(() => {
    void load()
  }, [load])

  const latest = runs?.[0]
  const inProgress = !!latest && IN_PROGRESS.has(latest.status)

  useEffect(() => {
    if (wasInProgress.current && !inProgress) onRunEndedRef.current?.()
    wasInProgress.current = inProgress
    if (!inProgress) return
    const timer = setInterval(() => { void load() }, POLL_MS)
    return () => clearInterval(timer)
  }, [inProgress, load])

  const start = async () => {
    setStarting(true)
    const response = await post<QualityCheckRun>(`/api/data-contracts/${contractId}/quality-runs`, {})
    setStarting(false)
    if (response.error || !response.data) {
      toast({
        variant: 'destructive',
        title: t('data-contracts:quality.runs.startFailed', 'The quality checks could not start'),
        description: response.error ?? undefined,
      })
      void load()  // a start the job refused is a failed run
      return
    }
    toast({ title: t('data-contracts:quality.runs.started', 'Quality checks started') })
    setRuns((previous) => [response.data as QualityCheckRun, ...(previous ?? [])])
  }

  const statusText = (run: QualityCheckRun): string =>
    t(`data-contracts:quality.runs.status.${run.status}`, run.status)

  const summary = (run: QualityCheckRun): string => {
    if (IN_PROGRESS.has(run.status)) return t('data-contracts:quality.runs.inProgress', 'The checks are running.')
    if (run.status === 'failed') {
      return run.error_code
        ? t(`data-contracts:quality.runs.endCodes.${run.error_code}`, {
          defaultValue: run.error_message ?? run.error_code,
        })
        : (run.error_message ?? '')
    }
    const total = run.checks_passed + run.checks_failed
    return t('data-contracts:quality.runs.result', '{{passed}} of {{total}} rules passed', { passed: run.checks_passed, total })
  }

  return (
    <div className="mt-4 space-y-2" data-testid="quality-checks-run">
      <div className="flex items-center justify-between gap-2">
        <div className="text-sm font-medium">{t('data-contracts:quality.runs.title', 'Quality check runs')}</div>
        {canRun && (
          <Button size="sm" variant="outline" onClick={() => { void start() }} disabled={starting || inProgress}
            data-testid="run-quality-checks">
            {starting || inProgress ? <ActionSpinner className="mr-1.5" /> : <PlayCircle className="h-4 w-4 mr-1.5" />}
            {t('data-contracts:quality.runs.run', 'Run checks')}
          </Button>
        )}
      </div>
      <ContentSkeleton data={runs} sample={SAMPLE} error={error ? <p className="text-sm text-destructive">{error}</p> : undefined}>
        {(data) => (
          data.length === 0 ? (
            <p className="text-sm text-muted-foreground" data-testid="quality-run-none">
              {t('data-contracts:quality.runs.none', 'The authored rules have not run yet.')}
            </p>
          ) : (
            <div className="text-sm flex items-center gap-2" data-testid="quality-run-latest" data-status={data[0].status}>
              <Badge variant={data[0].status === 'failed' ? 'destructive' : data[0].status === 'succeeded' ? 'secondary' : 'outline'}>
                {statusText(data[0])}
              </Badge>
              <span data-testid="quality-run-summary">{summary(data[0])}</span>
              {data[0].finished_at && (
                <span className="text-muted-foreground text-xs">
                  {new Date(data[0].finished_at).toLocaleString()}
                </span>
              )}
            </div>
          )
        )}
      </ContentSkeleton>
    </div>
  )
}
