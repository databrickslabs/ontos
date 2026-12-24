import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import DeliveryOutboxList from '@/components/settings/delivery-outbox-list';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import { Separator } from '@/components/ui/separator';
import { Save, Truck } from 'lucide-react';
import { SettingsFormSkeleton } from '@/components/common/list-view-skeleton';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import { useToast } from '@/hooks/use-toast';
import { ActionSpinner } from '@/components/ui/action-spinner';

interface DeliveryModeSettings {
  deliveryModeDirect: boolean;
  deliveryModeIndirect: boolean;
  deliveryModeManual: boolean;
  deliveryDirectDryRun: boolean;
  gitAutoCommit: boolean;
  gitAutoCommitInterval: number;
}

// Seconds the auto-commit interval accepts (the backend checks the same)
const AUTO_COMMIT_MIN = 10;
const AUTO_COMMIT_MAX = 86400;

export default function DeliverySettings() {
  const { t } = useTranslation(['settings', 'common']);
  const { hasPermission } = usePermissions();
  const { toast } = useToast();

  const hasWriteAccess = hasPermission('settings-delivery', FeatureAccessLevel.READ_WRITE);

  const [settings, setSettings] = useState<DeliveryModeSettings>({
    deliveryModeDirect: false,
    deliveryModeIndirect: false,
    deliveryModeManual: true,
    deliveryDirectDryRun: false,
    gitAutoCommit: false,
    gitAutoCommitInterval: 60,
  });
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);

  useEffect(() => {
    const fetchSettings = async () => {
      setIsLoading(true);
      try {
        const response = await fetch('/api/settings');
        if (response.ok) {
          const data = await response.json();
          setSettings({
            deliveryModeDirect: data.delivery_mode_direct || false,
            deliveryModeIndirect: data.delivery_mode_indirect || false,
            deliveryModeManual: data.delivery_mode_manual ?? true,
            deliveryDirectDryRun: data.delivery_direct_dry_run || false,
            gitAutoCommit: data.git_auto_commit || false,
            gitAutoCommitInterval: data.git_auto_commit_interval ?? 60,
          });
        }
      } catch (error) {
        console.error('Failed to fetch delivery settings:', error);
      } finally {
        setIsLoading(false);
      }
    };
    fetchSettings();
  }, []);

  // The interval is shown (edited and checked) only while indirect mode and auto-commit are on
  const intervalShown = settings.deliveryModeIndirect && settings.gitAutoCommit;
  const intervalValid =
    Number.isInteger(settings.gitAutoCommitInterval) &&
    settings.gitAutoCommitInterval >= AUTO_COMMIT_MIN &&
    settings.gitAutoCommitInterval <= AUTO_COMMIT_MAX;

  const handleSave = async () => {
    setIsSaving(true);
    try {
      const response = await fetch('/api/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          delivery_mode_direct: settings.deliveryModeDirect,
          delivery_mode_indirect: settings.deliveryModeIndirect,
          delivery_mode_manual: settings.deliveryModeManual,
          delivery_direct_dry_run: settings.deliveryDirectDryRun,
          git_auto_commit: settings.gitAutoCommit,
          // The interval is only edited (and checked) while it is shown
          ...(intervalShown ? { git_auto_commit_interval: settings.gitAutoCommitInterval } : {}),
        }),
      });
      if (response.ok) {
        toast({
          title: t('settings:delivery.saveButton', 'Delivery settings saved successfully'),
        });
      } else {
        throw new Error('Failed to save delivery settings');
      }
    } catch (error) {
      toast({
        title: t('settings:general.messages.saveError', 'Failed to save settings'),
        variant: 'destructive',
      });
    } finally {
      setIsSaving(false);
    }
  };

  if (isLoading) {
    return (
      <>
        <div className="mb-6">
          <h1 className="text-3xl font-bold flex items-center gap-2">
            <Truck className="w-8 h-8" />
            {t('settings:delivery.title', 'Delivery Modes')}
          </h1>
          <p className="text-muted-foreground mt-1">
            {t('settings:delivery.description', 'Configure how governance changes are propagated to external systems. Multiple modes can be active simultaneously.')}
          </p>
        </div>
        <SettingsFormSkeleton sections={3} fieldsPerSection={1} showTitle={false} />
      </>
    );
  }

  return (
    <>
      <div className="mb-6">
        <h1 className="text-3xl font-bold flex items-center gap-2">
          <Truck className="w-8 h-8" />
          {t('settings:delivery.title', 'Delivery Modes')}
        </h1>
        <p className="text-muted-foreground mt-1">
          {t('settings:delivery.description', 'Configure how governance changes are propagated to external systems. Multiple modes can be active simultaneously.')}
        </p>
      </div>

      <div className="space-y-6">
        {/* Direct Mode */}
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <div className="space-y-0.5">
              <Label htmlFor="delivery-direct" className="text-base font-medium">
                {t('settings:delivery.direct.label', 'Direct Mode')}
              </Label>
              <p className="text-sm text-muted-foreground">
                {t('settings:delivery.direct.description', 'Apply changes directly to Unity Catalog via SDK (GRANTs, tag assignments).')}
              </p>
            </div>
            <Switch
              id="delivery-direct"
              checked={settings.deliveryModeDirect}
              onCheckedChange={(checked) => setSettings(prev => ({ ...prev, deliveryModeDirect: checked }))}
              disabled={!hasWriteAccess || isLoading}
            />
          </div>

          {settings.deliveryModeDirect && (
            <div className="ml-6 flex items-center space-x-2">
              <Switch
                id="delivery-direct-dry-run"
                checked={settings.deliveryDirectDryRun}
                onCheckedChange={(checked) => setSettings(prev => ({ ...prev, deliveryDirectDryRun: checked }))}
                disabled={!hasWriteAccess || isLoading}
              />
              <Label htmlFor="delivery-direct-dry-run" className="text-sm">
                {t('settings:delivery.direct.dryRun', 'Dry-run mode (log changes without applying)')}
              </Label>
            </div>
          )}
        </div>

        <Separator />

        {/* Indirect Mode */}
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <div className="space-y-0.5">
              <Label htmlFor="delivery-indirect" className="text-base font-medium">
                {t('settings:delivery.indirect.label', 'Indirect Mode')}
              </Label>
              <p className="text-sm text-muted-foreground">
                {t('settings:delivery.indirect.description', 'Persist changes as YAML files in a Git repository for CI/CD integration.')}
              </p>
            </div>
            <Switch
              id="delivery-indirect"
              checked={settings.deliveryModeIndirect}
              onCheckedChange={(checked) => setSettings(prev => ({ ...prev, deliveryModeIndirect: checked }))}
              disabled={!hasWriteAccess || isLoading}
            />
          </div>

          {settings.deliveryModeIndirect && (
            <div className="ml-6 p-4 bg-muted/50 rounded-lg space-y-3">
              <p className="text-sm text-muted-foreground">
                {t('settings:delivery.indirect.gitInfo', 'Configure Git repository in the Git tab. Changes will be exported to the configured UC Volume under /git-export/.')}
              </p>
              <div className="flex items-center justify-between">
                <div className="space-y-0.5">
                  <Label htmlFor="git-auto-commit" className="text-sm font-medium">
                    {t('settings:delivery.indirect.autoCommit.label', 'Auto-commit')}
                  </Label>
                  <p className="text-sm text-muted-foreground">
                    {t('settings:delivery.indirect.autoCommit.description', 'Commit and push the exported changes on a timer. Off: an admin reviews and pushes them from the Git tab.')}
                  </p>
                </div>
                <Switch
                  id="git-auto-commit"
                  checked={settings.gitAutoCommit}
                  onCheckedChange={(checked) => setSettings(prev => ({ ...prev, gitAutoCommit: checked }))}
                  disabled={!hasWriteAccess || isLoading}
                />
              </div>
              {settings.gitAutoCommit && (
                <div className="space-y-1">
                  <Label htmlFor="git-auto-commit-interval" className="text-sm">
                    {t('settings:delivery.indirect.autoCommit.interval', 'Interval (seconds)')}
                  </Label>
                  <Input
                    id="git-auto-commit-interval"
                    type="number"
                    min={AUTO_COMMIT_MIN}
                    max={AUTO_COMMIT_MAX}
                    className="w-40"
                    value={Number.isNaN(settings.gitAutoCommitInterval) ? '' : settings.gitAutoCommitInterval}
                    onChange={(e) => setSettings(prev => ({ ...prev, gitAutoCommitInterval: e.target.valueAsNumber }))}
                    disabled={!hasWriteAccess || isLoading}
                    aria-invalid={!intervalValid}
                  />
                  {!intervalValid && (
                    <p className="text-sm text-destructive">
                      {t('settings:delivery.indirect.autoCommit.intervalInvalid', 'Enter a whole number of seconds from {{min}} to {{max}}.', { min: AUTO_COMMIT_MIN, max: AUTO_COMMIT_MAX })}
                    </p>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        <Separator />

        {/* Manual Mode */}
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <div className="space-y-0.5">
              <Label htmlFor="delivery-manual" className="text-base font-medium">
                {t('settings:delivery.manual.label', 'Manual Mode')}
              </Label>
              <p className="text-sm text-muted-foreground">
                {t('settings:delivery.manual.description', 'Generate notifications for admins to apply changes manually in external systems.')}
              </p>
            </div>
            <Switch
              id="delivery-manual"
              checked={settings.deliveryModeManual}
              onCheckedChange={(checked) => setSettings(prev => ({ ...prev, deliveryModeManual: checked }))}
              disabled={!hasWriteAccess || isLoading}
            />
          </div>
        </div>
        {hasWriteAccess && (
          <div className="pt-4">
            <Button onClick={handleSave} disabled={isSaving || (intervalShown && !intervalValid)}>
              {isSaving ? (
                <ActionSpinner className="mr-2" />
              ) : (
                <Save className="mr-2 h-4 w-4" />
              )}
              {t('settings:delivery.saveButton', 'Save Delivery Settings')}
            </Button>
          </div>
        )}
      </div>

      <Separator className="my-6" />
      {/* Changes not delivered yet, with "Deliver again" (#1688) */}
      <DeliveryOutboxList canWrite={hasWriteAccess} />
    </>
  );
}
