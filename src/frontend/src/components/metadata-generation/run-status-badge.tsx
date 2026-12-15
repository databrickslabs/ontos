import { useTranslation } from 'react-i18next';

import { ActionSpinner } from '@/components/ui/action-spinner';
import { Badge } from '@/components/ui/badge';
import type { GenerationRunStatus } from '@/types/metadata-generation';

const VARIANT: Record<GenerationRunStatus, 'default' | 'secondary' | 'destructive' | 'outline'> = {
  pending: 'outline',
  running: 'secondary',
  ingesting: 'secondary',
  completed: 'default',
  failed: 'destructive',
  cancelled: 'outline',
};

export default function RunStatusBadge({ status }: { status: GenerationRunStatus }) {
  const { t } = useTranslation('metadata-generation');
  return (
    <Badge variant={VARIANT[status]} className="gap-1">
      {(status === 'pending' || status === 'running' || status === 'ingesting') && <ActionSpinner className="h-3 w-3" />}
      {t(`runStatus.${status}`)}
    </Badge>
  );
}
