import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, ChevronDown, ChevronRight, Link2, RotateCcw, Trash2, X } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { ActionSpinner } from '@/components/ui/action-spinner';
import { ContentSkeleton } from '@/components/common/content-skeleton';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import {
  ALIGNMENT_LINK_TYPES,
  type AlignmentLinkType,
  type AlignmentSignal,
  type AlignmentSuggestion,
  type ConceptAlignmentResponse,
} from '@/types/concept-alignment';

const BASE = '/api/concept-alignments';

const SAMPLE: ConceptAlignmentResponse = {
  concept_iri: 'sample',
  concept_label: 'Sample concept',
  rejected_count: 0,
  accepted: [],
  run: { embedding_used: false, candidates_considered: 0 },
  suggestions: [
    {
      source_iri: 'sample',
      target_iri: 'sample-target',
      target_label: 'Sample target concept',
      target_definition: '',
      target_collection: 'Sample collection',
      target_origin: 'collection',
      link_type: 'skos:closeMatch',
      score: 0.8,
      evidence_coverage: 0.7,
      rank_score: 0.7,
      low_evidence: false,
      signals: [],
      demotions: [],
      rationale: '',
    },
  ],
};

const typeKey = (lt?: string | null) => (lt ?? '').replace('skos:', '');

const pct = (n: number | null | undefined) => `${Math.round((n ?? 0) * 100)}%`;

interface ConceptAlignmentPanelProps {
  conceptIri: string;
  /** READ_WRITE on the semantic models feature: accept, reject, take back, reset. */
  canDecide: boolean;
  onOpenConcept?: (iri: string) => void;
  /** Called after an accepted link was stored or removed, to refresh related panels. */
  onChanged?: () => void;
}

export function ConceptAlignmentPanel({
  conceptIri,
  canDecide,
  onOpenConcept,
  onChanged,
}: ConceptAlignmentPanelProps) {
  const { t } = useTranslation(['semantic-models', 'common']);
  const { get, post, delete: del } = useApi();
  const { toast } = useToast();

  const [data, setData] = useState<ConceptAlignmentResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [typeChoice, setTypeChoice] = useState<Record<string, AlignmentLinkType>>({});
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  // A decision bumps the nonce: the list reloads in place, without the skeleton.
  const [reloadNonce, setReloadNonce] = useState(0);
  const load = useCallback(() => setReloadNonce((n) => n + 1), []);

  // The page mounts the panel with key={conceptIri}, so a new concept starts with clean state.
  useEffect(() => {
    if (!conceptIri) return;
    let cancelled = false;
    get<ConceptAlignmentResponse>(`${BASE}/concept?iri=${encodeURIComponent(conceptIri)}`)
      .then((res) => {
        if (cancelled) return;
        if (res.error || !res.data) {
          setFailed(true);
          setData(null);
        } else {
          setFailed(false);
          setData({
            ...res.data,
            suggestions: res.data.suggestions ?? [],
            accepted: res.data.accepted ?? [],
          });
        }
      })
      .catch(() => {
        if (cancelled) return;
        setFailed(true);
        setData(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [conceptIri, get, reloadNonce]);

  const fail = (code: string | null | undefined, fallback?: string | null) =>
    toast({
      variant: 'destructive',
      title: t('semantic-models:conceptAlignment.actionFailed', 'Could not save the decision'),
      description: code
        ? t(`semantic-models:conceptAlignment.errors.${code}`, fallback || code)
        : fallback || undefined,
    });

  const accept = async (s: AlignmentSuggestion) => {
    const chosen = typeChoice[s.target_iri] ?? s.link_type;
    setBusy(s.target_iri);
    const res = await post(`${BASE}/accept`, {
      source_iri: s.source_iri,
      target_iri: s.target_iri,
      link_type: chosen,
    });
    setBusy(null);
    if (res.error) return fail(res.errorCode, res.error);
    toast({
      title: t('semantic-models:conceptAlignment.accepted', 'Alignment saved'),
      description: `${linkTypeText(chosen)}: ${s.target_label}`,
    });
    load();
    onChanged?.();
  };

  const reject = async (s: AlignmentSuggestion) => {
    setBusy(s.target_iri);
    const res = await post(`${BASE}/reject`, {
      source_iri: s.source_iri,
      target_iri: s.target_iri,
    });
    setBusy(null);
    if (res.error) return fail(res.errorCode, res.error);
    load();
  };

  const remove = async (sourceIri: string, targetIri: string) => {
    setBusy(targetIri);
    const res = await del(
      `${BASE}/accepted?${new URLSearchParams({ source_iri: sourceIri, target_iri: targetIri })}`
    );
    setBusy(null);
    if (res.error) return fail(res.errorCode, res.error);
    load();
    onChanged?.();
  };

  const reset = async () => {
    setBusy('reset');
    const res = await post(`${BASE}/reset-rejections`, { concept_iri: conceptIri });
    setBusy(null);
    if (res.error) return fail(res.errorCode, res.error);
    load();
  };

  const linkTypeText = (lt: string) =>
    t(`semantic-models:conceptAlignment.linkType.${typeKey(lt)}`, lt);

  const signalName = (s: AlignmentSignal) =>
    t(`semantic-models:conceptAlignment.signal.${s.name}`, s.name);

  const notInformative = (s: AlignmentSignal) =>
    t(
      `semantic-models:conceptAlignment.notInformative.${s.reason_code ?? 'unknown'}`,
      'Does not apply to this pair'
    );

  const title = t('semantic-models:conceptAlignment.title', 'Suggested alignments');
  const header = (
    <div className="flex items-center gap-2 mb-2">
      <Link2 className="h-4 w-4 text-muted-foreground" />
      <h3 className="text-sm font-medium">{title}</h3>
    </div>
  );

  if (!loading && failed) {
    return (
      <div className="rounded-lg border bg-card p-3" data-testid="concept-alignment-panel">
        {header}
        <p className="text-xs text-muted-foreground">
          {t(
            'semantic-models:conceptAlignment.unavailable',
            'Alignment suggestions are unavailable.'
          )}
        </p>
      </div>
    );
  }

  const shown = loading ? SAMPLE : data;
  const suggestions = shown?.suggestions ?? [];
  const accepted = shown?.accepted ?? [];
  const rejectedCount = shown?.rejected_count ?? 0;
  const run = shown?.run;

  return (
    <div className="rounded-lg border bg-card p-3" data-testid="concept-alignment-panel">
      {header}
      <ContentSkeleton loading={loading}>
        <div className="space-y-3">
          <p className="text-xs text-muted-foreground">
            {run?.embedding_used
              ? t(
                  'semantic-models:conceptAlignment.basisWithEmbeddings',
                  'Compared by names, synonyms, parents, definitions and embeddings. ' +
                    'Nothing is linked until you accept.'
                )
              : t(
                  'semantic-models:conceptAlignment.basisLexical',
                  'Compared by names, synonyms, parents and definitions (embeddings are not ' +
                    'available). Nothing is linked until you accept.'
                )}
          </p>

          {accepted.length > 0 && (
            <ul className="space-y-1" data-testid="concept-alignment-accepted">
              {accepted.map((a) => {
                // The link is stored in the direction it was made; from the other end a broadMatch
                // reads as its inverse (narrower), exact and close matches are symmetric.
                const incoming = a.target_iri === conceptIri;
                const otherIri = incoming ? a.source_iri : a.target_iri;
                const shownType =
                  incoming && a.link_type === 'skos:broadMatch' ? 'skos:narrowMatch' : a.link_type;
                return (
                  <li key={a.id} className="flex items-center gap-2 text-xs">
                    <Badge variant="secondary" className="text-[10px]">
                      {t(
                        `semantic-models:conceptAlignment.linkType.${typeKey(shownType)}`,
                        shownType ?? ''
                      )}
                    </Badge>
                    {a.concept_missing ? (
                      <span
                        className="truncate text-muted-foreground"
                        data-testid="concept-alignment-missing"
                        title={otherIri}
                      >
                        {a.target_label || otherIri}
                        {' ('}
                        {t(
                          'semantic-models:conceptAlignment.conceptMissing',
                          'Concept no longer loaded'
                        )}
                        {')'}
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="truncate text-left hover:underline"
                        onClick={() => onOpenConcept?.(otherIri)}
                      >
                        {a.target_label || otherIri}
                      </button>
                    )}
                    {canDecide && (
                      <Button
                        type="button"
                        size="icon"
                        variant="ghost"
                        className="ml-auto h-6 w-6"
                        aria-label={t('semantic-models:conceptAlignment.remove', 'Remove link')}
                        disabled={busy !== null}
                        onClick={() => void remove(a.source_iri, a.target_iri)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          {suggestions.length === 0 ? (
            <p className="text-xs text-muted-foreground" data-testid="concept-alignment-empty">
              {t(
                'semantic-models:conceptAlignment.none',
                'No alignment suggestions for this concept.'
              )}
            </p>
          ) : (
            <ul className="space-y-2">
              {suggestions.map((s) => {
                const chosen = typeChoice[s.target_iri] ?? s.link_type;
                const open = !!expanded[s.target_iri];
                return (
                  <li
                    key={s.target_iri}
                    className="rounded-md border p-2 space-y-1.5"
                    data-testid="concept-alignment-suggestion"
                  >
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <button
                        type="button"
                        className="font-medium hover:underline text-left"
                        onClick={() => onOpenConcept?.(s.target_iri)}
                      >
                        {s.target_label}
                      </button>
                      <Badge variant="outline" className="text-[10px]">
                        {s.target_origin === 'bundled'
                          ? t('semantic-models:conceptAlignment.bundled', 'Bundled ontology')
                          : s.target_collection}
                      </Badge>
                      {s.target_origin === 'bundled' && (
                        <span className="text-muted-foreground">{s.target_collection}</span>
                      )}
                      <span className="ml-auto text-muted-foreground">
                        {t('semantic-models:conceptAlignment.score', 'Score {{score}}', {
                          score: pct(s.score),
                        })}
                        {' · '}
                        {t('semantic-models:conceptAlignment.coverage', 'Evidence {{coverage}}', {
                          coverage: pct(s.evidence_coverage),
                        })}
                      </span>
                    </div>

                    {s.target_definition && (
                      <p className="text-xs text-muted-foreground line-clamp-2">
                        {s.target_definition}
                      </p>
                    )}

                    {s.low_evidence && (
                      <p className="text-xs text-amber-600" data-testid="concept-alignment-thin">
                        {t(
                          'semantic-models:conceptAlignment.thinEvidence',
                          'Thin evidence: only {{coverage}} of the signals apply to this pair, ' +
                            'so the score is not strong evidence.',
                          { coverage: pct(s.evidence_coverage) }
                        )}
                      </p>
                    )}
                    {s.demotions
                      .filter((d) => d.code !== 'low_evidence_coverage')
                      .map((d) => (
                        <p
                          key={d.code}
                          className="text-xs text-amber-600"
                          data-testid="concept-alignment-demotion"
                        >
                          {t(
                            `semantic-models:conceptAlignment.demotion.${d.code}`,
                            'The names match but the meaning may differ.'
                          )}
                        </p>
                      ))}

                    <button
                      type="button"
                      className={
                        'flex items-center gap-1 text-xs text-muted-foreground ' +
                        'hover:text-foreground'
                      }
                      aria-expanded={open}
                      onClick={() => setExpanded((p) => ({ ...p, [s.target_iri]: !open }))}
                    >
                      {open ? (
                        <ChevronDown className="h-3 w-3" />
                      ) : (
                        <ChevronRight className="h-3 w-3" />
                      )}
                      {t('semantic-models:conceptAlignment.evidence', 'Evidence')}
                    </button>
                    {open && (
                      <ul className="space-y-0.5 text-xs" data-testid="concept-alignment-evidence">
                        {s.signals.map((g) => (
                          <li key={g.name} className="flex gap-2">
                            <span className="w-24 shrink-0 font-medium">{signalName(g)}</span>
                            {g.informative ? (
                              <span>
                                {pct(g.score)}
                                {g.detail ? (
                                  <span className="text-muted-foreground"> · {g.detail}</span>
                                ) : null}
                              </span>
                            ) : (
                              <span className="text-muted-foreground italic">
                                {notInformative(g)}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      {canDecide ? (
                        <Select
                          value={chosen}
                          onValueChange={(v) =>
                            setTypeChoice((p) => ({ ...p, [s.target_iri]: v as AlignmentLinkType }))
                          }
                        >
                          <SelectTrigger
                            className="h-7 w-[150px] text-xs"
                            aria-label={t(
                              'semantic-models:conceptAlignment.linkTypeLabel',
                              'Link type'
                            )}
                          >
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {ALIGNMENT_LINK_TYPES.map((lt) => (
                              <SelectItem key={lt} value={lt} className="text-xs">
                                {t(`semantic-models:conceptAlignment.linkType.${typeKey(lt)}`, lt)}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      ) : (
                        <Badge variant="secondary" className="text-[10px]">
                          {t(
                            `semantic-models:conceptAlignment.linkType.${typeKey(s.link_type)}`,
                            s.link_type
                          )}
                        </Badge>
                      )}
                      {canDecide && (
                        <div className="ml-auto flex gap-1.5">
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-7 text-xs"
                            disabled={busy !== null}
                            onClick={() => void reject(s)}
                          >
                            <X className="mr-1 h-3.5 w-3.5" />
                            {t('semantic-models:conceptAlignment.reject', 'Reject')}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            className="h-7 text-xs"
                            disabled={busy !== null}
                            onClick={() => void accept(s)}
                          >
                            {busy === s.target_iri ? (
                              <ActionSpinner className="mr-1 h-3.5 w-3.5" />
                            ) : (
                              <Check className="mr-1 h-3.5 w-3.5" />
                            )}
                            {t('semantic-models:conceptAlignment.accept', 'Accept')}
                          </Button>
                        </div>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}

          {rejectedCount > 0 && (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <span>
                {t(
                  'semantic-models:conceptAlignment.rejectedCount',
                  '{{rejected}} rejected, not suggested again',
                  {
                    rejected: rejectedCount,
                  }
                )}
              </span>
              {canDecide && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-6 text-xs"
                  disabled={busy !== null}
                  onClick={() => void reset()}
                >
                  <RotateCcw className="mr-1 h-3 w-3" />
                  {t('semantic-models:conceptAlignment.reset', 'Reset')}
                </Button>
              )}
            </div>
          )}
        </div>
      </ContentSkeleton>
    </div>
  );
}

export default ConceptAlignmentPanel;
