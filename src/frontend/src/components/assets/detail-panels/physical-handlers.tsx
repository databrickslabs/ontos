import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { Columns3, Database, Search } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@/components/ui/table';
import AssetMetricViewCard from '@/components/assets/asset-metric-view-card';
import type { AssetRead } from '@/types/asset';
import type { AssetDetailHandler, AssetDetailPanelContext } from './registry';
import { useColumnAssets } from './use-column-assets';

// Panels of imported physical assets: tables, views, metric views and their columns

interface SchemaColumn {
  name: string;
  data_type?: string | null;
  logical_type?: string | null;
  nullable?: boolean | null;
  description?: string | null;
  is_partition_key?: boolean | null;
}

/** The columns stored with an imported table or view (`properties.schema.columns`). */
export function schemaColumns(asset: AssetRead): SchemaColumn[] {
  const columns = asset.properties?.schema?.columns;
  return Array.isArray(columns)
    ? columns.filter((c): c is SchemaColumn => !!c && typeof c.name === 'string')
    : [];
}

const SOURCE_KEYS = ['ownership', 'source_tags', 'statistics', 'source_path', 'connector_type'] as const;

function formatBytes(bytes: number, language: string): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toLocaleString(language, { maximumFractionDigits: 1 })} ${units[unit]}`;
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-sm mt-1 break-words">{children}</dd>
    </div>
  );
}

/** Where an imported asset comes from: its owner, platform path, tags and size. */
function SourcePanel({ asset }: { asset: AssetRead }) {
  const { t, i18n } = useTranslation('assets');
  const p = asset.properties ?? {};
  const owner = p.ownership?.owner_email || p.ownership?.owner;
  const tags = p.source_tags && typeof p.source_tags === 'object'
    ? Object.entries(p.source_tags as Record<string, unknown>) : [];
  const stats = p.statistics ?? {};
  if (!owner && !p.source_path && !p.connector_type && tags.length === 0
      && stats.row_count == null && stats.size_bytes == null) {
    return null;
  }
  const language = i18n.language;
  return (
    <Card data-testid="asset-source-panel">
      <CardHeader className="pb-3">
        <CardTitle className="text-base flex items-center gap-2">
          <Database className="h-4 w-4" />
          {t('detail.panels.source.title')}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="grid grid-cols-2 md:grid-cols-3 gap-4">
          {owner && <Fact label={t('detail.panels.source.owner')}>{owner}</Fact>}
          {p.ownership?.steward && (
            <Fact label={t('detail.panels.source.steward')}>{p.ownership.steward}</Fact>
          )}
          {p.ownership?.team && <Fact label={t('detail.panels.source.team')}>{p.ownership.team}</Fact>}
          {p.source_path && (
            <Fact label={t('detail.panels.source.path')}>
              <span className="font-mono">{p.source_path}</span>
            </Fact>
          )}
          {p.connector_type && (
            <Fact label={t('detail.panels.source.connector')}>{p.connector_type}</Fact>
          )}
          {stats.row_count != null && (
            <Fact label={t('detail.panels.source.rows')}>
              {Number(stats.row_count).toLocaleString(language)}
            </Fact>
          )}
          {stats.size_bytes != null && (
            <Fact label={t('detail.panels.source.size')}>
              {formatBytes(Number(stats.size_bytes), language)}
            </Fact>
          )}
          {stats.last_modified && (
            <Fact label={t('detail.panels.source.lastModified')}>
              {new Date(stats.last_modified).toLocaleString(language)}
            </Fact>
          )}
        </dl>
        {tags.length > 0 && (
          <div className="mt-4">
            <div className="text-xs text-muted-foreground mb-1">{t('detail.panels.source.tags')}</div>
            <div className="flex flex-wrap gap-1">
              {tags.map(([key, value]) => (
                <Badge key={key} variant="outline" className="text-xs font-normal">
                  {value === '' || value == null ? key : `${key}: ${String(value)}`}
                </Badge>
              ))}
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/** The columns of a table or view, each linked to its Column asset when it was imported. */
function ColumnsPanel({ asset, ontologyTypeName }: { asset: AssetRead; ontologyTypeName: string }) {
  const { t } = useTranslation('assets');
  const columns = schemaColumns(asset);
  const columnAssets = useColumnAssets(columns.length > 0 ? ontologyTypeName : undefined, asset.id);
  const [filter, setFilter] = useState('');
  const shown = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return needle
      ? columns.filter((c) => c.name.toLowerCase().includes(needle)
        || (c.description ?? '').toLowerCase().includes(needle))
      : columns;
  }, [columns, filter]);
  if (columns.length === 0) return null;

  return (
    <Card data-testid="asset-columns-panel">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-base flex items-center gap-2">
            <Columns3 className="h-4 w-4" />
            {t('detail.panels.columns.title', { count: columns.length })}
          </CardTitle>
          {columns.length > 8 && (
            <div className="relative w-56">
              <Search className="absolute left-2 top-2 h-3.5 w-3.5 text-muted-foreground" />
              <Input
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                placeholder={t('detail.panels.columns.filter')}
                aria-label={t('detail.panels.columns.filter')}
                className="h-7 pl-7 text-xs"
              />
            </div>
          )}
        </div>
      </CardHeader>
      <CardContent>
        <div className="rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="h-8 text-xs">{t('detail.panels.columns.name')}</TableHead>
                <TableHead className="h-8 text-xs">{t('detail.panels.columns.type')}</TableHead>
                <TableHead className="h-8 text-xs">{t('detail.panels.columns.description')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((column) => {
                const columnId = columnAssets.get(column.name);
                return (
                  <TableRow key={column.name}>
                    <TableCell className="py-1.5 text-xs font-medium">
                      {columnId
                        ? <Link to={`/assets/${columnId}`} className="hover:underline">{column.name}</Link>
                        : column.name}
                      <span className="ml-2 inline-flex gap-1">
                        {column.is_partition_key && (
                          <Badge variant="outline" className="text-[10px] px-1 py-0">
                            {t('detail.panels.columns.partition')}
                          </Badge>
                        )}
                        {column.nullable === false && (
                          <Badge variant="outline" className="text-[10px] px-1 py-0">
                            {t('detail.panels.columns.notNull')}
                          </Badge>
                        )}
                      </span>
                    </TableCell>
                    <TableCell className="py-1.5 text-xs font-mono">{column.data_type ?? '—'}</TableCell>
                    <TableCell className="py-1.5 text-xs text-muted-foreground">
                      {column.description || '—'}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      </CardContent>
    </Card>
  );
}

/** A column's type and flags, and its role in a metric view. */
function ColumnPanel({ asset }: { asset: AssetRead }) {
  const { t } = useTranslation('assets');
  const p = asset.properties ?? {};
  if (!p.data_type && !p.metric_role) return null;
  const flag = (value: unknown) => (value ? t('detail.yes') : t('detail.no'));
  return (
    <Card data-testid="asset-column-panel">
      <CardHeader className="pb-3">
        <CardTitle className="text-base">{t('detail.panels.column.title')}</CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="grid grid-cols-2 md:grid-cols-3 gap-4">
          {p.data_type && (
            <Fact label={t('detail.panels.columns.type')}>
              <span className="font-mono">{p.data_type}</span>
            </Fact>
          )}
          {p.logical_type && p.logical_type !== p.data_type && (
            <Fact label={t('detail.panels.column.logicalType')}>{p.logical_type}</Fact>
          )}
          {p.nullable != null && <Fact label={t('detail.panels.column.nullable')}>{flag(p.nullable)}</Fact>}
          {p.is_primary_key != null && (
            <Fact label={t('detail.panels.column.primaryKey')}>{flag(p.is_primary_key)}</Fact>
          )}
          {p.is_partition_key != null && (
            <Fact label={t('detail.panels.column.partitionKey')}>{flag(p.is_partition_key)}</Fact>
          )}
          {p.metric_role && (
            <Fact label={t('detail.panels.column.metricRole')}>
              {t(`detail.panels.column.role.${p.metric_role === 'measure' ? 'measure' : 'dimension'}`)}
            </Fact>
          )}
          {p.expression && (
            <Fact label={t('detail.panels.column.expression')}>
              <span className="font-mono">{p.expression}</span>
            </Fact>
          )}
          {p.source_path && (
            <Fact label={t('detail.panels.source.path')}>
              <span className="font-mono">{p.source_path}</span>
            </Fact>
          )}
        </dl>
      </CardContent>
    </Card>
  );
}

/** The metric view's definition, with each field linked to its Column asset. */
function MetricViewPanel({ asset, ontologyTypeName, canWrite }: AssetDetailPanelContext) {
  const columnAssets = useColumnAssets(ontologyTypeName, asset.id);
  return (
    <AssetMetricViewCard
      assetId={asset.id}
      assetTypeName={asset.asset_type_name}
      canCheck={canWrite}
      columnAssets={columnAssets}
    />
  );
}

export const tableHandler: AssetDetailHandler = {
  claims: ['schema', ...SOURCE_KEYS],
  panels: (ctx) => [
    { id: 'columns', node: <ColumnsPanel asset={ctx.asset} ontologyTypeName={ctx.ontologyTypeName} /> },
    { id: 'source', node: <SourcePanel asset={ctx.asset} /> },
  ],
};

export const metricViewHandler: AssetDetailHandler = {
  // A metric view's columns are its dimensions and measures, shown with the definition
  claims: ['schema', ...SOURCE_KEYS],
  panels: (ctx) => [
    { id: 'metric-view', node: <MetricViewPanel {...ctx} /> },
    { id: 'source', node: <SourcePanel asset={ctx.asset} /> },
  ],
};

export const columnHandler: AssetDetailHandler = {
  claims: [
    'data_type', 'logical_type', 'nullable', 'is_primary_key', 'is_partition_key',
    'metric_role', 'expression', 'source_path',
  ],
  panels: ({ asset }) => [{ id: 'column', node: <ColumnPanel asset={asset} /> }],
};
