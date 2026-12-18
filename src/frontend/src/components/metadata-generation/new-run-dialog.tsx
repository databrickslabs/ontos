import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertCircle, Folder, FolderOpen, Layout, Table, X } from 'lucide-react';

import { ListItemSkeleton } from '@/components/common/list-view-skeleton';
import { ActionSpinner } from '@/components/ui/action-spinner';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { PrincipalPicker } from '@/components/common/principal-picker';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { TreeView, type TreeViewHandle } from '@/components/ui/tree-view';
import { useApi } from '@/hooks/use-api';
import { metagenApiErrorText } from '@/lib/metadata-generation-errors';
import type { CatalogItem } from '@/types/data-asset-review';
import type {
  CommentStyle,
  MetadataGenerationSettingsResponse,
  SelectionItem,
  StartRunRequest,
  StartRunResponse,
} from '@/types/metadata-generation';

interface NewRunDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  onStarted: (runId: string) => void;
}

const SELECTION_TYPE: Record<string, SelectionItem['type'] | undefined> = {
  catalog: 'catalog',
  schema: 'schema',
  table: 'table',
  view: 'table',
};

export default function NewRunDialog({ isOpen, onOpenChange, onStarted }: NewRunDialogProps) {
  const { t } = useTranslation(['metadata-generation', 'common']);
  const { get, post } = useApi();

  const [items, setItems] = useState<CatalogItem[]>([]);
  const [typeById, setTypeById] = useState<Map<string, string>>(new Map());
  const [isLoadingCatalogs, setIsLoadingCatalogs] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [loadingNodes, setLoadingNodes] = useState<Set<string>>(new Set());

  const [selection, setSelection] = useState<SelectionItem[]>([]);
  const [commentStyle, setCommentStyle] = useState<CommentStyle>('standard');
  const [settings, setSettings] = useState<MetadataGenerationSettingsResponse | null>(null);
  const [model, setModel] = useState('');
  const [regenerateExisting, setRegenerateExisting] = useState(false);
  const [allowData, setAllowData] = useState(false);
  const [autoSubmit, setAutoSubmit] = useState(false);
  const [reviewer, setReviewer] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Each node's catalog and schema name, from the node data: a name may hold dots,
  // so the id (an FQN) can't be split
  const [pathById, setPathById] = useState<Map<string, { catalog: string; schema?: string }>>(new Map());

  const rememberTypes = useCallback((nodes: CatalogItem[], parentId?: string) => {
    setTypeById((prev) => {
      const next = new Map(prev);
      nodes.forEach((n) => next.set(n.id, n.type));
      return next;
    });
    setPathById((prev) => {
      const next = new Map(prev);
      const parent = parentId ? prev.get(parentId) : undefined;
      nodes.forEach((n) => {
        if (n.type === 'catalog') next.set(n.id, { catalog: n.name });
        else if (n.type === 'schema' && parent) next.set(n.id, { catalog: parent.catalog, schema: n.name });
      });
      return next;
    });
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    // A response for an earlier open (closed and reopened quickly) is dropped
    let cancelled = false;
    setSelection([]);
    setFormError(null);
    setAllowData(false);
    setIsLoadingCatalogs(true);
    setSettings(null);
    setModel('');
    void (async () => {
      // Without the settings the run uses the default endpoint and no sampling
      const res = await get<MetadataGenerationSettingsResponse>('/api/metadata-generation/settings');
      if (cancelled) return;
      setSettings(res.error ? null : res.data);
      setModel(res.error ? '' : (res.data?.default_endpoint ?? ''));
    })();
    setCatalogError(null);
    void (async () => {
      const res = await get<CatalogItem[]>('/api/catalogs');
      if (cancelled) return;
      if (res.error || !Array.isArray(res.data)) {
        setCatalogError(res.error || t('newRun.catalogLoadFailed'));
        setItems([]);
      } else {
        setItems(res.data);
        rememberTypes(res.data);
      }
      setIsLoadingCatalogs(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [isOpen, get, t, rememberTypes]);

  const replaceChildren = (nodes: CatalogItem[], id: string, children: CatalogItem[]): CatalogItem[] =>
    nodes.map((n) =>
      n.id === id
        ? { ...n, children }
        : n.children
          ? { ...n, children: replaceChildren(n.children, id, children) }
          : n,
    );

  const loadChildren = async (id: string) => {
    const type = typeById.get(id);
    const path = pathById.get(id);
    let urls: string[] = [];
    if (type === 'catalog' && path) {
      urls = [`/api/catalogs/${encodeURIComponent(path.catalog)}/schemas`];
    } else if (type === 'schema' && path?.schema) {
      const base = `/api/catalogs/${encodeURIComponent(path.catalog)}/schemas/${encodeURIComponent(path.schema)}`;
      urls = [`${base}/tables`, `${base}/views`];
    }
    if (urls.length === 0 || loadingNodes.has(id)) return;
    setLoadingNodes((prev) => new Set(prev).add(id));
    try {
      const responses = await Promise.all(urls.map((u) => get<CatalogItem[]>(u)));
      const children = responses.flatMap((r) => (Array.isArray(r.data) ? r.data : []));
      rememberTypes(children, id);
      setItems((prev) => replaceChildren(prev, id, children));
    } finally {
      setLoadingNodes((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  const isSelected = (fqn: string) => selection.some((s) => s.fqn === fqn);
  // The tree highlights what is in `selection` (its items' `selected`), not the
  // node it last clicked: a second click deselects, so the highlight goes too
  const treeRef = useRef<TreeViewHandle>(null);

  const toggle = (id: string) => {
    const selectionType = SELECTION_TYPE[typeById.get(id) ?? ''];
    if (!selectionType) return;
    setFormError(null);
    setSelection((prev) =>
      prev.some((s) => s.fqn === id)
        ? prev.filter((s) => s.fqn !== id)
        : [...prev, { type: selectionType, fqn: id }],
    );
  };

  const iconFor = (type?: string) => {
    switch (type) {
      case 'catalog':
        return <Folder className="h-4 w-4 text-blue-500" />;
      case 'schema':
        return <FolderOpen className="h-4 w-4 text-green-500" />;
      case 'view':
        return <Layout className="h-4 w-4 text-purple-500" />;
      case 'table':
        return <Table className="h-4 w-4 text-orange-500" />;
      default:
        return null;
    }
  };

  const toTree = (nodes: CatalogItem[]): any[] =>
    nodes
      .filter((n) => SELECTION_TYPE[n.type])
      .map((n) => ({
        id: n.id,
        name: n.name,
        icon: iconFor(n.type),
        children: n.children ? toTree(n.children) : [],
        selected: isSelected(n.id),
        onExpand: () => void loadChildren(n.id),
        loading: loadingNodes.has(n.id),
        hasChildren: n.type === 'catalog' || n.type === 'schema',
      }));

  const handleSubmit = async () => {
    if (selection.length === 0) {
      setFormError(t('newRun.selectionRequired'));
      return;
    }
    setIsSubmitting(true);
    setFormError(null);
    const body: StartRunRequest = {
      selection,
      comment_style: commentStyle,
      model: model || null,
      regenerate_existing: regenerateExisting,
      allow_data: settings?.allow_data_sampling ? allowData : false,
      auto_submit: autoSubmit,
      reviewer_email: autoSubmit ? reviewer : null,
    };
    const res = await post<StartRunResponse>('/api/metadata-generation/runs', body);
    setIsSubmitting(false);
    if (res.error || !res.data?.run_id) {
      setFormError(metagenApiErrorText(t, res, t('newRun.startFailed')));
      return;
    }
    onOpenChange(false);
    onStarted(res.data.run_id);
  };

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[720px] max-h-[90vh] flex flex-col">
        <DialogHeader>
          <DialogTitle>{t('newRun.title')}</DialogTitle>
          <DialogDescription>{t('newRun.description')}</DialogDescription>
        </DialogHeader>

        <div className="flex-1 overflow-y-auto space-y-4 px-1">
          <div className="border rounded-md">
            <Label className="text-sm font-medium block p-2 border-b">{t('newRun.selectObjects')}</Label>
            <div className="h-[280px] overflow-y-auto p-2">
              {isLoadingCatalogs ? (
                <ListItemSkeleton count={8} height="h-6" />
              ) : catalogError ? (
                <Alert variant="destructive">
                  <AlertCircle className="h-4 w-4" />
                  <AlertDescription>{catalogError}</AlertDescription>
                </Alert>
              ) : (
                <TreeView
                  ref={treeRef}
                  data={toTree(items)}
                  className="text-sm"
                  onSelectChange={(item) => {
                    toggle(item.id);
                    treeRef.current?.clearSelection();
                  }}
                />
              )}
            </div>
          </div>

          {selection.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {selection.map((s) => (
                <Badge key={s.fqn} variant="secondary" className="gap-1">
                  <span className="text-muted-foreground">{t(`selectionType.${s.type}`)}</span>
                  <span className="font-mono">{s.fqn}</span>
                  <button
                    type="button"
                    aria-label={t('newRun.removeSelection', { fqn: s.fqn })}
                    onClick={() => toggle(s.fqn)}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </Badge>
              ))}
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="space-y-1">
              <Label htmlFor="metagen-style">{t('newRun.commentStyle')}</Label>
              <Select value={commentStyle} onValueChange={(v) => setCommentStyle(v as CommentStyle)}>
                <SelectTrigger id="metagen-style">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="concise">{t('commentStyle.concise')}</SelectItem>
                  <SelectItem value="standard">{t('commentStyle.standard')}</SelectItem>
                  <SelectItem value="detailed">{t('commentStyle.detailed')}</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {settings && (
              <div className="space-y-1">
                <Label htmlFor="metagen-model">{t('newRun.model')}</Label>
                <Select value={model} onValueChange={setModel}>
                  <SelectTrigger id="metagen-model">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {settings.endpoints.map((endpoint) => (
                      <SelectItem key={endpoint} value={endpoint}>
                        {endpoint === settings.default_endpoint
                          ? t('newRun.defaultEndpoint', { endpoint })
                          : endpoint}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
          </div>
          {settings && (
            <p className="text-xs text-muted-foreground">
              {t('newRun.tableLimit', { count: settings.max_tables_per_run })}
            </p>
          )}

          <div className="flex items-start gap-2">
            <Checkbox
              id="metagen-regenerate"
              checked={regenerateExisting}
              onCheckedChange={(v) => setRegenerateExisting(v === true)}
            />
            <div className="grid gap-0.5">
              <Label htmlFor="metagen-regenerate">{t('newRun.regenerateExisting')}</Label>
              <p className="text-xs text-muted-foreground">{t('newRun.regenerateExistingHint')}</p>
            </div>
          </div>

          {settings?.allow_data_sampling && (
            <div className="flex items-start gap-2">
              <Checkbox id="metagen-allow-data" checked={allowData} onCheckedChange={(v) => setAllowData(v === true)} />
              <div className="grid gap-0.5">
                <Label htmlFor="metagen-allow-data">{t('newRun.allowData')}</Label>
                <p className="text-xs text-muted-foreground">
                  {t('newRun.allowDataHint', { count: settings.sample_size })}
                </p>
              </div>
            </div>
          )}

          <div className="flex items-start gap-2">
            <Checkbox
              id="metagen-auto-submit"
              checked={autoSubmit}
              onCheckedChange={(v) => setAutoSubmit(v === true)}
            />
            <div className="grid gap-0.5 flex-1">
              <Label htmlFor="metagen-auto-submit">{t('newRun.autoSubmit')}</Label>
              <p className="text-xs text-muted-foreground">{t('newRun.autoSubmitHint')}</p>
              {autoSubmit && (
                <div className="pt-1">
                  <PrincipalPicker
                    id="metagen-auto-submit-reviewer"
                    accepts={['user']}
                    value={reviewer}
                    onChange={setReviewer}
                    placeholder={t('review.reviewerPlaceholder')}
                    aria-label={t('review.reviewer')}
                  />
                </div>
              )}
            </div>
          </div>

          {formError && (
            <Alert variant="destructive">
              <AlertCircle className="h-4 w-4" />
              <AlertDescription className="break-words">{formError}</AlertDescription>
            </Alert>
          )}
        </div>

        <DialogFooter className="pt-4 border-t">
          <DialogClose asChild>
            <Button type="button" variant="outline" disabled={isSubmitting}>
              {t('common:actions.cancel')}
            </Button>
          </DialogClose>
          <Button onClick={() => void handleSubmit()} disabled={isSubmitting || selection.length === 0}>
            {isSubmitting && <ActionSpinner className="mr-2" />}
            {t('newRun.start')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
