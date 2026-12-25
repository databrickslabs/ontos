import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowRight, Check, CheckCircle2, ExternalLink, X } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import TermMappingSuggestionReview from '@/components/term-mapping/suggestion-review';
import { SkeletonLine } from '@/components/common/list-view-skeleton';
import { ActionSpinner } from '@/components/ui/action-spinner';
import { errorText } from '@/lib/error-text';

// ---------------------------------------------------------------------------
// Inline "Review suggested matches" surface for the Map lane.
//
// Per the wireframe, review happens IN A MODAL — we do NOT route away to the
// Review Board. The accept/reject surface is the SAME shared component the
// term-mapping / MDM flows use (TermMappingSuggestionReview), embedded here.
//
// Two rendering paths:
//   1. When we have real suggestion FQNs (term-mapping://{runId}/{suggestionId})
//      we mount the shared reviewer, which talks to the live
//      /api/term-mappings decision endpoints. Accept/reject happens in-place.
//   2. When no run/suggestion context is available (the common case until the
//      coverage read-model wires a run id per scheme), we render a clearly
//      labelled placeholder list mirroring the same accept/reject affordance.
//      The placeholder rows are inert.
//
// TODO(cb-v2): the coverage read-model endpoint (see coverage-matrix.tsx) must
//   also return the term-mapping run id + pending suggestion ids per scheme so
//   we can hand real FQNs to the shared reviewer here. No endpoint returns that
//   mapping today — do NOT fabricate one.
// ---------------------------------------------------------------------------

export interface PendingSuggestionRef {
  /** FQN: term-mapping://{runId}/{suggestionId} — feeds the shared reviewer. */
  fqn: string;
}

/** One live pending suggestion for the scheme-review (accept-and-apply) path. */
export interface LiveSchemeSuggestion {
  id: string;
  runId: string;
  concept: string;
  target: string;
  reason: string;
  confidence: number; // 0..1
  /**
   * Bucket from the backend scoring constants (controller/term_mapping/scoring.py:
   * high >= AUTO_ACCEPT, low < LOW_CONFIDENCE). Falls back to the same cutoffs.
   */
  bucket?: ConfidenceBucket;
}

type ConfidenceBucket = 'high' | 'medium' | 'low';

/** Inert sample rows shown when no live run context exists yet. */
export interface PlaceholderSuggestion {
  id: string;
  concept: string;
  target: string;
  reason: string;
  confidence: 'high' | 'medium' | 'low';
}

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  schemeName: string;
  /** Live suggestion refs; when present the shared reviewer is embedded. */
  suggestionRefs?: PendingSuggestionRef[];
  /**
   * Live pending suggestions for a scheme (Enrich Map path). When non-empty the
   * dialog lists them read-only with a single "Accept & apply all" action that
   * accepts every suggestion then materialises the links.
   */
  liveSuggestions?: LiveSchemeSuggestion[];
  /** True while liveSuggestions are being fetched. */
  loading?: boolean;
  /** Whether the current user may write (accept & apply). */
  canWrite?: boolean;
  /**
   * Accept the given live suggestions then apply the run(s). Must throw on
   * failure. Low-confidence suggestions are only passed when the user ticked
   * them. The dialog owns the submitting/done UI so the action can't be
   * double-fired.
   */
  onAcceptAndApply?: (suggestionIds: string[]) => Promise<void>;
  /** Sample rows rendered when no live refs are available. */
  placeholders?: PlaceholderSuggestion[];
  /** Count of schema-drift items to resolve (placeholder metric). */
  driftCount?: number;
  /** Optional escape hatch to the full Review Board. */
  reviewBoardHref?: string;
}

// Fallbacks for AUTO_ACCEPT / LOW_CONFIDENCE in controller/term_mapping/scoring.py,
// used only when the API sends no bucket.
const HIGH_CONFIDENCE_FALLBACK = 0.9;
const LOW_CONFIDENCE_FALLBACK = 0.7;

function liveBucket(s: LiveSchemeSuggestion): ConfidenceBucket {
  if (s.bucket) return s.bucket;
  if (s.confidence >= HIGH_CONFIDENCE_FALLBACK) return 'high';
  if (s.confidence < LOW_CONFIDENCE_FALLBACK) return 'low';
  return 'medium';
}

const CONF_CLASS: Record<PlaceholderSuggestion['confidence'], string> = {
  high: 'bg-emerald-100 text-emerald-900 dark:bg-emerald-900/50 dark:text-emerald-100',
  medium: 'bg-amber-100 text-amber-900 dark:bg-amber-900/50 dark:text-amber-100',
  low: 'bg-rose-100 text-rose-900 dark:bg-rose-900/50 dark:text-rose-100',
};

export default function ReviewSuggestionsDialog({
  open,
  onOpenChange,
  schemeName,
  suggestionRefs,
  liveSuggestions,
  loading = false,
  canWrite = true,
  onAcceptAndApply,
  placeholders = [],
  driftCount = 0,
  reviewBoardHref,
}: Props) {
  const { t } = useTranslation(['concepts', 'term-mapping', 'common']);
  const [activeIndex, setActiveIndex] = useState(0);
  // Accept-and-apply lifecycle for the scheme-review path. `submitting` guards
  // the in-flight request (kills the endless-click bug); `done` locks the action
  // after a successful apply so it can never be re-applied.
  const [submitting, setSubmitting] = useState(false);
  const [done, setDone] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  // Ids of the live suggestions the bulk accept will take. Low-confidence ones
  // start out unticked: the user has to include them explicitly.
  const [included, setIncluded] = useState<Set<string>>(new Set());
  const [acceptedCount, setAcceptedCount] = useState(0);
  const [confirmOpen, setConfirmOpen] = useState(false);

  // Reset the accept-and-apply lifecycle whenever the dialog (re)opens so a
  // previous success/error state doesn't leak into a new scheme review.
  useEffect(() => {
    if (open) {
      setSubmitting(false);
      setDone(false);
      setApplyError(null);
      setConfirmOpen(false);
    }
  }, [open, schemeName]);

  const hasLive = Array.isArray(suggestionRefs) && suggestionRefs.length > 0;
  const liveRef = hasLive ? suggestionRefs![Math.min(activeIndex, suggestionRefs!.length - 1)] : null;

  const scheme = useMemo(
    () => (Array.isArray(liveSuggestions) ? liveSuggestions : []),
    [liveSuggestions],
  );
  const hasScheme = scheme.length > 0;
  const schemeKey = scheme.map((x) => x.id).join('|');

  // Default selection: everything except the low-confidence matches. Reset when
  // the dialog opens or the list changes.
  useEffect(() => {
    if (!open) return;
    setIncluded(new Set(scheme.filter((x) => liveBucket(x) !== 'low').map((x) => x.id)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, schemeKey]);

  const selected = scheme.filter((x) => included.has(x.id));
  const counts = { high: 0, medium: 0, low: 0 };
  for (const x of selected) counts[liveBucket(x)] += 1;
  const lowTotal = scheme.filter((x) => liveBucket(x) === 'low').length;
  const lowLeftOut = lowTotal - counts.low;

  const toggleIncluded = (id: string) => {
    setIncluded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const runAcceptApply = async () => {
    if (!onAcceptAndApply || submitting || done || selected.length === 0) return;
    const ids = selected.map((x) => x.id);
    setSubmitting(true);
    setApplyError(null);
    try {
      await onAcceptAndApply(ids);
      setAcceptedCount(ids.length);
      setDone(true);
    } catch (e) {
      setApplyError(errorText(e));
    } finally {
      setSubmitting(false);
    }
  };

  // With low-confidence matches in the list, confirm first and say how many
  // are included and how many stay pending.
  const handleAcceptApply = () => {
    if (lowTotal > 0) {
      setConfirmOpen(true);
      return;
    }
    void runAcceptApply();
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            {t('enrich.review.title', 'Review suggested matches')}
            <span className="text-sm font-normal text-muted-foreground">· {schemeName}</span>
          </DialogTitle>
          <DialogDescription>
            {t(
              'enrich.review.subtitle',
              'Accept or reject each concept-to-Asset match. Nothing syncs until you accept it.',
            )}
          </DialogDescription>
        </DialogHeader>

        <div className="max-h-[62vh] space-y-3 overflow-y-auto">
          {hasLive && liveRef ? (
            // Real accept/reject via the shared reviewer, in-place.
            <TermMappingSuggestionReview
              key={liveRef.fqn}
              assetFqn={liveRef.fqn}
              currentIndex={activeIndex + 1}
              totalCount={suggestionRefs!.length}
              hasNext={activeIndex < suggestionRefs!.length - 1}
              onNext={() => setActiveIndex((i) => Math.min(i + 1, suggestionRefs!.length - 1))}
            />
          ) : loading && !hasScheme && placeholders.length === 0 ? (
            <div
              className="space-y-3 py-2"
              data-testid="review-suggestions-loading"
              role="status"
              aria-live="polite"
            >
              <span className="sr-only">{t('concepts:enrich.review.loading')}</span>
              {[0, 1, 2].map((row) => (
                <div key={row} className="rounded-md border p-3 space-y-2">
                  <div className="flex items-center justify-between gap-3">
                    <SkeletonLine height="h-4" width="w-2/5" />
                    <SkeletonLine height="h-5" width="w-16" className="rounded-full" />
                  </div>
                  <SkeletonLine height="h-3" width="w-4/5" />
                </div>
              ))}
            </div>
          ) : hasScheme ? (
            // Live scheme-review path: list the scheme's pending suggestions and
            // accept-and-apply them all in one action.
            <>
              {done ? (
                <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2.5 text-sm text-emerald-900 dark:border-emerald-900/50 dark:bg-emerald-900/30 dark:text-emerald-100">
                  <CheckCircle2 className="h-4 w-4 shrink-0" />
                  {t('enrich.review.applied', {
                    count: acceptedCount,
                    defaultValue: 'Applied {{count}} match(es). They will sync on next delivery.',
                  })}
                </div>
              ) : (
                applyError && (
                  <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-900 dark:border-rose-900/50 dark:bg-rose-900/30 dark:text-rose-100">
                    {t('enrich.review.applyError', 'Could not apply matches: ')}
                    {applyError}
                  </div>
                )
              )}
              {!done && lowLeftOut > 0 && (
                <p
                  className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/50 dark:bg-amber-900/30 dark:text-amber-100"
                  data-testid="review-low-left-out"
                >
                  {t('concepts:enrich.review.lowLeftOut', { count: lowLeftOut })}
                </p>
              )}
              {scheme.map((s) => {
                const conf = liveBucket(s);
                return (
                  <div
                    key={s.id}
                    className="flex items-center gap-3 rounded-md border px-3 py-2.5"
                  >
                    {onAcceptAndApply && (
                      <Checkbox
                        checked={included.has(s.id)}
                        onCheckedChange={() => toggleIncluded(s.id)}
                        disabled={done || submitting || !canWrite}
                        aria-label={t('concepts:enrich.review.include', {
                          concept: s.concept,
                          target: s.target,
                        })}
                      />
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5 text-sm">
                        <span className="font-medium">{s.concept}</span>
                        <ArrowRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                        <span className="truncate font-mono text-xs text-muted-foreground">
                          {s.target}
                        </span>
                      </div>
                      <p className="mt-0.5 font-mono text-[11px] text-muted-foreground">{s.reason}</p>
                    </div>
                    <span
                      className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-semibold ${CONF_CLASS[conf]}`}
                      title={`${Math.round(s.confidence * 100)}%`}
                    >
                      {t(`concepts:enrich.review.bucket.${conf}`)} · {Math.round(s.confidence * 100)}%
                    </span>
                  </div>
                );
              })}
            </>
          ) : (
            <>
              <p className="rounded-md border border-dashed bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                {t(
                  'enrich.review.placeholderNote',
                  'Sample matches shown for illustration.',
                )}
              </p>
              {placeholders.map((s) => (
                <div
                  key={s.id}
                  className="flex items-center gap-3 rounded-md border px-3 py-2.5"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5 text-sm">
                      <span className="font-medium">{s.concept}</span>
                      <ArrowRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                      <span className="truncate font-mono text-xs text-muted-foreground">
                        {s.target}
                      </span>
                    </div>
                    <p className="mt-0.5 font-mono text-[11px] text-muted-foreground">{s.reason}</p>
                  </div>
                  <span
                    className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-semibold capitalize ${CONF_CLASS[s.confidence]}`}
                  >
                    {s.confidence}
                  </span>
                  <div className="flex shrink-0 gap-1.5">
                    <Button variant="outline" size="sm" className="h-7 px-2 text-xs" disabled>
                      <X className="mr-1 h-3.5 w-3.5" />
                      {t('enrich.review.reject', 'Reject')}
                    </Button>
                    <Button size="sm" className="h-7 px-2 text-xs" disabled>
                      <Check className="mr-1 h-3.5 w-3.5" />
                      {t('enrich.review.accept', 'Accept')}
                    </Button>
                  </div>
                </div>
              ))}
              {driftCount > 0 && (
                <div className="flex items-center justify-between rounded-md border px-3 py-2.5 text-sm">
                  <span>{t('enrich.review.drift', 'Schema drift to resolve')}</span>
                  <Badge variant="outline">{driftCount}</Badge>
                </div>
              )}
            </>
          )}
        </div>

        <DialogFooter className="items-center justify-between sm:justify-between">
          {reviewBoardHref ? (
            <a
              href={reviewBoardHref}
              className="mr-auto inline-flex items-center gap-1 text-xs text-sky-700 hover:underline dark:text-sky-400"
            >
              {t('enrich.review.openFull', 'Open full Review Board')}
              <ExternalLink className="h-3 w-3" />
            </a>
          ) : (
            <span className="mr-auto" />
          )}
          {hasScheme && onAcceptAndApply && !done && (
            <Button
              onClick={handleAcceptApply}
              disabled={submitting || done || !canWrite || selected.length === 0}
            >
              {submitting ? (
                <ActionSpinner className="mr-1.5" />
              ) : (
                <Check className="mr-1.5 h-4 w-4" />
              )}
              {submitting
                ? t('enrich.review.applying', 'Applying…')
                : t('concepts:enrich.review.acceptApplySelected', { count: selected.length })}
            </Button>
          )}
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {done
              ? t('common:actions.done', 'Done')
              : t('common:actions.close', 'Close')}
          </Button>
        </DialogFooter>
      </DialogContent>

      <AlertDialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t('concepts:enrich.review.confirm.title', { count: selected.length })}
            </AlertDialogTitle>
            <AlertDialogDescription asChild>
              <div className="space-y-2 text-sm text-muted-foreground">
                <p data-testid="review-confirm-summary">
                  {t('concepts:enrich.review.confirm.summary', {
                    high: counts.high,
                    medium: counts.medium,
                    low: counts.low,
                  })}
                </p>
                {counts.low > 0 && (
                  <p className="font-medium text-rose-700 dark:text-rose-300">
                    {t('concepts:enrich.review.confirm.lowIncluded', { count: counts.low })}
                  </p>
                )}
                {lowLeftOut > 0 && (
                  <p>{t('concepts:enrich.review.confirm.lowLeftOut', { count: lowLeftOut })}</p>
                )}
              </div>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common:actions.cancel', 'Cancel')}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                setConfirmOpen(false);
                void runAcceptApply();
              }}
            >
              {t('concepts:enrich.review.confirm.accept', { count: selected.length })}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Dialog>
  );
}
