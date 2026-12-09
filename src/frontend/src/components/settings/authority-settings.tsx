/**
 * App-wide Authority Resolution settings (ARF 1.2.0 beta, #1294). Admins set them; others see them read-only.
 * The policy-basis gate: what an expired, not-yet-valid or superseded policy reference does to a decision.
 */
import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Label } from '@/components/ui/label';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Skeleton } from '@/components/ui/skeleton';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import { authorityErrorMessage } from '@/components/authority-resolution/authority-errors';

const FEATURE_ID = 'authority-resolution';

export type BasisMode = 'off' | 'conditional' | 'strict';

export interface AuthoritySettingsState {
  authority_basis_enforcement: BasisMode;
  authority_require_three_functions?: boolean;
  authority_dna_max_age_days?: number;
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

  const saveBasis = async (mode: BasisMode) => {
    setSaving(true);
    const { data, error, errorCode } = await put<AuthoritySettingsState>(
      '/api/authority/settings', { authority_basis_enforcement: mode });
    setSaving(false);
    if (error) {
      toast({ title: authorityErrorMessage(t, error, errorCode), variant: 'destructive' });
      return;
    }
    setState(data);
    toast({ title: t('appSettings.saved') });
  };

  if (loading) {
    return (
      <section className="space-y-3 border-t pt-6">
        <Skeleton className="h-16 w-full" />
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
    </section>
  );
}
