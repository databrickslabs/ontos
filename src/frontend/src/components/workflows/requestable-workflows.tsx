/**
 * Workflows a user runs on a data product or contract from its Request dialog.
 *
 * A manual workflow marked "requestable" (Workflows → trigger) is listed as
 * an extra request type; choosing it shows its description and runs it on the
 * entity (`POST /api/workflows/{id}/request`), e.g. "Export to Collibra".
 */
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2, Play } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { SelectItem, SelectLabel, SelectGroup, SelectSeparator } from '@/components/ui/select';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import type { WorkflowExecution } from '@/types/process-workflow';

export type RequestableEntityType = 'data_product' | 'data_contract';

export interface RequestableWorkflow {
  id: string;
  name: string;
  description?: string | null;
}

/** Select values of workflow items carry this prefix, apart from the dialog's own request types. */
export const WORKFLOW_REQUEST_PREFIX = 'workflow:';

export function workflowIdOfRequestValue(value: string): string | null {
  return value.startsWith(WORKFLOW_REQUEST_PREFIX) ? value.slice(WORKFLOW_REQUEST_PREFIX.length) : null;
}

/** The requestable workflows for this entity type, loaded while the dialog is open. */
export function useRequestableWorkflows(entityType: RequestableEntityType, isOpen: boolean): RequestableWorkflow[] {
  const { get } = useApi();
  const [workflows, setWorkflows] = useState<RequestableWorkflow[]>([]);
  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    (async () => {
      const res = await get<RequestableWorkflow[]>(`/api/workflows/requestable?entity_type=${entityType}`);
      if (!cancelled) setWorkflows(res && !res.error && Array.isArray(res.data) ? res.data : []);
    })();
    return () => { cancelled = true; };
  }, [isOpen, entityType, get]);
  return workflows;
}

/** The workflow items of the request-type Select (nothing when there are none). */
export function RequestableWorkflowItems({ workflows }: { workflows: RequestableWorkflow[] }) {
  const { t } = useTranslation(['workflows']);
  if (workflows.length === 0) return null;
  return (
    <>
      <SelectSeparator />
      <SelectGroup>
        <SelectLabel>{t('workflows:requestable.groupLabel')}</SelectLabel>
        {workflows.map((w) => (
          <SelectItem key={w.id} value={`${WORKFLOW_REQUEST_PREFIX}${w.id}`}>
            <div className="flex items-center gap-2">
              <Play className="h-4 w-4" />
              {w.name}
            </div>
          </SelectItem>
        ))}
      </SelectGroup>
    </>
  );
}

interface RunButtonProps {
  workflow: RequestableWorkflow;
  entityType: RequestableEntityType;
  entityId: string;
  onDone: () => void;
}

/** Runs the chosen workflow on the entity and reports how the run ended. */
export function RequestableWorkflowRunButton({ workflow, entityType, entityId, onDone }: RunButtonProps) {
  const { t } = useTranslation(['workflows', 'common']);
  const { post } = useApi();
  const { toast } = useToast();
  const [running, setRunning] = useState(false);

  const run = async () => {
    setRunning(true);
    const params = new URLSearchParams({ entity_type: entityType, entity_id: entityId });
    const res = await post<WorkflowExecution>(
      `/api/workflows/${encodeURIComponent(workflow.id)}/request?${params.toString()}`, {},
    );
    setRunning(false);
    const status = res.data?.status;
    if (res.error || !status || status === 'failed' || status === 'cancelled') {
      toast({
        title: t('common:toast.error'),
        description: t('workflows:requestable.failed', { name: workflow.name }),
        variant: 'destructive',
      });
      return;
    }
    toast({
      title: t('common:toast.success'),
      description: status === 'paused'
        ? t('workflows:requestable.waiting', { name: workflow.name })
        : t('workflows:requestable.succeeded', { name: workflow.name }),
    });
    onDone();
  };

  return (
    <Button onClick={run} disabled={running}>
      {running ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Play className="mr-2 h-4 w-4" />}
      {t('workflows:requestable.run')}
    </Button>
  );
}
