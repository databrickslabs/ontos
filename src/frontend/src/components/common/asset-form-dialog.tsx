import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useForm } from 'react-hook-form';


import { Button } from '@/components/ui/button';
import {
  Dialog, DialogContent, DialogDescription, DialogFooter,
  DialogHeader, DialogTitle,
} from '@/components/ui/dialog';
import {
  Form, FormControl, FormField, FormItem, FormLabel, FormMessage, FormDescription,
} from '@/components/ui/form';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';
import { Checkbox } from '@/components/ui/checkbox';
import { Separator } from '@/components/ui/separator';
import DomainMultiSelector from '@/components/ui/domain-multi-selector';
import TagSelector, { TagSelection, toTagSelections } from '@/components/ui/tag-selector';
import { tagsForCreate, tagsForUpdate } from '@/lib/tag-payload';
import { AssetRead, AssetCreate, AssetUpdate, AssetUpdateResult, AssetTypeRead } from '@/types/asset';
import { descriptionSyncText } from '@/components/assets/description-sync-notice';
import { EntityFieldDefinition, EntityTypeSchema } from '@/types/ontology-schema';
import { useTranslation } from 'react-i18next';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { assetSaveErrorText } from '@/lib/asset-type-error';
import { fieldsFromAssetType } from '@/lib/asset-type-fields';
import { useFormatLabel } from '@/lib/format-label';
import { SkeletonLine } from '@/components/common/list-view-skeleton';
import { editedProperties, newAssetProperties } from './asset-form-properties';
import { ActionSpinner } from '@/components/ui/action-spinner';
import { useStatusOptions } from '@/hooks/use-lifecycle-stage-groups';
import LifecycleGroupPicker from '@/components/lifecycle/lifecycle-group-picker';
import { stageLabel } from '@/lib/lifecycle-stages';

interface AssetFormDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  onSuccess: (asset: AssetRead) => void;
  assetTypeId: string;
  assetTypeName: string;
  /** IRI for the ontology type, e.g. "http://ontos.app/ontology#Dataset" */
  assetTypeIri?: string | null;
  /** Existing asset for edit mode */
  asset?: AssetRead | null;
}

const GROUP_LABEL_KEYS: Record<string, string> = {
  basic: 'assetForm.groups.basic',
  governance: 'assetForm.groups.governance',
  technical: 'assetForm.groups.technical',
  security: 'assetForm.groups.security',
};

function groupAndSortFields(fields: EntityFieldDefinition[]): [string, EntityFieldDefinition[]][] {
  const groups: Record<string, EntityFieldDefinition[]> = {};
  for (const f of fields) {
    const g = f.field_group || 'basic';
    if (!groups[g]) groups[g] = [];
    groups[g].push(f);
  }
  for (const g of Object.values(groups)) {
    g.sort((a, b) => a.field_order - b.field_order);
  }
  const groupOrder = ['basic', 'governance', 'technical', 'security'];
  return Object.entries(groups).sort(([a], [b]) => {
    const ai = groupOrder.indexOf(a);
    const bi = groupOrder.indexOf(b);
    return (ai === -1 ? 99 : ai) - (bi === -1 ? 99 : bi);
  });
}

/** Fields handled by top-level AssetCreate/AssetUpdate (not stored in properties) */
const TOP_LEVEL_FIELDS = new Set(['name', 'description', 'status', 'version']);

/** System-managed fields that are not user-editable in create/edit forms */
const SYSTEM_FIELDS = new Set([
  'entityId', 'createdAt', 'createdBy', 'updatedAt', 'updatedBy',
  'publishedAt', 'publishedBy', 'certifiedAt', 'certifiedBy',
  'certificationExpiresAt', 'promotedAt', 'promotedBy', 'promotionType',
  'lifecycle', 'sourceConceptIri', 'sourceCollectionIri', 'reviewRequestId',
  'physicalName', 'displayTitle',
]);

export function AssetFormDialog({
  isOpen, onOpenChange, onSuccess,
  assetTypeId, assetTypeName, assetTypeIri, asset,
}: AssetFormDialogProps) {
  // Ontology fields, or for an archived type (no IRI) the schema kept on the asset type
  const [schema, setSchema] = useState<Pick<EntityTypeSchema, 'fields'> | null>(null);
  const [schemaLoading, setSchemaLoading] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const { get: apiGet, post: apiPost, put: apiPut } = useApi();
  const { toast } = useToast();
  const { t, i18n } = useTranslation('common');
  const isEdit = !!asset;

  const form = useForm<Record<string, any>>({
    defaultValues: {},
  });
  // The values the form opened with, to send only the properties the user edited
  const openedWith = useRef<Record<string, any>>({});
  // The asset's stored properties, shown in the form (and the values an edit is
  // compared with). A list row (Asset Explorer) carries none, so they are read from
  // the asset; undefined until known.
  const [storedProperties, setStoredProperties] = useState<
    Record<string, any> | null | undefined
  >(undefined);
  // 'loading' keeps the form closed (a late read would reset it); 'failed' blocks Save
  const [propertiesRead, setPropertiesRead] = useState<'ready' | 'loading' | 'failed'>('ready');

  useEffect(() => {
    if (!isOpen || !asset) {
      setStoredProperties(undefined);
      setPropertiesRead('ready');
      return;
    }
    if (asset.properties !== undefined) {
      setStoredProperties(asset.properties);
      setPropertiesRead('ready');
      return;
    }
    let cancelled = false;
    setStoredProperties(undefined);
    setPropertiesRead('loading');
    apiGet<AssetRead>(`/api/assets/${asset.id}`).then((response) => {
      if (cancelled) return;
      if (!response.error && response.data) {
        setStoredProperties(response.data.properties ?? null);
        setPropertiesRead('ready');
      } else {
        setPropertiesRead('failed');
      }
    });
    return () => { cancelled = true; };
  }, [isOpen, asset, apiGet]);
  // The lifecycle stage group of a new asset; the status picker offers its
  // stages (new asset) or the asset's current stage and allowed next ones
  const [groupId, setGroupId] = useState<string | null>(null);
  const statusOptions = useStatusOptions('asset', {
    entityId: isEdit ? asset?.id : null, groupId: isEdit ? null : groupId, enabled: isOpen,
    currentStatus: isEdit ? asset?.status : null,
  });
  const initialKey = statusOptions.initial?.key;
  // A new asset starts in the default group; only when the dialog opens, so a
  // group picked before the type's schema loads is kept
  useEffect(() => {
    if (isOpen && !isEdit) setGroupId(null);
  }, [isOpen, isEdit]);
  useEffect(() => {
    if (isOpen && !isEdit && initialKey) form.setValue('status', initialKey);
  }, [isOpen, isEdit, initialKey, groupId, form]);

  const fetchSchema = useCallback(async () => {
    if (!assetTypeIri) return;
    setSchemaLoading(true);
    try {
      const response = await apiGet<EntityTypeSchema>(
        `/api/ontology/entity-types/schema?type_iri=${encodeURIComponent(assetTypeIri)}&lang=${encodeURIComponent(i18n.language)}`
      );
      if (response.error) throw new Error(response.error);
      setSchema(response.data ?? null);
    } catch {
      setSchema(null);
    } finally {
      setSchemaLoading(false);
    }
  }, [assetTypeIri, apiGet, i18n.language]);

  // Archived types (#970) have no ontology IRI: edit reads the schema the type row kept.
  // Create has no fields for them, and the backend refuses new assets of a retired type.
  const fetchPreservedSchema = useCallback(async () => {
    setSchemaLoading(true);
    try {
      const response = await apiGet<AssetTypeRead>(`/api/asset-types/${assetTypeId}`);
      if (response.error) throw new Error(response.error);
      // Only an archived type keeps a schema for edit; other IRI-less types show no fields
      const retired = response.data?.status === 'retired';
      setSchema(retired && response.data ? { fields: fieldsFromAssetType(response.data) } : null);
    } catch {
      setSchema(null);
    } finally {
      setSchemaLoading(false);
    }
  }, [assetTypeId, apiGet]);

  useEffect(() => {
    if (!isOpen) return;
    if (assetTypeIri) {
      fetchSchema();
    } else if (isEdit) {
      fetchPreservedSchema();
    } else {
      setSchema(null);
    }
  }, [isOpen, assetTypeIri, isEdit, fetchSchema, fetchPreservedSchema]);

  useEffect(() => {
    if (!isOpen) return;
    const defaults: Record<string, any> = {};
    if (isEdit && asset) {
      defaults.name = asset.name || '';
      defaults.description = asset.description || '';
      defaults.status = asset.status || 'draft';
      defaults.platform = asset.platform || '';
      defaults.location = asset.location || '';
      defaults.domain_ids = (asset.domains && asset.domains.length > 0)
        ? asset.domains.map(d => d.domain_id)
        : (asset.domain_id ? [asset.domain_id] : []);
      defaults.primary_domain_id = asset.primary_domain_id
        ?? asset.domains?.find(d => d.is_primary)?.domain_id
        ?? asset.domain_id ?? null;
      defaults.tags = toTagSelections(asset.tags || []);
      const props = storedProperties || {};
      if (schema?.fields) {
        for (const f of schema.fields) {
          if (TOP_LEVEL_FIELDS.has(f.name) || SYSTEM_FIELDS.has(f.name)) continue;
          defaults[`prop_${f.name}`] = props[f.name] ?? (f.field_type === 'boolean' ? false : '');
        }
      }
    } else {
      defaults.name = '';
      defaults.description = '';
      defaults.status = initialKey || 'draft';
      defaults.platform = '';
      defaults.location = '';
      defaults.domain_ids = [];
      defaults.primary_domain_id = null;
      defaults.tags = [];
      if (schema?.fields) {
        for (const f of schema.fields) {
          if (TOP_LEVEL_FIELDS.has(f.name) || SYSTEM_FIELDS.has(f.name)) continue;
          defaults[`prop_${f.name}`] = f.field_type === 'boolean' ? false : '';
        }
      }
    }
    openedWith.current = defaults;
    form.reset(defaults);
  }, [isOpen, schema, isEdit, asset, storedProperties]);

  const groupedFields = useMemo(() => {
    if (!schema?.fields) return [];
    const propertyFields = schema.fields.filter(
      f => !TOP_LEVEL_FIELDS.has(f.name) && !SYSTEM_FIELDS.has(f.name)
    );
    return groupAndSortFields(propertyFields);
  }, [schema]);

  const onSubmit = async (values: Record<string, any>) => {
    setIsSubmitting(true);
    try {
      // On edit, send only the properties the user changed: the server merges them
      // into the stored ones (the form shows only the ontology fields)
      if (isEdit && asset) {
        const properties = editedProperties(values, openedWith.current);
        const payload: AssetUpdate = {
          name: values.name || null,
          description: values.description || null,
          status: values.status || null,
          platform: values.platform || null,
          location: values.location || null,
          domain_ids: values.domain_ids || [],
          primary_domain_id: values.primary_domain_id ?? null,
          // Only a changed selection is sent ([] removes every tag, #1435)
          tags: tagsForUpdate((values.tags || []) as TagSelection[], toTagSelections(asset.tags || [])),
          // Left out when no property changed: the stored ones are kept
          ...(properties === undefined ? {} : { properties, properties_mode: 'merge' as const }),
        };
        const response = await apiPut<AssetUpdateResult>(`/api/assets/${asset.id}`, payload);
        if (response.error) throw new Error(assetSaveErrorText(response, t));
        // Saved, but e.g. the description could not be written to Unity Catalog
        const warnings = response.data?.warnings ?? [];
        if (warnings.length > 0) {
          toast({
            title: t('assets:descriptionSync.warningTitle', 'Saved in Ontos, not in Unity Catalog'),
            description: warnings.map((w) => descriptionSyncText(t, w)).join(' '),
          });
        } else {
          toast({ title: t('common:assetForm.updatedToast', { name: assetTypeName }) });
        }
        onSuccess(response.data!);
      } else {
        const properties = newAssetProperties(values);
        const payload: AssetCreate = {
          name: values.name,
          description: values.description || null,
          asset_type_id: assetTypeId,
          status: values.status || 'draft',
          ...(groupId ? { lifecycle_stage_group_id: groupId } : {}),
          platform: values.platform || null,
          location: values.location || null,
          domain_ids: values.domain_ids || [],
          primary_domain_id: values.primary_domain_id ?? null,
          tags: tagsForCreate((values.tags || []) as TagSelection[]),
          properties: Object.keys(properties).length > 0 ? properties : null,
        };
        const response = await apiPost<AssetUpdateResult>('/api/assets', payload);
        if (response.error) throw new Error(assetSaveErrorText(response, t));
        // Created, but e.g. the description could not be written to Unity Catalog
        const warnings = response.data?.warnings ?? [];
        if (warnings.length > 0) {
          toast({
            title: t('assets:descriptionSync.warningTitle', 'Saved in Ontos, not in Unity Catalog'),
            description: warnings.map((w) => descriptionSyncText(t, w)).join(' '),
          });
        } else {
          toast({ title: t('common:assetForm.createdToast', { name: assetTypeName }) });
        }
        onSuccess(response.data!);
      }
      onOpenChange(false);
    } catch (err: any) {
      toast({ variant: 'destructive', title: t('common:toast.error'), description: err.message });
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{isEdit ? t('common:assetForm.editTitle', { name: assetTypeName }) : t('common:assetForm.createTitle', { name: assetTypeName })}</DialogTitle>
          <DialogDescription>
            {isEdit
              ? t('common:assetForm.editDescription', { name: assetTypeName.toLowerCase() })
              : t('common:assetForm.createDescription', { name: assetTypeName.toLowerCase() })}
          </DialogDescription>
        </DialogHeader>

        {/* Always mounted, so screen readers announce the loading text */}
        <div role="status" aria-live="polite" className="sr-only">
          {(schemaLoading || propertiesRead === 'loading') && t('common:assetForm.loadingSchema')}
        </div>
        {schemaLoading || propertiesRead === 'loading' ? (
          <div className="space-y-4" aria-hidden="true">
            {[0, 1, 2].map((i) => (
              <div key={i} className="space-y-2">
                <SkeletonLine height="h-4" width="w-24" />
                <SkeletonLine height="h-9" width="w-full" />
              </div>
            ))}
          </div>
        ) : (
          <Form {...form}>
            <form onSubmit={form.handleSubmit(onSubmit)} className="space-y-6">
              {/* Core fields always shown */}
              <div className="space-y-4">
                <FormField
                  control={form.control}
                  name="name"
                  rules={{ required: t('common:assetForm.nameRequired'), minLength: { value: 2, message: t('common:assetForm.nameMinLength') } }}
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>{t('common:assetForm.nameLabel')}</FormLabel>
                      <FormControl>
                        <Input placeholder={t('common:assetForm.namePlaceholder', { name: assetTypeName.toLowerCase() })} {...field} />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                <FormField
                  control={form.control}
                  name="description"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>{t('common:assetForm.descriptionLabel')}</FormLabel>
                      <FormControl>
                        <Textarea
                          placeholder={t('common:assetForm.descriptionPlaceholder')}
                          className="min-h-[80px]"
                          {...field}
                        />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                {!isEdit && (
                  <LifecycleGroupPicker
                    groups={statusOptions.groups}
                    value={groupId}
                    onChange={setGroupId}
                    id="asset-lifecycle-group"
                  />
                )}
                <div className="grid grid-cols-2 gap-4">
                  <FormField
                    control={form.control}
                    name="status"
                    rules={{ required: t('common:assetForm.statusRequired') }}
                    render={({ field }) => (
                      <FormItem>
                        <FormLabel>{t('common:assetForm.statusLabel')}</FormLabel>
                        <Select onValueChange={field.onChange} value={field.value}>
                          <FormControl>
                            <SelectTrigger>
                              <SelectValue placeholder={t('common:assetForm.statusPlaceholder')} />
                            </SelectTrigger>
                          </FormControl>
                          <SelectContent>
                            {statusOptions.options.map((stage) => (
                              <SelectItem key={stage.key} value={stage.key}>
                                {stageLabel(stage, t)}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                        <FormMessage />
                      </FormItem>
                    )}
                  />
                  <FormField
                    control={form.control}
                    name="platform"
                    render={({ field }) => (
                      <FormItem>
                        <FormLabel>{t('common:assetForm.platformLabel')}</FormLabel>
                        <FormControl>
                          <Input placeholder={t('common:assetForm.platformPlaceholder')} {...field} />
                        </FormControl>
                        <FormMessage />
                      </FormItem>
                    )}
                  />
                </div>
                <FormField
                  control={form.control}
                  name="location"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>{t('common:assetForm.locationLabel')}</FormLabel>
                      <FormControl>
                        <Input placeholder={t('common:assetForm.locationPlaceholder')} {...field} />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                <FormField
                  control={form.control}
                  name="domain_ids"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>{t('common:assetForm.domainsLabel')}</FormLabel>
                      <FormControl>
                        <DomainMultiSelector
                          value={field.value || []}
                          primaryDomainId={form.watch('primary_domain_id')}
                          onChange={(domainIds, primaryDomainId) => {
                            field.onChange(domainIds);
                            form.setValue('primary_domain_id', primaryDomainId);
                          }}
                          placeholder={t('common:assetForm.domainsPlaceholder')}
                        />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                <FormField
                  control={form.control}
                  name="tags"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>{t('common:labels.tags')}</FormLabel>
                      <FormControl>
                        <TagSelector
                          value={(field.value || []) as TagSelection[]}
                          onChange={field.onChange}
                        />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
              </div>

              {/* Ontology-driven property fields, grouped */}
              {groupedFields.map(([group, fields]) => (
                <div key={group}>
                  <Separator className="my-4" />
                  <h4 className="text-sm font-semibold text-muted-foreground mb-3">
                    {GROUP_LABEL_KEYS[group] ? t(`common:${GROUP_LABEL_KEYS[group]}`) : group.charAt(0).toUpperCase() + group.slice(1)}
                  </h4>
                  <div className="space-y-4">
                    {fields.map((f) => (
                      <DynamicFormField key={f.name} field={f} form={form} />
                    ))}
                  </div>
                </div>
              ))}

              {propertiesRead === 'failed' && (
                <p role="alert" className="text-sm text-destructive">
                  {t('common:assetFormStoredProperties.loadError')}
                </p>
              )}
              <DialogFooter>
                <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                  {t('common:actions.cancel')}
                </Button>
                <Button type="submit" disabled={isSubmitting || propertiesRead !== 'ready'}>
                  {isSubmitting && <ActionSpinner className="mr-2" />}
                  {isEdit ? t('common:actions.saveChanges') : t('common:assetForm.createTitle', { name: assetTypeName })}
                </Button>
              </DialogFooter>
            </form>
          </Form>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** Ontology properties that hold the same path as the asset's Location field */
const LOCATION_PROPERTIES = new Set(['physicalPath']);

const isBlank = (value: unknown) =>
  value === undefined || value === null || String(value).trim() === '';

function DynamicFormField({ field: f, form }: { field: EntityFieldDefinition; form: any }) {
  const { t } = useTranslation('common');
  const formatLabel = useFormatLabel();
  const fieldName = `prop_${f.name}`;
  const label = formatLabel(f.label);
  const requiredMessage = t('common:assetForm.fieldRequired', { label });
  // A required path property is satisfied by the Location field, which holds the same path
  const requiredRules = !f.is_required
    ? undefined
    : LOCATION_PROPERTIES.has(f.name)
      ? {
          validate: (value: unknown) =>
            !isBlank(value) || !isBlank(form.getValues('location')) || requiredMessage,
        }
      : { required: requiredMessage };

  if (f.field_type === 'select' && f.select_options) {
    return (
      <FormField
        control={form.control}
        name={fieldName}
        rules={requiredRules}
        render={({ field }) => (
          <FormItem>
            <FormLabel>{label}{f.is_required ? ' *' : ''}</FormLabel>
            <Select onValueChange={field.onChange} value={field.value || ''}>
              <FormControl>
                <SelectTrigger>
                  <SelectValue placeholder={t('common:assetForm.selectFieldPlaceholder', { label: label.toLowerCase() })} />
                </SelectTrigger>
              </FormControl>
              <SelectContent>
                {f.select_options!.map((opt) => (
                  <SelectItem key={opt} value={opt}>{opt}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            {f.comment && <FormDescription>{f.comment}</FormDescription>}
            <FormMessage />
          </FormItem>
        )}
      />
    );
  }

  if (f.field_type === 'textarea') {
    return (
      <FormField
        control={form.control}
        name={fieldName}
        rules={requiredRules}
        render={({ field }) => (
          <FormItem>
            <FormLabel>{label}{f.is_required ? ' *' : ''}</FormLabel>
            <FormControl>
              <Textarea
                placeholder={f.comment || t('common:assetForm.enterFieldPlaceholder', { label: label.toLowerCase() })}
                className="min-h-[80px]"
                {...field}
              />
            </FormControl>
            {f.comment && <FormDescription>{f.comment}</FormDescription>}
            <FormMessage />
          </FormItem>
        )}
      />
    );
  }

  if (f.field_type === 'boolean' || f.range_type === 'boolean') {
    return (
      <FormField
        control={form.control}
        name={fieldName}
        render={({ field }) => (
          <FormItem className="flex flex-row items-start space-x-3 space-y-0">
            <FormControl>
              <Checkbox
                checked={field.value}
                onCheckedChange={field.onChange}
              />
            </FormControl>
            <div className="space-y-1 leading-none">
              <FormLabel>{label}</FormLabel>
              {f.comment && <FormDescription>{f.comment}</FormDescription>}
            </div>
          </FormItem>
        )}
      />
    );
  }

  // Default: text input (handles text, integer, date, uri, etc.)
  const inputType = f.range_type === 'integer' ? 'number'
    : f.range_type === 'date' || f.range_type === 'datetime' ? 'date'
    : 'text';

  return (
    <FormField
      control={form.control}
      name={fieldName}
      rules={requiredRules}
      render={({ field }) => (
        <FormItem>
          <FormLabel>{label}{f.is_required ? ' *' : ''}</FormLabel>
          <FormControl>
            <Input
              type={inputType}
              placeholder={f.comment || t('common:assetForm.enterFieldPlaceholder', { label: label.toLowerCase() })}
              {...field}
              value={field.value ?? ''}
            />
          </FormControl>
          {f.comment && <FormDescription>{f.comment}</FormDescription>}
          <FormMessage />
        </FormItem>
      )}
    />
  );
}
