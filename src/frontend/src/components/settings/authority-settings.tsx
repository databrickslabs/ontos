/**
 * App-wide Authority Resolution settings (ARF 1.2.0 beta, #1294). Admins set them; others see them read-only.
 * The policy-basis gate: what an expired, not-yet-valid or superseded policy reference does to a decision.
 */
import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Label } from '@/components/ui/label';
import { Checkbox } from '@/components/ui/checkbox';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import { authorityErrorMessage } from '@/components/authority-resolution/authority-errors';
import { SkeletonLine } from '@/components/common/list-view-skeleton';

const FEATURE_ID = 'authority-resolution';

export type BasisMode = 'off' | 'conditional' | 'strict';

export interface AuthoritySettingsState {
  authority_basis_enforcement: BasisMode;
  authority_require_three_functions?: boolean;
  authority_dna_max_age_days: number;
  basis_modes: BasisMode[];
}

export default function AuthoritySettings() {
  const { t } = useTranslation(['authority-resolution', 'common']);
  const { get, put } = useApi();
  const { toast } = useToast();
  const { hasPermission, isLoading: permissionsLoading } = usePermissions();
  const isAdmin = !permissionsLoading && hasPermission(FEATURE_ID, FeatureAccessLevel.ADMIN);

  const [state, setState] = useState<AuthoritySettingsState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const { data, error, errorCode } = await get<AuthoritySettingsState>('/api/authority/settings');
      if (cancelled) return;
      if (error) setLoadError(authorityErrorMessage(t, error, errorCode));
      else { setState(data); setLoadError(null); }
      setLoading(false);
    })();
    return () => { cancelled = true; };
  }, [get, t]);

  const saveSettings = async (payload: Partial<AuthoritySettingsState>) => {
    setSaving(true);
    const { data, error, errorCode } = await put<AuthoritySettingsState>('/api/authority/settings', payload);
    setSaving(false);
    if (error) {
      toast({ title: authorityErrorMessage(t, error, errorCode), variant: 'destructive' });
      return;
    }
    setState(data);
    toast({ title: t('appSettings.saved') });
  };
  const saveBasis = (mode: BasisMode) => saveSettings({ authority_basis_enforcement: mode });
  const saveThreeFunctions = (required: boolean) => saveSettings({ authority_require_three_functions: required });
  const saveDnaMaxAge = (days: number) => {
    if (!Number.isInteger(days) || days < 1 || days > 3650) {
      toast({ title: t('appSettings.dnaMaxAge.invalid'), variant: 'destructive' });
      return;
    }
    if (days !== state?.authority_dna_max_age_days) saveSettings({ authority_dna_max_age_days: days });
  };

  if (loading) {
    return (
      <section className="space-y-3 border-t pt-6">
        <SkeletonLine height="h-16" />
      </section>
    );
  }
  if (loadError || !state) {
    return (
      <section className="space-y-3 border-t pt-6">
        <Alert variant="destructive"><AlertDescription>{loadError || t('errors.generic')}</AlertDescription></Alert>
      </section>
    );
  }

  return (
    <section className="space-y-4 border-t pt-6">
      <div className="space-y-1">
        <h2 className="text-base font-semibold">{t('appSettings.title')}</h2>
        <p className="text-sm text-muted-foreground">{t('appSettings.description')}</p>
      </div>
      <div className="space-y-1">
        <Label htmlFor="authority-basis-enforcement">{t('appSettings.basis.label')}</Label>
        <select
          id="authority-basis-enforcement"
          className="flex h-9 w-full max-w-[320px] rounded-md border border-input bg-background px-3 py-1 text-sm disabled:opacity-50"
          value={state.authority_basis_enforcement}
          disabled={!isAdmin || saving}
          onChange={(e) => saveBasis(e.target.value as BasisMode)}
        >
          {state.basis_modes.map((m) => (
            <option key={m} value={m}>{t(`appSettings.basis.options.${m}`)}</option>
          ))}
        </select>
        <p className="text-xs text-muted-foreground">{t(`appSettings.basis.hint.${state.authority_basis_enforcement}`)}</p>
        {!isAdmin && <p className="text-xs text-muted-foreground">{t('appSettings.adminOnly')}</p>}
      </div>
      <div className="flex items-start gap-3">
        <Checkbox
          id="authority-three-functions"
          className="mt-1"
          checked={state.authority_require_three_functions !== false}
          disabled={!isAdmin || saving}
          onCheckedChange={(checked) => saveThreeFunctions(checked === true)}
        />
        <div className="space-y-1">
          <Label htmlFor="authority-three-functions">{t('appSettings.threeFunctions.label')}</Label>
          <p className="text-xs text-muted-foreground">{t('appSettings.threeFunctions.hint')}</p>
        </div>
      </div>
      <div className="space-y-1">
        <Label htmlFor="authority-dna-max-age">{t('appSettings.dnaMaxAge.label')}</Label>
        <input
          id="authority-dna-max-age"
          type="number"
          min={1}
          max={3650}
          className="flex h-9 w-full max-w-[320px] rounded-md border border-input bg-background px-3 py-1 text-sm disabled:opacity-50"
          defaultValue={state.authority_dna_max_age_days}
          disabled={!isAdmin || saving}
          onBlur={(e) => saveDnaMaxAge(Number(e.target.value))}
        />
        <p className="text-xs text-muted-foreground">{t('appSettings.dnaMaxAge.hint')}</p>
      </div>
    </section>
  );
}
