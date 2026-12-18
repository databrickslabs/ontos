import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import { PublisherWizard } from './publisher-wizard';
import type { SourceRef } from './types';

/** All entry points use this dialog, with only the initial explicit selection differing. */
export function PublisherEntry({ source }: { source?: SourceRef }) {
  const { t } = useTranslation('publisher');
  const { hasPermission } = usePermissions();
  const [open, setOpen] = useState(false);
  if (!hasPermission('knowledge-publisher', FeatureAccessLevel.READ_ONLY)) return null;
  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)}>
        {t('open')}
      </Button>
      {open && (
        <PublisherWizard
          initialSource={source}
          onClose={() => setOpen(false)}
          canWrite={hasPermission('knowledge-publisher', FeatureAccessLevel.READ_WRITE)}
        />
      )}
    </>
  );
}
