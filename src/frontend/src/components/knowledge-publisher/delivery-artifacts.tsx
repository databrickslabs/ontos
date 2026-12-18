import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useApi } from '@/hooks/use-api';
import { Button } from '@/components/ui/button';
import type { ManifestArtifact, Publication } from './types';

export function DeliveryArtifacts({
  record,
  busy,
  canWrite,
  canExport,
  canAcknowledge,
  onAction,
  onUpdate,
}: {
  record: Publication;
  busy: boolean;
  canWrite: boolean;
  canExport: boolean;
  canAcknowledge: boolean;
  onAction: (action: () => Promise<void>) => void;
  onUpdate: (record: Publication) => void;
}) {
  const { t } = useTranslation('publisher');
  const { get, post } = useApi();
  const [attested, setAttested] = useState(false);
  const [download, setDownload] = useState<{ url: string; filename: string; hash: string }>();
  const modes = record.checkpoint?.modes;
  const task = modes?.manual;
  const hash = record.plan.plan_hash;
  const exportReady =
    modes?.indirect?.status === 'exported' ||
    (['exported', 'awaiting_ack', 'acknowledged', 'partial', 'succeeded'].includes(record.status) &&
      record.config.delivery_modes?.includes('indirect'));
  const manualReady =
    record.status === 'awaiting_ack' && task?.status === 'awaiting_ack' && !!task.notification_id;
  // A data URL downloads inert JSON bytes; no remote content is rendered as HTML.
  const manifest = async () => {
    const result = await get<ManifestArtifact>(
      `/api/knowledge-publications/publications/${encodeURIComponent(record.id)}/manifest?plan_hash=${encodeURIComponent(hash)}`
    );
    if (result.error) throw new Error(result.error);
    const artifact = result.data;
    if (
      typeof artifact.content !== 'string' ||
      !artifact.filename ||
      !artifact.sha256 ||
      artifact.media_type !== 'application/json'
    )
      throw new Error(t('invalidResponse'));
    setDownload({
      url: `data:application/json;charset=utf-8,${encodeURIComponent(artifact.content)}`,
      filename: artifact.filename.replace(/[/\\]/g, '_'),
      hash: artifact.sha256,
    });
  };
  return (
    <section aria-label={t('deliveryArtifacts')} className="border rounded p-3 space-y-2">
      <h4>{t('deliveryArtifacts')}</h4>
      {modes && (
        <ul>
          {Object.entries(modes).map(
            ([mode, progress]) =>
              progress && (
                <li key={mode}>
                  {t(`modeNames.${mode}`)}:{' '}
                  {t(`statuses.${progress.status}`, {
                    defaultValue: progress.status || t('unknown'),
                  })}
                  {progress.notification_id && (
                    <> — {t('manualTask', { id: progress.notification_id })}</>
                  )}
                </li>
              )
          )}
        </ul>
      )}
      {exportReady && (
        <>
          <p>{t('manifestNotice')}</p>
          <Button
            variant="outline"
            disabled={busy || !canExport}
            onClick={() => onAction(manifest)}
          >
            {t('prepareDownload')}
          </Button>
          {download && (
            <>
              <a className="underline" href={download.url} download={download.filename}>
                {t('downloadManifest', { filename: download.filename })}
              </a>
              <p>{t('manifestHash', { hash: download.hash })}</p>
            </>
          )}
        </>
      )}
      {record.status === 'awaiting_ack' && !task?.notification_id && (
        <p role="status">{t('missingManualTask')}</p>
      )}
      {(task || record.status === 'acknowledged') && (
        <>
          <p>{t('attestationNotice')}</p>
          {manualReady && (
            <>
              <label className="flex gap-2">
                <input
                  type="checkbox"
                  disabled={busy || !canWrite || !canAcknowledge}
                  checked={attested}
                  onChange={(event) => setAttested(event.target.checked)}
                />
                {t('attestationAck')}
              </label>
              <Button
                variant="outline"
                disabled={busy || !canWrite || !canAcknowledge || !attested}
                onClick={() =>
                  onAction(async () => {
                    const result = await post<
                      Partial<Publication> & Pick<Publication, 'id' | 'status'>
                    >(
                      `/api/knowledge-publications/publications/${encodeURIComponent(record.id)}/acknowledge`,
                      { plan_hash: hash, notification_id: task!.notification_id }
                    );
                    if (result.error) throw new Error(result.error);
                    if (result.data.id !== record.id || result.data.status !== 'acknowledged')
                      throw new Error(t('invalidResponse'));
                    // Executor acknowledgment responses may contain progress only. Reload the canonical revision.
                    let updated: Publication;
                    if (!result.data.config || !result.data.plan) {
                      const current = await get<Publication>(
                        `/api/knowledge-publications/publications/${encodeURIComponent(record.id)}`
                      );
                      if (current.error) throw new Error(current.error);
                      updated = current.data;
                    } else updated = result.data as Publication;
                    if (
                      updated.id !== record.id ||
                      updated.plan?.plan_hash !== hash ||
                      updated.status !== 'acknowledged'
                    )
                      throw new Error(t('invalidResponse'));
                    setAttested(false);
                    onUpdate(updated);
                  })
                }
              >
                {t('acknowledgeTask')}
              </Button>
            </>
          )}
          {record.status === 'acknowledged' && <p role="status">{t('acknowledgedNotice')}</p>}
        </>
      )}
    </section>
  );
}
