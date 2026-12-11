import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2, RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import MetricViewDefinitionPanel from '@/components/data-asset-reviews/metric-view-definition';
import MetricViewStatus from '@/components/assets/metric-view-status';
import MeasureConsistencyList from '@/components/metric-views/measure-consistency-list';
import MetricViewChangeRequests from '@/components/assets/metric-view-change-requests';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import type { MetricViewDefinition } from '@/types/data-asset-review';

const METRIC_VIEW_TYPE = 'Metric View';

type CardState = 'loading' | 'ready' | 'none' | 'error';

/**
 * The metric view behind an asset: its dimensions and measures, the
 * concepts linked to the view and to each field, its drift from the baseline
 * as last checked, and its definition change requests. Rendered from the
 * definition stored on the asset (its snapshot, docs/decisions/asset-detail-renders-from-snapshot.md),
 * so no Databricks sign-in is needed to see it; writers can check it against
 * Unity Catalog now, which refreshes the snapshot and reads the refresh state.
 * Renders nothing when the asset holds no metric view (`metric_view_not_found`).
 *
 * Shown by the Metric View Asset Detail Panels (detail-panels/physical-handlers.tsx).
 * For another asset type the card only appears once a metric view is loaded:
 * loading and errors stay silent there.
 */
export default function AssetMetricViewCard({
    assetId, assetTypeName, canCheck = false, columnAssets,
}: {
    assetId: string;
    assetTypeName?: string | null;
    /** The view's Column assets by name, to link each dimension and measure to its own */
    columnAssets?: Map<string, string>;
    /** Whether the user may check the definition against Unity Catalog (Read/Write) */
    canCheck?: boolean;
}) {
    const quiet = assetTypeName !== METRIC_VIEW_TYPE;
    const { t, i18n } = useTranslation('assets');
    const { get, post } = useApi();
    const { toast } = useToast();
    const [definition, setDefinition] = useState<MetricViewDefinition | null>(null);
    const [state, setState] = useState<CardState>('loading');
    const [checking, setChecking] = useState(false);

    useEffect(() => {
        let cancelled = false;
        setState('loading');
        setDefinition(null);
        (async () => {
            const res = await get<MetricViewDefinition>(`/api/assets/${assetId}/metric-view`);
            if (cancelled) return;
            if (res.errorCode === 'metric_view_not_found') {
                setState('none');
            } else if (res.error || !res.data || typeof res.data.definition !== 'string') {
                setState('error');
            } else {
                setDefinition(res.data);
                setState('ready');
            }
        })();
        return () => { cancelled = true; };
    }, [assetId, get]);

    const check = useCallback(async () => {
        setChecking(true);
        try {
            const res = await post<MetricViewDefinition>(`/api/assets/${assetId}/metric-view/check`, {});
            if (res.error || !res.data || typeof res.data.definition !== 'string') {
                toast({
                    title: t('detail.metricView.checkFailed'),
                    description: res.errorCode === 'user_token_required'
                        ? t('detail.metricView.userTokenRequired')
                        : res.errorCode === 'metric_view_not_found'
                            ? t('detail.metricView.checkNotFound')
                            : t('detail.metricView.loadError'),
                    variant: 'destructive',
                });
                return;
            }
            setDefinition(res.data);
            setState('ready');
        } finally {
            setChecking(false);
        }
    }, [assetId, post, toast, t]);

    // A Metric View asset with no definition stored yet (imported before snapshots,
    // or its YAML didn't parse): writers can read it from Unity Catalog here
    const missing = state === 'none' && !quiet && canCheck;
    if ((state === 'none' && !missing) || (quiet && state !== 'ready')) return null;

    const syncedAt = definition?.synced_at ? new Date(definition.synced_at) : null;

    return (
        <Card>
            <CardHeader className="pb-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <CardTitle className="text-base">{t('detail.metricView.title')}</CardTitle>
                    {(state === 'ready' || missing) && (
                        <div className="flex items-center gap-2 text-xs text-muted-foreground">
                            {syncedAt && !Number.isNaN(syncedAt.getTime()) && (
                                <span data-testid="metric-view-synced-at">
                                    {t('detail.metricView.asOf', {
                                        date: syncedAt.toLocaleString(i18n.language),
                                    })}
                                </span>
                            )}
                            {canCheck && (
                                <Button
                                    variant="outline" size="sm" className="h-7"
                                    onClick={check} disabled={checking}
                                >
                                    {checking
                                        ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
                                        : <RefreshCw className="mr-1 h-3.5 w-3.5" />}
                                    {t('detail.metricView.check')}
                                </Button>
                            )}
                        </div>
                    )}
                </div>
            </CardHeader>
            <CardContent>
                {state === 'loading' && (
                    <div className="flex justify-center py-6">
                        <Loader2
                            className="h-6 w-6 animate-spin text-muted-foreground"
                            aria-label={t('detail.metricView.loading')}
                        />
                    </div>
                )}
                {missing && (
                    <p className="text-sm text-muted-foreground" data-testid="metric-view-not-read">
                        {t('detail.metricView.notReadYet')}
                    </p>
                )}
                {state === 'error' && (
                    <p className="text-sm text-muted-foreground">
                        {t('detail.metricView.loadError')}
                    </p>
                )}
                {state === 'ready' && definition && (
                    <>
                        <MetricViewStatus
                            baseline={definition.baseline}
                            drift={definition.drift}
                            refresh={definition.refresh}
                        />
                        <MetricViewDefinitionPanel
                            definition={definition}
                            measuresFirst
                            columnAssets={columnAssets}
                        />
                        <MeasureConsistencyList assetId={assetId} />
                        <MetricViewChangeRequests
                            assetId={assetId}
                            currentDefinition={definition.definition}
                        />
                    </>
                )}
            </CardContent>
        </Card>
    );
}
