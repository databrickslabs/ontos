import { DialogSkeleton } from '@/components/common/list-view-skeleton';
import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Link as RouterLink } from 'react-router-dom';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
  DialogDescription,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Check, XCircle, ExternalLink, ChevronDown } from 'lucide-react';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { useIsOntosAdmin } from '@/hooks/use-is-ontos-admin';
import { approvalEntityTypeLabel, approvalFieldLabel, approvalFieldValue, isEmptyApprovalValue } from '@/lib/approval-payload-labels';
import { getUnderlyingEntityDetailPath } from '@/lib/entity-detail-path';
import { useKnowledgeGraphStore } from '@/stores/knowledge-graph-store';
import { useDefaultWorkflowText } from '@/lib/workflow-default-texts';
import { ActionSpinner } from '@/components/ui/action-spinner';

/** Built from GET /api/workflows/for-trigger/for_approval_response (first step used for dialog). */
interface DefaultResponseWorkflowStep {
  workflow_id: string;
  workflow_name: string;
  step_id: string;
  step_name: string;
  step_type: string;
  config: {
    title?: string;
    description?: string;
    required_fields?: Array<{ id: string; label: string; type: string; required?: boolean }>;
  };
}

// Coded refusals of a clarification request (their texts are in workflows:clarification)
const CLARIFICATION_ERROR_CODES = new Set([
  'clarify_not_supported',
  'clarification_message_required',
]);

export interface WorkflowApprovalResponseDialogPayload {
  execution_id: string;
  // The approval step the notification is for: a decision after that step
  // has ended gets 409 approval_no_longer_pending
  step_id?: string;
  entity_name?: string;
  // Structured request context populated by the backend approval step
  // (see ApprovalStepHandler in workflow_executor.py). All optional — only
  // access-grant triggers populate the underlying_* / permission / duration
  // / reason fields today, but the dialog renders whatever is present.
  requester_email?: string;
  entity_type?: string;
  entity_id?: string;
  underlying_entity_type?: string;
  underlying_entity_id?: string;
  underlying_entity_name?: string;
  permission_level?: string;
  requested_duration_days?: number;
  reason?: string;
  request_id?: string;
  workflow_name?: string;
  workflow_message?: string;
  // The approval step has an on_clarify branch: "Request clarification" is offered
  can_clarify?: boolean;
  on_behalf_of?: { type: string; value: string };
  full_payload?: Record<string, unknown>;
}

interface WorkflowApprovalResponseDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  payload: WorkflowApprovalResponseDialogPayload | null;
  notificationId?: string;
  onDecisionMade?: () => void;
}

const SKIP_KEYS = new Set([
  'can_clarify', 'entity_id', 'entity_type', 'underlying_entity_id', 'underlying_entity_type',
  'request_id', 'workspace_id', 'execution_id', 'workflow_id',
  // The name the requester gave a proxied entity: only for texts to the requester
  'requester_entity_name',
  // Shown as the raw JSON block under "Details", not as a row
  'full_payload',
]);

/**
 * A requested deprecation carries its replacement's name next to its id: the
 * approver sees the name, and the id only when there is no name. Pure.
 */
export function withReplacementName(fullPayload: Record<string, unknown>): Record<string, unknown> {
  const { replacement_name: name, ...rest } = fullPayload;
  if (typeof name === 'string' && name && rest.replacement_id) {
    const { replacement_id: _id, ...others } = rest;
    return { ...others, replacement_name: name };
  }
  return rest;
}

/**
 * Request fields that only identify what the summary already names: behind
 * "Details". An id goes there when its name came along (``project_id`` next to
 * ``project_name``), or it names the resource or the workflow; a bare ``name``
 * when it repeats the resource's. A replacement is decision-relevant, also by id.
 */
const LOW_VALUE_PAYLOAD_KEYS = new Set([
  'product_name', 'contract_name', 'requester',
  // The workflow step's own settings and bookkeeping
  'timeout_days', 'overdue_since',
]);
const RESOURCE_AND_WORKFLOW_IDS = new Set(['product_id', 'contract_id', 'step_id']);

export function isLowValuePayloadKey(
  key: string,
  fields: Record<string, unknown> = {},
  resourceName?: string,
): boolean {
  if (key === 'replacement_id') return false;
  if (LOW_VALUE_PAYLOAD_KEYS.has(key) || RESOURCE_AND_WORKFLOW_IDS.has(key)) return true;
  if (key === 'name') return !!resourceName && fields.name === resourceName;
  const id = /^(.*)_(id|ids)$/.exec(key);
  if (id) {
    const names = id[2] === 'ids' ? `${id[1]}_names` : `${id[1]}_name`;
    return !isEmptyApprovalValue(fields[names]);
  }
  return false;
}

/**
 * The request's fields: a workflow approval's notification payload (with its
 * ``step_id`` or ``workflow_id``) nests the trigger's payload (the output ports,
 * catalogs and principals of an access request) under ``full_payload``; its
 * fields are read too, the outer ones first. Any other payload as it is.
 */
export function requestFields(fullPayload: Record<string, unknown>): Record<string, unknown> {
  const nested = fullPayload.full_payload;
  const isWorkflowNotification = 'step_id' in fullPayload || 'workflow_id' in fullPayload;
  if (!isWorkflowNotification || !nested || typeof nested !== 'object' || Array.isArray(nested)) {
    return fullPayload;
  }
  return { ...(nested as Record<string, unknown>), ...fullPayload };
}

interface DetailRow {
  label: string;
  value: React.ReactNode;
  /** Shown in the summary; the other rows sit behind "Details". */
  summary?: boolean;
}

function buildDetailRows(
  payload: WorkflowApprovalResponseDialogPayload,
  onNavigate: () => void,
  t: (key: string, options?: Record<string, unknown>) => string,
  workflowText: (text: string) => string | undefined = (text) => text,
): DetailRow[] {
  const rows: DetailRow[] = [];

  if (payload.requester_email) {
    rows.push({ label: t('common:labels.requester'), value: payload.requester_email, summary: true });
  }

  if (payload.on_behalf_of) {
    // The principal that receives the access: what the approver grants it to
    rows.push({
      label: t('workflows:approvalResponse.rows.onBehalfOf'),
      value: `${payload.on_behalf_of.type} ${payload.on_behalf_of.value}`,
      summary: true,
    });
  }

  const resourceType = payload.underlying_entity_type ?? payload.entity_type;
  const resourceName =
    payload.underlying_entity_name ??
    (resourceType && resourceType.toLowerCase() !== 'access_grant'
      ? payload.entity_name
      : undefined);
  const resourceId = payload.underlying_entity_id ?? payload.entity_id;
  if (resourceType || resourceName || resourceId) {
    const typeLabel = approvalEntityTypeLabel(resourceType, t);
    const displayName = resourceName || resourceId || '—';
    const detailPath = getUnderlyingEntityDetailPath(
      payload as unknown as Record<string, unknown>,
    );
    const resourceText = `${typeLabel} · ${displayName}`;
    rows.push({
      label: t('workflows:approvalResponse.rows.resource'),
      summary: true,
      value: detailPath ? (
        <RouterLink
          to={detailPath}
          onClick={onNavigate}
          className="inline-flex items-center gap-1 text-primary hover:underline"
        >
          {resourceText}
          <ExternalLink className="h-3 w-3" />
        </RouterLink>
      ) : (
        resourceText
      ),
    });
  }

  if (payload.permission_level) {
    rows.push({ label: t('common:labels.permission'), value: payload.permission_level, summary: true });
  }

  if (typeof payload.requested_duration_days === 'number') {
    const d = payload.requested_duration_days;
    rows.push({ label: t('workflows:approvalResponse.rows.duration'), value: t('workflows:approvalResponse.days', { count: d }), summary: true });
  }

  if (payload.reason) {
    rows.push({ label: t('workflows:approvalResponse.rows.reason'), value: payload.reason, summary: true });
  }

  if (payload.workflow_message) {
    rows.push({ label: t('common:labels.message'), value: payload.workflow_message, summary: true });
  }

  if (payload.workflow_name) {
    // A shipped default workflow's name in the user's language
    rows.push({
      label: t('workflows:approvalResponse.rows.workflow'),
      value: workflowText(payload.workflow_name) ?? payload.workflow_name,
    });
  }

  // Concept approvals carry a definition (+ type / scheme) in full_payload.
  // Surface them explicitly with clean labels near the top rather than letting
  // the generic loop dump them as raw keys further down.
  const fields = payload.full_payload ? requestFields(payload.full_payload) : undefined;
  const conceptType = fields?.concept_type;
  if (typeof conceptType === 'string' && conceptType) {
    rows.push({ label: 'Type', value: conceptType, summary: true });
  }
  // Prefer the scheme's label captured at submit time over the raw key.
  const sourceContext = fields?.source_context;
  const sourceLabel = fields?.source_label;
  const schemeValue =
    typeof sourceLabel === 'string' && sourceLabel ? sourceLabel : sourceContext;
  if (typeof schemeValue === 'string' && schemeValue) {
    rows.push({ label: 'Scheme', value: schemeValue, summary: true });
  }
  const definition = fields?.definition;
  if (typeof definition === 'string' && definition) {
    rows.push({ label: 'Definition', value: definition, summary: true });
  }

  if (fields) {
    const alreadySurfaced = new Set([
      'requester_email', 'on_behalf_of', 'entity_type', 'entity_id', 'entity_name',
      'underlying_entity_type', 'underlying_entity_id', 'underlying_entity_name',
      'permission_level', 'requested_duration_days', 'reason',
      'message', 'workflow_message', 'workflow_name', 'workflow_id', 'execution_id', 'request_id',
      'workspace_id', 'step_results', 'required_fields_answers', 'data_product_name',
      'definition', 'concept_type', 'source_context', 'source_label',
      // The wizard answers are also splatted at the top level; the first
      // principal's value repeats consumer_principals; requests from before
      // #1687 sent the level as requested_permission_level too
      'wizard_data', 'consumer_principals_value', 'requested_permission_level',
    ]);
    for (const [key, val] of Object.entries(withReplacementName(fields))) {
      if (key.startsWith('_')) continue;
      if (SKIP_KEYS.has(key)) continue;
      if (alreadySurfaced.has(key)) continue;
      if (isEmptyApprovalValue(val)) continue;
      rows.push({
        label: approvalFieldLabel(key, t),
        value: approvalFieldValue(key, val, resourceType, t),
        // What the request asks for (a status, a sunset date, a replacement,
        // output ports, catalogs, principals) is what the approver decides on
        summary: !isLowValuePayloadKey(key, fields, resourceName ?? undefined),
      });
    }
  }

  return rows;
}

/** Permission levels of an access grant (backend ``PermissionLevel``). */
const ACCESS_PERMISSION_LEVELS = ['READ', 'WRITE', 'MANAGE'] as const;

/**
 * The levels an approver may grant: the requested one or a narrower one. An admin may
 * grant any level (the backend audits it as an override).
 */
export function grantableLevels(requested?: string, admin = false): string[] {
  const index = ACCESS_PERMISSION_LEVELS.indexOf(requested as never);
  return admin || index < 0
    ? [...ACCESS_PERMISSION_LEVELS]
    : ACCESS_PERMISSION_LEVELS.slice(0, index + 1);
}

/** The longest grant an admin may give past the request (backend ``MAX_GRANT_DAYS``). */
export const MAX_GRANT_DAYS = 365;

export default function WorkflowApprovalResponseDialog({
  isOpen,
  onOpenChange,
  payload,
  notificationId: _notificationId,
  onDecisionMade,
}: WorkflowApprovalResponseDialogProps) {
  const { t } = useTranslation(['workflows', 'common']);
  const { get, post } = useApi();
  const { toast } = useToast();
  const isAdmin = useIsOntosAdmin();
  const maxRequestedDays = payload?.requested_duration_days ?? MAX_GRANT_DAYS;
  const bumpKnowledgeGraphRefresh = useKnowledgeGraphStore((s) => s.bumpRefreshNonce);
  const [stepConfig, setStepConfig] = useState<DefaultResponseWorkflowStep | null>(null);
  const [loadingConfig, setLoadingConfig] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [reason, setReason] = useState('');
  const [grantedDays, setGrantedDays] = useState<number | ''>(payload?.requested_duration_days ?? '');
  const [grantedPermission, setGrantedPermission] = useState<string>(payload?.permission_level ?? '');
  const [detailsOpen, setDetailsOpen] = useState(false);

  useEffect(() => {
    if (isOpen) {
      setGrantedDays(payload?.requested_duration_days ?? '');
      setGrantedPermission(payload?.permission_level ?? '');
      setDetailsOpen(false);
    }
  }, [isOpen, payload]);

  useEffect(() => {
    if (!isOpen) {
      setStepConfig(null);
      setReason('');
      return;
    }
    let cancelled = false;
    setLoadingConfig(true);
    get<{ id: string; name: string; steps: Array<{ step_id: string; name: string | null; step_type: string; config: Record<string, unknown> }> }>(
      '/api/workflows/for-trigger/for_approval_response',
    )
      .then((res) => {
        if (cancelled) return;
        const w = res.data;
        if (w?.steps?.length) {
          const first = w.steps[0];
          setStepConfig({
            workflow_id: w.id,
            workflow_name: w.name,
            step_id: first.step_id,
            step_name: first.name ?? first.step_id,
            step_type: first.step_type,
            config: (first.config ?? {}) as DefaultResponseWorkflowStep['config'],
          });
        } else setStepConfig(null);
      })
      .catch(() => {
        if (!cancelled) setStepConfig(null);
      })
      .finally(() => {
        if (!cancelled) setLoadingConfig(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen, get]);

  const config = stepConfig?.config ?? {};
  const requiredFields = config.required_fields ?? [];
  const reasonField = requiredFields.find((f) => f.id === 'reason' || f.type === 'text');
  const isReasonRequired = reasonField?.required ?? false;

  const handleSubmit = async (approved: boolean, clarify = false) => {
    if (!payload?.execution_id) return;
    if (clarify && !reason.trim()) {
      toast({
        title: t('workflows:clarification.messageRequiredTitle'),
        description: t('workflows:clarification.messageRequiredDesc'),
        variant: 'destructive',
      });
      return;
    }
    if (isReasonRequired && !reason.trim()) {
      toast({
        title: t('workflows:approvalResponse.messages.reasonRequiredTitle'),
        description: t('workflows:approvalResponse.messages.reasonRequiredDesc'),
        variant: 'destructive',
      });
      return;
    }
    setSubmitting(true);
    try {
      // Only what the approver wrote: without a reason the backend records a
      // coded "Request denied" (approval_rejected) that each user sees in
      // their own language, not the approver's word for it.
      const body: Record<string, unknown> = {
        execution_id: payload.execution_id,
        approved: approved && !clarify,
      };
      // Request clarification: the step's on_clarify branch, with the message
      if (clarify) body.clarify = true;
      if (payload.step_id) body.step_id = payload.step_id;
      if (reason.trim()) body.message = reason.trim();
      if (grantedDays !== '') body.granted_duration_days = Number(grantedDays);
      if (grantedPermission) body.permission_level = grantedPermission;
      const response = await post('/api/workflows/handle-approval', body);
      if (response.error) {
        toast({
          title: t('common:toast.error'),
          description: response.errorCode
            ? t(
                CLARIFICATION_ERROR_CODES.has(response.errorCode ?? '')
                  ? `workflows:clarification.errors.${response.errorCode}`
                  : `workflows:approvalResponse.errors.${response.errorCode}`,
                { ...(response.errorParams ?? {}), defaultValue: response.error },
              )
            : response.error || t('workflows:approvalResponse.messages.processFailed'),
          variant: 'destructive',
        });
        return;
      }
      // require_all: the decision is recorded and other approvers still decide.
      // Only then is there a count: a step that moves on to another approval
      // step is 'paused' too, but this decision was the step's.
      const decision = response.data as {
        status?: string; pending_approvers?: number;
        warning?: { code?: string; params?: Record<string, string | number> };
      } | null;
      if (decision?.warning?.code === 'access_terms_narrowed_by_earlier_step') {
        // The decision is recorded; an earlier approval step had granted less
        toast({
          title: t('workflows:approvalResponse.accessDecision.narrowedTitle'),
          description: t('workflows:approvalResponse.accessDecision.narrowed', {
            ...decision.warning.params,
          }),
        });
        onOpenChange(false);
        onDecisionMade?.();
        return;
      }
      if (decision?.warning?.code === 'access_decision_failed') {
        // The workflow has the decision; the access request gets it on a later pass
        toast({
          title: t('workflows:approvalResponse.accessDecision.failedTitle'),
          description: t('workflows:approvalResponse.accessDecision.failed'),
          variant: 'destructive',
        });
        onOpenChange(false);
        onDecisionMade?.();
        return;
      }
      const pendingApprovers = decision?.pending_approvers;
      if (typeof pendingApprovers === 'number' && pendingApprovers > 0) {
        toast({
          title: t('workflows:approvalResponse.messages.decisionRecorded'),
          description: t('workflows:approvalResponse.messages.waitingForApprovers', {
            count: pendingApprovers,
          }),
        });
        onOpenChange(false);
        onDecisionMade?.();
        return;
      }
      const requestName = payload.entity_name || t('workflows:approvalResponse.requestFallback');
      if (clarify) {
        toast({
          title: t('workflows:clarification.requestedTitle'),
          description: t('workflows:clarification.requestedDesc', { name: requestName }),
        });
      } else {
        toast({
          title: approved
            ? t('workflows:approvalResponse.approved')
            : t('workflows:approvalResponse.rejected'),
          description: approved
            ? t('workflows:approvalResponse.messages.entityApproved', { name: requestName })
            : t('workflows:approvalResponse.messages.entityRejected', { name: requestName }),
          variant: approved ? 'default' : 'destructive',
        });
      }
      // A concept approval changes the concept's lifecycle state (draft/
      // approved). Nudge any open concept view to refetch. Scoped to concepts
      // so other entity types don't trigger a needless knowledge-graph refresh.
      if (payload.entity_type?.toLowerCase() === 'ontology_concept') {
        bumpKnowledgeGraphRefresh('concept-approval-decision');
      }
      onOpenChange(false);
      onDecisionMade?.();
    } catch (e) {
      console.error('Workflow approval failed:', e);
      toast({
        title: t('common:toast.error'),
        description: t('workflows:approvalResponse.messages.processFailedRetry'),
        variant: 'destructive',
      });
    } finally {
      setSubmitting(false);
    }
  };

  // Shipped default texts in the user's language (as configured once edited)
  const defaultText = useDefaultWorkflowText();
  const title =
    defaultText(config.title ?? stepConfig?.step_name) ?? t('workflows:approvalResponse.titleFallback');
  const description =
    defaultText(config.description) ?? t('workflows:approvalResponse.descriptionFallback');

  const detailRows = payload ? buildDetailRows(payload, () => onOpenChange(false), t, defaultText) : [];
  const summaryRows = detailRows.filter((row) => row.summary);
  const extraRows = detailRows.filter((row) => !row.summary);
  const rawPayload = payload?.full_payload ? JSON.stringify(payload.full_payload, null, 2) : null;

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md flex flex-col max-h-[85vh] overflow-hidden">
        <DialogHeader className="shrink-0">
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {loadingConfig ? (
          <div className="flex-1 py-8">
            <DialogSkeleton rows={4} />
          </div>
        ) : (
          <>
            {/* Cap height + scroll the body so a long concept payload
                (definition + many rows) doesn't overflow the viewport. Header
                and action buttons stay pinned outside this container. */}
            <div className="flex-1 overflow-y-auto space-y-4 px-1 -mx-1">
            {summaryRows.length > 0 && (
              <div className="rounded-md border bg-muted/30 p-3 space-y-1.5">
                <div className="text-xs font-medium text-muted-foreground uppercase tracking-wide">
                  {t('workflows:approvalResponse.requestDetails')}
                </div>
                <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-sm">
                  {summaryRows.map((row, index) => (
                    <div key={`${row.label}-${index}`} className="contents">
                      <dt className="text-muted-foreground">{row.label}</dt>
                      <dd className="break-words min-w-0">{row.value}</dd>
                    </div>
                  ))}
                </dl>
              </div>
            )}
            {(extraRows.length > 0 || rawPayload) && (
              // With no summary rows there is nothing above to collapse into: show the details.
              <Collapsible open={detailsOpen || summaryRows.length === 0} onOpenChange={setDetailsOpen}>
                <CollapsibleTrigger className="flex items-center gap-1 text-xs font-medium text-muted-foreground uppercase tracking-wide hover:text-foreground">
                  <ChevronDown className={`h-3.5 w-3.5 transition-transform ${detailsOpen || summaryRows.length === 0 ? 'rotate-180' : ''}`} />
                  {t('workflows:approvalResponse.details')}
                </CollapsibleTrigger>
                <CollapsibleContent className="mt-2 space-y-3">
                  {extraRows.length > 0 && (
                    <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-sm">
                      {extraRows.map((row, index) => (
                        <div key={`${row.label}-${index}`} className="contents">
                          <dt className="text-muted-foreground">{row.label}</dt>
                          <dd className="break-words min-w-0">{row.value}</dd>
                        </div>
                      ))}
                    </dl>
                  )}
                  {rawPayload && (
                    <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 text-xs">
                      {rawPayload}
                    </pre>
                  )}
                </CollapsibleContent>
              </Collapsible>
            )}
            {(payload?.requested_duration_days != null || payload?.permission_level) && (
              <div className="rounded-md border p-3 space-y-3">
                <div className="text-xs font-medium text-muted-foreground uppercase tracking-wide">
                  {t('workflows:approvalResponse.adjustTerms')}
                </div>
                {isAdmin && (
                  <p className="text-xs text-muted-foreground">
                    {t('workflows:approvalResponse.accessDecision.adminHint')}
                  </p>
                )}
                {payload.requested_duration_days != null && (
                  <div className="space-y-1">
                    <Label htmlFor="granted-days" className="text-sm">{t('workflows:approvalResponse.durationDays')}</Label>
                    <Input
                      id="granted-days"
                      type="number"
                      min={1}
                      max={isAdmin ? MAX_GRANT_DAYS : maxRequestedDays}
                      value={grantedDays}
                      onChange={(e) => setGrantedDays(e.target.value === '' ? '' : Number(e.target.value))}
                      disabled={submitting}
                      className="w-32"
                    />
                  </div>
                )}
                {payload.permission_level && (
                  <div className="space-y-1">
                    <Label className="text-sm">{t('workflows:approvalResponse.permissionLevel')}</Label>
                    <Select value={grantedPermission} onValueChange={setGrantedPermission} disabled={submitting}>
                      <SelectTrigger className="w-48">
                        <SelectValue placeholder={t('common:placeholders.selectPermission')} />
                      </SelectTrigger>
                      <SelectContent>
                        {/* The access request's levels (READ / WRITE / MANAGE): the
                            requested one must be an option to show selected (#1615) */}
                        {grantableLevels(payload.permission_level, isAdmin).map((level) => (
                          <SelectItem key={level} value={level}>
                            {t(`access-grants:permissionOptions.${level}`)}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                )}
              </div>
            )}
            <div className="space-y-2">
              <Label htmlFor="approval-reason">
                {defaultText(reasonField?.label) ?? t('workflows:approvalResponse.reasonLabel')}
                {isReasonRequired && ' *'}
              </Label>
              <Textarea
                id="approval-reason"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder={t('workflows:approvalResponse.reasonPlaceholder')}
                rows={3}
                className="resize-none"
                disabled={submitting}
              />
            </div>
            </div>
            <DialogFooter className="gap-2 sm:gap-0 shrink-0">
              {payload?.can_clarify && (
                <Button
                  variant="outline"
                  disabled={submitting}
                  onClick={() => handleSubmit(false, true)}
                >
                  {t('workflows:clarification.button')}
                </Button>
              )}
              <Button
                variant="destructive"
                disabled={submitting}
                onClick={() => handleSubmit(false)}
              >
                {submitting ? (
                  <ActionSpinner />
                ) : (
                  <XCircle className="h-4 w-4" />
                )}
                {t('common:actions.reject')}
              </Button>
              <Button
                variant="default"
                className="bg-green-600 hover:bg-green-700"
                disabled={submitting}
                onClick={() => handleSubmit(true)}
              >
                {submitting ? (
                  <ActionSpinner />
                ) : (
                  <Check className="h-4 w-4" />
                )}
                {t('common:actions.approve')}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
