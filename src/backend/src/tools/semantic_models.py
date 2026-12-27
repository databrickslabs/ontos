"""
Semantic Models tools for LLM.

Tools for searching glossary terms and managing semantic links.
"""

from typing import Any, Dict, List, Optional
from src.common.features import FeatureAccessLevel
from src.tools import read_access
from src.tools import visibility as vis

from src.common.logging import get_logger
from src.tools.base import BaseTool, ToolContext, ToolResult, tool_failure

logger = get_logger(__name__)


GLOSSARY_DEFAULT_LIMIT = 15
GLOSSARY_MAX_LIMIT = 50
# Keys of a hit, in the order they are returned; ``fields`` picks among them.
GLOSSARY_HIT_FIELDS = (
    "iri", "name", "definition", "taxonomy", "relevance_score", "match_type",
    "synonyms", "status", "collection", "matched_on",
)
UNKNOWN_FIELDS_CODE = "unknown_fields"
TERM_NOT_FOUND_CODE = "glossary_term_not_found"


GLOSSARY_TERM_REF_LIMIT = 50
# Search window growth while unreadable graph nodes eat into the page.
GLOSSARY_MAX_WINDOW = 2000


def _as_list(fields: Any) -> Optional[List[str]]:
    """``fields`` as a list: a bare string is a one-item list, not its characters."""
    if isinstance(fields, str):
        return [fields]
    return fields


def _status_value(status: Any) -> Optional[str]:
    return getattr(status, "value", status) if status else None


def _matched_on(concept: Any, query: str) -> list:
    """Which parts of the term the query hit: label, synonym, definition or iri."""
    q = (query or "").lower()
    if not q:
        return []
    hits = []
    if (getattr(concept, "label", None) or "").lower().find(q) >= 0:
        hits.append("label")
    if any(q in str(s).lower() for s in (getattr(concept, "synonyms", None) or [])):
        hits.append("synonym")
    if q in (getattr(concept, "comment", None) or "").lower():
        hits.append("definition")
    if q in str(concept.iri).lower():
        hits.append("iri")
    return hits


class SearchGlossaryTermsTool(BaseTool):
    """Search the knowledge graph for business concepts, terms, and definitions."""
    
    name = "search_glossary_terms"
    alternative_scopes = ("search:read",)  # #1871
    category = "semantic"
    description = (
        "Search the knowledge graph for business concepts, terms, and definitions from "
        "ontologies and taxonomies. The query also matches synonyms (alternative labels), "
        "so an acronym finds the term it abbreviates. Each hit returns its synonyms, "
        "status, collection and what matched; use 'domain' to narrow to one collection, "
        "'limit' to bound the list, or fields=['name','synonyms'] for the compact shape. "
        "Call get_glossary_term with a hit's IRI to read the full term."
    )
    parameters = {
        "term": {
            "type": "string",
            "description": "Business term or concept to search for (e.g., 'Customer', 'Sales', 'Transaction', 'Revenue')"
        },
        "domain": {
            "type": "string",
            "description": "Optional collection (taxonomy/glossary) name to search in; "
                           "matches the 'collection' of a hit."
        },
        "limit": {
            "type": "integer",
            "description": f"Max terms to return (default: {GLOSSARY_DEFAULT_LIMIT}, "
                           f"max: {GLOSSARY_MAX_LIMIT})."
        },
        "fields": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional allowlist of hit keys to keep (e.g. ['name','synonyms']). "
                           "'iri' is always included.",
        },
    }
    required_params = ["term"]
    required_scope = "semantic:read"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)
    
    async def execute(
        self,
        ctx: ToolContext,
        term: str,
        domain: Optional[str] = None,
        limit: int = GLOSSARY_DEFAULT_LIMIT,
        fields: Optional[List[str]] = None,
    ) -> ToolResult:
        """Search for business terms/concepts in the knowledge graph."""
        fields = _as_list(fields)
        logger.info(
            "[search_glossary_terms] Starting - term=%r, domain=%r, limit=%r, fields=%r",
            term, domain, limit, fields,
        )
        
        if not ctx.semantic_models_manager:
            logger.warning(f"[search_glossary_terms] FAILED: semantic_models_manager is None")
            return ToolResult(
                success=False,
                error="Knowledge graph not available",
                data={"terms": []}
            )

        if fields:
            unknown = sorted(f for f in fields if f not in GLOSSARY_HIT_FIELDS)
            if unknown:
                return ToolResult(
                    success=False,
                    error=f"unknown fields: {unknown}. known: {sorted(GLOSSARY_HIT_FIELDS)}",
                    error_code=UNKNOWN_FIELDS_CODE,
                    data={"terms": [], "unknown_fields": unknown,
                          "known_fields": list(GLOSSARY_HIT_FIELDS)},
                )
        try:
            limit = max(1, min(int(limit), GLOSSARY_MAX_LIMIT))
        except (TypeError, ValueError):
            limit = GLOSSARY_DEFAULT_LIMIT
        
        try:
            # Search concepts in the semantic models / knowledge graph
            # Results are ConceptSearchResult with nested 'concept' (OntologyConcept)
            # The graph also holds product and contract nodes (labelled with
            # their names): leave out the ones the caller can't read. Widen the
            # window until `limit` readable hits are in, or the matches run out.
            window = limit * 2
            scope = {"taxonomy_name": domain} if domain else {}
            while True:
                results = ctx.semantic_models_manager.search_ontology_concepts(
                    term, limit=window, **scope
                )
                found = len(results)
                dropped = [r.concept.iri for r in results
                           if read_access.iri_is_unreadable(ctx, r.concept.iri)]
                if dropped:
                    results = [r for r in results
                               if not read_access.iri_is_unreadable(ctx, r.concept.iri)]
                if len(results) >= limit or found < window or window >= GLOSSARY_MAX_WINDOW:
                    break
                window = min(window * 4, GLOSSARY_MAX_WINDOW)

            terms = []
            for result in results[:limit]:
                # result.concept is OntologyConcept with: iri, label, comment, source_context, etc.
                concept = result.concept
                hit = {
                    "iri": concept.iri,
                    "name": concept.label or concept.iri.split('#')[-1].split('/')[-1],
                    "definition": concept.comment,
                    "taxonomy": concept.source_context,
                    "relevance_score": result.relevance_score,
                    "match_type": result.match_type,
                    "synonyms": list(getattr(concept, "synonyms", None) or []),
                    "status": _status_value(getattr(concept, "status", None)),
                    "collection": concept.source_context,
                    "matched_on": _matched_on(concept, term),
                }
                if fields:
                    keep = set(fields) | {"iri"}
                    hit = {k: v for k, v in hit.items() if k in keep}
                terms.append(hit)
            
            logger.info(f"[search_glossary_terms] SUCCESS: Found {len(results)} matching terms")
            return read_access.denied(ctx, self.name, ToolResult(
                success=True,
                data={
                    "terms": terms,
                    "total_found": len(results),
                    "returned": len(terms),
                    "limit": limit,
                    "source": "knowledge_graph"
                }
            ), dropped)
            
        except Exception as e:
            return ToolResult(
                success=False,
                **tool_failure("search_glossary_terms", e),
                data={"terms": []}
            )


class GetGlossaryTermTool(BaseTool):
    """Read one glossary term in full: definition, synonyms, relations, linked entities."""

    name = "get_glossary_term"
    alternative_scopes = ("search:read",)
    category = "semantic"
    description = (
        "Read one glossary term by IRI (from search_glossary_terms): label, definition, "
        "synonyms, status, version, broader/narrower/related terms and the assets, "
        "products and contracts linked to it that you may read. Each relation list holds "
        f"at most {GLOSSARY_TERM_REF_LIMIT} terms; 'truncated' is true when one was cut. "
        "Use fields=[...] to keep only some keys. "
        + vis.VISIBILITY_DESCRIPTION
    )
    parameters = {
        "iri": {
            "type": "string",
            "description": "IRI of the term (from search_glossary_terms results)",
        },
        "fields": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional allowlist of keys to keep (e.g. ['name','synonyms']). "
                           "'iri' is always included.",
        },
        "visibility": vis.VISIBILITY_PARAM,
    }
    required_params = ["iri"]
    required_scope = "semantic:read"
    required_permission = ("semantic-models", FeatureAccessLevel.READ_ONLY)

    TERM_FIELDS = (
        "iri", "name", "definition", "synonyms", "status", "version", "collection",
        "concept_type", "broader", "narrower", "related", "linked_entities", "truncated",
    )

    async def execute(
        self,
        ctx: ToolContext,
        iri: str,
        fields: Optional[List[str]] = None,
        visibility: Optional[str] = None,
    ) -> ToolResult:
        """Return one term with its relations and the linked entities the caller may read."""
        fields = _as_list(fields)
        logger.info("[get_glossary_term] Starting - iri=%r, fields=%r", iri, fields)

        if not ctx.semantic_models_manager:
            return ToolResult(success=False, error="Knowledge graph not available")
        if fields:
            unknown = sorted(f for f in fields if f not in self.TERM_FIELDS)
            if unknown:
                return ToolResult(
                    success=False,
                    error=f"unknown fields: {unknown}. known: {sorted(self.TERM_FIELDS)}",
                    error_code=UNKNOWN_FIELDS_CODE,
                    data={"unknown_fields": unknown, "known_fields": list(self.TERM_FIELDS)},
                )
        applied = vis.applied_visibility(ctx, visibility)
        if applied is None:
            return vis.invalid_visibility(visibility)

        try:
            manager = ctx.semantic_models_manager
            # A product or contract node the caller can't read is answered like
            # a missing term.
            def _hidden(node_iri: str) -> bool:
                """Unreadable, or a product/contract node outside the visibility."""
                if read_access.iri_is_unreadable(ctx, node_iri):
                    return True
                entity = read_access.graph_entity(node_iri)
                return entity is not None and vis.entity_is_hidden(
                    ctx, *entity, visibility=applied)

            unreadable = _hidden(iri)
            concept = None if unreadable else manager.get_concept_details(iri)
            if concept is None:
                return read_access.denied(ctx, self.name, ToolResult(
                    success=False,
                    error="Glossary term not found",
                    error_code=TERM_NOT_FOUND_CODE,
                    data={"iri": iri},
                ), [iri] if unreadable else [])

            truncated = False

            def _refs(iris) -> list:
                """Name and IRI of each visible related term, at most the cap."""
                nonlocal truncated
                visible = [i for i in (iris or []) if not _hidden(i)]
                if len(visible) > GLOSSARY_TERM_REF_LIMIT:
                    truncated = True
                    visible = visible[:GLOSSARY_TERM_REF_LIMIT]
                refs = []
                for target_iri in visible:
                    other = manager.get_concept_details(target_iri)
                    refs.append({
                        "iri": target_iri,
                        "name": (other.label if other else None)
                        or target_iri.split('#')[-1].split('/')[-1],
                    })
                return refs

            from src.controller.semantic_links_manager import SemanticLinksManager

            links = SemanticLinksManager(
                db=ctx.db, semantic_models_manager=manager
            ).list_for_iri(iri=iri)
            dropped = [link.entity_id for link in links
                       if read_access.link_is_unreadable(ctx, link.entity_type, link.entity_id)]
            entities = [
                {
                    "entity_type": link.entity_type,
                    "entity_id": link.entity_id,
                    "label": link.label,
                    "is_inferred": link.id.startswith("inferred:") if link.id else False,
                }
                for link in links
                if link.entity_id not in dropped
                and not vis.entity_is_hidden(ctx, link.entity_type, link.entity_id,
                                             visibility=applied)
            ]
            vis.annotate(ctx, entities, type_key="entity_type", id_key="entity_id")

            term = {
                "iri": concept.iri,
                "name": concept.label or concept.iri.split('#')[-1].split('/')[-1],
                "definition": concept.comment,
                "synonyms": list(concept.synonyms or []),
                "status": _status_value(concept.status),
                "version": concept.version,
                "collection": concept.source_context,
                "concept_type": concept.concept_type,
                "broader": _refs(concept.parent_concepts),
                "narrower": _refs(concept.child_concepts),
                "related": _refs(concept.related_concepts),
                "linked_entities": entities,
                "truncated": truncated,
            }
            if fields:
                keep = set(fields) | {"iri"}
                term = {k: v for k, v in term.items() if k in keep}
            return read_access.denied(ctx, self.name, ToolResult(
                success=True,
                data={"term": term, "visibility": applied},
            ), dropped)

        except Exception as e:
            return ToolResult(success=False, **tool_failure("get_glossary_term", e))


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
            # Products and contracts (and their schemas and properties) and assets the
            # caller can't read, or outside the visibility, are left out.
            dropped = [link.entity_id for link in links
                       if read_access.link_is_unreadable(ctx, link.entity_type, link.entity_id)]

            entities = []
            for link in links:
                if link.entity_id in dropped or vis.entity_is_hidden(
                        ctx, link.entity_type, link.entity_id, visibility=applied):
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

