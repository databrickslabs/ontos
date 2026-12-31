import os
from pathlib import Path
from typing import Optional, List

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, HTTPException, Depends, Request, Query, UploadFile, File

from src.controller.semantic_models_manager import SemanticModelsManager, ReferenceCountError, REQUIRED_BUNDLED_TAXONOMIES
from src.models.ontology import (
    OntologyConcept,
    ConceptHierarchy,
    TaxonomyStats,
    ConceptSearchResult
)
from src.models.ontology_lint import LintDecisionRequest, LintDecisionResponse, LintResult
from src.models.semantic_models import SemanticModelCreate, SemanticModelUpdate, CoverageResponse, TagDeliveryStats, SchemePendingSuggestion
from src.utils.semantic_model_title_candidates import (
    extract_title_candidates,
    humanize_rdf_filename,
    pick_auto_display_name,
)
from src.utils.rdf_serialization_display import serialization_label_for_graph_taxonomy
from src.common.dependencies import CurrentUserDep, AuditManagerDep, DBSessionDep, AuditCurrentUserDep, AuthorizationManagerDep
from src.common.authorization import PermissionChecker, get_user_details_from_sdk, has_feature_permission
from src.common.principal_match import identity_keys, names_one_of
from src.models.users import UserInfo
# Module-level so the review-bypass guard can reference them (and tests can
# monkeypatch them). WorkflowsManager gives a NON-firing existence check for a
# governing concept workflow; AuthorizationManager gates the admin override.
from src.controller.workflows_manager import WorkflowsManager
from src.controller.authorization_manager import AuthorizationManager
from src.models.process_workflows import TriggerType, EntityType
from src.common.features import FeatureAccessLevel
from src.common.file_security import sanitize_filename
from src.owl.owl_parser import clean_truncated_turtle
from rdflib import ConjunctiveGraph, RDF
from pydantic import BaseModel, Field

# Configure logging
from src.common.logging import get_logger
logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Semantic Models"])


# --- Concept-versioning request/response models (API contract §4, signed off) ---
class PublishVersionRequest(BaseModel):
    """Body for POST /semantic-models/concepts/version/publish."""
    iri: str = Field(..., min_length=1, description="Stable concept IRI (never changes across versions)")
    changes: dict = Field(default_factory=dict, description="Concept fields to overwrite in the new version")
    change_note: Optional[str] = Field(None, description="Human note describing what changed")


class PublishVersionResponse(BaseModel):
    """Response for the publish action. NO graph_refreshed field: a 200 means the
    graph was patched synchronously and the new version is already live."""
    iri: str
    label: Optional[str] = None
    new_version: int
    is_current: bool


# --- Version read models (API contract §1, §2, signed off) ---
class ConceptVersionEntry(BaseModel):
    version: int
    is_current: bool
    status: Optional[str] = None
    created_at: Optional[str] = None
    created_by: Optional[str] = None


class ConceptVersionInfo(BaseModel):
    """GET /semantic-models/concepts/version — current version + history (§1).

    label is REQUIRED so the Simple view renders a name, never the IRI."""
    iri: str
    label: str
    current_version: Optional[int] = None
    status: Optional[str] = None
    versions: List[ConceptVersionEntry] = Field(default_factory=list)
    replaces_iri: Optional[str] = None
    replaced_by_iris: List[str] = Field(default_factory=list)


# --- Safe-transition models (API contract §5, signed off) ---
class ReferenceCountResponse(BaseModel):
    """GET /semantic-models/concepts/reference-count → the retire gate."""
    iri: str
    count: int


class UploadPreviewConceptEntry(BaseModel):
    """One concept row in an upload preview."""
    iri: str
    label: Optional[str] = None
    reference_count: Optional[int] = None


class UploadPreviewSummary(BaseModel):
    unchanged: int = 0
    modified: int = 0
    new: int = 0
    removed: int = 0


class UploadPreviewResponse(BaseModel):
    """Dry-run preview of a file re-upload (P1-0). Applies NOTHING until confirm."""
    preview_token: str
    context_name: str
    summary: UploadPreviewSummary
    modified: List[UploadPreviewConceptEntry] = Field(default_factory=list)
    new: List[UploadPreviewConceptEntry] = Field(default_factory=list)
    removed: List[UploadPreviewConceptEntry] = Field(default_factory=list)


class UploadConfirmResponse(BaseModel):
    """Result of confirming a previously previewed upload (P1-0 + P3 gate).

    ``status`` distinguishes a direct apply (ungoverned scheme — today's
    behavior) from a held changeset awaiting one aggregate approval (governed
    scheme). When held, ``review_request_id`` points at the backing review and
    nothing has been applied yet.
    """
    preview_token: str
    summary: UploadPreviewSummary
    status: str = "applied"  # 'applied' (direct) | 'held' (awaiting approval)
    governed: bool = False
    review_request_id: Optional[str] = None


class DeprecateConceptRequest(BaseModel):
    """POST /semantic-models/concepts/deprecate."""
    iri: str = Field(..., min_length=1)
    replaced_by: Optional[List[str]] = Field(None, description="Successor IRIs for a 2B split")


class DeprecateConceptResponse(BaseModel):
    iri: str
    label: Optional[str] = None
    status: str
    replaced_by: List[str] = Field(default_factory=list)


class RetireConceptRequest(BaseModel):
    """POST /semantic-models/concepts/retire."""
    iri: str = Field(..., min_length=1)


class RetireConceptResponse(BaseModel):
    iri: str
    label: Optional[str] = None
    status: str


# --- Graph freshness (API contract §6, signed off) ---
class GraphFreshnessResponse(BaseModel):
    """Served in-memory graph freshness. UI shows 'last refreshed HH:MM, N
    concepts' + a SEPARATE 'synced to UC' line (uc_* fields)."""
    last_refreshed: str
    concept_count: int
    uc_synced_at: Optional[str] = None
    uc_next_sync_est: Optional[str] = None

# Internal named-graph contexts that must never surface as user-facing RDF
# Sources. These are computed/managed graphs (app entities, semantic links,
# source-registry metadata, the rdflib default graph), not uploaded or bundled
# taxonomy files. Mirrors the frontend's SYSTEM_RDF_NAMESPACE_KEYS so the two
# stay aligned.
INTERNAL_GRAPH_CONTEXTS = frozenset({
    "urn:meta:sources",
    "urn:semantic-links",
    "urn:concept-alignments",
    "urn:x-rdflib:default",
    "urn:app-entities",
    "urn:demo",
    "",  # rdflib default-default
})

def get_semantic_models_manager(request: Request) -> SemanticModelsManager:
    """Retrieves the SemanticModelsManager singleton from app.state."""
    manager = getattr(request.app.state, 'semantic_models_manager', None)
    if manager is None:
        logger.critical("SemanticModelsManager instance not found in app.state!")
        raise HTTPException(status_code=500, detail="Semantic Models service is not available.")
    if not isinstance(manager, SemanticModelsManager):
        logger.critical(f"Object found at app.state.semantic_models_manager is not a SemanticModelsManager instance (Type: {type(manager)})!")
        raise HTTPException(status_code=500, detail="Semantic Models service configuration error.")
    return manager

# --- Semantic Models endpoints ---

@router.get('/semantic-models')
async def get_semantic_models(
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get all available semantic models (database + file-based + built-in schemas)"""
    try:
        logger.info("Retrieving all semantic models from database and graph")
        
        # Get database models (with IDs, upload info, enabled status)
        db_models = manager.list()
        
        # Get graph-based taxonomies (file-based and built-in schemas)
        graph_taxonomies = manager.get_taxonomies()
        
        # Convert graph taxonomies to API format (they don't have DB IDs)
        # Skip any that match database model names to avoid duplicates
        # Also build a set of sanitized names since context URNs use sanitized versions
        def sanitize_name(name: str) -> str:
            """Sanitize name for comparison (same logic as _sanitize_context_name)"""
            import re
            sanitized = name.replace(' ', '_')
            sanitized = re.sub(r'[^\w\-._~]', '_', sanitized)
            return sanitized
        
        db_model_names = {m.name for m in db_models}
        db_model_names_sanitized = {sanitize_name(m.name) for m in db_models}
        bundled_names = manager.bundled_taxonomy_names()
        bundled_set = set(bundled_names)
        disabled_bundled = manager.disabled_bundled_taxonomies()

        combined = []

        # Add database models first
        for m in db_models:
            entry = m.model_dump()
            # DB rows keep their usual row actions, so they stay in the main list.
            entry['is_system'] = False
            entry['required'] = False
            combined.append(entry)

        # Bundled ontologies are listed from the shipped files, so one that is
        # switched off (and therefore missing from the graph) still shows up.
        graph_by_name = {tax.name: tax for tax in graph_taxonomies if tax.source_type == 'file'}
        for name in bundled_names:
            combined.append(_bundled_model_entry(manager, name, graph_by_name.get(name), disabled_bundled))

        # Add graph-based taxonomies that aren't in the database
        # Skip "database" source_type entries since those are already included from DB
        for tax in graph_taxonomies:
            # Skip if this is a database-backed model (already included above)
            if tax.source_type == 'database':
                continue
            # Skip internal/system graphs (app entities, semantic links, etc.)
            # so they don't leak into the user-facing RDF Sources list.
            if tax.name in INTERNAL_GRAPH_CONTEXTS:
                continue
            # Bundled ontologies were added above
            if tax.source_type == 'file' and tax.name in bundled_set:
                continue
            # Skip if name matches (either original or sanitized version)
            if tax.name in db_model_names or tax.name in db_model_names_sanitized:
                continue
            combined.append(_graph_model_entry(manager, tax))

        return {'semantic_models': combined}
    except Exception as e:
        logger.error("Error retrieving semantic models", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve semantic models")


def _graph_model_entry(manager: SemanticModelsManager, tax) -> dict:
    """Pseudo-model (no DB row) for a source that only exists in the graph."""
    serialization = serialization_label_for_graph_taxonomy(
        source_type=tax.source_type,
        graph_format=tax.format,
    )
    size_bytes = None
    if tax.source_type == 'file':
        size_bytes = manager.bundled_taxonomy_file_size_bytes(tax.name)
    if serialization == 'Turtle':
        content_type = 'text/turtle'
    elif serialization == 'RDF/XML':
        content_type = 'application/rdf+xml'
    else:
        content_type = None
    return {
        'id': f'file-{tax.name}',  # Pseudo-ID for file-based
        'name': tax.name,
        'display_name': tax.display_name,
        'format': tax.format,
        'serialization': serialization,
        'original_filename': tax.name,
        'content_type': content_type,
        'size_bytes': size_bytes,
        'enabled': True,  # Graph-only sources can't be switched off
        'created_by': 'system@file' if tax.source_type == 'file' else f'system@{tax.source_type}',
        'updated_by': None,
        'created_at': None,
        'updated_at': None,
        'is_system': False,
        'required': False,
    }


def _bundled_model_entry(manager: SemanticModelsManager, name: str, tax, disabled: set) -> dict:
    """Pseudo-model for a bundled ontology (``data/taxonomies/<name>.ttl``).

    ``tax`` is its graph taxonomy, or None when it is switched off and so not
    in the graph.
    """
    entry = {
        'id': f'file-{name}',
        'name': name,
        'display_name': tax.display_name if tax else manager.bundled_taxonomy_display_name(name),
        'format': 'ttl',
        'serialization': 'Turtle',
        'original_filename': name,
        'content_type': 'text/turtle',
        'size_bytes': manager.bundled_taxonomy_file_size_bytes(name),
        'created_by': 'system@file',
        'updated_by': None,
        'created_at': None,
        'updated_at': None,
    }
    entry['enabled'] = name not in disabled
    entry['is_system'] = True
    entry['required'] = name in REQUIRED_BUNDLED_TAXONOMIES
    return entry


def _resync_concept_search(request: Request, manager: SemanticModelsManager, before: dict) -> None:
    """Bring the concept (glossary-term) search entries in line with the graph
    after a source was switched on or off. ``before`` maps id -> item as built
    before the change."""
    search_manager = getattr(request.app.state, 'search_manager', None)
    if search_manager is None:
        return
    try:
        after = {item.id: item for item in manager.get_search_index_items()}
        for item_id in before.keys() - after.keys():
            search_manager.remove_item(item_id)
        # New entries, and ones whose content changed (a concept in several sources).
        changed = [item for item_id, item in after.items() if before.get(item_id) != item]
        if changed:
            search_manager.upsert_items(changed)
    except Exception:
        logger.warning("Could not update concept search entries after a source toggle", exc_info=True)


def _rebuild_and_sync_asset_types(request: Request, db, manager: SemanticModelsManager) -> dict | None:
    """Rebuild the in-memory graph and synchronize asset types to the database."""
    manager.rebuild_graph_from_enabled()
    osm = getattr(request.app.state, 'ontology_schema_manager', None)
    if osm:
        sync_result = osm.sync_asset_types(db)
        logger.info(f"Asset type sync after graph rebuild: {sync_result}")
        return sync_result
    else:
        logger.warning("OntologySchemaManager not available; skipping asset type sync")
    return None


@router.post('/semantic-models/refresh-graph')
async def refresh_knowledge_graph(
    request: Request,
    db: DBSessionDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Force refresh the knowledge graph so all loaded ontologies, implicit sources, and app objects are present and queryable."""
    try:
        _rebuild_and_sync_asset_types(request, db, manager)
        return {"message": "Knowledge graph refreshed successfully"}
    except Exception as e:
        logger.error("Error refreshing knowledge graph", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to refresh knowledge graph")


@router.post('/semantic-models/upload')
async def upload_semantic_model(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    file: UploadFile = File(...),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker("semantic-models", FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Upload a new semantic model file (RDFS/SKOS/OWL/etc.)"""
    
    # SECURITY: Sanitize filename
    raw_filename = file.filename or "ontology.ttl"
    safe_filename = sanitize_filename(raw_filename, default="ontology.ttl")
    
    # Validate file extension
    allowed_extensions = {'.ttl', '.rdf', '.xml', '.skos', '.rdfs', '.owl', '.nt', '.n3', '.trig', '.trix', '.jsonld', '.json'}
    lower_filename = safe_filename.lower()
    if not any(lower_filename.endswith(ext) for ext in allowed_extensions):
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="semantic-models",
            action="UPLOAD",
            success=False,
            details={"filename": safe_filename, "error": "Invalid file type"}
        )
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type. Allowed: {', '.join(sorted(allowed_extensions))}"
        )
    
    success = False
    created_model_id = None
    
    try:
        # Read file content
        content_bytes = await file.read()
        content_text = content_bytes.decode('utf-8')
        size_bytes = len(content_bytes)
        
        # Detect format from extension
        def detect_format(filename: str) -> str:
            lower = filename.lower()
            if lower.endswith('.ttl') or lower.endswith('.n3'):
                return "skos"
            return "rdfs"
        
        format_type = detect_format(safe_filename)
        
        # Parse and count concepts/properties to validate file
        try:
            temp_graph = ConjunctiveGraph()
            if format_type == "skos":
                temp_graph.parse(data=clean_truncated_turtle(content_text), format="turtle")
            else:
                temp_graph.parse(data=content_text, format="xml")
            
            # Count concepts using SPARQL query
            concepts_query = """
            PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
            PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
            PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
            PREFIX owl: <http://www.w3.org/2002/07/owl#>
            SELECT (COUNT(DISTINCT ?concept) AS ?count) WHERE {
                {
                    ?concept a rdfs:Class .
                } UNION {
                    ?concept a skos:Concept .
                } UNION {
                    ?concept a skos:ConceptScheme .
                } UNION {
                    ?concept a owl:Class .
                }
                FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/1999/02/22-rdf-syntax-ns#"))
                FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/2000/01/rdf-schema#"))
                FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/2004/02/skos/core#"))
                FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/2002/07/owl#"))
            }
            """
            count_results = list(temp_graph.query(concepts_query))
            concepts_count = int(count_results[0][0]) if count_results and count_results[0][0] is not None else 0
            
            properties_count = len(list(temp_graph.subjects(RDF.type, RDF.Property)))
            
            logger.info(f"Parsed file '{safe_filename}': {concepts_count} concepts, {properties_count} properties")
            
        except Exception as parse_error:
            logger.error(f"Failed to parse uploaded file '{safe_filename}': {parse_error}", exc_info=True)
            audit_manager.log_action(
                db=db,
                username=current_user.username,
                ip_address=request.client.host if request.client else None,
                feature="semantic-models",
                action="UPLOAD",
                success=False,
                details={
                    "filename": safe_filename,
                    "error": "File parsing failed",
                    "parse_error": str(parse_error)
                }
            )
            raise HTTPException(
                status_code=400,
                detail=f"Failed to parse ontology file. Please check the file format and syntax. Error: {str(parse_error)}"
            )
        
        # Create semantic model in database.
        # Display title priority:
        #   1. owl:Ontology / skos:ConceptScheme header literal (rdfs:label, dcterms:title, ...)
        #   2. Humanized filename fallback (strip extension, prettify casing)
        title_candidates = extract_title_candidates(content_text, format_type)
        auto_display_name = pick_auto_display_name(title_candidates)
        if not auto_display_name:
            humanized = humanize_rdf_filename(safe_filename)
            if humanized and humanized != safe_filename:
                auto_display_name = humanized
        create_data = SemanticModelCreate(
            name=safe_filename,
            display_name=auto_display_name,
            format=format_type,
            content_text=content_text,
            original_filename=safe_filename,
            content_type=file.content_type,
            size_bytes=size_bytes,
            enabled=True
        )
        
        created_model = manager.create(create_data, created_by=current_user.username)
        created_model_id = created_model.id
        
        # Rebuild graph to include the new model and sync asset types
        _rebuild_and_sync_asset_types(request, db, manager)
        
        success = True
        
        # Audit log success
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="semantic-models",
            action="UPLOAD",
            success=True,
            details={
                "filename": safe_filename,
                "model_id": created_model_id,
                "concepts_count": concepts_count,
                "properties_count": properties_count,
                "size_bytes": size_bytes
            }
        )
        
        logger.info(f"Successfully uploaded semantic model '{safe_filename}' (ID: {created_model_id})")
        
        return {"model": created_model.model_dump(), "message": "Semantic model uploaded successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error uploading semantic model: {e}", exc_info=True)
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="semantic-models",
            action="UPLOAD",
            success=False,
            details={"filename": safe_filename, "error": str(e)}
        )
        raise HTTPException(status_code=500, detail=f"Failed to upload semantic model: {str(e)}")

@router.patch('/semantic-models/{model_id}')
async def update_semantic_model(
    model_id: str,
    update_data: SemanticModelUpdate,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker("semantic-models", FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Update a semantic model (e.g., toggle enabled status)"""
    
    try:
        patch = update_data.model_dump(exclude_unset=True)
        bundled_name = model_id[len('file-'):] if model_id.startswith('file-') else None
        if bundled_name is not None and bundled_name in manager.bundled_taxonomy_names():
            # Bundled ontology: only `enabled` can change.
            if set(patch) != {'enabled'} or patch['enabled'] is None:
                raise HTTPException(status_code=400, detail="Only 'enabled' can be changed on a bundled ontology")
            search_before = {item.id: item for item in manager.get_search_index_items()}
            try:
                manager.set_bundled_taxonomy_enabled(bundled_name, bool(patch['enabled']))
            except ValueError as ve:
                raise HTTPException(status_code=400, detail=str(ve)) from ve
            _rebuild_and_sync_asset_types(request, db, manager)
            _resync_concept_search(request, manager, search_before)
            tax = next((t for t in manager.get_taxonomies() if t.name == bundled_name and t.source_type == 'file'), None)
            entry = _bundled_model_entry(manager, bundled_name, tax, manager.disabled_bundled_taxonomies())
            audit_manager.log_action(
                db=db,
                username=current_user.username,
                ip_address=request.client.host if request.client else None,
                feature="semantic-models",
                action="UPDATE",
                success=True,
                details={"model_id": model_id, "updates": patch},
            )
            return {"model": entry, "message": "Semantic model updated successfully"}

        # Only an enable toggle changes what the search holds.
        search_before = (
            {item.id: item for item in manager.get_search_index_items()} if 'enabled' in patch else None
        )

        # Update the model
        try:
            updated_model = manager.update(model_id, update_data, updated_by=current_user.username)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve)) from ve
        
        if not updated_model:
            audit_manager.log_action(
                db=db,
                username=current_user.username,
                ip_address=request.client.host if request.client else None,
                feature="semantic-models",
                action="UPDATE",
                success=False,
                details={"model_id": model_id, "error": "Model not found"}
            )
            raise HTTPException(status_code=404, detail="Semantic model not found")
        
        # Rebuild graph to reflect enabled/disabled status and sync asset types
        _rebuild_and_sync_asset_types(request, db, manager)
        if search_before is not None:
            _resync_concept_search(request, manager, search_before)
        
        # Audit log success
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="semantic-models",
            action="UPDATE",
            success=True,
            details={
                "model_id": model_id,
                "updates": update_data.model_dump(exclude_unset=True)
            }
        )
        
        logger.info(f"Successfully updated semantic model {model_id}")
        
        return {"model": updated_model.model_dump(), "message": "Semantic model updated successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating semantic model {model_id}: {e}", exc_info=True)
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="semantic-models",
            action="UPDATE",
            success=False,
            details={"model_id": model_id, "error": str(e)}
        )
        raise HTTPException(status_code=500, detail=f"Failed to update semantic model: {str(e)}")

@router.delete('/semantic-models/{model_id}', status_code=204)
async def delete_semantic_model(
    model_id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker("semantic-models", FeatureAccessLevel.READ_WRITE))
):
    """Delete a semantic model"""
    
    try:
        # Get model details for audit log before deletion
        model = manager.get(model_id)
        if not model:
            audit_manager.log_action(
                db=db,
                username=current_user.username,
                ip_address=request.client.host if request.client else None,
                feature="semantic-models",
                action="DELETE",
                success=False,
                details={"model_id": model_id, "error": "Model not found"}
            )
            raise HTTPException(status_code=404, detail="Semantic model not found")
        
        # Delete the model
        success = manager.delete(model_id)
        
        if not success:
            audit_manager.log_action(
                db=db,
                username=current_user.username,
                ip_address=request.client.host if request.client else None,
                feature="semantic-models",
                action="DELETE",
                success=False,
                details={"model_id": model_id, "error": "Failed to delete"}
            )
            raise HTTPException(status_code=500, detail="Failed to delete semantic model")
        
        # Rebuild graph to remove deleted model and sync asset types
        _rebuild_and_sync_asset_types(request, db, manager)
        
        # Audit log success
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="semantic-models",
            action="DELETE",
            success=True,
            details={
                "model_id": model_id,
                "model_name": model.name
            }
        )
        
        logger.info(f"Successfully deleted semantic model {model_id} ('{model.name}')")
        
        # Return 204 No Content
        return None
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting semantic model {model_id}: {e}", exc_info=True)
        audit_manager.log_action(
            db=db,
            username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="semantic-models",
            action="DELETE",
            success=False,
            details={"model_id": model_id, "error": str(e)}
        )
        raise HTTPException(status_code=500, detail=f"Failed to delete semantic model: {str(e)}")

@router.get('/semantic-models/{model_id}/content')
async def get_semantic_model_content(
    model_id: str,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker("semantic-models", FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get the full content of a semantic model (TTL/RDF source code)"""
    try:
        result = manager.get_content(model_id)
        if not result:
            raise HTTPException(status_code=404, detail="Semantic model not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving semantic model content for {model_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve semantic model content")


def _lint_error(status_code: int, code: str, message: str, **params) -> HTTPException:
    """A coded error: the UI translates ``code`` with ``params``."""
    return HTTPException(
        status_code=status_code, detail={"code": code, "message": message, "params": params}
    )


async def _lint_off_the_loop(
    manager: SemanticModelsManager, collection_iri: str,
    include_third_party: bool, include_dismissed: bool,
) -> Optional[dict]:
    """The whole lint run on a worker thread: the database reads (the listing
    of the collections, the models, the decisions) and the CPU-bound checks.
    The request awaits it, so its session is never used by two threads at once."""
    return await run_in_threadpool(
        manager.lint_collection, collection_iri,
        include_third_party=include_third_party, include_dismissed=include_dismissed,
    )


@router.get('/semantic-models/{model_id}/lint', response_model=LintResult)
async def lint_semantic_model(
    model_id: str,
    include_third_party: bool = Query(
        False, description="Also lint an imported industry or standard vocabulary"),
    include_dismissed: bool = Query(
        False, description="Also list the findings that were dismissed"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker("semantic-models", FeatureAccessLevel.READ_ONLY)),
):
    """Run the structural quality checks (lint) on an uploaded semantic model.

    Report only: the findings never block a save, publish or approval.
    """
    collection_iri = await run_in_threadpool(manager.collection_iri_of_model, model_id)
    if collection_iri is None:
        raise _lint_error(404, "semantic_model_not_found", "Semantic model not found",
                          model_id=model_id)
    try:
        result = await _lint_off_the_loop(
            manager, collection_iri, include_third_party, include_dismissed)
    except Exception as e:
        logger.error("Error linting semantic model %s: %s", model_id, e, exc_info=True)
        raise _lint_error(500, "ontology_lint_failed", "Failed to run the ontology lint")
    if result is None:
        raise _lint_error(404, "collection_not_found", "Collection not found",
                          collection_iri=collection_iri)
    return result


@router.get('/semantic-models/{model_id}/title-candidates')
async def get_semantic_model_title_candidates(
    model_id: str,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker("semantic-models", FeatureAccessLevel.READ_ONLY)),
) -> dict:
    """Suggest display titles from owl:Ontology / skos:ConceptScheme header metadata."""
    candidates = manager.get_title_candidates(model_id)
    if candidates is None:
        raise HTTPException(status_code=404, detail="Semantic model not found")
    return {"candidates": candidates}


@router.get('/semantic-models/concepts')
async def list_simple_concepts(
    q: Optional[str] = Query(None, description="Simple text filter for concepts"),
    limit: int = Query(50, description="Maximum number of results"),
    concept_types: Optional[str] = Query(None, description="Comma-separated concept types to keep (e.g. 'class' or 'class,individual')"),
    source_context: Optional[str] = Query(None, description="Only concepts of this scheme (its source_key); honored only together with concept_types"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> List[dict]:
    """Return a simple flat list of concepts for selection dialogs.

    Shape: [{ value, label, type }]

    When ``concept_types`` is given (comma-separated, e.g. ``class`` or
    ``class,individual``), only concepts of those types are returned and
    ``type`` carries each concept's real concept_type. Unknown types are
    ignored. Without it (or if it is blank), the default list is returned,
    with every row typed 'class'.

    ``source_context`` (the scheme's group key, as the collections list
    returns it in ``source_key``) narrows the type-filtered list to that
    scheme. It is ignored without ``concept_types``. Type-filtered rows also
    carry each concept's ``source_context``.
    """
    try:
        types_list = [t.strip() for t in (concept_types or "").split(',') if t.strip()]
        if types_list:
            scope = (source_context or "").strip() or None
            return manager.search_concepts_by_type(q or "", types_list, limit=limit, source_context=scope)
        results = manager.search_concepts(q or "", limit=limit)
        return results
    except Exception as e:
        logger.error("Error retrieving simple concepts", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve concepts")

@router.get('/semantic-models/concepts/suggestions')
async def list_concept_suggestions(
    q: Optional[str] = Query(None, description="Simple text filter for concepts"),
    parent_iris: Optional[str] = Query(None, description="Comma-separated parent concept IRIs"),
    limit: int = Query(50, description="Maximum number of results"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Return suggested child concepts (if parent_iris provided) and other matches.

    Shape: { suggested: ConceptItem[], other: ConceptItem[] }
    """
    try:
        parents_list = [p for p in (parent_iris.split(',') if parent_iris else []) if p]
        data = manager.search_concepts_with_suggestions(text_filter=(q or ""), parent_iris=parents_list, limit=limit)
        return data
    except Exception as e:
        logger.error("Error retrieving concept suggestions", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve concept suggestions")

@router.get('/semantic-models/properties')
async def list_simple_properties(
    q: Optional[str] = Query(None, description="Simple text filter for properties"),
    limit: int = Query(50, description="Maximum number of results"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> List[dict]:
    """Return a simple flat list of properties for selection dialogs.

    Shape: [{ value, label, type: 'property' }]
    """
    try:
        results = manager.search_properties(q or "", limit=limit)
        return results
    except Exception as e:
        logger.error("Error retrieving simple properties", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve properties")

@router.get('/semantic-models/properties/suggestions')
async def list_property_suggestions(
    q: Optional[str] = Query(None, description="Simple text filter for properties"),
    parent_iris: Optional[str] = Query(None, description="Comma-separated parent concept IRIs (unused for properties)"),
    limit: int = Query(50, description="Maximum number of results"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Return suggested properties (typically empty) and other matches.

    Shape: { suggested: ConceptItem[], other: ConceptItem[] }
    """
    try:
        parents_list = [p for p in (parent_iris.split(',') if parent_iris else []) if p]
        data = manager.search_properties_with_suggestions(text_filter=(q or ""), parent_iris=parents_list, limit=limit)
        return data
    except Exception as e:
        logger.error("Error retrieving property suggestions", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve property suggestions")

@router.get('/semantic-models/concepts-grouped')
async def get_concepts_grouped(
    include_system: bool = Query(False, description="Include built-in (bundled) ontologies such as the Ontos/ODCS/Databricks ontologies"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get all concepts grouped by taxonomy source.

    Built-in system sources (see ``SemanticModelsManager.get_system_source_names``)
    are excluded unless ``include_system=true``.
    """
    try:
        logger.info("Retrieving concepts grouped by taxonomy")
        grouped = manager.get_grouped_concepts()
        system_sources = manager.get_system_source_names()

        # Convert to serializable format
        result = {}
        for source, concepts in grouped.items():
            if not include_system and source in system_sources:
                continue
            result[source] = [concept.model_dump() for concept in concepts]

        return {
            'grouped_concepts': result,
            'system_sources': sorted(s for s in system_sources if s in grouped),
        }
    except Exception as e:
        logger.error("Error retrieving grouped concepts", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve grouped concepts")


@router.get('/semantic-models/properties-grouped')
async def get_properties_grouped(
    include_system: bool = Query(False, description="Include built-in (bundled) ontologies"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get all RDF/OWL properties grouped by taxonomy source.
    
    Returns properties with concept_type='property' for tree compatibility.
    Built-in system sources are excluded unless ``include_system=true``.
    """
    try:
        logger.info("Retrieving properties grouped by taxonomy")
        grouped = manager.get_properties_grouped()
        if not include_system:
            system_sources = manager.get_system_source_names()
            grouped = {k: v for k, v in grouped.items() if k not in system_sources}

        return {'grouped_properties': grouped}
    except Exception as e:
        logger.error("Error retrieving grouped properties", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve grouped properties")

@router.get('/semantic-models/concepts/hierarchy')
async def get_concept_hierarchy(
    iri: str = Query(..., description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get hierarchical relationships for a concept"""
    try:
        logger.info(f"Retrieving hierarchy for concept: {iri}")
        hierarchy = manager.get_concept_hierarchy(iri)

        if not hierarchy:
            raise HTTPException(status_code=404, detail="Concept not found")

        return {'hierarchy': hierarchy.model_dump()}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving concept hierarchy for %s", iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve concept hierarchy")

# -------- /semantic-models/concepts detail (by IRI) --------
#
# The path-form route (``/concepts/{concept_iri:path}``) is preserved as a
# deprecated alias so existing bookmarks keep working, but the canonical form
# uses a query parameter. This avoids a proxy bug where some HTTP intermediaries
# (notably the Databricks Apps proxy) decode and collapse ``%2F%2F`` in path
# segments, breaking IRIs like ``http://ontology.example.org/...`` before they
# reach FastAPI.
def _get_concept_details_payload(
    manager: SemanticModelsManager, concept_iri: str
) -> dict:
    logger.info("Retrieving details for concept: %s", concept_iri)
    concept = manager.get_concept_details(concept_iri)
    if not concept:
        raise HTTPException(status_code=404, detail="Concept not found")
    return {'concept': concept.model_dump()}


@router.get('/semantic-models/concepts/by-iri')
async def get_concept_details_by_iri(
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get detailed information about a specific concept (canonical, query-param form).

    ``concept.viewer_is_author`` says whether the caller authored it, so the
    page can offer the review request to a read-only author (#1783).
    """
    try:
        payload = _get_concept_details_payload(manager, concept_iri)
        concept = payload.get('concept') if isinstance(payload, dict) else None
        if isinstance(concept, dict):
            # Only enables an optional action: a failure here must not cost the page.
            try:
                concept['viewer_is_author'] = manager.is_concept_author(
                    concept_iri, current_user.email, concept=concept,
                    username=current_user.username,
                )
            except Exception:
                logger.warning("Could not tell whether the caller authored %s", concept_iri, exc_info=True)
                concept['viewer_is_author'] = False
        return payload
    except HTTPException:
        raise
    except Exception:
        logger.error("Error retrieving concept details for %s", concept_iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve concept details")


# NOTE: these version READ routes MUST be registered ABOVE the catch-all
# `@router.get('/semantic-models/concepts/{concept_iri:path}')` (below) or the
# path-param route swallows `/version` and `/version/detail`.
@router.get(
    '/semantic-models/concepts/version',
    response_model=ConceptVersionInfo,
)
async def get_concept_version_info(
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY)),
) -> ConceptVersionInfo:
    """Current version + version history for a concept (P0-2, API contract §1)."""
    try:
        info = manager.get_concept_version_info(concept_iri)
        if info is None:
            raise HTTPException(status_code=404, detail="Concept not found")
        return ConceptVersionInfo(**info)
    except HTTPException:
        raise
    except Exception:
        logger.error("Error retrieving version info for %s", concept_iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve version info")


@router.get('/semantic-models/concepts/version/detail')
async def get_concept_version_detail(
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    version: int = Query(..., ge=1, description="Version number to fetch"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY)),
) -> dict:
    """Concept detail as of a specific version, by (iri, version) key (§2).

    Cold fetch; does not touch the hot graph. Same shape as concepts/by-iri
    detail plus version / is_current."""
    try:
        detail = manager.get_concept_version_detail(concept_iri, version)
        if detail is None:
            raise HTTPException(status_code=404, detail="Concept version not found")
        return detail
    except HTTPException:
        raise
    except Exception:
        logger.error("Error retrieving version detail for %s v%s", concept_iri, version, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve version detail")


@router.post(
    '/semantic-models/concepts/version/publish',
    response_model=PublishVersionResponse,
)
async def publish_concept_version(
    body: PublishVersionRequest,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE)),
) -> PublishVersionResponse:
    """Publish a new version of a concept (P0-3, API contract §4).

    DB-first atomic swap (demote old -> history, insert new current, reassign the
    concept's triples) in ONE Postgres transaction, THEN patch the served graph.
    On the rare DB-committed-but-graph-patch-failed case the manager force-rebuilds
    and re-raises; we surface that as a 500 (the DB is correct, the served graph
    is being reconciled) rather than pretending success.
    """
    try:
        result = manager.publish_concept_version(
            concept_iri=body.iri,
            changes=body.changes,
            change_note=body.change_note,
            published_by=current_user.email,
        )
        return PublishVersionResponse(**result)
    except ValueError as e:
        # Not editable / not found / bad input.
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception:
        # Includes the recovery-contract re-raise: DB committed, graph patch
        # failed and a rebuild was forced. Do NOT report success.
        logger.error("Error publishing concept version for %s", body.iri, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="New version committed to the database but the served graph "
                   "could not be patched; a rebuild was triggered. Retry the read "
                   "shortly or use the graph reload control.",
        )


# --------------------------------------------------------------------------
# P1-0: steward preview + confirm on file re-upload. Declared here (well ABOVE
# the ``/concepts/{concept_iri:path}`` catch-all) so the literal ``uploads/...``
# segments are not swallowed by the path-param route.
# --------------------------------------------------------------------------
@router.get(
    '/semantic-models/uploads/preview/{preview_token}',
    response_model=UploadPreviewResponse,
)
async def get_upload_preview(
    preview_token: str,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY)),
) -> UploadPreviewResponse:
    """Re-fetch a pending (not-yet-applied) upload preview by token."""
    from src.repositories.upload_preview_repository import upload_preview_repo
    from src.controller.concept_diff import compute_concept_diff
    from src.repositories.rdf_triples_repository import rdf_triples_repo
    from rdflib import Graph as _Graph

    stash = upload_preview_repo.get(manager._db, preview_token)
    if stash is None:
        raise HTTPException(status_code=404, detail="Unknown or already-applied preview token")
    try:
        graph = _Graph()
        fmt = 'turtle' if stash.format == 'skos' else 'xml'
        content = clean_truncated_turtle(stash.content_text) if fmt == 'turtle' else stash.content_text
        graph.parse(data=content, format=fmt)
        current_triples = rdf_triples_repo.list_by_context(manager._db, stash.context_name)
        diff = compute_concept_diff(graph, current_triples)
        return UploadPreviewResponse(
            preview_token=str(stash.token),
            context_name=stash.context_name,
            summary=UploadPreviewSummary(**diff.summary()),
            modified=[
                UploadPreviewConceptEntry(iri=i, label=manager._preview_label(i, graph), reference_count=manager.reference_count(i))
                for i in diff.modified
            ],
            new=[UploadPreviewConceptEntry(iri=i, label=manager._preview_label(i, graph)) for i in diff.new],
            removed=[
                UploadPreviewConceptEntry(iri=i, label=manager._preview_label(i, graph), reference_count=manager.reference_count(i))
                for i in diff.removed
            ],
        )
    except HTTPException:
        raise
    except Exception:
        logger.error("Error re-fetching upload preview %s", preview_token, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load upload preview")


@router.post(
    '/semantic-models/uploads/preview/{preview_token}/confirm',
    response_model=UploadConfirmResponse,
)
async def confirm_upload_preview(
    preview_token: str,
    current_user: CurrentUserDep,
    conflict_mode: Optional[str] = Query(None, description="Override cross-scheme conflict handling: block | skip | update (defaults to the mode chosen at preview time)"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE)),
) -> UploadConfirmResponse:
    """Confirm a previously previewed re-upload (P1-0).

    Routes through ``gate_or_apply_upload``, which — since Scenario D
    (2026-08-18) — ALWAYS applies directly via the bulk-versioning-event
    primitive (modified→v2, new→v1 as Draft, removed→deprecated), run
    atomically, and consumes the token. The response carries
    ``status:'applied'`` and ``governed:False``. The changeset approval gate is
    disabled, so ``status:'held'`` is no longer returned (the response model
    still allows it for any legacy held review resolved elsewhere).

    Single-use: unknown/already-applied tokens → 404.
    """
    try:
        from src.repositories.upload_preview_repository import upload_preview_repo

        # The context/collection is resolved from the stash (the confirm route
        # only has the token). Missing stash -> 404 (single-use / unknown).
        stash = upload_preview_repo.get(manager._db, preview_token)
        if stash is None:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown or already-applied preview token: {preview_token}",
            )
        result = manager.gate_or_apply_upload(
            stash.context_name, preview_token, actor=current_user.email,
            conflict_mode=conflict_mode,
        )
        return UploadConfirmResponse(
            preview_token=preview_token,
            summary=UploadPreviewSummary(**result["summary"]),
            status=result.get("status", "applied"),
            governed=result.get("governed", False),
            review_request_id=result.get("review_request_id"),
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except HTTPException:
        raise
    except Exception:
        logger.error("Error confirming upload preview %s", preview_token, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Upload apply failed; the store is unchanged (atomic rollback). Retry the confirm.",
        )


@router.get(
    '/semantic-models/concepts/reference-count',
    response_model=ReferenceCountResponse,
)
async def get_concept_reference_count(
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY)),
) -> ReferenceCountResponse:
    """Reference count for a concept (P0-6): entity_semantic_links rows + concept->concept refs.

    This is the retire gate — retirement is refused while count > 0.
    """
    try:
        return ReferenceCountResponse(iri=concept_iri, count=manager.reference_count(concept_iri))
    except Exception:
        logger.error("Error computing reference count for %s", concept_iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to compute reference count")


@router.post(
    '/semantic-models/concepts/deprecate',
    response_model=DeprecateConceptResponse,
)
async def deprecate_concept(
    body: DeprecateConceptRequest,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE)),
) -> DeprecateConceptResponse:
    """Deprecate a concept (stays resolvable); on a 2B split write isReplacedBy /
    replaces / wasRevisionOf lineage links (P0-6, API contract §5)."""
    try:
        result = manager.deprecate_concept(
            concept_iri=body.iri,
            replaced_by=body.replaced_by,
            deprecated_by=current_user.email,
        )
        return DeprecateConceptResponse(**result)
    except ReferenceCountError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception:
        logger.error("Error deprecating concept %s", body.iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to deprecate concept")


@router.post(
    '/semantic-models/concepts/retire',
    response_model=RetireConceptResponse,
)
async def retire_concept(
    body: RetireConceptRequest,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE)),
) -> RetireConceptResponse:
    """Retire a concept to a tombstone, gated on reference_count == 0 (P0-6, §5).

    Returns 409 if the concept is still referenced (retirement refused); otherwise
    tombstones it (status=retired, still resolvable, never hard-deleted).
    """
    try:
        result = manager.retire_concept(concept_iri=body.iri, retired_by=current_user.email)
        return RetireConceptResponse(**result)
    except ReferenceCountError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception:
        logger.error("Error retiring concept %s", body.iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retire concept")


@router.get(
    '/semantic-models/graph/freshness',
    response_model=GraphFreshnessResponse,
)
async def get_graph_freshness(
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY)),
) -> GraphFreshnessResponse:
    """Served-graph freshness (P0-8, API contract §6): last_refreshed +
    concept_count + separate UC sync timing."""
    try:
        return GraphFreshnessResponse(**manager.graph_freshness())
    except Exception:
        logger.error("Error computing graph freshness", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to compute graph freshness")


@router.post(
    '/semantic-models/graph/reload',
    response_model=GraphFreshnessResponse,
)
async def reload_graph(
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE)),
) -> GraphFreshnessResponse:
    """Force a full rebuild of the served graph and return the updated freshness
    (P0-8, API contract §6). The user-facing recovery/backstop control."""
    try:
        return GraphFreshnessResponse(**manager.reload_graph())
    except Exception:
        logger.error("Error reloading graph", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to reload graph")


@router.get(
    '/semantic-models/concepts/{concept_iri:path}',
    deprecated=True,
)
async def get_concept_details(
    concept_iri: str,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """DEPRECATED: Get details by path-encoded IRI.

    Prefer ``GET /semantic-models/concepts/by-iri?iri=<urlencoded-iri>`` — this
    route is retained for backward compatibility with existing clients/bookmarks
    and will be removed in a future release.
    """
    try:
        return _get_concept_details_payload(manager, concept_iri)
    except HTTPException:
        raise
    except Exception:
        logger.error("Error retrieving concept details for %s", concept_iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve concept details")

@router.get('/semantic-models/stats')
async def get_taxonomy_stats(
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get statistics about loaded taxonomies"""
    try:
        logger.info("Retrieving taxonomy statistics")
        stats = manager.get_taxonomy_stats()
        return {'stats': stats.model_dump()}
    except Exception as e:
        logger.error("Error retrieving taxonomy stats", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve taxonomy stats")

@router.get('/semantic-models/search')
async def search_concepts(
    q: str = Query(..., description="Search query"),
    taxonomy: Optional[str] = Query(None, description="Filter by taxonomy name"),
    limit: int = Query(50, description="Maximum number of results"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Search for concepts by text query"""
    try:
        logger.info(f"Searching concepts with query: '{q}' in taxonomy: {taxonomy}")
        # Use the ontology-aware search that returns ConceptSearchResult items
        results = manager.search_ontology_concepts(q, taxonomy, limit)

        return {
            'results': [result.model_dump() for result in results]
        }
    except Exception as e:
        logger.error("Error searching concepts", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to search concepts")

@router.get('/semantic-models/neighbors')
async def get_neighbors(
    iri: str = Query(..., description="Resource IRI to get neighbors for"),
    limit: int = Query(200, description="Maximum number of neighbors to return"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> List[dict]:
    """Get all neighboring triples for a resource (for graph navigation).

    Returns a list of neighbors with direction (incoming/outgoing/predicate),
    predicate IRI, display value, display type, and step information.
    """
    try:
        logger.info(f"Retrieving neighbors for IRI: {iri} (limit: {limit})")
        neighbors = manager.neighbors(iri, limit)
        return neighbors
    except Exception as e:
        logger.error("Error retrieving neighbors for %s", iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve neighbors")


@router.get('/semantic-models/resources/{iri:path}/description')
async def get_resource_description(
    iri: str,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get full description of a resource: direct triples plus one-level expansion of blank nodes.

    Used by KG Search to show all SHACL shape constraints (e.g. nested sh:property contents).
    """
    try:
        from urllib.parse import unquote
        decoded_iri = unquote(iri)
        logger.info("Resource description for IRI: %s", decoded_iri[:80] + "..." if len(decoded_iri) > 80 else decoded_iri)
        description = manager.get_resource_description(decoded_iri, expand_blank_depth=1)
        return description
    except Exception as e:
        logger.error("Error getting resource description for %s", iri, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to get resource description")


@router.get('/semantic-models/prefix')
async def prefix_search(
    q: str = Query(..., description="IRI prefix substring to search for"),
    limit: int = Query(25, description="Maximum number of results"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> List[dict]:
    """Search for resources and properties by IRI prefix/substring.

    Returns a list of items with value (IRI) and type (resource/property).
    """
    try:
        logger.info(f"Searching by prefix: '{q}' (limit: {limit})")
        results = manager.prefix_search(q, limit)
        return results
    except Exception as e:
        logger.error("Error in prefix search for '%s'", q, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to perform prefix search")

@router.post('/semantic-models/query')
async def sparql_query(
    http_request: Request,
    request: dict,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    audit_manager: AuditManagerDep,
    _: bool = Depends(PermissionChecker("semantic-models", FeatureAccessLevel.READ_WRITE)),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager)
) -> List[dict]:
    """Execute a SPARQL query against the loaded semantic graph.

    Request body should contain a 'sparql' field with the SPARQL query string.
    Returns a list of result bindings as dictionaries.
    
    Security: Requires authentication and READ_WRITE permission.
    Only read-only SPARQL queries (SELECT, ASK, DESCRIBE, CONSTRUCT) are allowed.
    Queries are validated for safety and subject to resource limits.
    """
    try:
        sparql = request.get('sparql', '')
        if not sparql:
            raise HTTPException(status_code=400, detail="Missing 'sparql' field in request body")

        # Log security event - query attempt
        logger.warning(
            f"SPARQL query execution attempt by user '{current_user.email}': "
            f"query_length={len(sparql)}"
        )
        
        # Execute query with validation and safety limits
        # The manager will validate and enforce timeout/result limits
        try:
            results = manager.query(sparql, max_results=1000, timeout_seconds=30)
        except ValueError as ve:
            # Validation or execution error
            logger.error(f"SPARQL query validation/execution failed for user '{current_user.email}': {ve}")
            audit_manager.log_action(
                db=db,
                username=current_user.email,
                ip_address=http_request.client.host if http_request.client else None,
                feature="semantic-models",
                action="SPARQL_QUERY_FAILED",
                success=False,
                details={
                    "error": str(ve),
                    "code": getattr(ve, "code", None),
                    "query_length": len(sparql),
                }
            )
            raise HTTPException(status_code=400, detail=str(ve)) from ve
        
        # Audit log successful execution
        audit_manager.log_action(
            db=db,
            username=current_user.email,
            ip_address=http_request.client.host if http_request.client else None,
            feature="semantic-models",
            action="SPARQL_QUERY",
            success=True,
            details={
                "query_length": len(sparql),
                "result_count": len(results),
                "status": "success"
            }
        )
        
        logger.info(
            f"SPARQL query executed successfully by '{current_user.email}': "
            f"{len(results)} results returned"
        )
        
        return results
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error executing SPARQL query: {e!s}", exc_info=True)
        # Audit log the failure
        audit_manager.log_action(
            db=db,
            username=current_user.email,
            ip_address=http_request.client.host if http_request.client else None,
            feature="semantic-models",
            action="SPARQL_QUERY_ERROR",
            success=False,
            details={"error": str(e), "query_length": len(sparql) if sparql else 0}
        )
        raise HTTPException(status_code=500, detail="Internal server error executing query")

"""Legacy Business Glossary endpoints removed during rename to Semantic Models."""

# ============================================================================
# KNOWLEDGE COLLECTION ENDPOINTS
# ============================================================================

@router.get('/knowledge/collections')
async def get_knowledge_collections(
    hierarchical: bool = Query(False, description="Return nested hierarchy instead of flat list"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get all knowledge collections (glossaries, taxonomies, ontologies)."""
    try:
        # Sources that are switched off keep their records but are not listed.
        if hierarchical:
            collections = manager.get_collections_with_hierarchy(include_switched_off=False)
        else:
            collections = manager.get_collections(include_switched_off=False)
        return {'collections': collections}
    except Exception as e:
        logger.error(f"Error retrieving collections: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve collections")


@router.get('/knowledge/collections/{collection_iri:path}/export')
async def export_knowledge_collection(
    collection_iri: str,
    format: str = Query("turtle", description="Export format: turtle or rdfxml"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
):
    """Export a collection as Turtle or RDF/XML."""
    from fastapi.responses import Response
    try:
        if format.lower() in ("turtle", "ttl"):
            content = manager.export_collection_as_turtle(collection_iri)
            media_type = "text/turtle"
            filename = f"{collection_iri.split(':')[-1]}.ttl"
        else:
            content = manager.export_collection_as_rdfxml(collection_iri)
            media_type = "application/rdf+xml"
            filename = f"{collection_iri.split(':')[-1]}.rdf"
        
        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Error exporting collection: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to export collection")


@router.get('/knowledge/collections/{collection_iri:path}/lint', response_model=LintResult)
async def lint_knowledge_collection(
    collection_iri: str,
    include_third_party: bool = Query(
        False, description="Also lint an imported industry or standard vocabulary"),
    include_dismissed: bool = Query(
        False, description="Also list the findings that were dismissed"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
):
    """Run the structural quality checks (lint) on a collection.

    Report only: the findings never block a save, publish or approval. An
    imported industry or standard vocabulary comes back ``excluded`` unless
    ``include_third_party`` is set. Each finding has a rule id, a severity, the
    IRI, a message code with params and a suggested-fix code.
    """
    try:
        result = await _lint_off_the_loop(
            manager, collection_iri, include_third_party, include_dismissed)
    except Exception as e:
        logger.error("Error linting collection %s: %s", collection_iri, e, exc_info=True)
        raise _lint_error(500, "ontology_lint_failed", "Failed to run the ontology lint")
    if result is None:
        raise _lint_error(404, "collection_not_found", "Collection not found",
                          collection_iri=collection_iri)
    return result


@router.post('/knowledge/lint/decisions', response_model=LintDecisionResponse)
async def decide_lint_finding(
    body: LintDecisionRequest,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
):
    """Accept (acknowledge), dismiss (not a problem here) or reopen a lint finding.

    Decisions are stored per (collection, rule id, IRI): a dismissed finding
    stays quiet on the next run and after a restart, until it is reopened.
    """
    try:
        # Blocking: database reads, and a run of the rule to check the finding.
        decision = await run_in_threadpool(
            manager.set_lint_decision,
            body.collection_iri, body.rule_id, body.iri, body.action, body.note,
            current_user.username,
        )
    except ValueError as e:
        code = str(e)
        if code == "unknown_collection":
            raise _lint_error(404, "collection_not_found", "Collection not found",
                              collection_iri=body.collection_iri)
        if code == "unknown_rule":
            raise _lint_error(400, "unknown_lint_rule", "Unknown lint rule", rule_id=body.rule_id)
        if code == "unknown_finding":
            raise _lint_error(404, "lint_finding_not_found", "No such finding in this collection",
                              rule_id=body.rule_id, iri=body.iri)
        raise _lint_error(400, "unknown_lint_action", "Unknown lint action", action=body.action)
    except Exception as e:
        logger.error("Error saving a lint decision: %s", e, exc_info=True)
        raise _lint_error(500, "ontology_lint_failed", "Failed to save the lint decision")
    audit_manager.log_action(
        db=db,
        username=current_user.username,
        ip_address=request.client.host if request.client else None,
        feature="semantic-models",
        action=f"LINT_{body.action.upper()}",
        success=True,
        details={"collection_iri": body.collection_iri, "rule_id": body.rule_id, "iri": body.iri},
    )
    return decision


@router.post('/knowledge/collections/{collection_iri:path}/import/conflicts')
async def detect_import_conflicts_for_collection(
    collection_iri: str,
    file: UploadFile = File(...),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Pre-check an upload for cross-scheme IRI conflicts BEFORE importing.

    Parses the uploaded file (same read as /import) and returns the typed subject
    IRIs that already live in ANOTHER scheme, so the UI can render the
    block/skip/update choice up front rather than discovering conflicts via a
    failed import. Empty list = the import is safe in any mode.

    Response: {conflicts: [{iri, existing_context, existing_label}], count}
    """
    try:
        content = await file.read()
        content_str = content.decode('utf-8')
        format = "turtle" if file.filename and file.filename.endswith('.ttl') else "xml"
        conflicts = manager.detect_import_conflicts(collection_iri, content_str, format=format)
        return {'conflicts': conflicts, 'count': len(conflicts)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error detecting import conflicts: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to detect import conflicts")


@router.post('/knowledge/collections/{collection_iri:path}/import')
async def import_to_knowledge_collection(
    collection_iri: str,
    file: UploadFile = File(...),
    conflict_mode: str = Query("block", description="Cross-scheme conflict handling: block | skip | update"),
    additive: bool = Query(False, description="Append the file's concepts as new Draft concepts even if the collection is non-empty (multi-file merge into one scheme), instead of the re-upload diff/version path."),
    current_user: CurrentUserDep = None,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Import RDF content into a collection.

    Re-upload semantics (P0-4 diff engine + P1-0 steward preview): if the target
    collection ALREADY has triples, this returns a DIFF PREVIEW (applies nothing)
    so the steward can review 'modifies N / adds M / removes K' and apply via the
    confirm endpoint. A FIRST import into an empty collection is a plain add
    (concepts stamped Draft), since there is nothing to diff against.

    additive: when True, the re-upload diff/preview path is SKIPPED even if the
    collection is non-empty — the file's concepts are appended as new Draft
    concepts (import_rdf_to_collection mints v1-as-draft per typed subject,
    idempotently). This is the multi-file "merge into one scheme" contract: every
    file must land additively as Draft, nothing gets deprecated. It bypasses only
    the SAME-scheme diff; cross-scheme IRI identity (conflict_mode) still applies.
    Response is always {mode:'imported', ...} in additive mode.

    conflict_mode governs cross-scheme IRI conflicts (an incoming IRI already
    owned by ANOTHER scheme): 'block' (default) refuses as before; 'skip' imports
    only the non-conflicting subjects; 'update' applies the file's values to the
    conflicting concept in its EXISTING scheme as a versioned update.

    Response is one of:
      - first import / additive:  {mode:'imported', success, triples_imported}
      - re-upload:                {mode:'preview', preview_token, conflict_mode, conflicts, summary, ...}
    """
    try:
        content = await file.read()
        content_str = content.decode('utf-8')

        # Determine format from filename
        format = "turtle" if file.filename and file.filename.endswith('.ttl') else "xml"

        # Does the collection already have content? If so, this is a re-upload and
        # goes through the diff-preview path instead of a blind append — UNLESS
        # additive=True (multi-file merge into one scheme), where every file must
        # append as Draft and nothing is deprecated, so we skip the diff branch.
        existing = manager.list_triples_by_context(collection_iri)
        if existing and not additive:
            from rdflib import Graph
            temp_graph = Graph()
            rdf_format = "turtle" if format in ("ttl", "turtle") else "xml"
            parse_input = clean_truncated_turtle(content_str) if rdf_format == "turtle" else content_str
            try:
                temp_graph.parse(data=parse_input, format=rdf_format)
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid {rdf_format} content: {e}")
            preview = manager.preview_upload(
                collection_iri, temp_graph, source_filename=file.filename,
                conflict_mode=conflict_mode,
            )
            return {'mode': 'preview', **preview}

        count = manager.import_rdf_to_collection(
            collection_iri=collection_iri,
            content=content_str,
            format=format,
            imported_by=current_user.email if current_user else None,
            # File-imported concepts land as Draft so they flow through review
            # before certification, matching the generator save path. Without
            # this, imported classes/properties showed no status at all.
            default_status="draft",
            source_filename=file.filename,
            conflict_mode=conflict_mode,
        )
        return {'mode': 'imported', 'success': True, 'triples_imported': count}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error importing to collection: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to import content")


@router.get('/knowledge/collections/{collection_iri:path}')
async def get_knowledge_collection(
    collection_iri: str,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get a single knowledge collection by IRI."""
    collection = manager.get_collection(collection_iri)
    if not collection:
        raise HTTPException(status_code=404, detail=f"Collection not found: {collection_iri}")
    return collection


@router.post('/knowledge/collections')
async def create_knowledge_collection(
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Create a new knowledge collection."""
    try:
        data = await request.json()
        collection = manager.create_collection(
            label=data.get('label'),
            collection_type=data.get('collection_type', 'glossary'),
            scope_level=data.get('scope_level', 'enterprise'),
            description=data.get('description'),
            parent_collection_iri=data.get('parent_collection_iri'),
            is_editable=data.get('is_editable', True),
            created_by=current_user.email,
        )
        return collection
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error creating collection: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create collection")


@router.patch('/knowledge/collections/{collection_iri:path}')
async def update_knowledge_collection(
    collection_iri: str,
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Update a knowledge collection."""
    try:
        data = await request.json()
        collection = manager.update_collection(
            collection_iri=collection_iri,
            label=data.get('label'),
            description=data.get('description'),
            scope_level=data.get('scope_level'),
            parent_collection_iri=data.get('parent_collection_iri'),
            is_editable=data.get('is_editable'),
            updated_by=current_user.email,
        )
        if not collection:
            raise HTTPException(status_code=404, detail=f"Collection not found: {collection_iri}")
        return collection
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error updating collection: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update collection")


@router.delete('/knowledge/collections/{collection_iri:path}')
async def delete_knowledge_collection(
    collection_iri: str,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Delete a knowledge collection."""
    try:
        success = manager.delete_collection(collection_iri, current_user.email)
        if not success:
            raise HTTPException(status_code=404, detail=f"Collection not found: {collection_iri}")
        return {'success': True, 'message': f"Collection deleted: {collection_iri}"}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error deleting collection: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete collection")


# ============================================================================
# CONCEPT CRUD ENDPOINTS
# ============================================================================
#
# IMPORTANT: ``/knowledge/concepts/by-iri`` (query-param) variants MUST be
# declared BEFORE the matching ``/{concept_iri:path}`` (path-param) variants in
# this file. FastAPI matches routes in declaration order, and a ``path``
# parameter greedily eats anything that follows the prefix; declaring the
# path-form first would leave ``/by-iri`` unreachable.
#
# Why two route shapes?
# Some HTTP proxies (notably the Databricks Apps proxy) decode and collapse
# ``%2F%2F`` in path segments, mangling IRIs like ``http://ontos.example.org/...``
# into ``http:/ontos.example.org/...`` before they reach FastAPI. Query-string
# values survive that transformation unchanged. The path-form routes are kept
# as deprecated aliases for backward compatibility with existing bookmarks /
# clients; new callers should use ``/by-iri?iri=<urlencoded-iri>``.


# -------- helper functions (one per logical operation) --------

def _get_concept_payload(manager: SemanticModelsManager, concept_iri: str) -> dict:
    concept = manager.get_concept(concept_iri)
    if not concept:
        raise HTTPException(status_code=404, detail=f"Concept not found: {concept_iri}")
    return concept


async def _update_concept_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    request: Request,
    updated_by: str,
) -> dict:
    try:
        data = await request.json()
        concept = manager.update_concept(
            concept_iri=concept_iri,
            label=data.get('label'),
            definition=data.get('definition'),
            concept_type=data.get('concept_type'),
            property_type=data.get('property_type'),
            domain=data.get('domain'),
            range=data.get('range'),
            synonyms=data.get('synonyms'),
            examples=data.get('examples'),
            broader_iris=data.get('broader_iris'),
            narrower_iris=data.get('narrower_iris'),
            related_iris=data.get('related_iris'),
            updated_by=updated_by,
        )
        if not concept:
            raise HTTPException(status_code=404, detail=f"Concept not found: {concept_iri}")
        return concept
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error updating concept: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update concept")


def _delete_concept_payload(
    manager: SemanticModelsManager, concept_iri: str, deleted_by: str
) -> dict:
    try:
        success = manager.delete_concept(concept_iri, deleted_by)
        if not success:
            raise HTTPException(status_code=404, detail=f"Concept not found: {concept_iri}")
        return {'success': True, 'message': f"Concept deleted: {concept_iri}"}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error deleting concept: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete concept")


async def _add_concept_owner_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    request: Request,
    assigned_by: str,
) -> dict:
    try:
        data = await request.json()
        # Accept user_email directly or extract from user_uri (e.g. "mailto:user@example.com")
        user_email = data.get('user_email')
        if not user_email:
            user_uri = data.get('user_uri', '')
            if user_uri.startswith('mailto:'):
                user_email = user_uri[len('mailto:'):]
            elif user_uri:
                user_email = user_uri
        concept = manager.add_concept_owner(
            concept_iri=concept_iri,
            user_email=user_email,
            role=data.get('role'),
            assigned_by=assigned_by,
        )
        if not concept:
            raise HTTPException(status_code=404, detail=f"Concept not found: {concept_iri}")
        return concept
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error adding owner: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to add owner")


def _remove_concept_owner_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    user_email: str,
    removed_by: str,
) -> dict:
    try:
        concept = manager.remove_concept_owner(
            concept_iri=concept_iri,
            user_email=user_email,
            removed_by=removed_by,
        )
        if not concept:
            raise HTTPException(status_code=404, detail=f"Concept not found: {concept_iri}")
        return concept
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error removing owner: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to remove owner")


async def _submit_concept_for_review_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    request: Request,
    submitted_by: str,
    submitter_username: Optional[str] = None,
) -> dict:
    try:
        try:
            data = await request.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        # The reviewer decides the review, so it can't be the author asking for
        # it (#1895 review): the username or email, trimmed, any case.
        reviewer = data.get('reviewer_email')
        if names_one_of(reviewer, identity_keys(submitted_by, submitter_username)):
            raise HTTPException(
                status_code=400,
                # code: translated by the UI (semantic-models:submitReview.errors.*)
                detail={
                    'code': 'self_review_reviewer',
                    'message': "You can't pick yourself as the reviewer; pick someone else or leave it empty.",
                    'params': {'reviewer': str(reviewer).strip()},
                },
            )
        # Real submission: computes the diff, fires the governance trigger,
        # opens a backing DataAssetReview (when a reviewer is supplied and the
        # review manager is reachable) and transitions draft -> under_review.
        result = manager.submit_concept_for_review(
            concept_iri=concept_iri,
            reviewer_email=data.get('reviewer_email'),
            submitted_by=submitted_by,
            notes=data.get('notes'),
            reset_mode=data.get('reset_approvals_on_resubmit', 'reset_all'),
        )
        return {
            'concept': result.get('concept'),
            'review_request_id': result.get('review_request_id'),
            'governed': result.get('governed', False),
        }
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error submitting for review: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to submit for review")


async def _withdraw_concept_review_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    withdrawn_by: str,
) -> dict:
    """Owner-initiated withdraw: under_review -> draft, cancel the open review."""
    try:
        result = manager.withdraw_concept_review(
            concept_iri=concept_iri,
            withdrawn_by=withdrawn_by,
        )
        return result
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error withdrawing review: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to withdraw review")


def _guard_review_bypass(
    manager: "SemanticModelsManager",
    db,
    concept_iri: str,
    target_status: str,
    current_user,
    auth_manager: AuthorizationManager,
) -> None:
    """Raise 403 if a non-admin tries to advance a governed concept past review
    (under_review -> approved/published) via a direct status flip instead of the
    review decision. Admins may override.

    Only guards when the concept's CURRENT status is ``under_review`` and the
    ``target_status`` advances it past review. Ungoverned concepts stay
    zero-friction. On any unexpected error probing the workflow subsystem we log
    and treat the concept as ungoverned (allow), matching the codebase's
    zero-friction-on-error posture.
    """
    if target_status not in ("approved", "published"):
        return

    try:
        concept = manager.get_concept(concept_iri)
    except Exception:
        concept = None
    if not concept or concept.get("status") != "under_review":
        return

    # Admins may always override the workflow.
    if auth_manager.is_user_ontos_admin(
        getattr(current_user, "groups", None), getattr(current_user, "email", None),
        getattr(current_user, "username", None),
    ):
        return

    # Non-firing existence check: is there a governing workflow for concepts?
    try:
        wfs = WorkflowsManager(db).get_workflows_for_trigger(
            trigger_type=TriggerType.ON_REQUEST_STATUS_CHANGE,
            entity_type=EntityType.ONTOLOGY_CONCEPT,
        )
        governed = bool(wfs)
    except Exception as e:
        logger.warning(
            "Review-bypass guard could not check governing workflows for %s; "
            "treating as ungoverned (allow). Error: %s",
            concept_iri, e,
        )
        governed = False

    if governed:
        raise HTTPException(
            status_code=403,
            detail=(
                "This concept is under review and governed by an approval "
                "workflow. Advance it through the review decision "
                "(approve / request changes), not a direct status change."
            ),
        )


def _set_concept_status_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    new_status: str,
    updated_by: str,
    *,
    error_verb: str,
) -> dict:
    """Shared body for ``/approve``, ``/certify``, ``/deprecate``, ``/archive``."""
    try:
        concept = manager.update_concept_status(
            concept_iri=concept_iri,
            new_status=new_status,
            updated_by=updated_by,
        )
        if not concept:
            raise HTTPException(status_code=404, detail=f"Concept not found: {concept_iri}")
        return concept
    except HTTPException:
        raise
    except ReferenceCountError as e:
        # Still-referenced concept can't be deprecated/archived via the raw
        # status path — surface the same 409 the retire gate uses.
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error %s concept: %s", error_verb, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to {error_verb} concept")


def _publish_concept_payload(
    manager: SemanticModelsManager, concept_iri: str, updated_by: str
) -> dict:
    try:
        # Auto-approve if still under_review so publish works in one step
        existing = manager.get_concept(concept_iri)
        if existing and existing.get("status") == "under_review":
            manager.update_concept_status(
                concept_iri=concept_iri,
                new_status="approved",
                updated_by=updated_by,
            )
        concept = manager.update_concept_status(
            concept_iri=concept_iri,
            new_status="published",
            updated_by=updated_by,
        )
        if not concept:
            raise HTTPException(status_code=404, detail=f"Concept not found: {concept_iri}")
        return concept
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error publishing concept: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to publish concept")


async def _promote_concept_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    request: Request,
    promoted_by: str,
) -> dict:
    try:
        data = await request.json()
        concept = manager.promote_concept(
            concept_iri=concept_iri,
            target_collection_iri=data.get('target_collection_iri'),
            deprecate_source=data.get('deprecate_source', True),
            promoted_by=promoted_by,
        )
        return concept
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error promoting concept: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to promote concept")


async def _migrate_concept_payload(
    manager: SemanticModelsManager,
    concept_iri: str,
    request: Request,
    migrated_by: str,
) -> dict:
    try:
        data = await request.json()
        concept = manager.migrate_concept(
            concept_iri=concept_iri,
            target_collection_iri=data.get('target_collection_iri'),
            delete_source=data.get('delete_source', False),
            migrated_by=migrated_by,
        )
        return concept
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error migrating concept: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to migrate concept")


# -------- coverage metrics --------

@router.get('/knowledge/coverage', response_model=CoverageResponse)
async def get_coverage_metrics(
    db: DBSessionDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
):
    """Get semantic enrichment coverage metrics per scheme.

    Returns concept count, coverage percentage (% with >=1 semantic link),
    and distinct entity counts per layer (products/contracts/assets) for each
    source_context (scheme/taxonomy).
    """
    try:
        from src.controller.semantic_links_manager import SemanticLinksManager

        semantic_links_manager = SemanticLinksManager(db, semantic_models_manager=manager)
        coverage = manager.get_coverage_metrics(semantic_links_manager)
        return coverage
    except Exception as e:
        logger.error(f"Error computing coverage metrics: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to compute coverage metrics")


@router.get(
    '/knowledge/coverage/{scheme_iri:path}/pending-suggestions',
    response_model=List[SchemePendingSuggestion],
)
async def get_scheme_pending_suggestions(
    scheme_iri: str,
    db: DBSessionDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
):
    """PENDING term-mapping suggestions whose target concept belongs to a scheme.

    Backs the Enrich Map "Review suggested matches" surface: given a coverage
    row's scheme key, return the live pending suggestions (each with its run id)
    so the reviewer can accept-all via /api/term-mappings/runs/{run_id}/decisions
    then materialise via /apply. Returns [] for an unknown/empty scheme.
    """
    try:
        return manager.get_pending_suggestions_for_scheme(db, scheme_iri)
    except Exception as e:
        logger.error(f"Error listing pending suggestions for scheme: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list pending suggestions")


# -------- tag delivery stats --------

@router.get('/knowledge/tag-delivery-stats', response_model=TagDeliveryStats)
async def get_tag_delivery_stats(
    db: DBSessionDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
):
    """Real tag-delivery stats for the Enrich Tags row: eligible concept->asset
    links, how many are pending (created since the last successful uc_tag_sync
    run), and the last run's state/time. See TagDeliveryStats for the honesty
    caveats (no per-link delivery log; edits not counted as pending)."""
    try:
        return manager.get_tag_delivery_stats(db)
    except Exception as e:
        logger.error(f"Error computing tag delivery stats: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to compute tag delivery stats")


# -------- create (no IRI in URL — already collision-free) --------

@router.post('/knowledge/concepts')
async def create_concept(
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Create a new concept in a collection."""
    try:
        data = await request.json()
        concept = manager.create_concept(
            collection_iri=data.get('collection_iri'),
            label=data.get('label'),
            definition=data.get('definition'),
            concept_type=data.get('concept_type', 'concept'),
            property_type=data.get('property_type'),
            domain=data.get('domain'),
            range=data.get('range'),
            synonyms=data.get('synonyms', []),
            examples=data.get('examples', []),
            broader_iris=data.get('broader_iris', []),
            narrower_iris=data.get('narrower_iris', []),
            related_iris=data.get('related_iris', []),
            owners=data.get('owners', []),
            created_by=current_user.email,
        )
        return concept
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error creating concept: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create concept")


# -------- /knowledge/concepts/by-iri (canonical, query-param form) --------

@router.get('/knowledge/concepts/by-iri')
async def get_concept_by_iri(
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Get a concept by IRI with all properties and governance info."""
    return _get_concept_payload(manager, concept_iri)


# A page of concept chips asks once; more IRIs than this is a client bug
MAX_CONCEPT_KIND_IRIS = 200


@router.get('/knowledge/concepts/kinds')
def get_concept_kinds(
    concept_iris: List[str] = Query(
        ..., alias="iri", min_length=1, description="Concept IRIs (repeat the parameter)",
    ),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """The kind of each concept IRI: ``{"kinds": {iri: concept_type | null}}``.

    For views that only label links by kind (the linked-concept chips, #1625). An
    IRI that isn't loaded answers ``null`` instead of the 404 of ``by-iri``, so a
    link to a missing concept costs no failed request. Blank IRIs are dropped and
    repeated ones answered once; more than MAX_CONCEPT_KIND_IRIS distinct IRIs is a 422.
    A plain ``def``: the graph scan runs in the thread pool, not on the event loop.
    """
    iris = list(dict.fromkeys(i.strip() for i in concept_iris if i and i.strip()))
    if len(iris) > MAX_CONCEPT_KIND_IRIS:
        raise HTTPException(
            status_code=422,
            detail=f"At most {MAX_CONCEPT_KIND_IRIS} distinct IRIs per request, got {len(iris)}",
        )
    return {"kinds": manager.get_concept_kinds(iris)}


@router.patch('/knowledge/concepts/by-iri')
async def update_concept_by_iri(
    request: Request,
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Update a concept's properties."""
    return await _update_concept_payload(manager, concept_iri, request, current_user.email)


@router.delete('/knowledge/concepts/by-iri')
async def delete_concept_by_iri(
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Delete a concept (draft status only)."""
    return _delete_concept_payload(manager, concept_iri, current_user.email)


@router.post('/knowledge/concepts/by-iri/owners')
async def add_concept_owner_by_iri(
    request: Request,
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Add an owner to a concept."""
    return await _add_concept_owner_payload(manager, concept_iri, request, current_user.email)


@router.delete('/knowledge/concepts/by-iri/owners/{user_email}')
async def remove_concept_owner_by_iri(
    user_email: str,
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Remove an owner from a concept."""
    return _remove_concept_owner_payload(manager, concept_iri, user_email, current_user.email)


@router.get('/knowledge/concepts/by-iri/submit-review/preview')
async def preview_submit_concept_for_review_by_iri(
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Preview whether submitting this draft for review would be governed.

    Read-only: runs the workflow MATCHING path only (fires nothing, opens no
    review, changes no status) so the submit dialog can tell the user in
    advance whether an approval workflow will gate the transition. This literal
    segment is registered ABOVE the ``/concepts/{concept_iri:path}`` catch-all
    so it is not swallowed by it.
    """
    try:
        return manager.preview_submit_for_review(concept_iri)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error previewing submit-for-review: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to preview submit for review")


@router.post('/knowledge/concepts/by-iri/submit-review')
async def submit_concept_for_review_by_iri(
    request: Request,
    current_user: CurrentUserDep,
    user_details: UserInfo = Depends(get_user_details_from_sdk),
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """Submit a concept for review.

    Writers may submit any draft. Read-only users may submit a draft they
    authored (its owners, or its creator when it has none) in an editable
    collection: the author asks for the review, the reviewer decides (#1783).
    """
    if not await has_feature_permission(
        'semantic-models', FeatureAccessLevel.READ_WRITE, user_details, request
    ):
        concept = manager.get_concept(concept_iri)
        if not manager.is_concept_author(
            concept_iri, current_user.email, concept=concept, username=current_user.username,
        ):
            raise HTTPException(
                status_code=403,
                detail="Only the concept's author or a writer can submit it for review",
            )
        # The page offers the request only in an editable collection; so does the
        # API, and a collection it can't find isn't one.
        collection_iri = (concept or {}).get('source_context')
        collection = manager.get_collection(collection_iri) if collection_iri else None
        if not collection or not collection.get('is_editable'):
            raise HTTPException(
                status_code=403,
                detail="This concept's collection is not editable",
            )
    return await _submit_concept_for_review_payload(
        manager, concept_iri, request, current_user.email, current_user.username
    )


@router.get('/knowledge/principals/suggest')
async def suggest_review_principals(
    db: DBSessionDep,
    q: str = Query('', max_length=200, description="Case-insensitive part of the e-mail or name"),
    limit: int = Query(50, ge=1, le=1000),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY)),
) -> List[dict]:
    """Users to suggest as a reviewer: team members and active business owners (#1783).

    A read-only answer for the reviewer picker, so users who can't read teams
    still get suggestions. Returns ``{email, display_name}`` only.
    """
    from src.repositories.entity_owners_repository import suggest_user_principals
    return suggest_user_principals(db, q, limit)


@router.post('/knowledge/concepts/by-iri/withdraw-review')
async def withdraw_concept_review_by_iri(
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Owner withdraws a concept from review (under_review -> draft)."""
    return await _withdraw_concept_review_payload(
        manager, concept_iri, current_user.email
    )


@router.post('/knowledge/concepts/by-iri/request-changes')
async def request_concept_changes_by_iri(
    request: Request,
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Reviewer sends an under-review concept back to the owner (the ping-pong
    send-back): under_review -> draft, carrying the reviewer's comment. Works
    without a workflow (the ungoverned review track)."""
    try:
        try:
            data = await request.json()
        except Exception:
            data = {}
        result = manager.apply_review_decision(
            concept_iri=concept_iri,
            decision="changes_requested",
            decided_by=current_user.email,
            comments=(data or {}).get("comments") or (data or {}).get("reason"),
        )
        return result.get("concept") if isinstance(result, dict) else result
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error requesting changes on concept: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to request changes")


@router.post('/knowledge/concepts/by-iri/approve')
async def approve_concept_by_iri(
    request: Request,
    current_user: CurrentUserDep,
    db: DBSessionDep,
    auth_manager: AuthorizationManagerDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Approve a concept that is under review.

    Optional JSON body ``{"comments": "..."}``; the decision (plus comment, if
    any) is mirrored into the concept's comment timeline."""
    _guard_review_bypass(manager, db, concept_iri, "approved", current_user, auth_manager)
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    concept = _set_concept_status_payload(
        manager, concept_iri, "approved", current_user.email, error_verb="approve"
    )
    manager.record_review_decision_comment(
        concept_iri, "approved", current_user.email,
        data.get("comments") or data.get("reason"),
    )
    return concept


@router.post('/knowledge/concepts/by-iri/publish')
async def publish_concept_by_iri(
    current_user: CurrentUserDep,
    db: DBSessionDep,
    auth_manager: AuthorizationManagerDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Publish an approved concept (auto-approves if under_review)."""
    _guard_review_bypass(manager, db, concept_iri, "published", current_user, auth_manager)
    return _publish_concept_payload(manager, concept_iri, current_user.email)


@router.post('/knowledge/concepts/by-iri/certify')
async def certify_concept_by_iri(
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.ADMIN))
) -> dict:
    """Certify a published concept."""
    return _set_concept_status_payload(
        manager, concept_iri, "certified", current_user.email, error_verb="certify"
    )


@router.post('/knowledge/concepts/by-iri/deprecate')
async def deprecate_concept_by_iri(
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Deprecate a concept."""
    return _set_concept_status_payload(
        manager, concept_iri, "deprecated", current_user.email, error_verb="deprecate"
    )


@router.post('/knowledge/concepts/by-iri/archive')
async def archive_concept_by_iri(
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Archive a deprecated concept."""
    return _set_concept_status_payload(
        manager, concept_iri, "archived", current_user.email, error_verb="archive"
    )


@router.post('/knowledge/concepts/by-iri/promote')
async def promote_concept_by_iri(
    request: Request,
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Promote a concept to a higher-scope collection."""
    return await _promote_concept_payload(manager, concept_iri, request, current_user.email)


@router.post('/knowledge/concepts/by-iri/migrate')
async def migrate_concept_by_iri(
    request: Request,
    current_user: CurrentUserDep,
    concept_iri: str = Query(..., alias="iri", min_length=1, description="Concept IRI"),
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """Migrate a concept to a different collection."""
    return await _migrate_concept_payload(manager, concept_iri, request, current_user.email)


# -------- DEPRECATED path-form routes (kept for backward compatibility) --------
# See module-level note above about why these are deprecated. New callers
# should use the ``/by-iri`` variants declared above.

@router.get('/knowledge/concepts/{concept_iri:path}', deprecated=True)
async def get_concept(
    concept_iri: str,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_ONLY))
) -> dict:
    """DEPRECATED: use ``GET /knowledge/concepts/by-iri?iri=<urlencoded-iri>``."""
    return _get_concept_payload(manager, concept_iri)


@router.patch('/knowledge/concepts/{concept_iri:path}', deprecated=True)
async def update_concept(
    concept_iri: str,
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``PATCH /knowledge/concepts/by-iri?iri=<urlencoded-iri>``."""
    return await _update_concept_payload(manager, concept_iri, request, current_user.email)


# Declared before DELETE ``/{concept_iri:path}``, which also matches
# ``<iri>/owners/<email>``: the first matching route wins.
@router.delete('/knowledge/concepts/{concept_iri:path}/owners/{user_email}', deprecated=True)
async def remove_concept_owner(
    concept_iri: str,
    user_email: str,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``DELETE /knowledge/concepts/by-iri/owners/{user_email}?iri=<urlencoded-iri>``."""
    # A concept whose own IRI ends in ``/owners/<x>`` is still deleted, as
    # DELETE ``/{concept_iri:path}`` did before this route took the URL
    whole_iri = f"{concept_iri}/owners/{user_email}"
    if not manager.get_concept(concept_iri) and manager.get_concept(whole_iri):
        return _delete_concept_payload(manager, whole_iri, current_user.email)
    return _remove_concept_owner_payload(manager, concept_iri, user_email, current_user.email)


@router.delete('/knowledge/concepts/{concept_iri:path}', deprecated=True)
async def delete_concept(
    concept_iri: str,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``DELETE /knowledge/concepts/by-iri?iri=<urlencoded-iri>``."""
    return _delete_concept_payload(manager, concept_iri, current_user.email)


@router.post('/knowledge/concepts/{concept_iri:path}/owners', deprecated=True)
async def add_concept_owner(
    concept_iri: str,
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/owners?iri=<urlencoded-iri>``."""
    return await _add_concept_owner_payload(manager, concept_iri, request, current_user.email)


@router.post('/knowledge/concepts/{concept_iri:path}/submit-review', deprecated=True)
async def submit_concept_for_review(
    concept_iri: str,
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/submit-review?iri=<urlencoded-iri>``."""
    return await _submit_concept_for_review_payload(
        manager, concept_iri, request, current_user.email, current_user.username
    )


@router.post('/knowledge/concepts/{concept_iri:path}/approve', deprecated=True)
async def approve_concept(
    concept_iri: str,
    current_user: CurrentUserDep,
    db: DBSessionDep,
    auth_manager: AuthorizationManagerDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/approve?iri=<urlencoded-iri>``."""
    _guard_review_bypass(manager, db, concept_iri, "approved", current_user, auth_manager)
    return _set_concept_status_payload(
        manager, concept_iri, "approved", current_user.email, error_verb="approve"
    )


@router.post('/knowledge/concepts/{concept_iri:path}/publish', deprecated=True)
async def publish_concept(
    concept_iri: str,
    current_user: CurrentUserDep,
    db: DBSessionDep,
    auth_manager: AuthorizationManagerDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/publish?iri=<urlencoded-iri>``."""
    _guard_review_bypass(manager, db, concept_iri, "published", current_user, auth_manager)
    return _publish_concept_payload(manager, concept_iri, current_user.email)


@router.post('/knowledge/concepts/{concept_iri:path}/certify', deprecated=True)
async def certify_concept(
    concept_iri: str,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.ADMIN))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/certify?iri=<urlencoded-iri>``."""
    return _set_concept_status_payload(
        manager, concept_iri, "certified", current_user.email, error_verb="certify"
    )


@router.post('/knowledge/concepts/{concept_iri:path}/deprecate', deprecated=True)
async def deprecate_concept(
    concept_iri: str,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/deprecate?iri=<urlencoded-iri>``."""
    return _set_concept_status_payload(
        manager, concept_iri, "deprecated", current_user.email, error_verb="deprecate"
    )


@router.post('/knowledge/concepts/{concept_iri:path}/archive', deprecated=True)
async def archive_concept(
    concept_iri: str,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/archive?iri=<urlencoded-iri>``."""
    return _set_concept_status_payload(
        manager, concept_iri, "archived", current_user.email, error_verb="archive"
    )


@router.post('/knowledge/concepts/{concept_iri:path}/promote', deprecated=True)
async def promote_concept(
    concept_iri: str,
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/promote?iri=<urlencoded-iri>``."""
    return await _promote_concept_payload(manager, concept_iri, request, current_user.email)


@router.post('/knowledge/concepts/{concept_iri:path}/migrate', deprecated=True)
async def migrate_concept(
    concept_iri: str,
    request: Request,
    current_user: CurrentUserDep,
    manager: SemanticModelsManager = Depends(get_semantic_models_manager),
    _: bool = Depends(PermissionChecker('semantic-models', FeatureAccessLevel.READ_WRITE))
) -> dict:
    """DEPRECATED: use ``POST /knowledge/concepts/by-iri/migrate?iri=<urlencoded-iri>``."""
    return await _migrate_concept_payload(manager, concept_iri, request, current_user.email)


def register_routes(app):
    """Register routes with the app"""
    app.include_router(router)
    logger.info("Semantic models routes registered")