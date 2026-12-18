import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams, useNavigate, Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { DataTable } from '@/components/ui/data-table';
import { ColumnDef } from '@tanstack/react-table';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { AlertCircle, ArrowLeft } from 'lucide-react';
import { useApi } from '@/hooks/use-api';
import { ResultStatusBadge } from '@/components/compliance/result-status-badge';
import useBreadcrumbStore from '@/stores/breadcrumb-store';
import {
  CardSkeleton,
  DetailHeaderSkeleton,
  TableSkeleton,
} from '@/components/common/list-view-skeleton';
import { complianceRunErrorText } from '@/lib/compliance-run-error';
import {
  complianceHiddenResultsText,
  complianceResultMessageText,
  complianceRunCoverageText,
  complianceRunScoreText,
  complianceRunWarningText,
} from '@/lib/compliance-run-warning';
import {
  complianceActionError,
  complianceActionLabel,
  complianceActionOutcomes,
} from '@/lib/compliance-action-outcome';
import { llmCheckText, llmUsageText, parseLlmChecks } from '@/lib/compliance-llm-checks';
import { ComplianceObjectName, ComplianceObjectType } from '@/components/compliance/result-object';

interface Run {
  id: string; // UUID
  policy_id: string;
  status: string;
  started_at: string;
  finished_at?: string;
  success_count: number;
  failure_count: number;
  score: number | null;
  coverage?: { evaluated?: number; not_evaluated?: number } | null;
  error_code?: string | null;
  error_params?: Record<string, unknown> | null;
  warning_code?: string | null;
  warning_params?: Record<string, unknown> | null;
  llm_calls?: number | null;
  llm_cache_hits?: number | null;
  not_evaluated_count?: number | null;
}

interface Result {
  id: string;
  run_id: string;
  object_type: string;
  object_id: string;
  object_name?: string;
  passed: boolean;
  not_evaluated?: boolean;
  message?: string;
  details_json?: string;
  created_at: string;
}

export default function ComplianceRunDetails() {
  const { t } = useTranslation(['compliance', 'common']);
  const { runId } = useParams<{ runId: string }>();
  const navigate = useNavigate();
  const { get } = useApi();
  const setStaticSegments = useBreadcrumbStore((s) => s.setStaticSegments);
  const setDynamicTitle = useBreadcrumbStore((s) => s.setDynamicTitle);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [results, setResults] = useState<Result[]>([]);
  const [onlyFailed, setOnlyFailed] = useState(true);
  const [hiddenCount, setHiddenCount] = useState(0);
  // Visible results on every page; the backend sends one page at a time
  const [total, setTotal] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);

  const columns: ColumnDef<Result>[] = useMemo(() => [
    { accessorKey: 'object_type', header: t('common:labels.type'), cell: ({ row }) => (
      <ComplianceObjectType objectType={row.original.object_type} />
    ) },
    { accessorKey: 'object_name', header: t('common:labels.name'), cell: ({ row }) => (
      <ComplianceObjectName
        objectType={row.original.object_type}
        objectId={row.original.object_id}
        objectName={row.original.object_name}
      />
    ) },
    { accessorKey: 'passed', header: t('common:labels.status'), cell: ({ row }) => (
      <ResultStatusBadge
        passed={row.original.passed}
        notEvaluated={row.original.not_evaluated}
        detailsJson={row.original.details_json}
      />
    ) },
    { accessorKey: 'message', header: t('common:labels.message'), cell: ({ row }) => {
      // The LLM_CHECKs that failed, with the model's reason or the translated code
      const failedChecks = row.original.passed
        ? []
        : parseLlmChecks(row.original.details_json).filter((c) => !c.passed);
      return (
        <div className="space-y-1">
          <span className="text-sm text-muted-foreground break-words">
            {complianceResultMessageText(t, row.original) || t('compliance:results.empty')}
          </span>
          {failedChecks.length > 0 && (
            <ul className="text-xs text-muted-foreground" data-testid="llm-check-reasons">
              {failedChecks.map((check, i) => (
                <li key={i}>
                  {t('compliance:llmCheck.failedReason', {
                    criterion: check.criterion, reason: llmCheckText(t, check),
                  })}
                </li>
              ))}
            </ul>
          )}
        </div>
      );
    } },
    { id: 'actions', header: t('compliance:results.actions'), cell: ({ row }) => {
      const outcomes = complianceActionOutcomes(row.original.details_json);
      if (outcomes.length === 0) {
        return <span className="text-sm text-muted-foreground">{t('compliance:results.empty')}</span>;
      }
      return (
        <ul className="space-y-1">
          {outcomes.map((outcome, i) => (
            <li key={i} className="flex flex-wrap items-center gap-2 text-sm">
              <Badge variant={outcome.success ? 'secondary' : 'destructive'}>
                {outcome.success ? t('compliance:actionOutcomes.status.done') : t('compliance:actionOutcomes.status.failed')}
              </Badge>
              <span className="break-words">{complianceActionLabel(t, outcome)}</span>
              {!outcome.success && (
                <span className="text-muted-foreground break-words">{complianceActionError(t, outcome)}</span>
              )}
            </li>
          ))}
        </ul>
      );
    } },
  ], [t]);

  const load = useCallback(async () => {
    if (!runId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await get<any>(`/api/compliance/runs/${runId}/results?only_failed=${onlyFailed ? 'true' : 'false'}`);
      if (!res.data) throw new Error(res.error || t('compliance:errors.loadRunResultsFailed'));
      setRun(res.data.run);
      const page = Array.isArray(res.data.results) ? res.data.results : [];
      setResults(page);
      setTotal(Number(res.data.total) || page.length);
      setHiddenCount(Number(res.data.hidden_count) || 0);
      setDynamicTitle(t('compliance:runDetails.runTitle', { id: runId }));
    } catch (e: any) {
      setError(e.message || t('compliance:errors.loadFailed'));
      setRun(null);
      setResults([]);
      setDynamicTitle(t('common:states.error'));
    } finally {
      setLoading(false);
    }
  }, [get, runId, onlyFailed, setDynamicTitle, t]);

  const loadMore = useCallback(async () => {
    if (!runId) return;
    setLoadingMore(true);
    try {
      const res = await get<any>(
        `/api/compliance/runs/${runId}/results?only_failed=${onlyFailed ? 'true' : 'false'}`
        + `&offset=${results.length}`,
      );
      if (!res.data) throw new Error(res.error || t('compliance:errors.loadRunResultsFailed'));
      const page: Result[] = Array.isArray(res.data.results) ? res.data.results : [];
      setResults((prev) => [...prev, ...page]);
      setTotal(Number(res.data.total) || 0);
    } catch (e: any) {
      setError(e.message || t('compliance:errors.loadFailed'));
    } finally {
      setLoadingMore(false);
    }
  }, [get, runId, onlyFailed, results.length, t]);

  useEffect(() => {
    setStaticSegments([{ label: t('compliance:title'), path: '/compliance' }]);
    load();
    return () => {
      setStaticSegments([]);
      setDynamicTitle(null);
    };
  }, [load, setStaticSegments, setDynamicTitle, t]);

  useEffect(() => {
    load();
  }, [onlyFailed]);

  if (loading) {
    return (
      <div className="py-6 space-y-6">
        <DetailHeaderSkeleton actionButtons={1} />
        <CardSkeleton titleWidth="w-48" descriptionWidth="w-64" contentRows={3} />
        <TableSkeleton columns={6} rows={6} />
      </div>
    );
  }
  if (error || !run) {
    return (
      <Alert variant="destructive">
        <AlertCircle className="h-4 w-4" />
        <AlertDescription>{error || t('compliance:errors.runNotFound')}</AlertDescription>
      </Alert>
    );
  }

  return (
    <div className="py-6 space-y-6">
      <div className="flex items-center justify-between">
        <Button variant="outline" onClick={() => navigate(-1)} size="sm">
          <ArrowLeft className="mr-2 h-4 w-4" />
          {t('common:actions.back')}
        </Button>
        <div className="flex items-center gap-2">
          <Link to={`/compliance/policies/${run.policy_id}`} className="text-sm text-primary hover:underline">{t('compliance:runDetails.viewPolicy')}</Link>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-xl">{t('compliance:runDetails.runTitle', { id: run.id })}</CardTitle>
          <CardDescription>
            {t('compliance:runDetails.statusLabel')}{' '}
            <span className="font-medium">
              {t(`compliance:runStatus.${run.status}`, { defaultValue: run.status })}
            </span> •{' '}
            {t('compliance:runDetails.scoreLabel')}{' '}
            <span className="font-medium" data-testid="run-score">
              {complianceRunScoreText(t, run)}
            </span> •
            {' '}{t('compliance:runDetails.passedLabel')} <span className="font-medium text-green-600">{run.success_count}</span> / {t('compliance:runDetails.failedLabel')} <span className="font-medium text-red-600">{run.failure_count}</span>
          </CardDescription>
          {complianceRunCoverageText(t, run) && (
            <div className="text-sm text-muted-foreground" data-testid="run-coverage">
              {complianceRunCoverageText(t, run)}
            </div>
          )}
          {run.status === 'failed' && (
            <div className="text-sm text-destructive">{t('compliance:runDetails.errorLabel')} {complianceRunErrorText(t, run)}</div>
          )}
          {run.status !== 'failed' && run.warning_code && (
            <div className="text-sm text-amber-600" data-testid="run-warning">
              {complianceRunWarningText(t, run)}
            </div>
          )}
          {!!run.not_evaluated_count && (
            <div className="text-sm text-muted-foreground" data-testid="run-not-evaluated">
              {t('compliance:llmCheck.notEvaluatedCount', { count: run.not_evaluated_count })}
            </div>
          )}
          {llmUsageText(t, run) && (
            <div className="text-sm text-muted-foreground" data-testid="run-llm-usage">
              {llmUsageText(t, run)}
            </div>
          )}
        </CardHeader>
        <CardContent>
          <div className="flex items-center justify-between mb-3">
            <div className="text-sm text-muted-foreground">{t('compliance:runDetails.startedLabel', { date: new Date(run.started_at).toLocaleString() })}</div>
            <div className="flex items-center gap-2">
              <Button size="sm" variant={onlyFailed ? 'default' : 'outline'} onClick={() => setOnlyFailed(true)}>{t('compliance:results.showFailed')}</Button>
              <Button size="sm" variant={!onlyFailed ? 'default' : 'outline'} onClick={() => setOnlyFailed(false)}>{t('compliance:results.showAll')}</Button>
            </div>
          </div>
          {complianceHiddenResultsText(t, hiddenCount) && (
            <div className="text-sm text-muted-foreground mb-3" data-testid="hidden-results">
              {complianceHiddenResultsText(t, hiddenCount)}
            </div>
          )}
          <DataTable columns={columns} data={results} searchColumn="object_name" />
          {total > results.length && (
            <div className="flex items-center justify-between mt-3" data-testid="results-paging">
              <span className="text-sm text-muted-foreground">
                {t('compliance:resultsPaging.shownOfTotal', { shown: results.length, total })}
              </span>
              <Button size="sm" variant="outline" onClick={loadMore} disabled={loadingMore}>
                {t('compliance:resultsPaging.loadMore')}
              </Button>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}


