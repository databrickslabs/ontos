import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Badge } from '@/components/ui/badge';
import { useApi } from '@/hooks/use-api';
import type { ModelImportRunSummary } from '@/types/model-import';
import { erwinModelId } from '@/lib/erwin-source';

/**
 * "erwin · model" provenance badge for an object imported from an erwin model.
 * Links to the latest completed import run of that model the user can see,
 * else to the import history (runs are visible to their owner and to admins).
 */
export default function ErwinSourceBadge({ sourceId }: { sourceId: string }) {
  const { t } = useTranslation('model-import');
  const navigate = useNavigate();
  const { get } = useApi();
  const [run, setRun] = useState<ModelImportRunSummary | null>(null);
  const modelId = erwinModelId(sourceId);

  useEffect(() => {
    if (!modelId) return;
    let active = true;
    const params = new URLSearchParams({ source_model_id: modelId, limit: '20' });
    get<ModelImportRunSummary[]>(`/api/model-import/runs?${params}`)
      .then((r) => {
        if (!active || !Array.isArray(r.data)) return;
        setRun(r.data.find((x) => x.status === 'completed') ?? r.data[0] ?? null);
      })
      .catch(() => { /* no run to link: the badge falls back to the import history */ });
    return () => { active = false; };
  }, [get, modelId]);

  if (!modelId) return null;
  return (
    <Badge
      variant="outline"
      className="text-xs whitespace-nowrap cursor-pointer"
      title={t('provenance.title', 'Imported from an erwin data model')}
      onClick={() => navigate(run ? `/model-imports/${run.id}` : '/model-imports')}
    >
      {run?.source_model_name
        ? t('provenance.badge', 'erwin · {{model}}', { model: run.source_model_name })
        : t('provenance.erwinModel', 'erwin model')}
    </Badge>
  );
}
