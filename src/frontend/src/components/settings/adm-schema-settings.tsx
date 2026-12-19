import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Copy, Download, RefreshCw, Save } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import {
  ADM_SCHEMA_PATTERN, type AdmConformanceFinding, type AdmSchemaState,
} from '@/types/authority-resolution';
import { authorityErrorMessage } from '@/components/authority-resolution/authority-errors';
import AdmFindingsList from '@/components/authority-resolution/adm-findings-list';
import { SkeletonLine } from '@/components/common/list-view-skeleton';
import { ActionSpinner } from '@/components/ui/action-spinner';

const FEATURE_ID = 'authority-resolution';

/**
 * The shared ADM schema (`catalog.schema`) every Authority Relation reads its evidence from,
 * with its conformance to the pinned ADM subset. Admins set it; others see it read-only.
 */
export default function AdmSchemaSettings() {
  const { t } = useTranslation(['authority-resolution', 'common']);
  const { get, post, put } = useApi();
  const { toast } = useToast();
  const { hasPermission, isLoading: permissionsLoading } = usePermissions();
  const isAdmin = !permissionsLoading && hasPermission(FEATURE_ID, FeatureAccessLevel.ADMIN);

  const [state, setState] = useState<AdmSchemaState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const [ddlBusy, setDdlBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  // Findings of the last refused (422) save: the schema is not conformant, nothing changed.
  const [refusal, setRefusal] = useState<AdmConformanceFinding[] | null>(null);

  // The initial state is loading; the request settles it after the await (no synchronous set in the effect).
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const { data, error, errorCode } = await get<AdmSchemaState>('/api/authority/adm-schema');
      if (cancelled) return;
      if (error) {
        setLoadError(authorityErrorMessage(t, error, errorCode));
      } else {
        setState(data);
        setDraft(data.schema ?? '');
        setLoadError(null);
      }
      setLoading(false);
    })();
    return () => { cancelled = true; };
  }, [get, t]);

  const trimmed = draft.trim();
  const formatInvalid = trimmed !== '' && !ADM_SCHEMA_PATTERN.test(trimmed);
  const unchanged = trimmed === (state?.schema ?? '');

  const save = async () => {
    if (formatInvalid) {
      toast({ title: t('adm.settings.invalidFormat'), variant: 'destructive' });
      return;
    }
    setSaving(true);
    const { data, error, errorCode, errorParams, status } = await put<AdmSchemaState>(
      '/api/authority/adm-schema',
      { adm_schema: trimmed || null },
    );
    setSaving(false);
    if (error) {
      if (status === 422 && errorCode === 'adm_nonconformant') {
        const findings = errorParams?.findings;
        setRefusal(Array.isArray(findings) ? findings as AdmConformanceFinding[] : []);
      }
      toast({
        title: t('common:toast.failed'),
        description: authorityErrorMessage(t, error, errorCode, errorParams),
        variant: 'destructive',
      });
      return;
    }
    setRefusal(null);
    setState(data);
    setDraft(data.schema ?? '');
    toast({ title: t('adm.settings.saved') });
  };

  // Runs the one warehouse-bound conformance check and refreshes the stored result (and its time).
  const checkNow = async () => {
    setChecking(true);
    const { data, error, errorCode, errorParams } = await post<AdmSchemaState>('/api/authority/adm-schema/check', {});
    setChecking(false);
    if (error) {
      toast({
        title: t('common:toast.failed'),
        description: authorityErrorMessage(t, error, errorCode, errorParams),
        variant: 'destructive',
      });
      return;
    }
    setState(data);
    toast({ title: t('adm.settings.checkDone') });
  };

  const fetchDdl = async (): Promise<string | null> => {
    if (!state?.schema) return null;
    setDdlBusy(true);
    const { data, error, errorCode } = await get<string>(
      `/api/authority/adm-schema/ddl?schema=${encodeURIComponent(state.schema)}`,
    );
    setDdlBusy(false);
    if (error || typeof data !== 'string') {
      toast({ title: t('common:toast.failed'), description: authorityErrorMessage(t, error, errorCode), variant: 'destructive' });
      return null;
    }
    return data;
  };

  const copyDdl = async () => {
    const ddl = await fetchDdl();
    if (ddl === null) return;
    await navigator.clipboard.writeText(ddl);
    toast({ title: t('adm.settings.ddlCopied') });
  };

  const downloadDdl = async () => {
    const ddl = await fetchDdl();
    if (ddl === null || !state?.schema) return;
    const url = URL.createObjectURL(new Blob([ddl], { type: 'text/plain' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `${state.schema.replace(/\./g, '_')}_adm.sql`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  if (loading) {
    return (
      <section className="space-y-3 border-t pt-6" aria-busy="true">
        <SkeletonLine height="h-6" width="w-48" />
        <SkeletonLine height="h-9" className="max-w-md" />
        <SkeletonLine height="h-16" />
      </section>
    );
  }

  if (loadError || !state) {
    return (
      <section className="space-y-3 border-t pt-6">
        <h2 className="text-base font-semibold">{t('adm.settings.title')}</h2>
        <Alert variant="destructive">
          <AlertDescription>{loadError || t('errors.generic')}</AlertDescription>
        </Alert>
      </section>
    );
  }

  const conformance = state.conformance;

  return (
    <section className="space-y-4 border-t pt-6">
      <div className="space-y-1">
        <h2 className="text-base font-semibold">{t('adm.settings.title')}</h2>
        <p className="text-sm text-muted-foreground">{t('adm.settings.description')}</p>
      </div>

      <div className="space-y-1">
        <Label htmlFor="adm-schema-setting">{t('adm.settings.schemaLabel')}</Label>
        <div className="flex flex-wrap items-center gap-2">
          <Input
            id="adm-schema-setting"
            className="max-w-md font-mono"
            value={draft}
            disabled={!isAdmin || saving}
            placeholder={t('adm.settings.schemaPlaceholder')}
            aria-invalid={formatInvalid || undefined}
            onChange={(e) => setDraft(e.target.value)}
          />
          {isAdmin && (
            <Button size="sm" onClick={save} disabled={saving || unchanged || formatInvalid}>
              {saving ? <ActionSpinner className="h-4 w-4 mr-1" /> : <Save className="h-4 w-4 mr-1" />}
              {t('common:actions.save')}
            </Button>
          )}
        </div>
        {formatInvalid && <p className="text-xs text-destructive">{t('adm.settings.invalidFormat')}</p>}
        <p className="text-xs text-muted-foreground">
          {isAdmin ? t('adm.settings.clearHint') : t('adm.settings.readOnly')}
        </p>
      </div>

      {refusal && (
        <Alert variant="destructive">
          <AlertTitle>{t('adm.errors.nonconformant')}</AlertTitle>
          <AlertDescription className="space-y-2">
            <p>{t('adm.settings.refusedHint')}</p>
            <AdmFindingsList findings={refusal} />
          </AlertDescription>
        </Alert>
      )}

      <div className="space-y-2">
        <div className="text-xs uppercase text-muted-foreground">{t('adm.settings.conformanceLabel')}</div>
        {!state.schema && <p className="text-sm text-muted-foreground">{t('adm.settings.notConfigured')}</p>}
        {state.schema && !conformance && <p className="text-sm text-muted-foreground">{t('adm.settings.notChecked')}</p>}
        {state.schema && state.checked_at && (
          <p className="text-xs text-muted-foreground">
            {t('adm.settings.checkedAt', { time: new Date(state.checked_at).toLocaleString() })}
          </p>
        )}
        {state.schema && conformance?.status === 'conformant' && (
          <div className="space-y-1">
            <Badge variant="default">{t('adm.settings.conformant', { version: state.adm_version })}</Badge>
            {conformance.checked_tables.length > 0 && (
              <p className="text-xs text-muted-foreground font-mono">{conformance.checked_tables.join(', ')}</p>
            )}
          </div>
        )}
        {state.schema && conformance?.status === 'nonconformant' && (
          <div className="space-y-2">
            <Badge variant="destructive">{t('adm.settings.nonconformant', { version: state.adm_version })}</Badge>
            <AdmFindingsList findings={conformance.findings} />
          </div>
        )}
        {state.schema && conformance?.status === 'unavailable' && (
          <div className="space-y-1">
            <Badge variant="secondary">{t('adm.settings.unavailable')}</Badge>
            <p className="text-xs text-muted-foreground">
              {authorityErrorMessage(t, null, conformance.error_code)}
            </p>
          </div>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        {isAdmin && (
          <Button variant="outline" size="sm" onClick={checkNow} disabled={!state.schema || checking || saving}>
            {checking ? <ActionSpinner className="h-4 w-4 mr-1" /> : <RefreshCw className="h-4 w-4 mr-1" />}
            {checking ? t('adm.settings.checking') : t('adm.settings.checkNow')}
          </Button>
        )}
        <Button variant="outline" size="sm" onClick={copyDdl} disabled={!state.schema || ddlBusy}>
          <Copy className="h-4 w-4 mr-1" /> {t('adm.settings.copyDdl')}
        </Button>
        <Button variant="outline" size="sm" onClick={downloadDdl} disabled={!state.schema || ddlBusy}>
          <Download className="h-4 w-4 mr-1" /> {t('adm.settings.downloadDdl')}
        </Button>
      </div>
    </section>
  );
}
