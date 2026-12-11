import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, FileJson, HardDrive } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { PropertyList, PropertyValue } from './property-value';

/**
 * The properties no type-specific panel shows, laid out to be read. The full
 * stored properties are behind "View raw" (the only place JSON is shown).
 * Renders nothing when there is nothing to show.
 */
export function GenericPropertiesPanel({ properties, raw }: {
  /** The properties left after the type's panels claimed theirs */
  properties: Record<string, unknown>;
  /** All public properties, for "View raw" */
  raw?: Record<string, unknown> | null;
}) {
  const { t } = useTranslation('assets');
  const [showRaw, setShowRaw] = useState(false);
  const entries = Object.entries(properties);
  const hasRaw = !!raw && Object.keys(raw).length > 0;
  if (entries.length === 0 && !hasRaw) return null;

  return (
    <Card data-testid="asset-properties-panel">
      <CardHeader className="pb-3">
        <CardTitle className="text-base flex items-center gap-2">
          <FileJson className="h-4 w-4" />
          {t('detail.properties')}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {entries.length > 0
          ? <PropertyList entries={entries} />
          : <p className="text-sm text-muted-foreground">{t('detail.panels.allShownAbove')}</p>}
        {hasRaw && (
          <div>
            <Button
              variant="link" size="sm" className="h-auto p-0 text-xs"
              onClick={() => setShowRaw(!showRaw)}
              aria-expanded={showRaw}
            >
              {showRaw ? t('detail.panels.hideRaw') : t('detail.panels.viewRaw')}
            </Button>
            {showRaw && (
              <pre
                className="mt-2 text-xs bg-muted p-2 rounded-md overflow-auto max-h-96 font-mono"
                data-testid="asset-properties-raw"
              >
                {JSON.stringify(raw, null, 2)}
              </pre>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * The platform's own settings of the object (e.g. Delta table properties),
 * collapsed by default: they are kept, but apart from the business metadata.
 */
export function StoragePropertiesPanel({ storage }: { storage?: Record<string, unknown> | null }) {
  const { t } = useTranslation('assets');
  const [open, setOpen] = useState(false);
  const entries = Object.entries(storage ?? {}).sort(([a], [b]) => a.localeCompare(b));
  if (entries.length === 0) return null;

  return (
    <Card data-testid="asset-storage-properties-panel">
      <Collapsible open={open} onOpenChange={setOpen}>
        <CardHeader className="py-3">
          <CollapsibleTrigger asChild>
            <button type="button" className="flex w-full items-center gap-2 text-left">
              {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
              <HardDrive className="h-4 w-4" />
              <CardTitle className="text-base">{t('detail.panels.storageProperties')}</CardTitle>
              <span className="text-xs text-muted-foreground">({entries.length})</span>
            </button>
          </CollapsibleTrigger>
        </CardHeader>
        <CollapsibleContent>
          <CardContent className="pt-0">
            <p className="mb-3 text-xs text-muted-foreground">{t('detail.panels.storagePropertiesHint')}</p>
            <dl className="grid gap-1.5">
              {entries.map(([key, value]) => (
                <div key={key} className="grid grid-cols-3 gap-2 items-start">
                  {/* Platform setting names are shown as the platform spells them */}
                  <dt className="col-span-1 font-mono text-xs text-muted-foreground break-all">{key}</dt>
                  <dd className="col-span-2 font-mono text-xs break-all">
                    {value !== null && typeof value === 'object'
                      ? <PropertyValue value={value} />
                      : String(value)}
                  </dd>
                </div>
              ))}
            </dl>
          </CardContent>
        </CollapsibleContent>
      </Collapsible>
    </Card>
  );
}
