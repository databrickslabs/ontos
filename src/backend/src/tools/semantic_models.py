"""
Semantic Models tools for LLM.

Tools for searching glossary terms and managing semantic links.
"""

from typing import Any, Dict, Optional
from starlette.concurrency import run_in_threadpool
from src.common.features import FeatureAccessLevel
from src.tools import read_access
from src.tools import visibility as vis

from src.common.logging import get_logger
from src.tools.base import BaseTool, ToolContext, ToolResult, tool_failure

logger = get_logger(__name__)


class SearchGlossaryTermsTool(BaseTool):
    """Search the knowledge graph for business concepts, terms, and definitions."""
    
    name = "search_glossary_terms"
    alternative_scopes = ("search:read",)  # #1871
    category = "semantic"
    description = "Search the knowledge graph for business concepts, terms, and definitions from ontologies and taxonomies."
    parameters = {
        "term": {
            "type": "string",
            "description": "Business term or concept to search for (e.g., 'Customer', 'Sales', 'Transaction', 'Revenue')"
        },
        "domain": {
            "type": "string",
            "description": "Optional taxonomy/domain filter"
        }
    }
    required_params = ["term"]
    required_scope = "semantic:read"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)
    
    async def execute(
        self,
        ctx: ToolContext,
        term: str,
        domain: Optional[str] = None
    ) -> ToolResult:
        """Search for business terms/concepts in the knowledge graph."""
        logger.info(f"[search_glossary_terms] Starting - term='{term}', domain={domain}")
        
        if not ctx.semantic_models_manager:
            logger.warning(f"[search_glossary_terms] FAILED: semantic_models_manager is None")
            return ToolResult(
                success=False,
                error="Knowledge graph not available",
                data={"terms": []}
            )
        
        try:
            # Search concepts in the semantic models / knowledge graph
            # Results are ConceptSearchResult with nested 'concept' (OntologyConcept)
            results = ctx.semantic_models_manager.search_ontology_concepts(term, limit=20)
            # The graph also holds product and contract nodes (labelled with
            # their names): leave out the ones the caller can't read.
            dropped = [r.concept.iri for r in results
                       if read_access.iri_is_unreadable(ctx, r.concept.iri)]
            results = [r for r in results
                       if not read_access.iri_is_unreadable(ctx, r.concept.iri)]
            
            terms = []
            for result in results:
                # result.concept is OntologyConcept with: iri, label, comment, source_context, etc.
                concept = result.concept
                terms.append({
                    "iri": concept.iri,
                    "name": concept.label or concept.iri.split('#')[-1].split('/')[-1],
                    "definition": concept.comment,
                    "taxonomy": concept.source_context,
                    "relevance_score": result.relevance_score,
                    "match_type": result.match_type
                })
            
            logger.info(f"[search_glossary_terms] SUCCESS: Found {len(results)} matching terms")
            return read_access.denied(ctx, self.name, ToolResult(
                success=True,
                data={
                    "terms": terms[:15],
                    "total_found": len(results),
                    "source": "knowledge_graph"
                }
            ), dropped)
            
        except Exception as e:
            return ToolResult(
                success=False,
                **tool_failure("search_glossary_terms", e),
                data={"terms": []}
            )


class AddSemanticLinkTool(BaseTool):
    """Link a data product or contract to a business term/concept from the knowledge graph."""
    
    name = "add_semantic_link"
    category = "semantic"
    description = "Link a data product or contract to a business term/concept from the knowledge graph. Use search_glossary_terms first to find the concept IRI."
    parameters = {
        "entity_type": {
            "type": "string",
            "description": "Type of entity to link",
            "enum": ["data_product", "data_contract"]
        },
        "entity_id": {
            "type": "string",
            "description": "ID of the entity to link"
        },
        "concept_iri": {
            "type": "string",
            "description": "IRI of the concept from the knowledge graph (from search_glossary_terms results)"
        },
        "concept_label": {
            "type": "string",
            "description": "Human-readable label for the concept"
        },
        "relationship_type": {
            "type": "string",
            "description": "Type of relationship (e.g., 'relatedTo', 'hasDomain', 'hasBusinessTerm')",
            "default": "relatedTo"
        }
    }
    required_params = ["entity_type", "entity_id", "concept_iri", "concept_label"]
    required_scope = "semantic:write"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_WRITE)
    
    async def execute(
        self,
        ctx: ToolContext,
        entity_type: str,
        entity_id: str,
        concept_iri: str,
        concept_label: str,
        relationship_type: str = "relatedTo"
    ) -> ToolResult:
        """Add a semantic link from an entity to a knowledge graph concept."""
        logger.info(f"[add_semantic_link] Starting - entity_type={entity_type}, entity_id={entity_id}, concept_iri={concept_iri}")

        # An entity of a product or contract the caller can't read is answered
        # like a missing one, before its existing links are looked at.
        refusal = read_access.unreadable_target(
            ctx, self.name, entity_type, entity_id,
            f"{entity_type} '{entity_id}' not found",
        )
        if refusal:
            return refusal
        
        try:
            from src.controller.semantic_links_manager import SemanticLinksManager
            from src.models.semantic_links import EntitySemanticLinkCreate
            
            # Create manager instance
            manager = SemanticLinksManager(
                db=ctx.db,
                semantic_models_manager=ctx.semantic_models_manager
            )
            
            # Check if link already exists
            existing_links = manager.list_for_entity(entity_id=entity_id, entity_type=entity_type)
            for link in existing_links:
                if link.iri == concept_iri:
                    return ToolResult(
                        success=True,
                        data={
                            "success": True,
                            "message": f"Semantic link to '{concept_label}' already exists for this {entity_type}",
                            "link_id": link.id,
                            "already_linked": True
                        }
                    )
            
            # Create the link
            link_data = EntitySemanticLinkCreate(
                entity_type=entity_type,
                entity_id=entity_id,
                iri=concept_iri,
                label=concept_label,
                relationship_type=relationship_type
            )
            
            created = manager.add(link_data, created_by="llm-assistant")
            ctx.db.commit()
            
            logger.info(f"[add_semantic_link] SUCCESS: Linked {entity_type} {entity_id} to concept '{concept_label}'")
            return ToolResult(
                success=True,
                data={
                    "success": True,
                    "message": f"Linked {entity_type} to business term '{concept_label}'",
                    "link_id": created.id,
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "concept_iri": concept_iri,
                    "concept_label": concept_label,
                    "relationship_type": relationship_type
                }
            )
            
        except Exception as e:
            return ToolResult(success=False, **tool_failure("add_semantic_link", e))


class ListSemanticLinksTool(BaseTool):
    """List semantic links (business term associations) for a data product or contract."""
    
    name = "list_semantic_links"
    category = "semantic"
    description = (
        "List semantic links (business term associations) for a data product or contract. "
        + vis.VISIBILITY_DESCRIPTION
    )
    parameters = {
        "entity_type": {
            "type": "string",
            "description": "Type of entity",
            "enum": ["data_product", "data_contract"]
        },
        "entity_id": {
            "type": "string",
            "description": "ID of the entity"
        },
        "visibility": vis.VISIBILITY_PARAM,
    }
    required_params = ["entity_type", "entity_id"]
    required_scope = "semantic:read"
    # Same level as GET /semantic-links/entity/... and /by-iri.
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)
    
    async def execute(
        self,
        ctx: ToolContext,
        entity_type: str,
        entity_id: str,
        visibility: Optional[str] = None,
    ) -> ToolResult:
        """List semantic links for an entity."""
        logger.info(f"[list_semantic_links] Starting - entity_type={entity_type}, entity_id={entity_id}")
        
        try:
            from src.controller.semantic_links_manager import SemanticLinksManager
            
            # Create manager instance
            manager = SemanticLinksManager(
                db=ctx.db,
                semantic_models_manager=ctx.semantic_models_manager
            )
            
            applied = vis.applied_visibility(ctx, visibility)
            if applied is None:
                return vis.invalid_visibility(visibility, links=[])
            # An entity the caller can't read, or outside the visibility, is
            # answered like a missing one (no links).
            unreadable = read_access.entity_is_unreadable(ctx, entity_type, entity_id)
            outside = unreadable or vis.entity_is_hidden(
                ctx, entity_type, entity_id, visibility=applied
            )
            links = (
                [] if outside
                else manager.list_for_entity(entity_id=entity_id, entity_type=entity_type)
            )
            
            link_list = []
            for link in links:
                link_list.append({
                    "id": link.id,
                    "iri": link.iri,
                    "label": link.label,
                    # EntitySemanticLink has neither field: reading them raised, so
                    # any entity with a link answered the generic tool failure.
                    "relationship_type": getattr(link, "relationship_type", None),
                    "created_at": (
                        link.created_at.isoformat()
                        if getattr(link, "created_at", None) else None
                    ),
                })
            
            logger.info(f"[list_semantic_links] SUCCESS: Found {len(link_list)} links for {entity_type} {entity_id}")
            result = ToolResult(
                success=True,
                data={
                    "links": link_list,
                    "total_found": len(link_list),
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "visibility": applied,
                }
            )
            return read_access.denied(ctx, self.name, result, [entity_id] if unreadable else [])
            
        except Exception as e:
            return ToolResult(
                success=False,
                **tool_failure("list_semantic_links", e),
                data={"links": []}
            )


class RemoveSemanticLinkTool(BaseTool):
    """Remove a semantic link from a data product or contract."""
    
    name = "remove_semantic_link"
    category = "semantic"
    description = "Remove a semantic link from a data product or contract. Use list_semantic_links first to find the link ID."
    parameters = {
        "link_id": {
            "type": "string",
            "description": "ID of the semantic link to remove (from list_semantic_links)"
        }
    }
    required_params = ["link_id"]
    required_scope = "semantic:write"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_WRITE)
    
    async def execute(
        self,
        ctx: ToolContext,
        link_id: str
    ) -> ToolResult:
        """Remove a semantic link."""
        logger.info(f"[remove_semantic_link] Starting - link_id={link_id}")
        
        try:
            from src.controller.semantic_links_manager import SemanticLinksManager
            
            # Create manager instance
            manager = SemanticLinksManager(
                db=ctx.db,
                semantic_models_manager=ctx.semantic_models_manager
            )
            
            # A link of a product or contract the caller can't read is answered
            # like a missing link, and nothing is removed.
            try:
                import uuid as _uuid

                from src.db_models.semantic_links import EntitySemanticLinkDb
                link_row = ctx.db.get(EntitySemanticLinkDb, _uuid.UUID(str(link_id)))
            except (ValueError, AttributeError):
                link_row = None
            if link_row is not None:
                refusal = read_access.unreadable_target(
                    ctx, self.name, link_row.entity_type, link_row.entity_id,
                    f"Semantic link '{link_id}' not found",
                )
                if refusal:
                    return refusal

            # Remove the link
            success = manager.remove(link_id, removed_by="llm-assistant")
            
            if not success:
                return ToolResult(
                    success=False,
                    error=f"Semantic link '{link_id}' not found"
                )
            
            ctx.db.commit()
            
            logger.info(f"[remove_semantic_link] SUCCESS: Removed link {link_id}")
            return ToolResult(
                success=True,
                data={
                    "success": True,
                    "message": "Semantic link removed successfully",
                    "link_id": link_id
                }
            )
            
        except Exception as e:
            return ToolResult(success=False, **tool_failure("remove_semantic_link", e))


class FindEntitiesByConceptTool(BaseTool):
    """Find all entities (data products, contracts, etc.) linked to a semantic concept."""
    
    name = "find_entities_by_concept"
    category = "semantic"
    description = (
        "Given a concept IRI from the knowledge graph, find all data products, contracts, "
        "and other entities that are semantically linked to it. Use search_glossary_terms "
        "first to find the concept IRI. For data products and contracts: "
        + vis.VISIBILITY_DESCRIPTION
    )
    parameters = {
        "concept_iri": {
            "type": "string",
            "description": "IRI of the concept from the knowledge graph (from search_glossary_terms results)"
        },
        "visibility": vis.VISIBILITY_PARAM,
    }
    required_params = ["concept_iri"]
    required_scope = "semantic:read"
    # Same level as GET /semantic-links/entity/... and /by-iri.
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)
    
    async def execute(
        self,
        ctx: ToolContext,
        concept_iri: str,
        visibility: Optional[str] = None,
    ) -> ToolResult:
        """Find all entities linked to a concept IRI."""
        logger.info(f"[find_entities_by_concept] Starting - concept_iri={concept_iri}")
        
        try:
            from src.controller.semantic_links_manager import SemanticLinksManager
            
            # Create manager instance
            manager = SemanticLinksManager(
                db=ctx.db,
                semantic_models_manager=ctx.semantic_models_manager
            )
            
            # Get all entities linked to this concept (explicit + inferred)
            applied = vis.applied_visibility(ctx, visibility)
            if applied is None:
                return vis.invalid_visibility(visibility, entities=[])
            links = manager.list_for_iri(iri=concept_iri)
            # Products and contracts (and their schemas and properties) the
            # caller can't read, or outside the visibility, are left out.
            dropped = [link.entity_id for link in links
                       if read_access.entity_is_unreadable(ctx, link.entity_type, link.entity_id)]
            
            entities = []
            for link in links:
                if vis.entity_is_hidden(ctx, link.entity_type, link.entity_id,
                                        visibility=applied):
                    continue
                entities.append({
                    "entity_type": link.entity_type,
                    "entity_id": link.entity_id,
                    "label": link.label,
                    "link_id": link.id,
                    "is_inferred": link.id.startswith("inferred:") if link.id else False
                })
            
            vis.annotate(ctx, entities, type_key="entity_type", id_key="entity_id")
            logger.info(f"[find_entities_by_concept] SUCCESS: Found {len(entities)} entities linked to concept")
            result = ToolResult(
                success=True,
                data={
                    "entities": entities,
                    "total_found": len(entities),
                    "concept_iri": concept_iri,
                    "visibility": applied,
                }
            )
            return read_access.denied(ctx, self.name, result, dropped)
            
        except Exception as e:
            return ToolResult(
                success=False,
                **tool_failure("find_entities_by_concept", e),
                data={"entities": []}
            )


class ExecuteSparqlQueryTool(BaseTool):
    """Execute SPARQL queries against the semantic model graph."""
    
    name = "execute_sparql_query"
    category = "semantic"
    description = "Execute SPARQL queries against the semantic model graph with safety validation. Only SELECT, ASK, DESCRIBE, and CONSTRUCT queries are allowed."
    parameters = {
        "sparql": {
            "type": "string",
            "description": "SPARQL query to execute (SELECT, ASK, DESCRIBE, CONSTRUCT only)"
        },
        "max_results": {
            "type": "integer",
            "description": "Maximum number of results to return (default: 100, max: 1000)"
        },
        "timeout_seconds": {
            "type": "integer",
            "description": "Query timeout in seconds (default: 30, max: 60)"
        }
    }
    required_params = ["sparql"]
    required_scope = "sparql:query"
    # Admins only: the graph holds every product and contract, readable or
    # not. Same feature as POST /api/semantic-models/query (Read/Write), one
    # level up.
    required_permission = ("semantic-models", FeatureAccessLevel.ADMIN)
    
    async def execute(
        self,
        ctx: ToolContext,
        sparql: str,
        max_results: int = 100,
        timeout_seconds: int = 30
    ) -> ToolResult:
        """Execute a SPARQL query."""
        logger.info(f"[execute_sparql_query] Starting - query length={len(sparql)}")
        
        if not ctx.semantic_models_manager:
            logger.warning("[execute_sparql_query] FAILED: semantic_models_manager is None")
            return ToolResult(
                success=False,
                error="Semantic models not available",
                data={"results": []}
            )
        
        # Enforce limits
        max_results = min(max_results, 1000)
        timeout_seconds = min(timeout_seconds, 60)
        
        try:
            import time
            start_time = time.time()
            
            # Execute query using existing validated query method
            results = ctx.semantic_models_manager.query(
                sparql,
                max_results=max_results,
                timeout_seconds=timeout_seconds
            )
            
            query_time_ms = int((time.time() - start_time) * 1000)
            
            logger.info(f"[execute_sparql_query] SUCCESS: {len(results)} results in {query_time_ms}ms")
            return ToolResult(
                success=True,
                data={
                    "results": results,
                    "count": len(results),
                    "query_time_ms": query_time_ms,
                    "truncated": len(results) >= max_results
                }
            )
            
        except ValueError as e:
            # Validation errors from SPARQLQueryValidator
            logger.warning(f"[execute_sparql_query] VALIDATION FAILED: {e}")
            return ToolResult(
                success=False,
                error=str(e),
                error_code=getattr(e, "code", None) or None,
                data={"results": []}
            )
        except Exception as e:
            return ToolResult(
                success=False,
                **tool_failure("execute_sparql_query", e),
                data={"results": []}
            )


class GetConceptHierarchyTool(BaseTool):
    """Navigate concept hierarchies to find parent, child, and sibling relationships."""
    
    name = "get_concept_hierarchy"
    category = "semantic"
    description = "Get hierarchical relationships for a concept including ancestors, descendants, and siblings. Use search_glossary_terms first to find the concept IRI."
    parameters = {
        "concept_iri": {
            "type": "string",
            "description": "IRI of the concept to explore (e.g., 'http://ontos.app/terms#Customer')"
        }
    }
    required_params = ["concept_iri"]
    required_scope = "semantic:read"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)
    
    async def execute(
        self,
        ctx: ToolContext,
        concept_iri: str
    ) -> ToolResult:
        """Get concept hierarchy."""
        logger.info(f"[get_concept_hierarchy] Starting - concept_iri={concept_iri}")
        
        if not ctx.semantic_models_manager:
            logger.warning("[get_concept_hierarchy] FAILED: semantic_models_manager is None")
            return ToolResult(
                success=False,
                error="Semantic models not available"
            )
        
        try:
            # A product or contract node the caller can't read is answered like
            # a missing concept, and such nodes are left out of the hierarchy.
            unreadable = read_access.iri_is_unreadable(ctx, concept_iri)
            hierarchy = (
                None if unreadable
                else ctx.semantic_models_manager.get_concept_hierarchy(concept_iri)
            )
            
            if not hierarchy:
                result = ToolResult(
                    success=False,
                    error=f"Concept not found: {concept_iri}"
                )
                return read_access.denied(ctx, self.name, result,
                                          [concept_iri] if unreadable else [])

            def _visible(concepts):
                return [c for c in concepts if not read_access.iri_is_unreadable(ctx, c.iri)]

            dropped = [
                c.iri
                for c in (*hierarchy.ancestors, *hierarchy.descendants, *hierarchy.siblings)
                if read_access.iri_is_unreadable(ctx, c.iri)
            ]
            
            # Format the response
            result = {
                "concept": {
                    "iri": hierarchy.concept.iri,
                    "label": hierarchy.concept.label,
                    "comment": hierarchy.concept.comment,
                    "concept_type": hierarchy.concept.concept_type,
                    "source_context": hierarchy.concept.source_context
                },
                "ancestors": [
                    {
                        "iri": a.iri,
                        "label": a.label,
                        "concept_type": a.concept_type
                    }
                    for a in _visible(hierarchy.ancestors)
                ],
                "descendants": [
                    {
                        "iri": d.iri,
                        "label": d.label,
                        "concept_type": d.concept_type
                    }
                    for d in _visible(hierarchy.descendants)
                ],
                "siblings": [
                    {
                        "iri": s.iri,
                        "label": s.label,
                        "concept_type": s.concept_type
                    }
                    for s in _visible(hierarchy.siblings)
                ]
            }
            
            logger.info(f"[get_concept_hierarchy] SUCCESS: {len(hierarchy.ancestors)} ancestors, {len(hierarchy.descendants)} descendants, {len(hierarchy.siblings)} siblings")
            return read_access.denied(ctx, self.name, ToolResult(success=True, data=result),
                                      dropped)
            
        except Exception as e:
            return ToolResult(success=False, **tool_failure("get_concept_hierarchy", e))


class GetConceptNeighborsTool(BaseTool):
    """Discover related concepts through RDF graph relationships."""
    
    name = "get_concept_neighbors"
    category = "semantic"
    description = "Get neighboring concepts and properties connected to a concept via RDF predicates. Shows incoming and outgoing relationships."
    parameters = {
        "concept_iri": {
            "type": "string",
            "description": "IRI of the concept to explore"
        },
        "max_neighbors": {
            "type": "integer",
            "description": "Maximum number of neighbors to return (default: 50, max: 200)"
        }
    }
    required_params = ["concept_iri"]
    required_scope = "semantic:read"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)
    
    async def execute(
        self,
        ctx: ToolContext,
        concept_iri: str,
        max_neighbors: int = 50
    ) -> ToolResult:
        """Get concept neighbors."""
        logger.info(f"[get_concept_neighbors] Starting - concept_iri={concept_iri}")
        
        if not ctx.semantic_models_manager:
            logger.warning("[get_concept_neighbors] FAILED: semantic_models_manager is None")
            return ToolResult(
                success=False,
                error="Semantic models not available"
            )
        
        # Enforce limit
        max_neighbors = min(max_neighbors, 200)
        
        try:
            # A product or contract node the caller can't read is answered like
            # an unknown IRI (no neighbors), and such nodes are left out of the
            # neighbors of any other node.
            unreadable = read_access.iri_is_unreadable(ctx, concept_iri)
            neighbors = (
                [] if unreadable
                else ctx.semantic_models_manager.neighbors(concept_iri, limit=max_neighbors)
            )
            dropped = [concept_iri] if unreadable else []
            
            # Separate into outgoing and incoming
            outgoing = []
            incoming = []
            
            for n in neighbors:
                node = n.get("stepIri") or n.get("display")
                if read_access.iri_is_unreadable(ctx, node):
                    dropped.append(str(node))
                    continue
                neighbor_info = {
                    "predicate": n.get("predicate"),
                    "display": n.get("display"),
                    "display_type": n.get("displayType"),
                    "step_iri": n.get("stepIri"),
                    "is_resource": n.get("stepIsResource", False)
                }
                
                if n.get("direction") == "outgoing":
                    outgoing.append(neighbor_info)
                elif n.get("direction") == "incoming":
                    incoming.append(neighbor_info)
            
            logger.info(f"[get_concept_neighbors] SUCCESS: {len(outgoing)} outgoing, {len(incoming)} incoming")
            return read_access.denied(ctx, self.name, ToolResult(
                success=True,
                data={
                    "concept_iri": concept_iri,
                    "outgoing": outgoing,
                    "incoming": incoming,
                    "total_outgoing": len(outgoing),
                    "total_incoming": len(incoming)
                }
            ), dropped)
            
        except Exception as e:
            return ToolResult(
                success=False,
                **tool_failure("get_concept_neighbors", e),
                data={"outgoing": [], "incoming": []}
            )



class LintOntologyTool(BaseTool):
    """Run the structural quality checks (lint) on a semantic model; read-only."""

    name = "lint_ontology"
    category = "semantic"
    description = (
        "Check a semantic model (collection) for structural defects without a reasoner: "
        "missing labels or comments, properties with a missing or unknown domain or range, "
        "subclass cycles, unconnected classes, invalid XSD datatypes, contradictory property "
        "characteristics, disjointness traps and duplicate labels. Returns findings with a "
        "rule id, severity, IRI, message and suggested fix. Read-only: it changes nothing and "
        "never blocks a save. Imported industry and standard vocabularies are skipped unless "
        "include_third_party is set, and one over 100,000 triples is not checked at all "
        "(skipped_too_large); dismissed findings are left out unless include_dismissed "
        "is set. Use it to check your own output before you propose it."
    )
    parameters = {
        "collection_iri": {
            "type": "string",
            "description": (
                "IRI of the collection / semantic model to check (the 'iri' of a collection). "
                "Omit to check every collection a person created, uploaded or generated "
                "(the ontology generator saves into a custom collection); other imported "
                "sources count as third party."
            ),
        },
        "min_severity": {
            "type": "string",
            "enum": ["info", "warning", "error"],
            "description": "Only findings of this severity or worse (default: info = all).",
        },
        "include_third_party": {
            "type": "boolean",
            "description": "Also check imported industry and standard vocabularies (noisy).",
        },
        "include_dismissed": {
            "type": "boolean",
            "description": "Also return the findings a person dismissed.",
        },
        "limit": {
            "type": "integer",
            "description": "Maximum number of findings returned (default 100, max 500).",
        },
    }
    required_params: list = []
    required_scope = "semantic:read"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)

    async def execute(
        self,
        ctx: ToolContext,
        collection_iri: Optional[str] = None,
        min_severity: str = "info",
        include_third_party: bool = False,
        include_dismissed: bool = False,
        limit: int = 100,
    ) -> ToolResult:
        """Return the lint findings of one collection, or of every authored one."""
        manager = ctx.semantic_models_manager
        if not manager:
            return ToolResult(success=False, error="Semantic models not available")
        from src.controller.ontology_lint import SEVERITIES

        if min_severity not in SEVERITIES:
            return ToolResult(
                success=False,
                error=(f"Unknown min_severity '{min_severity}'. "
                       f"Use one of: {', '.join(SEVERITIES)}."),
                error_code="invalid_min_severity",
            )
        limit = max(1, min(int(limit or 100), 500))
        keep = set(SEVERITIES[: SEVERITIES.index(min_severity) + 1])
        def lint() -> ToolResult:
            # Blocking (database reads, then seconds of CPU on a big model): it
            # runs on a worker thread. Without a collection, the collections,
            # the models and the IRIs every model declares are read once.
            if collection_iri:
                results = [(collection_iri, manager.lint_collection(
                    collection_iri, include_third_party=include_third_party,
                    include_dismissed=include_dismissed,
                ))]
            else:
                results = manager.lint_collections(
                    include_third_party=include_third_party,
                    include_dismissed=include_dismissed,
                )
            findings: list = []
            checked: list = []
            skipped: list = []
            too_large: list = []
            dropped: list = []
            # Only open findings count, as in the REST summary: accepted and
            # dismissed ones are listed with their state but not counted.
            totals = {"error": 0, "warning": 0, "info": 0}
            for iri, result in results:
                if result is None:
                    if collection_iri:
                        return ToolResult(
                            success=False, error=f"Collection not found: {collection_iri}",
                            error_code="collection_not_found",
                        )
                    continue
                if result["too_large"]:
                    too_large.append({"collection_iri": iri, "triples": result["triples"],
                                      "max_triples": result["max_triples"]})
                    continue
                if result["excluded"]:
                    skipped.append(iri)
                    continue
                checked.append(iri)
                for finding in result["findings"]:
                    if finding["severity"] not in keep:
                        continue
                    if read_access.iri_is_unreadable(ctx, finding["iri"]):
                        dropped.append(finding["iri"])
                        continue
                    if finding["state"] == "open":
                        totals[finding["severity"]] += 1
                    findings.append({"collection_iri": iri, **finding})
            findings.sort(key=lambda f: (SEVERITIES.index(f["severity"]), f["collection_iri"],
                                         f["rule_id"], f["iri"]))
            return read_access.denied(ctx, self.name, ToolResult(
                success=True,
                data={
                    "findings": findings[:limit],
                    "total_findings": len(findings),
                    "truncated": len(findings) > limit,
                    "by_severity": totals,
                    "collections_checked": checked,
                    "skipped_third_party": skipped,
                    "skipped_too_large": too_large,
                },
            ), dropped)

        try:
            return await run_in_threadpool(lint)
        except Exception as e:
            return ToolResult(success=False, **tool_failure("lint_ontology", e))


ALIGNMENT_SUGGESTIONS_DEFAULT = 10
ALIGNMENT_SUGGESTIONS_MAX = 25


class ListConceptAlignmentSuggestionsTool(BaseTool):
    """Suggested alignments of a concept to concepts of other collections and bundled ontologies."""

    name = "list_concept_alignment_suggestions"
    category = "semantic"
    description = (
        "List suggested alignments of a concept to concepts in other collections and the bundled "
        "industry ontologies: the proposed SKOS link (exactMatch, closeMatch or broadMatch), a "
        "score over the signals that apply (label, synonym, parent, definition, embedding), the "
        "evidence_coverage of that score and any same-name-different-meaning demotion. Read-only: "
        "nothing is linked until a person accepts a suggestion in the app."
    )
    parameters = {
        "concept_iri": {
            "type": "string",
            "description": "IRI of the concept to find alignments for",
        },
        "max_suggestions": {
            "type": "integer",
            "description": "Maximum number of suggestions (default: 10, max: 25)",
        },
    }
    required_params = ["concept_iri"]
    required_scope = "semantic:read"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)

    async def execute(
        self,
        ctx: ToolContext,
        concept_iri: str,
        max_suggestions: Any = ALIGNMENT_SUGGESTIONS_DEFAULT,
    ) -> ToolResult:
        if not ctx.semantic_models_manager:
            return ToolResult(success=False, error="Semantic models not available",
                              data={"suggestions": []})
        # The manager is synchronous (profile build, SQL and the embedding call to the serving
        # endpoint): keep it off the event loop, as the REST routes do.
        try:
            return await run_in_threadpool(self._suggest, ctx, concept_iri, max_suggestions)
        except Exception as e:
            return ToolResult(
                success=False, **tool_failure("list_concept_alignment_suggestions", e),
                data={"suggestions": []})

    @staticmethod
    def _limit(max_suggestions: Any) -> int:
        """1..ALIGNMENT_SUGGESTIONS_MAX; a value that is not a number falls back to the default."""
        try:
            n = int(max_suggestions)
        except (TypeError, ValueError):
            n = ALIGNMENT_SUGGESTIONS_DEFAULT
        return max(1, min(n or ALIGNMENT_SUGGESTIONS_DEFAULT, ALIGNMENT_SUGGESTIONS_MAX))

    def _suggest(self, ctx: ToolContext, concept_iri: str, max_suggestions: Any) -> ToolResult:
        # A product or contract node the caller can't read is answered like an unknown concept.
        if read_access.iri_is_unreadable(ctx, concept_iri):
            return ToolResult(success=True, data={
                "concept_iri": concept_iri, "suggestions": [], "total_found": 0})
        from src.controller.concept_alignment_manager import (
            ALL_SUGGESTIONS, AlignmentError, ConceptAlignmentManager,
        )
        limit = self._limit(max_suggestions)
        manager = ConceptAlignmentManager(ctx.db, ctx.semantic_models_manager, ctx.search_manager)
        try:
            # Every scored suggestion (the engine scores the whole candidate pool anyway): the
            # unreadable targets are dropped first, then the list is cut to the limit.
            result = manager.suggest_for_concept(concept_iri, limit=ALL_SUGGESTIONS)
        except AlignmentError as e:
            return ToolResult(success=False, error=e.message, error_code=e.code,
                              data={"suggestions": []})
        readable = [
            s for s in result.suggestions if not read_access.iri_is_unreadable(ctx, s.target_iri)
        ][:limit]
        suggestions = [
            {
                "target_iri": s.target_iri,
                "target_label": s.target_label,
                "target_collection": s.target_collection,
                "target_origin": s.target_origin,
                "link_type": s.link_type,
                "score": s.score,
                "evidence_coverage": s.evidence_coverage,
                "low_evidence": s.low_evidence,
                "signals": [
                    {"name": g.name, "score": g.score, "informative": g.informative,
                     "detail": g.detail, "not_informative_reason": g.reason_code}
                    for g in s.signals
                ],
                "demotions": [d.code for d in s.demotions],
            }
            for s in readable
        ]
        return ToolResult(success=True, data={
            "concept_iri": concept_iri,
            "concept_label": result.concept_label,
            "suggestions": suggestions,
            "total_found": len(suggestions),
            "embedding_used": result.run.embedding_used,
            "rejected_count": result.rejected_count,
        })
