import { buildKgSearchParams, DEFAULT_KG_SPARQL } from '@/lib/kg-search-url';
import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea'
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Separator } from '@/components/ui/separator';
import { Badge } from '@/components/ui/badge';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Label } from '@/components/ui/label';
import { useApi } from '@/hooks/use-api';
import { HoverCard, HoverCardContent, HoverCardTrigger } from '@/components/ui/hover-card';
import { DialogSkeleton, LoadingSkeleton } from '@/components/common/list-view-skeleton';

type KGItem = { value: string; type: 'resource' | 'property' };
type Neighbor = {
  direction: 'outgoing' | 'incoming' | 'predicate';
  predicate: string;
  display: string;
  displayType: 'resource' | 'property' | 'literal';
  stepIri?: string | null;
  stepIsResource?: boolean;
};

type DirectionFilter = 'all' | 'incoming' | 'outgoing';

interface ResourceDescriptionTriple {
  predicate: string;
  object: string;
  objectType: 'uri' | 'literal' | 'bnode';
  expanded?: ResourceDescriptionTriple[];
}
interface ResourceDescription {
  iri: string;
  triples: ResourceDescriptionTriple[];
}

const PREDICATE_PREFIXES: Record<string, string> = {
  'http://www.w3.org/1999/02/22-rdf-syntax-ns#': 'rdf:',
  'http://www.w3.org/2000/01/rdf-schema#': 'rdfs:',
  'http://www.w3.org/2001/XMLSchema#': 'xsd:',
  'http://www.w3.org/ns/shacl#': 'sh:',
};
function shortPredicate(iri: string): string {
  for (const [prefix, short] of Object.entries(PREDICATE_PREFIXES)) {
    if (iri.startsWith(prefix)) return short + iri.slice(prefix.length);
  }
  const local = iri.includes('#') ? iri.split('#').pop()! : iri.split('/').pop()!;
  return local || iri;
}

interface KGSearchProps {
  initialPrefix?: string;
  initialPath?: string[];
  initialSparql?: string;
  initialDirectionFilter?: DirectionFilter;
  initialShowConceptsOnly?: boolean;
}

// Helper component for app entity hover
const AppEntityHover: React.FC<{ iri: string; children: React.ReactNode }> = ({ iri, children }) => {
  const { t } = useTranslation(['search', 'common']);
  const info = parseAppEntity(iri);
  const [details, setDetails] = useState<any>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open || !info) return;
    const load = async () => {
      try {
        const url = info.entityType === 'data_product'
          ? `/api/data-products/${info.entityId}`
          : info.entityType === 'data_domain'
            ? `/api/data-domains/${info.entityId}`
            : `/api/data-contracts/${info.entityId}`;
        const resp = await fetch(url);
        if (resp.ok) setDetails(await resp.json());
      } catch { /* ignore */ }
    };
    load();
  }, [open, iri]);

  if (!info) return <>{children}</>;
  return (
    <HoverCard openDelay={200} onOpenChange={setOpen}>
      <HoverCardTrigger asChild>{children as any}</HoverCardTrigger>
      <HoverCardContent className="w-96 text-xs">
        {!details ? (
          <LoadingSkeleton>
            <DialogSkeleton rows={4} className="space-y-2" />
          </LoadingSkeleton>
        ) : (
          <div className="space-y-1">
            <div className="font-medium text-sm">{details.info?.title || details.name || info.entityId}</div>
            <div className="text-muted-foreground">{t('search:kg.hover.type', { type: info.entityType.replace('_', ' ') })}</div>
            <div className="text-muted-foreground">
              <div className="truncate">{t('search:kg.hover.id', { id: info.entityId })}</div>
              {details.info?.owner && <div className="truncate">{t('search:kg.hover.owner', { owner: details.info.owner })}</div>}
              {details.info?.status && <div className="truncate">{t('search:kg.hover.status', { status: details.info.status })}</div>}
            </div>
            {details.info?.description && (
              <div className="text-muted-foreground break-words max-h-24 overflow-auto">{details.info.description}</div>
            )}
            <Button size="sm" variant="outline" className="h-7 px-2 mt-1"
              onClick={() => {
                const path = info.entityType === 'data_product'
                  ? `/data-products/${info.entityId}`
                  : info.entityType === 'data_domain'
                    ? `/settings/data-domains/${info.entityId}`
                    : `/data-contracts/${info.entityId}`;
                window.location.href = path;
              }}>{t('common:actions.open')}</Button>
          </div>
        )}
      </HoverCardContent>
    </HoverCard>
  );
};

// Helper function to parse app entities
const parseAppEntity = (iri: string): { entityType: 'data_product' | 'data_domain' | 'data_contract'; entityId: string } | null => {
  const m = iri.match(/^urn:ontos:(data_product|data_domain|data_contract):(.+)$/);
  if (!m) return null;
  return { entityType: m[1] as any, entityId: m[2] };
};

export default function KGSearch({
  initialPrefix = '',
  initialPath = [],
  initialSparql = 'SELECT ?s ?p ?o WHERE { ?s ?p ?o } LIMIT 10',
  initialDirectionFilter = 'all',
  initialShowConceptsOnly = false
}: KGSearchProps) {
  const { get, post } = useApi();
  const navigate = useNavigate();
  const location = useLocation();
  const { t } = useTranslation(['search', 'common']);

  const [prefix, setPrefix] = useState(initialPrefix);
  const [prefixResults, setPrefixResults] = useState<KGItem[]>([]);
  const [path, setPath] = useState<string[]>(initialPath);
  const [neighbors, setNeighbors] = useState<Neighbor[]>([]);
  const [sparql, setSparql] = useState(initialSparql);
  const [sparqlRows, setSparqlRows] = useState<any[]>([]);
  const sparqlTextareaRef = useRef<HTMLTextAreaElement>(null);

  const resizeSparqlTextarea = () => {
    const el = sparqlTextareaRef.current;
    if (!el) return;
    el.style.height = '0';
    el.style.height = `${el.scrollHeight}px`;
  };
  const [resourceDescription, setResourceDescription] = useState<ResourceDescription | null>(null);
  const [resourceLoadFailed, setResourceLoadFailed] = useState(false);

  // New filter states
  const [directionFilter, setDirectionFilter] = useState<DirectionFilter>(initialDirectionFilter);
  const [showConceptsOnly, setShowConceptsOnly] = useState(initialShowConceptsOnly);

  // Update URL when state changes - only manages KG-specific params
  const updateUrl = (updates: Partial<{
    prefix: string;
    path: string[];
    sparql: string;
    directionFilter: DirectionFilter;
    showConceptsOnly: boolean;
  }>) => {
    // Get current values from URL for params we're not updating
    const currentParams = new URLSearchParams(location.search);

    const params = buildKgSearchParams(location.search, {
      prefix: updates.prefix !== undefined ? updates.prefix : currentParams.get('prefix') || '',
      path: updates.path !== undefined ? updates.path : (currentParams.get('path')?.split('|').filter(Boolean) || []),
      sparql: updates.sparql !== undefined ? updates.sparql : currentParams.get('sparql') || DEFAULT_KG_SPARQL,
      directionFilter: updates.directionFilter !== undefined ? updates.directionFilter : (currentParams.get('direction') as DirectionFilter || 'all'),
      showConceptsOnly: updates.showConceptsOnly !== undefined ? updates.showConceptsOnly : currentParams.get('concepts_only') === 'true',
    });
    const queryString = params.toString();
    navigate(`${location.pathname}?${queryString}`, { replace: true });
  };

  // Load initial state from URL
  useEffect(() => {
    const params = new URLSearchParams(location.search);

    // Support both new simple params and legacy startIri param
    const urlPrefix = params.get('prefix');
    const urlPath = params.get('path');
    const urlSparql = params.get('sparql');
    const urlDirection = params.get('direction') as DirectionFilter;
    const urlConceptsOnly = params.get('concepts_only') === 'true';
    const startIri = params.get('startIri'); // Legacy support

    if (urlPrefix && urlPrefix !== initialPrefix) setPrefix(urlPrefix);
    if (urlPath) {
      const pathArray = urlPath.split('|').filter(Boolean);
      if (pathArray.length > 0 && JSON.stringify(pathArray) !== JSON.stringify(initialPath)) {
        setPath(pathArray);
      }
      // Also populate prefix from path if no explicit prefix is provided
      // This helps users see what concept they navigated to in the Prefix Search field
      if (!urlPrefix && pathArray.length > 0) {
        // Extract a useful prefix from the first path element (e.g., namespace or local name)
        const firstIri = pathArray[0];
        // Use the IRI itself or extract the local name after # or /
        const localName = firstIri.split('#').pop() || firstIri.split('/').pop() || firstIri;
        setPrefix(localName);
      }
    } else if (startIri && path.length === 0) {
      // Legacy: convert startIri to path
      setPath([startIri]);
      // Also populate prefix from startIri
      const localName = startIri.split('#').pop() || startIri.split('/').pop() || startIri;
      setPrefix(localName);
    }
    if (urlSparql && urlSparql !== initialSparql) setSparql(urlSparql);
    if (urlDirection && urlDirection !== initialDirectionFilter) setDirectionFilter(urlDirection);
    if (urlConceptsOnly !== initialShowConceptsOnly) setShowConceptsOnly(urlConceptsOnly);
  }, [location.search]);

  useEffect(() => {
    resizeSparqlTextarea();
  }, [sparql]);

  // Load neighbors when path changes
  useEffect(() => {
    const loadNeighbors = async () => {
      if (path.length > 0) {
        const currentIri = path[path.length - 1];
        try {
          const res = await get<Neighbor[]>(`/api/semantic-models/neighbors?iri=${encodeURIComponent(currentIri)}&limit=200`);
          setNeighbors(res.data || []);
        } catch (e) {
          console.error('Failed to load neighbors:', e);
          setNeighbors([]);
        }
      } else {
        setNeighbors([]);
      }
    };
    loadNeighbors();
  }, [path]);

  // Load full resource description (with expanded blank nodes) when path changes
  useEffect(() => {
    // A failed request is shown as such, not as "Loading…" forever; a newer
    // path wins over a slower earlier response
    let cancelled = false;
    const loadDescription = async () => {
      setResourceDescription(null);
      setResourceLoadFailed(false);
      if (path.length === 0) return;
      const currentIri = path[path.length - 1];
      try {
        const res = await get<ResourceDescription>(
          `/api/semantic-models/resources/${encodeURIComponent(currentIri)}/description`
        );
        if (cancelled) return;
        if (res.error || !res.data) {
          setResourceLoadFailed(true);
        } else {
          setResourceDescription(res.data);
        }
      } catch (e) {
        console.error('Failed to load resource description:', e);
        if (!cancelled) setResourceLoadFailed(true);
      }
    };
    loadDescription();
    return () => { cancelled = true; };
  }, [path]);

  // Prefix search
  useEffect(() => {
    const run = async () => {
      if (!prefix.trim()) {
        setPrefixResults([]);
        updateUrl({ prefix: '' });
        return;
      }
      const res = await get<KGItem[]>(`/api/semantic-models/prefix?q=${encodeURIComponent(prefix)}&limit=25`);
      setPrefixResults(res.data || []);
      updateUrl({ prefix });
    };
    const t = setTimeout(run, 250);
    return () => clearTimeout(t);
  }, [prefix]);

  const selectStart = async (iri: string) => {
    const newPath = [iri];
    setPath(newPath);
    updateUrl({ path: newPath });
  };

  const stepTo = async (iri: string) => {
    const newPath = [...path, iri];
    setPath(newPath);
    updateUrl({ path: newPath });
  };

  const jumpTo = async (index: number) => {
    const newPath = path.slice(0, index + 1);
    setPath(newPath);
    updateUrl({ path: newPath });
  };

  const runSparql = async () => {
    const res = await post<any[]>(`/api/semantic-models/query`, { sparql });
    setSparqlRows(res.data || []);
    updateUrl({ sparql });
  };

  // Filter neighbors based on current filters
  const filteredNeighbors = neighbors.filter(neighbor => {
    // Direction filter
    if (directionFilter === 'incoming' && neighbor.direction !== 'incoming') return false;
    if (directionFilter === 'outgoing' && neighbor.direction !== 'outgoing') return false;

    // Concepts/Classes only filter
    if (showConceptsOnly) {
      // Show only resources that are likely concepts/classes
      const isConceptOrClass = neighbor.displayType === 'resource' &&
        (neighbor.predicate.includes('type') ||
          neighbor.predicate.includes('subClassOf') ||
          neighbor.predicate.includes('Class') ||
          neighbor.display.includes('Class') ||
          neighbor.display.includes('concept'));
      if (!isConceptOrClass) return false;
    }

    return true;
  });

  const handleDirectionFilterChange = (value: DirectionFilter) => {
    setDirectionFilter(value);
    updateUrl({ directionFilter: value });
  };

  const handleConceptsOnlyToggle = (checked: boolean) => {
    setShowConceptsOnly(checked);
    updateUrl({ showConceptsOnly: checked });
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t('search:kg.prefixSearch')}</CardTitle>
          <CardDescription className="text-xs">{t('search:kg.prefixSearchDesc')}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <Input
            value={prefix}
            placeholder={t('search:kg.prefixPlaceholder')}
            onChange={(e) => setPrefix(e.target.value)}
          />
          <div className="space-y-2">
            {prefixResults.map((r) => (
              <div key={r.value} className="flex items-center justify-between">
                <div className="truncate mr-2">
                  <Badge variant="secondary">{r.type}</Badge>{' '}
                  <AppEntityHover iri={r.value}>
                    <span className="hover:underline cursor-pointer" title={r.value}>{r.value}</span>
                  </AppEntityHover>
                </div>
                <Button size="sm" variant="outline" onClick={() => selectStart(r.value)}>{t('search:kg.startPath')}</Button>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t('search:kg.pathExplorer')}</CardTitle>
          <CardDescription className="text-xs">{t('search:kg.pathExplorerDesc')}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex flex-wrap gap-2 text-sm">
            {path.map((iri, idx) => (
              <Button key={idx} variant="outline" size="sm" onClick={() => jumpTo(idx)} title={iri}>
                {iri}
              </Button>
            ))}
          </div>

          {/* Filter Controls */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 p-4 bg-muted/30 rounded-lg border">
            <div className="flex flex-col space-y-2">
              <Label htmlFor="direction-filter" className="text-sm font-medium">{t('search:kg.directionFilter')}</Label>
              <Select value={directionFilter} onValueChange={handleDirectionFilterChange}>
                <SelectTrigger className="w-full h-9">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{t('search:kg.everything')}</SelectItem>
                  <SelectItem value="incoming">{t('search:kg.incomingOnly')}</SelectItem>
                  <SelectItem value="outgoing">{t('search:kg.outgoingOnly')}</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="flex flex-col space-y-2">
              <Label className="text-sm font-medium">{t('search:kg.contentFilter')}</Label>
              <div className="flex items-center space-x-3 h-9">
                <Switch
                  id="concepts-only"
                  checked={showConceptsOnly}
                  onCheckedChange={handleConceptsOnlyToggle}
                />
                <Label htmlFor="concepts-only" className="text-sm cursor-pointer">
                  {t('search:kg.showConceptsOnly')}
                </Label>
              </div>
            </div>
          </div>

          <Separator />

          <div className="space-y-2 text-sm">
            {filteredNeighbors.length === 0 ? (
              <div className="text-sm text-muted-foreground">
                {neighbors.length === 0
                  ? t('search:kg.noOutgoingLinks')
                  : t('search:kg.noLinksMatch')}
              </div>
            ) : filteredNeighbors.map((n, i) => (
              <div key={i} className="flex items-center justify-between">
                <div className="truncate mr-2">
                  <div className="text-[10px] text-muted-foreground uppercase">{n.direction}</div>
                  <div className="text-xs text-muted-foreground">{shortPredicate(n.predicate)}</div>
                  <div className="truncate">
                    {parseAppEntity(n.display) ? (
                      <AppEntityHover iri={n.display}>
                        <span className="hover:underline cursor-pointer">{n.display}</span>
                      </AppEntityHover>
                    ) : (
                      <span title={n.display}>{n.display}</span>
                    )}
                    <span className="ml-2 text-[10px] px-1 py-0.5 rounded bg-muted text-muted-foreground uppercase">
                      {n.displayType}
                    </span>
                  </div>
                </div>
                {n.stepIsResource && n.stepIri ? (
                  <Button variant="ghost" size="sm" onClick={() => stepTo(n.stepIri!)}>{t('search:kg.step')}</Button>
                ) : null}
              </div>
            ))}
          </div>

          {/* Resource detail: full description with expanded blank nodes */}
          {path.length >= 1 && (
            <div className="mt-4 pt-4 border-t space-y-2">
              <h4 className="text-sm font-medium">{t('search:kg.resourceDetail', 'Resource detail')}</h4>
              {resourceLoadFailed ? (
                <div className="text-sm text-destructive">{t('search:kg.resourceLoadFailed')}</div>
              ) : resourceDescription == null ? (
                <LoadingSkeleton label={t('search:kg.resourceLoading')}>
                  <DialogSkeleton rows={3} className="space-y-2" />
                </LoadingSkeleton>
              ) : resourceDescription.triples.length === 0 ? (
                <div className="text-sm text-muted-foreground">{t('search:kg.noTriples')}</div>
              ) : (
                <div className="space-y-2 text-xs">
                  {resourceDescription.triples.map((trip, idx) => (
                    <div key={idx} className="space-y-1">
                      <div className="flex flex-wrap gap-x-2 gap-y-0.5 items-baseline">
                        <span className="font-medium text-muted-foreground">{shortPredicate(trip.predicate)}</span>
                        {trip.objectType === 'bnode' && trip.expanded && trip.expanded.length > 0 ? (
                          <span className="text-muted-foreground">{t('search:kg.blankNodeExpanded')}</span>
                        ) : (
                          <span title={trip.object} className="truncate max-w-[280px]">{trip.object}</span>
                        )}
                      </div>
                      {trip.objectType === 'bnode' && trip.expanded && trip.expanded.length > 0 && (
                        <div className="ml-4 pl-3 border-l-2 border-muted space-y-1 py-1">
                          {trip.expanded.map((sub, j) => (
                            <div key={j} className="flex flex-wrap gap-x-2 gap-y-0.5 items-baseline">
                              <span className="font-medium text-muted-foreground">{shortPredicate(sub.predicate)}</span>
                              <span title={sub.object} className="truncate max-w-[240px]">{sub.object}</span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* SPARQL Query Section - Full Width */}
      <Card className="lg:col-span-2">
        <CardHeader>
          <div className="flex items-center justify-between gap-2">
            <div>
              <CardTitle>{t('search:kg.sparql')}</CardTitle>
              <CardDescription>{t('search:kg.sparqlDesc')}</CardDescription>
            </div>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" size="sm">{t('search:kg.examples')}</Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-[420px] max-w-[80vw]">
                <DropdownMenuItem onClick={() => setSparql('SELECT ?resource WHERE { ?resource ?p ?o . FILTER(REGEX(STR(?resource), "^urn:ontos")) }')}>{t('search:kg.resourcesInNamespace')}</DropdownMenuItem>
                <DropdownMenuItem onClick={() => setSparql('SELECT ?s ?label WHERE { ?s <http://www.w3.org/2000/01/rdf-schema#label> ?label } LIMIT 50')}>{t('search:kg.resourcesWithLabel')}</DropdownMenuItem>
                <DropdownMenuItem onClick={() => setSparql('SELECT ?s ?type WHERE { ?s a ?type } LIMIT 100')}>{t('search:kg.subjectsAndTypes')}</DropdownMenuItem>
                <DropdownMenuItem onClick={() => setSparql('SELECT ?p (COUNT(*) AS ?count) WHERE { ?s ?p ?o } GROUP BY ?p ORDER BY DESC(?count) LIMIT 25')}>{t('search:kg.topPredicates')}</DropdownMenuItem>
                <DropdownMenuItem onClick={() => setSparql('SELECT ?o (COUNT(*) AS ?count) WHERE { ?s <http://www.w3.org/2000/01/rdf-schema#seeAlso> ?o } GROUP BY ?o ORDER BY DESC(?count) LIMIT 25')}>{t('search:kg.mostLinkedSeeAlso')}</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <Textarea
            ref={sparqlTextareaRef}
            value={sparql}
            onChange={(e) => {
              setSparql(e.target.value);
              resizeSparqlTextarea();
            }}
            className="min-h-[4rem] max-h-[50vh] overflow-y-auto resize-none"
          />
          <Button onClick={runSparql}>{t('search:kg.runSparql')}</Button>
          <div className="space-y-1 text-sm">
            {sparqlRows.map((row, idx) => (
              <pre key={idx} className="bg-muted p-2 rounded-md overflow-auto whitespace-pre-wrap">{JSON.stringify(row, null, 2)}</pre>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}