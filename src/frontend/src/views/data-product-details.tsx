import { useState, useEffect, useCallback, useRef } from 'react';
import { deleteOrThrow } from '@/lib/delete-or-throw';
import { subscribeResponseErrorText } from '@/lib/subscribe-error';
import { statusChangeErrorText } from '@/lib/status-change-error';
import { useParams, useNavigate, useLocation } from 'react-router-dom';
import DeprecationNotice from '@/components/common/deprecation-notice';
import { useTranslation } from 'react-i18next';
import { DataProduct, InputPort, OutputPort, ManagementPort, TeamMember, Support, SubscriptionResponse, SubscribersListResponse } from '@/types/data-product';
import DataProductCreateDialog from '@/components/data-products/data-product-create-dialog';
import ProductDomainBadges from '@/components/data-products/product-domain-badges';
import InputPortFormDialog from '@/components/data-products/input-port-form-dialog';
import OutputPortFormDialog from '@/components/data-products/output-port-form-dialog';
import ManagementPortFormDialog from '@/components/data-products/management-port-form-dialog';
import TeamMemberFormDialog from '@/components/data-products/team-member-form-dialog';
import SupportChannelFormDialog from '@/components/data-products/support-channel-form-dialog';
import ImportExportDialog from '@/components/data-products/import-export-dialog';
import { useApi } from '@/hooks/use-api';
import { useApprovalWizardTrigger } from '@/hooks/use-approval-wizard-trigger';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Pencil, Trash2, AlertCircle, Sparkles, CopyPlus, ArrowLeft, Package, KeyRound, Plus, FileText, Download, Bell, BellOff, Users, ShieldCheck, Globe, ClipboardCheck } from 'lucide-react';
import {
  DetailHeaderSkeleton,
  PanelSkeleton,
  SkeletonLine,
  TableSkeleton,
} from '@/components/common/list-view-skeleton';
import { Badge } from '@/components/ui/badge';
import { Alert, AlertDescription } from '@/components/ui/alert';
import TagChip from '@/components/ui/tag-chip';
import { useToast } from '@/hooks/use-toast';
import { Label } from '@/components/ui/label';
import useBreadcrumbStore from '@/stores/breadcrumb-store';
import { usePermissions } from '@/stores/permissions-store';
import { useUserStore } from '@/stores/user-store';
import { FeatureAccessLevel } from '@/types/settings';
import * as Settings from '@/types/settings';
import { useNotificationsStore } from '@/stores/notifications-store';
import CreateVersionDialog from '@/components/data-products/create-version-dialog';
import ConceptSelectDialog from '@/components/semantic/concept-select-dialog';
import LinkedConceptChips from '@/components/semantic/linked-concept-chips';
import type { EntitySemanticLink } from '@/types/semantic-link';
import { useEntitySemanticLinks } from '@/hooks/use-entity-semantic-links';
import EntityMetadataPanel from '@/components/metadata/entity-metadata-panel';
import { OwnershipPanel } from '@/components/common/ownership-panel';
import { CommentSidebar } from '@/components/comments';
import { RatingPanel } from '@/components/ratings';
import AccessGrantsPanel from '@/components/access/access-grants-panel';
import RequestProductActionDialog from '@/components/data-products/request-product-action-dialog';
import CommitDraftDialog from '@/components/data-products/commit-draft-dialog';
import ApprovalWizardDialog from '@/components/workflows/approval-wizard-dialog';
import EntityCostsPanel from '@/components/costs/entity-costs-panel';
import EntityQualityPanel from '@/components/quality/entity-quality-panel';
import LinkContractToPortDialog from '@/components/data-products/link-contract-to-port-dialog';
import VersioningRecommendationDialog from '@/components/common/versioning-recommendation-dialog';
import VersionNavigator from '@/components/common/version-navigator';
import { Link2, Unlink, GitBranch } from 'lucide-react';
import { AssetSelector } from '@/components/common/asset-selector';
import { EntityTreePanel } from '@/components/common/entity-tree-panel';
import { BusinessLineageView } from '@/components/lineage';
import { MaturityInline } from '@/components/common/maturity-inline';
import { LineageEditor } from '@/components/common/lineage-editor';
import { useCopilotContext } from '@/hooks/use-copilot-context';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import type { QualitySummary } from '@/types/quality';
import CertificationBadge from '@/components/common/certification-badge';
import PublicationScopeBadge from '@/components/common/publication-scope-badge';
import { DirectCertifyDialog, DirectPublishDialog } from '@/components/common/direct-lifecycle-dialogs';
import EntityLifecycleStatus from '@/components/lifecycle/entity-lifecycle-status';
import { isActiveStage } from '@/lib/lifecycle-stages';
import type { CertificationLevel, PublicationScope } from '@/types/lifecycle';
import { userHasApprovalPrivilege } from '@/lib/permissions';
import { productActionVisibility } from '@/lib/action-visibility';
import { omitTags } from '@/lib/tag-payload';
import { ApprovalEntity } from '@/types/settings';
import { ContentSkeleton } from '@/components/common/content-skeleton';
import { ActionSpinner } from '@/components/ui/action-spinner';
import ComplianceModal from '@/components/compliance/compliance-modal';

interface ComplianceCompleteness {
  applicable: boolean;
  passed: boolean;
  missing: string[];
  messages: string[];
}
import { DATA_PRODUCT_SECTIONS, VIEW_MODES, getSectionRender, type ViewMode } from '@/lib/detail-sections';
import { SectionGate } from '@/components/common/section-gate';

/**
 * ODPS v1.0.0 Data Product Details View
 *
 * Displays product with sections for all ODPS entities.
 * Complex nested entities are edited via form dialogs (to be created).
 */

const VIEW_MODE_STORAGE_KEY = 'data-product-view-mode'

/**
 * Parse a value retrieved from `localStorage[VIEW_MODE_STORAGE_KEY]`. Returns
 * the value when it's one of the known modes, otherwise `null` so the caller
 * can apply its default.
 */
export function parseStoredViewMode(stored: string | null | undefined): ViewMode | null {
  if (!stored) return null;
  return (VIEW_MODES as ReadonlyArray<string>).includes(stored) ? (stored as ViewMode) : null;
}

/**
 * Pure helper that maps (product owner team membership, permission level)
 * to the default ViewMode. Owner-team members get the full 'large' view;
 * write/admin users get 'medium'; everyone else 'minimal'.
 */
export function computeDefaultViewMode(args: {
  ownerTeamId?: string | null;
  userGroups?: ReadonlyArray<string> | null;
  permissionLevel?: FeatureAccessLevel | null;
}): ViewMode {
  const { ownerTeamId, userGroups, permissionLevel } = args;
  if (ownerTeamId && userGroups && userGroups.includes(ownerTeamId)) {
    return 'large';
  }
  if (
    permissionLevel === FeatureAccessLevel.READ_WRITE ||
    permissionLevel === FeatureAccessLevel.ADMIN ||
    permissionLevel === FeatureAccessLevel.FULL
  ) {
    return 'medium';
  }
  return 'minimal';
}

/**
 * Format an ISO date string for display. Falls back to `fallback` when input
 * is empty / undefined, and to a literal `Invalid Date` when `Date` rejects it.
 */
export function formatDateString(dateString: string | undefined | null, fallback: string = 'N/A'): string {
  if (!dateString) return fallback;
  try {
    const d = new Date(dateString);
    if (isNaN(d.getTime())) return 'Invalid Date';
    return d.toLocaleString();
  } catch {
    return 'Invalid Date';
  }
}

/**
 * Statuses where a Data Product can still be edited in-place (the seeded
 * draft and review stages). Anything with a higher lifecycle status
 * (`active`, `retired`, `deprecated`) must be cloned for editing instead; the
 * update route asks to confirm a breaking change from `under_review` on.
 */
export const IN_PLACE_EDITABLE_STATUSES: ReadonlyArray<string> = [
  'draft',
  'sandbox',
  'proposed',
  'under_review',
  'approved',
];

/**
 * Whether a Data Product is edited in place: a draft- or review-category
 * stage (`category` is the product's `statusCategory`); without it, the
 * seeded statuses above.
 */
export function isStatusEditableInPlace(
  status: string | undefined | null,
  category?: string | null,
): boolean {
  if (!status) return false;
  if (category) return category === 'draft' || category === 'review';
  return IN_PLACE_EDITABLE_STATUSES.includes(status.toLowerCase());
}

/**
 * A "personal draft" is a product owned by a single user (not a team) — these
 * stay editable for that user even when the product status would otherwise be
 * locked. The signal is a non-null `draftOwnerId` on the product.
 */
export function isPersonalDraftProduct(product: { draftOwnerId?: string | null } | null | undefined): boolean {
  return product != null && product.draftOwnerId != null;
}

/**
 * Read-only iff the user is not an admin AND the product is neither
 * editable-in-place nor a personal draft. Pure function over the three flags.
 */
export function isProductReadOnly(args: {
  canAdmin: boolean;
  canEditInPlace: boolean;
  isPersonalDraft: boolean;
}): boolean {
  return !args.canAdmin && !args.canEditInPlace && !args.isPersonalDraft;
}

/**
 * Final "can the user modify this product" gate combining role + status flags.
 * Admins can always modify; write-class users can modify when the product is
 * editable-in-place or a personal draft, unless the backend said they can't
 * write this product (`productWritable === false`: not an owner, e.g. a
 * reviewer of a product under review, #1613). `null`/`undefined` = not known.
 */
export function canUserModifyProduct(args: {
  canAdmin: boolean;
  canWrite: boolean;
  canEditInPlace: boolean;
  isPersonalDraft: boolean;
  productWritable?: boolean | null;
}): boolean {
  if (args.canAdmin) return true;
  if (args.productWritable === false) return false;
  return args.canWrite && (args.canEditInPlace || args.isPersonalDraft);
}

/** Path of the caller's access to a product (`{ can_write }`, #1613). */
export function productAccessPath(productId: string): string {
  return `/api/data-products/${encodeURIComponent(productId)}/my-access`;
}

/** Path of a product's active business owners (query-param form, #1612). */
export function productOwnersPath(productId: string): string {
  const id = encodeURIComponent(productId);
  return `/api/business-owners/by-object/data_product?object_id=${id}&active_only=true`;
}

/**
 * Whether the product is in an active-category stage (its Stage Category from
 * the API, else the seeded `active`) — used by the lifecycle approve /
 * deprecate gates.
 */
export function isProductActive(
  status: string | undefined | null,
  statusCategory?: string | null,
): boolean {
  return isActiveStage({ status, statusCategory });
}

/** Entity type whose outgoing relationships say what an output port can deliver. */
const OUTPUT_PORT_TYPE_IRI = 'http://ontos.app/ontology#OutputPort';

/** What the ontology lets an output port link: asset type name to predicate. */
export interface PortLinkTargets {
  sourceType: string;
  predicateByAssetType: Readonly<Record<string, string>>;
  assetTypes: string[];
}

/**
 * Read the asset types a port can link from the relationships endpoint. The
 * backend lists the valid target asset types per predicate (declared range plus
 * subclasses), so nothing about the ontology is known here. The backend still
 * validates every POST and answers 422 for an invalid triple.
 */
export function parsePortLinkTargets(data: any): PortLinkTargets | null {
  if (!data || typeof data.type_iri !== 'string' || !Array.isArray(data.outgoing)) return null;
  const predicateByAssetType: Record<string, string> = {};
  for (const rel of data.outgoing) {
    for (const assetType of rel?.target_asset_types ?? []) {
      if (!(assetType in predicateByAssetType)) predicateByAssetType[assetType] = rel.property_name;
    }
  }
  return {
    sourceType: data.type_iri.split('#').pop() as string,
    predicateByAssetType,
    assetTypes: Object.keys(predicateByAssetType),
  };
}

export interface LinkAssetRequestBody {
  source_type: string;
  source_id: string;
  target_type: string;
  target_id: string;
  relationship_type: string;
}

/**
 * Build the POST body for `/api/entity-relationships` from an asset and the
 * owning port id. Returns `null` when the backend listed no predicate for the
 * asset type - caller should skip + warn rather than send the request.
 */
export function buildLinkAssetRequestBody(
  asset: any,
  portId: string,
  targets: PortLinkTargets,
): LinkAssetRequestBody | null {
  const name = asset?.asset_type_name;
  const predicate = name ? targets.predicateByAssetType[name] : undefined;
  if (!predicate) return null;
  return {
    source_type: targets.sourceType,
    source_id: portId,
    target_type: name,
    target_id: asset.id,
    relationship_type: predicate,
  };
}

type CheckApiResponseFn = <T>(
  response: { data?: T | { detail?: string }, error?: string | null | undefined },
  name: string
) => T;

const checkApiResponse: CheckApiResponseFn = (response, name) => {
  if (response.error) {
    throw new Error(`${name} fetch failed: ${response.error}`);
  }
  if (response.data && typeof response.data === 'object' && 'detail' in response.data && typeof response.data.detail === 'string') {
    throw new Error(`${name} fetch failed: ${response.data.detail}`);
  }
  if (response.data === null || response.data === undefined) {
    throw new Error(`${name} fetch returned null or undefined data.`);
  }
  return response.data as any;
};

/**
 * Per-port linked assets sub-component.
 * Shows assets linked to a specific output port via entity relationships,
 * and provides a button to link new assets.
 */
export function PortLinkedAssets(
  { portId, portName, canEdit }: { portId: string; portName: string; canEdit: boolean },
) {
  const { t } = useTranslation(['data-products', 'common']);
  const [relationships, setRelationships] = useState<any[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isAssetSelectorOpen, setIsAssetSelectorOpen] = useState(false);
  const [linkTargets, setLinkTargets] = useState<PortLinkTargets | null>(null);
  const [linkTargetsFailed, setLinkTargetsFailed] = useState(false);
  const { toast } = useToast();
  const navigate = useNavigate();

  const fetchLinkTargets = useCallback(async () => {
    setLinkTargetsFailed(false);
    try {
      const iri = encodeURIComponent(OUTPUT_PORT_TYPE_IRI);
      const res = await fetch(`/api/ontology/entity-types/relationships?type_iri=${iri}`);
      const targets = res.ok ? parsePortLinkTargets(await res.json()) : null;
      if (!targets || targets.assetTypes.length === 0) throw new Error('no link targets');
      setLinkTargets(targets);
    } catch {
      // No local fallback list: the picker stays unavailable until the backend answers
      setLinkTargets(null);
      setLinkTargetsFailed(true);
    }
  }, []);

  useEffect(() => {
    if (canEdit) fetchLinkTargets();
  }, [canEdit, fetchLinkTargets]);

  const fetchRelationships = useCallback(async () => {
    try {
      const res = await fetch(`/api/entities/OutputPort/${portId}/relationships`);
      if (!res.ok) return;
      const data = await res.json();
      const rels = Array.isArray(data)
        ? data
        : [...(data.outgoing || []), ...(data.incoming || [])];
      setRelationships(rels);
    } catch {
      // Silently fail for non-critical display
    } finally {
      setIsLoading(false);
    }
  }, [portId]);

  useEffect(() => {
    fetchRelationships();
  }, [fetchRelationships]);

  const handleLinkAssets = async (assets: any[]) => {
    if (!linkTargets) return;
    try {
      let linkedCount = 0;
      for (const asset of assets) {
        // The picker is filtered to deliverable types, but be defensive:
        // if an asset of an unsupported type slips through, skip + warn rather
        // than build a `portHas<X>` predicate that the backend will 422 on.
        const body = buildLinkAssetRequestBody(asset, portId, linkTargets);
        if (!body) {
          // eslint-disable-next-line no-console
          console.warn(
            `[link-asset] Skipping asset ${asset.id}: type "${asset.asset_type_name}" has no port relationship in the ontology.`
          );
          continue;
        }
        const res = await fetch('/api/entity-relationships', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (!res.ok) throw new Error(`Failed to link asset: ${res.statusText}`);
        linkedCount += 1;
      }
      toast({ title: t('data-products:details.deliverables.assetsLinkedTitle'), description: t('data-products:details.deliverables.assetsLinked', { count: linkedCount, portName }) });
      fetchRelationships();
    } catch (error: any) {
      toast({ title: t('common:toast.error'), description: error?.message || t('data-products:details.deliverables.linkAssetsFailed'), variant: 'destructive' });
    }
  };

  const handleUnlinkAsset = async (relId: string) => {
    try {
      const res = await fetch(`/api/entity-relationships/${relId}`, { method: 'DELETE' });
      if (!res.ok) throw new Error('Failed to unlink asset');
      toast({ title: t('data-products:details.deliverables.assetUnlinked') });
      fetchRelationships();
    } catch (error: any) {
      toast({ title: t('common:toast.error'), description: error?.message || t('data-products:details.deliverables.unlinkAssetFailed'), variant: 'destructive' });
    }
  };

  // While loading, a sample asset badge stands in (see ContentSkeleton)
  const linkedAssets = isLoading
    ? [{ id: 'sample', source_id: portId, target_name: 'sample_catalog.sample_schema.sample_table' }]
    : relationships.filter(r => r.source_id === portId);

  return (
    // One per output port: aria-busy, but no status each (see ContentSkeleton announce)
    <ContentSkeleton loading={isLoading} announce={false} contentClassName="mt-2 space-y-1">
      {linkedAssets.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {linkedAssets.map((rel) => (
            <Badge
              key={rel.id}
              variant="outline"
              className="text-xs cursor-pointer hover:bg-accent group"
              onClick={() => {
                if (rel.target_type && rel.target_id) {
                  navigate(`/assets/${rel.target_id}`);
                }
              }}
            >
              {rel.target_name || rel.target_id}
              {canEdit && (
                <button
                  className="ml-1 opacity-0 group-hover:opacity-100 transition-opacity"
                  onClick={(e) => {
                    e.stopPropagation();
                    handleUnlinkAsset(rel.id);
                  }}
                >
                  ×
                </button>
              )}
            </Badge>
          ))}
        </div>
      )}
      {canEdit && (
        <>
          <Button
            size="sm"
            variant="ghost"
            className="text-xs h-7 text-muted-foreground"
            disabled={!linkTargets}
            onClick={() => setIsAssetSelectorOpen(true)}
          >
            <Plus className="mr-1 h-3 w-3" />
            {t('data-products:details.deliverables.linkAsset')}
          </Button>
          {linkTargetsFailed && (
            <p role="alert" className="text-xs text-destructive">
              {t('data-products:details.deliverables.linkAssetTypesFailed')}{' '}
              <button type="button" className="underline" onClick={fetchLinkTargets}>
                {t('common:retry')}
              </button>
            </p>
          )}
          {linkTargets && (
            <AssetSelector
              isOpen={isAssetSelectorOpen}
              onOpenChange={setIsAssetSelectorOpen}
              onConfirm={handleLinkAssets}
              relationshipLabel={t('data-products:details.deliverables.linkedToPort')}
              targetAssetTypes={linkTargets.assetTypes}
              title={t('data-products:details.deliverables.linkAssetsTitle', { portName })}
              description={t('data-products:details.deliverables.linkAssetsDescription')}
            />
          )}
        </>
      )}
    </ContentSkeleton>
  );
}

/**
 * PUT a product update. Resolves `{ status: 'versioning', detail }` when the
 * backend answers 409 with `requires_versioning` (breaking change on a
 * non-draft product), `{ status: 'applied' }` on success, and throws otherwise.
 */
export async function putProductUpdate(
  productId: string,
  body: unknown,
  forceUpdate = false,
  failureLabel = 'Update failed',
  fetchFn: typeof fetch = fetch,
): Promise<{ status: 'applied' } | { status: 'versioning'; detail: any }> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (forceUpdate) headers['X-Force-Update'] = 'true';
  const res = await fetchFn(`/api/data-products/${productId}`, {
    method: 'PUT',
    headers,
    body: JSON.stringify(body),
  });
  if (res.status === 409) {
    const detail = (await res.json())?.detail;
    if (detail && typeof detail === 'object' && detail.requires_versioning) {
      return { status: 'versioning', detail };
    }
  }
  if (!res.ok) throw new Error(`${failureLabel} (${res.status})`);
  return { status: 'applied' };
}

export default function DataProductDetails() {
  const { t } = useTranslation(['data-products', 'common']);
  const { productId } = useParams<{ productId: string }>();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const listPath = pathname.replace(/\/[^/]+$/, '');
  const api = useApi();
  const { get, post, delete: deleteApi } = api;
  const { lookupWorkflowId } = useApprovalWizardTrigger();
  const { toast } = useToast();
  const setDynamicTitle = useBreadcrumbStore((state) => state.setDynamicTitle);
  const setStaticSegments = useBreadcrumbStore((state) => state.setStaticSegments);
  // Bumped on every fetch and on unmount, so a fetch that finishes after the
  // user has left (e.g. via a concept chip) cannot overwrite the next page's
  // breadcrumb title.
  const fetchSeqRef = useRef(0);
  const {
    hasPermission,
    isLoading: permissionsLoading,
    getPermissionLevel,
    availableRoles,
    appliedRoleId,
  } = usePermissions();
  const { userInfo, fetchUserInfo } = useUserStore();
  const refreshNotifications = useNotificationsStore((state) => state.refreshNotifications);
  const [product, setProduct] = useState<DataProduct | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sidebarOwners, setSidebarOwners] = useState<Array<{ user_name?: string | null; user_email: string; role_name?: string | null }>>([]);
  const [isEditDialogOpen, setIsEditDialogOpen] = useState(false);
  const [isVersionDialogOpen, setIsVersionDialogOpen] = useState(false);
  const [iriDialogOpen, setIriDialogOpen] = useState(false);
  // Linked concepts: read only with semantic-models Read-only, edited with Read/Write
  const {
    links, canRead: canReadConcepts, canWrite: canWriteConcepts, reload: reloadLinks,
  } = useEntitySemanticLinks('data_product', productId);
  // The product last read, so fetchProductDetails knows a refresh from the first read
  const productReadFor = useRef<string | null>(null);
  const [isCommentSidebarOpen, setIsCommentSidebarOpen] = useState(false);
  const [isRequestDialogOpen, setIsRequestDialogOpen] = useState(false);
  const [isVersioningDialogOpen, setIsVersioningDialogOpen] = useState(false);
  const [versioningAnalysis, setVersioningAnalysis] = useState<any>(null);
  const [versioningUserCanOverride, setVersioningUserCanOverride] = useState(false);
  const [pendingUpdate, setPendingUpdate] = useState<any>(null);

  // Dialog states for nested entities
  const [isInputPortDialogOpen, setIsInputPortDialogOpen] = useState(false);
  const [isOutputPortDialogOpen, setIsOutputPortDialogOpen] = useState(false);
  const [isManagementPortDialogOpen, setIsManagementPortDialogOpen] = useState(false);
  const [isTeamMemberDialogOpen, setIsTeamMemberDialogOpen] = useState(false);
  const [isSupportChannelDialogOpen, setIsSupportChannelDialogOpen] = useState(false);
  const [isImportExportDialogOpen, setIsImportExportDialogOpen] = useState(false);

  // Editing state for nested entities
  const [editingInputPortIndex, setEditingInputPortIndex] = useState<number | null>(null);
  const [editingOutputPortIndex, setEditingOutputPortIndex] = useState<number | null>(null);
  const [editingManagementPortIndex, setEditingManagementPortIndex] = useState<number | null>(null);
  const [editingTeamMemberIndex, setEditingTeamMemberIndex] = useState<number | null>(null);
  const [editingSupportChannelIndex, setEditingSupportChannelIndex] = useState<number | null>(null);

  // Contract linking states
  const [isLinkContractDialogOpen, setIsLinkContractDialogOpen] = useState(false);
  const [isLineageEditorOpen, setIsLineageEditorOpen] = useState(false);
  const [selectedPortForLinking, setSelectedPortForLinking] = useState<number | null>(null);

  // Subscription state
  const [subscriptionStatus, setSubscriptionStatus] = useState<SubscriptionResponse | null>(null);
  const [subscribers, setSubscribers] = useState<SubscribersListResponse | null>(null);
  const [subscriptionLoading, setSubscriptionLoading] = useState(false);
  const [subscriptionWizardOpen, setSubscriptionWizardOpen] = useState(false);
  const [subscriptionWorkflowId, setSubscriptionWorkflowId] = useState<string | null>(null);

  // Quality summary for sidebar
  const [qualitySummary, setQualitySummary] = useState<QualitySummary | null>(null);

  // Lifecycle direct actions
  const [certificationLevels, setCertificationLevels] = useState<CertificationLevel[]>([]);
  const [certifyDialogOpen, setCertifyDialogOpen] = useState(false);
  const [publishDialogOpen, setPublishDialogOpen] = useState(false);
  const [selectedCertifyLevel, setSelectedCertifyLevel] = useState<number | null>(null);
  const [selectedPublishScope, setSelectedPublishScope] = useState<PublicationScope>('organization');
  const [lifecycleActionSubmitting, setLifecycleActionSubmitting] = useState(false);

  // Clone/Commit draft states
  const [isCommitDraftDialogOpen, setIsCommitDraftDialogOpen] = useState(false);
  const [isCloning, setIsCloning] = useState(false);
  const [isDiscarding, setIsDiscarding] = useState(false);

  // Compliance template (button shown only when a template is active for products)
  const [complianceModalOpen, setComplianceModalOpen] = useState(false);
  const [hasActiveComplianceTemplate, setHasActiveComplianceTemplate] = useState(false);
  const [complianceMissingCount, setComplianceMissingCount] = useState(0);

  // Permissions
  const featureId = 'data-products';
  const canRead = !permissionsLoading && hasPermission(featureId, Settings.FeatureAccessLevel.READ_ONLY);
  const canWrite = !permissionsLoading && hasPermission(featureId, Settings.FeatureAccessLevel.READ_WRITE);
  const canAdmin = !permissionsLoading && hasPermission(featureId, Settings.FeatureAccessLevel.ADMIN);
  // Per-entity compliance value write is gated by its own feature; read-only
  // users can open the modal but cannot edit.
  const canWriteCompliance =
    !permissionsLoading && hasPermission('compliance-template-values', Settings.FeatureAccessLevel.READ_WRITE);

  const canApproveProductLifecycle = userHasApprovalPrivilege(
    ApprovalEntity.PRODUCTS,
    userInfo?.groups,
    availableRoles,
    appliedRoleId,
    userInfo?.email
  );

  // Versioned editing: determine if product can be edited in place based on status
  // Products with status 'draft', 'sandbox', 'proposed' can be edited directly
  // Products with status 'active' and above must be cloned for editing
  const canEditInPlace = isStatusEditableInPlace(product?.status, product?.statusCategory);
  const isPersonalDraft = isPersonalDraftProduct(product);
  const isReadOnly = isProductReadOnly({ canAdmin, canEditInPlace, isPersonalDraft });

  // Combined permission check: admin can always edit; others need write + editable status
  // Whether the backend lets this caller write this product (owner or data-products
  // admin); null until known (#1613).
  const [productWritable, setProductWritable] = useState<boolean | null>(null);
  const canModify = canUserModifyProduct({
    canAdmin, canWrite, canEditInPlace, isPersonalDraft, productWritable,
  });
  // A writer who doesn't own this editable product: say why Edit is missing.
  const showNotOwnerHint =
    !canAdmin && canWrite && productWritable === false && (canEditInPlace || isPersonalDraft);
  // Header actions the caller may actually use (#1730), not just what the status allows
  const productActions = productActionVisibility({ canAdmin, canModify, isReadOnly });

  // View mode state for filtering sections - initialize from localStorage
  const [viewMode, setViewMode] = useState<ViewMode>(
    () => parseStoredViewMode(localStorage.getItem(VIEW_MODE_STORAGE_KEY)) ?? 'minimal',
  );

  const getDefaultViewMode = useCallback((): ViewMode => {
    return computeDefaultViewMode({
      ownerTeamId: product?.owner_team_id,
      userGroups: userInfo?.groups,
      permissionLevel: getPermissionLevel('data-products'),
    });
  }, [product?.owner_team_id, userInfo?.groups, getPermissionLevel]);

  useEffect(() => {
    if (!userInfo) {
      fetchUserInfo();
    }
  }, [userInfo, fetchUserInfo]);

  useEffect(() => {
    const stored = localStorage.getItem(VIEW_MODE_STORAGE_KEY);
    if (!stored) {
      setViewMode(getDefaultViewMode());
    }
  }, [getDefaultViewMode]);

  useEffect(() => {
    localStorage.setItem(VIEW_MODE_STORAGE_KEY, viewMode);
  }, [viewMode]);

  useEffect(() => {
    get<CertificationLevel[]>('/api/certification-levels').then(({ data }) => {
      if (Array.isArray(data)) setCertificationLevels(data);
    });
  }, [get]);

  useCopilotContext(
    'Data Product Details',
    `/data-products/${productId}`,
    product ? { type: 'data_product', name: product.name || 'Unnamed', id: productId || '' } : null,
  );

  const formatDate = (dateString: string | undefined, fallback: string = 'N/A'): string =>
    formatDateString(dateString, fallback);

  const fetchProductDetails = async () => {
    if (!productId) {
      setError(t('data-products:navigation.missingId'));
      setDynamicTitle(null);
      setLoading(false);
      return;
    }
    if (!canRead && !permissionsLoading) {
      setError(t('data-products:permissions.noView'));
      setDynamicTitle(t('data-products:permissions.denied'));
      setLoading(false);
      return;
    }
    const seq = ++fetchSeqRef.current;
    const isCurrent = () => seq === fetchSeqRef.current;
    setLoading(true);
    setError(null);
    setStaticSegments([{ label: t('data-products:title'), path: listPath }]);
    setDynamicTitle(t('data-products:details.loading'));

    try {
      const [productResp, qualityResp] = await Promise.all([
        get<DataProduct>(`/api/data-products/${productId}`),
        get<QualitySummary>(`/api/data-products/${productId}/quality-summary`).catch(() => ({ data: null, error: null })),
      ]);

      const productData = checkApiResponse(productResp, 'Product Details');
      setProduct(productData);
      // The hook reads the links when the product opens; a refresh reads them again
      if (productReadFor.current === productId) await reloadLinks();
      productReadFor.current = productId ?? null;
      setQualitySummary(qualityResp.data ?? null);

      // Fetch subscription status for current user
      try {
        const subscriptionResp = await get<SubscriptionResponse>(`/api/data-products/${productId}/subscription`);
        if (subscriptionResp.data) {
          setSubscriptionStatus(subscriptionResp.data);
        }
      } catch (subErr) {
        console.warn('Failed to fetch subscription status:', subErr);
      }

      // Fetch subscribers (for owners/admins)
      if (canWrite || canAdmin) {
        try {
          const subscribersResp = await get<SubscribersListResponse>(`/api/data-products/${productId}/subscribers`);
          if (subscribersResp.data) {
            setSubscribers(subscribersResp.data);
          }
        } catch (subErr) {
          console.warn('Failed to fetch subscribers:', subErr);
        }
      }

      // Detect whether a compliance template is active for data products so
      // the fill button is only shown when there's a form to open, and load
      // the advisory completeness status (missing mandatory fields count).
      try {
        const completenessResp = await get<ComplianceCompleteness>(
          `/api/compliance-templates/entities/data_product/${productId}/completeness`,
        );
        const c = completenessResp.data;
        setHasActiveComplianceTemplate(!!c?.applicable);
        setComplianceMissingCount(c?.applicable && !c.passed ? (c.missing?.length ?? 0) : 0);
      } catch (compErr) {
        console.warn('Failed to fetch compliance status:', compErr);
        setHasActiveComplianceTemplate(false);
        setComplianceMissingCount(0);
      }

      // ODPS v1.0.0: name is at root level
      if (isCurrent()) setDynamicTitle(productData.name || t('data-products:details.unnamedProduct'));
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Failed to fetch data';
      setError(errorMessage);
      setProduct(null);
      if (isCurrent()) setDynamicTitle(t('common:toast.error'));
      toast({ title: t('common:toast.error'), description: t('data-products:details.toasts.loadError', { error: errorMessage }), variant: 'destructive' });
    } finally {
      setLoading(false);
    }
  };

  const handleDirectCertify = async () => {
    if (!productId || selectedCertifyLevel == null) return;
    setLifecycleActionSubmitting(true);
    try {
      const response = await post<unknown>(`/api/data-products/${productId}/certify`, {
        certification_level: selectedCertifyLevel,
      });
      if (response.error) {
        throw new Error(typeof response.error === 'string' ? response.error : 'Certify failed');
      }
      toast({ title: t('data-products:details.toasts.certifyTitle'), description: t('data-products:details.toasts.certifySuccess') });
      setCertifyDialogOpen(false);
      await fetchProductDetails();
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to certify';
      toast({ title: t('common:toast.error'), description: msg, variant: 'destructive' });
    } finally {
      setLifecycleActionSubmitting(false);
    }
  };

  const handleDirectPublish = async () => {
    if (!productId) return;
    setLifecycleActionSubmitting(true);
    try {
      const response = await post<unknown>(`/api/data-products/${productId}/set-publication-scope`, {
        scope: selectedPublishScope,
      });
      if (response.error) {
        // The publish gate: mandatory compliance fields missing, named in the user's language;
        // otherwise a before_publish gate's reasons (e.g. waiting for approval)
        const message = response.errorCode === 'compliance_incomplete'
          ? t('data-products:details.errors.complianceIncomplete', {
              missing: String(response.errorParams?.missing ?? ''),
              defaultValue: response.error,
            })
          : (statusChangeErrorText(response, t, 'data-products') || 'Publish scope update failed');
        throw new Error(message);
      }
      toast({ title: t('data-products:details.toasts.publishTitle'), description: t('data-products:details.toasts.publishSuccess') });
      setPublishDialogOpen(false);
      await fetchProductDetails();
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to set publication scope';
      toast({ title: t('common:toast.error'), description: msg, variant: 'destructive' });
    } finally {
      setLifecycleActionSubmitting(false);
    }
  };

  useEffect(() => {
    fetchProductDetails();
    return () => {
      fetchSeqRef.current += 1;
      setStaticSegments([]);
      setDynamicTitle(null);
    };
  }, [productId, canRead, permissionsLoading]);

  useEffect(() => {
    setProductWritable(null);
    if (!productId || !product?.id) return;
    let cancelled = false;
    (async () => {
      try {
        const res = await get<{ can_write?: boolean }>(productAccessPath(productId));
        if (!cancelled && !res.error && typeof res.data?.can_write === 'boolean') {
          setProductWritable(res.data.can_write);
        }
      } catch { /* unknown: the write routes still check */ }
    })();
    return () => {
      cancelled = true;
    };
  }, [productId, product?.id, get]);

  useEffect(() => {
    if (!productId) return;
    (async () => {
      try {
        const res = await get<Array<{ user_name?: string | null; user_email: string; role_name?: string | null; is_active: boolean }>>(
          productOwnersPath(productId),
        );
        if (!res.error && Array.isArray(res.data)) {
          setSidebarOwners(res.data.filter((o) => o.is_active));
        }
      } catch { /* sidebar contacts are best-effort */ }
    })();
  }, [productId, get]);

  const handleEdit = () => {
    if (!canWrite) {
      toast({ title: t('data-products:permissions.denied'), description: t('data-products:permissions.noEdit'), variant: 'destructive' });
      return;
    }
    setIsEditDialogOpen(true);
  };

  const handleDelete = async () => {
    if (!canAdmin || !productId || !product) return;
    if (!confirm(t('data-products:details.confirms.deleteProduct', { name: product.name }))) return;

    try {
      await deleteOrThrow(deleteApi, `/api/data-products/${productId}`);
      toast({ title: t('common:toast.success'), description: t('data-products:details.deleteSuccess') });
      navigate(listPath);
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Failed to delete product';
      toast({ title: t('common:toast.error'), description: t('data-products:details.toasts.deleteError', { error: errorMessage }), variant: 'destructive' });
    }
  };

  // Clone for editing (creates personal draft)
  const handleCloneForEditing = async () => {
    if (!canWrite || !productId) return;
    setIsCloning(true);
    try {
      const response = await post<DataProduct>(`/api/data-products/${productId}/clone-for-editing`, {});
      if (response.error) {
        throw new Error(response.error);
      }
      if (response.data) {
        toast({ title: t('data-products:details.toasts.draftCreatedTitle'), description: t('data-products:details.toasts.draftCreatedMessage') });
        // Navigate to the new draft
        navigate(`${listPath}/${response.data.id}`);
      }
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Failed to create draft';
      toast({ title: t('common:toast.error'), description: errorMessage, variant: 'destructive' });
    } finally {
      setIsCloning(false);
    }
  };

  // Discard personal draft
  const handleDiscardDraft = async () => {
    if (!canWrite || !productId || !product) return;
    if (!confirm(t('data-products:details.confirms.discardDraft'))) return;
    setIsDiscarding(true);
    try {
      await deleteOrThrow(deleteApi, `/api/data-products/${productId}/discard`);
      toast({ title: t('data-products:details.toasts.draftDiscardedTitle'), description: t('data-products:details.toasts.draftDiscardedMessage') });
      // Navigate back to products list or parent product
      if (product.parentProductId) {
        navigate(`${listPath}/${product.parentProductId}`);
      } else {
        navigate(listPath);
      }
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Failed to discard draft';
      toast({ title: t('common:toast.error'), description: errorMessage, variant: 'destructive' });
    } finally {
      setIsDiscarding(false);
    }
  };

  // Subscription: open approval wizard (or fallback to direct subscribe)
  const handleSubscribeClick = async () => {
    if (!productId) return;
    const workflowId = await lookupWorkflowId('for_subscribe');
    if (workflowId) {
      setSubscriptionWorkflowId(workflowId);
      setSubscriptionWizardOpen(true);
    } else {
      toast({
        title: t('data-products:details.toasts.approvalNotConfiguredTitle'),
        description: t('data-products:details.toasts.approvalNotConfiguredMessage'),
        variant: 'default',
      });
      await handleSubscribeDirect();
    }
  };

  const handleSubscribeDirect = async () => {
    if (!productId) return;
    setSubscriptionLoading(true);
    try {
      const response = await post<SubscriptionResponse>(`/api/data-products/${productId}/subscribe`, {});
      if (response.error) {
        toast({
          title: t('common:toast.error'),
          description: subscribeResponseErrorText(response, t, 'Failed to subscribe'),
          variant: 'destructive',
        });
        return;
      }
      if (response.data) {
        setSubscriptionStatus(response.data);
        toast({ title: t('data-products:details.toasts.subscribedTitle'), description: t('data-products:details.toasts.subscribedMessage') });
        if (canWrite || canAdmin) {
          const subscribersResp = await get<SubscribersListResponse>(`/api/data-products/${productId}/subscribers`);
          if (subscribersResp.data) setSubscribers(subscribersResp.data);
        }
      }
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Failed to subscribe';
      toast({ title: t('common:toast.error'), description: errorMessage, variant: 'destructive' });
    } finally {
      setSubscriptionLoading(false);
    }
  };

  const handleSubscriptionWizardComplete = async () => {
    setSubscriptionWizardOpen(false);
    setSubscriptionWorkflowId(null);
    toast({ title: t('data-products:details.toasts.subscribedTitle'), description: t('data-products:details.toasts.subscribedMessage') });
    if (!productId) return;
    try {
      const subscriptionResp = await get<SubscriptionResponse>(`/api/data-products/${productId}/subscription`);
      if (subscriptionResp.data) setSubscriptionStatus(subscriptionResp.data);
      if (canWrite || canAdmin) {
        const subscribersResp = await get<SubscribersListResponse>(`/api/data-products/${productId}/subscribers`);
        if (subscribersResp.data) setSubscribers(subscribersResp.data);
      }
    } catch (err) {
      setSubscriptionStatus({ subscribed: true });
    }
  };

  const handleUnsubscribe = async () => {
    if (!productId) return;
    setSubscriptionLoading(true);
    try {
      const response = await deleteApi<SubscriptionResponse>(`/api/data-products/${productId}/subscribe`);
      if (!response.error) {
        // Handle both cases: server returns SubscriptionResponse or 204 No Content
        const subscriptionData: SubscriptionResponse = response.data && 'subscribed' in response.data 
          ? response.data 
          : { subscribed: false };
        setSubscriptionStatus(subscriptionData);
        toast({ title: t('data-products:details.toasts.unsubscribedTitle'), description: t('data-products:details.toasts.unsubscribedMessage') });
        // Refresh subscribers count
        if (canWrite || canAdmin) {
          const subscribersResp = await get<SubscribersListResponse>(`/api/data-products/${productId}/subscribers`);
          if (subscribersResp.data) {
            setSubscribers(subscribersResp.data);
          }
        }
      }
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Failed to unsubscribe';
      toast({ title: t('common:toast.error'), description: errorMessage, variant: 'destructive' });
    } finally {
      setSubscriptionLoading(false);
    }
  };

  // Subscribable in an active-category stage (the backend's rule)
  const isSubscribable = Boolean(product?.status) && isActiveStage(product);

  // Helper function to update product with 409 handling. Resolves true when the
  // update was applied, false when the versioning dialog took over.
  const updateProduct = async (
    updatedProduct: DataProduct,
    forceUpdate: boolean = false,
    failureLabel?: string,
  ): Promise<boolean> => {
    if (!productId) return false;

    const result = await putProductUpdate(productId, updatedProduct, forceUpdate, failureLabel);
    if (result.status === 'versioning') {
      // Store the pending update and show versioning dialog
      setPendingUpdate(updatedProduct);
      setVersioningAnalysis(result.detail.change_analysis);
      setVersioningUserCanOverride(result.detail.user_can_override);
      setIsVersioningDialogOpen(true);
      return false;
    }
    await fetchProductDetails();
    return true;
  };

  // Handlers for versioning dialog
  const handleVersioningUpdateInPlace = async () => {
    if (!pendingUpdate) return;
    try {
      await updateProduct(pendingUpdate, true); // Force update
      setIsVersioningDialogOpen(false);
      setIsEditDialogOpen(false);
      setPendingUpdate(null);
      setVersioningAnalysis(null);
      toast({ title: t('data-products:details.toasts.updatedTitle'), description: t('data-products:details.toasts.updatedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to update', variant: 'destructive' });
    }
  };

  const handleVersioningCreateNewVersion = async () => {
    if (!productId) return;
    setIsVersioningDialogOpen(false);
    setPendingUpdate(null);
    setVersioningAnalysis(null);
    // Open the version creation dialog instead
    setIsVersionDialogOpen(true);
    // The pending update will be discarded - user needs to apply it to the new version
    toast({
      title: t('data-products:details.toasts.createNewVersionTitle'),
      description: t('data-products:details.toasts.createNewVersionMessage'),
    });
  };

  // Nested entity handlers
  const handleAddInputPort = async (port: InputPort) => {
    if (!productId || !product) return;
    try {
      const updatedPorts = [...(product.inputPorts || []), port];
      const applied = await updateProduct(
        { ...omitTags(product), inputPorts: updatedPorts } as DataProduct,
        false,
        'Failed to add consumable',
      );
      if (!applied) return false; // versioning dialog is open
    } catch (e: any) {
      throw new Error(e?.message || 'Failed to add consumable');
    }
  };

  const handleUpdateInputPort = async (port: InputPort) => {
    if (!productId || !product || editingInputPortIndex === null) return;
    try {
      const updatedPorts = [...(product.inputPorts || [])];
      updatedPorts[editingInputPortIndex] = port;
      const applied = await updateProduct(
        { ...omitTags(product), inputPorts: updatedPorts } as DataProduct,
        false,
        'Failed to update consumable',
      );
      if (!applied) return false; // versioning dialog is open
      setEditingInputPortIndex(null);
      toast({ title: t('data-products:details.toasts.consumableUpdatedTitle'), description: t('data-products:details.toasts.consumableUpdatedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to update consumable', variant: 'destructive' });
      throw e;
    }
  };

  const handleDeleteInputPort = async (index: number) => {
    if (!productId || !product) return;
    if (!confirm(t('data-products:details.confirms.deleteConsumable'))) return;
    try {
      const updatedPorts = (product.inputPorts || []).filter((_, i) => i !== index);
      const applied = await updateProduct(
        { ...omitTags(product), inputPorts: updatedPorts } as DataProduct,
        false,
        'Failed to delete consumable',
      );
      if (!applied) return; // versioning dialog is open
      toast({ title: t('data-products:details.toasts.consumableDeletedTitle'), description: t('data-products:details.toasts.consumableDeletedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to delete consumable', variant: 'destructive' });
    }
  };

  const handleAddOutputPort = async (port: OutputPort) => {
    if (!productId || !product) return;
    try {
      const updatedPorts = [...(product.outputPorts || []), port];
      const applied = await updateProduct(
        { ...omitTags(product), outputPorts: updatedPorts } as DataProduct,
        false,
        'Failed to add deliverable',
      );
      if (!applied) return false; // versioning dialog is open
    } catch (e: any) {
      throw new Error(e?.message || 'Failed to add deliverable');
    }
  };

  const handleUpdateOutputPort = async (port: OutputPort) => {
    if (!productId || !product || editingOutputPortIndex === null) return;
    try {
      const updatedPorts = [...(product.outputPorts || [])];
      updatedPorts[editingOutputPortIndex] = port;
      const applied = await updateProduct(
        { ...omitTags(product), outputPorts: updatedPorts } as DataProduct,
        false,
        'Failed to update deliverable',
      );
      if (!applied) return false; // versioning dialog is open
      setEditingOutputPortIndex(null);
      toast({ title: t('data-products:details.toasts.deliverableUpdatedTitle'), description: t('data-products:details.toasts.deliverableUpdatedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to update deliverable', variant: 'destructive' });
      throw e;
    }
  };

  const handleDeleteOutputPort = async (index: number) => {
    if (!productId || !product) return;
    if (!confirm(t('data-products:details.confirms.deleteDeliverable'))) return;
    try {
      const updatedPorts = (product.outputPorts || []).filter((_, i) => i !== index);
      const applied = await updateProduct(
        { ...omitTags(product), outputPorts: updatedPorts } as DataProduct,
        false,
        'Failed to delete deliverable',
      );
      if (!applied) return; // versioning dialog is open
      toast({ title: t('data-products:details.toasts.deliverableDeletedTitle'), description: t('data-products:details.toasts.deliverableDeletedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to delete deliverable', variant: 'destructive' });
    }
  };

  const handleAddManagementPort = async (port: ManagementPort) => {
    if (!productId || !product) return;
    try {
      const updatedPorts = [...(product.managementPorts || []), port];
      const applied = await updateProduct(
        { ...omitTags(product), managementPorts: updatedPorts } as DataProduct,
        false,
        'Failed to add management port',
      );
      if (!applied) return false; // versioning dialog is open
    } catch (e: any) {
      throw new Error(e?.message || 'Failed to add management port');
    }
  };

  const handleUpdateManagementPort = async (port: ManagementPort) => {
    if (!productId || !product || editingManagementPortIndex === null) return;
    try {
      const updatedPorts = [...(product.managementPorts || [])];
      updatedPorts[editingManagementPortIndex] = port;
      const applied = await updateProduct(
        { ...omitTags(product), managementPorts: updatedPorts } as DataProduct,
        false,
        'Failed to update management port',
      );
      if (!applied) return false; // versioning dialog is open
      setEditingManagementPortIndex(null);
      toast({ title: t('data-products:details.toasts.managementPortUpdatedTitle'), description: t('data-products:details.toasts.managementPortUpdatedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to update management port', variant: 'destructive' });
      throw e;
    }
  };

  const handleDeleteManagementPort = async (index: number) => {
    if (!productId || !product) return;
    if (!confirm(t('data-products:details.confirms.deleteManagementPort'))) return;
    try {
      const updatedPorts = (product.managementPorts || []).filter((_, i) => i !== index);
      const applied = await updateProduct(
        { ...omitTags(product), managementPorts: updatedPorts } as DataProduct,
        false,
        'Failed to delete management port',
      );
      if (!applied) return; // versioning dialog is open
      toast({ title: t('data-products:details.toasts.managementPortDeletedTitle'), description: t('data-products:details.toasts.managementPortDeletedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to delete management port', variant: 'destructive' });
    }
  };

  const handleAddTeamMember = async (member: TeamMember) => {
    if (!productId || !product) return;
    try {
      const updatedMembers = [...(product.team?.members || []), member];
      const updatedTeam = { ...product.team, members: updatedMembers };
      const res = await fetch(`/api/data-products/${productId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...omitTags(product), team: updatedTeam }),
      });
      if (!res.ok) throw new Error(`Failed to add team member (${res.status})`);
      await fetchProductDetails();
      toast({
        title: t('data-products:details.toasts.teamMemberAddedTitle'),
        description: t('data-products:details.toasts.teamMemberAddedMessage'),
      });
    } catch (e: any) {
      toast({
        title: t('common:toast.error'),
        description: e?.message || 'Failed to add team member',
        variant: 'destructive',
      });
      throw new Error(e?.message || 'Failed to add team member');
    }
  };

  const handleUpdateTeamMember = async (member: TeamMember) => {
    if (!productId || !product || editingTeamMemberIndex === null) return;
    try {
      const updatedMembers = [...(product.team?.members || [])];
      updatedMembers[editingTeamMemberIndex] = member;
      const updatedTeam = { ...product.team, members: updatedMembers };
      const res = await fetch(`/api/data-products/${productId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...omitTags(product), team: updatedTeam }),
      });
      if (!res.ok) throw new Error(`Failed to update team member (${res.status})`);
      await fetchProductDetails();
      setEditingTeamMemberIndex(null);
      toast({
        title: t('data-products:details.toasts.teamMemberUpdatedTitle'),
        description: t('data-products:details.toasts.teamMemberUpdatedMessage'),
      });
    } catch (e: any) {
      toast({
        title: t('common:toast.error'),
        description: e?.message || 'Failed to update team member',
        variant: 'destructive',
      });
      throw new Error(e?.message || 'Failed to update team member');
    }
  };

  const handleAddSupportChannel = async (channel: Support) => {
    if (!productId || !product) return;
    try {
      const updatedChannels = [...(product.support || []), channel];
      const res = await fetch(`/api/data-products/${productId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...omitTags(product), support: updatedChannels }),
      });
      if (!res.ok) throw new Error(`Failed to add support channel (${res.status})`);
      await fetchProductDetails();
    } catch (e: any) {
      throw new Error(e?.message || 'Failed to add support channel');
    }
  };

  const handleUpdateSupportChannel = async (channel: Support) => {
    if (!productId || !product || editingSupportChannelIndex === null) return;
    try {
      const updatedChannels = [...(product.support || [])];
      updatedChannels[editingSupportChannelIndex] = channel;
      const res = await fetch(`/api/data-products/${productId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...omitTags(product), support: updatedChannels }),
      });
      if (!res.ok) throw new Error(`Failed to update support channel (${res.status})`);
      await fetchProductDetails();
      setEditingSupportChannelIndex(null);
      toast({ title: t('data-products:details.toasts.supportChannelUpdatedTitle'), description: t('data-products:details.toasts.supportChannelUpdatedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to update support channel', variant: 'destructive' });
      throw e;
    }
  };

  const handleDeleteSupportChannel = async (index: number) => {
    if (!productId || !product) return;
    if (!confirm(t('data-products:details.confirms.deleteSupportChannel'))) return;
    try {
      const updatedChannels = (product.support || []).filter((_, i) => i !== index);
      const res = await fetch(`/api/data-products/${productId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...omitTags(product), support: updatedChannels }),
      });
      if (!res.ok) throw new Error(`Failed to delete support channel (${res.status})`);
      await fetchProductDetails();
      toast({ title: t('data-products:details.toasts.supportChannelDeletedTitle'), description: t('data-products:details.toasts.supportChannelDeletedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e?.message || 'Failed to delete support channel', variant: 'destructive' });
    }
  };

  const handleLinkContract = (portIndex: number) => {
    setSelectedPortForLinking(portIndex);
    setIsLinkContractDialogOpen(true);
  };

  const handleUnlinkContract = async (portIndex: number) => {
    if (!productId || !product) return;
    if (!confirm(t('data-products:details.confirms.unlinkContract'))) return;
    
    try {
      const updatedPorts = [...(product.outputPorts || [])];
      updatedPorts[portIndex] = { ...updatedPorts[portIndex], contractId: undefined };
      
      // Tags are left out: the stored set stays as it is (#1435).
      const res = await fetch(`/api/data-products/${productId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ 
          ...omitTags(product), 
          outputPorts: updatedPorts 
        }),
      });
      
      if (!res.ok) throw new Error(`Failed to unlink contract (${res.status})`);
      
      await fetchProductDetails();
      toast({
        title: t('data-products:details.toasts.contractUnlinkedTitle'),
        description: t('data-products:details.toasts.contractUnlinkedMessage'),
      });
    } catch (e: any) {
      toast({
        title: t('common:toast.error'),
        description: e?.message || 'Failed to unlink contract',
        variant: 'destructive',
      });
    }
  };

  const addIri = async (iri: string) => {
    if (!productId) return;
    try {
      const res = await post<EntitySemanticLink>(`/api/semantic-links/`, {
        entity_id: productId,
        entity_type: 'data_product',
        iri,
      });
      if (res.error) throw new Error(res.error);
      await reloadLinks();
      setIriDialogOpen(false);
      toast({ title: t('data-products:details.toasts.iriLinkedTitle'), description: t('data-products:details.toasts.iriLinkedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e.message || 'Failed to link IRI', variant: 'destructive' });
    }
  };

  const removeLink = async (linkId: string) => {
    try {
      const res = await fetch(`/api/semantic-links/${linkId}`, { method: 'DELETE' });
      if (!res.ok) throw new Error('Failed to remove link');
      await reloadLinks();
      toast({ title: t('data-products:details.toasts.iriRemovedTitle'), description: t('data-products:details.toasts.iriRemovedMessage') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e.message || 'Failed to remove link', variant: 'destructive' });
    }
  };

  const handleCreateGenieSpace = async () => {
    if (!canWrite || !productId || !product) return;
    if (!confirm(t('data-products:details.confirms.createGenieSpace', { name: product.name }))) return;

    toast({ title: t('data-products:genie.initiating'), description: t('data-products:details.toasts.genieSpaceRequesting') });

    try {
      const response = await post('/api/data-products/genie-space', { product_ids: [productId] });
      if (response.error) throw new Error(response.error);
      toast({ title: t('data-products:genie.requestSubmitted'), description: t('data-products:details.toasts.genieSpaceInitiated') });
      refreshNotifications();
    } catch (err: any) {
      toast({ title: t('common:toast.error'), description: err.message || t('data-products:genie.creationError'), variant: 'destructive' });
    }
  };

  const handleCreateNewVersion = () => {
    if (!canWrite || !productId || !product) return;
    setIsVersionDialogOpen(true);
  };

  const submitNewVersion = async (newVersionString: string) => {
    if (!productId) return;
    toast({ title: t('data-products:details.toasts.creatingVersionTitle'), description: t('data-products:details.toasts.creatingVersionMessage', { version: newVersionString }) });

    try {
      const response = await post<DataProduct>(`/api/data-products/${productId}/versions`, { new_version: newVersionString.trim() });
      const newProduct = response.data;
      if (!newProduct || !newProduct.id) throw new Error('Invalid response when creating version.');

      toast({ title: t('common:toast.success'), description: t('data-products:details.toasts.versionCreatedMessage', { version: newVersionString }) });
      navigate(`${listPath}/${newProduct.id}`);
    } catch (err: any) {
      toast({ title: t('common:toast.error'), description: err.message || 'Failed to create version.', variant: 'destructive' });
    }
  };

  // Order and S|M|L visibility come from DATA_PRODUCT_SECTIONS (#1828).
  const sectionRender = (key: string, hasData?: boolean) =>
    getSectionRender(DATA_PRODUCT_SECTIONS, key, viewMode, { canRead, canWrite }, hasData);

  if (loading || permissionsLoading) {
    return (
      <div className="py-6 space-y-6">
        <DetailHeaderSkeleton actionButtons={6} leftControls={2} />
        <div className="space-y-3">
          <div className="flex items-center gap-3">
            <SkeletonLine height="h-9" width="w-9" className="rounded" />
            <SkeletonLine height="h-8" width="w-80" />
            <SkeletonLine height="h-5" width="w-20" />
          </div>
          <SkeletonLine height="h-4" width="w-2/3" />
        </div>
        <PanelSkeleton rows={3} rowHeight="h-12" />
        <PanelSkeleton rows={2} rowHeight="h-10" />
        <div className="border rounded-lg">
          <div className="p-6 border-b">
            <div className="flex items-center gap-2">
              <SkeletonLine height="h-5" width="w-5" />
              <SkeletonLine height="h-5" width="w-40" />
            </div>
          </div>
          <TableSkeleton columns={5} rows={3} bordered={false} />
        </div>
        <PanelSkeleton rows={3} rowHeight="h-10" />
        <PanelSkeleton rows={2} rowHeight="h-10" />
      </div>
    );
  }

  if (error) {
    return (
      <Alert variant="destructive">
        <AlertCircle className="h-4 w-4" />
        <AlertDescription>{error}</AlertDescription>
      </Alert>
    );
  }

  if (!product) {
    return (
      <Alert>
        <AlertDescription>{t('data-products:details.notFound')}</AlertDescription>
      </Alert>
    );
  }

  return (
    <div className="py-6 space-y-6">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Button variant="outline" onClick={() => navigate(listPath)} size="sm">
            <ArrowLeft className="mr-2 h-4 w-4" />
            {t('data-products:details.backToList')}
          </Button>

          {/* Version Navigation — unified across contracts and products (PRD #442). */}
          <VersionNavigator
            entityKind="product"
            currentEntityId={productId!}
            currentVersion={product?.version}
            onVersionChange={(id) => navigate(`${listPath}/${id}`)}
          />

          {/* View Mode Toggle */}
          <div className="inline-flex items-stretch h-8 gap-px border rounded-md bg-background overflow-hidden">
            <Button
              variant={viewMode === 'minimal' ? 'default' : 'ghost'}
              onClick={() => setViewMode('minimal')}
              className="h-full w-8 p-0 font-semibold text-xs rounded-none"
              title={t('common:tooltips.smallView')}
            >
              S
            </Button>
            <Button
              variant={viewMode === 'medium' ? 'default' : 'ghost'}
              onClick={() => setViewMode('medium')}
              className="h-full w-8 p-0 font-semibold text-xs rounded-none"
              title={t('common:tooltips.mediumView')}
            >
              M
            </Button>
            <Button
              variant={viewMode === 'large' ? 'default' : 'ghost'}
              onClick={() => setViewMode('large')}
              className="h-full w-8 p-0 font-semibold text-xs rounded-none"
              title={t('common:tooltips.largeView')}
            >
              L
            </Button>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" onClick={() => setIsRequestDialogOpen(true)} size="sm">
            <KeyRound className="mr-2 h-4 w-4" /> {t('data-products:details.actions.requestAccess')}
          </Button>
          {isProductActive(product.status, product.statusCategory)
            && canApproveProductLifecycle && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                const first = certificationLevels[0]?.level_order ?? null;
                setSelectedCertifyLevel(first);
                setCertifyDialogOpen(true);
              }}
            >
              <ShieldCheck className="mr-2 h-4 w-4" /> {t('data-products:details.actions.certify')}
            </Button>
          )}
          {isProductActive(product.status, product.statusCategory) && canWrite && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                const cur = (product.publication_scope || 'none') as PublicationScope;
                setSelectedPublishScope(cur === 'none' ? 'organization' : cur);
                setPublishDialogOpen(true);
              }}
            >
              <Globe className="mr-2 h-4 w-4" /> {t('data-products:details.publish')}
            </Button>
          )}
          <CommentSidebar
            entityType="data_product"
            entityId={productId!}
            isOpen={isCommentSidebarOpen}
            onToggle={() => setIsCommentSidebarOpen(!isCommentSidebarOpen)}
            className="h-8"
          />
          {productActions.createGenieSpace && (
            <Button variant="outline" onClick={handleCreateGenieSpace} size="sm">
              <Sparkles className="mr-2 h-4 w-4" /> {t('data-products:details.actions.createGenieSpace')}
            </Button>
          )}
          {/* Clone for Editing - shown when product is read-only */}
          {isReadOnly && canWrite && (
            <Button variant="outline" onClick={handleCloneForEditing} disabled={isCloning} size="sm">
              {isCloning ? (
                <ActionSpinner className="mr-2" />
              ) : (
                <CopyPlus className="mr-2 h-4 w-4" />
              )}
              {t('data-products:details.actions.cloneForEditing')}
            </Button>
          )}
          {/* Commit Draft - shown when this is a personal draft */}
          {isPersonalDraft && canWrite && (
            <Button variant="default" onClick={() => setIsCommitDraftDialogOpen(true)} size="sm">
              <FileText className="mr-2 h-4 w-4" /> {t('data-products:details.actions.commitChanges')}
            </Button>
          )}
          {/* Discard Draft - shown when this is a personal draft */}
          {isPersonalDraft && canWrite && (
            <Button variant="outline" onClick={handleDiscardDraft} disabled={isDiscarding} size="sm">
              {isDiscarding ? (
                <ActionSpinner className="mr-2" />
              ) : (
                <Trash2 className="mr-2 h-4 w-4" />
              )}
              {t('data-products:details.actions.discardDraft')}
            </Button>
          )}
          {/* New Version - only for editable products */}
          {productActions.newVersion && (
            <Button variant="outline" onClick={handleCreateNewVersion} size="sm">
              <CopyPlus className="mr-2 h-4 w-4" /> {t('data-products:details.actions.newVersion')}
            </Button>
          )}
          <Button variant="outline" onClick={() => setIsImportExportDialogOpen(true)} size="sm">
            <Download className="mr-2 h-4 w-4" /> {t('data-products:details.actions.exportODPS')}
          </Button>
          {/* Compliance - only when a template is active for data products */}
          {hasActiveComplianceTemplate && (
            <Button variant="outline" onClick={() => setComplianceModalOpen(true)} size="sm">
              <ClipboardCheck className="mr-2 h-4 w-4" /> Compliance
              {complianceMissingCount > 0 && (
                <Badge variant="destructive" className="ml-2 px-1.5 py-0 text-[10px]">
                  {complianceMissingCount}
                </Badge>
              )}
            </Button>
          )}
          {/* Subscribe/Unsubscribe Button */}
          {isSubscribable && (
            subscriptionStatus?.subscribed ? (
              <Button
                variant="outline"
                onClick={handleUnsubscribe}
                disabled={subscriptionLoading}
                size="sm"
              >
                {subscriptionLoading ? (
                  <ActionSpinner className="mr-2" />
                ) : (
                  <BellOff className="mr-2 h-4 w-4" />
                )}
                {t('data-products:details.unsubscribe')}
              </Button>
            ) : (
              <Button
                variant="default"
                onClick={handleSubscribeClick}
                disabled={subscriptionLoading}
                size="sm"
              >
                {subscriptionLoading ? (
                  <ActionSpinner className="mr-2" />
                ) : (
                  <Bell className="mr-2 h-4 w-4" />
                )}
                {t('data-products:details.subscribe')}
              </Button>
            )
          )}
          {/* Edit - only enabled for editable products */}
          {canModify && (
            <Button variant="outline" onClick={handleEdit} size="sm">
              <Pencil className="mr-2 h-4 w-4" /> {t('data-products:details.edit')}
            </Button>
          )}
          {productActions.delete && (
            <Button variant="destructive" onClick={handleDelete} size="sm">
              <Trash2 className="mr-2 h-4 w-4" /> {t('data-products:details.delete')}
            </Button>
          )}
        </div>
      </div>

      {/* Personal Draft Banner */}
      {isPersonalDraft && (
        <Alert className="bg-blue-50 border-blue-300 dark:bg-blue-950 dark:border-blue-800">
          <AlertCircle className="h-4 w-4 text-blue-600 dark:text-blue-400" />
          <AlertDescription className="text-blue-800 dark:text-blue-200">
            <strong>{t('data-products:details.banners.personalDraftTitle')}</strong> - {t('data-products:details.banners.personalDraftMessage')}
          </AlertDescription>
        </Alert>
      )}

      {/* Not an owner: can read, can't edit (#1613) */}
      {showNotOwnerHint && (
        <Alert data-testid="product-not-owner-hint">
          <AlertCircle className="h-4 w-4" />
          <AlertDescription>
            <strong>{t('data-products:productAccess.notOwnerTitle')}</strong>
            {' - '}
            {t('data-products:productAccess.notOwnerMessage')}
          </AlertDescription>
        </Alert>
      )}

      {/* Read-Only Banner */}
      {isReadOnly && (
        <Alert className="bg-yellow-50 border-yellow-300 dark:bg-yellow-950 dark:border-yellow-800">
          <AlertCircle className="h-4 w-4 text-yellow-600 dark:text-yellow-400" />
          <AlertDescription className="text-yellow-800 dark:text-yellow-200">
            <strong>{t('data-products:details.banners.readOnlyTitle')}</strong> - {t('data-products:details.banners.readOnlyMessage', { status: product?.status?.toLowerCase() })}
          </AlertDescription>
        </Alert>
      )}

      {/* Basic Info + Contacts sidebar */}
      <div className="grid grid-cols-1 lg:grid-cols-[1fr_300px] gap-6 items-start">
        {/* Basic Info Card */}
        <Card>
          <CardHeader>
            <div className="flex items-start justify-between gap-4">
              <div className="min-w-0 flex-1">
                <CardTitle className="text-2xl font-bold flex items-center">
                  <Package className="mr-3 h-7 w-7 text-primary shrink-0" />
                  <span className="truncate">{product.name || t('data-products:details.unnamedProduct')}</span>
                </CardTitle>
                <CardDescription className="pt-1">
                  {product.description?.purpose || t('data-products:details.noDescription')}
                </CardDescription>
              </div>
              <div className="flex items-end gap-5 shrink-0">
                <div className="flex flex-col items-center gap-1">
                  {/* Status from the stage data, its lifecycle group and "Change lifecycle" */}
                  <EntityLifecycleStatus
                    entityType="data_product"
                    entityId={product.id}
                    status={product.status}
                    refreshKey={`${product.status}|${product.lifecycleStageGroupId ?? ''}`}
                    onChanged={() => { fetchProductDetails(); }}
                    layout="badge"
                  />
                  <span className="text-[10px] uppercase tracking-wide text-muted-foreground">{t('data-products:details.coreMetadata.status')}</span>
                </div>
                {qualitySummary && qualitySummary.items_count > 0 && (
                  <div className="flex flex-col items-center gap-1">
                    <span
                      className="text-2xl font-semibold leading-none"
                      style={{
                        color:
                          qualitySummary.overall_score_percent >= 80
                            ? '#22c55e'
                            : qualitySummary.overall_score_percent >= 50
                              ? '#eab308'
                              : '#ef4444',
                      }}
                    >
                      {Math.round(qualitySummary.overall_score_percent)}%
                    </span>
                    <span className="text-[10px] uppercase tracking-wide text-muted-foreground">{t('data-products:details.coreMetadata.quality')}</span>
                  </div>
                )}
                {productId && (
                  <MaturityInline entityType="DataProduct" entityId={productId} compact />
                )}
              </div>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            <DeprecationNotice
              entityType="data_product"
              status={product.status}
              reason={product.deprecation_reason}
              sunsetDate={product.sunset_date}
              replacementId={product.replacement_product_id}
            />
            <div className="grid md:grid-cols-3 gap-x-6 gap-y-2">
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.version')}:</Label>
                {product.version ? (
                  <Badge variant="outline" className="text-xs">{product.version}</Badge>
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <ProductDomainBadges
                product={product}
                onDomainClick={(domainId) => navigate(`/settings/data-domains/${domainId}`)}
              />
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.project')}:</Label>
                {(product as any).project_id && product.project_name ? (
                  <span
                    className="text-xs cursor-pointer text-primary hover:underline truncate"
                    onClick={() => navigate(`/projects/${(product as any).project_id}`)}
                    title={`Project ID: ${(product as any).project_id}`}
                  >
                    {product.project_name}
                  </span>
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.tenant')}:</Label>
                {product.tenant ? (
                  <span className="text-xs text-muted-foreground truncate">{product.tenant}</span>
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.ownerTeam')}:</Label>
                {product.owner_team_id && product.owner_team_name ? (
                  <span
                    className="text-xs cursor-pointer text-primary hover:underline truncate"
                    onClick={() => navigate(`/teams/${product.owner_team_id}`)}
                    title={`Team ID: ${product.owner_team_id}`}
                  >
                    {product.owner_team_name}
                  </span>
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.apiVersion')}:</Label>
                {product.apiVersion ? (
                  <Badge variant="outline" className="text-xs">{product.apiVersion}</Badge>
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.created')}:</Label>
                {product.created_at ? (
                  <span className="text-xs text-muted-foreground truncate">{formatDate(product.created_at)}</span>
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.updated')}:</Label>
                {product.updated_at ? (
                  <span className="text-xs text-muted-foreground truncate">{formatDate(product.updated_at)}</span>
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.certification')}:</Label>
                {(product.certification_level || product.inherited_certification_level) ? (
                  <CertificationBadge
                    certificationLevel={product.certification_level}
                    inheritedCertificationLevel={product.inherited_certification_level}
                    certifiedAt={product.certified_at}
                    certifiedBy={product.certified_by}
                    levels={certificationLevels}
                    size="sm"
                  />
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-products:details.coreMetadata.publishedLabel')}:</Label>
                {product.publication_scope && product.publication_scope !== 'none' ? (
                  <PublicationScopeBadge
                    scope={product.publication_scope as PublicationScope}
                    publishedAt={product.published_at}
                    publishedBy={product.published_by}
                    size="sm"
                  />
                ) : (
                  <span className="text-xs text-muted-foreground">—</span>
                )}
              </div>
            </div>

            <div className="pt-2 border-t">
              <div className="flex flex-col sm:flex-row gap-3">
                <div className="flex-1 min-w-0">
                  <Label className="text-xs text-muted-foreground mb-1.5 block">{t('data-products:details.coreMetadata.tags')}:</Label>
                  <div className="flex flex-wrap gap-1">
                    {(product.tags || []).length > 0 ? (
                      (product.tags || []).map((tag, index) => (
                        <TagChip key={index} tag={tag} size="sm" />
                      ))
                    ) : (
                      <span className="text-xs text-muted-foreground">{t('data-products:details.coreMetadata.noTags')}</span>
                    )}
                  </div>
                </div>
                {canReadConcepts && (
                  <div className="flex-1 min-w-0" data-testid="product-linked-concepts">
                    <Label className="text-xs text-muted-foreground mb-1.5 block">{t('data-products:details.coreMetadata.linkedConcepts')}:</Label>
                    <LinkedConceptChips
                      links={links}
                      onRemove={canModify && canWriteConcepts ? removeLink : undefined}
                      trailing={canModify && canWriteConcepts ? <Button size="sm" variant="outline" onClick={() => setIriDialogOpen(true)} className="h-6 text-xs">{t('common:actions.add')}</Button> : undefined}
                    />
                  </div>
                )}
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Sidebar: Contacts only */}
        <div className="space-y-4">
          {/* Contacts */}
          {(() => {
            // Determine contact source for fallback indicator
            const ownerContacts = product.team?.members?.filter(
              (m) => m.role && ['owner', 'data owner', 'data steward', 'steward'].includes(m.role.toLowerCase())
            );
            const contactSource = sidebarOwners.length > 0
              ? 'owners'
              : (ownerContacts && ownerContacts.length > 0)
                ? 'imported'
                : product.owner_team_name
                  ? 'team_only'
                  : 'none';

            return (
              <Card>
                <CardHeader className="pb-3">
                  <CardTitle className="text-sm font-medium">{t('data-products:details.contacts.title')}</CardTitle>
                  {contactSource === 'imported' && (
                    <p className="text-[11px] text-muted-foreground italic">{t('data-products:details.contacts.fromImportedData')}</p>
                  )}
                  {contactSource === 'team_only' && (
                    <p className="text-[11px] text-muted-foreground italic">{t('data-products:details.contacts.teamAssignmentOnly')}</p>
                  )}
                </CardHeader>
                <CardContent className="space-y-3">
                  {contactSource === 'owners' && sidebarOwners.map((owner, idx) => (
                    <div key={idx} className="flex items-center gap-2">
                      <Avatar className="h-8 w-8">
                        <AvatarFallback className="text-xs bg-primary/10 text-primary">
                          {(owner.user_name || owner.user_email || '?')
                            .split(/[\s.@]+/)
                            .filter(Boolean)
                            .slice(0, 2)
                            .map((p) => p[0].toUpperCase())
                            .join('')}
                        </AvatarFallback>
                      </Avatar>
                      <div className="min-w-0">
                        <div className="text-sm font-medium truncate">{owner.user_name || owner.user_email}</div>
                        <div className="text-xs text-muted-foreground">{owner.role_name || t('data-products:details.contacts.defaultRole')}</div>
                      </div>
                    </div>
                  ))}
                  {contactSource === 'imported' && ownerContacts!.map((member, idx) => (
                    <div key={idx} className="flex items-center gap-2">
                      <Avatar className="h-8 w-8">
                        <AvatarFallback className="text-xs bg-primary/10 text-primary">
                          {(member.name || member.username || '?')
                            .split(/[\s.@]+/)
                            .filter(Boolean)
                            .slice(0, 2)
                            .map((p) => p[0].toUpperCase())
                            .join('')}
                        </AvatarFallback>
                      </Avatar>
                      <div className="min-w-0">
                        <div className="text-sm font-medium truncate">{member.name || member.username}</div>
                        <div className="text-xs text-muted-foreground">{member.role}</div>
                      </div>
                    </div>
                  ))}
                  {contactSource === 'team_only' && (
                    <div className="flex items-center gap-2">
                      <Avatar className="h-8 w-8">
                        <AvatarFallback className="text-xs bg-primary/10 text-primary">
                          {product.owner_team_name!.split(/\s+/).slice(0, 2).map((p) => p[0].toUpperCase()).join('')}
                        </AvatarFallback>
                      </Avatar>
                      <div className="min-w-0">
                        <div className="text-sm font-medium truncate">{product.owner_team_name}</div>
                        <div className="text-xs text-muted-foreground">{t('data-products:details.contacts.teamRole')}</div>
                      </div>
                    </div>
                  )}
                  {contactSource === 'none' && (
                    <span className="text-xs text-muted-foreground">{t('data-products:details.contacts.noContactsAssigned')}</span>
                  )}
                </CardContent>
              </Card>
            );
          })()}
        </div>
      </div>

      {/* ODPS Structured Description */}
      <SectionGate section="description" resetKey={productId} render={sectionRender('description')}>
        {() => (
          product.description && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center justify-between">
                  <span className="flex items-center">
                    <FileText className="mr-2 h-5 w-5" />
                    {t('data-products:details.sections.description')}
                  </span>
                  {canModify && <Button size="sm" variant="outline" onClick={handleEdit}><Pencil className="h-4 w-4" /></Button>}
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                {product.description.purpose && (
                  <div>
                    <Label>{t('data-products:details.description.purposeLabel')}:</Label>
                    <p className="text-sm mt-1">{product.description.purpose}</p>
                  </div>
                )}
                {product.description.limitations && (
                  <div>
                    <Label>{t('data-products:details.description.limitationsLabel')}:</Label>
                    <p className="text-sm mt-1">{product.description.limitations}</p>
                  </div>
                )}
                {product.description.usage && (
                  <div>
                    <Label>{t('data-products:details.description.usageLabel')}:</Label>
                    <p className="text-sm mt-1">{product.description.usage}</p>
                  </div>
                )}
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* Ownership Panel (with imported ODPS contacts) */}
      <SectionGate section="ownership" resetKey={productId} render={sectionRender('ownership')}>
        {() => (
          (
            <OwnershipPanel
              objectType="data_product"
              objectId={productId!}
              canAssign={canModify}
              className="mb-6"
              importedContacts={product.team?.members?.map((m) => ({
                username: m.username,
                name: m.name,
                role: m.role,
                description: m.description,
              }))}
              importedContactsLabel={t('data-products:details.contacts.importedContactsLabel')}
              ownerTeamId={product.owner_team_id}
              ownerTeamName={product.owner_team_name}
            />
          )
        )}
      </SectionGate>

      {/* Deliverables (Output Ports) – primary composition surface */}
      <SectionGate section="deliverables" resetKey={productId} render={sectionRender('deliverables')}>
        {() => (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>{t('data-products:details.deliverables.titleWithCount', { count: product.outputPorts?.length || 0 })}</span>
                {canModify && <Button size="sm" onClick={() => setIsOutputPortDialogOpen(true)}><Plus className="mr-2 h-4 w-4" />{t('data-products:details.deliverables.addDeliverable')}</Button>}
              </CardTitle>
              <CardDescription>
                {t('data-products:details.deliverables.subtitle')}
              </CardDescription>
            </CardHeader>
            <CardContent>
              {product.outputPorts && product.outputPorts.length > 0 ? (
                <div className="space-y-3">
                  {product.outputPorts.map((port, idx) => (
                    <div key={port.id || idx} className="border rounded-lg p-4">
                      <div className="flex items-start justify-between">
                        <div className="flex-1 space-y-2">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="font-medium">{port.name}</span>
                            <Badge variant="outline" className="text-xs">v{port.version}</Badge>
                            {port.deliveryMethodName && (
                              <Badge variant="secondary" className="text-xs">{port.deliveryMethodName}</Badge>
                            )}
                            {port.status && (
                              <Badge variant="outline" className="text-xs">{port.status}</Badge>
                            )}
                            {port.containsPii && (
                              <Badge variant="destructive" className="text-xs">PII</Badge>
                            )}
                          </div>
                          {port.description && <p className="text-sm text-muted-foreground">{port.description}</p>}
                          {port.contractId ? (
                            <div className="flex items-center gap-2">
                              {/* Only render as a navigable link when the backend resolved
                                  the id to a contract (contractName is set); otherwise the
                                  id is dangling and the link would 404 (#854 review). */}
                              {port.contractName ? (
                                <Badge
                                  variant="secondary"
                                  className="cursor-pointer hover:bg-secondary/80"
                                  onClick={() => navigate(`/data-contracts/${port.contractId}`)}
                                >
                                  Contract: {port.contractName}
                                </Badge>
                              ) : (
                                <Badge variant="outline" className="text-muted-foreground" title={t('data-products:details.contractDangling', 'Contract no longer exists')}>
                                  Contract: {port.contractId}
                                </Badge>
                              )}
                              {canModify && (
                                <Button size="sm" variant="ghost" className="h-6 px-1" onClick={() => handleUnlinkContract(idx)} title={t('common:tooltips.unlinkContract')}>
                                  <Unlink className="h-3 w-3" />
                                </Button>
                              )}
                            </div>
                          ) : canModify && (
                            <Button
                              size="sm"
                              variant="ghost"
                              className="text-xs text-muted-foreground h-7"
                              onClick={() => handleLinkContract(idx)}
                            >
                              <Link2 className="mr-1 h-3 w-3" />
                              {t('common:tooltips.linkContract')}
                            </Button>
                          )}

                          {/* Per-port linked assets */}
                          {port.id && (
                            <PortLinkedAssets
                              portId={port.id}
                              portName={port.name}
                              canEdit={canModify}
                            />
                          )}
                        </div>
                        {canModify && (
                          <div className="flex gap-1 ml-3 shrink-0">
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => {
                                setEditingOutputPortIndex(idx);
                                setIsOutputPortDialogOpen(true);
                              }}
                              title={t('data-products:details.deliverables.editTitle')}
                            >
                              <Pencil className="h-4 w-4" />
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => handleDeleteOutputPort(idx)}
                              className="text-destructive hover:text-destructive"
                              title={t('data-products:details.deliverables.deleteTitle')}
                            >
                              <Trash2 className="h-4 w-4" />
                            </Button>
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-sm text-muted-foreground">
                  {canModify
                    ? t('data-products:details.deliverables.noDeliverablesWithEdit')
                    : t('data-products:details.deliverables.noDeliverables')}
                </p>
              )}
            </CardContent>
          </Card>
        )}
      </SectionGate>

      {/* Consumables (Input Ports) */}
      <SectionGate section="consumables" resetKey={productId} render={sectionRender('consumables', (product.inputPorts?.length ?? 0) > 0)}>
        {() => (
          (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center justify-between">
                  <span>{t('data-products:details.consumables.titleWithCount', { count: product.inputPorts?.length || 0 })}</span>
                  {canModify && <Button size="sm" onClick={() => setIsInputPortDialogOpen(true)}><Plus className="mr-2 h-4 w-4" />{t('data-products:details.consumables.addConsumable')}</Button>}
                </CardTitle>
              </CardHeader>
              <CardContent>
                {product.inputPorts && product.inputPorts.length > 0 ? (
                  <div className="space-y-2">
                    {product.inputPorts.map((port, idx) => (
                      <div key={idx} className="flex items-start justify-between border rounded p-3">
                        <div className="flex-1">
                          <div className="font-medium">{port.name} (v{port.version})</div>
                          {/* #854: resolve input-port contractId to a navigable name (mirrors output ports).
                              Dangling id → no link (would 404), per #864 review. */}
                          {port.contractId ? (
                            port.contractName ? (
                              <Badge
                                variant="secondary"
                                className="mt-1 cursor-pointer hover:bg-secondary/80"
                                onClick={() => navigate(`/data-contracts/${port.contractId}`)}
                              >
                                {t('data-products:details.consumables.contractLabel', { contractId: port.contractName })}
                              </Badge>
                            ) : (
                              <Badge variant="outline" className="mt-1 text-muted-foreground" title={t('data-products:details.contractDangling', 'Contract no longer exists')}>
                                {t('data-products:details.consumables.contractLabel', { contractId: port.contractId })}
                              </Badge>
                            )
                          ) : (
                            <div className="text-sm text-muted-foreground">{t('data-products:details.consumables.contractLabel', { contractId: port.contractId })}</div>
                          )}
                        </div>
                        {canModify && (
                          <div className="flex gap-2 ml-3">
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => {
                                setEditingInputPortIndex(idx);
                                setIsInputPortDialogOpen(true);
                              }}
                            >
                              <Pencil className="h-4 w-4" />
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => handleDeleteInputPort(idx)}
                              className="text-destructive hover:text-destructive"
                            >
                              <Trash2 className="h-4 w-4" />
                            </Button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground">{t('data-products:details.consumables.noConsumables')}</p>
                )}
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* Business Lineage Graph */}
      <SectionGate section="lineage" resetKey={productId} render={sectionRender('lineage')}>
        {(onContentState) => (
          productId && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center justify-between">
                  <span className="flex items-center gap-2">
                    <GitBranch className="h-4 w-4" />
                    {t('data-products:details.lineage.businessLineageTitle')}
                  </span>
                  {canModify && (
                    <Button size="sm" variant="outline" onClick={() => setIsLineageEditorOpen(true)}>
                      <GitBranch className="mr-2 h-3.5 w-3.5" /> {t('data-products:details.actions.manageLineage')}
                    </Button>
                  )}
                </CardTitle>
              </CardHeader>
              <CardContent>
                <BusinessLineageView
                  entityType="DataProduct"
                  entityId={productId}
                  className="h-[500px]"
                  onContentState={onContentState}
                />
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* ODPS Team Metadata (read-only provenance) */}
      <SectionGate section="team" resetKey={productId} render={sectionRender('team')}>
        {() => (
          product.team?.members && product.team.members.length > 0 && (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>{t('data-products:details.teamMetadata.titleWithCount', { count: product.team.members.length })}</span>
              </CardTitle>
              <p className="text-sm text-muted-foreground">{t('data-products:details.teamMetadata.subtitle')}</p>
            </CardHeader>
            <CardContent>
              <div className="space-y-2">
                {product.team.members.map((member, idx) => (
                  <div key={idx} className="flex items-center gap-3 p-3 border rounded-lg">
                    <Badge variant="outline">{member.role || t('data-products:details.teamMetadata.defaultRole')}</Badge>
                    <span className="text-sm">{member.name || member.username}</span>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Subscribers Section (only visible to owners/admins) */}
      <SectionGate section="subscribers" resetKey={productId} render={sectionRender('subscribers')}>
        {() => (
          (canWrite || canAdmin) && subscribers && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <Users className="h-5 w-5" />
                  <span>{t('data-products:details.subscribers.titleWithCount', { count: subscribers.subscriber_count })}</span>
                </CardTitle>
                <CardDescription>
                  {t('data-products:details.subscribers.notificationSubtitle')}
                </CardDescription>
              </CardHeader>
              <CardContent>
                {subscribers.subscribers.length > 0 ? (
                  <div className="space-y-2">
                    {subscribers.subscribers.map((subscriber, idx) => (
                      <div key={idx} className="flex items-center justify-between p-3 border rounded-lg">
                        <div className="flex items-center gap-3">
                          <Bell className="h-4 w-4 text-muted-foreground" />
                          <div>
                            <span className="text-sm font-medium">{subscriber.email}</span>
                            {subscriber.reason && (
                              <p className="text-xs text-muted-foreground">{subscriber.reason}</p>
                            )}
                          </div>
                        </div>
                        <span className="text-xs text-muted-foreground">
                          {formatDate(subscriber.subscribed_at)}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground">{t('data-products:details.subscribers.noSubscribers')}</p>
                )}
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* Access Grants Panel */}
      <SectionGate section="access-grants" resetKey={productId} render={sectionRender('access-grants')}>
        {(onContentState) => (
          productId && (
            <AccessGrantsPanel
              entityType="data_product"
              entityId={productId}
              canManage={canModify}
              showPendingRequests={canModify}
              onContentState={onContentState}
            />
          )
        )}
      </SectionGate>

      {/* Management Ports Section (NEW in ODPS v1.0.0) */}
      <SectionGate section="management-ports" resetKey={productId} render={sectionRender('management-ports')}>
        {() => (
          (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>{t('data-products:details.managementPorts.titleWithCount', { count: product.managementPorts?.length || 0 })}</span>
                {canModify && <Button size="sm" onClick={() => setIsManagementPortDialogOpen(true)}><Plus className="mr-2 h-4 w-4" />{t('data-products:details.managementPorts.addManagementPort')}</Button>}
              </CardTitle>
              <CardDescription>{t('data-products:details.managementPorts.subtitle')}</CardDescription>
            </CardHeader>
            <CardContent>
              {product.managementPorts && product.managementPorts.length > 0 ? (
                <div className="space-y-2">
                  {product.managementPorts.map((port, idx) => (
                    <div key={idx} className="flex items-start justify-between border rounded p-3">
                      <div className="flex-1">
                        <div className="font-medium">{port.name}</div>
                        <div className="text-sm">{t('data-products:details.managementPorts.contentLabel')}: {port.content}</div>
                        {port.url && <div className="text-sm text-muted-foreground">{t('data-products:details.managementPorts.urlLabel')}: {port.url}</div>}
                      </div>
                      {canModify && (
                        <div className="flex gap-2 ml-3">
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setEditingManagementPortIndex(idx);
                              setIsManagementPortDialogOpen(true);
                            }}
                          >
                            <Pencil className="h-4 w-4" />
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => handleDeleteManagementPort(idx)}
                            className="text-destructive hover:text-destructive"
                          >
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-sm text-muted-foreground">{t('data-products:details.managementPorts.noManagementPorts')}</p>
              )}
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Support Channels */}
      <SectionGate section="support-channels" resetKey={productId} render={sectionRender('support-channels')}>
        {() => (
          (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>{t('data-products:details.supportChannels.titleWithCount', { count: product.support?.length || 0 })}</span>
                {canModify && <Button size="sm" onClick={() => setIsSupportChannelDialogOpen(true)}><Plus className="mr-2 h-4 w-4" />{t('data-products:details.supportChannels.addChannel')}</Button>}
              </CardTitle>
            </CardHeader>
            <CardContent>
              {product.support && product.support.length > 0 ? (
                <div className="space-y-2">
                  {product.support.map((channel, idx) => (
                    <div key={idx} className="flex items-start justify-between border rounded p-3">
                      <div className="flex-1">
                        <div className="font-medium">{channel.channel}</div>
                        <div className="text-sm">{t('data-products:details.managementPorts.urlLabel')}: <a href={channel.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">{channel.url}</a></div>
                        {channel.tool && <div className="text-sm text-muted-foreground">{t('data-products:details.supportChannels.toolLabel')}: {channel.tool}</div>}
                      </div>
                      {canModify && (
                        <div className="flex gap-2 ml-3">
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setEditingSupportChannelIndex(idx);
                              setIsSupportChannelDialogOpen(true);
                            }}
                          >
                            <Pencil className="h-4 w-4" />
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => handleDeleteSupportChannel(idx)}
                            className="text-destructive hover:text-destructive"
                          >
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-sm text-muted-foreground">{t('data-products:details.supportChannels.noChannels')}</p>
              )}
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Authoritative Definitions (read-only provenance from imported product YAML).
          Large-view only, mirroring the contract detail view. */}
      <SectionGate section="authoritative-definitions" resetKey={productId} render={sectionRender('authoritative-definitions')}>
        {() => (
          product.authoritativeDefinitions && product.authoritativeDefinitions.length > 0 && (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>Authoritative Definitions ({product.authoritativeDefinitions.length})</span>
              </CardTitle>
              <CardDescription>ODPS authoritative sources for this product</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="space-y-2">
                {product.authoritativeDefinitions.map((def, idx) => (
                  <div key={idx} className="border rounded p-3">
                    <Badge variant="outline">{def.type}</Badge>
                    <div className="text-sm mt-1">
                      <a href={def.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline break-all">{def.url}</a>
                    </div>
                    {def.description && <div className="text-sm text-muted-foreground mt-1">{def.description}</div>}
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Custom Properties (read-only provenance from imported product YAML).
          Large-view only, mirroring the contract detail view. The ODPS API
          returns customProperties as an array of {property, value}; null values
          may arrive as the literal string "null" from the importer, so treat
          both null and "null" as empty. */}
      <SectionGate section="custom-properties" resetKey={productId} render={sectionRender('custom-properties')}>
        {() => (
          product.customProperties && product.customProperties.length > 0 && (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>Custom Properties ({product.customProperties.length})</span>
              </CardTitle>
              <CardDescription>Additional metadata from the imported product profile</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="space-y-2">
                {product.customProperties.map((prop, idx) => {
                  const v = prop.value;
                  const isEmpty = v === null || v === undefined || v === '' || v === 'null';
                  const display = isEmpty ? null : (typeof v === 'object' ? JSON.stringify(v) : String(v));
                  return (
                    <div key={idx} className="flex items-start justify-between gap-3 border rounded p-3">
                      <div className="font-medium text-sm break-all">{prop.property}</div>
                      {isEmpty
                        ? <span className="text-sm text-muted-foreground italic">null</span>
                        : <span className="text-sm font-mono break-all text-right">{display}</span>}
                    </div>
                  );
                })}
              </div>
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Entity Relationships Panel (tree-based with drill-down) */}
      <SectionGate section="entity-relationships" resetKey={productId} render={sectionRender('entity-relationships')}>
        {(onContentState) => (
          (
            <EntityTreePanel
              onContentState={onContentState}
              entityType="DataProduct"
              entityId={productId!}
              title={t('data-products:details.relatedEntities.title')}
              canEdit={canModify}
            />
          )
        )}
      </SectionGate>

      {/* Costs Panel */}
      <SectionGate section="costs" resetKey={productId} render={sectionRender('costs')}>
        {(onContentState) => (
          (
            <EntityCostsPanel entityId={productId!} entityType="data_product" onContentState={onContentState} />
          )
        )}
      </SectionGate>

      {/* Quality Panel */}
      <SectionGate section="quality" resetKey={productId} render={sectionRender('quality')}>
        {(onContentState) => (
          (
            <EntityQualityPanel entityId={productId!} entityType="data_product" productAggregation onContentState={onContentState} />
          )
        )}
      </SectionGate>

      {/* Ratings Panel */}
      <SectionGate section="ratings" resetKey={productId} render={sectionRender('ratings')}>
        {() => (
          (
            <RatingPanel
              entityType="data_product"
              entityId={productId!}
              title={t('data-products:details.ratings.title')}
              showDistribution
              allowSubmit={canRead}
            />
          )
        )}
      </SectionGate>

      {/* Metadata Panel */}
      <SectionGate section="metadata" resetKey={productId} render={sectionRender('metadata')}>
        {(onContentState) => (
          (
            <EntityMetadataPanel entityId={productId!} entityType="data_product" onContentState={onContentState} />
          )
        )}
      </SectionGate>

      {/* Lineage Editor */}
      {productId && product && (
        <LineageEditor
          isOpen={isLineageEditorOpen}
          onOpenChange={setIsLineageEditorOpen}
          entityType="DataProduct"
          entityId={productId}
          entityName={product.name || productId}
          onSuccess={() => fetchProductDetails()}
        />
      )}

      {/* Dialogs */}
      <DataProductCreateDialog
        open={isEditDialogOpen}
        onOpenChange={setIsEditDialogOpen}
        onSuccess={() => {
          setIsEditDialogOpen(false);
          fetchProductDetails();
        }}
        onVersioningConflict={(update, detail) => {
          // The edit dialog stays open under the conflict dialog, so cancelling keeps
          // the edits. The refused update is kept for "update in place".
          setPendingUpdate(update);
          setVersioningAnalysis(detail.change_analysis);
          setVersioningUserCanOverride(detail.user_can_override);
          setIsVersioningDialogOpen(true);
        }}
        product={product || undefined}
        mode="edit"
      />

      <CreateVersionDialog
        isOpen={isVersionDialogOpen}
        onOpenChange={setIsVersionDialogOpen}
        onSubmit={submitNewVersion}
        currentVersion={product.version || '1.0.0'}
        productTitle={product.info?.title || product.id || ''}
      />

      <ConceptSelectDialog
        isOpen={iriDialogOpen}
        onOpenChange={setIriDialogOpen}
        onSelect={addIri}
        mappingSource={
          product?.id
            ? {
                entity_type: 'data_product',
                entity_id: product.id,
                ...(product.info?.title ? { name: product.info.title } : {}),
              }
            : undefined
        }
      />

      <RequestProductActionDialog
        isOpen={isRequestDialogOpen}
        onOpenChange={setIsRequestDialogOpen}
        productId={productId!}
        productName={product.name}
        productStatus={product.status}
        onSuccess={() => fetchProductDetails()}
        canDirectStatusChange={canWrite || canAdmin}
      />

      {/* Commit Draft Dialog */}
      <CommitDraftDialog
        isOpen={isCommitDraftDialogOpen}
        onOpenChange={setIsCommitDraftDialogOpen}
        productId={productId!}
        productName={product.name}
        onSuccess={() => fetchProductDetails()}
      />

      {/* Subscription approval wizard */}
      {subscriptionWizardOpen && productId && subscriptionWorkflowId && (
        <ApprovalWizardDialog
          isOpen={subscriptionWizardOpen}
          onOpenChange={setSubscriptionWizardOpen}
          entityType="data_product"
          entityId={productId}
          preselectedWorkflowId={subscriptionWorkflowId}
          completionAction="subscribe"
          autoStartWithPreselected
          onComplete={handleSubscriptionWizardComplete}
        />
      )}

      {/* Nested Entity Form Dialogs */}
      <InputPortFormDialog
        isOpen={isInputPortDialogOpen}
        onOpenChange={(open) => {
          setIsInputPortDialogOpen(open);
          if (!open) setEditingInputPortIndex(null);
        }}
        onSubmit={editingInputPortIndex !== null ? handleUpdateInputPort : handleAddInputPort}
        initial={editingInputPortIndex !== null ? product?.inputPorts?.[editingInputPortIndex] : undefined}
      />

      <OutputPortFormDialog
        isOpen={isOutputPortDialogOpen}
        onOpenChange={(open) => {
          setIsOutputPortDialogOpen(open);
          if (!open) setEditingOutputPortIndex(null);
        }}
        onSubmit={editingOutputPortIndex !== null ? handleUpdateOutputPort : handleAddOutputPort}
        product={product || undefined}
        initial={editingOutputPortIndex !== null ? product?.outputPorts?.[editingOutputPortIndex] : undefined}
      />

      <ManagementPortFormDialog
        isOpen={isManagementPortDialogOpen}
        onOpenChange={(open) => {
          setIsManagementPortDialogOpen(open);
          if (!open) setEditingManagementPortIndex(null);
        }}
        onSubmit={editingManagementPortIndex !== null ? handleUpdateManagementPort : handleAddManagementPort}
        initial={editingManagementPortIndex !== null ? product?.managementPorts?.[editingManagementPortIndex] : undefined}
      />

      <TeamMemberFormDialog
        isOpen={isTeamMemberDialogOpen}
        onOpenChange={(open) => {
          setIsTeamMemberDialogOpen(open);
          if (!open) setEditingTeamMemberIndex(null);
        }}
        onSubmit={editingTeamMemberIndex !== null ? handleUpdateTeamMember : handleAddTeamMember}
        initial={editingTeamMemberIndex !== null ? product?.team?.members?.[editingTeamMemberIndex] : undefined}
      />

      <SupportChannelFormDialog
        isOpen={isSupportChannelDialogOpen}
        onOpenChange={(open) => {
          setIsSupportChannelDialogOpen(open);
          if (!open) setEditingSupportChannelIndex(null);
        }}
        onSubmit={editingSupportChannelIndex !== null ? handleUpdateSupportChannel : handleAddSupportChannel}
        initial={editingSupportChannelIndex !== null ? product?.support?.[editingSupportChannelIndex] : undefined}
      />

      {/* ODPS v1.0.0 Import/Export */}
      <ImportExportDialog
        isOpen={isImportExportDialogOpen}
        onOpenChange={setIsImportExportDialogOpen}
        currentProduct={product}
      />


      {/* Link Contract to Port Dialog */}
      <LinkContractToPortDialog
        isOpen={isLinkContractDialogOpen}
        onOpenChange={setIsLinkContractDialogOpen}
        productId={productId!}
        portIndex={selectedPortForLinking!}
        currentPort={selectedPortForLinking !== null ? product?.outputPorts?.[selectedPortForLinking] : undefined}
        onSuccess={() => {
          fetchProductDetails();
          setIsLinkContractDialogOpen(false);
          setSelectedPortForLinking(null);
        }}
      />

      {/* Versioning Recommendation Dialog */}
      <VersioningRecommendationDialog
        isOpen={isVersioningDialogOpen}
        onOpenChange={(open) => {
          setIsVersioningDialogOpen(open);
          if (!open) {
            setPendingUpdate(null);
            setVersioningAnalysis(null);
          }
        }}
        analysis={versioningAnalysis}
        userCanOverride={versioningUserCanOverride}
        onUpdateInPlace={handleVersioningUpdateInPlace}
        onCreateNewVersion={handleVersioningCreateNewVersion}
      />

      <DirectCertifyDialog
        open={certifyDialogOpen}
        onOpenChange={setCertifyDialogOpen}
        certificationLevels={certificationLevels}
        selectedLevelOrder={selectedCertifyLevel}
        onSelectedLevelOrderChange={setSelectedCertifyLevel}
        isSubmitting={lifecycleActionSubmitting}
        onConfirm={handleDirectCertify}
      />
      <DirectPublishDialog
        open={publishDialogOpen}
        onOpenChange={setPublishDialogOpen}
        selectedScope={selectedPublishScope}
        onSelectedScopeChange={setSelectedPublishScope}
        isSubmitting={lifecycleActionSubmitting}
        onConfirm={handleDirectPublish}
      />

      {productId && (
        <ComplianceModal
          open={complianceModalOpen}
          onOpenChange={setComplianceModalOpen}
          entityType="data_product"
          entityId={productId}
          canWrite={canWriteCompliance}
          onSaved={async () => {
            try {
              const resp = await get<ComplianceCompleteness>(
                `/api/compliance-templates/entities/data_product/${productId}/completeness`,
              );
              const c = resp.data;
              setComplianceMissingCount(c?.applicable && !c.passed ? (c.missing?.length ?? 0) : 0);
            } catch {
              /* advisory only; ignore */
            }
          }}
        />
      )}
    </div>
  );
}
