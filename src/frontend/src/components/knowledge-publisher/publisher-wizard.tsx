import { DeliveryArtifacts } from './delivery-artifacts';
import { DriftResolution } from './drift-resolution';
import { TemplateSelector } from './template-selector';
import { readScopes, writeScopes, type SavedScope } from './saved-scopes';
import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useApi, type ApiResponse } from '@/hooks/use-api';
import type { UserInfo } from '@/types/user';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  fields,
  sourceKey,
  type Capabilities,
  type BatchQueueResponse,
  type FieldRule,
  type Operation,
  type DeliveryMode,
  type PublicationLink,
  type Plan,
  type Proposal,
  type Publication,
  type PublicationConfig,
  type SourceRef,
  type SourceSnapshot,
} from './types';

const base = '/api/knowledge-publications';
type Item = {
  config: PublicationConfig;
  plan?: Plan;
  record?: Publication;
  error?: string;
  dirty?: boolean;
  forceRevision?: boolean;
};
const updateReviewKey = (item: Item) =>
  item.record &&
  Number.isInteger(item.record.revision) &&
  (item.record.revision ?? 0) > 0 &&
  item.plan?.remote_update &&
  !item.dirty &&
  item.record.plan.plan_hash === item.plan.plan_hash
    ? JSON.stringify([
        item.record.id,
        item.record.revision ?? null,
        item.plan.plan_hash,
        item.plan.config_hash,
        item.config,
      ])
    : undefined;
const json = (value: unknown) => JSON.stringify(value, null, 2);
function Json({ value }: { value: unknown }) {
  return (
    <pre className="whitespace-pre-wrap break-all rounded bg-muted p-2 text-xs">{json(value)}</pre>
  );
}
function valueOf<T>(response: ApiResponse<T>): T {
  if (response.error) throw Object.assign(new Error(response.error), { code: response.errorCode });
  return response.data;
}

export function PublisherWizard({
  initialSource,
  onClose,
  canWrite = true,
}: {
  initialSource?: SourceRef;
  onClose: () => void;
  canWrite?: boolean;
}) {
  const { t } = useTranslation('publisher');
  const { get, post, put } = useApi();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [configInvalid, setConfigInvalid] = useState(false);
  const [step, setStep] = useState(0);
  const [query, setQuery] = useState('');
  const [savedScopes, setSavedScopes] = useState<SavedScope[]>([]);
  const [scopeName, setScopeName] = useState('');
  const [savedScopeIndex, setSavedScopeIndex] = useState('');
  const [localScopeAck, setLocalScopeAck] = useState(false);
  const [scopeError, setScopeError] = useState(false);
  const [results, setResults] = useState<SourceSnapshot[]>([]);
  const [selected, setSelected] = useState<SourceRef[]>(initialSource ? [initialSource] : []);
  const [excluded, setExcluded] = useState<SourceRef[]>([]);
  const [groups, setGroups] = useState<Record<string, string>>({});
  const [account, setAccount] = useState('');
  const [domain, setDomain] = useState('');
  const [preset, setPreset] = useState<PublicationConfig['preset']>('custom');
  const [templateId, setTemplateId] = useState<string>();
  const [grouping, setGrouping] = useState<PublicationConfig['grouping']>('individual');
  const [items, setItems] = useState<Item[]>([]);
  const [active, setActive] = useState(0);
  const [proposal, setProposal] = useState<Proposal>();
  const [reviewedLlm, setReviewedLlm] = useState(true);
  const [scopeAck, setScopeAck] = useState(false);
  const [audienceAck, setAudienceAck] = useState(false);
  const [updateAcknowledgements, setUpdateAcknowledgements] = useState<Record<string, boolean>>({});
  const [destructiveAck, setDestructiveAck] = useState(false);
  const [capabilities, setCapabilities] = useState<Capabilities>();
  const [capabilitiesLoaded, setCapabilitiesLoaded] = useState(false);
  const [requester, setRequester] = useState<Pick<UserInfo, 'user' | 'email' | 'username'>>();
  const [requesterUnavailable, setRequesterUnavailable] = useState(false);
  const hasPreview = !!items[active]?.plan;
  const plannedAuthorization = items[active]?.plan?.authorization;
  // After preview, never replace missing or stale review evidence with live capabilities.
  const authorization = hasPreview ? plannedAuthorization : capabilities?.authorization;
  const serviceMode = authorization?.mode === 'publisher_service';
  const serviceEnabled = serviceMode && authorization?.enabled === true;
  const serviceRemoteRead =
    serviceEnabled &&
    capabilities?.authorization?.mode === 'publisher_service' &&
    capabilities.authorization.enabled === true &&
    capabilities?.service_remote_read?.available === true;

  const [history, setHistory] = useState<Publication[]>([]);
  const [batchRunId, setBatchRunId] = useState<string>();
  const [filter, setFilter] = useState('');
  const [diff, setDiff] = useState<{
    publicationId: string;
    sources: SourceRef[];
    rows: { field: string; status: string; [key: string]: unknown }[];
  }>();
  const searchSequence = useRef(0);
  const lock = useRef(false);
  const destinationEdited = useRef({ account: false, domain: false });

  const run = async (action: () => Promise<void>) => {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : t('failed'));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  };
  useEffect(() => {
    let mounted = true;
    try {
      setSavedScopes(readScopes());
    } catch {
      setScopeError(true);
    }
    void get<Capabilities>(`${base}/capabilities`).then((r) => {
      if (mounted) {
        setCapabilitiesLoaded(true);
        if (r.error) setError(r.error);
        else {
          setCapabilities(r.data);
          const destination = r.data.destination;
          if (destination) {
            if (!destinationEdited.current.account && destination.account_id)
              setAccount((current) => current || destination.account_id || '');
            const domains = [...new Set(destination.domains)];
            if (!destinationEdited.current.domain && domains.length === 1)
              setDomain((current) => current || domains[0]);
          }
        }
      }
    });
    return () => {
      mounted = false;
      searchSequence.current++;
    };
  }, [get]);
  useEffect(() => {
    if (!serviceMode) return;
    let mounted = true;
    setRequester(undefined);
    setRequesterUnavailable(false);
    void get<UserInfo>('/api/user/details').then((response) => {
      if (!mounted) return;
      const details = response.data;
      if (response.error || !details || (!details.email && !details.username)) {
        setRequesterUnavailable(true);
        return;
      }
      const text = (value: unknown) => (typeof value === 'string' && value.trim() ? value : null);
      setRequester({
        user: text(details.user),
        email: text(details.email),
        username: text(details.username),
      });
    });
    return () => {
      mounted = false;
    };
  }, [get, serviceMode]);
  useEffect(() => {
    setLocalScopeAck(false);
  }, [selected]);
  const search = async () => {
    const sequence = ++searchSequence.current;
    const sources = valueOf(
      await get<SourceSnapshot[]>(`${base}/sources?query=${encodeURIComponent(query)}`)
    );
    if (sequence === searchSequence.current) setResults(sources);
  };
  const update = (config: PublicationConfig) => {
    setItems((old) =>
      old.map((item, i) =>
        i === active
          ? { config, record: item.record, dirty: !!item.record, forceRevision: item.forceRevision }
          : item
      )
    );
    setProposal(undefined);
    setScopeAck(false);
    setAudienceAck(false);
    setUpdateAcknowledgements({});
    setDestructiveAck(false);
    setConfigInvalid(false);
    setError('');
  };
  const prepare = () => {
    const buckets = new Map<string, SourceRef[]>();
    selected.forEach((ref) => {
      const key =
        grouping === 'combined' ? 'combined' : groups[sourceKey(ref)]?.trim() || sourceKey(ref);
      buckets.set(key, [...(buckets.get(key) || []), ref]);
    });
    const editingRecord = items.length === 1 ? items[0].record : undefined;
    if (editingRecord && buckets.size !== 1) {
      setError(t('existingScope'));
      return;
    }
    if (items.length > 1 && items.some((item) => item.record)) {
      setError(t('existingScope'));
      return;
    }
    setItems(
      [...buckets.values()].map((sources): Item => ({
        record: editingRecord,
        dirty: !!editingRecord,
        forceRevision: !!editingRecord,
        config: {
          preset,
          ...(templateId ? { template_id: templateId } : {}),
          destination: { account_id: account.trim(), domain: domain.trim() },
          sources,
          grouping: sources.length > 1 ? 'combined' : 'individual',
          fields: editingRecord
            ? items[0].config.fields
            : preset === 'custom' && !templateId
              ? {
                  display_name: {
                    mode: 'resolve',
                    source: `${sourceKey(sources[0])}.name`,
                    fallback: [],
                  },
                }
              : {},
          ...(editingRecord && items[0].config.body_sections !== undefined
            ? { body_sections: items[0].config.body_sections }
            : {}),
          links: editingRecord ? items[0].config.links : [],
          operation: editingRecord ? items[0].config.operation : 'create_or_update',
          delivery_modes: editingRecord ? items[0].config.delivery_modes : ['direct'],
          relation_rules: editingRecord ? items[0].config.relation_rules : [],
          ...(editingRecord && items[0].config.adoption_target
            ? { adoption_target: items[0].config.adoption_target }
            : {}),
        },
      }))
    );
    setActive(0);
    setProposal(undefined);
    setReviewedLlm(true);
    setScopeAck(false);
    setAudienceAck(false);
    setUpdateAcknowledgements({});
    setDestructiveAck(false);
    setStep(1);
  };
  const preview = async () => {
    const next: Item[] = [];
    for (const item of items) {
      try {
        const previewUrl = item.record
          ? `${base}/preview?publication_id=${encodeURIComponent(item.record.id)}`
          : `${base}/preview`;
        const plan = valueOf(await post<Plan>(previewUrl, item.config));
        if (!plan.plan_hash || !Array.isArray(plan.issues)) throw new Error(t('invalidResponse'));
        next.push({
          ...item,
          plan,
          error: undefined,
          dirty:
            !!item.record &&
            (!!item.forceRevision ||
              plan.plan_hash !== item.record.plan.plan_hash ||
              plan.config_hash !== item.record.plan.config_hash),
        });
      } catch (e) {
        next.push({ ...item, plan: undefined, error: (e as Error).message });
      }
    }
    setItems(next);
    setScopeAck(false);
    setAudienceAck(false);
    setUpdateAcknowledgements({});
    setDestructiveAck(false);
    setStep(2);
  };
  const save = async () => {
    const next = [...items];
    for (let i = 0; i < next.length; i++) {
      const item = next[i];
      if (
        !item.plan ||
        item.plan.issues.some((issue) => issue.blocking) ||
        (item.record && !item.dirty)
      )
        continue;
      try {
        const record = valueOf(
          item.record
            ? await put<Publication>(
                `${base}/publications/${encodeURIComponent(item.record.id)}`,
                item.config
              )
            : await post<Publication>(`${base}/publications`, item.config)
        );
        if (item.record && record.id !== item.record.id) throw new Error(t('invalidResponse'));
        if (!record.id || !record.plan?.plan_hash) throw new Error(t('invalidResponse'));
        // Never confirm a newly composed revision which differs from the reviewed preview.
        if (record.plan.plan_hash !== item.plan.plan_hash) {
          next[i] = { ...item, record, dirty: false, forceRevision: false, error: t('stale') };
        } else next[i] = { ...item, record, dirty: false, forceRevision: false, error: undefined };
      } catch (e) {
        next[i] = { ...item, error: (e as Error).message };
      }
    }
    setItems(next);
  };
  const transition = async (action: 'confirm' | 'queue') => {
    const next = [...items];
    if (action === 'queue') {
      const candidates = next
        .map((item, index) => ({ item, index }))
        .filter(
          ({ item }) =>
            !item.dirty &&
            item.config.operation !== 'adopt' &&
            item.record &&
            item.plan &&
            item.record.plan.plan_hash === item.plan.plan_hash &&
            !item.plan.issues.some((issue) => issue.blocking) &&
            available(item.config) &&
            queueable(item.record)
        );
      if (candidates.length > 100) throw new Error(t('batchLimit'));
      if (candidates.length > 1) {
        setBatchRunId(undefined);
        try {
          const result = valueOf(
            await post<BatchQueueResponse>(`${base}/batch/queue`, {
              items: candidates.map(({ item }) => ({
                publication_id: item.record!.id,
                plan_hash: item.plan!.plan_hash,
              })),
            })
          );
          if (!Array.isArray(result.items)) throw new Error(t('invalidResponse'));
          for (const { item, index } of candidates) {
            const outcomes = result.items.filter(
              (outcome) => outcome.publication_id === item.record!.id
            );
            const outcome = outcomes.length === 1 ? outcomes[0] : undefined;
            if (!outcome) {
              next[index] = { ...item, error: t('invalidResponse') };
              continue;
            }
            if (outcome.error) {
              next[index] = { ...item, error: outcome.error };
              continue;
            }
            if (
              !outcome.record ||
              outcome.record.id !== item.record!.id ||
              outcome.record.plan?.plan_hash !== item.plan!.plan_hash
            ) {
              next[index] = { ...item, error: t('invalidResponse') };
              continue;
            }
            // The batch response can snapshot records before assigning their run IDs.
            // Retain its explicit shared job ID so already dispatched items use verified retry.
            const record =
              outcome.record.status === 'queued' && !outcome.record.run_id && result.run_id
                ? { ...outcome.record, run_id: result.run_id }
                : outcome.record;
            next[index] = { ...item, record, error: undefined };
          }
          setBatchRunId(result.run_id || undefined);
        } catch (e) {
          for (const { item, index } of candidates)
            next[index] = { ...item, error: (e as Error).message };
        }
        // Never fall back to one queue request/job per item, including after transport failure.
        await applyAdoptions(next);
        setItems(next);
        setStep(3);
        return;
      }
    }
    for (let i = 0; i < next.length; i++) {
      const item = next[i];
      const record = item.record;
      if (
        !record ||
        item.dirty ||
        !item.plan ||
        record.plan.plan_hash !== item.plan.plan_hash ||
        item.plan.issues.some((issue) => issue.blocking)
      )
        continue;
      if (
        action === 'queue' &&
        (item.config.operation === 'adopt' || !available(item.config) || !queueable(record))
      )
        continue;
      if (
        action === 'confirm' &&
        (!updateReviewed(item) ||
          !['draft', 'confirmed', 'awaiting_approval', 'failed', 'partial'].includes(record.status))
      )
        continue;
      try {
        const body =
          action === 'confirm'
            ? {
                plan_hash: item.plan.plan_hash,
                acknowledge_audience: true,
                reviewed_llm: reviewedLlm,
                ...(item.plan.remote_update ? { acknowledge_nonatomic_update: true } : {}),
              }
            : { plan_hash: item.plan.plan_hash };
        const updated = valueOf(
          await post<Publication>(
            `${base}/publications/${encodeURIComponent(record.id)}/${action}`,
            body
          )
        );
        if (!updated.id || !updated.plan?.plan_hash) throw new Error(t('invalidResponse'));
        next[i] = { ...item, record: updated, error: undefined };
      } catch (e) {
        next[i] = {
          ...item,
          error: (e as Error).message,
          record: {
            ...record,
            error_code: (e as Error & { code?: string }).code || record.error_code,
          },
        };
      }
    }
    if (action === 'queue') await applyAdoptions(next);
    setItems(next);
    if (action === 'queue') setStep(3);
  };
  const applyAdoptions = async (next: Item[]) => {
    for (let index = 0; index < next.length; index++) {
      const item = next[index];
      const record = item.record;
      if (
        item.dirty ||
        item.config.operation !== 'adopt' ||
        !record ||
        !item.plan ||
        !queueable(record) ||
        !supported('operations', 'adopt') ||
        item.plan.plan_hash !== record.plan.plan_hash ||
        item.plan.issues.some((issue) => issue.blocking)
      )
        continue;
      try {
        const updated = valueOf(
          await post<Publication>(
            `${base}/publications/${encodeURIComponent(record.id)}/apply-adoption`,
            { plan_hash: item.plan.plan_hash }
          )
        );
        if (updated.id !== record.id || updated.plan?.plan_hash !== item.plan.plan_hash)
          throw new Error(t('invalidResponse'));
        next[index] = { ...item, record: updated, error: undefined };
      } catch (error) {
        next[index] = { ...item, error: (error as Error).message };
      }
    }
  };
  const refresh = async () => {
    const records = valueOf(await get<Publication[]>(`${base}/publications`));
    setHistory(records);
    const byId = new Map(records.map((record) => [record.id, record]));
    const changed = items.some(
      (item) =>
        item.record &&
        byId.has(item.record.id) &&
        byId.get(item.record.id)?.plan?.plan_hash !== item.plan?.plan_hash
    );
    if (changed) {
      setScopeAck(false);
      setAudienceAck(false);
      setUpdateAcknowledgements({});
      setDestructiveAck(false);
    }
    setItems((old) =>
      old.map((item) => {
        const record = item.record && byId.get(item.record.id);
        return record
          ? item.dirty
            ? { ...item, record }
            : { config: record.config, plan: record.plan, record, error: undefined }
          : item;
      })
    );
  };
  const retryJob = async (record: Publication) => {
    try {
      const updated = valueOf(
        await post<Publication>(`${base}/publications/${encodeURIComponent(record.id)}/retry`, {
          plan_hash: record.plan.plan_hash,
        })
      );
      const needsConfirmation =
        updated.status === 'failed' &&
        updated.error_code === 'actor_reconfirmation_required' &&
        !updated.run_id;
      if (
        updated.id !== record.id ||
        updated.plan?.plan_hash !== record.plan.plan_hash ||
        (!needsConfirmation && (!updated.run_id || updated.run_id === record.run_id))
      )
        throw new Error(t('invalidResponse'));
      setItems((old) =>
        old.map((item) =>
          item.record?.id === updated.id ? { ...item, record: updated, error: undefined } : item
        )
      );
      setHistory((old) => old.map((item) => (item.id === updated.id ? updated : item)));
      await refresh();
      if (needsConfirmation) resume(updated);
    } catch (error) {
      throw new Error(
        t('retryJobFailed', {
          reason: error instanceof Error ? error.message : t('failed'),
        })
      );
    }
  };
  const retryControl = (record: Publication, disabled = false) =>
    record.status === 'queued' && record.run_id ? (
      <div className="space-y-2">
        <p className="text-sm text-muted-foreground">{t('retryJobHelp')}</p>
        <Button
          variant="outline"
          disabled={busy || !canWrite || disabled}
          onClick={() => void run(() => retryJob(record))}
        >
          {t('retryJob')}
        </Button>
      </div>
    ) : null;
  // A durable intent without a run can resume through /queue. Existing runs use verified retry.
  // The server rechecks all source, policy and approval evidence; the client never approves it.
  const queueable = (record: Publication) =>
    capabilities?.authorization?.mode === 'publisher_service' &&
    capabilities.authorization.enabled === true &&
    record.plan.authorization?.mode === 'publisher_service' &&
    record.plan.authorization.enabled === true &&
    (['confirmed', 'awaiting_approval', 'failed', 'partial'].includes(record.status) ||
      (record.status === 'queued' && !record.run_id)) &&
    !/rejected|stale|policy_changed|confirmation_required/i.test(String(record.error_code || ''));
  const resume = (record: Publication) => {
    destinationEdited.current = { account: true, domain: true };
    setSelected(record.config.sources);
    setAccount(record.config.destination.account_id);
    setDomain(record.config.destination.domain);
    setPreset(record.config.preset);
    setTemplateId(record.config.template_id || undefined);
    setGrouping(record.config.sources.length > 1 ? 'combined' : 'individual');
    setItems([{ config: record.config, plan: record.plan, record }]);
    setActive(0);
    setStep(2);
    setScopeAck(false);
    setAudienceAck(false);
    setUpdateAcknowledgements({});
    setDestructiveAck(false);
    setReviewedLlm(true);
  };
  const updateIdentities = JSON.stringify(items.map(updateReviewKey));
  useEffect(() => {
    setUpdateAcknowledgements({});
  }, [updateIdentities]);
  const updatePolicyEnabled = capabilities?.update_policy?.enabled === true;
  const updateReviewed = (item: Item) => {
    if (!item.plan?.remote_update) return true;
    const key = updateReviewKey(item);
    return updatePolicyEnabled && !!key && updateAcknowledgements[key] === true;
  };
  const current = items[active];
  const field = (name: string, rule: FieldRule) =>
    current && update({ ...current.config, fields: { ...current.config.fields, [name]: rule } });
  const supported = (kind: 'operations' | 'delivery_modes', name: string) => {
    const options = capabilities?.[kind] as
      Record<string, { available: boolean; reason: string | null }> | undefined;
    return options?.[name]?.available === true;
  };
  const available = (config: PublicationConfig) =>
    config.operation === 'adopt'
      ? supported('operations', 'adopt')
      : supported('operations', config.operation || 'create_or_update') &&
        (config.delivery_modes || ['direct']).length > 0 &&
        (config.delivery_modes || ['direct']).every((mode) => supported('delivery_modes', mode));
  const destructive = items.some((item) =>
    ['delete', 'unlink'].includes(item.config.operation || '')
  );
  const reviewed =
    scopeAck && audienceAck && reviewedLlm && !proposal && (!destructive || destructiveAck);
  const eligible = items.filter((i) => i.plan && !i.plan.issues.some((issue) => issue.blocking));
  const editable = !busy && canWrite;

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogContent
        className="max-w-5xl max-h-[90vh] overflow-y-auto"
        onEscapeKeyDown={(event) => {
          if (busy) event.preventDefault();
        }}
      >
        <DialogHeader>
          <DialogTitle>{t('title')}</DialogTitle>
          <DialogDescription>{t('description')}</DialogDescription>
        </DialogHeader>
        <nav aria-label={t('steps')} className="flex flex-wrap gap-2">
          {['select', 'configure', 'review', 'results'].map((name, i) => (
            <Button
              key={name}
              variant={step === i ? 'default' : 'outline'}
              disabled={
                busy ||
                (i > 0 && i < 3 && !items.length) ||
                (i === 2 && !items.some((item) => item.plan))
              }
              aria-current={step === i ? 'step' : undefined}
              onClick={() => {
                setStep(i);
                if (i === 3) void run(refresh);
              }}
            >
              {t(name)}
            </Button>
          ))}
        </nav>
        {busy && <p role="status">{t('loading')}</p>}
        {error && (
          <p role="alert" className="text-destructive">
            {t('failed')}: {error}
          </p>
        )}
        {!canWrite && <p role="status">{t('readOnly')}</p>}
        <section
          aria-label={t(serviceMode ? 'service.title' : 'service.authorizationTitle')}
          className="rounded-md border-2 border-primary/40 bg-muted/50 p-4 space-y-3 text-sm"
        >
          <h2 className="text-base font-semibold">
            {t(serviceMode ? 'service.title' : 'service.authorizationTitle')}
          </h2>
          {!hasPreview && !capabilitiesLoaded ? (
            <p role="status">{t('service.loading')}</p>
          ) : hasPreview && !authorization ? (
            <p>{t('service.previewMissing')}</p>
          ) : (
            !serviceEnabled && <p role="status">{t('service.disabled')}</p>
          )}
          {!serviceEnabled && (!hasPreview || authorization) && (
            <a className="underline" href="/settings/jobs">
              {t('service.configure')}
            </a>
          )}
          <p className="font-medium">
            {t(hasPreview ? 'service.planned' : 'service.beforePreview')}
          </p>
          {plannedAuthorization?.policy_hash && (
            <p className="break-all">
              {t('service.policyHash')}: <code>{plannedAuthorization.policy_hash}</code>
            </p>
          )}
          {serviceMode && (
            <>
              <div className="grid gap-4 md:grid-cols-2">
                <div>
                  <h3 className="font-semibold">{t('service.writer')}</h3>
                  <dl className="break-all space-y-1">
                    {(['principal_id', 'client_id', 'workspace_id', 'account_id'] as const).map(
                      (key) => {
                        const value = authorization?.writer?.[key];
                        const visible =
                          typeof value === 'string' && value.trim()
                            ? value
                            : typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
                              ? String(value)
                              : t('service.notProvided');
                        return (
                          <div key={key}>
                            <dt>{t(`service.${key}`)}</dt>
                            <dd className="font-mono">{visible}</dd>
                          </div>
                        );
                      }
                    )}
                  </dl>
                </div>
                <div>
                  <h3 className="font-semibold">{t('service.requester')}</h3>
                  <dl className="break-all space-y-1">
                    {(['user', 'email', 'username'] as const).map((key) => (
                      <div key={key}>
                        <dt>{t(`service.requester_${key}`)}</dt>
                        <dd>{requester?.[key] || t('service.notProvided')}</dd>
                      </div>
                    ))}
                  </dl>
                  {requesterUnavailable && <p role="status">{t('service.requesterUnavailable')}</p>}
                </div>
              </div>
              <p>{t('service.permissions')}</p>
              <p>{t('service.managed')}</p>
              <p className="font-semibold">{t('service.revocation')}</p>
              <p>{t('service.review')}</p>
            </>
          )}
        </section>
        <details>
          <summary>{t('capabilities')}</summary>
          {capabilities ? <Json value={capabilities} /> : <p>{t('unknown')}</p>}
          <p>{t('operationsUnavailable')}</p>
          <a href="/settings/jobs">{t('jobs')}</a>
        </details>
        {step === 0 && (
          <fieldset disabled={busy} className="space-y-3">
            <fieldset className="border p-3 space-y-2">
              <legend>{t('savedScopes')}</legend>
              <p>{t('localScopeHelp')}</p>
              {scopeError && <p role="alert">{t('scopeStorageError')}</p>}
              <label className="block">
                {t('scopeName')}
                <Input
                  value={scopeName}
                  onChange={(e) => {
                    setScopeName(e.target.value);
                    setLocalScopeAck(false);
                  }}
                />
              </label>
              <label className="flex gap-2">
                <input
                  type="checkbox"
                  checked={localScopeAck}
                  onChange={(e) => setLocalScopeAck(e.target.checked)}
                />
                {t('localScopeAck')}
              </label>
              <Button
                variant="outline"
                disabled={
                  !selected.length || !scopeName.trim() || !localScopeAck || selected.length > 1000
                }
                onClick={() => {
                  try {
                    const next = [
                      ...savedScopes.filter((scope) => scope.name !== scopeName.trim()),
                      { name: scopeName.trim(), refs: selected },
                    ].slice(-20);
                    writeScopes(next);
                    setSavedScopes(next);
                    setScopeError(false);
                    setLocalScopeAck(false);
                  } catch {
                    setScopeError(true);
                  }
                }}
              >
                {t('saveScope')}
              </Button>
              <label className="block">
                {t('savedScopes')}{' '}
                <select
                  value={savedScopeIndex}
                  onChange={(e) => {
                    setSavedScopeIndex(e.target.value);
                    setLocalScopeAck(false);
                  }}
                >
                  <option value="">{t('chooseScope')}</option>
                  {savedScopes.map((scope, index) => (
                    <option key={scope.name} value={index}>
                      {scope.name} ({scope.refs.length})
                    </option>
                  ))}
                </select>
              </label>
              {savedScopeIndex !== '' && savedScopes[Number(savedScopeIndex)] && (
                <>
                  <Json value={savedScopes[Number(savedScopeIndex)].refs} />
                  <Button
                    variant="outline"
                    disabled={!localScopeAck}
                    onClick={() => {
                      setSelected(savedScopes[Number(savedScopeIndex)].refs);
                      setExcluded([]);
                      setGroups({});
                      setItems([]);
                      setProposal(undefined);
                      setReviewedLlm(true);
                      setScopeAck(false);
                      setAudienceAck(false);
                      setUpdateAcknowledgements({});
                      setDestructiveAck(false);
                      setLocalScopeAck(false);
                    }}
                  >
                    {t('applyScope')}
                  </Button>
                  <Button
                    variant="outline"
                    onClick={() => {
                      try {
                        const next = savedScopes.filter(
                          (_, index) => index !== Number(savedScopeIndex)
                        );
                        writeScopes(next);
                        setSavedScopes(next);
                        setSavedScopeIndex('');
                        setScopeError(false);
                      } catch {
                        setScopeError(true);
                      }
                    }}
                  >
                    {t('removeScope')}
                  </Button>
                </>
              )}
            </fieldset>
            <label className="block">
              {t('search')}
              <Input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void run(search);
                }}
              />
            </label>
            <Button onClick={() => void run(search)}>{t('search')}</Button>
            {results.length === 0 && <p>{t('empty')}</p>}
            {results.map((source) => (
              <label className="flex gap-2" key={sourceKey(source.ref)}>
                <input
                  type="checkbox"
                  checked={selected.some((ref) => sourceKey(ref) === sourceKey(source.ref))}
                  onChange={(e) =>
                    setSelected((old) =>
                      e.target.checked
                        ? [...old, source.ref]
                        : old.filter((ref) => sourceKey(ref) !== sourceKey(source.ref))
                    )
                  }
                />
                {source.name} — {t(`entities.${source.ref.entity_type}`)} — {source.version}
              </label>
            ))}
            <p>{t('selectionCount', { count: selected.length })}</p>
            {selected.map((ref) => (
              <div className="flex flex-wrap gap-2 items-center" key={sourceKey(ref)}>
                <span>{sourceKey(ref)}</span>
                {grouping === 'individual' && (
                  <label>
                    {t('group')}
                    <Input
                      value={groups[sourceKey(ref)] ?? sourceKey(ref)}
                      onChange={(e) =>
                        setGroups((old) => ({ ...old, [sourceKey(ref)]: e.target.value }))
                      }
                    />
                  </label>
                )}
                <Button
                  variant="outline"
                  onClick={() => {
                    setExcluded((old) => [
                      ...old.filter((r) => sourceKey(r) !== sourceKey(ref)),
                      ref,
                    ]);
                    setSelected((old) => old.filter((r) => sourceKey(r) !== sourceKey(ref)));
                  }}
                >
                  {t('exclude')}
                </Button>
              </div>
            ))}
            <p className="text-sm text-muted-foreground">{t('groupHelp')}</p>
            <label className="block">
              {t('account')}
              <Input
                value={account}
                onChange={(e) => {
                  destinationEdited.current.account = true;
                  setAccount(e.target.value);
                }}
              />
            </label>
            <label className="block">
              {t('domain')}
              {capabilities?.destination ? (
                <select
                  className="border rounded p-2 bg-background"
                  value={domain}
                  onChange={(e) => {
                    destinationEdited.current.domain = true;
                    setDomain(e.target.value);
                  }}
                >
                  <option value="">{t('chooseDomain')}</option>
                  {domain && !capabilities.destination.domains.includes(domain) && (
                    <option value={domain} disabled>
                      {domain}
                    </option>
                  )}
                  {[...new Set(capabilities.destination.domains)].map((approvedDomain) => (
                    <option key={approvedDomain} value={approvedDomain}>
                      {approvedDomain}
                    </option>
                  ))}
                </select>
              ) : (
                <Input
                  value={domain}
                  onChange={(e) => {
                    destinationEdited.current.domain = true;
                    setDomain(e.target.value);
                  }}
                />
              )}
            </label>
            {capabilities?.destination && <p>{t('destinationHelp')}</p>}
            <label className="block">
              {t('preset')}{' '}
              <select
                className="border rounded p-2 bg-background"
                value={preset}
                onChange={(e) => setPreset(e.target.value as PublicationConfig['preset'])}
              >
                {['custom', 'concept', 'product', 'combined'].map((p) => (
                  <option key={p} value={p}>
                    {t(`presets.${p}`)}
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              {t('grouping')}{' '}
              <select
                className="border rounded p-2 bg-background"
                value={grouping}
                onChange={(e) => setGrouping(e.target.value as PublicationConfig['grouping'])}
              >
                <option value="individual">{t('individual')}</option>
                <option value="combined">{t('combined')}</option>
              </select>
            </label>
            <TemplateSelector
              value={templateId}
              templates={capabilities?.templates}
              onChange={setTemplateId}
            />
            <Button
              disabled={!selected.length || !account.trim() || !domain.trim()}
              onClick={prepare}
            >
              {t('configure')}
            </Button>
          </fieldset>
        )}
        {step === 1 && current && (
          <fieldset disabled={busy} className="space-y-4">
            <TemplateSelector
              value={current.config.template_id}
              templates={capabilities?.templates}
              onChange={(id) => update({ ...current.config, template_id: id })}
            />
            <label>
              {t('group')}{' '}
              <select
                value={active}
                onChange={(e) => {
                  setActive(Number(e.target.value));
                  setProposal(undefined);
                  setReviewedLlm(true);
                }}
              >
                {items.map((item, i) => (
                  <option value={i} key={i}>
                    {i + 1}: {item.config.sources.map(sourceKey).join(', ')}
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              {t('operation')}{' '}
              <select
                value={current.config.operation || 'create_or_update'}
                onChange={(e) =>
                  update({ ...current.config, operation: e.target.value as Operation })
                }
              >
                {(
                  ['create_or_update', 'unpublish', 'unlink', 'delete', 'adopt'] as Operation[]
                ).map((operation) => (
                  <option
                    key={operation}
                    value={operation}
                    disabled={!supported('operations', operation)}
                  >
                    {t(`operationNames.${operation}`)}
                    {!supported('operations', operation) ? ` — ${t('unavailable')}` : ''}
                  </option>
                ))}
              </select>
            </label>
            <p>{t('operationHelp')}</p>
            <p role="status">
              {capabilities?.operations?.[current.config.operation || 'create_or_update']?.reason}
            </p>
            <fieldset className="border p-3">
              <legend>{t('deliveryModes')}</legend>
              {(['direct', 'indirect', 'manual'] as DeliveryMode[]).map((mode) => (
                <label className="block" key={mode}>
                  <input
                    type="checkbox"
                    disabled={!supported('delivery_modes', mode)}
                    checked={(current.config.delivery_modes || ['direct']).includes(mode)}
                    onChange={(e) =>
                      update({
                        ...current.config,
                        delivery_modes: e.target.checked
                          ? [...(current.config.delivery_modes || []), mode]
                          : current.config.delivery_modes?.filter((m) => m !== mode),
                      })
                    }
                  />{' '}
                  {t(`modeNames.${mode}`)}
                  {!supported('delivery_modes', mode) &&
                    ` — ${capabilities?.delivery_modes?.[mode]?.reason || t('unavailable')}`}
                </label>
              ))}
              <p>{t('modeHelp')}</p>
            </fieldset>
            <fieldset className="border p-3 space-y-2">
              <legend>{t('relations')}</legend>
              {(current.config.relation_rules || []).map((relation, index) => {
                const change = (patch: Partial<typeof relation>) =>
                  update({
                    ...current.config,
                    relation_rules: current.config.relation_rules?.map((rule, i) =>
                      i === index ? { ...rule, ...patch } : rule
                    ),
                  });
                return (
                  <div key={index} className="border p-2 space-y-2">
                    <label className="block">
                      {t('predicates')}
                      <Input
                        value={relation.predicates.join(', ')}
                        onChange={(e) =>
                          change({
                            predicates: e.target.value
                              .split(',')
                              .map((s) => s.trim())
                              .filter(Boolean),
                          })
                        }
                      />
                    </label>
                    <label className="block">
                      {t('depth')}
                      <Input
                        type="number"
                        min={1}
                        max={10}
                        value={relation.depth}
                        onChange={(e) =>
                          change({ depth: Math.max(1, Math.min(10, Number(e.target.value))) })
                        }
                      />
                    </label>
                    <label className="block">
                      {t('maxItems')}
                      <Input
                        type="number"
                        min={1}
                        max={1000}
                        value={relation.max_items}
                        onChange={(e) =>
                          change({ max_items: Math.max(1, Math.min(1000, Number(e.target.value))) })
                        }
                      />
                    </label>
                    <label>
                      {t('missingRelation')}{' '}
                      <select
                        value={relation.missing}
                        onChange={(e) =>
                          change({ missing: e.target.value as typeof relation.missing })
                        }
                      >
                        {['omit', 'external_url', 'review_candidate'].map((value) => (
                          <option key={value} value={value}>
                            {t(`missingOptions.${value}`)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <Button
                      variant="outline"
                      onClick={() =>
                        update({
                          ...current.config,
                          relation_rules: current.config.relation_rules?.filter(
                            (_, i) => i !== index
                          ),
                        })
                      }
                    >
                      {t('remove')}
                    </Button>
                  </div>
                );
              })}
              <Button
                variant="outline"
                onClick={() =>
                  update({
                    ...current.config,
                    relation_rules: [
                      ...(current.config.relation_rules || []),
                      { predicates: ['skos:related'], depth: 1, max_items: 100, missing: 'omit' },
                    ],
                  })
                }
              >
                {t('addRelation')}
              </Button>
              <p>{t('relationHelp')}</p>
            </fieldset>
            <p>{t('precedence')}</p>
            <p>{t('sourceHelp')}</p>
            {fields.map((name) => {
              const rule = current.config.fields[name] || { mode: 'omit' as const, fallback: [] };
              return (
                <fieldset key={name} className="border rounded p-3 space-y-2">
                  <legend>{t(`fields.${name}`)}</legend>
                  <label>
                    {t('mode')}{' '}
                    <select
                      value={current.config.fields[name] ? rule.mode : 'default'}
                      onChange={(e) => {
                        if (e.target.value === 'default') {
                          const next = { ...current.config.fields };
                          delete next[name];
                          update({ ...current.config, fields: next });
                        } else field(name, { ...rule, mode: e.target.value as FieldRule['mode'] });
                      }}
                    >
                      <option value="default">{t('useDefault')}</option>
                      {['resolve', 'clear', 'preserve', 'omit'].map((mode) => (
                        <option key={mode} value={mode}>
                          {t(`modes.${mode}`)}
                        </option>
                      ))}
                    </select>
                  </label>
                  {rule.mode === 'resolve' && (
                    <>
                      <label className="block">
                        {t('source')}
                        <Input
                          value={rule.source || ''}
                          onChange={(e) =>
                            field(name, {
                              ...rule,
                              source: e.target.value || undefined,
                              value: undefined,
                            })
                          }
                        />
                      </label>
                      <label className="block">
                        {t('fallback')}
                        <Input
                          value={rule.fallback.join(', ')}
                          onChange={(e) =>
                            field(name, {
                              ...rule,
                              fallback: e.target.value
                                .split(',')
                                .map((s) => s.trim())
                                .filter(Boolean),
                            })
                          }
                        />
                      </label>
                      <label className="block">
                        {t('value')}
                        <Input
                          value={
                            typeof rule.value === 'string'
                              ? rule.value
                              : rule.value === undefined
                                ? ''
                                : JSON.stringify(rule.value)
                          }
                          onChange={(e) => {
                            const text = e.target.value;
                            let value: unknown = text || undefined;
                            if (name === 'synonyms' || name === 'owner_ids') {
                              try {
                                value = JSON.parse(text);
                              } catch {
                                value = text;
                              }
                            }
                            field(name, { ...rule, source: undefined, fallback: [], value });
                          }}
                        />
                      </label>
                      <label className="block">
                        {t('aggregation')}{' '}
                        <select
                          value={rule.aggregation || 'first'}
                          onChange={(e) =>
                            field(name, {
                              ...rule,
                              aggregation: e.target.value as FieldRule['aggregation'],
                            })
                          }
                        >
                          {['first', 'join', 'unique'].map((value) => (
                            <option key={value} value={value}>
                              {t(`aggregations.${value}`)}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="block">
                        {t('separator')}
                        <Input
                          value={rule.separator ?? '\n'}
                          onChange={(e) => field(name, { ...rule, separator: e.target.value })}
                        />
                      </label>
                      <label className="block">
                        {t('format')}
                        <Input
                          value={rule.format || ''}
                          onChange={(e) =>
                            field(name, { ...rule, format: e.target.value || undefined })
                          }
                        />
                      </label>
                    </>
                  )}
                </fieldset>
              );
            })}
            <fieldset className="border p-3 space-y-2">
              <legend>{t('bodySections')}</legend>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={current.config.body_sections !== undefined}
                  onChange={(event) => {
                    const next = { ...current.config };
                    if (event.target.checked) next.body_sections = [];
                    else delete next.body_sections;
                    update(next);
                  }}
                />
                {t('overrideBodySections')}
              </label>
              <p className="text-sm text-muted-foreground">{t('bodySectionsHelp')}</p>
              {(current.config.body_sections || []).map((section, index) => (
                <div className="border rounded p-2 space-y-2" key={index}>
                  <label className="block">
                    {t('sectionTitle')}
                    <Input
                      value={section.title}
                      onChange={(e) =>
                        update({
                          ...current.config,
                          body_sections: (current.config.body_sections || []).map((s, i) =>
                            i === index ? { ...s, title: e.target.value } : s
                          ),
                        })
                      }
                    />
                  </label>
                  <label className="block">
                    {t('source')}
                    <Input
                      value={section.rule.source || ''}
                      onChange={(e) =>
                        update({
                          ...current.config,
                          body_sections: (current.config.body_sections || []).map((s, i) =>
                            i === index
                              ? {
                                  ...s,
                                  rule: { mode: 'resolve', fallback: [], source: e.target.value },
                                }
                              : s
                          ),
                        })
                      }
                    />
                  </label>
                  <label className="block">
                    {t('sectionText')}
                    <Input
                      value={typeof section.rule.value === 'string' ? section.rule.value : ''}
                      onChange={(e) =>
                        update({
                          ...current.config,
                          body_sections: (current.config.body_sections || []).map((s, i) =>
                            i === index
                              ? {
                                  ...s,
                                  rule: { mode: 'resolve', fallback: [], value: e.target.value },
                                }
                              : s
                          ),
                        })
                      }
                    />
                  </label>
                  <Button
                    variant="outline"
                    onClick={() =>
                      update({
                        ...current.config,
                        body_sections: (current.config.body_sections || []).filter(
                          (_, i) => i !== index
                        ),
                      })
                    }
                  >
                    {t('remove')}
                  </Button>
                </div>
              ))}
              <Button
                variant="outline"
                onClick={() =>
                  update({
                    ...current.config,
                    body_sections: [
                      ...(current.config.body_sections || []),
                      { title: '', rule: { mode: 'resolve', fallback: [], value: '' } },
                    ],
                  })
                }
              >
                {t('addSection')}
              </Button>
            </fieldset>
            <fieldset className="border p-3 space-y-2">
              <legend>{t('links')}</legend>
              {current.config.links.map((link, index) => (
                <div className="border rounded p-2 space-y-2" key={index}>
                  <label>
                    {t('category')}{' '}
                    <select
                      value={link.category}
                      onChange={(e) =>
                        update({
                          ...current.config,
                          links: current.config.links.map((l, i) =>
                            i === index
                              ? { ...l, category: e.target.value as PublicationLink['category'] }
                              : l
                          ),
                        })
                      }
                    >
                      <option value="SOURCE">{t('sourceLink')}</option>
                      <option value="RELATED_ASSETS">{t('relatedLink')}</option>
                    </select>
                  </label>
                  <label>
                    {t('targetType')}{' '}
                    <select
                      value={link.target_type}
                      onChange={(e) =>
                        update({
                          ...current.config,
                          links: current.config.links.map((l, i) =>
                            i === index
                              ? {
                                  ...l,
                                  target_type: e.target.value as PublicationLink['target_type'],
                                }
                              : l
                          ),
                        })
                      }
                    >
                      {[
                        'external_url',
                        'page',
                        'table',
                        'dashboard',
                        'genie_space',
                        'notebook',
                        'app',
                        'query',
                        'user',
                      ].map((type) => (
                        <option key={type} value={type}>
                          {t(`targetTypes.${type}`)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="block">
                    {t('target')}
                    <Input
                      value={link.target}
                      onChange={(e) =>
                        update({
                          ...current.config,
                          links: current.config.links.map((l, i) =>
                            i === index ? { ...l, target: e.target.value } : l
                          ),
                        })
                      }
                    />
                  </label>
                  <label className="block">
                    {t('assetScope')}
                    <Input
                      value={link.asset_scope_id || ''}
                      onChange={(e) =>
                        update({
                          ...current.config,
                          links: current.config.links.map((l, i) =>
                            i === index ? { ...l, asset_scope_id: e.target.value || undefined } : l
                          ),
                        })
                      }
                    />
                  </label>
                  <Button
                    variant="outline"
                    onClick={() =>
                      update({
                        ...current.config,
                        links: current.config.links.filter((_, i) => i !== index),
                      })
                    }
                  >
                    {t('remove')}
                  </Button>
                </div>
              ))}
              <Button
                variant="outline"
                onClick={() =>
                  update({
                    ...current.config,
                    links: [
                      ...current.config.links,
                      { category: 'RELATED_ASSETS', target_type: 'external_url', target: '' },
                    ],
                  })
                }
              >
                {t('addLink')}
              </Button>
            </fieldset>
            <details>
              <summary>{t('placement')}</summary>
              <Json
                value={{ body_sections: current.config.body_sections, links: current.config.links }}
              />
              <p>{t('placementHelp')}</p>
              <label className="block">
                {t('advancedConfig')}
                <textarea
                  className="w-full min-h-40 border rounded bg-background font-mono text-xs"
                  key={`${active}-${json(current.config)}`}
                  defaultValue={json(current.config)}
                  onBlur={(e) => {
                    try {
                      const config = JSON.parse(e.target.value) as PublicationConfig;
                      if (
                        !Array.isArray(config.sources) ||
                        !config.sources.length ||
                        !config.destination?.account_id ||
                        !config.fields ||
                        !Array.isArray(config.links) ||
                        (config.body_sections !== undefined && !Array.isArray(config.body_sections))
                      )
                        throw new Error();
                      update(config);
                      setError('');
                    } catch {
                      setError(t('invalidConfig'));
                      setConfigInvalid(true);
                    }
                  }}
                />
              </label>
            </details>
            <Button
              variant="outline"
              disabled={!editable}
              onClick={() =>
                void run(async () => {
                  const suggestion = valueOf(
                    await post<Proposal>(`${base}/suggest`, current.config)
                  );
                  if (
                    !suggestion.config?.sources?.length ||
                    !suggestion.config.fields ||
                    !Array.isArray(suggestion.warnings)
                  )
                    throw new Error(t('invalidResponse'));
                  setProposal(suggestion);
                  setReviewedLlm(false);
                })
              }
            >
              {t('suggest')}
            </Button>
            <p>{t('manualRecovery')}</p>
            {proposal && (
              <section aria-label={t('proposal')} className="border p-3 space-y-2">
                <h3>{t('proposal')}</h3>
                <Json
                  value={{
                    rationale: proposal.rationale,
                    warnings: proposal.warnings,
                    current: current.config,
                    proposed: proposal.config,
                  }}
                />
                <Button
                  onClick={() => {
                    update(proposal.config);
                    setReviewedLlm(true);
                  }}
                >
                  {t('acceptProposal')}
                </Button>
                <Button
                  variant="outline"
                  onClick={() => {
                    setProposal(undefined);
                    setReviewedLlm(true);
                  }}
                >
                  {t('rejectProposal')}
                </Button>
              </section>
            )}
            <Button
              disabled={busy || !!proposal || !reviewedLlm || configInvalid}
              onClick={() => void run(preview)}
            >
              {t('preview')}
            </Button>
          </fieldset>
        )}
        {step === 2 && (
          <section className="space-y-4">
            <p>
              {t('summary', {
                sources: items.reduce((n, i) => n + i.config.sources.length, 0),
                pages: items.length,
                eligible: eligible.length,
              })}
            </p>
            {excluded.length > 0 && (
              <details>
                <summary>{t('excludedScope', { count: excluded.length })}</summary>
                <Json value={excluded} />
              </details>
            )}
            {items.map((item, i) => (
              <article key={i} className="border rounded p-3 space-y-2">
                <h3>{t('item', { number: i + 1 })}</h3>
                <Json
                  value={{
                    destination: item.config.destination,
                    sources: item.config.sources,
                    grouping: item.config.grouping,
                    operation: item.config.operation || 'create_or_update',
                    delivery_modes: item.config.delivery_modes,
                    relation_rules: item.config.relation_rules,
                  }}
                />
                {item.error && <p role="alert">{item.error}</p>}
                {!available(item.config) && (
                  <p role="status">
                    {t('unavailable')}:{' '}
                    {
                      capabilities?.operations?.[item.config.operation || 'create_or_update']
                        ?.reason
                    }{' '}
                    {(item.config.delivery_modes || ['direct'])
                      .filter((mode) => !supported('delivery_modes', mode))
                      .map((mode) => capabilities?.delivery_modes?.[mode]?.reason || mode)
                      .join('; ')}
                  </p>
                )}
                {item.plan && (
                  <>
                    {item.config.operation === 'adopt' && (
                      <>
                        <h4>{t('inboundReview')}</h4>
                        <Json value={{ config: item.config, plan: item.plan }} />
                      </>
                    )}
                    {item.plan.remote_update && (
                      <section
                        aria-label={t('updates.title')}
                        className="rounded border p-3 space-y-3"
                      >
                        <h4 className="font-medium">{t('updates.title')}</h4>
                        <p>
                          {t('updates.pageId')}:{' '}
                          <code className="break-all">{item.plan.remote_update.remote_name}</code>
                        </p>
                        <p className="text-sm">{t('updates.ownedOnly')}</p>
                        <div className="overflow-x-auto">
                          <table className="w-full text-sm">
                            <caption className="text-left font-medium">{t('updates.diff')}</caption>
                            <thead>
                              <tr>
                                <th scope="col" className="p-2 text-left">
                                  {t('updates.field')}
                                </th>
                                <th scope="col" className="p-2 text-left">
                                  {t('updates.before')}
                                </th>
                                <th scope="col" className="p-2 text-left">
                                  {t('updates.after')}
                                </th>
                                <th scope="col" className="p-2 text-left">
                                  {t('updates.change')}
                                </th>
                              </tr>
                            </thead>
                            <tbody>
                              {item.plan.remote_update.diff.map((entry) => (
                                <tr key={entry.field}>
                                  <th scope="row" className="p-2 text-left">
                                    {t(`fields.${entry.field}`, { defaultValue: entry.field })}
                                  </th>
                                  <td className="p-2 align-top">
                                    <Json value={entry.before} />
                                  </td>
                                  <td className="p-2 align-top">
                                    <Json value={entry.after} />
                                  </td>
                                  <td className="p-2 align-top">
                                    {t(entry.changed ? 'updates.changed' : 'updates.unchanged')}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                        <p>{t('updates.race')}</p>
                        {!updatePolicyEnabled && <p role="alert">{t('updates.policyDisabled')}</p>}
                        {!updateReviewKey(item) && (
                          <p className="text-sm">{t('updates.saveFirst')}</p>
                        )}
                        <label className="flex gap-2">
                          <input
                            type="checkbox"
                            disabled={
                              busy || !canWrite || !updatePolicyEnabled || !updateReviewKey(item)
                            }
                            checked={
                              !!updateReviewKey(item) &&
                              updateAcknowledgements[updateReviewKey(item)!] === true
                            }
                            onChange={(event) => {
                              const key = updateReviewKey(item);
                              if (key)
                                setUpdateAcknowledgements((old) => ({
                                  ...old,
                                  [key]: event.target.checked,
                                }));
                            }}
                          />
                          {t('updates.ack')}
                        </label>
                      </section>
                    )}
                    <h4>{t('page')}</h4>
                    <Json value={item.plan.page} />
                    <h4>{t('provenance')}</h4>
                    <Json
                      value={{
                        provenance: item.plan.provenance,
                        ignored_candidates: item.plan.ignored_candidates,
                        source_versions: item.plan.source_versions,
                      }}
                    />
                    <h4>{t('operations')}</h4>
                    <Json
                      value={{
                        update_mask: item.plan.update_mask,
                        links: item.plan.links,
                        config_hash: item.plan.config_hash,
                        plan_hash: item.plan.plan_hash,
                      }}
                    />
                    <ul>
                      {item.plan.issues.map((issue, j) => (
                        <li key={j} role={issue.blocking ? 'alert' : undefined}>
                          {issue.blocking ? t('blocking') : t('warning')}: {issue.field}{' '}
                          {issue.message} ({issue.code})
                        </li>
                      ))}
                    </ul>
                  </>
                )}
                {item.record && (
                  <p role="status">
                    {item.record.id}:{' '}
                    {t(`statuses.${item.record.status}`, { defaultValue: item.record.status })}
                  </p>
                )}
                {item.record &&
                  retryControl(
                    item.record,
                    !!item.dirty || item.plan?.plan_hash !== item.record.plan.plan_hash
                  )}
                <Button
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    setExcluded((old) => [...old, ...item.config.sources]);
                    setItems((old) => old.filter((_, index) => index !== i));
                    setScopeAck(false);
                    setAudienceAck(false);
                    setUpdateAcknowledgements({});
                    setDestructiveAck(false);
                  }}
                >
                  {t('exclude')}
                </Button>
              </article>
            ))}
            <p>{t('audienceWarning')}</p>
            {capabilities?.audience_warning && <p>{capabilities.audience_warning}</p>}
            <label className="flex gap-2">
              <input
                type="checkbox"
                disabled={busy}
                checked={scopeAck}
                onChange={(e) => setScopeAck(e.target.checked)}
              />
              {t('scopeAck')}
            </label>
            <label className="flex gap-2">
              <input
                type="checkbox"
                disabled={busy}
                checked={audienceAck}
                onChange={(e) => setAudienceAck(e.target.checked)}
              />
              {t('audienceAck')}
            </label>
            {destructive && (
              <label className="flex gap-2">
                <input
                  type="checkbox"
                  disabled={busy}
                  checked={destructiveAck}
                  onChange={(e) => setDestructiveAck(e.target.checked)}
                />
                {t('destructiveAck')}
              </label>
            )}
            <Button
              disabled={!editable || !reviewed || !eligible.some((i) => !i.record || i.dirty)}
              onClick={() => void run(save)}
            >
              {items.some((item) => item.record && item.dirty) ? t('saveRevisions') : t('save')}
            </Button>
            <Button
              disabled={
                !editable ||
                !reviewed ||
                !items.some(
                  (i) =>
                    !!i.record &&
                    !i.dirty &&
                    updateReviewed(i) &&
                    ['draft', 'confirmed', 'awaiting_approval', 'failed', 'partial'].includes(
                      i.record.status
                    ) &&
                    i.record.plan.plan_hash === i.plan?.plan_hash
                )
              }
              onClick={() => void run(() => transition('confirm'))}
            >
              {t('confirm')}
            </Button>
            <Button
              disabled={
                !editable ||
                !reviewed ||
                !items.some(
                  (i) =>
                    !!i.record &&
                    !i.dirty &&
                    queueable(i.record) &&
                    (i.config.operation === 'adopt'
                      ? supported('operations', 'adopt')
                      : available(i.config))
                )
              }
              onClick={() => void run(() => transition('queue'))}
            >
              {items.some((item) => item.config.operation === 'adopt')
                ? t('executeReviewed')
                : t('queue')}
            </Button>
            <Button variant="outline" disabled={busy} onClick={() => void run(refresh)}>
              {t('refresh')}
            </Button>
            {items.some((item) => item.config.operation === 'adopt') && (
              <p>{t('adoptionExecutionNotice')}</p>
            )}
            <p>{t('workflow')}</p>
            <p>
              {capabilities?.workflow?.configured === true
                ? t('workflowConfigured')
                : capabilities?.workflow?.configured === false
                  ? t('workflowDefault')
                  : t('workflowUnknown')}
            </p>
          </section>
        )}
        {step === 3 && (
          <section className="space-y-3">
            <p>{t('queuedNotice')}</p>
            {batchRunId && <p role="status">{t('batchRun', { id: batchRunId })}</p>}
            {items
              .filter((i) => i.record || i.error)
              .map((item, i) => (
                <div className="border p-2" key={i}>
                  {item.error && <p role="alert">{item.error}</p>}
                  <Json value={item.record} />
                  {item.record &&
                    !history.some((record) => record.id === item.record?.id) &&
                    retryControl(item.record, !!item.dirty)}
                </div>
              ))}
            <Button disabled={busy} onClick={() => void run(refresh)}>
              {t('refresh')}
            </Button>
            <label className="block">
              {t('filter')}
              <Input value={filter} onChange={(e) => setFilter(e.target.value)} />
            </label>
            {history.length === 0 && <p>{t('noRecords')}</p>}
            {history
              .filter((record) =>
                `${record.id} ${record.status}`.toLowerCase().includes(filter.toLowerCase())
              )
              .map((record) => (
                <article key={record.id} className="border p-3 space-y-2">
                  <h3>
                    {record.id} — {t(`statuses.${record.status}`, { defaultValue: record.status })}
                  </h3>
                  <Json value={record} />
                  {retryControl(record)}
                  {(record.checkpoint?.modes ||
                    ['exported', 'awaiting_ack', 'acknowledged'].includes(record.status)) && (
                    <DeliveryArtifacts
                      key={`${record.id}:${record.plan.plan_hash}`}
                      record={record}
                      busy={busy}
                      canWrite={canWrite}
                      canExport={supported('delivery_modes', 'indirect')}
                      canAcknowledge={supported('delivery_modes', 'manual')}
                      onAction={(action) => void run(action)}
                      onUpdate={(updated) => {
                        setHistory((old) =>
                          old.map((item) => (item.id === updated.id ? updated : item))
                        );
                        setItems((old) =>
                          old.map((item) =>
                            item.record?.id === updated.id ? { ...item, record: updated } : item
                          )
                        );
                      }}
                    />
                  )}

                  <Button variant="outline" disabled={busy} onClick={() => resume(record)}>
                    {t('resume')}
                  </Button>
                  <Button
                    variant="outline"
                    disabled={busy || !serviceRemoteRead}
                    onClick={() =>
                      void run(async () =>
                        setDiff({
                          publicationId: record.id,
                          sources: record.config.sources,
                          rows: valueOf(
                            await post(
                              `${base}/publications/${encodeURIComponent(record.id)}/reconcile`,
                              {}
                            )
                          ) as { field: string; status: string; [key: string]: unknown }[],
                        })
                      )
                    }
                  >
                    {t('reconcile')}
                  </Button>
                  {!serviceRemoteRead && (
                    <p className="text-sm text-muted-foreground">{t('service.readUnavailable')}</p>
                  )}
                  <Button
                    variant="outline"
                    disabled={busy}
                    onClick={() => {
                      destinationEdited.current = { account: true, domain: true };
                      setItems([
                        { config: record.config, record, dirty: true, forceRevision: true },
                      ]);
                      setSelected(record.config.sources);
                      setAccount(record.config.destination.account_id);
                      setDomain(record.config.destination.domain);
                      setPreset(record.config.preset);
                      setTemplateId(record.config.template_id || undefined);
                      setGrouping(record.config.sources.length > 1 ? 'combined' : 'individual');
                      setActive(0);
                      setStep(1);
                      setScopeAck(false);
                      setAudienceAck(false);
                      setUpdateAcknowledgements({});
                      setDestructiveAck(false);
                    }}
                  >
                    {t('revise')}
                  </Button>
                </article>
              ))}
            {diff && (
              <section className="space-y-3">
                <h3>{t('remoteDiff')}</h3>
                {Array.isArray(diff.rows) ? (
                  diff.rows.map((row) => (
                    <article className="border p-2" key={row.field}>
                      <Json value={row} />
                      {['inbound', 'conflict'].includes(row.status) && (
                        <DriftResolution
                          key={`${diff.publicationId}:${row.field}`}
                          field={row.field}
                          sources={diff.sources}
                          canWrite={editable}
                          canAdopt={supported('operations', 'adopt')}
                          onResolve={(payload) =>
                            void run(async () => {
                              const record = valueOf(
                                await post<Publication>(
                                  `${base}/publications/${encodeURIComponent(diff.publicationId)}/resolve`,
                                  payload
                                )
                              );
                              if (
                                !record.id ||
                                !record.plan?.plan_hash ||
                                record.status !== 'draft'
                              )
                                throw new Error(t('invalidResponse'));
                              if (payload.action === 'adopt') {
                                const bound = record.config.adoption_target;
                                if (
                                  record.config.operation !== 'adopt' ||
                                  !bound ||
                                  !payload.target_source ||
                                  sourceKey(bound.source) !== sourceKey(payload.target_source) ||
                                  bound.field !== payload.target_field ||
                                  bound.remote_field !== payload.field
                                ) {
                                  throw new Error(t('invalidResponse'));
                                }
                              }
                              setItems([{ config: record.config, plan: record.plan, record }]);
                              setActive(0);
                              setStep(2);
                              setScopeAck(false);
                              setAudienceAck(false);
                              setUpdateAcknowledgements({});
                              setDestructiveAck(false);
                              setReviewedLlm(true);
                            })
                          }
                        />
                      )}
                    </article>
                  ))
                ) : (
                  <Json value={diff.rows} />
                )}
              </section>
            )}
          </section>
        )}
      </DialogContent>
    </Dialog>
  );
}
