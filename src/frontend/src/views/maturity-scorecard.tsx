import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { Download } from 'lucide-react';
import {
  LoadingSkeleton, SkeletonBlock, SkeletonLine,
} from '@/components/common/list-view-skeleton';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { useApi } from '@/hooks/use-api';
import useBreadcrumbStore from '@/stores/breadcrumb-store';

export interface LevelCount {
  level_order: number;
  name: string;
  color?: string | null;
  count: number;
}

interface Counts {
  total: number;
  evaluated: number;
  never_evaluated: number;
  below_first_level: number;
  at_or_above_first_level: number;
  pct_at_or_above_first_level: number | null;
  levels: LevelCount[];
}

export interface ScorecardGroup extends Counts {
  key: string | null;
  label: string | null;
}

export interface FailingGate {
  policy_id: string | null;
  name: string;
  level_order: number;
  level_name: string | null;
  failing_assets: number;
  not_evaluated_assets: number;
}

export interface Scorecard extends Counts {
  has_levels: boolean;
  group_by: string | null;
  groups: ScorecardGroup[];
  group_total: number;
  top_failing_gates: FailingGate[];
}

interface Domain {
  id: string;
  name: string;
}

type GroupBy = 'domain' | 'catalog' | 'schema';

interface Filters {
  domain: string;
  catalog: string;
  schema: string;
  assetType: string;
}

const ALL = 'all';
const EMPTY_FILTERS: Filters = { domain: ALL, catalog: '', schema: '', assetType: ALL };
// One shade per level, lowest to highest; not tied to the level's configured colour name
const LEVEL_SHADES = [
  'bg-sky-300',
  'bg-sky-400',
  'bg-sky-500',
  'bg-sky-600',
  'bg-sky-700',
  'bg-sky-800',
];

function scorecardQuery(filters: Filters, groupBy: GroupBy | null): URLSearchParams {
  const q = new URLSearchParams();
  if (groupBy) q.set('group_by', groupBy);
  if (filters.domain !== ALL) q.set('domain', filters.domain);
  if (filters.catalog.trim()) q.set('catalog', filters.catalog.trim());
  if (filters.catalog.trim() && filters.schema.trim()) q.set('schema', filters.schema.trim());
  if (filters.assetType !== ALL) q.set('asset_type', filters.assetType);
  return q;
}

function pct(value: number | null): string {
  return value === null ? '-' : `${value.toFixed(1)}%`;
}

function Distribution({ card }: { card: Counts }) {
  const { t } = useTranslation('maturity-scorecard');
  const segments = [
    ...card.levels.map((lv, i) => ({
      key: `l${lv.level_order}`,
      label: lv.name,
      count: lv.count,
      cls: LEVEL_SHADES[Math.min(i, LEVEL_SHADES.length - 1)],
    })),
    {
      key: 'below',
      label: t('distribution.belowFirst'),
      count: card.below_first_level,
      cls: 'bg-amber-400',
    },
    {
      key: 'never',
      label: t('distribution.neverEvaluated'),
      count: card.never_evaluated,
      cls: 'bg-muted-foreground/30',
    },
  ];
  return (
    <div className="space-y-3" data-testid="scorecard-distribution">
      <div
        className="flex h-4 w-full overflow-hidden rounded bg-muted"
        role="img"
        aria-label={t('distribution.title')}
      >
        {segments
          .filter((s) => s.count > 0)
          .map((s) => (
            <div
              key={s.key}
              className={s.cls}
              style={{ width: `${(100 * s.count) / Math.max(card.total, 1)}%` }}
              title={`${s.label}: ${s.count}`}
            />
          ))}
      </div>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
        {segments.map((s) => (
          <li key={s.key} className="flex items-center gap-1.5">
            <span className={`inline-block h-2.5 w-2.5 rounded-sm ${s.cls}`} />
            {s.label}: <span className="font-medium">{s.count}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function MaturityScorecard() {
  const { t } = useTranslation(['maturity-scorecard', 'common']);
  const api = useApi();
  const setStaticSegments = useBreadcrumbStore((s) => s.setStaticSegments);

  const [domains, setDomains] = useState<Domain[]>([]);
  const [draft, setDraft] = useState<Filters>(EMPTY_FILTERS);
  const [applied, setApplied] = useState<Filters>(EMPTY_FILTERS);
  const [groupBy, setGroupBy] = useState<GroupBy>('domain');
  const [card, setCard] = useState<Scorecard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setStaticSegments([{ label: t('maturity-scorecard:title') }]);
    return () => setStaticSegments([]);
  }, [setStaticSegments, t]);

  useEffect(() => {
    let live = true;
    api.get<Domain[]>('/api/data-domains').then((res) => {
      if (live && !res.error && Array.isArray(res.data)) setDomains(res.data);
    });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let live = true;
    void (async () => {
      const res = await api.get<Scorecard>(
        `/api/maturity-scorecard/assets?${scorecardQuery(applied, groupBy)}`
      );
      if (!live) return;
      if (res.error || !res.data) {
        setCard(null);
        setError(
          res.errorCode
            ? t(`maturity-scorecard:errors.${res.errorCode}`, { defaultValue: res.error ?? '' })
            : t('maturity-scorecard:states.error')
        );
      } else {
        setCard(res.data);
      }
      setLoading(false);
    })();
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [applied, groupBy, reloadKey, t]);

  const refresh = (next?: { filters?: Filters; groupBy?: GroupBy }) => {
    setLoading(true);
    setError(null);
    if (next?.filters) setApplied(next.filters);
    if (next?.groupBy) setGroupBy(next.groupBy);
    setReloadKey((k) => k + 1);
  };

  const exportHref = useMemo(
    () =>
      `/api/maturity-scorecard/assets/export?kind=breakdown&${scorecardQuery(applied, groupBy)}`,
    [applied, groupBy]
  );
  const firstLevel = card?.levels[0];
  const groupLabel = (g: ScorecardGroup) => {
    if (g.label) return g.label;
    return groupBy === 'domain'
      ? t('maturity-scorecard:breakdown.noDomain')
      : t('maturity-scorecard:breakdown.unknown');
  };

  return (
    <div className="container mx-auto space-y-6 py-6" data-testid="maturity-scorecard">
      <div>
        <h1 className="text-3xl font-bold">{t('maturity-scorecard:title')}</h1>
        <p className="mt-1 text-muted-foreground">{t('maturity-scorecard:description')}</p>
      </div>

      <Card>
        <CardContent className="flex flex-wrap items-end gap-4 pt-6">
          <div className="min-w-40 flex-1 space-y-1.5">
            <Label>{t('maturity-scorecard:filters.domain')}</Label>
            <Select value={draft.domain} onValueChange={(v) => setDraft({ ...draft, domain: v })}>
              <SelectTrigger aria-label={t('maturity-scorecard:filters.domain')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL}>{t('maturity-scorecard:filters.allDomains')}</SelectItem>
                {domains.map((d) => (
                  <SelectItem key={d.id} value={d.id}>
                    {d.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="min-w-40 flex-1 space-y-1.5">
            <Label htmlFor="sc-catalog">{t('maturity-scorecard:filters.catalog')}</Label>
            <Input
              id="sc-catalog"
              value={draft.catalog}
              onChange={(e) => setDraft({ ...draft, catalog: e.target.value })}
            />
          </div>
          <div className="min-w-40 flex-1 space-y-1.5">
            <Label htmlFor="sc-schema">{t('maturity-scorecard:filters.schema')}</Label>
            <Input
              id="sc-schema"
              value={draft.schema}
              disabled={!draft.catalog.trim()}
              title={
                draft.catalog.trim()
                  ? undefined
                  : t('maturity-scorecard:filters.schemaNeedsCatalog')
              }
              onChange={(e) => setDraft({ ...draft, schema: e.target.value })}
            />
          </div>
          <div className="min-w-40 flex-1 space-y-1.5">
            <Label>{t('maturity-scorecard:filters.assetType')}</Label>
            <Select
              value={draft.assetType}
              onValueChange={(v) => setDraft({ ...draft, assetType: v })}
            >
              <SelectTrigger aria-label={t('maturity-scorecard:filters.assetType')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL}>{t('maturity-scorecard:filters.allTypes')}</SelectItem>
                {['table', 'view', 'metric_view'].map((k) => (
                  <SelectItem key={k} value={k}>
                    {t(`maturity-scorecard:filters.types.${k}`)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex items-end gap-2">
            <Button onClick={() => refresh({ filters: draft })}>
              {t('maturity-scorecard:filters.apply')}
            </Button>
            <Button
              variant="outline"
              onClick={() => {
                setDraft(EMPTY_FILTERS);
                refresh({ filters: EMPTY_FILTERS });
              }}
            >
              {t('maturity-scorecard:filters.reset')}
            </Button>
          </div>
        </CardContent>
      </Card>

      {loading && !card && (
        <div data-testid="scorecard-loading">
          <LoadingSkeleton
            label={t('maturity-scorecard:states.loading')}
            contentClassName="space-y-3"
          >
            <SkeletonBlock height="h-24" className="rounded-lg" />
            <SkeletonLine width="w-2/3" />
            <SkeletonLine width="w-1/2" />
          </LoadingSkeleton>
        </div>
      )}

      {error && (
        <div
          className="flex items-center gap-3 text-destructive"
          role="alert"
          data-testid="scorecard-error"
        >
          {error}
          <Button variant="outline" size="sm" onClick={() => refresh()}>
            {t('maturity-scorecard:states.retry')}
          </Button>
        </div>
      )}

      {card && !error && !card.has_levels && (
        <p className="text-muted-foreground" data-testid="scorecard-no-levels">
          {t('maturity-scorecard:states.noLevels')}
        </p>
      )}

      {card && !error && card.has_levels && (
        <>
          <div className="grid gap-4 md:grid-cols-4">
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t('maturity-scorecard:summary.atOrAboveFirst')}</CardDescription>
                <CardTitle className="text-3xl" data-testid="scorecard-pct">
                  {pct(card.pct_at_or_above_first_level)}
                </CardTitle>
              </CardHeader>
              <CardContent className="text-sm text-muted-foreground">
                {firstLevel ? `${firstLevel.name} · ` : ''}
                {t('maturity-scorecard:summary.ofTotal', { total: card.total })}
              </CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t('maturity-scorecard:summary.total')}</CardDescription>
                <CardTitle className="text-3xl" data-testid="scorecard-total">
                  {card.total}
                </CardTitle>
              </CardHeader>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t('maturity-scorecard:summary.belowFirst')}</CardDescription>
                <CardTitle className="text-3xl">{card.below_first_level}</CardTitle>
              </CardHeader>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t('maturity-scorecard:summary.neverEvaluated')}</CardDescription>
                <CardTitle className="text-3xl" data-testid="scorecard-never">
                  {card.never_evaluated}
                </CardTitle>
              </CardHeader>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>{t('maturity-scorecard:distribution.title')}</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <Distribution card={card} />
              {card.never_evaluated > 0 && (
                <p className="text-sm text-muted-foreground">
                  {t('maturity-scorecard:neverHint')}{' '}
                  <Link className="underline" to="/settings/maturity-levels">
                    {t('maturity-scorecard:neverHintLink')}
                  </Link>
                </p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex flex-row items-center justify-between gap-4">
              <CardTitle>
                {t('maturity-scorecard:breakdown.title', {
                  group: t(`maturity-scorecard:groupBy.${groupBy}`).toLowerCase(),
                })}
              </CardTitle>
              <div className="flex items-center gap-2">
                <Select value={groupBy} onValueChange={(v) => refresh({ groupBy: v as GroupBy })}>
                  <SelectTrigger
                    className="w-40"
                    aria-label={t('maturity-scorecard:groupBy.label')}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {(['domain', 'catalog', 'schema'] as GroupBy[]).map((g) => (
                      <SelectItem key={g} value={g}>
                        {t(`maturity-scorecard:groupBy.${g}`)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Button variant="outline" asChild>
                  <a href={exportHref} download data-testid="scorecard-export">
                    <Download className="mr-2 h-4 w-4" />
                    {t('maturity-scorecard:breakdown.export')}
                  </a>
                </Button>
              </div>
            </CardHeader>
            <CardContent>
              {card.groups.length === 0 ? (
                <p className="text-muted-foreground">{t('maturity-scorecard:breakdown.empty')}</p>
              ) : (
                <Table
                  data-testid="scorecard-breakdown"
                  className="[&_td]:px-2 [&_th]:px-2"
                >
                  <TableHeader>
                    <TableRow>
                      <TableHead className="whitespace-normal">
                        {t('maturity-scorecard:breakdown.group')}
                      </TableHead>
                      <TableHead className="whitespace-normal text-right">
                        {t('maturity-scorecard:breakdown.total')}
                      </TableHead>
                      <TableHead className="whitespace-normal text-right">
                        {t('maturity-scorecard:breakdown.never')}
                      </TableHead>
                      <TableHead className="whitespace-normal text-right">
                        {t('maturity-scorecard:breakdown.below')}
                      </TableHead>
                      {card.levels.map((lv) => (
                        <TableHead
                          key={lv.level_order}
                          className="whitespace-normal text-right"
                        >
                          {lv.name}
                        </TableHead>
                      ))}
                      <TableHead className="whitespace-normal text-right">
                        {t('maturity-scorecard:breakdown.pct')}
                      </TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {card.groups.map((g) => (
                      <TableRow key={g.key ?? '__none__'}>
                        <TableCell className="font-medium">{groupLabel(g)}</TableCell>
                        <TableCell className="text-right">{g.total}</TableCell>
                        <TableCell className="text-right">{g.never_evaluated}</TableCell>
                        <TableCell className="text-right">{g.below_first_level}</TableCell>
                        {g.levels.map((lv) => (
                          <TableCell key={lv.level_order} className="text-right">
                            {lv.count}
                          </TableCell>
                        ))}
                        <TableCell className="text-right">
                          {pct(g.pct_at_or_above_first_level)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
              {card.group_total > card.groups.length && (
                <p className="mt-2 text-sm text-muted-foreground">
                  {t('maturity-scorecard:breakdown.showing', {
                    shown: card.groups.length,
                    total: card.group_total,
                  })}
                </p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>{t('maturity-scorecard:gates.title')}</CardTitle>
              <CardDescription>{t('maturity-scorecard:gates.description')}</CardDescription>
            </CardHeader>
            <CardContent>
              {card.top_failing_gates.length === 0 ? (
                <p className="text-muted-foreground">{t('maturity-scorecard:gates.empty')}</p>
              ) : (
                <Table data-testid="scorecard-gates">
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t('maturity-scorecard:gates.gate')}</TableHead>
                      <TableHead>{t('maturity-scorecard:gates.level')}</TableHead>
                      <TableHead className="text-right">
                        {t('maturity-scorecard:gates.failing')}
                      </TableHead>
                      <TableHead className="text-right">
                        {t('maturity-scorecard:gates.notEvaluated')}
                      </TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {card.top_failing_gates.map((g) => (
                      <TableRow key={`${g.policy_id ?? g.name}-${g.level_order}`}>
                        <TableCell className="font-medium">{g.name}</TableCell>
                        <TableCell>{g.level_name ?? g.level_order}</TableCell>
                        <TableCell className="text-right">{g.failing_assets}</TableCell>
                        <TableCell className="text-right">{g.not_evaluated_assets}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
