import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { create } from 'zustand';
import type {
  OntologyConcept,
  KnowledgeCollection,
  GroupedConcepts,
  TaxonomyStats,
} from '@/types/ontology';
import { useGlossaryPreferencesStore } from '@/stores/glossary-preferences-store';
import { useKnowledgeGraphStore } from '@/stores/knowledge-graph-store';
import { collectionSourceKey } from '@/lib/collection-source-key';
import { useConceptMode } from '@/components/concepts/mode-switch';

// Walk the collections tree (the API returns nested child_collections when
// hierarchical=true, so a child scheme with a parent is NOT at top level).
// Flatten it so every scheme — including nested children — contributes its
// source to the filter panel, even with 0 concepts.
function flattenCollectionsTree(colls: KnowledgeCollection[]): KnowledgeCollection[] {
  const out: KnowledgeCollection[] = [];
  const visit = (c: KnowledgeCollection) => {
    out.push(c);
    if (c.child_collections && c.child_collections.length > 0) {
      c.child_collections.forEach(visit);
    }
  };
  colls.forEach(visit);
  return out;
}

// Session-only (in-memory, NOT persisted) Explore toggle: include the built-in
// system ontologies (bundled Ontos / ODCS / Databricks ontologies, ...) in the
// concept listing. Default OFF so Explore shows the user's own schemes. Lives in
// a module-level store so it survives navigating to a concept and back, but
// resets on reload.
interface ExploreSessionState {
  showSystemSources: boolean;
  setShowSystemSources: (enabled: boolean) => void;
}

export const useExploreSessionStore = create<ExploreSessionState>((set) => ({
  showSystemSources: false,
  setShowSystemSources: (enabled) => set({ showSystemSources: enabled }),
}));

// Query string for the grouped endpoints. The backend excludes system sources
// unless include_system=true.
export function systemSourcesQuery(includeSystem: boolean): string {
  return includeSystem ? '?include_system=true' : '';
}

// ---------------------------------------------------------------------------
// use-explore-concepts — the SINGLE source of concept data for the unified
// Explore surface. Previously the fetch + filter/dedup memo was duplicated,
// byte-for-byte, in business-terms.tsx (List) and ontology-home.tsx (Graph).
// This hook lifts that logic up so List / Tree / Graph all read from ONE
// fetch and ONE `filteredConcepts` selection.
//
// Filtering is driven by the persistent `useGlossaryPreferencesStore`
// (hiddenSources / showProperties). Grouping is a display LENS handled inside
// the render engines; it does not change this set.
// ---------------------------------------------------------------------------

export interface UseExploreConceptsResult {
  isLoading: boolean;
  collections: KnowledgeCollection[];
  groupedConcepts: GroupedConcepts;
  groupedProperties: Record<string, OntologyConcept[]>;
  stats: TaxonomyStats | null;
  availableSources: string[];
  sourceConceptCounts: Record<string, number>;
  filteredConcepts: OntologyConcept[];
  /**
   * Object properties of the visible sources, whether or not the Properties
   * filter is on: the Graph view draws them as arrows between classes.
   */
  relationshipConcepts: OntologyConcept[];
  totalConcepts: number;
  totalProperties: number;
  refetch: () => Promise<void>;
  quietRefetch: () => Promise<void>;
}

export function useExploreConcepts(): UseExploreConceptsResult {
  const [isLoading, setIsLoading] = useState(true);
  const [collections, setCollections] = useState<KnowledgeCollection[]>([]);
  const [allGroupedConcepts, setGroupedConcepts] = useState<GroupedConcepts>({});
  const [allGroupedProperties, setGroupedProperties] = useState<Record<string, OntologyConcept[]>>({});
  // Names of built-in system sources, as reported by concepts-grouped.
  const [systemSources, setSystemSources] = useState<string[]>([]);
  const [stats, setStats] = useState<TaxonomyStats | null>(null);

  const showProperties = useGlossaryPreferencesStore((s) => s.showProperties);
  const hiddenSources = useGlossaryPreferencesStore((s) => s.hiddenSources);
  // The toggle is an Advanced-only control, so it only takes effect in L mode.
  // Switching to S hides system ontologies again (S has no control to turn
  // them off); the stored choice is kept and comes back on switching to L.
  const storeShowSystemSources = useExploreSessionStore((s) => s.showSystemSources);
  const [conceptMode] = useConceptMode();
  const showSystemSources = storeShowSystemSources && conceptMode === 'advanced';

  // System ontologies are fetched lazily: the first load skips them (smaller,
  // faster payload); the first time the toggle is switched on they are fetched
  // quietly, and from then on the toggle only filters client-side (like Show
  // Properties) instead of reloading the page. A ref, so the fetchers keep a
  // stable identity and toggling never re-runs the skeleton load.
  const includeSystemRef = useRef(false);

  const visibleGroups = useCallback(
    <T,>(groups: Record<string, T[]>): Record<string, T[]> => {
      if (showSystemSources || systemSources.length === 0) return groups;
      const hidden = new Set(systemSources);
      return Object.fromEntries(Object.entries(groups).filter(([source]) => !hidden.has(source)));
    },
    [showSystemSources, systemSources],
  );
  const groupedConcepts = useMemo(() => visibleGroups(allGroupedConcepts), [visibleGroups, allGroupedConcepts]);
  const groupedProperties = useMemo(() => visibleGroups(allGroupedProperties), [visibleGroups, allGroupedProperties]);

  // Extract unique source contexts (unaffected by filter — for the panel).
  // Include both concept-derived sources AND all editable collection sources
  // (flattened across the hierarchy), so empty schemes — including nested
  // child schemes — still appear as filter chips.
  const availableSources = useMemo(() => {
    const sources = new Set<string>();

    const allConcepts = Object.values(groupedConcepts).flat();
    const allProperties = Object.values(groupedProperties).flat();
    allConcepts.forEach((c) => { if (c.source_context) sources.add(c.source_context); });
    allProperties.forEach((p) => { if (p.source_context) sources.add(p.source_context); });

    // Add the source key of every editable collection (even if 0 concepts),
    // i.e. the key its concepts are grouped under, so a scheme with a fixed
    // group name (urn:demo -> "Demo Data") is listed once, not twice.
    // Flatten the hierarchy first so nested child schemes (which the API nests
    // under their parent, not at top level) also appear.
    flattenCollectionsTree(collections).forEach((collection) => {
      if (collection.is_editable) {
        sources.add(collectionSourceKey(collection));
      }
    });

    return Array.from(sources).sort();
  }, [groupedConcepts, groupedProperties, collections]);

  // Per-source concept counts (unaffected by filter/dedup — shows what each
  // source contains).
  const sourceConceptCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const [source, concepts] of Object.entries(groupedConcepts)) {
      counts[source] = (counts[source] || 0) + concepts.length;
    }
    for (const [source, props] of Object.entries(groupedProperties)) {
      counts[source] = (counts[source] || 0) + props.length;
    }
    return counts;
  }, [groupedConcepts, groupedProperties]);

  // Filter concepts: apply source filter FIRST, then deduplicate by IRI.
  // This prevents cross-source deduplication from hiding concepts when the
  // user selects only one of several sources that share the same IRIs.
  const filteredConcepts = useMemo(() => {
    const allConcepts = Object.values(groupedConcepts).flat();
    const allProperties = showProperties ? Object.values(groupedProperties).flat() : [];
    const all = [...allConcepts, ...allProperties];

    const sourceFiltered = hiddenSources.length === 0
      ? all
      : all.filter(item => !item.source_context || !hiddenSources.includes(item.source_context));

    const seenIris = new Set<string>();
    const combined: OntologyConcept[] = [];
    for (const item of sourceFiltered) {
      if (!showProperties && item.concept_type === 'property') continue;
      if (!seenIris.has(item.iri)) {
        seenIris.add(item.iri);
        combined.push(item);
      }
    }
    return combined;
  }, [groupedConcepts, groupedProperties, hiddenSources, showProperties]);

  const relationshipConcepts = useMemo(() => {
    const seenIris = new Set<string>();
    const result: OntologyConcept[] = [];
    for (const item of [...Object.values(groupedConcepts).flat(), ...Object.values(groupedProperties).flat()]) {
      if (item.concept_type !== 'property' || item.property_type !== 'object') continue;
      if (item.source_context && hiddenSources.includes(item.source_context)) continue;
      if (seenIris.has(item.iri)) continue;
      seenIris.add(item.iri);
      result.push(item);
    }
    return result;
  }, [groupedConcepts, groupedProperties, hiddenSources]);

  const fetchData = useCallback(async () => {
    setIsLoading(true);
    try {
      const [collectionsRes, conceptsRes, statsRes] = await Promise.all([
        fetch('/api/knowledge/collections?hierarchical=true'),
        fetch(`/api/semantic-models/concepts-grouped${systemSourcesQuery(includeSystemRef.current)}`),
        fetch('/api/semantic-models/stats'),
      ]);

      if (collectionsRes.ok) {
        const data = await collectionsRes.json();
        setCollections(data.collections || []);
      }
      if (conceptsRes.ok) {
        const data = await conceptsRes.json();
        setGroupedConcepts(data.grouped_concepts || {});
        setSystemSources(data.system_sources || []);
      }
      if (statsRes.ok) {
        const data = await statsRes.json();
        setStats(data.stats);
      }
    } catch (error) {
      console.error('Failed to fetch explore concepts:', error);
    } finally {
      setIsLoading(false);
    }
  }, []);

  // Quiet refetch: refreshes data without showing the skeleton loader. Used for
  // mutations (rename, delete) where the list should stay visible and just update
  // in place. Does the same three fetches as fetchData but skips setIsLoading calls.
  const quietRefetch = useCallback(async () => {
    try {
      const [collectionsRes, conceptsRes, statsRes] = await Promise.all([
        fetch('/api/knowledge/collections?hierarchical=true'),
        fetch(`/api/semantic-models/concepts-grouped${systemSourcesQuery(includeSystemRef.current)}`),
        fetch('/api/semantic-models/stats'),
      ]);

      if (collectionsRes.ok) {
        const data = await collectionsRes.json();
        setCollections(data.collections || []);
      }
      if (conceptsRes.ok) {
        const data = await conceptsRes.json();
        setGroupedConcepts(data.grouped_concepts || {});
        setSystemSources(data.system_sources || []);
      }
      if (statsRes.ok) {
        const data = await statsRes.json();
        setStats(data.stats);
      }
    } catch (error) {
      console.error('Failed to quietly refetch explore concepts:', error);
    }
  }, []);

  const fetchProperties = useCallback(async () => {
    try {
      const response = await fetch(`/api/semantic-models/properties-grouped${systemSourcesQuery(includeSystemRef.current)}`);
      if (!response.ok) throw new Error('Failed to fetch properties');
      const data = await response.json();

      const propsGrouped: Record<string, OntologyConcept[]> = {};
      for (const [source, props] of Object.entries(data.grouped_properties || {})) {
        propsGrouped[source] = (props as any[]).map((p: any) => ({
          ...p,
          properties: [],
          synonyms: [],
          examples: [],
        } as OntologyConcept));
      }
      setGroupedProperties(propsGrouped);
    } catch (err) {
      console.error('Failed to fetch properties:', err);
    }
  }, []);

  useEffect(() => {
    if (showProperties) {
      fetchProperties();
    } else {
      setGroupedProperties({});
    }
  }, [showProperties, fetchProperties]);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  // First switch-on of "Show system ontologies": fetch them once, quietly.
  useEffect(() => {
    if (!showSystemSources || includeSystemRef.current) return;
    includeSystemRef.current = true;
    quietRefetch();
    if (showProperties) fetchProperties();
  }, [showSystemSources, showProperties, quietRefetch, fetchProperties]);

  // Refetch when any view (this one or another — Settings/RDF Sources rebuild,
  // ontology generator save, concept/collection edits) bumps the global nonce.
  //
  // IMPORTANT (perf): this uses the QUIET refetch, and mutation handlers in this
  // view must bump the nonce INSTEAD OF calling refetch() directly — otherwise a
  // single create/edit/delete reloads everything TWICE (once from the direct
  // call, once from this effect), which back-to-back re-runs the expensive
  // concepts-grouped enumeration + two full list re-renders = the "freeze" after
  // an action. One bump = one quiet reload. The ref skips the initial mount so we
  // don't double-fetch on first load (fetchData already runs above).
  const knowledgeGraphRefreshNonce = useKnowledgeGraphStore((s) => s.refreshNonce);
  const lastHandledNonce = useRef(0);
  useEffect(() => {
    if (knowledgeGraphRefreshNonce > 0 && knowledgeGraphRefreshNonce !== lastHandledNonce.current) {
      lastHandledNonce.current = knowledgeGraphRefreshNonce;
      quietRefetch();
    }
  }, [knowledgeGraphRefreshNonce, quietRefetch]);

  const totalConcepts = stats?.total_concepts ?? Object.values(groupedConcepts).flat().length;
  const totalProperties = stats?.total_properties ?? Object.values(groupedProperties).flat().length;

  return {
    isLoading,
    collections,
    groupedConcepts,
    groupedProperties,
    stats,
    availableSources,
    sourceConceptCounts,
    filteredConcepts,
    relationshipConcepts,
    totalConcepts,
    totalProperties,
    refetch: fetchData,
    quietRefetch,
  };
}
