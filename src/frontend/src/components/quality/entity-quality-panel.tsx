import React from 'react';
import { useReportContentState, type OnContentState } from '@/hooks/use-report-content-state';
import { useTranslation } from 'react-i18next';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Table, TableHeader, TableRow, TableHead, TableBody, TableCell } from '@/components/ui/table';
import { Label } from '@/components/ui/label';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Separator } from '@/components/ui/separator';
import { Plus, RefreshCcw, Trash2, Pencil } from 'lucide-react';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { useToast } from '@/hooks/use-toast';
import { ContentSkeleton } from '@/components/common/content-skeleton';
import type {
  EntityKind,
  QualityItem,
  QualityItemCreate,
  QualitySummary,
  QualityDimension,
  QualitySource,
  DqRunGateState,
} from '@/types/quality';
import {
  QUALITY_DIMENSIONS,
  QUALITY_SOURCES,
  dimensionColors,
  scoreColor,
} from '@/types/quality';
import { errorText } from '@/lib/error-text';
import { serverErrorText } from '@/lib/server-error-text';

// Stands in for the measurements while they load (see ContentSkeleton)
const sampleQuality = (id: string, title: string, score: number): QualityItem => ({
  id, entity_id: 'sample', entity_type: 'data_product' as EntityKind, title, dimension: 'completeness', source: 'manual',
  score_percent: score, measured_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
});
const QUALITY_SAMPLE: QualityItem[] = [sampleQuality('q1', 'Sample completeness check', 98), sampleQuality('q2', 'Null rate', 91)];

type Props = {
  entityId: string;
  entityType: EntityKind;
  /** If set, uses the product aggregation endpoint instead of the per-entity one. */
  productAggregation?: boolean;
  /** Reports whether the panel has quality data (see `SectionGate`). */
  onContentState?: OnContentState;
  /** An asset's failed maturity gate on its last data quality run (#2125): a stale hint. */
  dqRunGate?: DqRunGateState;
  /** Called after the user saved, deleted or refreshed measurements (the asset's maturity reloads). */
  onItemsChanged?: () => void;
};

function fmtDate(iso: string) {
  try { return new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }); }
  catch { return iso; }
}

/** The rule and the column a measurement measured (#898), under its title. */
const MeasuredTarget: React.FC<{ item: QualityItem }> = ({ item }) => {
  const { t } = useTranslation(['metadata']);
  const parts: string[] = [];
  if (item.check_id) parts.push(t('metadata:quality.target.rule', { name: item.check_name || item.check_id }));
  else if (item.check_fingerprint) parts.push(t('metadata:quality.target.ruleRemoved'));
  if (item.property_id) parts.push(t('metadata:quality.target.column', { name: item.property_name || item.property_id }));
  if (parts.length === 0) return null;
  return (
    <div className="text-xs font-normal text-muted-foreground" data-testid="quality-item-target">
      {parts.join(' · ')}
    </div>
  );
};

const EntityQualityPanel: React.FC<Props> = ({ entityId, entityType, productAggregation, onContentState, dqRunGate, onItemsChanged }) => {
  const { t } = useTranslation(['metadata', 'common']);
  const [items, setItems] = React.useState<QualityItem[]>([]);
  const [summary, setSummary] = React.useState<QualitySummary | null>(null);
  const [loading, setLoading] = React.useState(true);

  const [showForm, setShowForm] = React.useState(false);
  const [editing, setEditing] = React.useState<QualityItem | null>(null);
  const [form, setForm] = React.useState<Partial<QualityItemCreate>>({
    entity_id: entityId,
    entity_type: entityType,
    dimension: 'completeness',
    source: 'manual',
  });
  const [errors, setErrors] = React.useState<Record<string, string>>({});
  const { toast } = useToast();

  const fetchData = React.useCallback(async () => {
    setLoading(true);
    try {
      const listP = fetch(`/api/entities/${entityType}/${entityId}/quality-items?limit=50`).then(r => r.json());
      const sumUrl = productAggregation
        ? `/api/data-products/${entityId}/quality-summary`
        : `/api/entities/${entityType}/${entityId}/quality-items/summary`;
      const sumP = fetch(sumUrl).then(r => r.json());
      const [list, sum] = await Promise.all([listP, sumP]);
      setItems(Array.isArray(list) ? list : []);
      setSummary(sum || null);
    } catch (e: any) {
      toast({ title: t('metadata:quality.messages.loadFailed'), description: errorText(e), variant: 'destructive' });
    } finally { setLoading(false); }
  }, [entityId, entityType, productAggregation, toast]);

  React.useEffect(() => { fetchData(); }, [fetchData]);

  useReportContentState(
    onContentState,
    loading ? 'loading' : items.length > 0 || (summary?.items_count ?? 0) > 0 ? 'content' : 'empty',
  );

  const overallPct = summary?.overall_score_percent ?? 0;
  const byDim = summary?.by_dimension || {};
  const bySource = summary?.by_source || {};

  // Circular gauge via conic-gradient (score portion colored, rest grey)
  const gaugeStyle: React.CSSProperties = {
    width: 64, height: 64, borderRadius: '50%',
    background: `conic-gradient(${scoreColor(overallPct)} 0% ${overallPct}%, #e5e7eb ${overallPct}% 100%)`,
    display: 'flex', alignItems: 'center', justifyContent: 'center',
  };

  const resetForm = () => {
    setEditing(null);
    setErrors({});
    setForm({
      entity_id: entityId,
      entity_type: entityType,
      dimension: 'completeness',
      source: 'manual',
    });
  };

  const openCreate = () => { resetForm(); setShowForm(true); };
  const openEdit = (it: QualityItem) => {
    setEditing(it);
    setErrors({});
    setForm({
      entity_id: entityId,
      entity_type: entityType,
      title: it.title ?? undefined,
      description: it.description ?? undefined,
      dimension: it.dimension,
      source: it.source,
      score_percent: it.score_percent,
      checks_passed: it.checks_passed ?? undefined,
      checks_total: it.checks_total ?? undefined,
      measured_at: it.measured_at,
    });
    setShowForm(true);
  };

  const validate = (payload: Partial<QualityItemCreate>) => {
    const errs: Record<string, string> = {};
    if (!payload.dimension) errs.dimension = t('metadata:quality.validation.required');
    if (payload.score_percent == null || Number.isNaN(payload.score_percent)) errs.score_percent = t('metadata:quality.validation.required');
    else if (payload.score_percent < 0 || payload.score_percent > 100) errs.score_percent = t('metadata:quality.validation.range');
    return errs;
  };

  const submit = async () => {
    const payload = { ...form } as QualityItemCreate;
    const errs = validate(payload);
    if (Object.keys(errs).length > 0) {
      setErrors(errs);
      toast({ title: t('metadata:quality.messages.missingFields'), variant: 'destructive' });
      return;
    }

    try {
      if (editing) {
        const resp = await fetch(`/api/quality-items/${editing.id}`, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!resp.ok) { const body = await resp.text(); throw new Error(serverErrorText(body) ?? body); }
      } else {
        const resp = await fetch(`/api/entities/${entityType}/${entityId}/quality-items`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!resp.ok) { const body = await resp.text(); throw new Error(serverErrorText(body) ?? body); }
      }
      toast({ title: editing ? t('metadata:quality.messages.updated') : t('metadata:quality.messages.added') });
      setShowForm(false); resetForm(); fetchData(); onItemsChanged?.();
    } catch (e: any) {
      toast({ title: t('metadata:quality.messages.saveFailed'), description: errorText(e), variant: 'destructive' });
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-xl flex items-center gap-2">{t('metadata:quality.title')}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Button size="icon" variant="ghost" data-testid="quality-refresh" onClick={() => { fetchData(); onItemsChanged?.(); }}><RefreshCcw className="h-4 w-4" /></Button>
            {summary?.measured_at && (entityType === 'asset' ? (
              // An asset's last data quality run, the one its maturity gates read (#2125)
              <span className="text-xs text-muted-foreground" data-testid="quality-last-dq-run">
                {t('metadata:quality.lastDqRun', {
                  date: fmtDate(summary.measured_at), source: summary.measured_source ?? '—',
                })}
              </span>
            ) : (
              <span className="text-xs text-muted-foreground">{t('metadata:quality.lastMeasured', { date: fmtDate(summary.measured_at) })}</span>
            ))}
            {entityType === 'asset' && dqRunGate && (
              <span className="text-xs font-medium text-amber-700 dark:text-amber-400" data-testid="quality-dq-stale">
                {dqRunGate.code === 'maturity_dq_no_run'
                  ? t('metadata:quality.dqNoRun')
                  : t('metadata:quality.dqRunStale', { count: dqRunGate.days ?? 0 })}
              </span>
            )}
          </div>
          <div className="flex items-center gap-4">
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <div style={gaugeStyle} aria-label={t('metadata:quality.gaugeAria')} className="border border-border">
                    <div className="bg-background rounded-full w-10 h-10 flex items-center justify-center text-xs font-bold"
                      style={{ color: scoreColor(overallPct) }}>
                      {overallPct.toFixed(0)}%
                    </div>
                  </div>
                </TooltipTrigger>
                <TooltipContent className="space-y-1">
                  <div className="text-xs font-medium mb-1">{t('metadata:quality.byDimension')}</div>
                  {Object.entries(byDim).length === 0 ? (
                    <div className="text-xs text-muted-foreground">{t('metadata:quality.noMeasurements')}</div>
                  ) : (
                    <div className="space-y-1">
                      {Object.entries(byDim).map(([k, v]) => (
                        <div key={k} className="flex items-center justify-between gap-3 text-xs">
                          <div className="flex items-center gap-2">
                            <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ backgroundColor: dimensionColors[k as QualityDimension] || '#999' }} />
                            <span className="capitalize">{k}</span>
                          </div>
                          <div className="font-medium">{v.toFixed(1)}%</div>
                        </div>
                      ))}
                    </div>
                  )}
                </TooltipContent>
              </Tooltip>
            </TooltipProvider>
            <div className="text-right">
              <div className="text-xs text-muted-foreground">{t('metadata:quality.overallScore')}</div>
              <div className="text-lg font-semibold" style={{ color: scoreColor(overallPct) }}>
                {overallPct.toFixed(1)}%
              </div>
              {Object.keys(bySource).length > 0 && (
                // each source's own score (#1102): the overall score combines them
                <div className="text-xs text-muted-foreground" data-testid="quality-by-source"
                  title={t('metadata:quality.bySourceHint')}>
                  {t('metadata:quality.bySource')}:{' '}
                  {Object.entries(bySource).map(([src, v]) => `${src} ${v.toFixed(1)}%`).join(' · ')}
                </div>
              )}
            </div>
            <Button size="sm" onClick={openCreate}><Plus className="h-4 w-4 mr-2" /> {t('metadata:quality.addMeasurement')}</Button>
          </div>
        </div>

        <Separator />

        {/* While loading, a sample in skeleton mode (ContentSkeleton) */}
        <ContentSkeleton
          loading={loading}
          empty={items.length === 0}
          emptyMessage={<div className="text-sm text-muted-foreground">{t('metadata:quality.noMeasurementsRecorded')}</div>}
        >
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t('metadata:quality.table.title')}</TableHead>
                <TableHead>{t('metadata:quality.table.dimension')}</TableHead>
                <TableHead>{t('metadata:quality.table.source')}</TableHead>
                <TableHead>{t('metadata:quality.table.score')}</TableHead>
                <TableHead>{t('metadata:quality.table.measured')}</TableHead>
                <TableHead className="w-24">{t('common:labels.actions')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(loading ? QUALITY_SAMPLE : items).map(it => (
                <TableRow key={it.id}>
                  <TableCell className="font-medium">
                    {it.title || '—'}
                    <MeasuredTarget item={it} />
                  </TableCell>
                  <TableCell>
                    <div className="flex items-center gap-2 text-xs">
                      <span className="inline-block h-3 w-3 rounded-full" style={{ backgroundColor: dimensionColors[it.dimension] || '#999' }} />
                      <span className="capitalize">{it.dimension}</span>
                    </div>
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground capitalize">{it.source}</TableCell>
                  <TableCell>
                    <span className="text-xs font-medium" style={{ color: scoreColor(it.score_percent) }}>
                      {it.score_percent.toFixed(1)}%
                      {it.checks_total != null && <span className="text-muted-foreground ml-1">({it.checks_passed ?? 0}/{it.checks_total})</span>}
                    </span>
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">{fmtDate(it.measured_at)}</TableCell>
                  <TableCell>
                    <div className="flex gap-1">
                      <Button variant="ghost" size="icon" onClick={() => openEdit(it)}><Pencil className="h-4 w-4" /></Button>
                      <Button variant="ghost" size="icon" className="text-destructive hover:text-destructive"
                        onClick={async () => {
                          const resp = await fetch(`/api/quality-items/${it.id}`, { method: 'DELETE' });
                          if (resp.ok) { toast({ title: t('metadata:quality.messages.deleted') }); fetchData(); onItemsChanged?.(); }
                          else { toast({ title: t('metadata:quality.messages.deleteFailed'), description: await resp.text(), variant: 'destructive' }); }
                        }}>
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </ContentSkeleton>

        {/* Create / Edit dialog */}
        <Dialog open={showForm} onOpenChange={setShowForm}>
          <DialogContent className="max-w-xl">
            <DialogHeader><DialogTitle>{editing ? t('metadata:quality.editMeasurement') : t('metadata:quality.addMeasurement')}</DialogTitle></DialogHeader>
            <div className="grid gap-3">
              <div>
                <Label htmlFor="q-title">{t('metadata:quality.form.title')}</Label>
                <Input id="q-title" value={form.title || ''} onChange={e => setForm({ ...form, title: e.target.value })} />
              </div>
              <div>
                <Label htmlFor="q-desc">{t('common:labels.description')}</Label>
                <Input id="q-desc" value={form.description || ''} onChange={e => setForm({ ...form, description: e.target.value })} />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <Label>{t('metadata:quality.form.dimension')} <span className="text-destructive">*</span></Label>
                  <Select value={form.dimension || 'completeness'} onValueChange={v => setForm({ ...form, dimension: v as QualityDimension })}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {QUALITY_DIMENSIONS.map(d => <SelectItem key={d} value={d} className="capitalize">{d}</SelectItem>)}
                    </SelectContent>
                  </Select>
                  {errors.dimension && <div className="text-xs text-destructive mt-1">{errors.dimension}</div>}
                </div>
                <div>
                  <Label>{t('metadata:quality.form.source')}</Label>
                  <Select value={form.source || 'manual'} onValueChange={v => setForm({ ...form, source: v as QualitySource })}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {QUALITY_SOURCES.map(s => <SelectItem key={s} value={s}>{s}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              <div className="grid grid-cols-3 gap-2">
                <div>
                  <Label htmlFor="q-score">{t('metadata:quality.form.score')} <span className="text-destructive">*</span></Label>
                  <Input id="q-score" type="number" min={0} max={100} step={0.1}
                    value={form.score_percent ?? ''} onChange={e => setForm({ ...form, score_percent: Number(e.target.value) })} />
                  {errors.score_percent && <div className="text-xs text-destructive mt-1">{errors.score_percent}</div>}
                </div>
                <div>
                  <Label htmlFor="q-passed">{t('metadata:quality.form.checksPassed')}</Label>
                  <Input id="q-passed" type="number" min={0}
                    value={form.checks_passed ?? ''} onChange={e => setForm({ ...form, checks_passed: e.target.value ? Number(e.target.value) : undefined })} />
                </div>
                <div>
                  <Label htmlFor="q-total">{t('metadata:quality.form.checksTotal')}</Label>
                  <Input id="q-total" type="number" min={0}
                    value={form.checks_total ?? ''} onChange={e => setForm({ ...form, checks_total: e.target.value ? Number(e.target.value) : undefined })} />
                </div>
              </div>
              <div className="flex justify-end gap-2">
                <Button variant="outline" onClick={() => setShowForm(false)}>{t('common:actions.cancel')}</Button>
                <Button onClick={submit} disabled={form.score_percent == null}>{t('common:actions.save')}</Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>
      </CardContent>
    </Card>
  );
};

export default EntityQualityPanel;
