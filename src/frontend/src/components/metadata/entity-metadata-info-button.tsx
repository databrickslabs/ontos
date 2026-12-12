import * as React from 'react';
import { useTranslation } from 'react-i18next';
import { Info } from 'lucide-react';

import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import EntityInfoDialog from '@/components/metadata/entity-info-dialog';
import { useEntityMetadata, useMergedMetadata, type EntityKind } from '@/hooks/use-entity-metadata';

interface EntityMetadataInfoButtonProps {
  entityType: EntityKind;
  entityId: string;
  /** Dialog title, usually the entity's name. */
  title?: string;
  className?: string;
}

// Products and contracts show merged (inherited) metadata, as EntityInfoDialog does.
const MERGED_TYPES: ReadonlyArray<EntityKind> = ['data_product', 'data_contract'];

/**
 * ⓘ button next to an info card title (#1829). Opens the rendered metadata in the same
 * `EntityInfoDialog` the metadata panel and the Marketplace use; shown only when the
 * entity has metadata, in every view mode (the Metadata panel is hidden in S).
 */
export function EntityMetadataInfoButton({ entityType, entityId, title, className }: EntityMetadataInfoButtonProps) {
  const { t } = useTranslation('common');
  const [open, setOpen] = React.useState(false);
  const merged = MERGED_TYPES.includes(entityType);
  const direct = useEntityMetadata(entityType, merged ? undefined : entityId);
  const inherited = useMergedMetadata(entityType, merged ? entityId : undefined);
  const source = merged ? inherited : direct;
  const hasMetadata = source.richTexts.length + source.links.length + source.documents.length > 0;

  if (!hasMetadata) return null;
  return (
    <>
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              size="icon"
              variant="ghost"
              className={cn('h-8 w-8 shrink-0 text-muted-foreground', className)}
              onClick={() => setOpen(true)}
              aria-label={t('common:people.showMetadata')}
            >
              <Info className="h-4 w-4" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{t('common:people.showMetadata')}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
      <EntityInfoDialog entityType={entityType} entityId={entityId} open={open} onOpenChange={setOpen} title={title} />
    </>
  );
}
