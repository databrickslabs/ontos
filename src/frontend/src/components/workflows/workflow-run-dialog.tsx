/**
 * WorkflowRunDialog — starts a `manual` workflow from the Workflows list.
 *
 * Asks for the entity the run is about (type + entity), calls
 * `POST /api/workflows/{id}/execute?entity_type=...&entity_id=...` and shows
 * the resulting execution. Types that have a list endpoint get a picker; the
 * rest take the entity id as text.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Play } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { getEntityTypeLabel } from '@/lib/workflow-labels';
import { useDefaultWorkflowText } from '@/lib/workflow-default-texts';
import type { EntityType, ProcessWorkflow, WorkflowExecution } from '@/types/process-workflow';
import { ActionSpinner } from '@/components/ui/action-spinner';

/** Entity types a manual workflow can be run against when its trigger lists none. */
const RUNNABLE_ENTITY_TYPES: EntityType[] = [
  'data_product',
  'data_contract',
  'domain',
  'project',
  'catalog',
  'schema',
  'table',
  'view',
];

/** Entity types that can be picked from a list; the others take an id as text. */
const LIST_ENDPOINTS: Partial<Record<EntityType, string>> = {
  data_product: '/api/data-products',
  data_contract: '/api/data-contracts',
  domain: '/api/data-domains',
  project: '/api/projects',
};

interface EntityOption {
  id: string;
  label: string;
}

function toOptions(raw: unknown): EntityOption[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item: any) => {
      const id = item?.id;
      if (!id) return null;
      const label = item.name ?? item.title ?? item.info?.title ?? id;
      return { id: String(id), label: String(label) };
    })
    .filter((o): o is EntityOption => o !== null);
}

/** How often the run dialog asks for the execution while it runs (#1716). */
const RUN_POLL_MS = 1500;

/** Failed polls in a row before the dialog stops following the run. */
const RUN_POLL_FAILURES = 5;

/** A run in progress; a paused one waits for an approver, so it isn't followed. */
const isRunningStatus = (status?: string) => status === 'pending' || status === 'running';

export interface WorkflowRunDialogProps {
  workflow: ProcessWorkflow | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Called after the run was accepted, with the execution the API returned. */
  onExecuted?: (execution: WorkflowExecution) => void;
  /** Opens the execution detail; the parent owns that dialog. */
  onViewExecution?: (execution: WorkflowExecution) => void;
}

export function WorkflowRunDialog({
  workflow,
  open,
  onOpenChange,
  onExecuted,
  onViewExecution,
}: WorkflowRunDialogProps) {
  const { t } = useTranslation(['workflows', 'common']);
  const { get, post } = useApi();
  // The latest onExecuted, so the follow-up poll doesn't restart when the parent re-renders
  const onExecutedRef = useRef(onExecuted);
  onExecutedRef.current = onExecuted;
  const { toast } = useToast();
  const defaultWorkflowText = useDefaultWorkflowText();

  const entityTypes = useMemo<EntityType[]>(() => {
    const declared = workflow?.trigger?.entity_types ?? [];
    return declared.length > 0 ? declared : RUNNABLE_ENTITY_TYPES;
  }, [workflow]);

  const [entityType, setEntityType] = useState<EntityType>(entityTypes[0]);
  const [entityId, setEntityId] = useState('');
  const [entityName, setEntityName] = useState('');
  const [options, setOptions] = useState<EntityOption[]>([]);
  const [optionsLoading, setOptionsLoading] = useState(false);
  const [optionsError, setOptionsError] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [result, setResult] = useState<WorkflowExecution | null>(null);
  // Failed polls of the running execution in a row (#1716)
  const [pollFailures, setPollFailures] = useState(0);

  // Reset whenever the dialog opens for a workflow.
  useEffect(() => {
    if (!open) return;
    setEntityType(entityTypes[0]);
    setEntityId('');
    setEntityName('');
    setRunError(null);
    setResult(null);
    // A run followed before may have used up the retries; the next one starts afresh (#1899)
    setPollFailures(0);
  }, [open, workflow?.id, entityTypes]);

  const listEndpoint = LIST_ENDPOINTS[entityType];

  useEffect(() => {
    if (!open || !listEndpoint) {
      setOptions([]);
      setOptionsError(false);
      return;
    }
    let cancelled = false;
    setOptionsLoading(true);
    setOptionsError(false);
    (async () => {
      const res = await get<unknown>(listEndpoint);
      if (cancelled) return;
      if (res.error) {
        setOptions([]);
        setOptionsError(true);
      } else {
        setOptions(toOptions(res.data));
      }
      setOptionsLoading(false);
    })();
    return () => {
      cancelled = true;
    };
    // `get` is stable (useCallback) in useApi.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, listEndpoint]);

  const handleTypeChange = (value: string) => {
    setEntityType(value as EntityType);
    setEntityId('');
    setEntityName('');
  };

  const handlePick = (id: string) => {
    setEntityId(id);
    setEntityName(options.find((o) => o.id === id)?.label ?? '');
  };

  const canRun = !!workflow && entityId.trim().length > 0 && !isRunning && !result;

  const handleRun = async () => {
    if (!workflow || !canRun) return;
    setIsRunning(true);
    setRunError(null);
    const params = new URLSearchParams({ entity_type: entityType, entity_id: entityId.trim() });
    if (entityName.trim()) params.set('entity_name', entityName.trim());
    // wait=false: the run is recorded and answered 202 at once; it's followed below
    params.set('wait', 'false');
    const res = await post<WorkflowExecution>(
      `/api/workflows/${encodeURIComponent(workflow.id)}/execute?${params.toString()}`,
      {},
    );
    setIsRunning(false);
    if (res.error || !res.data) {
      // The endpoint's detail is English text; show it only when it carries a code
      const message = res.errorCode
        ? t(`workflows:runDialog.errors.${res.errorCode}`, {
            defaultValue: t('workflows:runDialog.failed'),
          })
        : t('workflows:runDialog.failed');
      setRunError(message);
      toast({
        title: t('common:toast.error'),
        description: message,
        variant: 'destructive',
      });
      return;
    }
    // A new run gets every retry, whatever happened to the last one (#1899)
    setPollFailures(0);
    setResult(res.data);
    onExecutedRef.current?.(res.data);
  };

  // Follow the run until it finishes (or waits for an approver): poll its execution.
  // A failed poll is tried again; after RUN_POLL_FAILURES in a row the follow stops.
  useEffect(() => {
    if (!result || !isRunningStatus(result.status)) return;
    if (pollFailures >= RUN_POLL_FAILURES) return;
    let cancelled = false;
    const timer = setTimeout(async () => {
      const res = await get<WorkflowExecution>(
        `/api/workflows/executions/${encodeURIComponent(result.id)}`,
      );
      if (cancelled) return;
      if (res.error || !res.data) {
        setPollFailures((n) => n + 1);
        return;
      }
      setPollFailures(0);
      setResult(res.data);
      if (!isRunningStatus(res.data.status)) onExecutedRef.current?.(res.data);
    }, RUN_POLL_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [result, get, pollFailures]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t('workflows:runDialog.title', { name: workflow?.name ?? '' })}</DialogTitle>
          <DialogDescription>{t('workflows:runDialog.description')}</DialogDescription>
        </DialogHeader>

        {result ? (
          <div className="space-y-3 py-2" data-testid="run-result">
            {pollFailures >= RUN_POLL_FAILURES && (
              // The run did start; only following it failed
              <p className="text-sm text-destructive" role="alert">{t('workflows:runDialog.followFailed')}</p>
            )}
            <div className="flex items-center gap-2">
              <span className="text-sm font-medium">{t('workflows:runDialog.resultStatus')}</span>
              <Badge variant={result.status === 'failed' ? 'destructive' : 'default'}>
                {t(`workflows:execution.executionStates.${result.status}`, {
                  defaultValue: result.status,
                })}
              </Badge>
            </div>
            {result.entity_name || result.entity_id ? (
              <div className="text-sm text-muted-foreground">
                {t('workflows:runDialog.resultEntity', {
                  type: getEntityTypeLabel(entityType, t),
                  name: result.entity_name || result.entity_id,
                })}
              </div>
            ) : null}
            {result.error_message ? (
              <p className="text-sm text-destructive">{defaultWorkflowText(result.error_message)}</p>
            ) : null}
          </div>
        ) : (
          <div className="space-y-4 py-2">
            <div className="space-y-2">
              <Label htmlFor="run-entity-type">{t('workflows:runDialog.entityType')}</Label>
              <Select value={entityType} onValueChange={handleTypeChange} disabled={isRunning}>
                <SelectTrigger id="run-entity-type">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {entityTypes.map((et) => (
                    <SelectItem key={et} value={et}>
                      {getEntityTypeLabel(et, t)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {listEndpoint && !optionsError ? (
              <div className="space-y-2">
                <Label htmlFor="run-entity">{t('workflows:runDialog.entity')}</Label>
                <Select value={entityId} onValueChange={handlePick} disabled={isRunning || optionsLoading}>
                  <SelectTrigger id="run-entity">
                    <SelectValue
                      placeholder={
                        optionsLoading
                          ? t('workflows:runDialog.loading')
                          : t('workflows:runDialog.selectEntity')
                      }
                    />
                  </SelectTrigger>
                  <SelectContent>
                    {options.map((o) => (
                      <SelectItem key={o.id} value={o.id}>
                        {o.label}
                      </SelectItem>
                    ))}
                    {options.length === 0 && !optionsLoading && (
                      <div className="px-2 py-1.5 text-xs text-muted-foreground">
                        {t('workflows:runDialog.noEntities')}
                      </div>
                    )}
                  </SelectContent>
                </Select>
              </div>
            ) : (
              <>
                {optionsError && (
                  <p className="text-xs text-muted-foreground">{t('workflows:runDialog.listFailed')}</p>
                )}
                <div className="space-y-2">
                  <Label htmlFor="run-entity-id">{t('workflows:runDialog.entityId')}</Label>
                  <Input
                    id="run-entity-id"
                    value={entityId}
                    onChange={(e) => setEntityId(e.target.value)}
                    placeholder={t('workflows:runDialog.entityIdPlaceholder')}
                    disabled={isRunning}
                  />
                  <p className="text-xs text-muted-foreground">{t('workflows:runDialog.entityIdHelp')}</p>
                </div>
              </>
            )}

            {runError && <p className="text-sm text-destructive" role="alert">{runError}</p>}
          </div>
        )}

        <DialogFooter>
          {result ? (
            <>
              <Button variant="outline" onClick={() => onOpenChange(false)}>
                {t('common:actions.close')}
              </Button>
              {onViewExecution && (
                <Button onClick={() => onViewExecution(result)}>
                  {t('workflows:runDialog.viewExecution')}
                </Button>
              )}
            </>
          ) : (
            <>
              <Button variant="outline" onClick={() => onOpenChange(false)} disabled={isRunning}>
                {t('common:actions.cancel')}
              </Button>
              <Button onClick={handleRun} disabled={!canRun}>
                {isRunning ? (
                  <ActionSpinner className="mr-2" />
                ) : (
                  <Play className="h-4 w-4 mr-2" />
                )}
                {t('workflows:runDialog.run')}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default WorkflowRunDialog;
