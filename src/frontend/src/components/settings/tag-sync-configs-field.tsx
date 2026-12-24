import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Info, AlertCircle } from 'lucide-react';
import { TagSyncConfig } from '@/types/workflow-configurations';
import {
  LIFECYCLE_STATUS_MAPPING,
  MATURITY_MAPPING,
  UC_DOMAIN_PRESENCE_MAPPING,
  defaultLifecycleEntry,
  defaultMaturityEntry,
  defaultUcDomainEntry,
  findEntryIndex,
  hasInvalidMaturityThreshold,
  resolveMaturityThresholds,
  supportsLifecycleMapping,
  supportsMaturityMapping,
  supportsUcDomainMapping,
  upsertEntry,
  usesMaturityVariable,
} from './tag-sync-configs';

interface TagSyncConfigsFieldProps {
  value: TagSyncConfig[];
  onChange: (configs: TagSyncConfig[]) => void;
  entityTypes: string[];
}

// Available variables for each entity type
const AVAILABLE_VARIABLES: Record<string, { key: string; description: string }[]> = {
  semantic_assignment: [
    { key: '{LINK.IRI}', description: 'Full IRI of the semantic link' },
    { key: '{LINK.LABEL}', description: 'Label of the semantic link' },
    { key: '{LINK.SLUG}', description: 'Slugified IRI (e.g., "customer")' },
  ],
  data_domain: [
    { key: '{DOMAIN.ID}', description: 'Domain UUID' },
    { key: '{DOMAIN.NAME}', description: 'Domain name' },
  ],
  data_contract: [
    { key: '{CONTRACT.ID}', description: 'Contract UUID' },
    { key: '{CONTRACT.NAME}', description: 'Contract name' },
    { key: '{CONTRACT.VERSION}', description: 'Contract version' },
    { key: '{CONTRACT.STATUS}', description: 'Contract status' },
  ],
  data_product: [
    { key: '{PRODUCT.ID}', description: 'Product UUID' },
    { key: '{PRODUCT.NAME}', description: 'Product name' },
    { key: '{PRODUCT.VERSION}', description: 'Product version' },
    { key: '{PRODUCT.STATUS}', description: 'Product status' },
  ],
  asset: [
    { key: '{ASSET.ID}', description: 'Asset UUID' },
    { key: '{ASSET.TYPE}', description: 'Asset type name' },
    { key: '{ASSET.FQN}', description: 'Unity Catalog name of the table' },
    { key: '{ASSET.MATURITY}', description: 'Maturity level name' },
    { key: '{ASSET.MATURITY_ORDER}', description: 'Maturity level number' },
    {
      key: '{ASSET.MATURITY_AT_LEAST:<order>}',
      description: 'true or false: level number is at least <order>',
    },
  ],
};

const EXAMPLE_VALUES: Record<string, string> = {
  '{LINK.IRI}': 'https://example.com/terms/customer',
  '{LINK.LABEL}': 'Customer',
  '{LINK.SLUG}': 'customer',
  '{DOMAIN.ID}': '123e4567-e89b-12d3-a456-426614174000',
  '{DOMAIN.NAME}': 'sales',
  '{CONTRACT.ID}': '123e4567-e89b-12d3-a456-426614174001',
  '{CONTRACT.NAME}': 'customer_contract',
  '{CONTRACT.VERSION}': '1.0.0',
  '{CONTRACT.STATUS}': 'active',
  '{PRODUCT.ID}': '123e4567-e89b-12d3-a456-426614174002',
  '{PRODUCT.NAME}': 'customer_product',
  '{PRODUCT.VERSION}': '1.0.0',
  '{PRODUCT.STATUS}': 'active',
  '{ASSET.ID}': '123e4567-e89b-12d3-a456-426614174003',
  '{ASSET.TYPE}': 'Table',
  '{ASSET.FQN}': 'main.sales.orders',
  '{ASSET.MATURITY}': '2 stars',
  '{ASSET.MATURITY_ORDER}': '3',
};

/** A format with its variables replaced by example values. */
function renderExample(format: string, entityType: string): string {
  let example = format;
  for (const variable of AVAILABLE_VARIABLES[entityType] || []) {
    example = example.replace(variable.key, EXAMPLE_VALUES[variable.key] || '?');
  }
  if (entityType === 'asset') {
    // The example asset is at level 3, so {ASSET.MATURITY_AT_LEAST:n} shows true for n <= 3
    example = resolveMaturityThresholds(example, Number(EXAMPLE_VALUES['{ASSET.MATURITY_ORDER}']));
  }
  return example;
}

// UC tag key validation
const INVALID_TAG_CHARS = [',', '.', ':', '-', '/', '`', '='];

function validateTagKey(key: string, t: TFunction): string | null {
  if (!key.trim()) {
    return t('settings:tags.syncConfigs.errors.empty');
  }
  if (key !== key.trim()) {
    return t('settings:tags.syncConfigs.errors.spaces');
  }
  for (const char of INVALID_TAG_CHARS) {
    if (key.includes(char)) {
      return t('settings:tags.syncConfigs.errors.invalidChar', { char });
    }
  }
  return null;
}

export default function TagSyncConfigsField({ value, onChange, entityTypes }: TagSyncConfigsFieldProps) {
  const { t } = useTranslation(['settings', 'common']);
  const [activeTab, setActiveTab] = useState<string>(entityTypes[0] || 'semantic_assignment');

  // User-facing descriptions for the available template variables
  const variableDescriptions: Record<string, string> = {
    '{LINK.IRI}': t('settings:tags.syncConfigs.variables.linkIri'),
    '{LINK.LABEL}': t('settings:tags.syncConfigs.variables.linkLabel'),
    '{LINK.SLUG}': t('settings:tags.syncConfigs.variables.linkSlug'),
    '{DOMAIN.ID}': t('settings:tags.syncConfigs.variables.domainId'),
    '{DOMAIN.NAME}': t('settings:tags.syncConfigs.variables.domainName'),
    '{CONTRACT.ID}': t('settings:tags.syncConfigs.variables.contractId'),
    '{CONTRACT.NAME}': t('settings:tags.syncConfigs.variables.contractName'),
    '{CONTRACT.VERSION}': t('settings:tags.syncConfigs.variables.contractVersion'),
    '{CONTRACT.STATUS}': t('settings:tags.syncConfigs.variables.contractStatus'),
    '{PRODUCT.ID}': t('settings:tags.syncConfigs.variables.productId'),
    '{PRODUCT.NAME}': t('settings:tags.syncConfigs.variables.productName'),
    '{PRODUCT.VERSION}': t('settings:tags.syncConfigs.variables.productVersion'),
    '{PRODUCT.STATUS}': t('settings:tags.syncConfigs.variables.productStatus'),
    '{ASSET.ID}': t('settings:tags.syncConfigs.assetVariables.assetId'),
    '{ASSET.TYPE}': t('settings:tags.syncConfigs.assetVariables.assetType'),
    '{ASSET.FQN}': t('settings:tags.syncConfigs.assetVariables.assetFqn'),
    '{ASSET.MATURITY}': t('settings:tags.syncConfigs.assetVariables.assetMaturity'),
    '{ASSET.MATURITY_ORDER}': t('settings:tags.syncConfigs.assetVariables.assetMaturityOrder'),
    '{ASSET.MATURITY_AT_LEAST:<order>}': t('settings:tags.syncConfigs.maturityThreshold.variable'),
  };

  // Ensure we have a config for each entity type (the first entry without a mapping id)
  const getConfigForType = (entityType: string): TagSyncConfig => {
    const existing = value[findEntryIndex(value, entityType)];
    if (existing) return existing;

    // Return default config based on entity type
    const defaults: Record<string, { key: string; value: string }> = {
      semantic_assignment: {
        key: 'ontos_semantic_{LINK.SLUG}',
        value: '{LINK.IRI}',
      },
      data_domain: {
        key: 'ontos_data_domain_name',
        value: '{DOMAIN.NAME}',
      },
      data_contract: {
        key: 'ontos_contract_name',
        value: '{CONTRACT.NAME}',
      },
      data_product: {
        key: 'ontos_product_name',
        value: '{PRODUCT.NAME}',
      },
      asset: {
        key: 'ontos_asset_type',
        value: '{ASSET.TYPE}',
      },
    };

    const def = defaults[entityType] || { key: '', value: '' };
    return {
      entity_type: entityType as TagSyncConfig['entity_type'],
      enabled: true,
      tag_key_format: def.key,
      tag_value_format: def.value,
    };
  };

  const updateConfig = (entityType: string, updates: Partial<TagSyncConfig>) => {
    const index = findEntryIndex(value, entityType);
    onChange(upsertEntry(value, index, getConfigForType(entityType), updates));
  };

  // The lifecycle status entry of a product or contract (mapping 'lifecycle_status')
  const getLifecycleConfig = (entityType: string): TagSyncConfig =>
    value[findEntryIndex(value, entityType, LIFECYCLE_STATUS_MAPPING)]
    ?? defaultLifecycleEntry(entityType);

  const updateLifecycleConfig = (entityType: string, updates: Partial<TagSyncConfig>) => {
    const index = findEntryIndex(value, entityType, LIFECYCLE_STATUS_MAPPING);
    onChange(upsertEntry(value, index, defaultLifecycleEntry(entityType), updates));
  };

  // Render example tag key with current format
  const renderExampleKey = (config: TagSyncConfig): string =>
    renderExample(config.tag_key_format, config.entity_type);

  // The maturity level entry of an asset (mapping 'maturity')
  const getMaturityConfig = (): TagSyncConfig =>
    value[findEntryIndex(value, 'asset', MATURITY_MAPPING)] ?? defaultMaturityEntry();

  const updateMaturityConfig = (updates: Partial<TagSyncConfig>) => {
    const index = findEntryIndex(value, 'asset', MATURITY_MAPPING);
    onChange(upsertEntry(value, index, defaultMaturityEntry(), updates));
  };

  // The Unity Catalog domain presence entry of a data domain (mapping 'uc_domain_presence')
  const getUcDomainConfig = (): TagSyncConfig =>
    value[findEntryIndex(value, 'data_domain', UC_DOMAIN_PRESENCE_MAPPING)]
    ?? defaultUcDomainEntry();

  const updateUcDomainConfig = (updates: Partial<TagSyncConfig>) => {
    const index = findEntryIndex(value, 'data_domain', UC_DOMAIN_PRESENCE_MAPPING);
    onChange(upsertEntry(value, index, defaultUcDomainEntry(), updates));
  };

  const formatEntityTypeName = (type: string): string => {
    return type.split('_').map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(' ');
  };

  return (
    <div className="space-y-4">
      <Alert>
        <Info className="h-4 w-4" />
        <AlertDescription>
          {t('settings:tags.syncConfigs.introBefore')}{' '}
          <code className="text-xs bg-muted px-1 py-0.5 rounded">{'{'} {'}'}</code>{' '}
          {t('settings:tags.syncConfigs.introAfter')}
        </AlertDescription>
      </Alert>

      <Alert variant="destructive" className="bg-yellow-50 dark:bg-yellow-950 border-yellow-200 dark:border-yellow-800">
        <AlertCircle className="h-4 w-4 text-yellow-600 dark:text-yellow-400" />
        <AlertDescription className="text-yellow-800 dark:text-yellow-200">
          {t('settings:tags.syncConfigs.invalidCharsBefore')} <code className="text-xs bg-yellow-100 dark:bg-yellow-900 px-1 py-0.5 rounded">
            {INVALID_TAG_CHARS.join(' ')}
          </code> {t('settings:tags.syncConfigs.invalidCharsAfter')}
        </AlertDescription>
      </Alert>

      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList className="grid w-full" style={{ gridTemplateColumns: `repeat(${entityTypes.length}, 1fr)` }}>
          {entityTypes.map(type => (
            <TabsTrigger key={type} value={type} className="text-xs">
              {formatEntityTypeName(type)}
            </TabsTrigger>
          ))}
        </TabsList>

        {entityTypes.map(entityType => {
          const config = getConfigForType(entityType);
          const variables = AVAILABLE_VARIABLES[entityType] || [];
          const keyValidation = config.tag_key_format ? validateTagKey(renderExampleKey(config), t) : null;

          return (
            <TabsContent key={entityType} value={entityType}>
              <Card>
                <CardHeader>
                  <CardTitle className="flex items-center justify-between">
                    <span>{formatEntityTypeName(entityType)}</span>
                    <div className="flex items-center gap-2">
                      <Label htmlFor={`${entityType}-enabled`}>{t('settings:tags.enable')}</Label>
                      <Switch
                        id={`${entityType}-enabled`}
                        checked={config.enabled}
                        onCheckedChange={(enabled) => updateConfig(entityType, { enabled })}
                      />
                    </div>
                  </CardTitle>
                  <CardDescription>
                    {t('settings:tags.syncConfigs.cardDescription', { type: formatEntityTypeName(entityType).toLowerCase() })}
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-4">
                  {/* Available Variables */}
                  <div className="space-y-2">
                    <Label className="text-sm font-medium">{t('settings:tags.syncConfigs.availableVariables')}</Label>
                    <div className="flex flex-wrap gap-2">
                      {variables.map(variable => (
                        <Badge key={variable.key} variant="secondary" className="text-xs font-mono">
                          {variable.key}
                        </Badge>
                      ))}
                    </div>
                    <div className="text-xs text-muted-foreground space-y-1">
                      {variables.map(variable => (
                        <div key={variable.key}>
                          <code className="bg-muted px-1 py-0.5 rounded">{variable.key}</code> - {variableDescriptions[variable.key] ?? variable.description}
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Tag Key Format */}
                  <div className="space-y-2">
                    <Label htmlFor={`${entityType}-key-format`}>
                      {t('settings:tags.syncConfigs.keyFormatLabel')}
                      <span className="text-red-500 ml-1">*</span>
                    </Label>
                    <Input
                      id={`${entityType}-key-format`}
                      value={config.tag_key_format}
                      onChange={(e) => updateConfig(entityType, { tag_key_format: e.target.value })}
                      placeholder={t('settings:tags.syncConfigs.keyFormatPlaceholder')}
                      className="font-mono text-sm"
                      disabled={!config.enabled}
                    />
                    {config.enabled && config.tag_key_format && (
                      <div className="text-xs space-y-1">
                        <div className="text-muted-foreground">
                          {t('settings:tags.syncConfigs.example')} <code className="bg-muted px-1 py-0.5 rounded">{renderExampleKey(config)}</code>
                        </div>
                        {keyValidation && (
                          <div className="text-red-500 flex items-center gap-1">
                            <AlertCircle className="h-3 w-3" />
                            {keyValidation}
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Tag Value Format */}
                  <div className="space-y-2">
                    <Label htmlFor={`${entityType}-value-format`}>
                      {t('settings:tags.syncConfigs.valueFormatLabel')}
                      <span className="text-red-500 ml-1">*</span>
                    </Label>
                    <Input
                      id={`${entityType}-value-format`}
                      value={config.tag_value_format}
                      onChange={(e) => updateConfig(entityType, { tag_value_format: e.target.value })}
                      placeholder={t('settings:tags.syncConfigs.valueFormatPlaceholder')}
                      className="font-mono text-sm"
                      disabled={!config.enabled}
                    />
                    <p className="text-xs text-muted-foreground">
                      {t('settings:tags.syncConfigs.valueFormatHelp')}
                    </p>
                  </div>
                </CardContent>
              </Card>
              {supportsLifecycleMapping(entityType) && (
                <LifecycleStatusCard
                  entityType={entityType}
                  config={getLifecycleConfig(entityType)}
                  onChange={(updates) => updateLifecycleConfig(entityType, updates)}
                />
              )}
              {supportsUcDomainMapping(entityType) && (
                <UcDomainTagCard config={getUcDomainConfig()} onChange={updateUcDomainConfig} />
              )}
              {supportsMaturityMapping(entityType) && (
                <MaturityTagCard config={getMaturityConfig()} onChange={updateMaturityConfig} />
              )}
            </TabsContent>
          );
        })}
      </Tabs>
    </div>
  );
}

interface LifecycleStatusCardProps {
  entityType: string;
  config: TagSyncConfig;
  onChange: (updates: Partial<TagSyncConfig>) => void;
}

// The tag value is fixed to the status variable: only the key and the switch are edited.
function LifecycleStatusCard({ entityType, config, onChange }: LifecycleStatusCardProps) {
  const { t } = useTranslation(['settings']);
  const keyError = config.enabled ? validateTagKey(config.tag_key_format, t) : null;
  const description = entityType === 'data_product'
    ? t('settings:tags.syncConfigs.lifecycle.descriptionProduct')
    : t('settings:tags.syncConfigs.lifecycle.descriptionContract');

  return (
    <Card className="mt-4" data-testid={`${entityType}-lifecycle-card`}>
      <CardHeader>
        <CardTitle className="flex items-center justify-between">
          <span>{t('settings:tags.syncConfigs.lifecycle.title')}</span>
          <div className="flex items-center gap-2">
            <Label htmlFor={`${entityType}-lifecycle-enabled`}>{t('settings:tags.enable')}</Label>
            <Switch
              id={`${entityType}-lifecycle-enabled`}
              checked={config.enabled}
              onCheckedChange={(enabled) => onChange({ enabled })}
            />
          </div>
        </CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor={`${entityType}-lifecycle-key-format`}>
            {t('settings:tags.syncConfigs.keyFormatLabel')}
            <span className="text-red-500 ml-1">*</span>
          </Label>
          <Input
            id={`${entityType}-lifecycle-key-format`}
            value={config.tag_key_format}
            onChange={(e) => onChange({ tag_key_format: e.target.value })}
            className="font-mono text-sm"
            disabled={!config.enabled}
          />
          {keyError && (
            <div className="text-xs text-red-500 flex items-center gap-1">
              <AlertCircle className="h-3 w-3" />
              {keyError}
            </div>
          )}
        </div>
        <div className="space-y-1 text-xs text-muted-foreground">
          <div>
            {t('settings:tags.syncConfigs.lifecycle.valueLabel')}{' '}
            <code className="bg-muted px-1 py-0.5 rounded">{config.tag_value_format}</code>
          </div>
          <div>{t('settings:tags.syncConfigs.lifecycle.sharedKeyHint')}</div>
        </div>
      </CardContent>
    </Card>
  );
}

interface MaturityTagCardProps {
  config: TagSyncConfig;
  onChange: (updates: Partial<TagSyncConfig>) => void;
}

// The maturity level of a table or view asset, as a table tag. Key and value are edited;
// the value has to use a maturity variable.
function MaturityTagCard({ config, onChange }: MaturityTagCardProps) {
  const { t } = useTranslation(['settings']);
  const keyError = config.enabled
    ? validateTagKey(renderExample(config.tag_key_format, 'asset'), t)
    : null;
  const usesMaturity = usesMaturityVariable(config.tag_value_format)
    || usesMaturityVariable(config.tag_key_format);
  const badThreshold = hasInvalidMaturityThreshold(config.tag_value_format)
    || hasInvalidMaturityThreshold(config.tag_key_format);
  let valueError: string | null = null;
  if (config.enabled && !usesMaturity) {
    valueError = t('settings:tags.syncConfigs.maturity.valueNeedsVariable');
  } else if (config.enabled && badThreshold) {
    valueError = t('settings:tags.syncConfigs.maturityThreshold.invalid');
  }

  return (
    <Card className="mt-4" data-testid="asset-maturity-card">
      <CardHeader>
        <CardTitle className="flex items-center justify-between">
          <span>{t('settings:tags.syncConfigs.maturity.title')}</span>
          <div className="flex items-center gap-2">
            <Label htmlFor="asset-maturity-enabled">{t('settings:tags.enable')}</Label>
            <Switch
              id="asset-maturity-enabled"
              checked={config.enabled}
              onCheckedChange={(enabled) => onChange({ enabled })}
            />
          </div>
        </CardTitle>
        <CardDescription>{t('settings:tags.syncConfigs.maturity.description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor="asset-maturity-key-format">
            {t('settings:tags.syncConfigs.keyFormatLabel')}
            <span className="text-red-500 ml-1">*</span>
          </Label>
          <Input
            id="asset-maturity-key-format"
            value={config.tag_key_format}
            onChange={(e) => onChange({ tag_key_format: e.target.value })}
            className="font-mono text-sm"
            disabled={!config.enabled}
          />
          {keyError && (
            <div className="text-xs text-red-500 flex items-center gap-1">
              <AlertCircle className="h-3 w-3" />
              {keyError}
            </div>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor="asset-maturity-value-format">
            {t('settings:tags.syncConfigs.valueFormatLabel')}
            <span className="text-red-500 ml-1">*</span>
          </Label>
          <Input
            id="asset-maturity-value-format"
            value={config.tag_value_format}
            onChange={(e) => onChange({ tag_value_format: e.target.value })}
            className="font-mono text-sm"
            disabled={!config.enabled}
          />
          {config.enabled && !valueError && (
            <div className="text-xs text-muted-foreground">
              {t('settings:tags.syncConfigs.example')}{' '}
              <code className="bg-muted px-1 py-0.5 rounded">
                {renderExample(config.tag_key_format, 'asset')}
                {' = '}
                {renderExample(config.tag_value_format, 'asset')}
              </code>
            </div>
          )}
          {valueError && (
            <div className="text-xs text-red-500 flex items-center gap-1">
              <AlertCircle className="h-3 w-3" />
              {valueError}
            </div>
          )}
        </div>
        <div className="space-y-1 text-xs text-muted-foreground">
          <div>{t('settings:tags.syncConfigs.maturity.tablesOnlyHint')}</div>
          <div>{t('settings:tags.syncConfigs.maturity.prefixHint')}</div>
        </div>
      </CardContent>
    </Card>
  );
}

interface UcDomainTagCardProps {
  config: TagSyncConfig;
  onChange: (updates: Partial<TagSyncConfig>) => void;
}

// Only the switch is edited: the key is the domain name and the tag has no value.
function UcDomainTagCard({ config, onChange }: UcDomainTagCardProps) {
  const { t } = useTranslation(['settings']);

  return (
    <Card className="mt-4" data-testid="data-domain-uc-domain-card">
      <CardHeader>
        <CardTitle className="flex items-center justify-between">
          <span>{t('settings:tags.syncConfigs.ucDomain.title')}</span>
          <div className="flex items-center gap-2">
            <Label htmlFor="data-domain-uc-domain-enabled">{t('settings:tags.enable')}</Label>
            <Switch
              id="data-domain-uc-domain-enabled"
              checked={config.enabled}
              onCheckedChange={(enabled) => onChange({ enabled })}
            />
          </div>
        </CardTitle>
        <CardDescription>{t('settings:tags.syncConfigs.ucDomain.description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-1 text-xs text-muted-foreground">
        <div>{t('settings:tags.syncConfigs.ucDomain.invalidNameHint')}</div>
        <div>{t('settings:tags.syncConfigs.ucDomain.tablesOnlyHint')}</div>
      </CardContent>
    </Card>
  );
}
