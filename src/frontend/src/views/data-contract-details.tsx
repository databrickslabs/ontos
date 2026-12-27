import { useEffect, useState, useCallback, useMemo, useRef } from 'react'
import { buildContractMetadataUpdate } from '@/lib/contract-metadata-payload'
import { contractDomainErrorText } from '@/lib/contract-domain-error'
import { useParams, useNavigate, useLocation } from 'react-router-dom'
import DeprecationNotice from '@/components/common/deprecation-notice'
import { useTranslation } from 'react-i18next'
import type { TFunction } from 'i18next'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertCircle, Download, Pencil, Trash2, ArrowLeft, FileText, KeyRound, CopyPlus, Plus,
  Shapes, Columns2, Database, Sparkles, Package, ShieldCheck, Globe, Link2, ArrowUpCircle,
} from 'lucide-react'
import {
  DetailHeaderSkeleton,
  PanelSkeleton,
  SkeletonLine,
  TableSkeleton,
} from '@/components/common/list-view-skeleton'
import { Badge } from '@/components/ui/badge'
import { Label } from '@/components/ui/label'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { DataTable } from '@/components/ui/data-table'
import { ColumnDef } from '@tanstack/react-table'
import { useToast } from '@/hooks/use-toast'
import EntityMetadataPanel from '@/components/metadata/entity-metadata-panel'
import EntityQualityPanel from '@/components/quality/entity-quality-panel'
import EntityCostsPanel from '@/components/costs/entity-costs-panel'
import { RatingPanel } from '@/components/ratings'
import { DATA_CONTRACT_SECTIONS, VIEW_MODES, getSectionRender, type ViewMode } from '@/lib/detail-sections'
import { SectionGate } from '@/components/common/section-gate'
import { OwnershipPanel } from '@/components/common/ownership-panel'
import { EntityTreePanel } from '@/components/common/entity-tree-panel'
import { MaturityInline } from '@/components/common/maturity-inline'
import { CommentSidebar } from '@/components/comments'
import ConceptSelectDialog from '@/components/semantic/concept-select-dialog'
import LinkedConceptChips from '@/components/semantic/linked-concept-chips'
import ConceptLink from '@/components/semantic/concept-link'
import TagChip from '@/components/ui/tag-chip'
import { useDomains } from '@/hooks/use-domains'
import { usePermissions } from '@/stores/permissions-store'
import { useUserStore } from '@/stores/user-store'
import { FeatureAccessLevel } from '@/types/settings'
import type { EntitySemanticLink } from '@/types/semantic-link'
import { useEntitySemanticLinks } from '@/hooks/use-entity-semantic-links'
import type { DataContract, SchemaObject, QualityRule, QualityRuleValidation, TeamMember, ServerConfig, SLARequirements } from '@/types/data-contract'
import useBreadcrumbStore from '@/stores/breadcrumb-store'
import { useJobCapabilitiesStore } from '@/stores/job-capabilities-store'
import RequestContractActionDialog from '@/components/data-contracts/request-contract-action-dialog'
import CreateVersionDialog from '@/components/data-products/create-version-dialog'
import DataContractBasicFormDialog from '@/components/data-contracts/data-contract-basic-form-dialog'
import SchemaFormDialog from '@/components/data-contracts/schema-form-dialog'
import QualityRuleFormDialog from '@/components/data-contracts/quality-rule-form-dialog'
import QualityRuleValidationPanel from '@/components/data-contracts/quality-rule-validation'
import QualityChecksRun from '@/components/data-contracts/quality-checks-run'
import TeamMemberFormDialog from '@/components/data-contracts/team-member-form-dialog'
import ServerConfigFormDialog from '@/components/data-contracts/server-config-form-dialog'
import SLAFormDialog from '@/components/data-contracts/sla-form-dialog'
import ContractContextSection from '@/components/data-contracts/contract-context-section'
import { hasContractContext } from '@/components/data-contracts/contract-context'
import InferFromCatalogDialog from '@/components/data-contracts/infer-from-catalog-dialog'
import type { CatalogSchemaResult } from '@/components/data-contracts/infer-from-catalog-dialog'
import InferFromAssetDialog from '@/components/data-contracts/infer-from-asset-dialog'
import type { InferredSchemaObject } from '@/components/data-contracts/infer-from-asset-dialog'
import CreateFromContractDialog from '@/components/data-products/create-from-contract-dialog'
import DqxSchemaSelectDialog from '@/components/data-contracts/dqx-schema-select-dialog'
import DqxSuggestionsDialog from '@/components/data-contracts/dqx-suggestions-dialog'
import AuthoritativeDefinitionFormDialog from '@/components/data-contracts/authoritative-definition-form-dialog'
import LinkProductToContractDialog from '@/components/data-contracts/link-product-to-contract-dialog'
import VersioningRecommendationDialog from '@/components/common/versioning-recommendation-dialog'
import CustomPropertyFormDialog from '@/components/data-contracts/custom-property-form-dialog'
import CommitDraftDialog from '@/components/data-contracts/commit-draft-dialog'
import UpgradeVersionDialog from '@/components/data-contracts/upgrade-version-dialog'
import { canUpgradeOdcsVersion } from '@/lib/odcs-versions'
import VersionNavigator from '@/components/common/version-navigator'
import { contractActionErrorText } from '@/lib/contract-action-error'
import type { DataProduct } from '@/types/data-product'
import { ContentSkeleton } from '@/components/common/content-skeleton'
import type { DataProfilingRun } from '@/types/data-contract'
import { useCopilotContext } from '@/hooks/use-copilot-context'
import { useApi } from '@/hooks/use-api'
import { contractDraftErrorText, contractVersionErrorText } from '@/lib/contract-version-error'
import CertificationBadge from '@/components/common/certification-badge'
import PublicationScopeBadge from '@/components/common/publication-scope-badge'
import { DirectCertifyDialog, DirectPublishDialog } from '@/components/common/direct-lifecycle-dialogs'
import EntityLifecycleStatus from '@/components/lifecycle/entity-lifecycle-status'
import {
  awaitsReviewDecision, contractEditableInPlace, isActiveStage, isContractPublishable,
} from '@/lib/lifecycle-stages'
import { useLifecycleStageGroups } from '@/hooks/use-lifecycle-stage-groups'
import type { CertificationLevel, PublicationScope } from '@/types/lifecycle'
import { userHasApprovalPrivilege } from '@/lib/permissions'
import { contractActionVisibility, isContractPersonalDraft, isDraftOwner } from '@/lib/action-visibility'
import { ApprovalEntity } from '@/types/settings'
import { apiErrorOf, statusChangeErrorText } from '@/lib/status-change-error'
import { odcsApiVersionErrorText } from '@/lib/odcs-api-version-error'
import { ActionSpinner } from '@/components/ui/action-spinner'


// View mode for filtering contract details sections
const VIEW_MODE_STORAGE_KEY = 'data-contract-view-mode'

// Define column structure for schema properties
type SchemaProperty = {
  name: string
  logicalType?: string
  logical_type?: string  // API response uses underscore
  required: boolean
  unique: boolean
  description?: string
  stableId?: string
  relationships?: { id?: string; type: string; to: string | string[]; from?: string | string[]; customProperties?: any[] }[]
}

// Define this as a function to access component state
const createSchemaPropertyColumns = (
  contract: DataContract | null,
  selectedSchemaIndex: number,
  propertyLinks: Record<string, EntitySemanticLink[]>,
  t: TFunction<readonly ["data-contracts", "common"]>,
): ColumnDef<SchemaProperty>[] => [
  {
    accessorKey: 'name',
    header: t('data-contracts:detailsView.columns.name', 'Column Name'),
    cell: ({ row }) => {
      const property = row.original
      const schemaName = contract?.schema?.[selectedSchemaIndex]?.name || ''
      const propertyKey = `${schemaName}#${property.name}`
      const links = propertyLinks[propertyKey] || []

      return (
        <div>
          <span className="font-mono font-medium">{property.name}</span>
          {property.stableId && (
            <span className="ml-2 text-[10px] font-mono text-muted-foreground/60" title={t('data-contracts:detailsView.stableIdTitle', 'ODCS StableId')}>{property.stableId}</span>
          )}
          {links.length > 0 && (
            <div className="text-xs text-muted-foreground mt-1 flex flex-wrap gap-2">
              {links.map((link, idx) => (
                <span key={idx} className="inline-flex items-center gap-1">
                  <Columns2 className="h-3 w-3" />
                  <ConceptLink iri={link.iri} label={link.label} />
                </span>
              ))}
            </div>
          )}
        </div>
      )
    },
  },
  {
    accessorKey: 'logicalType',
    header: t('data-contracts:detailsView.columns.dataType', 'Data Type'),
    cell: ({ row }) => {
      const property = row.original
      const logicalType = property.logicalType || (property as any).logical_type
      return (
        <Badge variant="secondary" className="text-xs">
          {logicalType || '-'}
        </Badge>
      )
    },
  },
  {
    accessorKey: 'required',
    header: t('data-contracts:detailsView.columns.required', 'Required'),
    cell: ({ row }) => (
      <span className="text-center block">
        {row.getValue('required') ? '✓' : '✗'}
      </span>
    ),
  },
  {
    accessorKey: 'unique',
    header: t('data-contracts:detailsView.columns.unique', 'Unique'),
    cell: ({ row }) => (
      <span className="text-center block">
        {row.getValue('unique') ? '✓' : '✗'}
      </span>
    ),
  },
  {
    id: 'fk',
    header: '',
    size: 32,
    cell: ({ row }) => {
      const rels = row.original.relationships
      if (!rels || rels.length === 0) return null
      return (
        <Popover>
          <PopoverTrigger asChild>
            <span className="cursor-pointer" title={t('data-contracts:detailsView.columns.fkRelationship', 'Foreign key relationship')}>
              <Link2 className="h-3.5 w-3.5 text-muted-foreground hover:text-foreground" />
            </span>
          </PopoverTrigger>
          <PopoverContent className="w-auto max-w-xs p-3" side="right">
            <div className="space-y-1.5">
              <p className="text-xs font-semibold">{t('data-contracts:detailsView.columns.relationships', 'Relationships')}</p>
              {rels.map((rel, i) => (
                <div key={i} className="text-xs flex items-center gap-1.5">
                  <Badge variant="outline" className="text-[10px] px-1 py-0">{rel.type}</Badge>
                  <span className="font-mono">→ {typeof rel.to === 'string' ? rel.to : JSON.stringify(rel.to)}</span>
                </div>
              ))}
            </div>
          </PopoverContent>
        </Popover>
      )
    },
  },
  {
    accessorKey: 'description',
    header: t('common:labels.description', 'Description'),
    cell: ({ row }) => (
      <span className="text-muted-foreground text-sm">
        {row.getValue('description') || '-'}
      </span>
    ),
  },
]

const formatDate = (dateString: string | undefined, fallback: string = 'N/A'): string => {
  if (!dateString) return fallback;
  try {
    return new Date(dateString).toLocaleString();
  } catch (e) {
    return 'Invalid Date';
  }
};

// Stands in for the linked products while they load (see ContentSkeleton)
const LINKED_PRODUCTS_SAMPLE: DataProduct[] = [
  { apiVersion: 'v1.0.0', kind: 'DataProduct', id: 'sample-1', status: 'active', name: 'Sample data product', version: '1.0.0', description: { purpose: 'A short sample purpose of this data product' } },
]

export default function DataContractDetails() {
  const { t } = useTranslation(['data-contracts', 'common'])
  const { contractId } = useParams<{ contractId: string }>()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const listPath = pathname.replace(/\/[^/]+$/, '')
  const productBasePath = '/data-products'
  const { toast } = useToast()
  const { getDomainName } = useDomains()
  const {
    getPermissionLevel,
    hasPermission,
    isLoading: permissionsLoading,
    availableRoles,
    appliedRoleId,
  } = usePermissions()
  const { post, get } = useApi()
  const { userInfo, fetchUserInfo } = useUserStore()

  const setStaticSegments = useBreadcrumbStore((state) => state.setStaticSegments)
  const setDynamicTitle = useBreadcrumbStore((state) => state.setDynamicTitle)

  const [contract, setContract] = useState<DataContract | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [isCommentSidebarOpen, setIsCommentSidebarOpen] = useState(false)
  const [iriDialogOpen, setIriDialogOpen] = useState(false)
  const [isRequestDialogOpen, setIsRequestDialogOpen] = useState(false)
  const [isVersionDialogOpen, setIsVersionDialogOpen] = useState(false)
  const [isVersioningDialogOpen, setIsVersioningDialogOpen] = useState(false)
  const [versioningAnalysis, setVersioningAnalysis] = useState<any>(null)
  const [versioningUserCanOverride, setVersioningUserCanOverride] = useState(false)
  const [pendingUpdate, setPendingUpdate] = useState<any>(null)
  // Linked concepts (contract, schema and column level): read only with semantic-models
  // Read-only, edited with Read/Write; without the read nothing is requested
  const {
    links, canRead: canReadConcepts, canWrite: canWriteConcepts, reload: reloadLinks,
  } = useEntitySemanticLinks('data_contract', contractId)
  const [selectedSchemaIndex, setSelectedSchemaIndex] = useState(0)
  const [schemaLinks, setSchemaLinks] = useState<Record<string, EntitySemanticLink[]>>({})
  const [propertyLinks, setPropertyLinks] = useState<Record<string, EntitySemanticLink[]>>({})
  // The contract last read, so fetchDetails knows a refresh from the first read
  const contractReadFor = useRef<string | null>(null)
  // Without the read, no schema or column links from before stay on the page
  useEffect(() => {
    if (!canReadConcepts) {
      setSchemaLinks({})
      setPropertyLinks({})
    }
  }, [canReadConcepts])

  // Lazy-loaded schema properties with pagination
  const [schemaProperties, setSchemaProperties] = useState<Record<string, SchemaProperty[]>>({})
  const [schemaPropTotal, setSchemaPropTotal] = useState<Record<string, number>>({})
  const [schemaPropPage, setSchemaPropPage] = useState<Record<string, number>>({})
  // Bumped by clearSchemaCache, so the selected schema's columns reload even
  // when the cache is cleared after the contract itself was reloaded
  const [schemaCacheVersion, setSchemaCacheVersion] = useState(0)
  const [loadingSchemaProps, setLoadingSchemaProps] = useState(false)
  const PROPS_PAGE_SIZE = 50

  // All properties for the edit dialog (fetched with limit=0, bypasses pagination)
  const [allSchemaProperties, setAllSchemaProperties] = useState<Record<string, SchemaProperty[]>>({})
  const [loadingEditProperties, setLoadingEditProperties] = useState(false)

  // Linked products state
  const [linkedProducts, setLinkedProducts] = useState<DataProduct[]>([])
  // Fetched on mount, so loading from the start (no "none yet" flash)
  const [loadingProducts, setLoadingProducts] = useState(true)
  // Only the first load shows the skeleton; a refetch (after linking or
  // creating a product) keeps the products already listed in place
  const linkedProductsFirstLoad = loadingProducts && linkedProducts.length === 0
  // The contract the last linked-products request was for; a response for
  // another contract (after switching in place) is dropped
  const linkedProductsFor = useRef<string | undefined>(undefined)
  // Another contract on the same page (e.g. from global search): drop the
  // previous one's products during render, so its skeleton shows at once
  const [productsContractId, setProductsContractId] = useState(contractId)
  if (productsContractId !== contractId) {
    setProductsContractId(contractId)
    setLinkedProducts([])
    setLoadingProducts(true)
  }
  const [isCreateProductDialogOpen, setIsCreateProductDialogOpen] = useState(false)

  // Team import state

  // Team metadata (ODCS v3.1.0)
  const [, setTeamMetadata] = useState<{ name?: string; description?: string }>({})
  const [teamMetaName, setTeamMetaName] = useState('')
  const [teamMetaDesc, setTeamMetaDesc] = useState('')
  // Link product dialog state
  const [isLinkProductDialogOpen, setIsLinkProductDialogOpen] = useState(false)

  // Commit draft dialog state
  const [isCommitDraftDialogOpen, setIsCommitDraftDialogOpen] = useState(false)
  const [isUpgradeDialogOpen, setIsUpgradeDialogOpen] = useState(false)

  const [certificationLevels, setCertificationLevels] = useState<CertificationLevel[]>([])
  const [certifyDialogOpen, setCertifyDialogOpen] = useState(false)
  const [publishDialogOpen, setPublishDialogOpen] = useState(false)
  const [selectedCertifyLevel, setSelectedCertifyLevel] = useState<number | null>(null)
  const [selectedPublishScope, setSelectedPublishScope] = useState<PublicationScope>('organization')
  const [lifecycleActionSubmitting, setLifecycleActionSubmitting] = useState(false)
  // Runs of the authored quality rules that ended (#2236): reloads the measurements
  const [qualityRunsEnded, setQualityRunsEnded] = useState(0)

  // Admin permission check — admins can edit/delete regardless of status
  const contractPermissionLevel = getPermissionLevel('data-contracts')
  const isContractAdmin = contractPermissionLevel === FeatureAccessLevel.ADMIN || contractPermissionLevel === FeatureAccessLevel.FULL
  const canWriteContracts =
    !permissionsLoading && hasPermission('data-contracts', FeatureAccessLevel.READ_WRITE)
  const canRead =
    !permissionsLoading && hasPermission('data-contracts', FeatureAccessLevel.READ_ONLY)
  const canApproveContractLifecycle = userHasApprovalPrivilege(
    ApprovalEntity.CONTRACTS,
    userInfo?.groups,
    availableRoles,
    appliedRoleId,
    userInfo?.email
  )

  // Computed properties for status-based editability
  // Admins bypass status restrictions; others need draft/proposed
  // Editable in place in a draft stage or the stage submit-review reaches (draft /
  // proposed by default), the backend's editable_in_place
  const { groups: contractGroups } = useLifecycleStageGroups('data_contract')
  const canEditInPlace = isContractAdmin
    || !!(contract?.status && contractEditableInPlace(contract, contractGroups))
  // A personal draft: an owner stamp in the draft stage, not a stale stamp on a
  // contract that moved on (#2002)
  const isPersonalDraft = isContractPersonalDraft(contract)
  // Contract is read-only if it's not editable and not a personal draft
  const isReadOnly = !canEditInPlace
  // Header actions: status AND the caller's permission (#1730)
  const contractActions = contractActionVisibility({
    status: contract?.status,
    canWrite: canWriteContracts,
    canApprove: canApproveContractLifecycle,
    canEditInPlace,
    isPersonalDraft,
    isDraftOwner: isDraftOwner(contract?.draftOwnerId, userInfo),
    statusCategory: contract?.status_category,
    awaitingReview: contract ? awaitsReviewDecision(contract, contractGroups) : false,
  })

  // View mode state for filtering sections - initialize from localStorage
  const [viewMode, setViewMode] = useState<ViewMode>(() => {
    const stored = localStorage.getItem(VIEW_MODE_STORAGE_KEY)
    if (stored && (VIEW_MODES as ReadonlyArray<string>).includes(stored)) {
      return stored as ViewMode
    }
    return 'minimal' // Default, will be updated by getDefaultViewMode effect if needed
  })

  // Authoritative Definitions state (contract-level)
  type AuthoritativeDefinition = { id: string; url: string; type: string }
  const [contractAuthDefs, setContractAuthDefs] = useState<AuthoritativeDefinition[]>([])
  const [editingContractAuthDefIndex, setEditingContractAuthDefIndex] = useState<number | null>(null)

  // Authoritative Definitions state (schema-level) - keyed by schema ID
  const [schemaAuthDefs, setSchemaAuthDefs] = useState<Record<string, AuthoritativeDefinition[]>>({})
  const [editingSchemaAuthDef, setEditingSchemaAuthDef] = useState<{ schemaId: string; index: number } | null>(null)
  const [isSchemaAuthDefFormOpen, setIsSchemaAuthDefFormOpen] = useState(false)
  const [activeSchemaIdForAuthDef, setActiveSchemaIdForAuthDef] = useState<string | null>(null)

  // Authoritative Definitions state (property-level) - keyed by propertyId
  const [propertyAuthDefs, setPropertyAuthDefs] = useState<Record<string, AuthoritativeDefinition[]>>({})
  const [editingPropertyAuthDef, setEditingPropertyAuthDef] = useState<{ schemaId: string; propertyId: string; index: number } | null>(null)
  const [isPropertyAuthDefFormOpen, setIsPropertyAuthDefFormOpen] = useState(false)
  const [_activePropertyForAuthDef, _setActivePropertyForAuthDef] = useState<{ schemaId: string; propertyId: string } | null>(null)

  // Dialog states for CRUD operations
  const [isInferFromCatalogOpen, setIsInferFromCatalogOpen] = useState(false)
  const [isInferFromAssetOpen, setIsInferFromAssetOpen] = useState(false)
  const [isBasicFormOpen, setIsBasicFormOpen] = useState(false)
  const [isSchemaFormOpen, setIsSchemaFormOpen] = useState(false)
  const [isQualityRuleFormOpen, setIsQualityRuleFormOpen] = useState(false)
  const [isTeamMemberFormOpen, setIsTeamMemberFormOpen] = useState(false)
  const [isServerConfigFormOpen, setIsServerConfigFormOpen] = useState(false)
  const [isSLAFormOpen, setIsSLAFormOpen] = useState(false)
  const [isContractAuthDefFormOpen, setIsContractAuthDefFormOpen] = useState(false)
  const [isCustomPropertyFormOpen, setIsCustomPropertyFormOpen] = useState(false)
  const [editingCustomPropertyKey, setEditingCustomPropertyKey] = useState<string | null>(null)

  // Schema inference state
  const [isInferringSchema, setIsInferringSchema] = useState(false)

  // DQX Profiling states
  const [isDqxSchemaSelectOpen, setIsDqxSchemaSelectOpen] = useState(false)
  const [isDqxSuggestionsOpen, setIsDqxSuggestionsOpen] = useState(false)
  const [selectedProfileRunId, setSelectedProfileRunId] = useState<string | null>(null)
  const [latestProfileRun, setLatestProfileRun] = useState<DataProfilingRun | null>(null)
  const [pendingSuggestionsCount, setPendingSuggestionsCount] = useState(0)
  const [isProfilingRunning, setIsProfilingRunning] = useState(false)
  const [isRequestingDqxJob, setIsRequestingDqxJob] = useState(false)

  // The DQX profiling button is backed by a background job an admin has to enable;
  // without it, clicking through only produces an error.
  const fetchJobCapabilities = useJobCapabilitiesStore(state => state.fetchCapabilities)
  const isDqxJobInstalled = useJobCapabilitiesStore(state => state.isWorkflowInstalled('dqx_profile_datasets'))
  const canRequestJobEnablement = useJobCapabilitiesStore(state => state.enablementRequestsAllowed)
  const requestJobEnablement = useJobCapabilitiesStore(state => state.requestEnablement)

  // Editing states
  const [editingSchemaIndex, setEditingSchemaIndex] = useState<number | null>(null)
  const [editingQualityRuleIndex, setEditingQualityRuleIndex] = useState<number | null>(null)
  const [editingTeamMemberIndex, setEditingTeamMemberIndex] = useState<number | null>(null)
  const [editingServerIndex, setEditingServerIndex] = useState<number | null>(null)

  useCopilotContext(
    'Data Contract Details',
    `/data-contracts/${contractId}`,
    contract ? { type: 'data_contract', name: contract.name || 'Unnamed', id: contractId || '' } : null,
  )

  const fetchLinkedProducts = async () => {
    if (!contractId) {
      setLoadingProducts(false)
      return
    }
    const forContract = contractId
    linkedProductsFor.current = forContract
    const isCurrent = () => linkedProductsFor.current === forContract
    setLoadingProducts(true)
    try {
      const response = await fetch(`/api/data-products/by-contract/${forContract}`)
      if (response.ok) {
        const data = await response.json()
        if (isCurrent()) setLinkedProducts(Array.isArray(data) ? data : [])
      } else if (isCurrent()) {
        setLinkedProducts([])
      }
    } catch (e) {
      console.warn('Failed to fetch linked products:', e)
      if (isCurrent()) setLinkedProducts([])
    } finally {
      if (isCurrent()) setLoadingProducts(false)
    }
  }


  const fetchContractAuthDefs = async () => {
    if (!contractId) return
    try {
      const response = await fetch(`/api/data-contracts/${contractId}/authoritative-definitions`)
      if (response.ok) {
        const data = await response.json()
        setContractAuthDefs(Array.isArray(data) ? data : [])
      } else {
        setContractAuthDefs([])
      }
    } catch (e) {
      console.warn('Failed to fetch contract authoritative definitions:', e)
      setContractAuthDefs([])
    }
  }

  const fetchSchemaAuthDefs = async (schemaId: string) => {
    if (!contractId) return
    try {
      const response = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaId)}/authoritative-definitions`)
      if (response.ok) {
        const data = await response.json()
        setSchemaAuthDefs(prev => ({ ...prev, [schemaId]: Array.isArray(data) ? data : [] }))
      } else {
        setSchemaAuthDefs(prev => ({ ...prev, [schemaId]: [] }))
      }
    } catch (e) {
      console.warn("Failed to fetch schema authoritative definitions for", schemaId, ":", e)
      setSchemaAuthDefs(prev => ({ ...prev, [schemaId]: [] }))
    }
  }

  const fetchSelectedSchemaAuthDefs = () => {
    if (!contract?.schema || contract.schema.length === 0) return
    const schema = contract.schema[selectedSchemaIndex]
    if (!schema) return
    const schemaId = (schema as any).id || schema.name
    if (schemaId && !schemaAuthDefs[schemaId]) {
      fetchSchemaAuthDefs(schemaId)
    }
  }

  const fetchSchemaSemanticLinks = useCallback(async (schemaName: string) => {
    if (!contractId || !schemaName || !canReadConcepts) return
    try {
      const schemaEntityId = `${contractId}#${schemaName}`
      const schemaLinksRes = await fetch(`/api/semantic-links/entity/data_contract_schema/${encodeURIComponent(schemaEntityId)}`)
      if (schemaLinksRes.ok) {
        const data = await schemaLinksRes.json()
        setSchemaLinks(prev => ({ ...prev, [schemaName]: Array.isArray(data) ? data : [] }))
      }
    } catch (e) {
      console.warn('Failed to fetch schema links for', schemaName, ':', e)
    }
  }, [contractId, canReadConcepts])

  // Fetch column-level concept assignments for a schema in one call. Links are
  // stored with entity_id "{contractId}#{schema}#{property}"; we key state by
  // "{schema}#{property}" to match the column renderer (see propertyLinks use).
  const fetchPropertySemanticLinks = useCallback(async (schemaName: string) => {
    if (!contractId || !schemaName || !canReadConcepts) return
    try {
      const prefix = `${contractId}#${schemaName}#`
      const res = await fetch(`/api/semantic-links/entity-prefix/data_contract_property/${encodeURIComponent(prefix)}`)
      if (!res.ok) return
      const data = await res.json()
      const byKey: Record<string, EntitySemanticLink[]> = {}
      for (const link of (Array.isArray(data) ? data : [])) {
        // entity_id: "{contractId}#{schema}#{property}" -> key "{schema}#{property}"
        const parts = String(link.entity_id).split('#')
        const propName = parts.slice(2).join('#')
        if (!propName) continue
        const key = `${schemaName}#${propName}`
        ;(byKey[key] = byKey[key] || []).push(link)
      }
      // The prefix response is the authoritative full set for this schema, so
      // replace every "{schemaName}#*" entry rather than merging — otherwise a
      // property whose last assignment was removed would keep showing a stale
      // link until a full reload.
      setPropertyLinks(prev => {
        const next: Record<string, EntitySemanticLink[]> = {}
        for (const [key, value] of Object.entries(prev)) {
          if (!key.startsWith(`${schemaName}#`)) next[key] = value
        }
        return { ...next, ...byKey }
      })
    } catch (e) {
      console.warn('Failed to fetch property links for', schemaName, ':', e)
    }
  }, [contractId, canReadConcepts])

  const fetchSchemaProperties = useCallback(async (schemaName: string, page: number = 0) => {
    if (!contractId || !schemaName) return
    setLoadingSchemaProps(true)
    try {
      const skip = page * PROPS_PAGE_SIZE
      const res = await fetch(
        `/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaName)}/properties?skip=${skip}&limit=${PROPS_PAGE_SIZE}`
      )
      if (res.ok) {
        const data = await res.json()
        const items = data.items ?? []
        setSchemaProperties(prev => ({ ...prev, [schemaName]: items }))
        setSchemaPropTotal(prev => ({ ...prev, [schemaName]: data.total ?? 0 }))
        setSchemaPropPage(prev => ({ ...prev, [schemaName]: page }))
      }
    } catch (e) {
      console.warn('Failed to fetch schema properties for', schemaName, ':', e)
    } finally {
      setLoadingSchemaProps(false)
    }
  }, [contractId, fetchSchemaSemanticLinks])

  const fetchAllSchemaProperties = useCallback(async (schemaName: string): Promise<SchemaProperty[]> => {
    if (!contractId || !schemaName) return []
    setLoadingEditProperties(true)
    try {
      const res = await fetch(
        `/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaName)}/properties?skip=0&limit=0`
      )
      if (res.ok) {
        const data = await res.json()
        const items: SchemaProperty[] = data.items ?? []
        setAllSchemaProperties(prev => ({ ...prev, [schemaName]: items }))
        return items
      }
    } catch (e) {
      console.warn('Failed to fetch all schema properties for', schemaName, ':', e)
    } finally {
      setLoadingEditProperties(false)
    }
    return []
  }, [contractId])

  const fetchDetails = async () => {
    if (!contractId) return
    setLoading(true)
    setError(null)
    setDynamicTitle(t('common:actions.loading', 'Loading...'))
    try {
      const contractRes = await fetch(`/api/data-contracts/${contractId}`)

      if (!contractRes.ok) throw new Error(t('data-contracts:detailsView.errors.loadContractFailed', 'Failed to load contract'))
      const contractData: DataContract = await contractRes.json()
      console.log('[DEBUG] Contract data loaded:', {
        id: contractData.id,
        name: contractData.name,
        owner_team_id: contractData.owner_team_id,
        hasOwnerTeamId: !!contractData.owner_team_id,
        schema: contractData.schema,
        schemaCount: contractData.schema?.length
      })
      setContract(contractData)
      setDynamicTitle(contractData.name)
      // The hook reads the links when the contract opens. A refresh reads them again,
      // because a save can add links (authoritative definitions).
      if (contractReadFor.current === contractId) await reloadLinks()
      contractReadFor.current = contractId

      // Fetch team metadata (ODCS v3.1.0)
      try {
        const tmRes = await fetch(`/api/data-contracts/${contractId}/team-metadata`)
        if (tmRes.ok) {
          const tm = await tmRes.json()
          setTeamMetadata(tm || {})
          setTeamMetaName(tm?.name || '')
          setTeamMetaDesc(tm?.description || '')
        }
      } catch { /* ignore */ }

      // Schema and property semantic links are now fetched on-demand
      // when the user selects a schema (see fetchSchemaSemanticLinks)
    } catch (e) {
      setError(e instanceof Error ? e.message : t('data-contracts:detailsView.errors.loadFailed', 'Failed to load'))
      setDynamicTitle(t('common:status.error', 'Error'))
    } finally {
      setLoading(false)
    }
  }

  const handleDirectCertify = async () => {
    if (!contractId || selectedCertifyLevel == null) return
    setLifecycleActionSubmitting(true)
    try {
      const response = await post<unknown>(`/api/data-contracts/${contractId}/certify`, {
        certification_level: selectedCertifyLevel,
      })
      if (response.error) {
        throw new Error(typeof response.error === 'string' ? response.error : t('data-contracts:detailsView.errors.certifyFailed', 'Certify failed'))
      }
      toast({ title: t('data-contracts:detailsView.toast.certifiedTitle', 'Certified'), description: t('data-contracts:detailsView.toast.certifiedDesc', 'Certification level has been applied.') })
      setCertifyDialogOpen(false)
      await fetchDetails()
    } catch (err) {
      const msg = err instanceof Error ? err.message : t('data-contracts:detailsView.errors.certifyFailedGeneric', 'Failed to certify')
      toast({ title: t('common:status.error', 'Error'), description: msg, variant: 'destructive' })
    } finally {
      setLifecycleActionSubmitting(false)
    }
  }

  const handleDirectPublish = async () => {
    if (!contractId) return
    setLifecycleActionSubmitting(true)
    try {
      const response = await post<unknown>(`/api/data-contracts/${contractId}/set-publication-scope`, {
        scope: selectedPublishScope,
      })
      if (response.error) {
        // A before_publish gate's reasons (e.g. waiting for approval) in the user's language
        throw new Error(statusChangeErrorText(response, t, 'data-contracts') || t('data-contracts:detailsView.errors.publishScopeUpdateFailed', 'Publish scope update failed'))
      }
      toast({ title: t('data-contracts:detailsView.toast.publicationUpdatedTitle', 'Publication updated'), description: t('data-contracts:detailsView.toast.publicationUpdatedDesc', 'Publication scope has been saved.') })
      setPublishDialogOpen(false)
      await fetchDetails()
    } catch (err) {
      const msg = err instanceof Error ? err.message : t('data-contracts:detailsView.errors.publishScopeFailed', 'Failed to set publication scope')
      toast({ title: t('common:status.error', 'Error'), description: msg, variant: 'destructive' })
    } finally {
      setLifecycleActionSubmitting(false)
    }
  }

  // DQX Profiling handlers - defined early to be used in initial useEffect
  const fetchProfileRuns = useCallback(async () => {
    if (!contractId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/profile-runs`)
      if (res.ok) {
        const runs: DataProfilingRun[] = await res.json()
        if (runs.length > 0) {
          const latest = runs[0]
          const wasRunning = isProfilingRunning
          
          setLatestProfileRun(latest)
          setPendingSuggestionsCount(latest.suggestion_counts?.pending || 0)
          
          // Check if profiling is still running. Nothing can advance a run while the
          // DQX job is not installed, so a lingering 'pending'/'running' record is
          // stale (e.g. left behind by an earlier failed start) rather than live work.
          const isRunning =
            (latest.status === 'running' || latest.status === 'pending') && isDqxJobInstalled
          setIsProfilingRunning(isRunning)
          
          // Notify when profiling completes
          if (wasRunning && !isRunning && latest.status === 'completed') {
            const suggestionsCount = latest.suggestion_counts?.pending || 0
            if (suggestionsCount > 0) {
              toast({
                title: t('data-contracts:detailsView.toast.dqxCompleteTitle', 'DQX Profiling Complete'),
                description: t('data-contracts:detailsView.toast.dqxSuggestionsAvailable', '{{count}} quality check suggestions available for review.', { count: suggestionsCount })
              })
            } else {
              toast({
                title: t('data-contracts:detailsView.toast.dqxCompleteTitle', 'DQX Profiling Complete'),
                description: t('data-contracts:detailsView.toast.dqxNoSuggestions', 'Profiling completed but no suggestions were generated.')
              })
            }
          } else if (wasRunning && !isRunning && latest.status === 'failed') {
            toast({
              title: t('data-contracts:detailsView.toast.dqxFailedTitle', 'DQX Profiling Failed'),
              description: latest.error_message || t('data-contracts:detailsView.toast.dqxFailedDesc', 'Profiling failed. Check the job logs for details.'),
              variant: 'destructive'
            })
          }
        } else {
          setIsProfilingRunning(false)
        }
      }
    } catch (e) {
      console.warn('Failed to fetch profile runs:', e)
      setIsProfilingRunning(false)
    }
  }, [contractId, isProfilingRunning, isDqxJobInstalled, toast])

  // Determine default view mode based on user role and ownership
  const getDefaultViewMode = useCallback((): ViewMode => {
    // Check if user is owner or member of owning team
    if (contract?.owner_team_id && userInfo?.groups?.includes(contract.owner_team_id)) {
      return 'large'
    }

    // Check permission level for data-contracts feature
    const permissionLevel = getPermissionLevel('data-contracts')
    if (permissionLevel === FeatureAccessLevel.READ_WRITE ||
        permissionLevel === FeatureAccessLevel.ADMIN ||
        permissionLevel === FeatureAccessLevel.FULL) {
      return 'medium'
    }

    // Default to minimal
    return 'minimal'
  }, [contract?.owner_team_id, userInfo?.groups, getPermissionLevel])

  // Fetch user info on mount if not already loaded
  useEffect(() => {
    if (!userInfo) {
      fetchUserInfo()
    }
  }, [userInfo, fetchUserInfo])

  // Set default view mode only if no stored preference exists
  useEffect(() => {
    const stored = localStorage.getItem(VIEW_MODE_STORAGE_KEY)
    if (!stored) {
      // No stored preference - set based on user's role/permissions
      setViewMode(getDefaultViewMode())
    }
  }, [getDefaultViewMode])

  // Save view mode to localStorage when changed
  useEffect(() => {
    localStorage.setItem(VIEW_MODE_STORAGE_KEY, viewMode)
  }, [viewMode])

  useEffect(() => {
    get<CertificationLevel[]>('/api/certification-levels').then(({ data }) => {
      if (Array.isArray(data)) setCertificationLevels(data)
    })
  }, [get])

  useEffect(() => {
    fetchJobCapabilities()
  }, [fetchJobCapabilities])

  useEffect(() => {
    setStaticSegments([{ label: 'Data Contracts', path: listPath }])
    fetchDetails()
    fetchLinkedProducts()
    fetchContractAuthDefs()
    fetchProfileRuns()

    return () => {
      setStaticSegments([])
      setDynamicTitle(null)
    }
  }, [contractId, setStaticSegments, setDynamicTitle, fetchProfileRuns])

  // Fetch authoritative definitions for the currently selected schema only
  useEffect(() => {
    fetchSelectedSchemaAuthDefs()
  }, [contract?.schema, selectedSchemaIndex, schemaCacheVersion])

  // Lazy-load properties and schema-level semantic links for the currently selected schema
  useEffect(() => {
    if (!contract?.schema || contract.schema.length === 0) return
    const schema = contract.schema[selectedSchemaIndex]
    if (!schema) return
    if (!schemaProperties[schema.name]) {
      fetchSchemaProperties(schema.name, 0)
    }
    if (!schemaLinks[schema.name]) {
      fetchSchemaSemanticLinks(schema.name)
    }
    fetchPropertySemanticLinks(schema.name)
  }, [contract?.schema, selectedSchemaIndex, schemaCacheVersion, fetchSchemaProperties, fetchSchemaSemanticLinks, fetchPropertySemanticLinks])

  // Poll for profiling updates while profiling is running
  useEffect(() => {
    if (!isProfilingRunning || !contractId) return

    console.log('Starting profiling poll interval...')
    const pollInterval = setInterval(() => {
      console.log('Polling for profiling updates...')
      fetchProfileRuns()
    }, 5000) // Poll every 5 seconds

    return () => {
      console.log('Stopping profiling poll interval')
      clearInterval(pollInterval)
    }
  }, [isProfilingRunning, contractId, fetchProfileRuns])

  const handleDelete = async () => {
    if (!contractId) return
    if (!confirm(t('data-contracts:detailsView.confirm.deleteContract', 'Delete this contract?'))) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}`, { method: 'DELETE' })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.deleteFailed', 'Delete failed'))
      toast({ title: t('data-contracts:detailsView.toast.deletedTitle', 'Deleted'), description: t('data-contracts:detailsView.toast.contractDeleted', 'Contract deleted.') })
      navigate(listPath)
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToDelete', 'Failed to delete'), variant: 'destructive' })
    }
  }

  const handleCloneForEditing = async () => {
    if (!contractId) return
    try {
      const response = await post<{ id: string }>(`/api/data-contracts/${contractId}/clone-for-editing`, {})
      if (response.error || !response.data?.id) {
        throw new Error(contractDraftErrorText(response, contract?.version, t))
      }
      const data = response.data
      toast({
        title: t('data-contracts:detailsView.toast.draftCreatedTitle', 'Personal Draft Created'),
        description: t('data-contracts:detailsView.toast.draftCreatedDesc', 'You can now edit this draft. It will only be visible to you until committed.'),
      })
      // Navigate to the new draft
      navigate(`${listPath}/${data.id}`)
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.cloneFailed', 'Failed to clone'), variant: 'destructive' })
    }
  }

  const handleDiscardDraft = async () => {
    if (!contractId) return
    if (!confirm(t('data-contracts:detailsView.confirm.discardDraft', 'Discard this personal draft? This cannot be undone.'))) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/discard`, { method: 'DELETE' })
      if (!res.ok) {
        const errorData = await res.json().catch(() => ({}))
        throw new Error(errorData.detail || t('data-contracts:detailsView.errors.discardDraftFailed', 'Failed to discard draft'))
      }
      toast({ title: t('data-contracts:detailsView.toast.draftDiscardedTitle', 'Draft Discarded'), description: t('data-contracts:detailsView.toast.draftDiscardedDesc', 'Your personal draft has been deleted.') })
      // Navigate back to contracts list or parent contract
      if (contract?.parentContractId) {
        navigate(`${listPath}/${contract.parentContractId}`)
      } else {
        navigate(listPath)
      }
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.discardFailed', 'Failed to discard'), variant: 'destructive' })
    }
  }

  const handleCommitSuccess = () => {
    // Refresh the contract details after successful commit
    fetchDetails()
  }

  const exportOdcs = async () => {
    if (!contractId || !contract) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/odcs/export`)
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.exportOdcsFailed', 'Export ODCS failed'))
      const text = await res.text()
      const contentDisposition = res.headers.get('Content-Disposition') || ''
      const filenameMatch = contentDisposition.match(/filename="?([^";]+)"?/i)
      const suggestedName = filenameMatch?.[1]
      const blob = new Blob([text], { type: 'application/x-yaml; charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = suggestedName || `${contract.name.toLowerCase().replace(/\s+/g, '_')}-odcs.yaml`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e) {
      toast({ title: t('data-contracts:detailsView.toast.exportFailedTitle', 'Export failed'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.toast.exportFailedDesc', 'Unable to export'), variant: 'destructive' })
    }
  }

  const addIri = async (iri: string) => {
    if (!contractId) return
    try {
      const res = await fetch(`/api/semantic-links/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          entity_id: contractId,
          entity_type: 'data_contract',
          iri,
        })
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.addConceptFailed', 'Failed to add concept'))
      await fetchDetails()
      setIriDialogOpen(false)
      toast({ title: t('common:toast.linked', 'Linked'), description: t('data-contracts:detailsView.toast.conceptLinked', 'Business concept linked to data contract.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.linkConceptFailed', 'Failed to link business concept'), variant: 'destructive' })
    }
  }

  const removeLink = async (linkId: string) => {
    try {
      const res = await fetch(`/api/semantic-links/${linkId}`, { method: 'DELETE' })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.removeConceptFailed', 'Failed to remove concept'))
      await fetchDetails()
      toast({ title: t('common:toast.unlinked', 'Unlinked'), description: t('data-contracts:detailsView.toast.conceptUnlinked', 'Business concept unlinked from data contract.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.unlinkConceptFailed', 'Failed to unlink business concept'), variant: 'destructive' })
    }
  }

  const handleCreateNewVersion = () => {
    if (!contractId || !contract) {
      toast({ title: t('data-contracts:detailsView.toast.cannotVersionTitle', 'Permission Denied or Data Missing'), description: t('data-contracts:detailsView.toast.cannotVersionDesc', 'Cannot create new version.'), variant: 'destructive' })
      return
    }
    setIsVersionDialogOpen(true)
  }

  const submitNewVersion = async (newVersionString: string) => {
    if (!contractId) return
    toast({ title: t('data-contracts:detailsView.toast.creatingVersionTitle', 'Creating New Version'), description: t('data-contracts:detailsView.toast.creatingVersionDesc', 'Creating version {{version}}...', { version: newVersionString }) })
    try {
      // A full copy (schema, quality, servers ...), like the versioning dialog
      const response = await post<{ id?: string }>(`/api/data-contracts/${contractId}/clone`, {
        new_version: newVersionString.trim(),
      })
      if (response.error) {
        throw new Error(contractVersionErrorText(response, newVersionString.trim(), t))
      }
      const newId = response.data?.id
      if (!newId) throw new Error(t('data-contracts:detailsView.errors.invalidVersionResponse', 'Invalid response when creating version.'))
      toast({ title: t('common:status.success', 'Success'), description: t('data-contracts:detailsView.toast.versionCreated', 'Version {{version}} created successfully!', { version: newVersionString }) })
      setIsVersionDialogOpen(false)
      navigate(`${listPath}/${newId}`)
    } catch (e: any) {
      toast({ title: t('common:status.error', 'Error'), description: e?.message || t('data-contracts:detailsView.errors.createVersionFailed', 'Failed to create new version.'), variant: 'destructive' })
    }
  }

  // CRUD handlers for main metadata
  const handleUpdateMetadata = async (payload: any) => {
    console.log('[DEBUG] handleUpdateMetadata called with payload.owner_team_id:', payload.owner_team_id)
    console.log('[DEBUG] Full payload:', JSON.stringify(payload, null, 2))
    try {
      const updatePayload = buildContractMetadataUpdate(payload)
      console.log('[DEBUG] Update payload owner_team_id:', updatePayload.owner_team_id)
      console.log('[DEBUG] Sending update request:', JSON.stringify(updatePayload, null, 2))
      
      const res = await fetch(`/api/data-contracts/${contractId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(updatePayload)
      })
      
      console.log('[DEBUG] Update response status:', res.status)
      
      // Handle version conflict (breaking changes detected)
      if (res.status === 409) {
        const errorData = await res.json()
        console.log('[DEBUG] 409 error data:', errorData)
        
        // Show dialog with breaking changes and options
        if (errorData.detail?.user_can_override) {
          // Admin can force update or create new version
          toast({
            title: t('data-contracts:detailsView.toast.breakingChangesTitle', 'Breaking Changes Detected'),
            description: t('data-contracts:detailsView.toast.breakingChangesAdmin', '{{message}}. As an admin, you can force this update or create a new version.', { message: errorData.detail.message }),
            variant: 'destructive',
            duration: 10000
          })
        } else {
          // Non-admin must create new version
          toast({
            title: t('data-contracts:detailsView.toast.breakingChangesTitle', 'Breaking Changes Detected'),
            description: t('data-contracts:detailsView.toast.breakingChangesNonAdmin', '{{message}}. You must create a new version.', { message: errorData.detail.message }),
            variant: 'destructive',
            duration: 10000
          })
        }
        throw new Error(errorData.detail?.message || t('data-contracts:detailsView.errors.breakingChangesDetected', 'Breaking changes detected'))
      }

      if (!res.ok) {
        const body = await res.json().catch(() => null)
        const versionError = odcsApiVersionErrorText(body, t)
        if (versionError) throw new Error(versionError)
        throw new Error(contractDomainErrorText(body, t) ?? statusChangeErrorText(
          apiErrorOf(body, t('data-contracts:detailsView.errors.updateFailed', 'Update failed')),
          t,
          'data-contracts',
        ))
      }
      
      console.log('[DEBUG] Calling fetchDetails()...')
      await fetchDetails()
      
      toast({ title: t('data-contracts:detailsView.toast.updatedTitle', 'Updated'), description: t('data-contracts:detailsView.toast.metadataUpdated', 'Contract metadata updated.') })
    } catch (e) {
      console.error('[DEBUG] Update error:', e)
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToUpdate', 'Failed to update'), variant: 'destructive' })
      throw e
    }
  }

  // Pre-fetch all properties then open the schema edit dialog
  const handleEditSchema = async (schemaIndex: number) => {
    const schemaName = contract?.schema?.[schemaIndex]?.name
    if (!schemaName) return
    await fetchAllSchemaProperties(schemaName)
    setEditingSchemaIndex(schemaIndex)
    setIsSchemaFormOpen(true)
  }

  const clearSchemaCache = () => {
    setSchemaProperties({})
    setSchemaPropTotal({})
    setSchemaPropPage({})
    setAllSchemaProperties({})
    setSchemaLinks({})
    setSchemaAuthDefs({})
    setSchemaCacheVersion(v => v + 1)
  }

  // Schema CRUD handlers
  const handleAddSchema = async (schema: SchemaObject) => {
    if (!contractId) return
    const res = await fetch(`/api/data-contracts/${contractId}/schemas`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(schema),
    })
    if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.addSchemaFailed', 'Failed to add schema'))
    clearSchemaCache()
    await fetchDetails()
  }

  const handleUpdateSchema = async (schema: SchemaObject) => {
    if (!contract || editingSchemaIndex === null) return
    const updatedSchemas = [...(contract.schema || [])]
    updatedSchemas[editingSchemaIndex] = schema
    await updateContract({ schema: updatedSchemas })
    clearSchemaCache()
    setEditingSchemaIndex(null)
  }

  // Enrich schema with property-level semantic links from propertyLinks so the Edit Schema dialog loads them.
  // Properties are sourced from allSchemaProperties (fetched with limit=0 before opening the edit dialog)
  // rather than contract.schema[].properties which is always [] due to lazy loading.
  const schemaFormInitial = useMemo(() => {
    if (editingSchemaIndex === null || !contract?.schema?.[editingSchemaIndex]) return undefined
    const baseSchema = contract.schema[editingSchemaIndex]
    const SEMANTIC_ASSIGNMENT_TYPE = 'http://databricks.com/ontology/uc/semanticAssignment'
    const sourceProperties = allSchemaProperties[baseSchema.name] || baseSchema.properties || []
    const enrichedProperties = sourceProperties.map((prop: any) => {
      const propertyKey = `${baseSchema.name}#${prop.name}`
      const links: EntitySemanticLink[] = propertyLinks[propertyKey] || []
      const authoritativeDefinitions = links.length > 0
        ? links.map(l => ({ url: l.iri, type: SEMANTIC_ASSIGNMENT_TYPE }))
        : (prop.authoritativeDefinitions || [])
      const semanticConcepts = links.length > 0
        ? links.map(l => ({ iri: l.iri, label: l.label }))
        : ((prop as any).semanticConcepts || (prop.authoritativeDefinitions || []).map((d: { url: string }) => ({ iri: d.url })))
      return {
        ...prop,
        authoritativeDefinitions: authoritativeDefinitions.length > 0 ? authoritativeDefinitions : undefined,
        semanticConcepts: semanticConcepts.length > 0 ? semanticConcepts : undefined,
      }
    })
    return { ...baseSchema, properties: enrichedProperties }
  }, [contract, editingSchemaIndex, propertyLinks, allSchemaProperties])

  const handleDeleteSchema = async (index: number) => {
    if (!contract || !contractId) return
    if (!confirm(t('data-contracts:detailsView.confirm.deleteSchema', 'Delete this schema?'))) return
    const schemaName = contract.schema?.[index]?.name
    if (!schemaName) return
    const res = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaName)}`, {
      method: 'DELETE',
    })
    if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.deleteSchemaFailed', 'Failed to delete schema'))
    clearSchemaCache()
    if (selectedSchemaIndex >= (contract.schema?.length || 1) - 1) {
      setSelectedSchemaIndex(Math.max(0, selectedSchemaIndex - 1))
    }
    await fetchDetails()
  }

  // A saved rule whose name the backend doesn't know: warn (it is saved anyway)
  const warnIfUnknownRule = async (rule: QualityRule, saved: boolean | undefined) => {
    if (!saved || !contractId || (rule.type || 'library').toLowerCase() !== 'library') return
    const response = await get<QualityRuleValidation>(`/api/data-contracts/${contractId}/quality-rules/validation`)
    const sentName = (rule.metric || rule.rule || '').trim()
    const unknown = response.data?.unknown_rules?.find((u) => u.name === rule.name && (u.rule ?? '').trim() === sentName)
    if (unknown) {
      toast({
        title: t('data-contracts:quality.unknownWarningTitle', 'Unknown rule name'),
        description: t('data-contracts:quality.unknownWarning', '"{{rule}}" is neither an ODCS metric nor a known legacy name. The rule is saved; choose a metric to make it machine-readable.', { rule: unknown.rule ?? '' }),
      })
    }
  }

  // Quality Rule CRUD handlers
  const handleAddQualityRule = async (rule: QualityRule) => {
    if (!contract) return
    const updatedRules = [...(contract.qualityRules || []), rule]
    const saved = await updateContract({ qualityRules: updatedRules })
    await warnIfUnknownRule(rule, saved)
  }

  const handleUpdateQualityRule = async (rule: QualityRule) => {
    if (!contract || editingQualityRuleIndex === null) return
    const updatedRules = [...(contract.qualityRules || [])]
    updatedRules[editingQualityRuleIndex] = rule
    const saved = await updateContract({ qualityRules: updatedRules })
    setEditingQualityRuleIndex(null)
    await warnIfUnknownRule(rule, saved)
  }

  const handleDeleteQualityRule = async (index: number) => {
    if (!contract) return
    if (!confirm(t('data-contracts:detailsView.confirm.deleteQualityRule', 'Delete this quality rule?'))) return
    const updatedRules = (contract.qualityRules || []).filter((_, i) => i !== index)
    await updateContract({ qualityRules: updatedRules })
  }

  // Team Member CRUD handlers
  const handleAddTeamMember = async (member: TeamMember) => {
    if (!contract) return
    const updatedTeam = [...(contract.team || []), member]
    await updateContract({ team: updatedTeam })
  }

  const handleUpdateTeamMember = async (member: TeamMember) => {
    if (!contract || editingTeamMemberIndex === null) return
    const updatedTeam = [...(contract.team || [])]
    updatedTeam[editingTeamMemberIndex] = member
    await updateContract({ team: updatedTeam })
    setEditingTeamMemberIndex(null)
  }

  // Server Config CRUD handlers
  const handleAddServer = async (server: ServerConfig) => {
    if (!contract) return
    const currentServers = Array.isArray(contract.servers) ? contract.servers : (contract.servers ? [contract.servers] : [])
    const updatedServers = [...currentServers, server]
    await updateContract({ servers: updatedServers })
  }

  const handleUpdateServer = async (server: ServerConfig) => {
    if (!contract || editingServerIndex === null) return
    const currentServers = Array.isArray(contract.servers) ? contract.servers : (contract.servers ? [contract.servers] : [])
    const updatedServers = [...currentServers]
    updatedServers[editingServerIndex] = server
    await updateContract({ servers: updatedServers })
    setEditingServerIndex(null)
  }

  const handleDeleteServer = async (index: number) => {
    if (!contract) return
    if (!confirm(t('data-contracts:detailsView.confirm.deleteServer', 'Delete this server configuration?'))) return
    const currentServers = Array.isArray(contract.servers) ? contract.servers : (contract.servers ? [contract.servers] : [])
    const updatedServers = currentServers.filter((_, i) => i !== index)
    await updateContract({ servers: updatedServers })
  }

  // Context handler: a save replaces the stored context, `{}` removes it
  const handleUpdateContext = async (context: Record<string, unknown>) => {
    await updateContract({ context })
  }

  // SLA handler
  const handleUpdateSLA = async (sla: SLARequirements) => {
    await updateContract({ sla })
  }

  // Contract-level Authoritative Definition handlers
  const handleAddContractAuthDef = async (definition: { url: string; type: string }) => {
    if (!contractId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/authoritative-definitions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(definition)
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.createAuthDefFailed', 'Failed to create authoritative definition'))
      await fetchContractAuthDefs()
      toast({ title: t('data-contracts:detailsView.toast.addedTitle', 'Added'), description: t('data-contracts:detailsView.toast.authDefAdded', 'Authoritative definition added successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.addFailed', 'Failed to add'), variant: 'destructive' })
      throw e
    }
  }

  const handleUpdateContractAuthDef = async (definition: { url: string; type: string }) => {
    if (!contractId || editingContractAuthDefIndex === null) return
    const defId = contractAuthDefs[editingContractAuthDefIndex]?.id
    if (!defId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/authoritative-definitions/${defId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(definition)
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.updateAuthDefFailed', 'Failed to update authoritative definition'))
      await fetchContractAuthDefs()
      setEditingContractAuthDefIndex(null)
      toast({ title: t('data-contracts:detailsView.toast.updatedTitle', 'Updated'), description: t('data-contracts:detailsView.toast.authDefUpdated', 'Authoritative definition updated successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToUpdate', 'Failed to update'), variant: 'destructive' })
      throw e
    }
  }

  const handleDeleteContractAuthDef = async (index: number) => {
    if (!contractId) return
    if (!confirm(t('data-contracts:detailsView.confirm.deleteAuthDef', 'Delete this authoritative definition?'))) return
    const defId = contractAuthDefs[index]?.id
    if (!defId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/authoritative-definitions/${defId}`, {
        method: 'DELETE'
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.deleteAuthDefFailed', 'Failed to delete authoritative definition'))
      await fetchContractAuthDefs()
      toast({ title: t('data-contracts:detailsView.toast.deletedTitle', 'Deleted'), description: t('data-contracts:detailsView.toast.authDefDeleted', 'Authoritative definition deleted successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToDelete', 'Failed to delete'), variant: 'destructive' })
    }
  }

  // Custom Property CRUD handlers
  const handleAddCustomProperty = async (data: { property: string; value: string }) => {
    if (!contract) return
    const updatedProps = { ...(contract.customProperties || {}), [data.property]: data.value }
    await updateContract({ customProperties: updatedProps })
    setIsCustomPropertyFormOpen(false)
  }

  const handleUpdateCustomProperty = async (data: { property: string; value: string }) => {
    if (!contract || !editingCustomPropertyKey) return
    const updatedProps = { ...(contract.customProperties || {}) }
    // If key changed, remove old key
    if (editingCustomPropertyKey !== data.property) {
      delete updatedProps[editingCustomPropertyKey]
    }
    updatedProps[data.property] = data.value
    await updateContract({ customProperties: updatedProps })
    setEditingCustomPropertyKey(null)
    setIsCustomPropertyFormOpen(false)
  }

  const handleDeleteCustomProperty = async (key: string) => {
    if (!contract) return
    if (!confirm(t('data-contracts:detailsView.confirm.deleteCustomProperty', 'Delete custom property "{{key}}"?', { key }))) return
    const updatedProps = { ...(contract.customProperties || {}) }
    delete updatedProps[key]
    await updateContract({ customProperties: updatedProps })
  }

  // Schema-level Authoritative Definition handlers
  const handleAddSchemaAuthDef = async (definition: { url: string; type: string }) => {
    if (!contractId || !activeSchemaIdForAuthDef) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(activeSchemaIdForAuthDef)}/authoritative-definitions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(definition)
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.createSchemaAuthDefFailed', 'Failed to create schema authoritative definition'))
      await fetchSchemaAuthDefs(activeSchemaIdForAuthDef)
      toast({ title: t('data-contracts:detailsView.toast.addedTitle', 'Added'), description: t('data-contracts:detailsView.toast.schemaAuthDefAdded', 'Schema authoritative definition added successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.addFailed', 'Failed to add'), variant: 'destructive' })
      throw e
    }
  }

  const handleUpdateSchemaAuthDef = async (definition: { url: string; type: string }) => {
    if (!contractId || !editingSchemaAuthDef) return
    const { schemaId, index } = editingSchemaAuthDef
    const defs = schemaAuthDefs[schemaId] || []
    const defId = defs[index]?.id
    if (!defId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaId)}/authoritative-definitions/${defId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(definition)
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.updateSchemaAuthDefFailed', 'Failed to update schema authoritative definition'))
      await fetchSchemaAuthDefs(schemaId)
      setEditingSchemaAuthDef(null)
      toast({ title: t('data-contracts:detailsView.toast.updatedTitle', 'Updated'), description: t('data-contracts:detailsView.toast.schemaAuthDefUpdated', 'Schema authoritative definition updated successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToUpdate', 'Failed to update'), variant: 'destructive' })
      throw e
    }
  }

  const handleDeleteSchemaAuthDef = async (schemaId: string, index: number) => {
    if (!contractId) return
    if (!confirm(t('data-contracts:detailsView.confirm.deleteSchemaAuthDef', 'Delete this schema authoritative definition?'))) return
    const defs = schemaAuthDefs[schemaId] || []
    const defId = defs[index]?.id
    if (!defId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaId)}/authoritative-definitions/${defId}`, {
        method: 'DELETE'
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.deleteSchemaAuthDefFailed', 'Failed to delete schema authoritative definition'))
      await fetchSchemaAuthDefs(schemaId)
      toast({ title: t('data-contracts:detailsView.toast.deletedTitle', 'Deleted'), description: t('data-contracts:detailsView.toast.schemaAuthDefDeleted', 'Schema authoritative definition deleted successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToDelete', 'Failed to delete'), variant: 'destructive' })
    }
  }

  // Property-level Authoritative Definition fetch and handlers
  const fetchPropertyAuthDefs = async (schemaId: string, propertyId: string) => {
    if (!contractId) return
    try {
      const response = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaId)}/properties/${encodeURIComponent(propertyId)}/authoritative-definitions`)
      if (response.ok) {
        const data = await response.json()
        setPropertyAuthDefs(prev => ({ ...prev, [propertyId]: Array.isArray(data) ? data : [] }))
      } else {
        setPropertyAuthDefs(prev => ({ ...prev, [propertyId]: [] }))
      }
    } catch (e) {
      console.warn("Failed to fetch property authoritative definitions for", propertyId, ":", e)
      setPropertyAuthDefs(prev => ({ ...prev, [propertyId]: [] }))
    }
  }

  const handleAddPropertyAuthDef = async (definition: { url: string; type: string }) => {
    if (!contractId || !_activePropertyForAuthDef) return
    const { schemaId, propertyId } = _activePropertyForAuthDef
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaId)}/properties/${encodeURIComponent(propertyId)}/authoritative-definitions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(definition)
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.createPropertyAuthDefFailed', 'Failed to create property authoritative definition'))
      await fetchPropertyAuthDefs(schemaId, propertyId)
      toast({ title: t('data-contracts:detailsView.toast.addedTitle', 'Added'), description: t('data-contracts:detailsView.toast.propertyAuthDefAdded', 'Property authoritative definition added successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.addFailed', 'Failed to add'), variant: 'destructive' })
      throw e
    }
  }

  const handleUpdatePropertyAuthDef = async (definition: { url: string; type: string }) => {
    if (!contractId || !editingPropertyAuthDef) return
    const { schemaId, propertyId, index } = editingPropertyAuthDef
    const defs = propertyAuthDefs[propertyId] || []
    const defId = defs[index]?.id
    if (!defId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaId)}/properties/${encodeURIComponent(propertyId)}/authoritative-definitions/${defId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(definition)
      })
      if (!res.ok) throw new Error(t('data-contracts:detailsView.errors.updatePropertyAuthDefFailed', 'Failed to update property authoritative definition'))
      await fetchPropertyAuthDefs(schemaId, propertyId)
      setEditingPropertyAuthDef(null)
      toast({ title: t('data-contracts:detailsView.toast.updatedTitle', 'Updated'), description: t('data-contracts:detailsView.toast.propertyAuthDefUpdated', 'Property authoritative definition updated successfully.') })
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToUpdate', 'Failed to update'), variant: 'destructive' })
      throw e
    }
  }

  // Available for future use - commented out to prevent unused variable errors
  // const handleDeletePropertyAuthDef = async (schemaId: string, propertyId: string, index: number) => {
  //   if (!contractId) return
  //   if (!confirm('Delete this property authoritative definition?')) return
  //   const defs = propertyAuthDefs[propertyId] || []
  //   const defId = defs[index]?.id
  //   if (!defId) return
  //   try {
  //     const res = await fetch(`/api/data-contracts/${contractId}/schemas/${encodeURIComponent(schemaId)}/properties/${encodeURIComponent(propertyId)}/authoritative-definitions/${defId}`, {
  //       method: 'DELETE'
  //     })
  //     if (!res.ok) throw new Error('Failed to delete property authoritative definition')
  //     await fetchPropertyAuthDefs(schemaId, propertyId)
  //     toast({ title: 'Deleted', description: 'Property authoritative definition deleted successfully.' })
  //   } catch (e) {
  //     toast({ title: 'Error', description: e instanceof Error ? e.message : 'Failed to delete', variant: 'destructive' })
  //   }
  // }

  // Available for future use - commented out to prevent unused variable errors
  // const handleManagePropertyAuthDefs = (schemaId: string, propertyName: string, propertyId: string) => {
  //   // Fetch property auth defs if not already loaded
  //   if (!propertyAuthDefs[propertyId]) {
  //     fetchPropertyAuthDefs(schemaId, propertyId)
  //   }
  //   setActivePropertyForAuthDef({ schemaId, propertyId })
  //   setEditingPropertyAuthDef(null)
  //   setIsPropertyAuthDefFormOpen(true)
  // }

  // Helper to update contract (read-modify-write pattern)
  const updateContract = async (updates: Partial<any>, showToast: boolean = true, forceUpdate: boolean = false) => {
    try {
      const headers: HeadersInit = { 'Content-Type': 'application/json' }
      if (forceUpdate) {
        headers['X-Force-Update'] = 'true'
      }
      
      const res = await fetch(`/api/data-contracts/${contractId}`, {
        method: 'PUT',
        headers,
        body: JSON.stringify(updates)
      })
      
      // Handle 409 Conflict - versioning required
      if (res.status === 409) {
        const conflictData = await res.json()
        const detail = conflictData.detail
        
        if (detail && typeof detail === 'object' && detail.requires_versioning) {
          // Store the pending update and show versioning dialog
          setPendingUpdate(updates)
          setVersioningAnalysis(detail.change_analysis)
          setVersioningUserCanOverride(detail.user_can_override)
          setIsVersioningDialogOpen(true)
          return false // Not saved (yet): the dialog handles it
        }
      }
      
      if (!res.ok) {
        // A coded refusal (a before_update gate's, a lifecycle check's) in the user's language
        const body = await res.json().catch(() => null)
        throw new Error(statusChangeErrorText(
          apiErrorOf(body, t('data-contracts:detailsView.errors.updateFailed', 'Update failed')),
          t,
          'data-contracts',
        ))
      }
      await fetchDetails()
      if (showToast) {
        toast({ title: t('data-contracts:detailsView.toast.updatedTitle', 'Updated'), description: t('data-contracts:detailsView.toast.contractUpdated', 'Contract updated successfully.') })
      }
      return true
    } catch (e) {
      toast({ title: t('common:status.error', 'Error'), description: e instanceof Error ? e.message : t('data-contracts:detailsView.errors.failedToUpdate', 'Failed to update'), variant: 'destructive' })
      throw e
    }
  }

  // Handlers for versioning dialog
  const handleVersioningUpdateInPlace = async () => {
    if (!pendingUpdate) return
    try {
      await updateContract(pendingUpdate, true, true) // Force update
      setIsVersioningDialogOpen(false)
      setPendingUpdate(null)
      setVersioningAnalysis(null)
    } catch (e) {
      // Error already handled by updateContract
    }
  }

  const handleVersioningCreateNewVersion = async () => {
    if (!contractId) return
    setIsVersioningDialogOpen(false)
    // Open the version creation dialog instead
    setIsVersionDialogOpen(true)
    // The pending update will be discarded - user needs to apply it to the new version
    toast({
      title: t('data-contracts:detailsView.header.createNewVersion', 'Create New Version'),
      description: t('data-contracts:detailsView.toast.createNewVersionDesc', 'Creating a new version will clone this contract. Apply your changes to the new version after creation.')
    })
  }

  // Handler for inferring schema from a connected catalog (via schema-importer)
  const handleInferFromCatalog = async (schemas: CatalogSchemaResult[]) => {
    setIsInferringSchema(true)
    try {
      for (const schema of schemas) {
        const newSchema: SchemaObject = {
          name: schema.name,
          physicalName: schema.physicalName,
          description: schema.description || undefined,
          physicalType: schema.physicalType || 'table',
          properties: schema.properties.map(p => ({
            name: p.name,
            physicalType: p.physicalType,
            logicalType: p.logicalType || 'string',
            required: p.required,
            description: p.description,
            partitioned: p.partitioned,
            primaryKey: p.primaryKey,
            primaryKeyPosition: p.primaryKeyPosition,
          })),
        }
        await handleAddSchema(newSchema)
      }

      const totalCols = schemas.reduce((sum, s) => sum + s.properties.length, 0)
      toast({
        title: t('data-contracts:detailsView.toast.schemaInferredTitle', 'Schema inferred successfully'),
        description: t('data-contracts:detailsView.toast.schemaInferredDesc', 'Added {{count}} schemas with {{columns}} total columns', { count: schemas.length, columns: totalCols }),
      })
      setIsInferFromCatalogOpen(false)
    } catch (e) {
      toast({
        title: t('data-contracts:detailsView.toast.inferFailedTitle', 'Failed to infer schema'),
        description: e instanceof Error ? e.message : t('data-contracts:detailsView.toast.inferFromCatalogFailed', 'Could not infer schema from catalog'),
        variant: 'destructive',
      })
    } finally {
      setIsInferringSchema(false)
    }
  }

  // Handler for inferring schema from an existing Ontos asset
  const handleInferFromAsset = async (schemas: InferredSchemaObject[]) => {
    setIsInferringSchema(true)
    try {
      for (const schema of schemas) {
        const newSchema: SchemaObject = {
          name: schema.name,
          physicalName: schema.physicalName,
          description: schema.description || undefined,
          physicalType: schema.physicalType || 'table',
          properties: schema.properties.map(p => ({
            name: p.name,
            physicalType: p.physicalType,
            logicalType: p.logicalType || 'string',
            required: p.required,
            description: p.description,
            partitioned: p.partitioned,
          })),
        }
        await handleAddSchema(newSchema)
      }

      const totalCols = schemas.reduce((sum, s) => sum + s.properties.length, 0)
      toast({
        title: t('data-contracts:detailsView.toast.schemaInferredTitle', 'Schema inferred successfully'),
        description: t('data-contracts:detailsView.toast.schemaInferredFromAssetDesc', 'Added {{count}} schemas with {{columns}} total columns from asset', { count: schemas.length, columns: totalCols }),
      })
    } catch (e) {
      toast({
        title: t('data-contracts:detailsView.toast.inferFailedTitle', 'Failed to infer schema'),
        description: e instanceof Error ? e.message : t('data-contracts:detailsView.toast.inferFromAssetFailed', 'Could not infer schema from asset'),
        variant: 'destructive',
      })
    } finally {
      setIsInferringSchema(false)
    }
  }

  const handleApprove = async () => {
    if (!contractId) return;
    try {
      const response = await post(`/api/data-contracts/${contractId}/approve`, {});
      if (response.error) {
        throw new Error(contractActionErrorText(response, t, t('data-contracts:detailsView.errors.approveFailed', 'Approve failed')));
      }
      await fetchDetails();
      toast({ title: t('data-contracts:detailsView.toast.approvedTitle', 'Approved'), description: t('data-contracts:detailsView.toast.contractApproved', 'Contract approved.') });
    } catch (e: any) {
      toast({ title: t('common:status.error', 'Error'), description: e?.message || t('data-contracts:detailsView.errors.approveFailed', 'Approve failed'), variant: 'destructive' });
    }
  };

  const handleReject = async () => {
    if (!contractId) return;
    try {
      const response = await post(`/api/data-contracts/${contractId}/reject`, {});
      if (response.error) {
        throw new Error(contractActionErrorText(response, t, t('data-contracts:detailsView.errors.rejectFailed', 'Reject failed')));
      }
      await fetchDetails();
      toast({ title: t('data-contracts:detailsView.toast.rejectedTitle', 'Rejected'), description: t('data-contracts:detailsView.toast.contractRejected', 'Contract rejected.') });
    } catch (e: any) {
      toast({ title: t('common:status.error', 'Error'), description: e?.message || t('data-contracts:detailsView.errors.rejectFailed', 'Reject failed'), variant: 'destructive' });
    }
  };

  const handleStartProfiling = async (selectedSchemaNames: string[]) => {
    if (!contractId) return
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/profile`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schema_names: selectedSchemaNames })
      })
      if (!res.ok) {
        // The backend returns an actionable `detail` (e.g. the DQX job is not enabled);
        // prefer it over the raw response body.
        const errorDetail = await res.json().catch(() => null)
        throw new Error(errorDetail?.detail || t('data-contracts:detailsView.errors.startProfilingFailed', 'Failed to start profiling'))
      }
      await res.json()
      toast({
        title: t('data-contracts:detailsView.toast.dqxStartedTitle', 'DQX Profiling Started'),
        description: t('data-contracts:detailsView.toast.dqxStartedDesc', 'The profiler is analyzing your data. You will be notified when complete.')
      })
      setIsDqxSchemaSelectOpen(false)
      
      // Immediately mark as running and fetch status
      setIsProfilingRunning(true)
      fetchProfileRuns()
    } catch (e) {
      toast({
        title: t('data-contracts:detailsView.toast.dqxStartFailedTitle', 'Failed to start profiling'),
        description: e instanceof Error ? e.message : t('data-contracts:detailsView.toast.dqxStartFailedDesc', 'Could not start DQX profiling'),
        variant: 'destructive'
      })
    }
  }

  const handleRequestDqxJob = async () => {
    setIsRequestingDqxJob(true)
    try {
      const result = await requestJobEnablement('dqx_profile_datasets')
      if (result === 'already_installed') {
        toast({
          title: t('data-contracts:detailsView.toast.dqxAlreadyEnabledTitle', 'DQX profiling is already enabled'),
          description: t('data-contracts:detailsView.toast.dqxAlreadyEnabledDesc', 'Reload the page to start profiling.')
        })
      } else if (result === 'already_requested') {
        toast({
          title: t('data-contracts:detailsView.toast.dqxRequestPendingTitle', 'Request already pending'),
          description: t('data-contracts:detailsView.toast.dqxRequestPendingDesc', 'An administrator has already been notified about this job.')
        })
      } else {
        toast({
          title: t('data-contracts:detailsView.toast.dqxAdminsNotifiedTitle', 'Administrators notified'),
          description: t('data-contracts:detailsView.toast.dqxAdminsNotifiedDesc', 'They have been asked to enable the DQX profiling background job.')
        })
      }
    } catch (e) {
      toast({
        title: t('data-contracts:detailsView.toast.dqxNotifyFailedTitle', 'Failed to notify administrators'),
        description: e instanceof Error ? e.message : t('data-contracts:detailsView.toast.dqxNotifyFailedDesc', 'Could not submit the request'),
        variant: 'destructive'
      })
    } finally {
      setIsRequestingDqxJob(false)
    }
  }

  const handleOpenSuggestions = (runId?: string) => {
    const profileId = runId || latestProfileRun?.id
    if (profileId) {
      setSelectedProfileRunId(profileId)
      setIsDqxSuggestionsOpen(true)
    }
  }

  const handleSuggestionsSuccess = () => {
    fetchDetails()
    fetchProfileRuns()
  }


  // Order and S|M|L visibility come from DATA_CONTRACT_SECTIONS (#1828).
  const sectionRender = (key: string, hasData?: boolean) =>
    getSectionRender(DATA_CONTRACT_SECTIONS, key, viewMode, { canRead, canWrite: canWriteContracts }, hasData)

  if (loading) {
    return (
      <div className="py-6 space-y-6">
        <DetailHeaderSkeleton actionButtons={5} leftControls={2} />
        <div className="space-y-3">
          <div className="flex items-center gap-3">
            <SkeletonLine height="h-9" width="w-9" className="rounded" />
            <SkeletonLine height="h-8" width="w-80" />
            <SkeletonLine height="h-5" width="w-20" />
          </div>
          <SkeletonLine height="h-4" width="w-2/3" />
        </div>
        <PanelSkeleton rows={3} rowHeight="h-10" />
        <div className="border rounded-lg">
          <div className="p-6 border-b">
            <div className="flex items-center gap-2">
              <SkeletonLine height="h-5" width="w-5" />
              <SkeletonLine height="h-5" width="w-32" />
            </div>
          </div>
          <TableSkeleton columns={6} rows={5} bordered={false} />
        </div>
        <PanelSkeleton rows={2} rowHeight="h-12" />
        <PanelSkeleton rows={2} rowHeight="h-10" />
      </div>
    )
  }
  if (error || !contract) {
    return (
      <Alert variant="destructive">
        <AlertCircle className="h-4 w-4" />
        <AlertDescription>{error || t('data-contracts:detailsView.errors.contractNotFound', 'Contract not found.')}</AlertDescription>
      </Alert>
    )
  }

  const serversList = Array.isArray(contract.servers) ? contract.servers : (contract.servers ? [contract.servers] : [])

  const renderSchemaPropertiesTable = () => {
    const schemaName = contract?.schema?.[selectedSchemaIndex]?.name || ''
    const props = schemaProperties[schemaName] || []
    const totalProps = schemaPropTotal[schemaName] || 0
    const currentPage = schemaPropPage[schemaName] || 0
    const totalPages = Math.ceil(totalProps / PROPS_PAGE_SIZE)

    // First page loading: placeholder rows in the real columns (DataTable isLoading)
    const firstLoad = loadingSchemaProps && props.length === 0
    if (!firstLoad && props.length === 0 && totalProps === 0) return null
    return (
      <div className="space-y-2">
        <DataTable
          columns={createSchemaPropertyColumns(contract, selectedSchemaIndex, propertyLinks, t)}
          data={props}
          searchColumn="name"
          isLoading={firstLoad}
        />
        {totalPages > 1 && (
          <div className="flex items-center justify-between text-sm text-muted-foreground pt-1">
            <span>{t('data-contracts:detailsView.schemas.pagination', 'Showing {{from}}–{{to}} of {{total}} columns', { from: currentPage * PROPS_PAGE_SIZE + 1, to: Math.min((currentPage + 1) * PROPS_PAGE_SIZE, totalProps), total: totalProps })}</span>
            <div className="flex gap-1">
              <Button size="sm" variant="outline" disabled={currentPage === 0 || loadingSchemaProps} onClick={() => fetchSchemaProperties(schemaName, currentPage - 1)}>{t('common:pagination.previous', 'Previous')}</Button>
              <Button size="sm" variant="outline" disabled={currentPage >= totalPages - 1 || loadingSchemaProps} onClick={() => fetchSchemaProperties(schemaName, currentPage + 1)}>{t('common:pagination.next', 'Next')}</Button>
            </div>
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="py-6 space-y-6">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-4">
          <Button variant="outline" onClick={() => navigate(listPath)} size="sm">
            <ArrowLeft className="mr-2 h-4 w-4" />
            {t('data-contracts:details.backToList', 'Back to List')}
          </Button>

          {/* Version Navigation — unified across contracts and products (PRD #442). */}
          <VersionNavigator
            entityKind="contract"
            currentEntityId={contractId!}
            currentVersion={contract?.version}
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
          {/* Lifecycle actions */}
          {contract && contractActions.approveReject && (
            <>
              <Button size="sm" variant="outline" onClick={handleApprove}>{t('data-contracts:detailsView.header.approve', 'Approve')}</Button>
              <Button size="sm" variant="destructive" onClick={handleReject}>{t('data-contracts:detailsView.header.reject', 'Reject')}</Button>
            </>
          )}
          {contract && isActiveStage(contract) && canApproveContractLifecycle && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                const first = certificationLevels[0]?.level_order ?? null
                setSelectedCertifyLevel(first)
                setCertifyDialogOpen(true)
              }}
            >
              <ShieldCheck className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.certify', 'Certify')}
            </Button>
          )}
          {contract &&
            isContractPublishable(contract, contractGroups) &&
            canWriteContracts && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  const cur = (contract.publication_scope || 'none') as PublicationScope
                  setSelectedPublishScope(cur === 'none' ? 'organization' : cur)
                  setPublishDialogOpen(true)
                }}
              >
                <Globe className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.publish', 'Publish')}
              </Button>
            )}
          <Button variant="outline" onClick={() => setIsRequestDialogOpen(true)} size="sm"><KeyRound className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.request', 'Request...')}</Button>
          <CommentSidebar
            entityType="data_contract"
            entityId={contractId!}
            isOpen={isCommentSidebarOpen}
            onToggle={() => setIsCommentSidebarOpen(!isCommentSidebarOpen)}
            className="h-8"
          />
          {/* Personal draft actions (the owner's) */}
          {contractActions.commitDiscard && (
            <>
              <Button variant="default" onClick={() => setIsCommitDraftDialogOpen(true)} size="sm">
                <CopyPlus className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.commitChanges', 'Commit Changes')}
              </Button>
              <Button variant="outline" onClick={handleDiscardDraft} size="sm">
                <Trash2 className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.discardDraft', 'Discard Draft')}
              </Button>
            </>
          )}
          {/* Clone for editing (for active+ contracts) */}
          {contractActions.cloneForEditing && (
            <Button variant="outline" onClick={handleCloneForEditing} size="sm">
              <CopyPlus className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.cloneForEditing', 'Clone for Editing')}
            </Button>
          )}
          {/* Create new version (for any contract) */}
          {contractActions.newVersion && (
            <Button variant="outline" onClick={handleCreateNewVersion} size="sm">
              <CopyPlus className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.createNewVersion', 'Create New Version')}
            </Button>
          )}
          {/* Upgrade ODCS version (when a newer standard is available) */}
          {/* Only once the contract has loaded: the header renders before it (#1661),
              and an empty apiVersion would otherwise read as upgradable. */}
          {contract && contractActions.newVersion && !isPersonalDraft
            && canUpgradeOdcsVersion(contract.apiVersion) && (
            <Button variant="outline" onClick={() => setIsUpgradeDialogOpen(true)} size="sm">
              <ArrowUpCircle className="mr-2 h-4 w-4" />
              {t('data-contracts:upgradeDialog.title')}
            </Button>
          )}
          {/* Edit metadata only if editable */}
          {contractActions.editMetadata && (
            <Button variant="outline" onClick={() => setIsBasicFormOpen(true)} size="sm">
              <Pencil className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.editMetadata', 'Edit Metadata')}
            </Button>
          )}
          <Button variant="outline" onClick={exportOdcs} size="sm"><Download className="mr-2 h-4 w-4" /> {t('data-contracts:detailsView.header.exportOdcs', 'Export ODCS')}</Button>
          {contractActions.delete && (
            <Button variant="destructive" onClick={handleDelete} size="sm"><Trash2 className="mr-2 h-4 w-4" /> {t('common:actions.delete', 'Delete')}</Button>
          )}
        </div>
      </div>

      {/* Personal Draft Banner */}
      {isPersonalDraft && (
        <Alert className="bg-amber-50 border-amber-300 dark:bg-amber-950 dark:border-amber-800">
          <AlertCircle className="h-4 w-4 text-amber-600 dark:text-amber-400" />
          <AlertDescription className="text-amber-800 dark:text-amber-200">
            <strong>{t('data-contracts:detailsView.banners.personalDraftTitle', 'Personal Draft')}</strong> — {t('data-contracts:detailsView.banners.personalDraftText', 'Only visible to you. Commit to share with your team.')}
            {contract?.parentContractId && (
              <span className="ml-2 text-sm">
                {t('data-contracts:detailsView.banners.basedOn', 'Based on')}{' '}
                <Button variant="link" className="h-auto p-0 text-amber-700 dark:text-amber-300" onClick={() => navigate(`${listPath}/${contract.parentContractId}`)}>
                  v{contract?.version?.replace('-draft', '') || 'parent'}
                </Button>
              </span>
            )}
          </AlertDescription>
        </Alert>
      )}

      {/* Read-Only Banner (for active+ contracts that aren't personal drafts) */}
      {isReadOnly && !isPersonalDraft && (
        <Alert className="bg-blue-50 border-blue-300 dark:bg-blue-950 dark:border-blue-800">
          <AlertCircle className="h-4 w-4 text-blue-600 dark:text-blue-400" />
          <AlertDescription className="text-blue-800 dark:text-blue-200">
            <strong>{t('data-contracts:detailsView.banners.readOnlyTitle', 'Read-Only')}</strong> — {t('data-contracts:detailsView.banners.readOnlyText', 'This contract is {{status}}. Clone to create a new version for editing.', { status: contract?.status?.toLowerCase() })}
          </AlertDescription>
        </Alert>
      )}

      {/* Core Metadata Card */}
      <Card>
        <CardHeader>
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0 flex-1">
              <CardTitle className="text-2xl font-bold flex items-center">
                <FileText className="mr-3 h-7 w-7 text-primary shrink-0" />
                <span className="truncate">{contract.name}</span>
              </CardTitle>
              <CardDescription className="pt-1">
                {contract.description?.purpose || t('data-contracts:details.noDescription', 'No description provided')}
              </CardDescription>
            </div>
            <div className="flex items-end gap-5 shrink-0">
              <div className="flex flex-col items-center gap-1">
                {/* Status from the stage data, its lifecycle group and "Change lifecycle" */}
                <EntityLifecycleStatus
                  entityType="data_contract"
                  entityId={contract.id}
                  status={contract.status}
                  refreshKey={`${contract.status}|${contract.lifecycle_stage_group_id ?? ''}`}
                  onChanged={() => { fetchDetails(); }}
                  layout="badge"
                />
                <span className="text-[10px] uppercase tracking-wide text-muted-foreground">{t('data-contracts:detailsView.metadata.status', 'Status')}</span>
              </div>
              {contract.id && (
                <MaturityInline entityType="DataContract" entityId={contract.id} compact />
              )}
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <DeprecationNotice
            entityType="data_contract"
            status={contract.status}
            reason={contract.deprecation_reason}
            sunsetDate={contract.sunset_date}
            replacementId={contract.replacement_contract_id}
          />
          <div className="grid md:grid-cols-3 gap-x-6 gap-y-2">
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.version', 'Version')}:</Label>
              {contract.version ? (
                <Badge variant="outline" className="text-xs">{contract.version}</Badge>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.domain', 'Domain')}:</Label>
              {(() => {
                const domainId = contract.domainId;
                const domainName = getDomainName(domainId) || contract.domain;
                if (domainName && domainId) {
                  return (
                    <span
                      className="text-xs cursor-pointer text-primary hover:underline truncate"
                      onClick={() => navigate(`/settings/data-domains/${domainId}`)}
                    >
                      {domainName}
                    </span>
                  );
                }
                if (domainName) {
                  return <span className="text-xs text-muted-foreground truncate">{domainName}</span>;
                }
                return <span className="text-xs text-muted-foreground">—</span>;
              })()}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.project', 'Project')}:</Label>
              {(contract as any).project_id && contract.project_name ? (
                <span
                  className="text-xs cursor-pointer text-primary hover:underline truncate"
                  onClick={() => navigate(`/projects/${(contract as any).project_id}`)}
                  title={t('data-contracts:detailsView.metadata.projectIdTitle', 'Project ID: {{id}}', { id: (contract as any).project_id })}
                >
                  {contract.project_name}
                </span>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.tenant', 'Tenant')}:</Label>
              {contract.tenant ? (
                <span className="text-xs text-muted-foreground truncate">{contract.tenant}</span>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            {/* #854: resolve the contract's dataProduct reference to a navigable product link. */}
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.dataProduct', 'Data Product')}:</Label>
              {contract.dataProductId ? (
                <span
                  className="text-xs cursor-pointer text-primary hover:underline truncate"
                  onClick={() => navigate(`/data-products/${contract.dataProductId}`)}
                  title={t('data-contracts:detailsView.metadata.dataProductIdTitle', 'Product ID: {{id}}', { id: contract.dataProductId })}
                >
                  {contract.dataProductName || contract.dataProduct}
                </span>
              ) : contract.dataProduct ? (
                <span className="text-xs text-muted-foreground truncate">{contract.dataProduct}</span>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.team', 'Team')}:</Label>
              {contract.owner_team_id && contract.owner_team_name ? (
                <span
                  className="text-xs cursor-pointer text-primary hover:underline truncate"
                  onClick={() => navigate(`/teams/${contract.owner_team_id}`)}
                  title={t('data-contracts:detailsView.metadata.teamIdTitle', 'Team ID: {{id}}', { id: contract.owner_team_id })}
                >
                  {contract.owner_team_name}
                </span>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.apiVersion', 'API Ver')}:</Label>
              {contract.apiVersion ? (
                <Badge variant="outline" className="text-xs">{contract.apiVersion}</Badge>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.created', 'Created')}:</Label>
              {contract.created ? (
                <span className="text-xs text-muted-foreground truncate">{formatDate(contract.created)}</span>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.updated', 'Updated')}:</Label>
              {contract.updated ? (
                <span className="text-xs text-muted-foreground truncate">{formatDate(contract.updated)}</span>
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.cert', 'Cert')}:</Label>
              {(contract.certification_level || contract.inherited_certification_level) ? (
                <CertificationBadge
                  certificationLevel={contract.certification_level}
                  inheritedCertificationLevel={contract.inherited_certification_level}
                  certifiedAt={contract.certified_at}
                  certifiedBy={contract.certified_by}
                  levels={certificationLevels}
                  size="sm"
                />
              ) : (
                <span className="text-xs text-muted-foreground">—</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground min-w-[4rem]">{t('data-contracts:detailsView.metadata.published', 'Published')}:</Label>
              {contract.publication_scope && contract.publication_scope !== 'none' ? (
                <PublicationScopeBadge
                  scope={contract.publication_scope as PublicationScope}
                  publishedAt={contract.published_at}
                  publishedBy={contract.published_by}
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
                <Label className="text-xs text-muted-foreground mb-1.5 block">{t('data-contracts:detailsView.metadata.tags', 'Tags')}:</Label>
                <div className="flex flex-wrap gap-1">
                  {(contract.tags || []).length > 0 ? (
                    (contract.tags || []).map((tag, index) => (
                      <TagChip key={index} tag={tag} size="sm" />
                    ))
                  ) : (
                    <span className="text-xs text-muted-foreground">{t('data-contracts:details.coreMetadata.noTags', 'No tags')}</span>
                  )}
                </div>
              </div>
              {canReadConcepts && (
                <div className="flex-1 min-w-0" data-testid="contract-linked-concepts">
                  <Label className="text-xs text-muted-foreground mb-1.5 block">{t('data-contracts:detailsView.metadata.linkedBusinessConcepts', 'Linked Business Concepts')}:</Label>
                  <LinkedConceptChips
                    links={links}
                    onRemove={canEditInPlace && canWriteConcepts ? (id) => removeLink(id) : undefined}
                    trailing={canEditInPlace && canWriteConcepts ? <Button size="sm" variant="outline" onClick={() => setIriDialogOpen(true)} className="h-6 text-xs">{t('common:actions.add', 'Add')}</Button> : undefined}
                  />
                </div>
              )}
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Structured Description (ODCS) */}
      <SectionGate section="description" resetKey={contract.id} render={sectionRender('description')}>
        {() => (
          contract.description && (contract.description.purpose || contract.description.usage || contract.description.limitations) && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center justify-between">
                  <span className="flex items-center">
                    <FileText className="mr-2 h-5 w-5" />
                    {t('common:labels.description', 'Description')}
                  </span>
                  {canEditInPlace && (
                    <Button size="sm" variant="outline" onClick={() => setIsBasicFormOpen(true)}>
                      <Pencil className="h-4 w-4" />
                    </Button>
                  )}
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                {contract.description.purpose && (
                  <div>
                    <Label>{t('data-contracts:detailsView.description.purpose', 'Purpose')}:</Label>
                    <p className="text-sm mt-1">{contract.description.purpose}</p>
                  </div>
                )}
                {contract.description.limitations && (
                  <div>
                    <Label>{t('data-contracts:detailsView.description.limitations', 'Limitations')}:</Label>
                    <p className="text-sm mt-1">{contract.description.limitations}</p>
                  </div>
                )}
                {contract.description.usage && (
                  <div>
                    <Label>{t('data-contracts:detailsView.description.usage', 'Usage')}:</Label>
                    <p className="text-sm mt-1">{contract.description.usage}</p>
                  </div>
                )}
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* Ownership Panel (with imported ODCS contacts) */}
      <SectionGate section="ownership" resetKey={contract.id} render={sectionRender('ownership')}>
        {() => (
          contract.id && (
            <OwnershipPanel
              objectType="data_contract"
              objectId={contract.id}
              canAssign={canEditInPlace}
              className="mb-6"
              importedContacts={contract.team?.map((m) => ({
                username: m.username,
                name: m.name,
                email: m.email,
                role: m.role,
                description: m.description,
                dateIn: m.dateIn,
                dateOut: m.dateOut,
              }))}
              importedContactsLabel={t('data-contracts:detailsView.panels.importedContacts', 'Imported Contacts')}
              ownerTeamId={contract.owner_team_id}
              ownerTeamName={contract.owner_team_name}
            />
          )
        )}
      </SectionGate>

      {/* Schemas Section */}
      <SectionGate section="schemas" resetKey={contract.id} render={sectionRender('schemas')}>
        {() => (
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between">
                <div>
                  <CardTitle className="text-xl">{t('data-contracts:detailsView.schemas.title', 'Schemas ({{count}})', { count: contract.schema?.length || 0 })}</CardTitle>
                  <CardDescription>{t('data-contracts:detailsView.schemas.subtitle', 'Database schema definitions')}</CardDescription>
                </div>
                <div className="flex gap-2">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      {/* Wrapper span: a disabled button emits no pointer events of its own. */}
                      <span tabIndex={isDqxJobInstalled ? -1 : 0}>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => setIsDqxSchemaSelectOpen(true)}
                          disabled={!contract.schema || contract.schema.length === 0 || !isDqxJobInstalled}
                        >
                          <Sparkles className="h-4 w-4 mr-1.5" />
                          {t('data-contracts:detailsView.schemas.profileWithDqx', 'Profile with DQX')}
                        </Button>
                      </span>
                    </TooltipTrigger>
                    {!isDqxJobInstalled && (
                      <TooltipContent className="max-w-xs">
                        <p>{t('data-contracts:detailsView.schemas.dqxAdminHint', 'Ask your admin to enable the background job.')}</p>
                        {canRequestJobEnablement && (
                          <button
                            type="button"
                            onClick={handleRequestDqxJob}
                            disabled={isRequestingDqxJob}
                            className="mt-1 inline-flex items-center underline underline-offset-2 hover:no-underline disabled:opacity-60"
                          >
                            {isRequestingDqxJob && <ActionSpinner className="h-3 w-3 mr-1" />}
                            {isRequestingDqxJob ? t('data-contracts:detailsView.schemas.notifyingAdmin', 'Notifying admin...') : t('data-contracts:detailsView.schemas.notifyAdmin', 'Notify admin')}
                          </button>
                        )}
                      </TooltipContent>
                    )}
                  </Tooltip>
                  {canEditInPlace && (
                    <>
                      <Button size="sm" variant="outline" onClick={() => setIsInferFromCatalogOpen(true)} disabled={isInferringSchema}>
                        {isInferringSchema ? <ActionSpinner className="mr-1.5" /> : <Database className="h-4 w-4 mr-1.5" />}
                        {isInferringSchema ? t('data-contracts:detailsView.schemas.inferring', 'Inferring...') : t('data-contracts:detailsView.schemas.inferFromCatalog', 'Infer from Catalog')}
                      </Button>
                      <Button size="sm" variant="outline" onClick={() => setIsInferFromAssetOpen(true)} disabled={isInferringSchema}>
                        <Package className="h-4 w-4 mr-1.5" />
                        {t('data-contracts:detailsView.schemas.inferFromAsset', 'Infer from Asset')}
                      </Button>
                      <Button size="sm" onClick={() => { setEditingSchemaIndex(null); setIsSchemaFormOpen(true); }}>
                        <Plus className="h-4 w-4 mr-1.5" />
                        {t('data-contracts:schemaEditor.addSchema', 'Add Schema')}
                      </Button>
                    </>
                  )}
                </div>
              </div>
            </CardHeader>
            <CardContent>
              {isProfilingRunning && (
                <Alert className="mb-4">
                  <ActionSpinner />
                  <AlertDescription className="flex items-center justify-between">
                    <span>
                      {t('data-contracts:detailsView.schemas.profilingInProgress', 'DQX profiling in progress... Results will appear here when complete.')}
                    </span>
                  </AlertDescription>
                </Alert>
              )}
              {!isProfilingRunning && pendingSuggestionsCount > 0 && (
                <Alert className="mb-4">
                  <Sparkles className="h-4 w-4" />
                  <AlertDescription className="flex items-center justify-between">
                    <span>
                      {t('data-contracts:detailsView.schemas.suggestionsAvailable', '{{count}} quality check suggestions available from DQX profiling', { count: pendingSuggestionsCount })}
                    </span>
                    <Button 
                      size="sm" 
                      variant="outline" 
                      onClick={() => handleOpenSuggestions()}
                    >
                      {t('data-contracts:detailsView.schemas.reviewSuggestions', 'Review Suggestions')}
                    </Button>
                  </AlertDescription>
                </Alert>
              )}
              {isInferringSchema && (
                <Alert className="mb-4">
                  <ActionSpinner />
                  <AlertDescription>
                    {t('data-contracts:detailsView.schemas.inferringSchemaWait', 'Inferring schema... This may take a moment.')}
                  </AlertDescription>
                </Alert>
              )}
              {!contract.schema || contract.schema.length === 0 ? (
                <div className="text-center py-12 border-2 border-dashed border-muted-foreground/25 rounded-lg">
                  <div className="text-muted-foreground mb-2">{t('data-contracts:detailsView.schemas.noSchemasYet', 'No schemas defined yet')}</div>
                  <div className="text-sm text-muted-foreground mb-4">
                    {canEditInPlace
                      ? t('data-contracts:detailsView.schemas.defineStructure', 'Define the structure of your data by adding schemas')
                      : t('data-contracts:detailsView.schemas.noSchemasReadOnly', 'This contract has no schemas defined')}
                  </div>
                  {canEditInPlace && (
                    <div className="flex gap-3 justify-center flex-wrap">
                      <Button variant="outline" onClick={() => setIsInferFromCatalogOpen(true)} disabled={isInferringSchema}>
                        {isInferringSchema ? <ActionSpinner className="mr-2" /> : <Database className="h-4 w-4 mr-2" />}
                        {isInferringSchema ? t('data-contracts:detailsView.schemas.inferringSchema', 'Inferring Schema...') : t('data-contracts:detailsView.schemas.inferFromCatalog', 'Infer from Catalog')}
                      </Button>
                      <Button variant="outline" onClick={() => setIsInferFromAssetOpen(true)} disabled={isInferringSchema}>
                        <Package className="h-4 w-4 mr-2" />
                        {t('data-contracts:detailsView.schemas.inferFromAsset', 'Infer from Asset')}
                      </Button>
                      <Button onClick={() => { setEditingSchemaIndex(null); setIsSchemaFormOpen(true); }}>
                        <Plus className="h-4 w-4 mr-2" />
                        {t('data-contracts:detailsView.schemas.addSchemaManually', 'Add Schema Manually')}
                      </Button>
                    </div>
                  )}
                </div>
              ) : contract.schema.length === 1 ? (
                  // Single schema - simple view
                  <div className="space-y-4">
                    <div className="flex items-center gap-4 justify-between">
                      <div>
                        <Label className="text-base font-semibold">{contract.schema[0].name || t('data-contracts:detailsView.schemas.tableFallback', 'Table {{number}}', { number: 1 })}</Label>
                        {contract.schema[0].name && schemaLinks[contract.schema[0].name] && schemaLinks[contract.schema[0].name].length > 0 && (
                          <div className="text-xs text-muted-foreground mt-1 flex flex-wrap gap-2">
                            {schemaLinks[contract.schema[0].name].map((link, idx) => (
                              <span key={idx} className="inline-flex items-center gap-1">
                                <Shapes className="h-3 w-3" />
                                <ConceptLink iri={link.iri} label={link.label} />
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                      <div className="flex gap-2">
                        {contract.schema[0].physicalName && (
                          <a
                            href={`/catalog-commander?table=${encodeURIComponent(contract.schema[0].physicalName)}`}
                            className="flex items-center gap-1.5 text-sm text-primary hover:underline"
                            target="_blank"
                            rel="noopener noreferrer"
                            title={t('data-contracts:detailsView.schemas.openInCatalogCommander', 'Open {{name}} in Catalog Commander', { name: contract.schema[0].physicalName })}
                          >
                            <Database className="h-4 w-4" />
                            {contract.schema[0].physicalName}
                          </a>
                        )}
                        {canEditInPlace && (
                          <>
                            <Button size="sm" variant="ghost" disabled={loadingEditProperties} onClick={() => handleEditSchema(0)}>
                              {loadingEditProperties ? <ActionSpinner /> : <Pencil className="h-4 w-4" />}
                            </Button>
                            <Button size="sm" variant="ghost" onClick={() => handleDeleteSchema(0)} className="text-destructive hover:text-destructive">
                              <Trash2 className="h-4 w-4" />
                            </Button>
                          </>
                        )}
                      </div>
                    </div>
                    {renderSchemaPropertiesTable()}

                    {/* Schema Authoritative Definitions */}
                    {sectionRender('authoritative-definitions') === 'show' && (() => {
                      const schemaId = (contract.schema[0] as any).id || contract.schema[0].name
                      const defs = schemaAuthDefs[schemaId] || []
                      return (
                        <div className="mt-4 pt-4 border-t">
                          <div className="flex items-center justify-between mb-3">
                            <h4 className="text-sm font-semibold">{t('data-contracts:detailsView.authDefs.schemaTitle', 'Authoritative Definitions ({{count}})', { count: defs.length })}</h4>
                            {canEditInPlace && (
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => {
                                  setActiveSchemaIdForAuthDef(schemaId)
                                  setEditingSchemaAuthDef(null)
                                  setIsSchemaAuthDefFormOpen(true)
                                }}
                              >
                                <Plus className="h-3 w-3 mr-1" />
                                {t('common:actions.add', 'Add')}
                              </Button>
                            )}
                          </div>
                          {defs.length === 0 ? (
                            <p className="text-xs text-muted-foreground">{t('data-contracts:detailsView.authDefs.noneForSchema', 'No authoritative definitions for this schema.')}</p>
                          ) : (
                            <div className="space-y-2">
                              {defs.map((def, idx) => (
                                <div key={def.id} className="flex items-start justify-between p-2 border rounded text-xs">
                                  <div className="space-y-1 flex-1">
                                    <Badge variant="secondary" className="text-xs">{def.type}</Badge>
                                    <a href={def.url} target="_blank" rel="noreferrer" className="text-primary hover:underline block break-all">
                                      {def.url}
                                    </a>
                                  </div>
                                  {canEditInPlace && (
                                    <div className="flex gap-1 ml-2">
                                      <Button
                                        size="sm"
                                        variant="ghost"
                                        onClick={() => {
                                          setEditingSchemaAuthDef({ schemaId, index: idx })
                                          setIsSchemaAuthDefFormOpen(true)
                                        }}
                                        className="h-6 w-6 p-0"
                                      >
                                        <Pencil className="h-3 w-3" />
                                      </Button>
                                      <Button
                                        size="sm"
                                        variant="ghost"
                                        onClick={() => handleDeleteSchemaAuthDef(schemaId, idx)}
                                        className="h-6 w-6 p-0 text-destructive hover:text-destructive"
                                      >
                                        <Trash2 className="h-3 w-3" />
                                      </Button>
                                    </div>
                                  )}
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )
                    })()}
                  </div>
                ) : contract.schema.length > 6 ? (
                  // Many schemas - use dropdown selector
                  <div className="space-y-4">
                    <div className="flex items-center gap-4">
                      <Label>{t('data-contracts:detailsView.schemas.selectSchema', 'Select Schema')}:</Label>
                      <Select value={selectedSchemaIndex.toString()} onValueChange={(value) => setSelectedSchemaIndex(parseInt(value))}>
                        <SelectTrigger className="w-80">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent className="max-h-[40vh] overflow-y-auto" position="popper" sideOffset={5}>
                          {contract.schema.map((schemaObj, idx) => (
                            <SelectItem key={idx} value={idx.toString()}>
                              {schemaObj.name || t('data-contracts:detailsView.schemas.tableFallback', 'Table {{number}}', { number: idx + 1 })} {t('data-contracts:detailsView.schemas.columnsCount', '({{count}} columns)', { count: schemaPropTotal[schemaObj.name] ?? schemaObj.propertyCount ?? 0 })}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-4">
                      <div className="flex items-center gap-4 justify-between">
                        <div>
                          <Label className="text-base font-semibold">{contract.schema[selectedSchemaIndex]?.name || t('data-contracts:detailsView.schemas.tableFallback', 'Table {{number}}', { number: selectedSchemaIndex + 1 })}</Label>
                          {contract.schema[selectedSchemaIndex]?.stableId && (
                            <span className="ml-2 text-xs font-mono text-muted-foreground" title={t('data-contracts:detailsView.stableIdTitle', 'ODCS StableId')}>{contract.schema[selectedSchemaIndex].stableId}</span>
                          )}
                          {contract.schema[selectedSchemaIndex]?.relationships && contract.schema[selectedSchemaIndex].relationships!.length > 0 && (
                            <Badge variant="outline" className="ml-2 text-xs">
                              <Link2 className="h-3 w-3 mr-1" />
                              {t('data-contracts:detailsView.schemas.fkCount', '{{count}} FK', { count: contract.schema[selectedSchemaIndex].relationships!.length })}
                            </Badge>
                          )}
                          {contract.schema[selectedSchemaIndex]?.name && schemaLinks[contract.schema[selectedSchemaIndex].name] && schemaLinks[contract.schema[selectedSchemaIndex].name].length > 0 && (
                            <div className="text-xs text-muted-foreground mt-1 flex flex-wrap gap-2">
                              {schemaLinks[contract.schema[selectedSchemaIndex].name].map((link, idx) => (
                                <span key={idx} className="inline-flex items-center gap-1">
                                  <Shapes className="h-3 w-3" />
                                  <ConceptLink iri={link.iri} label={link.label} />
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                        <div className="flex gap-2">
                          {contract.schema[selectedSchemaIndex]?.physicalName && (
                            <a
                              href={`/catalog-commander?table=${encodeURIComponent(contract.schema[selectedSchemaIndex].physicalName)}`}
                              className="flex items-center gap-1.5 text-sm text-primary hover:underline"
                              target="_blank"
                              rel="noopener noreferrer"
                              title={t('data-contracts:detailsView.schemas.openInCatalogCommander', 'Open {{name}} in Catalog Commander', { name: contract.schema[selectedSchemaIndex].physicalName })}
                            >
                              <Database className="h-4 w-4" />
                              {contract.schema[selectedSchemaIndex].physicalName}
                            </a>
                          )}
                          {canEditInPlace && (
                            <>
                              <Button size="sm" variant="ghost" disabled={loadingEditProperties} onClick={() => handleEditSchema(selectedSchemaIndex)}>
                                {loadingEditProperties ? <ActionSpinner /> : <Pencil className="h-4 w-4" />}
                              </Button>
                              <Button size="sm" variant="ghost" onClick={() => handleDeleteSchema(selectedSchemaIndex)} className="text-destructive hover:text-destructive">
                                <Trash2 className="h-4 w-4" />
                              </Button>
                            </>
                          )}
                        </div>
                      </div>
                      {renderSchemaPropertiesTable()}

                      {/* Schema Authoritative Definitions */}
                      {sectionRender('authoritative-definitions') === 'show' && (() => {
                        const schemaId = (contract.schema[selectedSchemaIndex] as any).id || contract.schema[selectedSchemaIndex].name
                        const defs = schemaAuthDefs[schemaId] || []
                        return (
                          <div className="mt-4 pt-4 border-t">
                            <div className="flex items-center justify-between mb-3">
                              <h4 className="text-sm font-semibold">{t('data-contracts:detailsView.authDefs.schemaTitle', 'Authoritative Definitions ({{count}})', { count: defs.length })}</h4>
                              {canEditInPlace && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => {
                                    setActiveSchemaIdForAuthDef(schemaId)
                                    setEditingSchemaAuthDef(null)
                                    setIsSchemaAuthDefFormOpen(true)
                                  }}
                                >
                                  <Plus className="h-3 w-3 mr-1" />
                                  {t('common:actions.add', 'Add')}
                                </Button>
                              )}
                            </div>
                            {defs.length === 0 ? (
                              <p className="text-xs text-muted-foreground">{t('data-contracts:detailsView.authDefs.noneForSchema', 'No authoritative definitions for this schema.')}</p>
                            ) : (
                              <div className="space-y-2">
                                {defs.map((def, idx) => (
                                  <div key={def.id} className="flex items-start justify-between p-2 border rounded text-xs">
                                    <div className="space-y-1 flex-1">
                                      <Badge variant="secondary" className="text-xs">{def.type}</Badge>
                                      <a href={def.url} target="_blank" rel="noreferrer" className="text-primary hover:underline block break-all">
                                        {def.url}
                                      </a>
                                    </div>
                                    {canEditInPlace && (
                                      <div className="flex gap-1 ml-2">
                                        <Button
                                          size="sm"
                                          variant="ghost"
                                          onClick={() => {
                                            setEditingSchemaAuthDef({ schemaId, index: idx })
                                            setIsSchemaAuthDefFormOpen(true)
                                          }}
                                          className="h-6 w-6 p-0"
                                        >
                                          <Pencil className="h-3 w-3" />
                                        </Button>
                                        <Button
                                          size="sm"
                                          variant="ghost"
                                          onClick={() => handleDeleteSchemaAuthDef(schemaId, idx)}
                                          className="h-6 w-6 p-0 text-destructive hover:text-destructive"
                                        >
                                          <Trash2 className="h-3 w-3" />
                                        </Button>
                                      </div>
                                    )}
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        )
                      })()}
                    </div>
                  </div>
                ) : (
                  // Few schemas - use tabs with custom scrollable container
                  <div className="space-y-4">
                    <div className="w-full overflow-x-auto">
                      <div className="flex border-b border-border">
                        {contract.schema.map((schemaObj, idx) => (
                          <button
                            key={idx}
                            onClick={() => setSelectedSchemaIndex(idx)}
                            className={`flex-shrink-0 px-4 py-2 text-sm font-medium whitespace-nowrap border-b-2 transition-colors ${
                              selectedSchemaIndex === idx
                                ? 'border-primary text-primary'
                                : 'border-transparent text-muted-foreground hover:text-foreground hover:border-muted-foreground'
                            }`}
                          >
                            {schemaObj.name || t('data-contracts:detailsView.schemas.tableFallback', 'Table {{number}}', { number: idx + 1 })}
                            <span className="ml-2 text-xs">
                              ({schemaPropTotal[schemaObj.name] ?? schemaObj.propertyCount ?? schemaObj.properties?.length ?? 0})
                            </span>
                          </button>
                        ))}
                      </div>
                    </div>
                    <div className="space-y-4">
                      <div className="flex items-center gap-4 justify-between">
                        <div>
                          <Label className="text-base font-semibold">{contract.schema[selectedSchemaIndex]?.name || t('data-contracts:detailsView.schemas.tableFallback', 'Table {{number}}', { number: selectedSchemaIndex + 1 })}</Label>
                          {contract.schema[selectedSchemaIndex]?.stableId && (
                            <span className="ml-2 text-xs font-mono text-muted-foreground" title={t('data-contracts:detailsView.stableIdTitle', 'ODCS StableId')}>{contract.schema[selectedSchemaIndex].stableId}</span>
                          )}
                          {contract.schema[selectedSchemaIndex]?.relationships && contract.schema[selectedSchemaIndex].relationships!.length > 0 && (
                            <Badge variant="outline" className="ml-2 text-xs">
                              <Link2 className="h-3 w-3 mr-1" />
                              {t('data-contracts:detailsView.schemas.fkCount', '{{count}} FK', { count: contract.schema[selectedSchemaIndex].relationships!.length })}
                            </Badge>
                          )}
                          {contract.schema[selectedSchemaIndex]?.name && schemaLinks[contract.schema[selectedSchemaIndex].name] && schemaLinks[contract.schema[selectedSchemaIndex].name].length > 0 && (
                            <div className="text-xs text-muted-foreground mt-1 flex flex-wrap gap-2">
                              {schemaLinks[contract.schema[selectedSchemaIndex].name].map((link, idx) => (
                                <span key={idx} className="inline-flex items-center gap-1">
                                  <Shapes className="h-3 w-3" />
                                  <ConceptLink iri={link.iri} label={link.label} />
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                        <div className="flex gap-2">
                          {contract.schema[selectedSchemaIndex]?.physicalName && (
                            <a
                              href={`/catalog-commander?table=${encodeURIComponent(contract.schema[selectedSchemaIndex].physicalName)}`}
                              className="flex items-center gap-1.5 text-sm text-primary hover:underline"
                              target="_blank"
                              rel="noopener noreferrer"
                              title={t('data-contracts:detailsView.schemas.openInCatalogCommander', 'Open {{name}} in Catalog Commander', { name: contract.schema[selectedSchemaIndex].physicalName })}
                            >
                              <Database className="h-4 w-4" />
                              {contract.schema[selectedSchemaIndex].physicalName}
                            </a>
                          )}
                          {canEditInPlace && (
                            <>
                              <Button size="sm" variant="ghost" disabled={loadingEditProperties} onClick={() => handleEditSchema(selectedSchemaIndex)}>
                                {loadingEditProperties ? <ActionSpinner /> : <Pencil className="h-4 w-4" />}
                              </Button>
                              <Button size="sm" variant="ghost" onClick={() => handleDeleteSchema(selectedSchemaIndex)} className="text-destructive hover:text-destructive">
                                <Trash2 className="h-4 w-4" />
                              </Button>
                            </>
                          )}
                        </div>
                      </div>
                      {renderSchemaPropertiesTable()}

                      {/* Schema Authoritative Definitions */}
                      {sectionRender('authoritative-definitions') === 'show' && (() => {
                        const schemaId = (contract.schema[selectedSchemaIndex] as any).id || contract.schema[selectedSchemaIndex].name
                        const defs = schemaAuthDefs[schemaId] || []
                        return (
                          <div className="mt-4 pt-4 border-t">
                            <div className="flex items-center justify-between mb-3">
                              <h4 className="text-sm font-semibold">{t('data-contracts:detailsView.authDefs.schemaTitle', 'Authoritative Definitions ({{count}})', { count: defs.length })}</h4>
                              {canEditInPlace && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => {
                                    setActiveSchemaIdForAuthDef(schemaId)
                                    setEditingSchemaAuthDef(null)
                                    setIsSchemaAuthDefFormOpen(true)
                                  }}
                                >
                                  <Plus className="h-3 w-3 mr-1" />
                                  {t('common:actions.add', 'Add')}
                                </Button>
                              )}
                            </div>
                            {defs.length === 0 ? (
                              <p className="text-xs text-muted-foreground">{t('data-contracts:detailsView.authDefs.noneForSchema', 'No authoritative definitions for this schema.')}</p>
                            ) : (
                              <div className="space-y-2">
                                {defs.map((def, idx) => (
                                  <div key={def.id} className="flex items-start justify-between p-2 border rounded text-xs">
                                    <div className="space-y-1 flex-1">
                                      <Badge variant="secondary" className="text-xs">{def.type}</Badge>
                                      <a href={def.url} target="_blank" rel="noreferrer" className="text-primary hover:underline block break-all">
                                        {def.url}
                                      </a>
                                    </div>
                                    {canEditInPlace && (
                                      <div className="flex gap-1 ml-2">
                                        <Button
                                          size="sm"
                                          variant="ghost"
                                          onClick={() => {
                                            setEditingSchemaAuthDef({ schemaId, index: idx })
                                            setIsSchemaAuthDefFormOpen(true)
                                          }}
                                          className="h-6 w-6 p-0"
                                        >
                                          <Pencil className="h-3 w-3" />
                                        </Button>
                                        <Button
                                          size="sm"
                                          variant="ghost"
                                          onClick={() => handleDeleteSchemaAuthDef(schemaId, idx)}
                                          className="h-6 w-6 p-0 text-destructive hover:text-destructive"
                                        >
                                          <Trash2 className="h-3 w-3" />
                                        </Button>
                                      </div>
                                    )}
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        )
                      })()}
                    </div>
                  </div>
                )
              }
            </CardContent>
          </Card>
        )}
      </SectionGate>

      {/* Linked Data Products Section */}
      <SectionGate section="linked-products" resetKey={contract.id} render={sectionRender('linked-products', linkedProducts.length > 0)}>
        {() => (
          (
            <Card>
              <CardHeader>
              <div className="flex items-center justify-between">
                <div>
                  <CardTitle className="text-xl flex items-center gap-2">
                    <Package className="h-5 w-5 text-primary" />
                    {t('data-contracts:detailsView.linkedProducts.title', 'Linked Data Products ({{count}})', { count: linkedProducts.length })}
                  </CardTitle>
                  <CardDescription>{t('data-contracts:detailsView.linkedProducts.subtitle', 'Data Products using this contract for deliverables')}</CardDescription>
                </div>
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setIsLinkProductDialogOpen(true)}
                    disabled={!contract || !isContractPublishable(contract, contractGroups)}
                  >
                    <Plus className="h-4 w-4 mr-1.5" />
                    {t('data-contracts:detailsView.linkedProducts.linkExisting', 'Link to Existing Product')}
                  </Button>
                  <Button
                    size="sm"
                    onClick={() => setIsCreateProductDialogOpen(true)}
                    disabled={!contract || !isContractPublishable(contract, contractGroups)}
                  >
                    <Plus className="h-4 w-4 mr-1.5" />
                    {t('data-contracts:detailsView.linkedProducts.createProduct', 'Create Data Product')}
                  </Button>
                </div>
              </div>
            </CardHeader>
            <CardContent>
              <ContentSkeleton
                loading={linkedProductsFirstLoad}
                empty={linkedProducts.length === 0}
                emptyMessage={
                    <div className="text-center py-12 border-2 border-dashed border-muted-foreground/25 rounded-lg">
                      <Package className="h-12 w-12 mx-auto text-muted-foreground/50 mb-3" />
                      <div className="text-muted-foreground mb-2">{t('data-contracts:detailsView.linkedProducts.noneYet', 'No linked data products yet')}</div>
                      <div className="text-sm text-muted-foreground mb-4">
                        {t('data-contracts:detailsView.linkedProducts.emptyHint', 'Create a data product that uses this contract to govern a deliverable')}
                      </div>
                      {contract && isContractPublishable(contract, contractGroups) ? (
                        <Button onClick={() => setIsCreateProductDialogOpen(true)}>
                          <Plus className="h-4 w-4 mr-2" />
                          {t('data-contracts:detailsView.linkedProducts.createProduct', 'Create Data Product')}
                        </Button>
                      ) : (
                        <div className="text-sm text-muted-foreground italic">
                          {t('data-contracts:detailsView.linkedProducts.statusRequirement', "Contract must be in 'active' or 'approved' status")}
                        </div>
                      )}
                    </div>
                }
              >
              <div className="space-y-3">
                {(linkedProductsFirstLoad ? LINKED_PRODUCTS_SAMPLE : linkedProducts).map((product) => {
                  // Find output ports that use this contract
                  const linkedPorts = product.outputPorts?.filter(port => port.contractId === contractId) || [];
                  return (
                    <div
                      key={product.id}
                      className="p-4 border rounded-lg hover:bg-muted/50 transition-colors cursor-pointer"
                      onClick={() => navigate(`${productBasePath}/${product.id}`)}
                    >
                      <div className="flex items-start justify-between">
                        <div className="flex-1">
                          <div className="font-medium text-base">{product.name || t('data-contracts:detailsView.linkedProducts.unnamedProduct', 'Unnamed Product')}</div>
                          {product.description?.purpose && (
                            <p className="text-sm text-muted-foreground mt-1">{product.description.purpose}</p>
                          )}
                          <div className="flex items-center gap-3 mt-2">
                            <Badge variant="outline" className="text-xs">
                              v{product.version}
                            </Badge>
                            <Badge variant="secondary" className="text-xs">
                              {product.status}
                            </Badge>
                          </div>
                          {linkedPorts.length > 0 && (
                            <div className="mt-2 text-xs text-muted-foreground">
                              {t('data-contracts:detailsView.linkedProducts.deliverables', 'Deliverables: {{ports}}', { count: linkedPorts.length, ports: linkedPorts.map(port => `${port.name} (v${port.version})`).join(', ') })}
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
              </ContentSkeleton>
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Quality Rules Section */}
      <SectionGate section="quality-rules" resetKey={contract.id} render={sectionRender('quality-rules', (contract.qualityRules?.length ?? 0) > 0)}>
        {() => (
          (
            <Card>
              <CardHeader>
              <div className="flex items-center justify-between">
                <div>
                  <CardTitle className="text-xl">{t('data-contracts:detailsView.qualityRules.title', 'Quality Rules ({{count}})', { count: contract.qualityRules?.length || 0 })}</CardTitle>
                  <CardDescription>{t('data-contracts:detailsView.qualityRules.subtitle', 'Data quality checks and validations')}</CardDescription>
                </div>
                {canEditInPlace && (
                  <Button size="sm" onClick={() => { setEditingQualityRuleIndex(null); setIsQualityRuleFormOpen(true); }}>
                    <Plus className="h-4 w-4 mr-1.5" />
                    {t('data-contracts:details.qualityRules.addRule', 'Add Rule')}
                  </Button>
                )}
              </div>
            </CardHeader>
            <CardContent>
              {contract.qualityRules && contract.qualityRules.length > 0 ? (
                <div className="space-y-3">
                  {contract.qualityRules.map((rule, idx) => (
                    <div key={idx} className="border rounded-lg p-3 flex items-center justify-between">
                      <div>
                        <div className="font-medium">{rule.name}</div>
                        <div className="text-sm text-muted-foreground flex flex-wrap gap-2 mt-1">
                          <Badge variant="outline" className="text-xs">{rule.dimension}</Badge>
                          <Badge variant="secondary" className="text-xs">{rule.severity}</Badge>
                          <span>{rule.type}</span>
                          {(rule.metric || rule.rule) && (
                            <span className="font-mono text-xs" data-testid="quality-rule-metric">
                              {rule.metric || rule.rule}
                              {rule.rule_status === 'alias' && rule.rule && ` (${t('data-contracts:quality.legacyNameShort', 'legacy name')}: ${rule.rule})`}
                              {rule.rule_status === 'legacy' && ` (${t('data-contracts:quality.legacyNameShort', 'legacy name')})`}
                              {rule.rule_status === 'unknown' && ` (${t('data-contracts:quality.unknownNameShort', 'unknown name')})`}
                            </span>
                          )}
                          {rule.origin && rule.origin !== 'contract' && (
                            <Badge variant="outline" className="text-xs" data-testid="quality-rule-origin-badge">
                              {t(`data-contracts:quality.origins.${rule.origin}`, rule.origin)}
                            </Badge>
                          )}
                        </div>
                      </div>
                      {canEditInPlace && (
                        <div className="flex gap-2">
                          <Button size="sm" variant="ghost" onClick={() => { setEditingQualityRuleIndex(idx); setIsQualityRuleFormOpen(true); }}>
                            <Pencil className="h-4 w-4" />
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => handleDeleteQualityRule(idx)} className="text-destructive hover:text-destructive">
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-sm text-muted-foreground text-center py-8">{t('data-contracts:detailsView.qualityRules.empty', 'No quality rules defined. Click "Add Rule" to create one.')}</p>
              )}
              {contract.qualityRules && contract.qualityRules.length > 0 && (
                <QualityRuleValidationPanel contractId={contract.id} reloadKey={contract.qualityRules} />
              )}
              {contract.qualityRules && contract.qualityRules.length > 0 && (
                <QualityChecksRun contractId={contract.id} canRun={canWriteContracts}
                  onRunEnded={() => setQualityRunsEnded((n) => n + 1)} />
              )}
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* ODCS Team Metadata (read-only provenance) */}
      <SectionGate section="team" resetKey={contract.id} render={sectionRender('team')}>
        {() => (
          (contract.team?.length || teamMetaName || teamMetaDesc) && (
            <Card>
              <CardHeader>
              <div className="flex items-center justify-between">
                <div>
                  <CardTitle className="text-xl">{t('data-contracts:detailsView.teamMetadata.title', 'ODCS Team Metadata')}</CardTitle>
                  <CardDescription>{t('data-contracts:detailsView.teamMetadata.subtitle', 'Read-only provenance from imported contract YAML. Manage ownership via the Owners panel above.')}</CardDescription>
                </div>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Team metadata (ODCS v3.1.0) */}
              {(teamMetaName || teamMetaDesc) && (
                <div className="grid grid-cols-2 gap-4 border rounded-lg p-4 bg-muted/30">
                  <div className="space-y-1">
                    <Label className="text-xs text-muted-foreground">{t('data-contracts:detailsView.teamMetadata.teamName', 'Team Name')}</Label>
                    <p className="text-sm">{teamMetaName || '—'}</p>
                  </div>
                  <div className="space-y-1">
                    <Label className="text-xs text-muted-foreground">{t('data-contracts:detailsView.teamMetadata.teamDescription', 'Team Description')}</Label>
                    <p className="text-sm">{teamMetaDesc || '—'}</p>
                  </div>
                </div>
              )}

              {/* Team members list (read-only) */}
              {contract.team && contract.team.length > 0 ? (
                <div className="space-y-2">
                  {contract.team.map((member, idx) => (
                    <div key={idx} className="flex items-center justify-between p-3 border rounded-lg">
                      <div className="flex items-center gap-3">
                        <Badge variant="outline">{member.role}</Badge>
                        <span className="text-sm">{member.name || member.username || member.email}</span>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-sm text-muted-foreground text-center py-4">{t('data-contracts:detailsView.teamMetadata.noMembers', 'No imported team members.')}</p>
              )}
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* SLA & Infrastructure Section */}
      <SectionGate section="sla" resetKey={contract.id} render={sectionRender('sla', (!!contract.sla && Object.values(contract.sla).some((v) => v != null)) || serversList.length > 0)}>
        {() => (
          (
            <Card>
              <CardHeader>
              <CardTitle className="text-xl">{t('data-contracts:detailsView.sla.title', 'SLA & Infrastructure')}</CardTitle>
              <CardDescription>{t('data-contracts:detailsView.sla.subtitle', 'Service level agreements and server configurations')}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-6">
              {/* SLA Requirements */}
              <div>
                <div className="flex items-center justify-between mb-3">
                  <Label className="text-base font-semibold">{t('data-contracts:detailsView.sla.requirements', 'SLA Requirements')}</Label>
                  {canEditInPlace && (
                    <Button size="sm" variant="outline" onClick={() => setIsSLAFormOpen(true)}>
                      <Pencil className="h-4 w-4 mr-1.5" />
                      {t('data-contracts:detailsView.sla.editSla', 'Edit SLA')}
                    </Button>
                  )}
                </div>
                {contract.sla && Object.values(contract.sla).some(v => v != null) ? (
                  <div className="grid grid-cols-2 gap-3 pl-4">
                    {contract.sla.uptimeTarget != null && (
                      <div className="space-y-1">
                        <Label className="text-sm">{t('data-contracts:detailsView.sla.uptimeTarget', 'Uptime Target')}:</Label>
                        <span className="text-sm text-muted-foreground block">{contract.sla.uptimeTarget}%</span>
                      </div>
                    )}
                    {contract.sla.maxDowntimeMinutes != null && (
                      <div className="space-y-1">
                        <Label className="text-sm">{t('data-contracts:detailsView.sla.maxDowntime', 'Max Downtime')}:</Label>
                        <span className="text-sm text-muted-foreground block">{t('data-contracts:detailsView.sla.minutesUnit', '{{value}} min', { value: contract.sla.maxDowntimeMinutes })}</span>
                      </div>
                    )}
                    {contract.sla.queryResponseTimeMs != null && (
                      <div className="space-y-1">
                        <Label className="text-sm">{t('data-contracts:detailsView.sla.queryResponseTime', 'Query Response Time')}:</Label>
                        <span className="text-sm text-muted-foreground block">{t('data-contracts:detailsView.sla.msUnit', '{{value}} ms', { value: contract.sla.queryResponseTimeMs })}</span>
                      </div>
                    )}
                    {contract.sla.dataFreshnessMinutes != null && (
                      <div className="space-y-1">
                        <Label className="text-sm">{t('data-contracts:detailsView.sla.dataFreshness', 'Data Freshness')}:</Label>
                        <span className="text-sm text-muted-foreground block">{t('data-contracts:detailsView.sla.minutesUnit', '{{value}} min', { value: contract.sla.dataFreshnessMinutes })}</span>
                      </div>
                    )}
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground pl-4">{t('data-contracts:detailsView.sla.noRequirements', 'No SLA requirements defined.')}</p>
                )}
              </div>

              {/* Server Configurations */}
              <div>
                <div className="flex items-center justify-between mb-3">
                  <Label className="text-base font-semibold">{t('data-contracts:detailsView.sla.serverConfigs', 'Server Configurations ({{count}})', { count: serversList.length })}</Label>
                  {canEditInPlace && (
                    <Button size="sm" onClick={() => { setEditingServerIndex(null); setIsServerConfigFormOpen(true); }}>
                      <Plus className="h-4 w-4 mr-1.5" />
                      {t('data-contracts:detailsView.sla.addServer', 'Add Server')}
                    </Button>
                  )}
                </div>
                {serversList.length > 0 ? (
                  <div className="space-y-2 pl-4">
                    {serversList.map((server, idx) => (
                      <div key={idx} className="flex items-center justify-between p-3 border rounded-lg">
                        <div>
                          <div className="font-medium">{server.server}</div>
                          <div className="text-sm text-muted-foreground flex gap-2 mt-1">
                            <Badge variant="outline" className="text-xs">{server.type}</Badge>
                            <Badge variant="secondary" className="text-xs">{server.environment}</Badge>
                            {server.host && <span>{server.host}</span>}
                          </div>
                        </div>
                        {canEditInPlace && (
                          <div className="flex gap-2">
                            <Button size="sm" variant="ghost" onClick={() => { setEditingServerIndex(idx); setIsServerConfigFormOpen(true); }}>
                              <Pencil className="h-4 w-4" />
                            </Button>
                            <Button size="sm" variant="ghost" onClick={() => handleDeleteServer(idx)} className="text-destructive hover:text-destructive">
                              <Trash2 className="h-4 w-4" />
                            </Button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground pl-4">{t('data-contracts:detailsView.sla.noServers', 'No server configurations defined.')}</p>
                )}
              </div>
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Context Section (ODCS v3.2.0, RFC-0038) */}
      <SectionGate section="context" resetKey={contract.id} render={sectionRender('context', hasContractContext(contract.context))}>
        {() => (
          <ContractContextSection
            context={contract.context}
            apiVersion={contract.apiVersion}
            canEdit={canEditInPlace && canWriteContracts}
            onSave={handleUpdateContext}
          />
        )}
      </SectionGate>

      {/* Access Control (read-only for now, can add edit later) */}
      <SectionGate section="access-control" resetKey={contract.id} render={sectionRender('access-control')}>
        {() => (
          contract.accessControl && (
            <Card>
              <CardHeader>
                <CardTitle className="text-xl">{t('data-contracts:details.accessControl.title', 'Access Control')}</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="grid md:grid-cols-2 gap-3">
                  {contract.accessControl.classification && (
                    <div className="space-y-1">
                      <Label>{t('data-contracts:detailsView.accessControl.classification', 'Classification')}:</Label>
                      <Badge variant="secondary">{contract.accessControl.classification}</Badge>
                    </div>
                  )}
                  <div className="space-y-1">
                    <Label>{t('data-contracts:detailsView.accessControl.containsPii', 'Contains PII')}:</Label>
                    <span className="text-sm">{contract.accessControl.containsPii ? t('data-contracts:detailsView.common.yes', 'Yes') : t('data-contracts:detailsView.common.no', 'No')}</span>
                  </div>
                </div>
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* Custom Properties */}
      <SectionGate section="custom-properties" resetKey={contract.id} render={sectionRender('custom-properties')}>
        {() => (
          (
            <Card>
              <CardHeader>
                <div className="flex items-center justify-between">
                  <div>
                    <CardTitle className="text-xl">{t('data-contracts:detailsView.customProperties.title', 'Custom Properties ({{count}})', { count: Object.keys(contract.customProperties || {}).length })}</CardTitle>
                    <CardDescription>{t('data-contracts:detailsView.customProperties.subtitle', 'Additional metadata and configuration')}</CardDescription>
                  </div>
                  {canEditInPlace && (
                    <Button size="sm" onClick={() => { setEditingCustomPropertyKey(null); setIsCustomPropertyFormOpen(true); }}>
                      <Plus className="h-4 w-4 mr-1.5" />
                      {t('data-contracts:detailsView.customProperties.addProperty', 'Add Property')}
                    </Button>
                  )}
                </div>
              </CardHeader>
              <CardContent>
                {!contract.customProperties || Object.keys(contract.customProperties).length === 0 ? (
                  <p className="text-sm text-muted-foreground text-center py-8">{t('data-contracts:detailsView.customProperties.empty', 'No custom properties defined. Click "Add Property" to create one.')}</p>
                ) : (
                  <div className="border rounded-lg overflow-hidden">
                    <table className="w-full text-sm">
                      <thead className="bg-muted/50">
                        <tr>
                          <th className="text-left p-3 font-medium w-48">{t('data-contracts:detailsView.customProperties.property', 'Property')}</th>
                          <th className="text-left p-3 font-medium">{t('data-contracts:detailsView.customProperties.value', 'Value')}</th>
                          <th className="text-right p-3 font-medium w-24">{t('common:labels.actions', 'Actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {Object.entries(contract.customProperties).map(([key, value]) => {
                          const valueStr = String(value)
                          const isJson = valueStr.startsWith('[') || valueStr.startsWith('{')
                          return (
                            <tr key={key} className="border-t hover:bg-muted/30">
                              <td className="p-3 align-top">
                                <code className="text-xs bg-muted px-1.5 py-0.5 rounded font-medium">{key}</code>
                              </td>
                              <td className="p-3 align-top">
                                {isJson ? (
                                  <pre className="text-xs bg-muted/50 p-2 rounded overflow-x-auto max-h-32 whitespace-pre-wrap break-all font-mono">
                                    {(() => {
                                      try {
                                        return JSON.stringify(JSON.parse(valueStr), null, 2)
                                      } catch {
                                        return valueStr
                                      }
                                    })()}
                                  </pre>
                                ) : (
                                  <span className="text-muted-foreground break-all">{valueStr}</span>
                                )}
                              </td>
                              {canEditInPlace && (
                                <td className="p-3 align-top text-right">
                                  <div className="flex justify-end gap-1">
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      onClick={() => {
                                        setEditingCustomPropertyKey(key)
                                        setIsCustomPropertyFormOpen(true)
                                      }}
                                      className="h-7 w-7 p-0"
                                    >
                                      <Pencil className="h-3.5 w-3.5" />
                                    </Button>
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      onClick={() => handleDeleteCustomProperty(key)}
                                      className="h-7 w-7 p-0 text-destructive hover:text-destructive"
                                    >
                                      <Trash2 className="h-3.5 w-3.5" />
                                    </Button>
                                  </div>
                                </td>
                              )}
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* Support Channels (read-only for now) */}
      <SectionGate section="support-channels" resetKey={contract.id} render={sectionRender('support-channels')}>
        {() => (
          contract.support && Object.keys(contract.support).length > 0 && (
            <Card>
              <CardHeader>
                <CardTitle className="text-xl">{t('data-contracts:detailsView.support.title', 'Support')}</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="space-y-2">
                  {Object.entries(contract.support).map(([channel, url]) => (
                    <div key={channel} className="flex items-center gap-3">
                      <Badge variant="outline" className="text-xs capitalize">{channel}</Badge>
                      {url ? (
                        <a href={url} target="_blank" rel="noreferrer" className="text-sm text-primary hover:underline break-all">{url}</a>
                      ) : (
                        <span className="text-sm text-muted-foreground">{t('common:states.notAvailable', 'N/A')}</span>
                      )}
                    </div>
                  ))}
                </div>
              </CardContent>
            </Card>
          )
        )}
      </SectionGate>

      {/* Authoritative Definitions - Contract Level (ODCS) */}
      <SectionGate section="authoritative-definitions" resetKey={contract.id} render={sectionRender('authoritative-definitions')}>
        {() => (
          (
            <Card>
              <CardHeader>
              <div className="flex items-center justify-between">
                <div>
                  <CardTitle className="text-xl">{t('data-contracts:detailsView.authDefs.title', 'Authoritative Definitions')}</CardTitle>
                  <CardDescription>{t('data-contracts:detailsView.authDefs.subtitle', 'ODCS authoritative sources for this contract ({{count}})', { count: contractAuthDefs.length })}</CardDescription>
                </div>
                {canEditInPlace && (
                  <Button
                    size="sm"
                    onClick={() => {
                      setEditingContractAuthDefIndex(null)
                      setIsContractAuthDefFormOpen(true)
                    }}
                  >
                    <Plus className="h-4 w-4 mr-1.5" />
                    {t('data-contracts:detailsView.authDefs.addDefinition', 'Add Definition')}
                  </Button>
                )}
              </div>
            </CardHeader>
            <CardContent>
              {contractAuthDefs.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t('data-contracts:detailsView.authDefs.noneYet', 'No authoritative definitions defined yet.')}</p>
              ) : (
                <div className="space-y-3">
                  {contractAuthDefs.map((def, idx) => (
                    <div key={def.id} className="flex items-start justify-between p-3 border rounded-md">
                      <div className="space-y-1 flex-1">
                        <div className="flex items-center gap-2">
                          <Badge variant="secondary" className="text-xs">{def.type}</Badge>
                        </div>
                        <a
                          href={def.url}
                          target="_blank"
                          rel="noreferrer"
                          className="text-sm text-primary hover:underline break-all block"
                        >
                          {def.url}
                        </a>
                      </div>
                      {canEditInPlace && (
                        <div className="flex gap-1 ml-3">
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setEditingContractAuthDefIndex(idx)
                              setIsContractAuthDefFormOpen(true)
                            }}
                          >
                            <Pencil className="h-4 w-4" />
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => handleDeleteContractAuthDef(idx)}
                            className="text-destructive hover:text-destructive"
                          >
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
          )
        )}
      </SectionGate>

      {/* Entity Relationships Panel */}
      <SectionGate section="entity-relationships" resetKey={contract.id} render={sectionRender('entity-relationships')}>
        {(onContentState) => (
          contract.id && (
            <EntityTreePanel
              onContentState={onContentState}
              entityType="DataContract"
              entityId={contract.id}
              title={t('data-contracts:detailsView.panels.relatedEntities', 'Related Entities')}
              canEdit={canEditInPlace}
            />
          )
        )}
      </SectionGate>

      {/* Costs Panel */}
      <SectionGate section="costs" resetKey={contract.id} render={sectionRender('costs')}>
        {(onContentState) => (
          contract.id && (
            <EntityCostsPanel entityId={contract.id} entityType="data_contract" onContentState={onContentState} />
          )
        )}
      </SectionGate>

      {/* Quality Panel */}
      <SectionGate section="quality" resetKey={contract.id} render={sectionRender('quality')}>
        {(onContentState) => (
          contract.id && (
            <EntityQualityPanel key={qualityRunsEnded} entityId={contract.id} entityType="data_contract" onContentState={onContentState} />
          )
        )}
      </SectionGate>

      {/* Ratings Panel */}
      <SectionGate section="ratings" resetKey={contract.id} render={sectionRender('ratings')}>
        {() => (
          contract.id && (
            <RatingPanel
              entityType="data_contract"
              entityId={contract.id}
              title={t('data-contracts:detailsView.panels.ratings', 'Ratings & Reviews')}
              showDistribution
              allowSubmit={canRead}
            />
          )
        )}
      </SectionGate>

      {/* Metadata Panel */}
      <SectionGate section="metadata" resetKey={contract.id} render={sectionRender('metadata')}>
        {(onContentState) => (
          contract.id && (
            <EntityMetadataPanel entityId={contract.id} entityType="data_contract" onContentState={onContentState} />
          )
        )}
      </SectionGate>

      {/* Dialogs */}
      <DataContractBasicFormDialog
        isOpen={isBasicFormOpen}
        onOpenChange={setIsBasicFormOpen}
        initial={{
          name: contract.name,
          version: contract.version,
          status: contract.status,
          lifecycle_stage_group_id: contract.lifecycle_stage_group_id,
          owner_team_id: contract.owner_team_id,
          project_id: (contract as any).project_id,
          domain: contract.domainId,
          // The full assignment, so a metadata edit keeps the additional domains
          domainIds: contract.domainIds,
          primaryDomainId: contract.primaryDomainId ?? contract.domainId ?? null,
          tenant: contract.tenant,
          descriptionUsage: contract.description?.usage,
          descriptionPurpose: contract.description?.purpose,
          descriptionLimitations: contract.description?.limitations,
          tags: contract.tags || [],
        }}
        onSubmit={handleUpdateMetadata}
      />

      <SchemaFormDialog
        isOpen={isSchemaFormOpen}
        onOpenChange={setIsSchemaFormOpen}
        initial={schemaFormInitial}
        onSubmit={editingSchemaIndex !== null ? handleUpdateSchema : handleAddSchema}
        apiVersion={contract?.apiVersion}
      />

      <QualityRuleFormDialog
        isOpen={isQualityRuleFormOpen}
        onOpenChange={setIsQualityRuleFormOpen}
        initial={editingQualityRuleIndex !== null ? contract.qualityRules?.[editingQualityRuleIndex] : undefined}
        onSubmit={editingQualityRuleIndex !== null ? handleUpdateQualityRule : handleAddQualityRule}
      />

      <TeamMemberFormDialog
        isOpen={isTeamMemberFormOpen}
        onOpenChange={setIsTeamMemberFormOpen}
        initial={editingTeamMemberIndex !== null ? contract.team?.[editingTeamMemberIndex] : undefined}
        onSubmit={editingTeamMemberIndex !== null ? handleUpdateTeamMember : handleAddTeamMember}
      />

      <ServerConfigFormDialog
        isOpen={isServerConfigFormOpen}
        onOpenChange={setIsServerConfigFormOpen}
        initial={editingServerIndex !== null ? serversList[editingServerIndex] : undefined}
        onSubmit={editingServerIndex !== null ? handleUpdateServer : handleAddServer}
      />

      <SLAFormDialog
        isOpen={isSLAFormOpen}
        onOpenChange={setIsSLAFormOpen}
        initial={contract.sla}
        onSubmit={handleUpdateSLA}
      />

      <ConceptSelectDialog
        isOpen={iriDialogOpen}
        onOpenChange={setIriDialogOpen}
        onSelect={addIri}
        mappingSource={
          contractId
            ? {
                entity_type: 'data_contract',
                entity_id: contractId,
                ...(contract?.name ? { name: contract.name } : {}),
              }
            : undefined
        }
      />

      {contract && (
        <CreateVersionDialog
          isOpen={isVersionDialogOpen}
          onOpenChange={setIsVersionDialogOpen}
          currentVersion={contract.version}
          productTitle={contract.name}
          onSubmit={submitNewVersion}
          requireSemver
        />
      )}

      {contract && (
        <RequestContractActionDialog
          isOpen={isRequestDialogOpen}
          onOpenChange={setIsRequestDialogOpen}
          contractId={contractId!}
          contractName={contract.name}
          contractStatus={contract.status}
          onSuccess={() => fetchDetails()}
          canDirectStatusChange={(() => {
            const permLevel = getPermissionLevel('data-contracts')
            return permLevel === FeatureAccessLevel.READ_WRITE ||
                   permLevel === FeatureAccessLevel.ADMIN ||
                   permLevel === FeatureAccessLevel.FULL
          })()}
        />
      )}

      <InferFromCatalogDialog
        isOpen={isInferFromCatalogOpen}
        onOpenChange={setIsInferFromCatalogOpen}
        onInfer={handleInferFromCatalog}
        apiVersion={contract?.apiVersion}
      />

      <InferFromAssetDialog
        isOpen={isInferFromAssetOpen}
        onOpenChange={setIsInferFromAssetOpen}
        onInfer={handleInferFromAsset}
        apiVersion={contract?.apiVersion}
      />

      {contract && (
        <CreateFromContractDialog
          isOpen={isCreateProductDialogOpen}
          onOpenChange={setIsCreateProductDialogOpen}
          contractId={contractId!}
          contractName={contract.name}
          onSuccess={(productId) => {
            fetchLinkedProducts()
            navigate(`${productBasePath}/${productId}`)
          }}
        />
      )}

      {/* DQX Profiling Dialogs */}
      <DqxSchemaSelectDialog
        isOpen={isDqxSchemaSelectOpen}
        onOpenChange={setIsDqxSchemaSelectOpen}
        contract={contract}
        onConfirm={handleStartProfiling}
      />

      {selectedProfileRunId && (
        <DqxSuggestionsDialog
          isOpen={isDqxSuggestionsOpen}
          onOpenChange={setIsDqxSuggestionsOpen}
          contractId={contractId!}
          contract={contract}
          profileRunId={selectedProfileRunId}
          onSuccess={handleSuggestionsSuccess}
        />
      )}

      <AuthoritativeDefinitionFormDialog
        isOpen={isContractAuthDefFormOpen}
        onOpenChange={setIsContractAuthDefFormOpen}
        initial={editingContractAuthDefIndex !== null ? contractAuthDefs[editingContractAuthDefIndex] : undefined}
        onSubmit={editingContractAuthDefIndex !== null ? handleUpdateContractAuthDef : handleAddContractAuthDef}
        level="contract"
      />

      <AuthoritativeDefinitionFormDialog
        isOpen={isSchemaAuthDefFormOpen}
        onOpenChange={setIsSchemaAuthDefFormOpen}
        initial={editingSchemaAuthDef !== null && activeSchemaIdForAuthDef ? schemaAuthDefs[editingSchemaAuthDef.schemaId]?.[editingSchemaAuthDef.index] : undefined}
        onSubmit={editingSchemaAuthDef !== null ? handleUpdateSchemaAuthDef : handleAddSchemaAuthDef}
        level="schema"
      />

      <AuthoritativeDefinitionFormDialog
        isOpen={isPropertyAuthDefFormOpen}
        onOpenChange={setIsPropertyAuthDefFormOpen}
        initial={editingPropertyAuthDef !== null && _activePropertyForAuthDef ? propertyAuthDefs[editingPropertyAuthDef.propertyId]?.[editingPropertyAuthDef.index] : undefined}
        onSubmit={editingPropertyAuthDef !== null ? handleUpdatePropertyAuthDef : handleAddPropertyAuthDef}
        level="property"
      />


      {/* Link Product to Contract Dialog */}
      <LinkProductToContractDialog
        isOpen={isLinkProductDialogOpen}
        onOpenChange={setIsLinkProductDialogOpen}
        contractId={contractId!}
        contractName={contract?.name || t('data-contracts:detailsView.common.thisContract', 'this contract')}
        onSuccess={() => {
          fetchLinkedProducts();
          setIsLinkProductDialogOpen(false);
          toast({
            title: t('data-contracts:detailsView.toast.contractLinkedTitle', 'Contract Linked'),
            description: t('data-contracts:detailsView.toast.contractLinkedDesc', 'Contract successfully linked to product deliverable.')
          });
        }}
      />

      <VersioningRecommendationDialog
        isOpen={isVersioningDialogOpen}
        onOpenChange={setIsVersioningDialogOpen}
        analysis={versioningAnalysis}
        userCanOverride={versioningUserCanOverride}
        onUpdateInPlace={handleVersioningUpdateInPlace}
        onCreateNewVersion={handleVersioningCreateNewVersion}
      />

      <CustomPropertyFormDialog
        isOpen={isCustomPropertyFormOpen}
        onOpenChange={setIsCustomPropertyFormOpen}
        initial={editingCustomPropertyKey && contract?.customProperties ? {
          property: editingCustomPropertyKey,
          value: String(contract.customProperties[editingCustomPropertyKey] || '')
        } : undefined}
        existingKeys={Object.keys(contract?.customProperties || {})}
        onSubmit={editingCustomPropertyKey ? handleUpdateCustomProperty : handleAddCustomProperty}
      />

      {/* Commit Draft Dialog */}
      <CommitDraftDialog
        isOpen={isCommitDraftDialogOpen}
        onOpenChange={setIsCommitDraftDialogOpen}
        contractId={contractId!}
        contractName={contract?.name || t('data-contracts:detailsView.common.thisContract', 'this contract')}
        onSuccess={handleCommitSuccess}
      />

      {/* Upgrade ODCS Version Dialog */}
      <UpgradeVersionDialog
        isOpen={isUpgradeDialogOpen}
        onOpenChange={setIsUpgradeDialogOpen}
        contractId={contractId!}
        contractName={contract?.name || 'this contract'}
        currentApiVersion={contract?.apiVersion || ''}
        onSuccess={(newId) => navigate(`${listPath}/${newId}`)}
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
    </div>
  )
}
