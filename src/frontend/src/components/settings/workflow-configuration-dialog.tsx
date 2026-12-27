import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { useToast } from '@/hooks/use-toast';
import { useApi } from '@/hooks/use-api';

import { ContentSkeleton } from '@/components/common/content-skeleton';
import EntityPatternsField from './entity-patterns-field';
import TagSyncConfigsField from './tag-sync-configs-field';
import { WorkflowParameterDefinition, EntityPatternConfig, TagSyncConfig } from '@/types/workflow-configurations';
import { ActionSpinner } from '@/components/ui/action-spinner';

// Stands in for the parameters while they load (see ContentSkeleton). The
// prefixed names keep the sample's field ids apart from real ones, and no
// stored configuration value matches them, so the sample fields are empty.
const SAMPLE_PARAMETER_DEFS: WorkflowParameterDefinition[] = [
  { name: '__sample_catalog', type: 'string', description: 'Catalog to scan' },
  { name: '__sample_max_rows', type: 'integer', min_value: 1, max_value: 1000 },
  { name: '__sample_enabled', type: 'boolean' },
];

// Radix Select cannot use '' as an item value
const NO_TEAM = '__no_team__';

interface TeamOption {
  id: string;
  name: string;
  title?: string | null;
}

interface WorkflowConfigurationDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workflowId: string;
  workflowName: string;
}

export default function WorkflowConfigurationDialog({
  open,
  onOpenChange,
  workflowId,
  workflowName
}: WorkflowConfigurationDialogProps) {
  const { t } = useTranslation(['settings', 'common']);
  const { toast } = useToast();
  const { get, put } = useApi();

  const [parameterDefs, setParameterDefs] = useState<WorkflowParameterDefinition[]>([]);
  const [configuration, setConfiguration] = useState<Record<string, any>>({});
  // Version of the saved configuration as read; the save sends it back (409 if stale).
  const [configVersion, setConfigVersion] = useState<number>(0);
  // Starts loading: the first open shows the skeleton, not "no parameters"
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  // Teams for `team` parameters: null until loaded, 'failed' when the list is denied
  const [teams, setTeams] = useState<TeamOption[] | 'failed' | null>(null);
  const hasTeamParameter = parameterDefs.some(def => def.type === 'team');
  // The saved configuration couldn't be read: saving would overwrite it with defaults.
  const [loadFailed, setLoadFailed] = useState(false);

  // useApi doesn't throw on an error answer: it returns {error, errorCode}. A coded
  // error gets its translated message; otherwise the server's text, then the fallback.
  const errorText = (result: { error?: string | null; errorCode?: string | null }, fallbackKey: string) =>
    result.errorCode
      ? t(`settings:workflowConfig.errorCodes.${result.errorCode}`, {
          defaultValue: result.error || t(fallbackKey),
        })
      : result.error || t(fallbackKey);

  const showError = (description: string) =>
    toast({ title: t('common:status.error'), description, variant: 'destructive' });

  useEffect(() => {
    if (open && workflowId) {
      loadConfiguration();
    } else if (!workflowId) {
      // Nothing to load: show the empty state, not the skeleton
      setLoading(false);
    }
  }, [open, workflowId]);

  useEffect(() => {
    if (!open || !hasTeamParameter) return;
    let cancelled = false;
    get<TeamOption[]>('/api/teams').then(response => {
      if (cancelled) return;
      setTeams(response.error || !Array.isArray(response.data) ? 'failed' : response.data);
    });
    return () => { cancelled = true; };
  }, [open, hasTeamParameter, get]);

  const loadConfiguration = async () => {
    setLoading(true);
    // Each open loads the teams again: an earlier list or failure isn't shown
    setTeams(null);
    setLoadFailed(false);
    // Never carry another workflow's (or an earlier load's) version into a save.
    setConfigVersion(0);
    try {
      // Load parameter definitions
      const defsResponse = await get<WorkflowParameterDefinition[]>(
        `/api/jobs/workflows/${encodeURIComponent(workflowId)}/parameter-definitions`
      );
      if (defsResponse.error) {
        setLoadFailed(true);
        showError(errorText(defsResponse, 'settings:workflowConfig.loadError'));
        return;
      }

      if (defsResponse.data) {
        setParameterDefs(defsResponse.data);
        
        // Initialize configuration with defaults
        const defaults: Record<string, any> = {};
        defsResponse.data.forEach(def => {
          if (def.default !== undefined) {
            defaults[def.name] = def.default;
          }
        });
        
        // Load saved configuration
        const configResponse = await get<{ workflow_id: string; configuration: Record<string, any>; version: number }>(
          `/api/jobs/workflows/${encodeURIComponent(workflowId)}/configuration`
        );
        if (configResponse.error) {
          setLoadFailed(true);
          showError(errorText(configResponse, 'settings:workflowConfig.loadError'));
          return;
        }
        setConfigVersion(configResponse.data?.version ?? 0);

        if (configResponse.data?.configuration) {
          // Merge saved configuration with defaults
          setConfiguration({ ...defaults, ...configResponse.data.configuration });
        } else {
          setConfiguration(defaults);
        }
      }
    } catch (error: any) {
      setLoadFailed(true);
      showError(error.message || t('settings:workflowConfig.loadError'));
    } finally {
      setLoading(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const result = await put<{ warnings?: { code: string; params?: Record<string, unknown>; message?: string }[] }>(
        `/api/jobs/workflows/${encodeURIComponent(workflowId)}/configuration`,
        { configuration, version: configVersion }
      );
      if (result.error) {
        // Nothing was kept (stale version, rolled-back job update, invalid schedule,
        // unknown team): stay open with the edits so the admin can act on the message.
        showError(result.errorCode === 'team_not_found'
          ? t('settings:workflowConfig.errors.teamNotFound', { teamId: result.errorParams?.team_id ?? '' })
          : errorText(result, 'settings:workflowConfig.saveError'));
        return;
      }

      toast({
        title: t('common:status.success'),
        description: t('settings:workflowConfig.saveSuccess')
      });
      // Saved, but the installed job couldn't be given new arguments
      for (const warning of result.data?.warnings ?? []) {
        toast({
          title: t('common:status.warning'),
          description: warning.code === 'job_arguments_not_updated'
            ? t('settings:workflowConfig.warnings.jobArgumentsNotUpdated', {
              arguments: ((warning.params?.arguments as string[] | undefined) ?? []).join(', '),
            })
            : warning.message ?? warning.code,
        });
      }

      onOpenChange(false);
    } catch (error: any) {
      showError(error.message || t('settings:workflowConfig.saveError'));
    } finally {
      setSaving(false);
    }
  };

  const renderField = (paramDef: WorkflowParameterDefinition) => {
    const value = configuration[paramDef.name];
    
    switch (paramDef.type) {
      case 'string':
        return (
          <div key={paramDef.name} className="space-y-2">
            <Label htmlFor={paramDef.name}>
              {paramDef.name}
              {paramDef.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            {paramDef.description && (
              <p className="text-sm text-muted-foreground">{paramDef.description}</p>
            )}
            <Input
              id={paramDef.name}
              value={value || ''}
              onChange={(e) => setConfiguration({ ...configuration, [paramDef.name]: e.target.value })}
              placeholder={paramDef.default?.toString() || ''}
              required={paramDef.required}
            />
          </div>
        );
      
      case 'integer':
        return (
          <div key={paramDef.name} className="space-y-2">
            <Label htmlFor={paramDef.name}>
              {paramDef.name}
              {paramDef.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            {paramDef.description && (
              <p className="text-sm text-muted-foreground">{paramDef.description}</p>
            )}
            <Input
              id={paramDef.name}
              type="number"
              value={value !== undefined ? value : ''}
              onChange={(e) => setConfiguration({ ...configuration, [paramDef.name]: parseInt(e.target.value) || 0 })}
              min={paramDef.min_value}
              max={paramDef.max_value}
              required={paramDef.required}
            />
          </div>
        );
      
      case 'boolean':
        return (
          <div key={paramDef.name} className="flex items-center space-x-2 py-2">
            <Switch
              id={paramDef.name}
              checked={!!value}
              onCheckedChange={(checked) => setConfiguration({ ...configuration, [paramDef.name]: checked })}
            />
            <Label htmlFor={paramDef.name} className="cursor-pointer">
              {paramDef.name}
              {paramDef.description && <span className="text-sm text-muted-foreground ml-2">- {paramDef.description}</span>}
            </Label>
          </div>
        );
      
      case 'select':
        return (
          <div key={paramDef.name} className="space-y-2">
            <Label htmlFor={paramDef.name}>
              {paramDef.name}
              {paramDef.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            {paramDef.description && (
              <p className="text-sm text-muted-foreground">{paramDef.description}</p>
            )}
            <Select
              value={value?.toString() || ''}
              onValueChange={(val) => setConfiguration({ ...configuration, [paramDef.name]: val })}
            >
              <SelectTrigger id={paramDef.name}>
                <SelectValue placeholder={t('settings:workflowConfig.selectOption')} />
              </SelectTrigger>
              <SelectContent>
                {paramDef.options?.map(option => (
                  <SelectItem key={option} value={option}>
                    {option}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        );
      
      case 'team': {
        const teamList = Array.isArray(teams) ? teams : [];
        const selected = typeof value === 'string' && value ? value : '';
        // A saved team that no longer exists stays visible, so it can be cleared.
        // Until the list loads (or when it can't), the saved id is shown as it is.
        const loaded = Array.isArray(teams);
        const missing = selected && loaded && !teamList.some(team => team.id === selected);
        return (
          <div key={paramDef.name} className="space-y-2">
            <Label htmlFor={paramDef.name}>
              {paramDef.name}
              {paramDef.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            {paramDef.description && (
              <p className="text-sm text-muted-foreground">{paramDef.description}</p>
            )}
            <Select
              value={selected || NO_TEAM}
              onValueChange={(val) => setConfiguration({ ...configuration, [paramDef.name]: val === NO_TEAM ? null : val })}
              disabled={teams === 'failed'}
            >
              <SelectTrigger id={paramDef.name}>
                <SelectValue placeholder={t('settings:workflowConfig.noTeam')} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NO_TEAM}>{t('settings:workflowConfig.noTeam')}</SelectItem>
                {missing && (
                  <SelectItem value={selected}>{t('settings:workflowConfig.unknownTeam', { teamId: selected })}</SelectItem>
                )}
                {selected && !loaded && <SelectItem value={selected}>{selected}</SelectItem>}
                {teamList.map(team => (
                  <SelectItem key={team.id} value={team.id}>
                    {team.title || team.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {teams === 'failed' && (
              <p className="text-sm text-destructive">{t('settings:workflowConfig.teamsUnavailable')}</p>
            )}
          </div>
        );
      }

      case 'entity_patterns':
        return (
          <div key={paramDef.name} className="space-y-2">
            <Label>
              {paramDef.name}
              {paramDef.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            {paramDef.description && (
              <p className="text-sm text-muted-foreground mb-2">{paramDef.description}</p>
            )}
            <EntityPatternsField
              value={(value as EntityPatternConfig[]) || []}
              onChange={(patterns) => setConfiguration({ ...configuration, [paramDef.name]: patterns })}
              entityTypes={paramDef.entity_types || ['contract', 'product', 'domain']}
            />
          </div>
        );

      case 'tag_sync_configs':
        return (
          <div key={paramDef.name} className="space-y-2">
            <Label>
              {paramDef.name}
              {paramDef.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            {paramDef.description && (
              <p className="text-sm text-muted-foreground mb-2">{paramDef.description}</p>
            )}
            <TagSyncConfigsField
              value={(value as TagSyncConfig[]) || []}
              onChange={(configs) => setConfiguration({ ...configuration, [paramDef.name]: configs })}
              entityTypes={paramDef.entity_types || ['semantic_assignment', 'data_domain', 'data_contract', 'data_product']}
            />
          </div>
        );

      default:
        return null;
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('settings:workflowConfig.title', { name: workflowName })}</DialogTitle>
          <DialogDescription>
            {t('settings:workflowConfig.description')}
          </DialogDescription>
        </DialogHeader>

        <ContentSkeleton
          data={parameterDefs}
          sample={SAMPLE_PARAMETER_DEFS}
          loading={loading}
          empty={parameterDefs.length === 0}
          emptyMessage={<p className="text-muted-foreground py-4">{t('settings:workflowConfig.noParameters')}</p>}
          contentClassName="space-y-6 py-4"
        >
          {(defs) => defs.map(paramDef => renderField(paramDef))}
        </ContentSkeleton>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
            {t('common:actions.cancel')}
          </Button>
          <Button onClick={handleSave} disabled={loading || saving || loadFailed}>
            {saving && <ActionSpinner className="mr-2" />}
            {t('settings:workflowConfig.saveButton')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

