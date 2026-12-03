import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { MessageSquare, Plus, Trash2, Edit, Send, Users, Filter, Clock, FileText, FolderOpen, Info } from 'lucide-react';
import { cn } from '@/lib/utils';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { useProjectContext } from '@/stores/project-store';
import {
  Comment,
  CommentCreate,
  CommentUpdate,
  CommentSidebarProps,
  AudienceTeam,
  AudienceRole,
} from '@/types/comments';
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from '@/components/ui/sheet';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Avatar } from '@/components/ui/avatar';
import { RelativeDate } from '@/components/common/relative-date';
import { Separator } from '@/components/ui/separator';
import { ScrollArea } from '@/components/ui/scroll-area';
import { ContentSkeleton } from '@/components/common/content-skeleton';
import { PrincipalPicker } from '@/components/common/principal-picker';
import { buildAudienceTokens, parseAudienceTokens, resolveRoleTokenLabel } from '@/lib/audience';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip';

interface CommentFormData {
  title: string;
  comment: string;
  selectedTeams: string[];
  selectedRoles: string[];
  /**
   * Additional audience tokens collected from the PrincipalPicker.
   * These are plain emails (users) and plain group names (groups) --
   * NOT prefixed with ``team:`` / ``role:``. They merge with the
   * checkbox selections at submit time.
   */
  selectedPrincipals: string[];
}

interface TimelineEntry {
  id: string;
  type: 'comment' | 'change';
  entity_type: string;
  entity_id: string;
  title?: string;
  content: string;
  username: string;
  timestamp: string;
  updated_at?: string;
  audience?: string[];
  status?: string;
  metadata?: {
    updated_by?: string;
    action?: string;
  };
}

// Stands in for the comments while they load (see ContentSkeleton)
const COMMENTS_SAMPLE: TimelineEntry[] = [
  { id: 's1', type: 'comment', entity_type: 'sample', entity_id: 'sample', title: 'Sample comment', content: 'A comment that spans a line of text.', username: 'user', timestamp: '2026-01-01T00:00:00Z' },
  { id: 's2', type: 'comment', entity_type: 'sample', entity_id: 'sample', content: 'A second comment, a bit shorter.', username: 'user', timestamp: '2026-01-01T00:00:00Z' },
];

interface TimelineResponse {
  timeline: TimelineEntry[];
  total_count: number;
  filter_type: string;
}

/**
 * Build an entity comments/timeline API URL.
 *
 * IRI entity ids (anything containing '/', e.g. ontology concept IRIs) cannot
 * travel as a path segment (the server decodes %2F before routing), so they use
 * the `/by-iri/` variants with `?entity_id=`. Plain ids keep the path form.
 */
export function buildEntityCommentsUrl(
  entityType: string,
  entityId: string,
  resource: 'comments' | 'timeline' | 'timeline/count',
  query?: Record<string, string | null | undefined>,
): string {
  const params = new URLSearchParams();
  const isIri = entityId.includes('/');
  if (isIri) params.set('entity_id', entityId);
  Object.entries(query ?? {}).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== '') params.set(k, v);
  });
  const qs = params.toString();
  const base = isIri
    ? `/api/entities/${entityType}/by-iri/${resource}`
    : `/api/entities/${entityType}/${entityId}/${resource}`;
  return qs ? `${base}?${qs}` : base;
}

const CommentSidebar: React.FC<CommentSidebarProps> = ({
  entityType,
  entityId,
  isOpen,
  onToggle,
  className,
  fetchCountOnMount = true,
}) => {
  const { t } = useTranslation(['comments', 'common']);
  const { get, post, put, delete: deleteApi, loading } = useApi();
  const { toast } = useToast();
  const { currentProject, availableProjects } = useProjectContext();

  // Compute the "default" project_id for the composer: matches main-window context.
  const defaultComposerProjectId = currentProject?.id ?? null;

  // Local picker state: null = Global, string = project id.
  const [composerProjectId, setComposerProjectId] = useState<string | null>(defaultComposerProjectId);
  
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  // Until the first response, show a placeholder rather than the empty state
  const [timelineLoaded, setTimelineLoaded] = useState(false);
  const [totalCount, setTotalCount] = useState(0);
  const [filterType, setFilterType] = useState<'all' | 'comments' | 'changes'>('all');
  const [isFormOpen, setIsFormOpen] = useState(false);
  const [editingComment, setEditingComment] = useState<Comment | null>(null);
  const [formData, setFormData] = useState<CommentFormData>({
    title: '',
    comment: '',
    selectedTeams: [],
    selectedRoles: [],
    selectedPrincipals: [],
  });

  // Keep composer picker default in sync when the main-window project changes.
  useEffect(() => {
    setComposerProjectId(currentProject?.id ?? null);
  }, [currentProject?.id]);

  // Ref for the ScrollArea viewport to control scrolling
  const scrollAreaRef = useRef<HTMLDivElement>(null);
  const hasFetchedCount = useRef(false);

  // State for available teams and roles
  const [availableTeams, setAvailableTeams] = useState<AudienceTeam[]>([]);
  const [availableRoles, setAvailableRoles] = useState<AudienceRole[]>([]);

  // Fetch teams for current project
  const fetchTeams = useCallback(async () => {
    if (!currentProject?.id) {
      console.debug('CommentSidebar: No current project, clearing teams');
      setAvailableTeams([]);
      return;
    }

    console.debug(`CommentSidebar: Fetching teams for project ${currentProject.id} (${currentProject.name})`);
    const response = await get<AudienceTeam[]>(`/api/projects/${currentProject.id}/teams`);
    
    if (response.error) {
      console.error('CommentSidebar: Failed to fetch teams:', response.error);
      // Don't show error toast for now - project might not exist
      setAvailableTeams([]);
    } else if (response.data) {
      console.debug(`CommentSidebar: Loaded ${response.data.length} teams:`, response.data);
      setAvailableTeams(response.data);
    } else {
      console.warn('CommentSidebar: No team data returned');
      setAvailableTeams([]);
    }
  }, [currentProject?.id, currentProject?.name, get]);

  // Fetch available app roles from the same source that workflow designer uses
  // (/api/workflows/roles returns {id, name, description, source, …}).
  const fetchRoles = useCallback(async () => {
    console.debug('CommentSidebar: Fetching app roles from /api/workflows/roles');
    const response = await get<AudienceRole[]>('/api/workflows/roles');

    if (response.error) {
      console.error('CommentSidebar: Failed to fetch roles:', response.error);
      setAvailableRoles([]);
    } else if (response.data) {
      // Only show app-source roles in the audience picker (business roles are
      // approver-scoped and not relevant for comment audience targeting).
      const appRoles = response.data.filter((r) => !r.source || r.source === 'app');
      console.debug(`CommentSidebar: Loaded ${appRoles.length} app roles`);
      setAvailableRoles(appRoles);
    } else {
      console.warn('CommentSidebar: No role data returned');
      setAvailableRoles([]);
    }
  }, [get]);

  const fetchCommentCount = useCallback(async () => {
    if (!entityType || !entityId) {
      console.debug('CommentSidebar: Skipping count fetch - missing entityType or entityId');
      return;
    }

    console.debug(`CommentSidebar: Fetching count for ${entityType}/${entityId}`);

    const response = await get<TimelineResponse>(
      buildEntityCommentsUrl(entityType, entityId, 'timeline/count', {
        filter_type: 'all',
        project_id: currentProject?.id,
      })
    );

    if (response.error) {
      console.warn(
        "CommentSidebar: Failed to load comment count for entity",
        entityType,
        entityId,
        ":", 
        response.error
      );
      return;
    }

    const count = response.data?.total_count || 0;
    console.debug(`CommentSidebar: Setting count to ${count} for ${entityType}/${entityId}`);
    setTotalCount(count);
  }, [entityType, entityId, get]);

  const fetchTimeline = async () => {
    const response = await get<TimelineResponse>(
      buildEntityCommentsUrl(entityType, entityId, 'timeline', {
        filter_type: filterType,
        project_id: currentProject?.id,
      })
    );
    
    setTimelineLoaded(true);
    if (response.error) {
      toast({
        title: t('common:toast.error'),
        description: t('comments:timeline.loadError', { error: response.error }),
        variant: 'destructive',
      });
      return;
    }

    setTimeline(response.data.timeline || []);
    setTotalCount(response.data.total_count || 0);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    
    if (!formData.comment.trim()) {
      toast({
        title: t('common:toast.error'),
        description: t('comments:validation.commentRequired'),
        variant: 'destructive',
      });
      return;
    }

    // Build audience array. ``team:`` tokens come from the Teams
    // checkbox list; ``role_id:<uuid>`` tokens come from the App Roles
    // checkbox list (roles are stored by UUID — the canonical new
    // format from issue #326); plain emails / group names come from the
    // PrincipalPicker and flow through unchanged.
    const audienceTokens: string[] = buildAudienceTokens({
      teams: formData.selectedTeams,
      roleIds: formData.selectedRoles, // selectedRoles holds UUIDs
      legacyRoleNames: [],
      principals: formData.selectedPrincipals,
    });

    const commentData: CommentCreate | CommentUpdate = {
      title: formData.title || null,
      comment: formData.comment,
      audience: audienceTokens.length > 0 ? audienceTokens : null,
    };

    if (editingComment) {
      // Update existing comment
      const response = await put<Comment>(
        `/api/comments/${editingComment.id}`,
        commentData
      );
      
      if (response.error) {
        toast({
          title: t('common:toast.error'),
          description: t('comments:toast.updateError', { error: response.error }),
          variant: 'destructive',
        });
        return;
      }

      toast({
        title: t('common:toast.success'),
        description: t('comments:toast.updateSuccess'),
      });
    } else {
      // Create new comment
      const createData: CommentCreate = {
        entity_id: entityId,
        entity_type: entityType,
        title: formData.title || null,
        comment: formData.comment,
        audience: audienceTokens.length > 0 ? audienceTokens : null,
        project_id: composerProjectId,
      };
      
      const response = await post<Comment>(
        buildEntityCommentsUrl(entityType, entityId, 'comments'),
        createData
      );
      
      if (response.error) {
        toast({
          title: t('common:toast.error'),
          description: t('comments:toast.createError', { error: response.error }),
          variant: 'destructive',
        });
        return;
      }

      toast({
        title: t('common:toast.success'),
        description: t('comments:toast.createSuccess'),
      });
    }
    
    // Reset form and refresh timeline
    setFormData({ title: '', comment: '', selectedTeams: [], selectedRoles: [], selectedPrincipals: [] });
    // Reset project picker back to the main-window default (don't keep override sticky).
    setComposerProjectId(currentProject?.id ?? null);
    setEditingComment(null);
    setIsFormOpen(false);
    await fetchTimeline();

    // Update count if we're fetching it on mount (to keep button in sync)
    if (fetchCountOnMount) {
      await fetchCommentCount();
    }
  };

  const handleDelete = async (commentId: string) => {
    if (!confirm(t('comments:confirmDelete'))) {
      return;
    }

    const response = await deleteApi(`/api/comments/${commentId}`);

    if (response.error) {
      toast({
        title: t('common:toast.error'),
        description: t('comments:toast.deleteError', { error: response.error }),
        variant: 'destructive',
      });
      return;
    }

    toast({
      title: t('common:toast.success'),
      description: t('comments:toast.deleteSuccess'),
    });

    await fetchTimeline();

    // Update count if we're fetching it on mount (to keep button in sync)
    if (fetchCountOnMount) {
      await fetchCommentCount();
    }
  };

  const handleEdit = (comment: Comment) => {
    setEditingComment(comment);

    // Build a name→id lookup from availableRoles so legacy ``role:<name>``
    // tokens can be resolved to UUIDs and pre-select the right checkbox.
    const rolesByName: Record<string, string> = {};
    for (const r of availableRoles) {
      if (r.name && r.id) rolesByName[r.name] = r.id;
    }

    // Parse audience tokens. ``team:`` go into selectedTeams; ``role_id:``
    // and resolved ``role:<name>`` tokens go into selectedRoles (as UUIDs);
    // unresolved legacy names stay in legacyRoleNames but are not surfaced
    // in the picker (they are preserved at save time via buildAudienceTokens);
    // everything else rehydrates the PrincipalPicker.
    const parsed = parseAudienceTokens(comment.audience, rolesByName);
    setFormData({
      title: comment.title || '',
      comment: comment.comment,
      selectedTeams: parsed.teams,
      selectedRoles: parsed.roleIds,   // UUIDs for the checkbox list
      selectedPrincipals: parsed.principals,
    });
    setIsFormOpen(true);
  };

  const resetForm = () => {
    setFormData({ title: '', comment: '', selectedTeams: [], selectedRoles: [], selectedPrincipals: [] });
    setEditingComment(null);
    setIsFormOpen(false);
  };

  // Fetch comment count on mount if requested (guarded to prevent re-entry loop)
  useEffect(() => {
    if (fetchCountOnMount && !hasFetchedCount.current) {
      hasFetchedCount.current = true;
      fetchCommentCount();
    }
  }, [fetchCountOnMount, fetchCommentCount]);

  // Fetch teams and roles when sidebar opens
  useEffect(() => {
    if (isOpen) {
      fetchTeams();
      fetchRoles();
      // Another entity or filter: don't show the previous one's entries meanwhile
      setTimelineLoaded(false);
      fetchTimeline();
    }
  }, [isOpen, entityType, entityId, filterType, currentProject?.id]);

  // Scroll to top when comment form opens
  useEffect(() => {
    if (isFormOpen && scrollAreaRef.current) {
      // Find the viewport element within the ScrollArea
      const viewport = scrollAreaRef.current.querySelector('[data-radix-scroll-area-viewport]');
      if (viewport) {
        viewport.scrollTo({ top: 0, behavior: 'smooth' });
      }
    }
  }, [isFormOpen]);

  const CommentForm = React.useMemo(() => (
    <form onSubmit={handleSubmit} className="space-y-4 p-4 border-t">
      <div>
        <Label htmlFor="title">{t('comments:form.titleLabel')}</Label>
        <Input
          id="title"
          value={formData.title}
          onChange={(e) => setFormData({ ...formData, title: e.target.value })}
          placeholder={t('comments:form.titlePlaceholder')}
          className="mt-1"
        />
      </div>

      <div>
        <Label htmlFor="comment">{t('comments:form.commentLabel')}</Label>
        <Textarea
          id="comment"
          value={formData.comment}
          onChange={(e) => setFormData({ ...formData, comment: e.target.value })}
          placeholder={t('comments:form.commentPlaceholder')}
          className="mt-1"
          rows={3}
          required
        />
      </div>
      
      {/* Project scope picker — post-time only, does not affect the timeline list */}
      {!editingComment && (
        <div>
          <div className="flex items-center gap-1 mb-1">
            <Label htmlFor="composer-project">{t('comments:form.postInProject')}</Label>
            {composerProjectId !== defaultComposerProjectId && (
              <TooltipProvider>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Info className="w-3 h-3 text-amber-500 cursor-help" />
                  </TooltipTrigger>
                  <TooltipContent side="right" className="max-w-[220px]">
                    {t('comments:form.projectOverrideTooltip')}
                  </TooltipContent>
                </Tooltip>
              </TooltipProvider>
            )}
          </div>
          <Select
            value={composerProjectId ?? '__global__'}
            onValueChange={(val) => setComposerProjectId(val === '__global__' ? null : val)}
          >
            <SelectTrigger id="composer-project" className="mt-0">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__global__">{t('comments:form.globalNoProject')}</SelectItem>
              {[...availableProjects]
                .sort((a, b) => a.name.localeCompare(b.name))
                .map((p) => (
                  <SelectItem key={p.id} value={p.id}>
                    {p.name}
                  </SelectItem>
                ))}
            </SelectContent>
          </Select>
        </div>
      )}

      <div className="space-y-3">
        <div className="text-sm text-muted-foreground">
          {t('comments:form.audienceHelp')}
        </div>

        {/* Teams multi-select */}
        <div>
          <Label htmlFor="teams">{t('comments:form.teamsLabel')}</Label>
          <div className="mt-1 space-y-2">
            {availableTeams.map(team => (
              <div key={team.id} className="flex items-center space-x-2">
                <input
                  type="checkbox"
                  id={`team-${team.id}`}
                  checked={formData.selectedTeams.includes(team.id)}
                  onChange={(e) => {
                    if (e.target.checked) {
                      setFormData({ 
                        ...formData, 
                        selectedTeams: [...formData.selectedTeams, team.id] 
                      });
                    } else {
                      setFormData({ 
                        ...formData, 
                        selectedTeams: formData.selectedTeams.filter(id => id !== team.id) 
                      });
                    }
                  }}
                  className="rounded"
                />
                <Label htmlFor={`team-${team.id}`} className="text-sm font-normal">
                  {team.name}
                </Label>
              </div>
            ))}
            {availableTeams.length === 0 && (
              <div className="text-xs text-muted-foreground">{t('comments:form.noTeams')}</div>
            )}
          </div>
        </div>

        {/* Roles multi-select — selection state tracks UUID (role.id) so that
            the audience token is emitted as role_id:<uuid> on save. */}
        <div>
          <Label htmlFor="roles">{t('comments:form.appRolesLabel')}</Label>
          <div className="mt-1 space-y-2">
            {availableRoles.map(role => (
              <div key={role.id} className="flex items-center space-x-2">
                <input
                  type="checkbox"
                  id={`role-${role.id}`}
                  checked={formData.selectedRoles.includes(role.id)}
                  onChange={(e) => {
                    if (e.target.checked) {
                      setFormData({
                        ...formData,
                        selectedRoles: [...formData.selectedRoles, role.id],
                      });
                    } else {
                      setFormData({
                        ...formData,
                        selectedRoles: formData.selectedRoles.filter(id => id !== role.id),
                      });
                    }
                  }}
                  className="rounded"
                />
                <Label htmlFor={`role-${role.id}`} className="text-sm font-normal">
                  {role.name}
                </Label>
              </div>
            ))}
          </div>
        </div>

        {/* Directory principals (users / groups). Sits alongside the
            team / role checkbox lists -- picked values flow into the
            same ``audience`` field as plain emails / group names. */}
        <div>
          <Label htmlFor="audience-principals">{t('comments:form.usersGroupsLabel')}</Label>
          <div className="mt-1">
            <PrincipalPicker
              id="audience-principals"
              multiple
              accepts={['user', 'group']}
              value={formData.selectedPrincipals}
              onChange={(next) =>
                setFormData({ ...formData, selectedPrincipals: next })
              }
              placeholder={t('comments:form.principalsPlaceholder')}
              aria-label={t('comments:form.principalsAria')}
            />
          </div>
        </div>

        {/* Display selected teams and roles */}
        {(formData.selectedTeams.length > 0 || formData.selectedRoles.length > 0) && (
          <div className="flex flex-wrap gap-1 mt-2">
            {formData.selectedTeams.map(teamId => {
              const team = availableTeams.find(t => t.id === teamId);
              return team ? (
                <Badge key={`team-${teamId}`} variant="secondary" className="text-xs">
                  <Users className="w-3 h-3 mr-1" />
                  {t('comments:badge.team', { name: team.name })}
                </Badge>
              ) : null;
            })}
            {formData.selectedRoles.map(roleId => {
              const role = availableRoles.find(r => r.id === roleId);
              return (
                <Badge key={`role-${roleId}`} variant="outline" className="text-xs">
                  {t('comments:badge.role', { name: role?.name ?? roleId })}
                </Badge>
              );
            })}
          </div>
        )}
      </div>
      
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={loading}>
          <Send className="w-4 h-4 mr-1" />
          {editingComment ? t('common:actions.update') : t('comments:form.post')}
        </Button>
        {(editingComment || formData.title || formData.comment) && (
          <Button type="button" variant="outline" size="sm" onClick={resetForm}>
            {t('common:actions.cancel')}
          </Button>
        )}
      </div>
    </form>
  ), [formData, editingComment, loading, availableTeams, availableRoles, handleSubmit, resetForm, composerProjectId, defaultComposerProjectId, availableProjects, t]);

  const TimelineItem: React.FC<{ entry: TimelineEntry; canModify: boolean }> = ({ 
    entry, 
    canModify 
  }) => {
    const parsed = React.useMemo(() => {
      if (entry.type !== 'change') return null;
      try {
        const trimmed = (entry.content || '').trim();
        if (!trimmed || (trimmed[0] !== '{' && trimmed[0] !== '[')) return null;
        return JSON.parse(trimmed);
      } catch {
        return null;
      }
    }, [entry]);

    const renderParsedObject = (obj: any) => {
      // Special formatting for access_request_* actions
      const action = entry.metadata?.action || '';
      if (action.startsWith('access_request_')) {
        return (
          <div className="text-sm space-y-1">
            {obj.requester_email && (
              <div><span className="text-muted-foreground">{t('comments:change.requesterLabel')}</span> {obj.requester_email}</div>
            )}
            {obj.decision && (
              <div className="flex items-center gap-1">
                <span className="text-muted-foreground">{t('comments:change.decisionLabel')}</span>
                <Badge variant={obj.decision === 'approve' ? 'secondary' : obj.decision === 'deny' ? 'destructive' : 'outline'} className="text-xs">
                  {String(obj.decision)}
                </Badge>
              </div>
            )}
            {obj.message && (
              <div><span className="text-muted-foreground">{t('comments:change.messageLabel')}</span> {String(obj.message)}</div>
            )}
          </div>
        );
      }
      
      // Special formatting for semantic link changes
      if (action.startsWith('SEMANTIC_LINK_')) {
        const operation = action === 'SEMANTIC_LINK_ADD'
          ? t('comments:change.operationLinked')
          : action === 'SEMANTIC_LINK_REMOVE'
          ? t('comments:change.operationUnlinked')
          : action.toLowerCase();
        const iri = typeof obj?.iri === 'string' ? obj.iri : undefined;
        const linkId = typeof obj?.link_id === 'string' ? obj.link_id : undefined;
        return (
          <div className="text-sm space-y-1">
            {iri && (
              <div><span className="text-muted-foreground">{t('comments:change.iriLabel')}</span> {iri}</div>
            )}
            {linkId && (
              <div><span className="text-muted-foreground">{t('comments:change.linkIdLabel')}</span> {linkId}</div>
            )}
            <div><span className="text-muted-foreground">{t('comments:change.operationLabel')}</span> {operation}</div>
          </div>
        );
      }
      // Generic key/value renderer
      return (
        <div className="text-sm space-y-1">
          {Object.entries(obj).map(([k, v]) => (
            <div key={k} className="flex gap-1">
              <span className="text-muted-foreground capitalize">{k.replace(/_/g, ' ')}:</span>
              <span>{typeof v === 'string' ? v : JSON.stringify(v)}</span>
            </div>
          ))}
        </div>
      );
    };

    return (
      <div className={cn(
        "p-3 border rounded-lg space-y-2",
        entry.type === 'change' && "border-blue-200 bg-blue-50/50 dark:border-blue-800 dark:bg-blue-950/20"
      )}>
        <div className="flex items-center gap-2">
          {entry.type === 'comment' ? (
            <MessageSquare className="w-4 h-4 text-muted-foreground" />
          ) : (
            <Clock className="w-4 h-4 text-blue-600" />
          )}
          {entry.title && (
            <h4 className="font-medium text-sm">{entry.title}</h4>
          )}
          <Badge variant={entry.type === 'change' ? 'secondary' : 'outline'} className="text-xs">
            {entry.type}
          </Badge>
        </div>

        {parsed ? (
          renderParsedObject(parsed)
        ) : (
          <p className="text-sm text-foreground whitespace-pre-wrap">
            {entry.content}
          </p>
        )}

        {entry.audience && entry.audience.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {(() => {
              // Build role lookup map once per render for O(1) badge resolution
              const rolesById: Record<string, string> = {};
              for (const r of availableRoles) {
                if (r.id && r.name) rolesById[r.id] = r.name;
              }
              return entry.audience.map((token, idx) => {
                if (token.startsWith('team:')) {
                  const teamId = token.substring(5);
                  const team = availableTeams.find(t => t.id === teamId);
                  return (
                    <Badge key={`${token}-${idx}`} variant="secondary" className="text-xs">
                      <Users className="w-3 h-3 mr-1" />
                      {t('comments:badge.team', { name: team?.name || teamId })}
                    </Badge>
                  );
                }
                // Both role_id:<uuid> (new) and role:<name> (legacy) tokens
                const roleLabel = resolveRoleTokenLabel(token, rolesById);
                if (roleLabel !== null) {
                  return (
                    <Badge key={`${token}-${idx}`} variant="outline" className="text-xs">
                      {t('comments:badge.role', { name: roleLabel })}
                    </Badge>
                  );
                }
                // Plain principal (email, group name, or user: token)
                return (
                  <Badge key={`${token}-${idx}`} variant="outline" className="text-xs">
                    <Users className="w-3 h-3 mr-1" />
                    {token}
                  </Badge>
                );
              });
            })()}
          </div>
        )}

        <div className="flex items-center justify-between text-xs text-muted-foreground">
          <div className="flex items-center gap-2">
            <Avatar className="w-5 h-5">
              <div className="w-5 h-5 rounded-full bg-primary/10 flex items-center justify-center">
                {entry.username.charAt(0).toUpperCase()}
              </div>
            </Avatar>
            <span>{entry.username}</span>
            <RelativeDate date={new Date(entry.timestamp)} />
            {entry.updated_at && (
              <span className="italic">{t('comments:timeline.edited')}</span>
            )}
          </div>

          {canModify && entry.type === 'comment' && (
            <div className="flex gap-1">
              <Button
                variant="ghost"
                size="sm"
                className="h-6 w-6 p-0"
                onClick={() => handleEdit(entry as any)}
              >
                <Edit className="w-3 h-3" />
              </Button>
              <Button
                variant="ghost"
                size="sm"
                className="h-6 w-6 p-0 text-destructive hover:text-destructive"
                onClick={() => handleDelete(entry.id)}
              >
                <Trash2 className="w-3 h-3" />
              </Button>
            </div>
          )}
        </div>
      </div>
    );
  };

  return (
    <Sheet open={isOpen} onOpenChange={onToggle}>
      <SheetTrigger asChild>
        <Button variant="outline" size="sm" className={cn("relative", className)}>
          <MessageSquare className="w-4 h-4 mr-1" />
          {t('comments:trigger.button')}
          {totalCount > 0 && (
            <Badge variant="secondary" className="ml-2 h-5 px-1 text-xs">
              {totalCount}
            </Badge>
          )}
        </Button>
      </SheetTrigger>

      <SheetContent side="right" className="w-full sm:max-w-lg flex flex-col h-full p-0">
        <SheetHeader className="p-4 pb-2">
          <SheetTitle className="flex items-center gap-2">
            <MessageSquare className="w-5 h-5" />
            {t('comments:timeline.heading')}
            {totalCount > 0 && (
              <Badge variant="secondary" className="h-5 px-2 text-xs">
                {totalCount}
              </Badge>
            )}
          </SheetTitle>
          {currentProject && (
            <div className="flex items-center gap-1 text-xs text-muted-foreground mt-1">
              <FolderOpen className="w-3 h-3" />
              <span>{t('comments:project.label', { name: currentProject.name })}</span>
            </div>
          )}
          {!currentProject && (
            <div className="flex items-center gap-1 text-xs text-amber-600 mt-1">
              <FolderOpen className="w-3 h-3" />
              <span>{t('comments:project.noContext')}</span>
            </div>
          )}
        </SheetHeader>
        
        {/* Filter Toolbar */}
        <div className="px-4 pb-2">
          <div className="flex items-center gap-2 mb-2">
            <Filter className="w-4 h-4 text-muted-foreground" />
            <span className="text-sm font-medium text-muted-foreground">{t('comments:filter.label')}</span>
          </div>
          <div className="flex gap-2">
            <Button
              variant={filterType === 'all' ? 'default' : 'outline'}
              size="sm"
              onClick={() => setFilterType('all')}
              className="flex-1"
            >
              <FileText className="w-3 h-3 mr-1" />
              {t('common:states.all')}
            </Button>
            <Button
              variant={filterType === 'comments' ? 'default' : 'outline'}
              size="sm"
              onClick={() => setFilterType('comments')}
              className="flex-1"
            >
              <MessageSquare className="w-3 h-3 mr-1" />
              {t('comments:filter.comments')}
            </Button>
            <Button
              variant={filterType === 'changes' ? 'default' : 'outline'}
              size="sm"
              onClick={() => setFilterType('changes')}
              className="flex-1"
            >
              <Clock className="w-3 h-3 mr-1" />
              {t('comments:filter.changes')}
            </Button>
          </div>
        </div>

        <div className="flex-1 flex flex-col min-h-0">
          <div className="p-4 pt-0">
            <Button
              variant="outline"
              size="sm"
              onClick={() => setIsFormOpen(!isFormOpen)}
              className="w-full"
            >
              <Plus className="w-4 h-4 mr-1" />
              {t('comments:actions.addComment')}
            </Button>
          </div>
          
          <Separator />
          
          <ScrollArea className="flex-1" ref={scrollAreaRef}>
            {isFormOpen && CommentForm}
            
            <ContentSkeleton
              loading={!timelineLoaded}
              empty={timeline.length === 0}
              emptyMessage={
                <div className="p-4 text-center text-muted-foreground">
                  {filterType === 'comments' ? (
                    <>
                      <MessageSquare className="w-8 h-8 mx-auto mb-2 opacity-50" />
                      <p className="text-sm">{t('comments:empty.commentsTitle')}</p>
                      <p className="text-xs">{t('comments:empty.commentsSubtitle')}</p>
                    </>
                  ) : filterType === 'changes' ? (
                    <>
                      <Clock className="w-8 h-8 mx-auto mb-2 opacity-50" />
                      <p className="text-sm">{t('comments:empty.changesTitle')}</p>
                      <p className="text-xs">{t('comments:empty.changesSubtitle')}</p>
                    </>
                  ) : (
                    <>
                      <FileText className="w-8 h-8 mx-auto mb-2 opacity-50" />
                      <p className="text-sm">{t('comments:empty.allTitle')}</p>
                      <p className="text-xs">{t('comments:empty.allSubtitle')}</p>
                    </>
                  )}
                </div>
              }
            >
              <div className="p-4 space-y-3">
                {(!timelineLoaded ? COMMENTS_SAMPLE : timeline).map(entry => (
                  <TimelineItem
                    key={entry.id}
                    entry={entry}
                    canModify={true} // TODO: Check actual permissions
                  />
                ))}
              </div>
            </ContentSkeleton>
          </ScrollArea>
        </div>
      </SheetContent>
    </Sheet>
  );
};

export default CommentSidebar;