import React, { useEffect, useState, useCallback } from 'react';
import { useParams, useNavigate, Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { Button } from '@/components/ui/button';
// Label - unused
// import { Label } from '@/components/ui/label';
import EntityMetadataPanel from '@/components/metadata/entity-metadata-panel';
import { OwnershipPanel } from '@/components/common/ownership-panel';
import { EntityTreePanel } from '@/components/common/entity-tree-panel';
// Preview handled in EntityMetadataPanel
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import TagChip from '@/components/ui/tag-chip';
import { Separator } from '@/components/ui/separator';
import { ArrowLeft, Edit3, Users, Tag, Hash, CalendarDays, UserCircle, ListTree, ChevronsUpDown, Plus, Star } from 'lucide-react';
import ConceptSelectDialog from '@/components/semantic/concept-select-dialog';
import LinkedConceptChips from '@/components/semantic/linked-concept-chips';
import type { EntitySemanticLink } from '@/types/semantic-link';
import { DataDomain } from '@/types/data-domain';
import useBreadcrumbStore from '@/stores/breadcrumb-store';
import { RelativeDate } from '@/components/common/relative-date';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { AlertCircle } from 'lucide-react';
// import { Loader2 } from 'lucide-react'; // Unused
import {
  DetailViewSkeleton,
  TableSkeleton,
  SkeletonLine,
} from '@/components/common/list-view-skeleton';
import { DataDomainMiniGraph } from '@/components/data-domains/data-domain-mini-graph';
import { DataDomainFormDialog } from '@/components/data-domains/data-domain-form-dialog';
import { CommentSidebar } from '@/components/comments';
import { DataTable } from '@/components/ui/data-table';
import { ColumnDef } from '@tanstack/react-table';
import { useDomains } from '@/hooks/use-domains';
import { TeamFormDialog } from '@/components/teams/team-form-dialog';
import { Team, TeamSummary } from '@/types/team';
import { InfoCardLayout } from '@/components/common/info-card-layout';
import { EntityMetadataInfoButton } from '@/components/metadata/entity-metadata-info-button';
import { EntityOwnersColumn } from '@/components/people/entity-owners-column';
import { TEAMS_OWNERS_ANCHOR_ID } from '@/components/people/teams-owners-panel';
import { useSendMessage } from '@/hooks/use-send-message';

// Helper to check API response (can be moved to a shared util if used in many places)
const checkApiResponse = <T,>(response: { data?: T | { detail?: string }, error?: string | null | undefined }, name: string): T => {
    if (response.error) throw new Error(`${name} fetch failed: ${response.error}`);
    if (response.data && typeof response.data === 'object' && response.data !== null && 'detail' in response.data && typeof (response.data as { detail: string }).detail === 'string') {
        throw new Error(`${name} fetch failed: ${(response.data as { detail: string }).detail}`);
    }
    if (response.data === null || response.data === undefined) throw new Error(`${name} fetch returned null or undefined data.`);
    return response.data as T;
};

interface InfoItemProps {
  label: string;
  icon?: React.ReactNode;
  value?: string | React.ReactNode;
  children?: React.ReactNode;
  className?: string;
}

const InfoItem: React.FC<InfoItemProps> = ({ label, value, icon, children, className }) => (
  <div className={`mb-3 ${className}`}>
    <p className="text-sm font-medium text-muted-foreground flex items-center">
      {icon &&
        React.cloneElement(icon as React.ReactElement<{ className?: string }>, {
          className: 'mr-2 h-4 w-4',
        })}
      {label}
    </p>
    {value && <p className="text-md text-foreground mt-0.5">{value}</p>}
    {children && <div className="mt-0.5">{children}</div>}
  </div>
);

// Column definitions for child domains table
const createChildDomainsColumns = (_navigate: (path: string) => void, t: TFunction): ColumnDef<any>[] => [
  {
    accessorKey: "name",
    header: t('data-domains:details.childDomains.columns.name'),
    cell: ({ row }) => (
      <Link
        to={`/settings/data-domains/${row.original.id}`}
        className="font-medium text-primary hover:underline"
      >
        {row.getValue("name")}
      </Link>
    ),
  },
  {
    accessorKey: "id",
    header: t('data-domains:details.childDomains.columns.id'),
    cell: ({ row }) => (
      <code className="text-xs bg-muted px-2 py-1 rounded">
        {row.getValue("id")}
      </code>
    ),
  },
];

// Column definitions for teams table
const createTeamsColumns = (_navigate: (path: string) => void, onEdit: (teamId: string) => void, t: TFunction): ColumnDef<TeamSummary>[] => [
  {
    accessorKey: "name",
    header: t('data-domains:details.teams.columns.name'),
    cell: ({ row }) => (
      <Link
        to={`/teams/${row.original.id}`}
        className="font-medium text-primary hover:underline"
      >
        {row.getValue("name")}
      </Link>
    ),
  },
  {
    accessorKey: "title",
    header: t('data-domains:details.teams.columns.title'),
    cell: ({ row }) => {
      const title = row.getValue("title") as string;
      return title || <span className="text-muted-foreground italic">{t('data-domains:details.teams.columns.noTitle')}</span>;
    },
  },
  {
    accessorKey: "member_count",
    header: t('data-domains:details.teams.columns.members'),
    cell: ({ row }) => (
      <Badge variant="secondary" className="text-xs">
        {t('data-domains:details.teams.columns.memberCount', { count: row.getValue("member_count") as number })}
      </Badge>
    ),
  },
  {
    id: "actions",
    header: t('data-domains:details.teams.columns.actions'),
    cell: ({ row }) => (
      <Button
        variant="ghost"
        size="sm"
        onClick={() => onEdit(row.original.id)}
        className="text-xs px-2 py-1"
      >
        <Edit3 className="w-3 h-3 mr-1" />
        {t('data-domains:details.teams.columns.edit')}
      </Button>
    ),
  },
];

// Define the linked asset type
type LinkedAsset = {
  id: string;
  name: string;
  type?: string;
  path?: string;
  domainId?: string;
  version?: string;
  status?: string;
};

// Component for displaying linked assets
interface LinkedAssetsViewProps {
  assets: LinkedAsset[];
}

const LinkedAssetsView: React.FC<LinkedAssetsViewProps> = ({ assets }) => {
  const { t } = useTranslation(['data-domains', 'common']);
  const { getDomainName } = useDomains();
  // Define columns for the linked assets table
  const columns: ColumnDef<LinkedAsset>[] = [
    {
      accessorKey: "name",
      header: t('details.linkedAssets.columns.name'),
      cell: ({ row }) => (
        <div className="font-medium">{row.getValue("name")}</div>
      ),
    },
    {
      accessorKey: "type",
      header: t('details.linkedAssets.columns.type'),
      cell: ({ row }) => {
        const type = row.getValue("type") as string;
        return (
          <Badge variant="outline" className="text-xs">
            {type?.replace('_', ' ').replace(/\b\w/g, l => l.toUpperCase()) || t('details.linkedAssets.columns.unknownType')}
          </Badge>
        );
      },
    },
    {
      accessorKey: "path",
      header: t('details.linkedAssets.columns.path'),
      cell: ({ row }) => {
        const path = row.getValue("path") as string;
        return path ? (
          <code className="text-sm text-muted-foreground bg-muted px-2 py-1 rounded">
            {path}
          </code>
        ) : null;
      },
    },
    {
      accessorKey: "domainId",
      header: t('details.linkedAssets.columns.domain'),
      cell: ({ row }) => {
        const asset = row.original;
        const domainName = asset.domainId ? getDomainName(asset.domainId) : null;
        return domainName || t('common:states.notAssigned');
      },
    },
  ];

  if (assets.length === 0) {
    return (
      <div className="text-center py-8 text-muted-foreground">
        {t('details.linkedAssets.empty')}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex justify-between items-center">
        <h3 className="text-lg font-semibold">{t('details.linkedAssets.title')}</h3>
        <Badge variant="secondary" className="text-xs">
          {t('details.linkedAssets.countBadge', { count: assets.length })}
        </Badge>
      </div>
      <DataTable
        columns={columns}
        data={assets}
        searchColumn="name"
      />
    </div>
  );
};

export default function DataDomainDetailsView() {
  const { t } = useTranslation(['data-domains', 'common']);
  const { domainId } = useParams<{ domainId: string }>();
  const navigate = useNavigate();
  const listPath = '/settings/data-domains';
  const { get, post, delete: del } = useApi();
  const { toast } = useToast();
  
  const setStaticSegments = useBreadcrumbStore((state) => state.setStaticSegments);
  const setDynamicTitle = useBreadcrumbStore((state) => state.setDynamicTitle);

  const [domain, setDomain] = useState<DataDomain | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [isCommentSidebarOpen, setIsCommentSidebarOpen] = useState(false);
  const openCommentSidebar = useCallback(() => setIsCommentSidebarOpen(true), []);
  const { commentDraft, sendMessage } = useSendMessage(openCommentSidebar);
  const [iriDialogOpen, setIriDialogOpen] = useState(false);
  const [semanticLinks, setSemanticLinks] = useState<EntitySemanticLink[]>([]);
  const [_parentSemanticLinks, setParentSemanticLinks] = useState<EntitySemanticLink[]>([]);
  const [hierarchyConceptIris, setHierarchyConceptIris] = useState<string[]>([]);
  const [linkedAssets, setLinkedAssets] = useState<any[]>([]);
  const [domainTeams, setDomainTeams] = useState<TeamSummary[]>([]);
  // Entities (products/contracts/assets) assigned to this domain — primary OR additional (#520 story 9/29).
  const [domainProducts, setDomainProducts] = useState<any[]>([]);
  const [domainContracts, setDomainContracts] = useState<any[]>([]);
  const [domainAssets, setDomainAssets] = useState<any[]>([]);
  const [teamDialogOpen, setTeamDialogOpen] = useState(false);
  const [selectedTeam, setSelectedTeam] = useState<Team | null>(null);
  const [isEditDialogOpen, setIsEditDialogOpen] = useState(false);

  // Metadata: Rich Texts, Links, Documents
  interface RichTextItem { id: string; entity_id: string; entity_type: string; title: string; short_description?: string | null; content_markdown: string; created_at?: string; }
  interface LinkItem { id: string; entity_id: string; entity_type: string; title: string; short_description?: string | null; url: string; created_at?: string; }
  interface DocumentItem { id: string; entity_id: string; entity_type: string; title: string; short_description?: string | null; original_filename: string; content_type?: string | null; size_bytes?: number | null; storage_path: string; created_at?: string; }

  const [_richTexts, setRichTexts] = useState<RichTextItem[]>([]);
  const [_links, setLinks] = useState<LinkItem[]>([]);
  const [_documents, setDocuments] = useState<DocumentItem[]>([]);

  const [_addingNote, _setAddingNote] = useState(false);
  const [_noteTitle, _setNoteTitle] = useState('');
  const [_noteDesc, _setNoteDesc] = useState('');
  const [_noteContent, _setNoteContent] = useState('');

  const [_addingLink, _setAddingLink] = useState(false);
  const [_linkTitle, _setLinkTitle] = useState('');
  const [_linkDesc, _setLinkDesc] = useState('');
  const [_linkUrl, _setLinkUrl] = useState('');

  const [_uploadingDoc, _setUploadingDoc] = useState(false);
  const [_addingDoc, _setAddingDoc] = useState(false);
  const [_docTitle, _setDocTitle] = useState('');
  const [_docDesc, _setDocDesc] = useState('');
  const [_docFile, _setDocFile] = useState<File | null>(null);

  const fetchDomainHierarchyConceptIris = useCallback(async (domainId: string): Promise<string[]> => {
    const conceptIris: string[] = [];
    let currentDomainId = domainId;
    const visited = new Set<string>(); // Prevent infinite loops
    
    while (currentDomainId && !visited.has(currentDomainId)) {
      visited.add(currentDomainId);
      
      try {
        // Fetch domain details and semantic links for current domain
        const [domainRes, linksRes] = await Promise.all([
          get<DataDomain>(`/api/data-domains/${currentDomainId}`),
          get<EntitySemanticLink[]>(`/api/semantic-links/entity/data_domain/${currentDomainId}`)
        ]);
        
        const domainData = checkApiResponse(domainRes, 'Domain Details');
        
        // If this domain has semantic links, add the first IRI to our list
        if (linksRes.data && !linksRes.error && Array.isArray(linksRes.data) && linksRes.data.length > 0) {
          const firstConceptIri = linksRes.data[0].iri;
          if (firstConceptIri && !conceptIris.includes(firstConceptIri)) {
            conceptIris.push(firstConceptIri);
          }
        }
        
        // Move to parent domain
        currentDomainId = domainData.parent_id || '';
      } catch (error) {
        // If we can't fetch a domain in the hierarchy, break the chain
        break;
      }
    }
    
    return conceptIris;
  }, [get]);

  const fetchDomainDetails = useCallback(async (id: string) => {
    setIsLoading(true);
    setError(null);
    setDynamicTitle(t('common:states.loading'));
    try {
      const [domainRes, linksRes] = await Promise.all([
        get<DataDomain>(`/api/data-domains/${id}`),
        get<EntitySemanticLink[]>(`/api/semantic-links/entity/data_domain/${id}`)
      ]);
      
      const data = checkApiResponse(domainRes, 'Data Domain Details');
      setDomain(data);
      setDynamicTitle(data.name);
      
      if (linksRes.data && !linksRes.error) {
        const links = Array.isArray(linksRes.data) ? linksRes.data : [];
        setSemanticLinks(links);

        // Transform semantic links to linked assets for the LinkedAssetsView
        const semanticAssets = links.map(link => ({
          id: link.entity_id,
          name: link.label || link.entity_id,
          type: link.entity_type,
          path: link.entity_id,
        }));

        // Fetch data contracts that reference this domain
        try {
          const contractsRes = await get(`/api/data-contracts?domain_id=${domainId}`);
          if (contractsRes.data && !contractsRes.error) {
            const contracts = Array.isArray(contractsRes.data) ? contractsRes.data : [];
            const contractAssets = contracts.map(contract => ({
              id: contract.id,
              name: contract.name,
              type: 'data_contract',
              path: contract.id,
              domainId: contract.domainId, // For domain name resolution
              version: contract.version,
              status: contract.status,
            }));

            // Combine semantic assets and contract assets
            setLinkedAssets([...semanticAssets, ...contractAssets]);
          } else {
            setLinkedAssets(semanticAssets);
          }
        } catch (error) {
          console.error('Error fetching contracts for domain:', error);
          setLinkedAssets(semanticAssets);
        }
      } else {
        setSemanticLinks([]);
        setLinkedAssets([]);
      }

      // Fetch hierarchy concept IRIs (starts from parent, then walks up)
      if (data.parent_id) {
        try {
          const conceptIris = await fetchDomainHierarchyConceptIris(data.parent_id);
          setHierarchyConceptIris(conceptIris);
          
          // Also set parent semantic links for backward compatibility
          if (conceptIris.length > 0) {
            const parentLinksRes = await get<EntitySemanticLink[]>(`/api/semantic-links/entity/data_domain/${data.parent_id}`);
            if (parentLinksRes.data && !parentLinksRes.error) {
              setParentSemanticLinks(Array.isArray(parentLinksRes.data) ? parentLinksRes.data : []);
            } else {
              setParentSemanticLinks([]);
            }
          } else {
            setParentSemanticLinks([]);
          }
        } catch {
          setHierarchyConceptIris([]);
          setParentSemanticLinks([]);
        }
      } else {
        setHierarchyConceptIris([]);
        setParentSemanticLinks([]);
      }
    } catch (err: any) {
      setError(err.message || t('toasts.failedFetchDomain'));
      toast({
        title: t('toasts.errorFetchingDomain'),
        description: err.message || t('toasts.couldNotLoadDomain'),
        variant: 'destructive',
      });
      setDomain(null);
      setDynamicTitle(t('common:states.error'));
    }
    setIsLoading(false);
  }, [get, toast, setDynamicTitle, fetchDomainHierarchyConceptIris]);

  const entityType = 'data_domain';

  // Load all domains for parent selection in edit dialog
  const { domains, refetch: refetchDomains } = useDomains();

  // Available for future use
  // const truncate = (text?: string | null, maxLen: number = 80) => {
  //   if (!text) return '';
  //   return text.length > maxLen ? text.slice(0, maxLen - 1) + '…' : text;
  // };

  const addIri = async (iri: string) => {
    if (!domainId) return
    try {
      const res = await post<EntitySemanticLink>(`/api/semantic-links/`, {
        entity_id: domainId,
        entity_type: 'data_domain',
        iri,
      });
      if (res.error) throw new Error(res.error);
      await fetchDomainDetails(domainId);
      setIriDialogOpen(false);
      toast({ title: t('common:toast.linked'), description: t('toasts.conceptLinked') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e.message || t('toasts.linkConceptError'), variant: 'destructive' });
    }
  };

  const removeLink = async (linkId: string) => {
    try {
      const res = await del(`/api/semantic-links/${linkId}`);
      if (res.error) throw new Error(res.error);
      await fetchDomainDetails(domainId!);
      toast({ title: t('common:toast.unlinked'), description: t('toasts.conceptUnlinked') });
    } catch (e: any) {
      toast({ title: t('common:toast.error'), description: e.message || t('toasts.unlinkConceptError'), variant: 'destructive' });
    }
  };

  // Preview dialogs
  // const [previewNote, setPreviewNote] = useState<RichTextItem | null>(null);
  // const [previewLink, setPreviewLink] = useState<LinkItem | null>(null);
  // const [previewDoc, setPreviewDoc] = useState<DocumentItem | null>(null);
  // const [docPreviewUrl, setDocPreviewUrl] = useState<string | undefined>(undefined);

  const fetchMetadata = useCallback(async (id: string) => {
    try {
      // Metadata endpoints take the entity id as a query param (?entity_id=),
      // not a path segment.
      const eid = encodeURIComponent(id);
      const [rtResp, liResp, docResp] = await Promise.all([
        get<RichTextItem[]>(`/api/entities/${entityType}/rich-texts?entity_id=${eid}`),
        get<LinkItem[]>(`/api/entities/${entityType}/links?entity_id=${eid}`),
        get<DocumentItem[]>(`/api/entities/${entityType}/documents?entity_id=${eid}`),
      ]);
      setRichTexts(checkApiResponse(rtResp, 'Rich Texts'));
      setLinks(checkApiResponse(liResp, 'Links'));
      setDocuments(checkApiResponse(docResp, 'Documents'));
    } catch (err: any) {
      toast({ title: t('toasts.metadataLoadFailed'), description: err.message || t('toasts.couldNotLoadMetadata'), variant: 'destructive' });
    }
  }, [get, toast]);

  const fetchDomainTeams = useCallback(async (domainId: string) => {
    try {
      const response = await get<TeamSummary[]>(`/api/teams?domain_id=${domainId}`);
      if (response.data && !response.error) {
        const teams = Array.isArray(response.data) ? response.data : [];
        setDomainTeams(teams);
      } else {
        setDomainTeams([]);
      }
    } catch (error) {
      console.error('Error fetching domain teams:', error);
      setDomainTeams([]);
    }
  }, [get]);

  const fetchDomainEntities = useCallback(async (domainId: string) => {
    // Any-of domain filter (primary OR additional) via the list endpoints (#520).
    const load = async (url: string, set: (v: any[]) => void) => {
      try {
        const resp = await get<any>(url);
        const data = resp.data;
        const items = Array.isArray(data) ? data : (data?.items ?? []);
        set(!resp.error && Array.isArray(items) ? items : []);
      } catch {
        set([]);
      }
    };
    await Promise.all([
      load(`/api/data-products?domain_id=${domainId}`, setDomainProducts),
      load(`/api/data-contracts?domain_id=${domainId}`, setDomainContracts),
      load(`/api/assets?domain_id=${domainId}&limit=1000`, setDomainAssets),
    ]);
  }, [get]);

  const handleTeamDialogSuccess = (_team: Team) => {
    // Refresh domain teams after successful team operation
    if (domainId) {
      fetchDomainTeams(domainId);
    }
    setSelectedTeam(null);
  };

  const handleEditTeam = async (teamId: string) => {
    try {
      const response = await get<Team>(`/api/teams/${teamId}`);
      if (response.data && !response.error) {
        setSelectedTeam(response.data);
        setTeamDialogOpen(true);
      }
    } catch (error) {
      toast({
        variant: 'destructive',
        title: t('common:toast.error'),
        description: t('toasts.editTeamLoadError'),
      });
    }
  };

  const handleCreateTeam = () => {
    setSelectedTeam(null);
    setTeamDialogOpen(true);
  };

  const handleEditSuccess = async (updated: DataDomain) => {
    // Refresh current domain data and the cached domains list
    setDomain(updated);
    if (domainId) {
      await fetchDomainDetails(domainId);
    }
    await refetchDomains();
  };

  useEffect(() => {
    setStaticSegments([{ label: t('title'), path: listPath }]);
    if (domainId) {
      fetchDomainDetails(domainId);
      fetchMetadata(domainId);
      fetchDomainTeams(domainId);
      fetchDomainEntities(domainId);
    } else {
      setError(t('details.noDomainIdProvided'));
      setDynamicTitle(t('details.invalidDomain'));
      setIsLoading(false);
    }
    return () => {
        setStaticSegments([]);
        setDynamicTitle(null);
    };
  }, [domainId, fetchDomainDetails, fetchMetadata, fetchDomainTeams, setStaticSegments, setDynamicTitle]);

  useEffect(() => {
    if (domain) {
      setDynamicTitle(domain.name);
    }
  }, [domain, setDynamicTitle]);

  if (isLoading) {
    // Mirrors rendered shape: header (back + comment + edit), one big metadata
    // card, hierarchy mini-graph, child domains table, teams table.
    return (
      <div className="py-6 space-y-6">
        <DetailViewSkeleton cards={2} actionButtons={2} />
        <div className="border rounded-lg">
          <div className="p-6 border-b">
            <SkeletonLine height="h-5" width="w-40" />
          </div>
          <TableSkeleton columns={4} rows={3} bordered={false} />
        </div>
        <div className="border rounded-lg">
          <div className="p-6 border-b">
            <SkeletonLine height="h-5" width="w-32" />
          </div>
          <TableSkeleton columns={3} rows={3} bordered={false} />
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="container mx-auto py-10">
        <Alert variant="destructive" className="mb-4">
            <AlertCircle className="h-4 w-4" />
            <AlertTitle>{t('common:states.error')}</AlertTitle>
            <AlertDescription>{error}</AlertDescription>
        </Alert>
        <Button variant="outline" onClick={() => navigate(listPath)}>
          <ArrowLeft className="mr-2 h-4 w-4" /> {t('details.backToDataDomains')}
        </Button>
      </div>
    );
  }

  if (!domain) {
    return (
        <div className="container mx-auto py-10 text-center">
            <Alert className="mb-4">
                <AlertDescription>{t('details.notFound')}</AlertDescription>
            </Alert>
            <Button variant="outline" onClick={() => navigate(listPath)}>
                <ArrowLeft className="mr-2 h-4 w-4" /> {t('details.backToDataDomains')}
            </Button>
        </div>
    );
  }

  return (
    <div className="py-6 space-y-6">
      <div className="flex items-center justify-between">
        <Button variant="outline" onClick={() => navigate(listPath)} size="sm">
          <ArrowLeft className="mr-2 h-4 w-4" />
          {t('details.backToList')}
        </Button>
        <div className="flex items-center gap-2">
          <CommentSidebar
            entityType="data_domain"
            entityId={domainId!}
            isOpen={isCommentSidebarOpen}
            onToggle={() => setIsCommentSidebarOpen(!isCommentSidebarOpen)}
            className="h-8"
            initialDraft={commentDraft}
          />
          <Button variant="outline" size="sm" onClick={() => setIsEditDialogOpen(true)}>
              <Edit3 className="mr-2 h-4 w-4" /> {t('details.edit')}
          </Button>
        </div>
      </div>

      <Card>
        <CardHeader>
            <div className="flex items-start justify-between gap-4">
            <CardTitle className="text-2xl font-bold flex items-center">
                <ListTree className="mr-3 h-7 w-7 text-primary" />{domain.name}
            </CardTitle>
            <EntityMetadataInfoButton entityType="data_domain" entityId={domainId!} title={domain.name} />
            </div>
            {domain.description && <CardDescription className="pt-1">{domain.description}</CardDescription>}
        </CardHeader>
        <CardContent className="pt-4">
          <InfoCardLayout
            aside={
              <EntityOwnersColumn
                objectType="data_domain"
                objectId={domainId!}
                panelAnchorId={TEAMS_OWNERS_ANCHOR_ID}
                onSendMessage={sendMessage}
              />
            }
          >
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-x-6 gap-y-2">
            <InfoItem label={t('details.info.id')} value={domain.id} icon={<Hash />} className="lg:col-span-1 md:col-span-2" />

            {domain.parent_info && (
              <InfoItem label={t('details.info.parentDomain')} icon={<ListTree />}>
                <Link to={`/settings/data-domains/${domain.parent_info.id}`} className="text-primary hover:underline">
                  {domain.parent_info.name}
                </Link>
              </InfoItem>
            )}
             <InfoItem label={t('details.info.childrenCount')} value={domain.children_count?.toString() ?? '0'} icon={<ListTree />} />

            <InfoItem label={t('details.info.tags')} icon={<Tag />}>
              {domain.tags && domain.tags.length > 0 ? (
                <div className="flex flex-wrap gap-1 mt-1">
                  {domain.tags.map((tag, i) => <TagChip key={i} tag={tag} size="sm" />)}
                </div>
              ) : t('common:states.none')}
            </InfoItem>
           
            <InfoItem label={t('details.info.createdBy')} value={domain.created_by || t('common:states.notAvailable')} icon={<UserCircle />} />
            <InfoItem label={t('details.info.createdAt')} icon={<CalendarDays />}>
                {domain.created_at ? <RelativeDate date={domain.created_at} /> : t('common:states.notAvailable')}
            </InfoItem>
            <InfoItem label={t('details.info.lastUpdatedAt')} icon={<CalendarDays />}>
                {domain.updated_at ? <RelativeDate date={domain.updated_at} /> : t('common:states.notAvailable')}
            </InfoItem>

            <InfoItem label={t('details.info.linkedBusinessConcepts')} className="col-span-full">
              <LinkedConceptChips
                links={semanticLinks}
                onRemove={(id) => removeLink(id)}
                trailing={<Button size="sm" variant="outline" onClick={() => setIriDialogOpen(true)}>{t('details.addConcept')}</Button>}
              />
            </InfoItem>
          </div>
          </InfoCardLayout>
        </CardContent>
      </Card>

      <Separator />

      {/* Domain Hierarchy Context */}
      {(domain.parent_info || (domain.children_info && domain.children_info.length > 0)) && (
        <Card className="mb-6">
          <CardHeader className='pb-2'>
            <CardTitle className="text-lg font-semibold flex items-center">
              <ChevronsUpDown className="h-5 w-5 mr-2 text-primary" />
              {t('details.hierarchyContext')}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <DataDomainMiniGraph currentDomain={domain} />
          </CardContent>
        </Card>
      )}

      {/* Child Data Domains */}
      {domain.children_count !== undefined && domain.children_count > 0 && (
        <Card className="mb-6">
          <CardHeader>
            <CardTitle className="text-xl flex items-center">
              <ListTree className="mr-2 h-5 w-5 text-primary"/>
              {t('details.childDomains.title', { count: domain.children_count })}
            </CardTitle>
            <CardDescription>{t('details.childDomains.description')}</CardDescription>
          </CardHeader>
          <CardContent>
            {domain.children_info && domain.children_info.length > 0 ? (
              <DataTable
                columns={createChildDomainsColumns(navigate, t)}
                data={domain.children_info}
                searchColumn="name"
              />
            ) : (
              <div className="text-center py-8 text-muted-foreground">
                {t('details.childDomains.empty')}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Domain Teams Section */}
      <Card className="mb-6">
        <CardHeader>
          <CardTitle className="text-xl flex items-center justify-between">
            <div className="flex items-center">
              <Users className="mr-2 h-5 w-5 text-primary"/>
              {t('details.teams.title')}
              <Badge variant="secondary" className="ml-3 text-xs">
                {t('details.teams.countBadge', { count: domainTeams.length })}
              </Badge>
            </div>
            <Button
              variant="outline"
              size="sm"
              onClick={handleCreateTeam}
              className="flex items-center gap-2"
            >
              <Plus className="w-4 h-4" />
              {t('details.teams.create')}
            </Button>
          </CardTitle>
          <CardDescription>
            {t('details.teams.description')}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {domainTeams.length > 0 ? (
            <DataTable
              columns={createTeamsColumns(navigate, handleEditTeam, t)}
              data={domainTeams}
              searchColumn="name"
            />
          ) : (
            <div className="text-center py-8 text-muted-foreground">
              <Users className="mx-auto h-12 w-12 mb-4 opacity-30" />
              <p className="text-lg font-medium">{t('details.teams.empty')}</p>
              <p className="text-sm">{t('details.teams.emptyHint')}</p>
              <Button
                variant="outline"
                size="sm"
                onClick={handleCreateTeam}
                className="mt-4"
              >
                <Plus className="w-4 h-4 mr-2" />
                {t('details.teams.createFirst')}
              </Button>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Assigned entities (#520 story 9/29): products/contracts/assets in this domain,
          primary OR additional, with the primary distinguished. */}
      <Card className="mb-6">
        <CardHeader>
          <CardTitle className="text-xl flex items-center">
            <Tag className="mr-2 h-5 w-5 text-primary"/>
            {t('details.assignedEntities.title')}
          </CardTitle>
          <CardDescription>
            {t('details.assignedEntities.description')}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-6">
          {([
            { labelKey: 'details.assignedEntities.dataProducts', items: domainProducts, path: (i: any) => `/data-products/${i.id}`, primaryKey: 'primary_domain_id' },
            { labelKey: 'details.assignedEntities.dataContracts', items: domainContracts, path: (i: any) => `/data-contracts/${i.id}`, primaryKey: 'primaryDomainId' },
            { labelKey: 'details.assignedEntities.assets', items: domainAssets, path: (i: any) => `/assets/${i.id}`, primaryKey: 'primary_domain_id' },
          ] as const).map(({ labelKey, items, path, primaryKey }) => (
            <div key={labelKey}>
              <h4 className="text-sm font-semibold text-muted-foreground mb-2">{t(labelKey)} ({items.length})</h4>
              {items.length > 0 ? (
                <div className="flex flex-wrap gap-2">
                  {items.map((it: any) => {
                    const isPrimary = (it as any)[primaryKey] === domainId;
                    return (
                      <Badge
                        key={it.id}
                        variant={isPrimary ? 'default' : 'secondary'}
                        className="cursor-pointer hover:opacity-80 gap-1"
                        onClick={() => navigate(path(it))}
                        title={isPrimary ? t('details.assignedEntities.primaryDomain') : t('details.assignedEntities.additionalDomain')}
                      >
                        {isPrimary && <Star className="h-3 w-3 fill-current" />}
                        {it.name || it.id}
                      </Badge>
                    );
                  })}
                </div>
              ) : (
                <p className="text-sm text-muted-foreground">{t('details.assignedEntities.noneAssigned')}</p>
              )}
            </div>
          ))}
        </CardContent>
      </Card>

      {/* Linked Assets Section */}
      <Card className="mb-6">
        <CardHeader>
          <CardTitle className="text-xl flex items-center">
            <Tag className="mr-2 h-5 w-5 text-primary"/>
            {t('details.linkedAssets.title')}
          </CardTitle>
          <CardDescription>
            {t('details.linkedAssets.description')}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <LinkedAssetsView assets={linkedAssets} />
        </CardContent>
      </Card>

      {/* Ownership Panel (Teams & Owners follows in #1830) */}
      <div id={TEAMS_OWNERS_ANCHOR_ID} className="scroll-mt-20">
        <OwnershipPanel objectType="data_domain" objectId={domainId!} canAssign className="mb-6" />
      </div>

      {/* Entity Relationships Panel */}
      <EntityTreePanel
        entityType="DataDomain"
        entityId={domainId!}
        title={t('details.relatedEntities')}
        canEdit
      />

      {/* Metadata Panel - Last Section */}
      <EntityMetadataPanel entityId={domainId!} entityType={entityType} />

      <ConceptSelectDialog
        isOpen={iriDialogOpen}
        onOpenChange={setIriDialogOpen}
        onSelect={addIri}
        parentConceptIris={hierarchyConceptIris}
      />

      <TeamFormDialog
        isOpen={teamDialogOpen}
        onOpenChange={setTeamDialogOpen}
        team={selectedTeam}
        onSubmitSuccess={handleTeamDialogSuccess}
        initialDomainId={selectedTeam ? undefined : domainId}
      />

      {/* Edit Domain Dialog */}
      <DataDomainFormDialog
        isOpen={isEditDialogOpen}
        onOpenChange={setIsEditDialogOpen}
        domain={domain}
        onSubmitSuccess={handleEditSuccess}
        allDomains={domains}
      />
    </div>
  );
} 