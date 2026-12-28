import { Fragment, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { AlertCircle, ChevronDown, ChevronRight, Play } from 'lucide-react';

import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import {
    Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';
import {
    Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@/components/ui/table';
import { TableSkeleton } from '@/components/common/list-view-skeleton';
import { RelativeDate } from '@/components/common/relative-date';
import { ActionSpinner } from '@/components/ui/action-spinner';
import {
    DefinitionSummary, DiffList, VerdictBadge, iriLabel, measureLabel,
} from '@/components/metric-views/consistency-parts';
import OverlapDecisionDialog, {
    type DialogAction,
} from '@/components/metric-views/overlap-decision-dialog';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import type { MeasureVerdict } from '@/types/metric-view-consistency';
import type {
    BatchDecisionResult, CandidatePage, CandidateSide, CandidateStatus, DecisionRequest,
    OverlapCandidate, OverlapRun,
} from '@/types/semantic-overlap';

const FEATURE_ID = 'semantic-models';
const PAGE_SIZE = 25;
const STATUSES: CandidateStatus[] = ['pending', 'distinct', 'dismissed', 'resolved'];
const VERDICTS: MeasureVerdict[] = [
    'duplicate', 'link_conflict', 'conflict', 'unrecognized_duplicate', 'variant', 'near_duplicate',
];
const ALL = 'all';
const SEARCH_DEBOUNCE_MS = 300;

/** A name that may break only after a `.` or `_`, never inside a word. */
function Breakable({ text }: { text: string }) {
    return (
        <>
            {text.split(/(?<=[._])/).map((part, i) => (
                <Fragment key={i}>{i > 0 && <wbr />}{part}</Fragment>
            ))}
        </>
    );
}

function Side({ side }: { side: CandidateSide }) {
    const { t } = useTranslation('kpi-consistency');
    const { measure } = side;
    return (
        <div className="space-y-1 min-w-0">
            {measure.asset_id ? (
                <Link
                    to={`/assets/${measure.asset_id}`}
                    className="font-mono text-xs text-primary hover:underline break-normal"
                >
                    <Breakable text={measureLabel(measure)} />
                </Link>
            ) : (
                <span className="font-mono text-xs break-normal">
                    <Breakable text={measureLabel(measure)} />
                </span>
            )}
            {measure.concepts.length > 0 && (
                <div className="text-xs text-muted-foreground">
                    {t('linkedTo', { concepts: measure.concepts.map(iriLabel).join(', ') })}
                </div>
            )}
        </div>
    );
}

function Detail({ candidate }: { candidate: OverlapCandidate }) {
    const { t } = useTranslation('kpi-consistency');
    const { a, b } = candidate;
    return (
        <div className="space-y-3 p-2" data-testid="candidate-detail">
            {candidate.differences === null || !a.definition || !b.definition ? (
                <p className="text-xs text-muted-foreground">{t('definitionHidden')}</p>
            ) : (
                <>
                    <DiffList
                        differences={candidate.differences}
                        aLabel={measureLabel(a.measure)} bLabel={measureLabel(b.measure)}
                    />
                    <div className="grid gap-4 md:grid-cols-2">
                        <DefinitionSummary definition={a.definition} />
                        <DefinitionSummary definition={b.definition} />
                    </div>
                </>
            )}
            {candidate.decision_action && candidate.decision_action !== 'no_longer_detected' && (
                <p className="text-xs">
                    {t('decidedBy', {
                        action: t(`action.${candidate.decision_action}`),
                        user: candidate.decided_by ?? '?',
                    })}
                    {candidate.decision_reason_code
                        && ` · ${t(`reason.${candidate.decision_reason_code}`)}`}
                    {candidate.decision_reason && ` · ${candidate.decision_reason}`}
                    {candidate.canonical_iri && ` · ${iriLabel(candidate.canonical_iri)}`}
                </p>
            )}
            {candidate.decision_action === 'no_longer_detected' && (
                <p className="text-xs text-muted-foreground">{t('noLongerDetected')}</p>
            )}
        </div>
    );
}

export default function KpiConsistencyView() {
    const { t } = useTranslation(['kpi-consistency', 'common']);
    const { get, post } = useApi();
    const { toast } = useToast();
    const { hasPermission } = usePermissions();
    const canWrite = hasPermission(FEATURE_ID, FeatureAccessLevel.READ_WRITE);
    const canWriteAssets = hasPermission('assets', FeatureAccessLevel.READ_WRITE);

    const [status, setStatus] = useState<string>('pending');
    const [verdict, setVerdict] = useState<string>(ALL);
    // What the box shows, and what the list is asked for once typing pauses
    const [searchText, setSearchText] = useState('');
    const [search, setSearch] = useState('');
    const [offset, setOffset] = useState(0);
    // Bumped to fetch the same filters again (after a run or a decision)
    const [reload, setReload] = useState(0);
    // The last answer and the request it belongs to: loading while they differ
    const [loaded, setLoaded] = useState<{
        key: string; page: CandidatePage | null; error: string | null;
    } | null>(null);
    const [selected, setSelected] = useState<Set<string>>(new Set());
    const [expanded, setExpanded] = useState<string | null>(null);
    const [running, setRunning] = useState(false);
    const [dialog, setDialog] = useState<DialogAction | null>(null);
    const [acting, setActing] = useState(false);

    const requestKey = JSON.stringify([status, verdict, search, offset, reload]);
    const loading = loaded?.key !== requestKey;
    const page = loaded?.page ?? null;
    const error = loading ? null : loaded?.error ?? null;

    useEffect(() => {
        // Only a changed search resets the page (not the first render, not a re-render)
        const next = searchText.trim();
        if (next === search) return;
        const timer = setTimeout(() => {
            setSearch(next);
            setOffset(0);
        }, SEARCH_DEBOUNCE_MS);
        return () => clearTimeout(timer);
    }, [searchText, search]);

    useEffect(() => {
        // An older, slower answer must not replace a newer one
        let stale = false;
        const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
        if (status !== ALL) params.set('status', status);
        if (verdict !== ALL) params.set('verdict', verdict);
        if (search) params.set('search', search);
        void get<CandidatePage>(`/api/semantic-overlap/candidates?${params}`).then((res) => {
            if (stale) return;
            setLoaded({
                key: requestKey,
                page: res.error ? null : res.data,
                error: res.error ?? null,
            });
            setSelected(new Set());
        });
        return () => { stale = true; };
    }, [get, status, verdict, search, offset, requestKey]);

    const items = useMemo(() => page?.items ?? [], [page]);
    const selectedItems = useMemo(() => items.filter((c) => selected.has(c.id)), [items, selected]);
    const single = selectedItems.length === 1 ? selectedItems[0] : null;

    const runDetection = async () => {
        setRunning(true);
        const res = await post<OverlapRun>('/api/semantic-overlap/runs', {});
        setRunning(false);
        if (res.error || res.data?.status === 'failed') {
            toast({ title: t('toast.runFailed'), variant: 'destructive' });
            return;
        }
        toast({ title: t('toast.runDone', { count: res.data.stats.new ?? 0 }) });
        // One request: the first page again, never the old offset
        setOffset(0);
        setReload((n) => n + 1);
    };

    const decide = async (request: DecisionRequest) => {
        setActing(true);
        const ids = selectedItems.map((c) => c.id);
        const res = await post<BatchDecisionResult>(
            '/api/semantic-overlap/candidates/decisions', { ...request, candidate_ids: ids },
        );
        setActing(false);
        setDialog(null);
        if (res.error) {
            toast({ title: res.error, variant: 'destructive' });
            return;
        }
        const failed = res.data.errors.length;
        const first = res.data.errors[0];
        // The coded error's text; the reopen refusal has one text per decision to undo
        const reason = first
            ? t([
                `error.${first.code}_${String(first.params?.action)}`,
                `error.${first.code}`,
            ], { defaultValue: first.message })
            : '';
        toast({
            title: t('toast.decided', { count: res.data.decided.length }),
            description: failed > 0
                ? `${t('toast.failed', { count: failed })} ${reason}`.trim() : undefined,
            variant: failed > 0 ? 'destructive' : 'default',
        });
        setReload((n) => n + 1);
    };

    const quick = (action: 'dismiss' | 'reopen') => decide({ action });
    const toggle = (id: string) => setSelected((prev) => {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id); else next.add(id);
        return next;
    });
    const allSelected = items.length > 0 && items.every((c) => selected.has(c.id));
    const total = page?.total ?? 0;
    const pending = selectedItems.length > 0 && selectedItems.every((c) => c.status === 'pending');
    const decided = selectedItems.length > 0 && selectedItems.every((c) => c.status !== 'pending');
    const lastRun = page?.last_run;

    return (
        <div className="min-w-0 space-y-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                    <h1 className="text-xl font-semibold">{t('title')}</h1>
                    <p className="text-sm text-muted-foreground max-w-2xl">{t('description')}</p>
                    {lastRun && (
                        <p className="text-xs text-muted-foreground mt-1">
                            {t('lastRun', { measures: lastRun.stats.measures ?? 0 })}{' '}
                            {lastRun.finished_at && <RelativeDate date={lastRun.finished_at} />}
                        </p>
                    )}
                </div>
                {canWrite && (
                    <Button onClick={runDetection} disabled={running}>
                        {running ? <ActionSpinner className="mr-2" />
                            : <Play className="h-4 w-4 mr-2" />}
                        {t('runDetection')}
                    </Button>
                )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
                <Select value={status} onValueChange={(v) => { setStatus(v); setOffset(0); }}>
                    <SelectTrigger className="w-44" aria-label={t('filter.status')}>
                        <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                        <SelectItem value={ALL}>{t('filter.allStatuses')}</SelectItem>
                        {STATUSES.map((s) => (
                            <SelectItem key={s} value={s}>
                                {t(`status.${s}`)} ({page?.counts_by_status?.[s] ?? 0})
                            </SelectItem>
                        ))}
                    </SelectContent>
                </Select>
                <Select value={verdict} onValueChange={(v) => { setVerdict(v); setOffset(0); }}>
                    <SelectTrigger className="w-56" aria-label={t('filter.verdict')}>
                        <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                        <SelectItem value={ALL}>{t('filter.allVerdicts')}</SelectItem>
                        {VERDICTS.map((v) => (
                            <SelectItem key={v} value={v}>
                                {t(`metric-views:verdict.${v}`)}
                            </SelectItem>
                        ))}
                    </SelectContent>
                </Select>
                <Input
                    className="w-64" value={searchText} placeholder={t('filter.search')}
                    aria-label={t('filter.search')}
                    onChange={(e) => setSearchText(e.target.value)}
                />
            </div>

            {canWrite && selectedItems.length > 0 && (
                <div
                    className="flex flex-wrap items-center gap-2 rounded-md border bg-muted/40 p-2"
                    role="toolbar" aria-label={t('batch.label')}
                >
                    <span className="text-sm">
                        {t('batch.selected', { count: selectedItems.length })}
                    </span>
                    {pending && (
                        <>
                            <Button size="sm" onClick={() => setDialog('mark_distinct')}>
                                {t('action.mark_distinct')}
                            </Button>
                            <Button
                                size="sm" variant="outline"
                                onClick={() => setDialog('link_concept')}
                            >
                                {t('action.link_concept')}
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => quick('dismiss')}
                                disabled={acting}>
                                {t('action.dismiss')}
                            </Button>
                            {single && canWriteAssets && (
                                <Button
                                    size="sm" variant="outline"
                                    onClick={() => setDialog('deprecate')}
                                >
                                    {t('action.deprecate')}
                                </Button>
                            )}
                        </>
                    )}
                    {decided && (
                        <Button size="sm" variant="outline" onClick={() => quick('reopen')}
                            disabled={acting}>
                            {t('action.reopen')}
                        </Button>
                    )}
                </div>
            )}

            {error && (
                <Alert variant="destructive">
                    <AlertCircle className="h-4 w-4" />
                    <AlertDescription>{error}</AlertDescription>
                </Alert>
            )}

            <div className="rounded-md border">
                <Table>
                    <TableHeader>
                        <TableRow>
                            <TableHead className="w-8">
                                {canWrite && (
                                    <Checkbox
                                        checked={allSelected} aria-label={t('batch.selectAll')}
                                        onCheckedChange={(c) => setSelected(
                                            c ? new Set(items.map((i) => i.id)) : new Set())}
                                    />
                                )}
                            </TableHead>
                            <TableHead>{t('column.verdict')}</TableHead>
                            <TableHead>{t('column.measures')}</TableHead>
                            <TableHead>{t('column.similarity')}</TableHead>
                            <TableHead>{t('column.status')}</TableHead>
                        </TableRow>
                    </TableHeader>
                    <TableBody>
                        {loading && items.length === 0 && (
                            <TableRow><TableCell colSpan={5}>
                                <TableSkeleton
                                    columns={4} rows={5} bordered={false} showHeader={false}
                                />
                            </TableCell></TableRow>
                        )}
                        {!loading && items.length === 0 && (
                            <TableRow>
                                <TableCell
                                    colSpan={5} className="text-center text-muted-foreground"
                                >
                                    {t('empty')}
                                </TableCell>
                            </TableRow>
                        )}
                        {items.map((c) => (
                            <Fragment key={c.id}>
                                <TableRow data-testid="candidate-row">
                                    <TableCell>
                                        {canWrite && (
                                            <Checkbox
                                                checked={selected.has(c.id)}
                                                aria-label={t('batch.select', {
                                                    a: measureLabel(c.a.measure),
                                                    b: measureLabel(c.b.measure),
                                                })}
                                                onCheckedChange={() => toggle(c.id)}
                                            />
                                        )}
                                    </TableCell>
                                    <TableCell><VerdictBadge verdict={c.verdict} /></TableCell>
                                    <TableCell>
                                        <div className="flex min-w-[11rem] flex-col gap-2">
                                            <Side side={c.a} />
                                            <Side side={c.b} />
                                        </div>
                                    </TableCell>
                                    <TableCell className="text-xs whitespace-nowrap">
                                        {c.score !== null ? `${Math.round(c.score * 100)}%` : ''}
                                    </TableCell>
                                    <TableCell>
                                        <div className="flex items-center gap-1 whitespace-nowrap">
                                            <Badge
                                                variant={
                                                    c.status === 'pending' ? 'default' : 'outline'
                                                }
                                            >
                                                {t(`status.${c.status}`)}
                                            </Badge>
                                            <Button
                                                variant="ghost" size="icon"
                                                aria-label={t('toggleDetails')}
                                                aria-expanded={expanded === c.id}
                                                onClick={() => setExpanded(
                                                    expanded === c.id ? null : c.id)}
                                            >
                                                {expanded === c.id
                                                    ? <ChevronDown className="h-4 w-4" />
                                                    : <ChevronRight className="h-4 w-4" />}
                                            </Button>
                                        </div>
                                    </TableCell>
                                </TableRow>
                                {expanded === c.id && (
                                    <TableRow>
                                        <TableCell colSpan={5} className="bg-muted/20">
                                            <Detail candidate={c} />
                                        </TableCell>
                                    </TableRow>
                                )}
                            </Fragment>
                        ))}
                    </TableBody>
                </Table>
            </div>

            {total > PAGE_SIZE && (
                <div className="flex items-center justify-between text-sm">
                    <span>{t('paging', {
                        from: offset + 1, to: Math.min(offset + PAGE_SIZE, total), total,
                    })}</span>
                    <div className="flex gap-2">
                        <Button variant="outline" size="sm" disabled={offset === 0}
                            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
                            {t('common:actions.previous', 'Previous')}
                        </Button>
                        <Button variant="outline" size="sm" disabled={offset + PAGE_SIZE >= total}
                            onClick={() => setOffset(offset + PAGE_SIZE)}>
                            {t('common:actions.next', 'Next')}
                        </Button>
                    </div>
                </div>
            )}

            <OverlapDecisionDialog
                action={dialog} count={selectedItems.length} pending={acting}
                sides={single ? {
                    a: measureLabel(single.a.measure), b: measureLabel(single.b.measure),
                } : undefined}
                onCancel={() => setDialog(null)} onConfirm={decide}
            />
        </div>
    );
}
