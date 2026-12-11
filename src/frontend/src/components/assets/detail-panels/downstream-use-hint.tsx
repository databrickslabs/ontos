import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { Loader2, RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import type { AssetRead } from '@/types/asset';

// The asset types Downstream Use is read for (READ_ASSET_TYPES in controller/downstream_use.py)
const READ_ASSET_TYPES = new Set(['Table', 'View', 'Metric View']);

interface Unresolved {
  count?: number;
  items?: { kind: string; id: string; name?: string }[];
}

/**
 * Under the Relationships panel of a table, view or metric view: how many
 * Downstream Uses Unity Catalog lineage found that aren't in Ontos (stored by
 * the last lineage refresh), with a way to import them, and, for writers, a
 * refresh from lineage. The ones in Ontos are the panel's "Used By" rows.
 */
export function DownstreamUseHint({ asset, canWrite, onRefreshed }: {
  asset: AssetRead;
  canWrite: boolean;
  onRefreshed: () => void;
}) {
  const { t } = useTranslation('assets');
  const { post } = useApi();
  const { toast } = useToast();
  const [refreshing, setRefreshing] = useState(false);
  if (!READ_ASSET_TYPES.has(asset.asset_type_name ?? '')
      || (asset.platform ?? '').toLowerCase() !== 'databricks') {
    return null;
  }
  const unresolved = asset.properties?.downstream_unresolved as Unresolved | undefined;
  const count = unresolved?.count ?? 0;
  if (count === 0 && !canWrite) return null;

  const refresh = async () => {
    setRefreshing(true);
    try {
      const res = await post<{ linked: number; unresolved: number }>(
        `/api/assets/${asset.id}/downstream-use/refresh`, {},
      );
      if (res.error || !res.data) {
        toast({
          title: t('detail.panels.downstreamUse.refreshFailed'),
          description: res.errorCode === 'lineage_unavailable'
            ? t('detail.panels.downstreamUse.lineageUnavailable') : undefined,
          variant: 'destructive',
        });
        return;
      }
      toast({
        title: t('detail.panels.downstreamUse.refreshed', {
          linked: res.data.linked, unresolved: res.data.unresolved,
        }),
      });
      onRefreshed();
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <div
      className="mt-3 flex flex-wrap items-center gap-2 border-t pt-3 text-xs text-muted-foreground"
      data-testid="downstream-use-hint"
    >
      {count > 0 && (
        <span title={(unresolved?.items ?? []).map((i) => i.name || `${i.kind} ${i.id}`).join('\n')}>
          {t('detail.panels.downstreamUse.notInOntos', { count })}
          {' · '}
          <Link to="/schema-importer" className="underline">{t('detail.panels.downstreamUse.import')}</Link>
        </span>
      )}
      {canWrite && (
        <Button
          variant="link" size="sm" className="h-auto p-0 text-xs"
          onClick={refresh} disabled={refreshing}
        >
          {refreshing
            ? <Loader2 className="mr-1 h-3 w-3 animate-spin" />
            : <RefreshCw className="mr-1 h-3 w-3" />}
          {t('detail.panels.downstreamUse.refresh')}
        </Button>
      )}
    </div>
  );
}
