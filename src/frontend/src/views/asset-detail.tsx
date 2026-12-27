import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import {
  ArrowLeft, AlertCircle, Pencil, Trash2,
  MapPin, Globe, Calendar, User, Tag, FileJson, Network, GitBranch,
  LayoutGrid, Share2,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Separator } from '@/components/ui/separator';
import { Label } from '@/components/ui/label';
import { TabsDetailSkeleton } from '@/components/common/list-view-skeleton';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { AssetDeleteDialog } from '@/components/assets/asset-delete-dialog';
import { DescriptionSyncNotice } from '@/components/assets/description-sync-notice';
import {
  DescriptionResetDialog, canResetDescription,
} from '@/components/assets/description-reset-dialog';
import {
  DescriptionHistoryPanel, hasDescriptionHistory,
} from '@/components/assets/description-history-panel';
import { DescriptionDriftNotice } from '@/components/assets/description-drift-notice';
import DomainBadgeList from '@/components/ui/domain-badge-list';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { AssetRead } from '@/types/asset';
import { EntityTypeDefinition } from '@/types/ontology-schema';
import EntityLifecycleStatus from '@/components/lifecycle/entity-lifecycle-status';
import { AssetFormDialog } from '@/components/common/asset-form-dialog';
import { BusinessLineageGraph } from '@/components/common/business-lineage-graph';
import { ImpactAnalysisPanel } from '@/components/common/impact-analysis-panel';
import { BusinessLineageView } from '@/components/lineage';
import { LineageEditor } from '@/components/common/lineage-editor';
import { useTranslation } from 'react-i18next';
import { useApi } from '@/hooks/use-api';
import { RelativeDate } from '@/components/common/relative-date';
import { MaturityPanel } from '@/components/data-products/maturity-panel';
import { EntityTreePanel } from '@/components/common/entity-tree-panel';
import { OwnershipPanel } from '@/components/common/ownership-panel';
import { CommentSidebar } from '@/components/comments';
import { RatingPanel } from '@/components/ratings';
import EntityMetadataPanel from '@/components/metadata/entity-metadata-panel';
import EntityQualityPanel from '@/components/quality/entity-quality-panel';
import type { DqRunGateState } from '@/types/quality';
import type { MaturityReport } from '@/types/maturity';
import { SectionGate } from '@/components/common/section-gate';
import ConceptSelectDialog from '@/components/semantic/concept-select-dialog';
import LinkedConceptChips from '@/components/semantic/linked-concept-chips';
import AssetMetricViewCard, { mayBeMetricView } from '@/components/assets/asset-metric-view-card';
import type { EntitySemanticLink } from '@/types/semantic-link';
import { useEntitySemanticLinks } from '@/hooks/use-entity-semantic-links';
import { useToast } from '@/hooks/use-toast';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import useBreadcrumbStore from '@/stores/breadcrumb-store';

function PropertyValue({ value }: { value: any }) {
  const { t } = useTranslation(['assets', 'common']);
  if (value === null || value === undefined) {
    return <span className="text-muted-foreground italic">{t('assets:detail.nullValue')}</span>;
  }
  if (typeof value === 'boolean') {
    return <Badge variant={value ? 'default' : 'secondary'}>{value ? t('assets:detail.yes') : t('assets:detail.no')}</Badge>;
  }
  if (typeof value === 'object') {
    return (
      <pre className="text-xs bg-muted p-2 rounded-md overflow-auto max-h-40 font-mono">
        {JSON.stringify(value, null, 2)}
      </pre>
    );
  }
  return <span className="text-sm">{String(value)}</span>;
}

function PropertiesCard({ properties }: { properties?: Record<string, any> | null }) {
  const { t } = useTranslation(['assets', 'common']);
  if (!properties || Object.keys(properties).length === 0) {
    return null;
  }

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-base flex items-center gap-2">
          <FileJson className="h-4 w-4" />
          {t('assets:detail.properties')}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="grid gap-3">
          {Object.entries(properties).map(([key, value]) => (
            <div key={key} className="grid grid-cols-3 gap-2 items-start">
              <Label className="text-sm font-medium text-muted-foreground col-span-1 pt-1">
                {key.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())}
              </Label>
              <div className="col-span-2">
                <PropertyValue value={value} />
              </div>
            </div>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}

export default function AssetDetailView() {
  const { assetId } = useParams<{ assetId: string }>();
  const navigate = useNavigate();

  const [asset, setAsset] = useState<AssetRead | null>(null);
  // A failed maturity gate on the last data quality run, for the quality panel's hint (#2125)
  const [dqRunGate, setDqRunGate] = useState<DqRunGateState>(null);
  // Bumped when a quality item of the asset changed: the maturity report reloads
  const [maturityReloadKey, setMaturityReloadKey] = useState(0);
  const onQualityItemsChanged = useCallback(() => setMaturityReloadKey((key) => key + 1), []);
  useEffect(() => { setDqRunGate(null); }, [assetId]);
  const onMaturityReport = useCallback((report: MaturityReport | null) => {
    // Required gates only: an advisory gate doesn't hold the level back
    const failed = report?.levels.flatMap((level) => level.gates)
      .find((gate) => !gate.passed && gate.required && (gate.message_code === 'maturity_dq_no_run'
        || gate.message_code === 'maturity_dq_run_stale'));
    setDqRunGate(failed ? {
      code: failed.message_code as 'maturity_dq_no_run' | 'maturity_dq_run_stale',
      days: (failed.message_params?.days as number | undefined) ?? null,
    } : null);
  }, []);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [isDeleteDialogOpen, setIsDeleteDialogOpen] = useState(false);
  const [isEditOpen, setIsEditOpen] = useState(false);
  const [isCommentSidebarOpen, setIsCommentSidebarOpen] = useState(false);
  const [ontologyIri, setOntologyIri] = useState<string | null>(null);
  const [isLineageEditorOpen, setIsLineageEditorOpen] = useState(false);
  const [relViewMode, setRelViewMode] = useState<'table' | 'graph'>('table');
  // Linked concepts: read only with semantic-models Read-only, edited with Read/Write
  const {
    links: semanticLinks, canWrite: canEditSemanticLinks, reload: reloadSemanticLinks,
  } = useEntitySemanticLinks('asset', assetId);
  // The asset last read, so fetchAsset knows a refresh from the first read
  const assetReadFor = useRef<string | null>(null);
  const [iriDialogOpen, setIriDialogOpen] = useState(false);
  const [isDescriptionResetOpen, setIsDescriptionResetOpen] = useState(false);

  const { get: apiGet, post: apiPost, delete: apiDelete } = useApi();
  const { t, i18n } = useTranslation(['assets', 'common']);
  const { toast } = useToast();
  const { hasPermission, isLoading: permissionsLoading } = usePermissions();
  const setStaticSegments = useBreadcrumbStore((state) => state.setStaticSegments);
  const setDynamicTitle = useBreadcrumbStore((state) => state.setDynamicTitle);

  const featureId = 'assets';
  const canWrite = !permissionsLoading && hasPermission(featureId, FeatureAccessLevel.READ_WRITE);
  const canAdmin = !permissionsLoading && hasPermission(featureId, FeatureAccessLevel.ADMIN);
  // The description history needs assets Read-only (GET .../description/history)
  const canReadAssets = !permissionsLoading && hasPermission(featureId, FeatureAccessLevel.READ_ONLY);

  const entityType = asset?.asset_type_name || 'Asset';

  const ontologyTypeName = useMemo(() => {
    const typeMap: Record<string, string> = {
      'Legacy Business Term': 'LegacyBusinessTerm',
      'Logical Entity': 'LogicalEntity',
      'Logical Attribute': 'LogicalAttribute',
      'Delivery Channel': 'DeliveryChannel',
      'Table': 'Table',
      'View': 'View',
      'Column': 'Column',
      'ML Model': 'MLModel',
      'API Endpoint': 'APIEndpoint',
    };
    return typeMap[entityType] || entityType.replace(/\s+/g, '');
  }, [entityType]);

  const showLineageTab = true;

  const isBusinessTerm = ontologyTypeName === 'LegacyBusinessTerm';
  const isPolicy = ontologyTypeName === 'Policy';
  // Maturity levels apply to table and view assets (MATURITY_ASSET_TYPES in the backend)
  const hasMaturity = entityType === 'Table' || entityType === 'View';
  const isLogicalEntity = ontologyTypeName === 'LogicalEntity';

  // The description of a table, view or column on Databricks can be taken from Unity Catalog
  const showDescriptionReset = canWrite && canResetDescription(entityType, asset?.platform);

  // ``background``: refresh the asset in place, without the page-level spinner that would
  // unmount an open dialog (a dialog showing what a partly failed action could not do)
  const fetchAsset = useCallback(async (background: boolean = false) => {
    if (!assetId) return;
    if (!background) {
      setLoading(true);
      setError(null);
    }
    try {
      // The hook reads the links when the asset opens; a refresh reads them again
      const refresh = assetReadFor.current === assetId;
      const [assetRes] = await Promise.all([
        apiGet<AssetRead>(`/api/assets/${assetId}`),
        refresh ? reloadSemanticLinks() : Promise.resolve(),
      ]);
      if (assetRes.error) throw new Error(assetRes.error);
      assetReadFor.current = assetId;
      setAsset(assetRes.data ?? null);
    } catch (err: any) {
      if (background) {
        console.error('Could not refresh the asset', assetId, err);
      } else {
        setError(err.message || t('assets:detail.loadError'));
      }
    } finally {
      if (!background) setLoading(false);
    }
  }, [assetId, apiGet, reloadSemanticLinks]);

  useEffect(() => {
    fetchAsset();
  }, [fetchAsset]);

  const addSemanticLink = useCallback(async (iri: string) => {
    if (!assetId) return;
    try {
      const res = await apiPost<EntitySemanticLink>(`/api/semantic-links/`, {
        entity_id: assetId,
        entity_type: 'asset',
        iri,
      });
      if (res.error) throw new Error(res.error);
      // Refresh just the links rather than re-loading the whole asset
      await reloadSemanticLinks();
      setIriDialogOpen(false);
      toast({ title: t('common:toast.linked'), description: t('assets:detail.conceptLinked') });
    } catch (e: any) {
      toast({ title: t('common:states.error'), description: e?.message || t('assets:detail.linkConceptError'), variant: 'destructive' });
    }
  }, [assetId, apiPost, reloadSemanticLinks, toast]);

  const removeSemanticLink = useCallback(async (linkId: string) => {
    if (!assetId) return;
    try {
      const res = await apiDelete(`/api/semantic-links/${linkId}`);
      if (res.error) throw new Error(res.error);
      await reloadSemanticLinks();
      toast({ title: t('assets:detail.removed'), description: t('assets:detail.conceptLinkRemoved') });
    } catch (e: any) {
      toast({ title: t('common:states.error'), description: e?.message || t('assets:detail.removeLinkError'), variant: 'destructive' });
    }
  }, [assetId, apiDelete, reloadSemanticLinks, toast]);

  useEffect(() => {
    if (asset) {
      setStaticSegments([
        { label: t('assets:explorer.title'), path: '/assets' },
      ]);
      setDynamicTitle(asset.name);
      // Resolve ontology IRI for the asset type
      (async () => {
        try {
          const resp = await apiGet<EntityTypeDefinition[]>(`/api/ontology/entity-types?tier=asset&lang=${encodeURIComponent(i18n.language)}`);
          if (!resp.error && Array.isArray(resp.data)) {
            const match = resp.data.find(
              (t) => t.label === asset.asset_type_name || t.local_name === asset.asset_type_name
            );
            setOntologyIri(match?.iri ?? null);
          }
        } catch { /* non-critical */ }
      })();
    }
    return () => { setStaticSegments([]); setDynamicTitle(null); };
  }, [asset, setStaticSegments, setDynamicTitle]);

  if (loading) {
    // Asset Detail uses a tabbed layout (Overview / Relationships / Lineage /
    // Impact) above a hero title row. Match that structure.
    return <TabsDetailSkeleton tabs={4} actionButtons={5} contentVariant="two-col" />;
  }

  if (error || !asset) {
    return (
      <div className="py-6 space-y-4">
        <Button variant="outline" onClick={() => navigate(-1)} size="sm">
          <ArrowLeft className="mr-2 h-4 w-4" /> {t('common:actions.back')}
        </Button>
        <Alert variant="destructive">
          <AlertCircle className="h-4 w-4" />
          <AlertTitle>{t('common:states.error')}</AlertTitle>
          <AlertDescription>{error || t('assets:detail.notFound')}</AlertDescription>
        </Alert>
      </div>
    );
  }

  return (
    <div className="py-6 space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <Button variant="outline" onClick={() => navigate(-1)} size="sm">
          <ArrowLeft className="mr-2 h-4 w-4" /> {t('common:actions.back')}
        </Button>
        <div className="flex items-center gap-2">
          <CommentSidebar
            entityType="asset"
            entityId={assetId!}
            isOpen={isCommentSidebarOpen}
            onToggle={() => setIsCommentSidebarOpen(!isCommentSidebarOpen)}
            className="h-8"
          />
          <Button
            variant="outline"
            size="sm"
            onClick={() => navigate(`/hierarchy?type=${ontologyTypeName}&id=${assetId}`)}
          >
            <Network className="mr-2 h-4 w-4" /> {t('assets:detail.viewInHierarchy')}
          </Button>
          {showLineageTab && canWrite && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => setIsLineageEditorOpen(true)}
            >
              <GitBranch className="mr-2 h-4 w-4" /> {t('assets:detail.manageLineage')}
            </Button>
          )}
          <Button variant="outline" size="sm" disabled={!canWrite} onClick={() => setIsEditOpen(true)}>
            <Pencil className="mr-2 h-4 w-4" /> {t('common:actions.edit')}
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="text-red-600 hover:text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950"
            disabled={!canAdmin}
            onClick={() => setIsDeleteDialogOpen(true)}
          >
            <Trash2 className="mr-2 h-4 w-4" /> {t('common:actions.delete')}
          </Button>
        </div>
      </div>

      <div>
        <div className="flex items-center gap-3">
          <h1 className="text-2xl font-bold">{asset.name}</h1>
          {/* Status from the stage data, its lifecycle group and "Change lifecycle" */}
          <EntityLifecycleStatus
            entityType="asset"
            entityId={asset.id}
            status={asset.status}
            refreshKey={`${asset.status}|${asset.lifecycle_stage_group_id ?? ''}`}
            onChanged={() => { fetchAsset(); }}
          />
        </div>
        <div className="flex items-center gap-2 mt-1 text-sm text-muted-foreground">
          <Badge variant="outline" className="text-xs">{entityType}</Badge>
          {asset.platform && (
            <>
              <span className="text-muted-foreground">&middot;</span>
              <span>{asset.platform}</span>
            </>
          )}
        </div>
        {asset.description && (
          <p className="text-sm text-muted-foreground mt-2 max-w-2xl">{asset.description}</p>
        )}
        <DescriptionSyncNotice
          sync={asset.description_sync}
          onUseUcComment={showDescriptionReset ? () => setIsDescriptionResetOpen(true) : undefined}
        />
        <DescriptionDriftNotice
          assetId={asset.id}
          assetTypeName={asset.asset_type_name}
          enabled={showDescriptionReset}
          refreshKey={asset.updated_at}
          onReset={() => fetchAsset(true)}
        />
        {showDescriptionReset && !asset.description_sync && (
          <Button
            variant="link" size="sm" className="mt-1 h-auto p-0 text-xs"
            onClick={() => setIsDescriptionResetOpen(true)}
          >
            {t('assets:descriptionReset.action')}
          </Button>
        )}
      </div>

      {/* Tabs */}
      <Tabs defaultValue="overview">
        <TabsList>
          <TabsTrigger value="overview">{t('assets:detail.tabs.overview')}</TabsTrigger>
          <TabsTrigger value="relationships">{t('assets:detail.tabs.relationships')}</TabsTrigger>
          {showLineageTab && (
            <TabsTrigger value="lineage">
              <GitBranch className="mr-1 h-3.5 w-3.5" />
              {t('assets:detail.tabs.lineage')}
            </TabsTrigger>
          )}
          {(isPolicy || isBusinessTerm) && (
            <TabsTrigger value="impact">{t('assets:detail.tabs.impact')}</TabsTrigger>
          )}
        </TabsList>

        <TabsContent value="overview" className="mt-4 space-y-6">
          {/* Core metadata card */}
          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="text-base">{t('common:labels.details')}</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="grid grid-cols-2 md:grid-cols-3 gap-4">
                {asset.location && (
                  <div>
                    <Label className="text-xs text-muted-foreground flex items-center gap-1">
                      <MapPin className="h-3 w-3" /> {t('assets:table.location')}
                    </Label>
                    <p className="text-sm font-mono mt-1 truncate">{asset.location}</p>
                  </div>
                )}
                {asset.platform && (
                  <div>
                    <Label className="text-xs text-muted-foreground flex items-center gap-1">
                      <Globe className="h-3 w-3" /> {t('assets:table.platform')}
                    </Label>
                    <p className="text-sm mt-1">{asset.platform}</p>
                  </div>
                )}
                {((asset.domains && asset.domains.length > 0) || asset.domain_id) && (
                  <div>
                    <Label className="text-xs text-muted-foreground">
                      {asset.domains && asset.domains.length > 1 ? t('assets:detail.domains') : t('common:labels.domain')}
                    </Label>
                    <div className="mt-1">
                      <DomainBadgeList
                        domains={asset.domains}
                        domainIds={asset.domain_id ? [asset.domain_id] : []}
                        primaryDomainId={asset.primary_domain_id ?? asset.domain_id}
                        onDomainClick={(id) => navigate(`/settings/data-domains/${id}`)}
                      />
                    </div>
                  </div>
                )}
                {asset.created_by && (
                  <div>
                    <Label className="text-xs text-muted-foreground flex items-center gap-1">
                      <User className="h-3 w-3" /> {t('common:labels.createdBy')}
                    </Label>
                    <p className="text-sm mt-1">{asset.created_by}</p>
                  </div>
                )}
                <div>
                  <Label className="text-xs text-muted-foreground flex items-center gap-1">
                    <Calendar className="h-3 w-3" /> {t('common:labels.created')}
                  </Label>
                  <div className="text-sm mt-1">
                    <RelativeDate date={asset.created_at} />
                  </div>
                </div>
                <div>
                  <Label className="text-xs text-muted-foreground flex items-center gap-1">
                    <Calendar className="h-3 w-3" /> {t('common:labels.updated')}
                  </Label>
                  <div className="text-sm mt-1">
                    <RelativeDate date={asset.updated_at} />
                  </div>
                </div>
              </div>

              {/* Tags */}
              {asset.tags && asset.tags.length > 0 && (
                <>
                  <Separator className="my-4" />
                  <div>
                    <Label className="text-xs text-muted-foreground flex items-center gap-1 mb-2">
                      <Tag className="h-3 w-3" /> {t('common:labels.tags')}
                    </Label>
                    <div className="flex flex-wrap gap-1">
                      {asset.tags.map((tag) => (
                        <Badge key={tag} variant="secondary" className="text-xs">{tag}</Badge>
                      ))}
                    </div>
                  </div>
                </>
              )}

              {/* Linked Business Concepts */}
              {(semanticLinks.length > 0 || canEditSemanticLinks) && (
                <>
                  <Separator className="my-4" />
                  <div data-testid="asset-linked-concepts">
                    <Label className="text-xs text-muted-foreground mb-2 block">{t('assets:detail.linkedConcepts')}</Label>
                    <LinkedConceptChips
                      links={semanticLinks}
                      onRemove={canEditSemanticLinks ? removeSemanticLink : undefined}
                      trailing={canEditSemanticLinks ? (
                        <Button size="sm" variant="outline" onClick={() => setIriDialogOpen(true)} className="h-6 text-xs">{t('common:actions.add')}</Button>
                      ) : undefined}
                    />
                  </div>
                </>
              )}
            </CardContent>
          </Card>

          {/* Maturity of a table or view: current and next level, each gate and why it failed */}
          {hasMaturity && (
            <div data-testid="asset-maturity">
              <MaturityPanel entityType="Asset" entityId={asset.id} onReport={onMaturityReport}
                reloadKey={maturityReloadKey} />
            </div>
          )}

          {/* Who changed the description of a table, view or column, and restore a version */}
          {hasDescriptionHistory(entityType) && canReadAssets && (
            <DescriptionHistoryPanel
              assetId={asset.id}
              currentDescription={asset.description}
              canRestore={canWrite}
              refreshKey={asset.updated_at}
              onRestored={() => fetchAsset(true)}
            />
          )}

          {/* Type-specific: BusinessTerm - Definition & Synonyms */}
          {isBusinessTerm && asset.properties && (
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="text-base">{t('assets:detail.businessDefinition')}</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {asset.properties.definition && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('assets:detail.definition')}</Label>
                    <p className="text-sm mt-1">{asset.properties.definition}</p>
                  </div>
                )}
                {asset.properties.synonyms && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('assets:detail.synonyms')}</Label>
                    <div className="flex flex-wrap gap-1 mt-1">
                      {String(asset.properties.synonyms).split(',').map((s) => (
                        <Badge key={s.trim()} variant="secondary" className="text-xs">{s.trim()}</Badge>
                      ))}
                    </div>
                  </div>
                )}
                {asset.properties.examples && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('assets:detail.examples')}</Label>
                    <p className="text-sm mt-1 text-muted-foreground">{asset.properties.examples}</p>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* Type-specific: LogicalEntity - Domain & Supertype */}
          {isLogicalEntity && asset.properties && (
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="text-base">{t('assets:detail.logicalModel')}</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {asset.properties.entityDomain && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('common:labels.domain')}</Label>
                    <p className="text-sm mt-1">{asset.properties.entityDomain}</p>
                  </div>
                )}
                {asset.properties.entitySupertype && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('assets:detail.supertype')}</Label>
                    <p className="text-sm mt-1">{asset.properties.entitySupertype}</p>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* Type-specific: Policy - Type & Enforcement */}
          {isPolicy && asset.properties && (
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="text-base">{t('assets:detail.policyDetails')}</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {asset.properties.policyType && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('assets:detail.policyType')}</Label>
                    <Badge variant="outline" className="ml-2">{asset.properties.policyType}</Badge>
                  </div>
                )}
                {asset.properties.enforcementLevel && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('assets:detail.enforcement')}</Label>
                    <Badge variant="outline" className="ml-2">{asset.properties.enforcementLevel}</Badge>
                  </div>
                )}
                {asset.properties.policyContent && (
                  <div>
                    <Label className="text-xs text-muted-foreground">{t('assets:detail.content')}</Label>
                    <p className="text-sm mt-1 whitespace-pre-wrap">{asset.properties.policyContent}</p>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* A Unity Catalog metric view: its fields and their concept links */}
          {mayBeMetricView(asset) && (
            <AssetMetricViewCard assetId={asset.id} assetTypeName={asset.asset_type_name} />
          )}

          {/* Properties (non-type-specific fields) */}
          {!isBusinessTerm && <PropertiesCard properties={asset.properties} />}

          {/* Quick relationship summary on overview */}
          <EntityTreePanel
            entityType={ontologyTypeName}
            entityId={asset.id}
            title={t('assets:detail.tabs.relationships')}
            canEdit={canWrite}
          />
        </TabsContent>

        <TabsContent value="relationships" className="mt-4 space-y-3">
          <div className="flex items-center gap-1">
            <Button
              variant={relViewMode === 'table' ? 'default' : 'outline'}
              size="icon"
              className="h-8 w-8"
              onClick={() => setRelViewMode('table')}
            >
              <LayoutGrid className="h-4 w-4" />
            </Button>
            <Button
              variant={relViewMode === 'graph' ? 'default' : 'outline'}
              size="icon"
              className="h-8 w-8"
              onClick={() => setRelViewMode('graph')}
            >
              <Share2 className="h-4 w-4" />
            </Button>
          </div>
          {relViewMode === 'table' ? (
            <EntityTreePanel
              entityType={ontologyTypeName}
              entityId={asset.id}
              title={t('assets:detail.allRelationships')}
              canEdit={canWrite}
            />
          ) : (
            <BusinessLineageGraph
              entityType={ontologyTypeName}
              entityId={asset.id}
              entityName={asset.name}
              className="h-[600px]"
              source="relationships"
            />
          )}
        </TabsContent>

        {showLineageTab && (
          <TabsContent value="lineage" className="mt-4">
            <BusinessLineageView
              entityType={ontologyTypeName}
              entityId={asset.id}
              className="h-[600px]"
            />
          </TabsContent>
        )}

        {(isPolicy || isBusinessTerm) && (
          <TabsContent value="impact" className="mt-4">
            <ImpactAnalysisPanel
              entityType={ontologyTypeName}
              entityId={asset.id}
              maxDepth={4}
            />
          </TabsContent>
        )}
      </Tabs>

      {/* Ownership Panel */}
      <OwnershipPanel objectType="asset" objectId={assetId!} canAssign={canWrite} className="mb-6" />

      {/* Quality Panel (hidden when empty for users who can't add measurements) */}
      <SectionGate section="quality" resetKey={assetId} render={canWrite ? 'show' : 'showIfContent'}>
        {(onContentState) => (
          <EntityQualityPanel entityId={assetId!} entityType="asset" onContentState={onContentState}
            dqRunGate={hasMaturity ? dqRunGate : null} onItemsChanged={onQualityItemsChanged} />
        )}
      </SectionGate>

      {/* Ratings Panel */}
      <RatingPanel
        entityType="asset"
        entityId={assetId!}
        title={t('assets:detail.ratingsReviews')}
        showDistribution
        allowSubmit
      />

      {/* Metadata Panel (always last; hidden when empty for users who can't add metadata) */}
      <SectionGate section="metadata" resetKey={assetId} render={canWrite ? 'show' : 'showIfContent'}>
        {(onContentState) => (
          <EntityMetadataPanel entityId={assetId!} entityType="asset" onContentState={onContentState} />
        )}
      </SectionGate>

      {/* Edit dialog */}
      {asset && (
        <AssetFormDialog
          isOpen={isEditOpen}
          onOpenChange={setIsEditOpen}
          onSuccess={() => fetchAsset()}
          assetTypeId={asset.asset_type_id}
          assetTypeName={asset.asset_type_name || 'Asset'}
          assetTypeIri={ontologyIri}
          asset={asset}
        />
      )}

      {/* Replace the description with the Unity Catalog comment */}
      {asset && showDescriptionReset && (
        <DescriptionResetDialog
          assetId={asset.id}
          open={isDescriptionResetOpen}
          onOpenChange={setIsDescriptionResetOpen}
          onReset={() => fetchAsset(true)}
        />
      )}

      {/* Lineage Editor */}
      {showLineageTab && asset && (
        <LineageEditor
          isOpen={isLineageEditorOpen}
          onOpenChange={setIsLineageEditorOpen}
          entityType={ontologyTypeName}
          entityId={asset.id}
          entityName={asset.name}
          onSuccess={() => fetchAsset()}
        />
      )}

      {/* Delete confirmation */}
      {assetId && (
        <AssetDeleteDialog
          open={isDeleteDialogOpen}
          onOpenChange={setIsDeleteDialogOpen}
          assetId={assetId}
          assetName={asset?.name || ''}
          onDeleted={() => navigate(-1)}
        />
      )}

      {/* Concept linker */}
      <ConceptSelectDialog
        isOpen={iriDialogOpen}
        onOpenChange={setIriDialogOpen}
        onSelect={addSemanticLink}
      />
    </div>
  );
}
