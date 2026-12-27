import { useCallback, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertCircle,
  AlertTriangle,
  Check,
  Info,
  RotateCcw,
  ShieldCheck,
  X,
} from 'lucide-react';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Label } from '@/components/ui/label';
import { ActionSpinner } from '@/components/ui/action-spinner';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { displayParams } from '@/lib/ontology-lint';
import type {
  LintAction,
  LintFinding,
  LintResult,
  LintSeverity,
} from '@/types/ontology-lint';

interface OntologyLintPanelProps {
  /**
   * IRI of the collection / semantic model to check. A result belongs to one
   * collection: mount the panel with `key={collectionIri}` so a new selection
   * starts from scratch.
   */
  collectionIri: string;
  /** Accept, dismiss and reopen need read/write access to semantic models. */
  canDecide: boolean;
}

const SEVERITIES: LintSeverity[] = ['error', 'warning', 'info'];
const MESSAGE_PREFIX = 'ontology_lint.message.';
const FIX_PREFIX = 'ontology_lint.fix.';

const severityIcon: Record<LintSeverity, React.ReactNode> = {
  error: <AlertCircle className="h-4 w-4 text-destructive" />,
  warning: <AlertTriangle className="h-4 w-4 text-amber-600" />,
  info: <Info className="h-4 w-4 text-blue-600" />,
};

export function OntologyLintPanel({ collectionIri, canDecide }: OntologyLintPanelProps) {
  const { t } = useTranslation(['semantic-models', 'common']);
  const { toast } = useToast();
  const { get, post } = useApi();

  const [result, setResult] = useState<LintResult | null>(null);
  const [running, setRunning] = useState(false);
  const [severity, setSeverity] = useState<LintSeverity | 'all'>('all');
  const [includeDismissed, setIncludeDismissed] = useState(false);
  const [includeThirdParty, setIncludeThirdParty] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const latestRun = useRef(0);

  const errorText = useCallback(
    (code: string | null | undefined, fallback?: string | null) =>
      t(`semantic-models:lint.errors.${code ?? 'generic'}`, {
        defaultValue: fallback || t('semantic-models:lint.errors.generic'),
      }),
    [t],
  );

  const run = useCallback(
    async (opts?: { dismissed?: boolean; thirdParty?: boolean }) => {
      const dismissed = opts?.dismissed ?? includeDismissed;
      const thirdParty = opts?.thirdParty ?? includeThirdParty;
      const mine = ++latestRun.current;
      setRunning(true);
      const query = `include_dismissed=${dismissed}&include_third_party=${thirdParty}`;
      const res = await get<LintResult>(
        `/api/knowledge/collections/${encodeURIComponent(collectionIri)}/lint?${query}`,
      );
      // A newer run was started meanwhile: its answer is the one to show.
      if (mine !== latestRun.current) return;
      setRunning(false);
      if (res.error) {
        toast({
          title: t('common:toast.error'),
          description: errorText(res.errorCode, res.error),
          variant: 'destructive',
        });
        return;
      }
      setResult(res.data);
    },
    [collectionIri, errorText, get, includeDismissed, includeThirdParty, t, toast],
  );

  const decide = async (finding: LintFinding, action: LintAction) => {
    const key = `${finding.rule_id}|${finding.iri}`;
    setBusyKey(key);
    const res = await post('/api/knowledge/lint/decisions', {
      collection_iri: collectionIri,
      rule_id: finding.rule_id,
      iri: finding.iri,
      action,
    });
    setBusyKey(null);
    if (res.error) {
      toast({
        title: t('common:toast.error'),
        description: errorText(res.errorCode, res.error),
        variant: 'destructive',
      });
      return;
    }
    const done = action === 'accept' ? 'accepted' : action === 'dismiss' ? 'dismissed' : 'reopened';
    toast({ title: t(`semantic-models:lint.toast.${done}`) });
    await run();
  };

  const findings = useMemo(() => result?.findings ?? [], [result]);
  const counts = useMemo(() => {
    const byLevel: Record<string, number> = { all: findings.length };
    for (const level of SEVERITIES) {
      byLevel[level] = findings.filter((f) => f.severity === level).length;
    }
    return byLevel;
  }, [findings]);
  const visible = severity === 'all' ? findings : findings.filter((f) => f.severity === severity);

  const messageOf = (finding: LintFinding) =>
    t(`semantic-models:lint.messages.${finding.message_code.replace(MESSAGE_PREFIX, '')}`, {
      ...displayParams(finding.params),
      defaultValue: finding.message,
    });
  const fixOf = (finding: LintFinding) =>
    t(`semantic-models:lint.fixes.${finding.fix_code.replace(FIX_PREFIX, '')}`, {
      defaultValue: '',
    });

  return (
    <section className="space-y-3" data-testid="ontology-lint-panel">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-medium flex items-center gap-2">
            <ShieldCheck className="h-4 w-4" />
            {t('semantic-models:lint.title')}
          </h3>
          <p className="text-xs text-muted-foreground mt-1">
            {t('semantic-models:lint.description')}
          </p>
        </div>
        <Button
          size="sm"
          variant="outline"
          className="shrink-0"
          onClick={() => run()}
          disabled={running}
        >
          {running && <ActionSpinner className="mr-2" />}
          {running
            ? t('semantic-models:lint.running')
            : result
              ? t('semantic-models:lint.rerun')
              : t('semantic-models:lint.run')}
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-4">
        <div className="flex items-center gap-2">
          <Checkbox
            id="lint-third-party"
            checked={includeThirdParty}
            onCheckedChange={(checked) => {
              setIncludeThirdParty(checked === true);
              if (result) void run({ thirdParty: checked === true });
            }}
          />
          <Label htmlFor="lint-third-party" className="text-xs">
            {t('semantic-models:lint.includeThirdParty')}
          </Label>
        </div>
        <div className="flex items-center gap-2">
          <Checkbox
            id="lint-dismissed"
            checked={includeDismissed}
            onCheckedChange={(checked) => {
              setIncludeDismissed(checked === true);
              if (result) void run({ dismissed: checked === true });
            }}
          />
          <Label htmlFor="lint-dismissed" className="text-xs">
            {t('semantic-models:lint.showDismissed')}
          </Label>
        </div>
      </div>

      {!result && !running && (
        <p className="text-sm text-muted-foreground">{t('semantic-models:lint.notRun')}</p>
      )}

      {result?.too_large && (
        <Alert data-testid="lint-too-large">
          <AlertDescription>
            {t('semantic-models:lint.tooLarge', {
              triples: result.triples ?? 0,
              max: result.max_triples ?? 0,
            })}
          </AlertDescription>
        </Alert>
      )}

      {result?.excluded && !result.too_large && (
        <Alert>
          <AlertDescription className="flex items-center justify-between gap-3">
            <span>{t('semantic-models:lint.thirdPartyExcluded')}</span>
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                setIncludeThirdParty(true);
                void run({ thirdParty: true });
              }}
            >
              {t('semantic-models:lint.runAnyway')}
            </Button>
          </AlertDescription>
        </Alert>
      )}

      {result && !result.excluded && (
        <>
          <p className="text-xs text-muted-foreground" data-testid="lint-summary">
            {t('semantic-models:lint.summary', {
              open: result.summary.open,
              accepted: result.summary.accepted,
              dismissed: result.summary.dismissed,
            })}
          </p>

          <div
            className="flex flex-wrap items-center gap-1"
            role="group"
            aria-label={t('semantic-models:lint.filters.label')}
          >
            {(['all', ...SEVERITIES] as const).map((level) => (
              <Button
                key={level}
                size="sm"
                variant={severity === level ? 'default' : 'outline'}
                aria-pressed={severity === level}
                onClick={() => setSeverity(level)}
              >
                {t(`semantic-models:lint.filters.${level}`)} ({counts[level]})
              </Button>
            ))}
          </div>

          {findings.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t('semantic-models:lint.noFindings')}</p>
          ) : visible.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t('semantic-models:lint.noMatch')}</p>
          ) : (
            <ul className="space-y-2">
              {visible.map((finding) => {
                const key = `${finding.rule_id}|${finding.iri}`;
                const busy = busyKey === key;
                const fix = fixOf(finding);
                return (
                  <li
                    key={key}
                    className="rounded-md border p-3 space-y-1"
                    data-testid={`lint-finding-${finding.rule_id}`}
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 min-w-0">
                        {severityIcon[finding.severity]}
                        <span className="text-sm font-medium break-all" title={finding.iri}>
                          {finding.name}
                        </span>
                        <Badge variant="outline">
                          {t(`semantic-models:lint.rules.${finding.rule_id}`, {
                            defaultValue: finding.rule_id,
                          })}
                        </Badge>
                        {finding.state !== 'open' && (
                          <Badge variant="secondary">
                            {t(`semantic-models:lint.states.${finding.state}`)}
                          </Badge>
                        )}
                      </div>
                      {canDecide && (
                        <div className="flex shrink-0 gap-1">
                          {finding.state === 'open' && (
                            <>
                              <Button
                                size="sm"
                                variant="ghost"
                                disabled={busy}
                                onClick={() => decide(finding, 'accept')}
                              >
                                <Check className="h-4 w-4 mr-1" />
                                {t('semantic-models:lint.actions.accept')}
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                disabled={busy}
                                onClick={() => decide(finding, 'dismiss')}
                              >
                                <X className="h-4 w-4 mr-1" />
                                {t('semantic-models:lint.actions.dismiss')}
                              </Button>
                            </>
                          )}
                          {finding.state === 'accepted' && (
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={busy}
                              onClick={() => decide(finding, 'dismiss')}
                            >
                              <X className="h-4 w-4 mr-1" />
                              {t('semantic-models:lint.actions.dismiss')}
                            </Button>
                          )}
                          {finding.state !== 'open' && (
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={busy}
                              onClick={() => decide(finding, 'reopen')}
                            >
                              <RotateCcw className="h-4 w-4 mr-1" />
                              {t('semantic-models:lint.actions.reopen')}
                            </Button>
                          )}
                        </div>
                      )}
                    </div>
                    <p className="text-sm text-muted-foreground">{messageOf(finding)}</p>
                    {fix && (
                      <p className="text-xs text-muted-foreground">
                        {t('semantic-models:lint.suggestedFix')}: {fix}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </section>
  );
}

export default OntologyLintPanel;
