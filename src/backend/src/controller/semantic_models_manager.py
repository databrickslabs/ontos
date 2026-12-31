from typing import List, Optional, Dict, Any, Set, Tuple
from pathlib import Path
from datetime import datetime, timedelta, timezone
from rdflib import Graph, ConjunctiveGraph, Dataset
from rdflib.namespace import RDF, RDFS, SKOS, OWL
from rdflib import URIRef, Literal, Namespace, BNode

# Ontos application ontology namespace
ONTOS = Namespace("http://ontos.app/ontology#")

# Dublin Core Terms + PROV — used for 2B split lineage links (P0-6 safe transition):
# dct:isReplacedBy (old->new), dct:replaces (new->old), prov:wasRevisionOf (new->old).
DCT = Namespace("http://purl.org/dc/terms/")
PROV = Namespace("http://www.w3.org/ns/prov#")

# XSD namespace for datatype handling
from rdflib.namespace import XSD
from sqlalchemy.orm import Session
import signal
import threading
import time
from contextlib import contextmanager
import json
import re
import shutil
import urllib.parse
from filelock import FileLock

from src.db_models.semantic_models import SemanticModelDb
from src.db_models.concept_versions import ConceptVersionDb
from src.models.semantic_models import (
    SemanticModel as SemanticModelApi,
    SemanticModelCreate,
    SemanticModelUpdate,
    SemanticModelPreview,
    CoverageSchemeRow,
    CoverageResponse,
    SchemePendingSuggestion,
)
from src.models.ontology import (
    OntologyConcept,
    OntologyProperty,
    SemanticModel as SemanticModelOntology,
    ConceptHierarchy,
    TaxonomyStats,
    ConceptSearchResult
)
from src.repositories.semantic_models_repository import semantic_models_repo
from src.controller.concept_alignment.types import CONCEPT_ALIGNMENT_CONTEXT
from src.repositories.rdf_triples_repository import rdf_triples_repo
from src.repositories.app_settings_repository import app_settings_repo
from src.common.app_state import get_app_state_manager
from src.common.logging import get_logger
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
from src.common.search_registry import searchable_asset
from src.common.sparql_validator import SPARQLQueryValidator
from src.utils.semantic_model_title_candidates import (
    best_display_title_from_graph,
    extract_title_candidates,
    humanize_rdf_filename,
)
from src.utils.rdf_serialization_display import serialization_label_for_stored_model
from src.owl.owl_parser import clean_truncated_turtle


logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Concept-type resolution helpers
# ---------------------------------------------------------------------------
#
# A user-facing concept_type ("concept" | "class" | "property" | "individual" |
# "term") maps onto a small set of canonical RDF types we emit when we create
# or update a concept. Property concepts also carry a property_type
# ("object" | "datatype" | "annotation") which selects the OWL property
# subclass.
#
# We need a single source of truth for two reasons:
#   1. ``create_concept``/``update_concept`` must write the correct rdf:type
#      triples (the bug fix that motivated this module — properties were being
#      silently stored as skos:Concept).
#   2. ``get_concept`` and ``get_concept_details`` must reverse that mapping so
#      the UI badge matches what the user picked. The previous detection logic
#      only knew about skos:Concept / rdfs:Class / owl:Class / owl:ObjectProperty
#      and defaulted to "concept" or "individual" for everything else.

# Bundled ontologies (``data/taxonomies/*.ttl``) have no semantic_models row, so the
# ones an admin switched off are kept as a JSON list of file stems in app_settings.
DISABLED_BUNDLED_TAXONOMIES_KEY = "SEMANTIC_MODELS_DISABLED_BUNDLED"
# Bundled ontologies the app itself reads (asset types come from the Ontos
# ontology, see OntologySchemaManager.BASE_ONTOLOGY_CONTEXT), so they stay on.
REQUIRED_BUNDLED_TAXONOMIES = frozenset({"ontos-ontology"})

_VALID_CONCEPT_TYPES = {"concept", "class", "property", "individual", "term"}
_VALID_PROPERTY_TYPES = {"object", "datatype", "annotation"}


def _normalise_concept_type(concept_type: Optional[str]) -> str:
    """Coerce a user-supplied concept_type to a known value."""
    ct = (concept_type or "concept").strip().lower()
    return ct if ct in _VALID_CONCEPT_TYPES else "concept"


def _normalise_property_type(property_type: Optional[str]) -> str:
    """Coerce a user-supplied property_type to a known value (defaults object)."""
    pt = (property_type or "object").strip().lower()
    return pt if pt in _VALID_PROPERTY_TYPES else "object"


# RDF/RDFS/OWL/SKOS vocabulary namespaces. Terms under these (owl:Class,
# owl:Thing, rdfs:Resource, skos:Concept, ...) are meta/vocabulary IRIs and are
# NEVER valid parent concepts. Bad data can attach e.g. `skos:broader owl:Class`
# to a concept; every parent-list read path must filter these out.
_VOCAB_PARENT_PREFIXES = (
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "http://www.w3.org/2000/01/rdf-schema#",
    "http://www.w3.org/2004/02/skos/core#",
    "http://www.w3.org/2002/07/owl#",
)


def _is_vocab_iri(iri) -> bool:
    """True if ``iri`` is an RDF/RDFS/OWL/SKOS vocabulary term (never a parent)."""
    return any(str(iri).startswith(p) for p in _VOCAB_PARENT_PREFIXES)


# Every predicate that expresses a direct "parent" link. Writers pick ONE per
# concept type (see ``_parent_predicate_for_type``) so an OWL class gets
# rdfs:subClassOf, an OWL property rdfs:subPropertyOf and a SKOS concept/term
# skos:broader. Readers accept ALL of them so legacy data (e.g. a class that
# was written with skos:broader before this rule) keeps showing its parent.
_PARENT_PREDICATES = (RDFS.subClassOf, RDFS.subPropertyOf, SKOS.broader)


_PARENT_PREDICATE_STRS = frozenset(str(p) for p in _PARENT_PREDICATES)


def _parent_predicate_for_type(concept_type: Optional[str]) -> URIRef:
    """The predicate used to WRITE a parent link for ``concept_type``."""
    ct = _normalise_concept_type(concept_type)
    if ct == "class":
        return RDFS.subClassOf
    if ct == "property":
        return RDFS.subPropertyOf
    return SKOS.broader


def _sanitize_context_name(name: str) -> str:
    """Sanitize a name for use in URN context identifiers.
    
    Replaces special characters that are problematic in URNs with safe alternatives.
    Preserves human readability while ensuring valid URN syntax.
    
    Args:
        name: The original name (e.g., filename like "my_ontology.ttl")
    
    Returns:
        Sanitized name safe for use in URN (e.g., "my_ontology.ttl")
    """
    import re
    # Replace spaces with underscores
    sanitized = name.replace(' ', '_')
    # Remove or replace characters that are problematic in URNs
    # Keep alphanumeric, underscores, hyphens, and dots
    sanitized = re.sub(r'[^a-zA-Z0-9_.\-]', '_', sanitized)
    # Collapse multiple underscores
    sanitized = re.sub(r'_+', '_', sanitized)
    # Remove leading/trailing underscores
    sanitized = sanitized.strip('_')
    # Ensure we have a valid name (fallback if empty)
    if not sanitized:
        sanitized = "unnamed"
    return sanitized


@contextmanager
def timeout(seconds: int):
    """Context manager for query timeout using signals.
    
    Note: This only works on Unix-like systems. On Windows, this will
    not enforce a timeout but will still allow the query to execute.
    """
    def timeout_handler(signum, frame):
        raise TimeoutError("Query execution timeout")
    
    # Only set up signal handler on Unix-like systems
    if hasattr(signal, 'SIGALRM'):
        original_handler = signal.signal(signal.SIGALRM, timeout_handler)
        signal.alarm(seconds)
        try:
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, original_handler)
    else:
        # On Windows or systems without SIGALRM, just yield without timeout
        logger.warning("Query timeout not available on this platform")
        yield


class CachedResult:
    """Simple cache entry with TTL"""
    def __init__(self, value: Any, ttl_seconds: int = 300):
        self.value = value
        self.expires_at = datetime.now() + timedelta(seconds=ttl_seconds)

    def is_valid(self) -> bool:
        return datetime.now() < self.expires_at


class ReferenceCountError(Exception):
    """Raised when a concept cannot be retired because it is still referenced (P0-6).

    Carries the live reference ``count`` so the route can surface it in the 409.
    """
    def __init__(self, message: str, count: int = 0):
        super().__init__(message)
        self.count = count


# Case-insensitive "contains" on the IRI or label. The search text is bound to
# ?text_filter (see _text_filter_bindings), never written into the query, so
# quotes, braces, backslashes or newlines in it can't change the query.
_TEXT_FILTER = (
    'FILTER(CONTAINS(LCASE(STR({subject})), LCASE(STR(?text_filter))) '
    '|| CONTAINS(LCASE(STR(?label)), LCASE(STR(?text_filter))))'
)


def _text_filter_bindings(text_filter: str) -> Dict[str, Any]:
    """The ``bindings`` for a query using ``_TEXT_FILTER`` (none for an empty text)."""
    return {'text_filter': Literal(text_filter)} if text_filter.strip() else {}


class ConceptNameIndex:
    """Concept IRIs by IRI, label and local name (see ``concept_name_index``)."""

    def __init__(self, concepts: set, labels: Dict[str, set], local_names: Dict[str, set]):
        self._concepts = concepts
        self._labels = labels
        self._local_names = local_names

    def find(self, value: str) -> List[str]:
        """The IRIs ``value`` names: the IRI itself, else by label, else by local name."""
        value = (value or '').strip()
        if not value:
            return []
        if value in self._concepts:
            return [value]
        needle = value.casefold()
        return sorted(self._labels.get(needle) or self._local_names.get(needle) or ())


def collect_label_maps(graph: Any, node: Any) -> Dict[str, Dict[str, str]]:
    """Language-keyed skos:prefLabel / rdfs:label maps of a resource, kept apart.

    When one language has several literals of the same kind, the smallest value
    wins so the result does not depend on graph iteration order.
    """
    maps: Dict[str, Dict[str, str]] = {}
    for name, pred in (('prefLabel', SKOS.prefLabel), ('rdfsLabel', RDFS.label)):
        by_lang: Dict[str, str] = {}
        for lit in graph.objects(node, pred):
            lang = getattr(lit, 'language', None) or ''
            value = str(lit)
            if lang not in by_lang or value < by_lang[lang]:
                by_lang[lang] = value
        maps[name] = by_lang
    return maps


def merge_label_maps(maps: Dict[str, Dict[str, str]]) -> Dict[str, str]:
    """Legacy merged dict: prefLabel first, rdfs:label fills missing languages."""
    merged = dict(maps['prefLabel'])
    for lang, value in maps['rdfsLabel'].items():
        merged.setdefault(lang, value)
    return merged


@searchable_asset
class SemanticModelsManager(SearchableAsset):
    def __init__(self, db: Session, data_dir: Optional[Path] = None):
        self._db = db
        self._data_dir = data_dir or Path(__file__).parent.parent / "data"
        # Use ConjunctiveGraph to support named graphs/contexts
        self._graph = ConjunctiveGraph()
        # Cache for expensive operations (TTL: 5 minutes)
        self._cache: Dict[str, CachedResult] = {}
        # In-memory caches populated during rebuild — always authoritative
        # when set, bypassing the file-based persistent cache.
        self._cached_concepts: Optional[List[OntologyConcept]] = None
        self._cached_taxonomies: Optional[List] = None
        self._cached_stats: Optional[TaxonomyStats] = None
        # Titles of bundled ontology files, read on demand (see bundled_taxonomy_display_name).
        self._bundled_titles: Dict[str, Optional[str]] = {}
        # P0-8 graph freshness: when the served in-memory graph was last (re)built
        # or targeted-patched. Advanced on every rebuild AND every targeted write
        # (create/update/publish/deprecate/retire all route through
        # _invalidate_cache). Surfaced via graph_freshness() / the /graph endpoints.
        self._graph_last_refreshed: datetime = datetime.now(timezone.utc)
        logger.info(f"SemanticModelsManager initialized with data_dir: {self._data_dir}")
        # Load file-based taxonomies immediately
        try:
            self.rebuild_graph_from_enabled()
        except Exception as e:
            logger.error(f"Failed to rebuild graph during initialization: {e}")

    def bundled_taxonomy_file_size_bytes(self, taxonomy_name: str) -> Optional[int]:
        """Byte size of shipped ``taxonomies/{name}.ttl`` when that file exists."""
        path = self._data_dir / "taxonomies" / f"{taxonomy_name}.ttl"
        try:
            if path.is_file():
                return path.stat().st_size
        except OSError:
            logger.debug("Could not stat bundled taxonomy file", exc_info=True)
        return None

    def bundled_taxonomy_names(self) -> List[str]:
        """File stems of the ontologies shipped in ``data/taxonomies/``, sorted."""
        taxonomy_dir = self._data_dir / "taxonomies"
        try:
            if taxonomy_dir.is_dir():
                return sorted(f.stem for f in taxonomy_dir.glob("*.ttl") if f.is_file())
        except OSError:
            logger.debug("Could not list bundled taxonomy files", exc_info=True)
        return []

    def bundled_taxonomy_display_name(self, name: str) -> Optional[str]:
        """Title of a bundled ontology read from its file, for one that is
        switched off and so has no context in the graph to take it from."""
        if name in self._bundled_titles:
            return self._bundled_titles[name]
        path = self._data_dir / "taxonomies" / f"{name}.ttl"
        try:
            g = Graph()
            g.parse(path.as_posix(), format="turtle")
            title = best_display_title_from_graph(g)
        except Exception:
            logger.debug("Could not read the title of bundled ontology %s", name, exc_info=True)
            return None
        self._bundled_titles[name] = title
        return title

    def _read_disabled_bundled(self) -> set:
        """Stored stems of switched-off bundled ontologies. Raises on a database error."""
        raw = app_settings_repo.get_by_key(self._db, DISABLED_BUNDLED_TAXONOMIES_KEY)
        if not raw:
            return set()
        try:
            names = json.loads(raw)
        except ValueError:
            logger.warning("Ignoring malformed %s setting", DISABLED_BUNDLED_TAXONOMIES_KEY)
            return set()
        if not isinstance(names, list):
            return set()
        return {n for n in names if isinstance(n, str)}

    def disabled_bundled_taxonomies(self) -> set:
        """Stems of the bundled ontologies that are switched off. Only names of
        files that still ship count, and never a required one."""
        try:
            stored = self._read_disabled_bundled()
        except Exception as e:
            logger.warning(f"Could not read disabled bundled ontologies: {e}")
            # The singleton session would otherwise stay in a failed transaction.
            try:
                self._db.rollback()
            except Exception:
                logger.debug("Rollback after the failed read also failed", exc_info=True)
            return set()
        return (stored & set(self.bundled_taxonomy_names())) - REQUIRED_BUNDLED_TAXONOMIES

    def set_bundled_taxonomy_enabled(self, name: str, enabled: bool) -> bool:
        """Switch a bundled ontology on or off. The caller rebuilds the graph.

        Returns False when ``name`` is not a bundled ontology. Raises ValueError
        for one the app needs (``REQUIRED_BUNDLED_TAXONOMIES``).
        """
        bundled = self.bundled_taxonomy_names()
        if name not in bundled:
            return False
        if name in REQUIRED_BUNDLED_TAXONOMIES:
            raise ValueError(f"The bundled ontology '{name}' is required and cannot be disabled.")
        # Read strictly: on a read error, saving would drop the other choices.
        disabled = self._read_disabled_bundled() & set(bundled)
        if enabled:
            disabled.discard(name)
        else:
            disabled.add(name)
        app_settings_repo.set(self._db, DISABLED_BUNDLED_TAXONOMIES_KEY, json.dumps(sorted(disabled)))
        return True

    def list(self) -> List[SemanticModelApi]:
        items = semantic_models_repo.get_multi(self._db)
        return [self._to_api(m) for m in items]

    def get(self, model_id: str) -> Optional[SemanticModelApi]:
        m = semantic_models_repo.get(self._db, id=model_id)
        return self._to_api(m) if m else None

    def create(self, data: SemanticModelCreate, created_by: Optional[str]) -> SemanticModelApi:
        # Validate content can be parsed BEFORE creating DB record to avoid dead rows
        temp_graph = None
        fmt = None
        if data.content_text:
            try:
                temp_graph = Graph()
                # Detect format from content - Turtle content starts with @prefix or @base
                content_stripped = data.content_text.strip()
                if content_stripped.startswith('@prefix') or content_stripped.startswith('@base'):
                    fmt = 'turtle'
                elif content_stripped.startswith('{') or content_stripped.startswith('['):
                    fmt = 'json-ld'
                elif content_stripped.startswith('<?xml') or content_stripped.startswith('<rdf:RDF'):
                    fmt = 'xml'
                else:
                    # Default based on format field
                    fmt = 'turtle' if data.format in ('skos', 'rdfs') else 'xml'
                content_for_parse = (
                    clean_truncated_turtle(data.content_text)
                    if fmt == 'turtle'
                    else data.content_text
                )
                temp_graph.parse(data=content_for_parse, format=fmt)
                
                if len(temp_graph) == 0:
                    raise ValueError("Content parsed but contains no triples")
                    
                logger.info(f"Validated content: {len(temp_graph)} triples in {fmt} format")
            except Exception as e:
                logger.error(f"Failed to parse semantic model content: {e}")
                raise ValueError(f"Invalid ontology content: {e}")
        
        # Now create DB record since content is valid
        db_obj = semantic_models_repo.create(self._db, obj_in=data)
        if created_by:
            db_obj.created_by = created_by
            db_obj.updated_by = created_by
            self._db.add(db_obj)
        self._db.flush()
        self._db.refresh(db_obj)
        
        # Import triples to rdf_triples table (already validated above)
        if temp_graph is not None and len(temp_graph) > 0:
            try:
                sanitized_name = _sanitize_context_name(db_obj.name)
                context_name = f"urn:semantic-model:{sanitized_name}"
                self._import_graph_to_db(
                    graph=temp_graph,
                    context_name=context_name,
                    source_type='upload',
                    source_identifier=db_obj.name,
                    created_by=created_by,
                )
            except Exception as e:
                # Rollback the DB record since import failed
                logger.error(f"Failed to import triples, rolling back: {e}")
                self._db.rollback()
                raise ValueError(f"Failed to import triples: {e}")
        
        self._db.commit()  # Persist changes immediately since manager uses singleton session
        return self._to_api(db_obj)

    def update(self, model_id: str, update: SemanticModelUpdate, updated_by: Optional[str]) -> Optional[SemanticModelApi]:
        db_obj = semantic_models_repo.get(self._db, id=model_id)
        if not db_obj:
            return None
        patch = update.model_dump(exclude_unset=True) if hasattr(update, "model_dump") else update.dict(exclude_unset=True)
        if patch.get("name") is not None and patch["name"] != db_obj.name:
            raise ValueError(
                "Renaming semantic models (name) is not allowed because it would break the RDF graph context. "
                "Use display_name for a custom title."
            )
        patch.pop("name", None)
        if "display_name" in patch:
            raw = patch["display_name"]
            patch["display_name"] = None if raw is None or str(raw).strip() == "" else str(raw).strip()
        if not patch:
            return self._to_api(db_obj)
        update_for_repo = SemanticModelUpdate(**patch)
        updated = semantic_models_repo.update(self._db, db_obj=db_obj, obj_in=update_for_repo)
        if updated_by:
            updated.updated_by = updated_by
            self._db.add(updated)
        self._db.flush()
        self._db.refresh(updated)
        self._db.commit()  # Persist changes immediately since manager uses singleton session
        return self._to_api(updated)

    def get_title_candidates(self, model_id: str) -> Optional[List[dict]]:
        """Return suggested titles for a model, or None if the model is not found.

        Sources, in priority order:
          1. ``owl:Ontology`` / ``skos:ConceptScheme`` header literals
             (``rdfs:label``, ``skos:prefLabel``, ``dcterms:title``, ``dc:title``).
          2. A humanized version of the original filename
             (``pizza.owl`` → ``Pizza``) so the user always has a sensible
             non-custom option in the title-edit dialog.
        """
        db_obj = semantic_models_repo.get(self._db, id=model_id)
        if not db_obj:
            return None
        candidates = extract_title_candidates(db_obj.content_text or "", db_obj.format)
        source_filename = db_obj.original_filename or db_obj.name
        humanized = humanize_rdf_filename(source_filename) if source_filename else ""
        if humanized and humanized != source_filename and not any(
            (c.get("text") or "").strip() == humanized for c in candidates
        ):
            candidates.append({
                "iri": f"file:{source_filename}",
                "kind": "filename",
                "text": humanized,
            })
        return candidates

    def replace_content(self, model_id: str, content_text: str, original_filename: Optional[str], content_type: Optional[str], size_bytes: Optional[int], updated_by: Optional[str], auto_apply: bool = False) -> Any:
        """Handle a file (re-)upload for an existing semantic model.

        P1-0 change: a re-upload of a model that ALREADY has stored triples no
        longer auto-applies the diff. It now returns a PREVIEW (via
        ``preview_upload``) and applies NOTHING until the steward confirms with
        the returned ``preview_token``. Pass ``auto_apply=True`` to preserve the
        old non-interactive behaviour (diff applied inline, returns the model
        API) for any programmatic caller that needs it.

        Returns a preview dict (interactive re-upload), or a ``SemanticModelApi``
        (first-ever upload, or ``auto_apply=True``).
        """
        db_obj = semantic_models_repo.get(self._db, id=model_id)
        if not db_obj:
            return None
        db_obj.content_text = content_text
        if original_filename is not None:
            db_obj.original_filename = original_filename
        if content_type is not None:
            db_obj.content_type = content_type
        if size_bytes is not None:
            db_obj.size_bytes = str(size_bytes)
        if updated_by:
            db_obj.updated_by = updated_by
        self._db.add(db_obj)
        self._db.flush()
        self._db.refresh(db_obj)
        
        # Update rdf_triples. Re-upload is a BULK VERSIONING EVENT (P0-4), not a
        # blind delete-replace: when this model already has stored triples we
        # diff the incoming graph against them and mint versions per concept
        # (unchanged=no-op, modified=v2, new=v1, removed=deprecate). A byte-
        # identical re-upload mints ZERO new versions (URDNA2015 canonicalization
        # in the diff engine). A FIRST-EVER upload (no prior context) has nothing
        # to diff, so it stays on the plain import path.
        sanitized_name = _sanitize_context_name(db_obj.name)
        context_name = f"urn:semantic-model:{sanitized_name}"

        # Parse the incoming content once.
        temp_graph = Graph()
        fmt = 'turtle' if db_obj.format == 'skos' else 'xml'
        content_for_parse = (
            clean_truncated_turtle(content_text) if fmt == 'turtle' else content_text
        )
        temp_graph.parse(data=content_for_parse, format=fmt)

        has_prior_context = rdf_triples_repo.context_exists(self._db, context_name)
        if has_prior_context:
            # Commit the semantic-model row edits (content_text etc.) first so
            # they are not left uncommitted.
            self._db.commit()
            if auto_apply:
                # Legacy non-interactive path: diff + apply inline.
                self.apply_upload_as_versioning_event(context_name, temp_graph, actor=updated_by)
                self._db.refresh(db_obj)
                return self._to_api(db_obj)
            # P1-0 interactive path: build a PREVIEW and apply NOTHING. The
            # steward confirms via confirm_upload(preview_token) to apply.
            return self.preview_upload(context_name, temp_graph)

        # First-ever upload for this model: nothing to diff, plain import.
        try:
            self._import_graph_to_db(
                graph=temp_graph,
                context_name=context_name,
                source_type='upload',
                source_identifier=db_obj.name,
                created_by=updated_by,
            )
        except Exception as e:
            logger.warning(f"Failed to update semantic model triples in database: {e}")

        self._db.commit()  # Persist changes immediately since manager uses singleton session
        return self._to_api(db_obj)

    # ------------------------------------------------------------------
    # P0-4: file re-upload as a bulk versioning event (diff + orchestrate)
    # ------------------------------------------------------------------
    def _selfheal_orphaned_concept_versions(self, concept_iri: str, context_name: str) -> None:
        """Delete leftover concept_version rows for an IRI when the concept has
        ZERO rdf_triples in this context (an orphan).

        Same guard ``create_concept`` uses: version rows can be left behind by a
        deleted scheme, a prior failed upload, or the same file-native IRI reused
        in another context. Left in place they collide with
        ``uq_concept_version_iri_version`` / ``uq_concept_version_current_per_iri``
        on the next ``create_version`` and 500 the diff-apply. NEVER delete when
        the subject genuinely has triples in this context — that would destroy a
        real concept's history.
        """
        from src.repositories.concept_versions_repository import concept_versions_repo

        if not concept_versions_repo.list_versions(self._db, concept_iri):
            return
        subject_triples = [
            t for t in rdf_triples_repo.list_by_subject(self._db, concept_iri)
            if t.context_name == context_name
        ]
        if not subject_triples:
            logger.warning(
                f"Self-healing orphaned concept_version rows for {concept_iri} "
                f"(no rdf_triples in context {context_name})"
            )
            concept_versions_repo.delete_by_iri(self._db, concept_iri)

    def _mint_new_concept_version(
        self,
        concept_iri: str,
        context_name: str,
        *,
        actor: Optional[str] = None,
        status: str = "active",
    ) -> ConceptVersionDb:
        """The ONLY sanctioned way to create the FIRST concept_version for a
        (possibly-recreated) concept. Self-heals orphaned leftover version rows for
        the IRI (guarded: only when zero rdf_triples for the subject in context),
        then mints the next free version (max_version+1) as is_current=True. Callers
        never compute a version number or worry about collisions.

        NOT for publishing a further version (v2+): ``publish_concept_version``
        demotes the current row first and must reuse ``create_version`` directly —
        it deliberately does NOT go through here (this helper would reuse an
        existing current row, which publish has already demoted).
        """
        from src.repositories.concept_versions_repository import concept_versions_repo

        self._selfheal_orphaned_concept_versions(concept_iri, context_name)
        existing_current = concept_versions_repo.get_current(self._db, concept_iri)
        if existing_current is not None:
            # A real concept is already versioned (not an orphan) -> reuse its
            # current row instead of colliding on a fresh v1.
            return existing_current
        next_version = concept_versions_repo.max_version(self._db, concept_iri) + 1
        return concept_versions_repo.create_version(
            self._db,
            iri=concept_iri,
            version=next_version,
            is_current=True,
            status=status,
            created_by=actor,
        )

    def _ensure_concept_version_v1(
        self, concept_iri: str, context_name: str, actor: Optional[str], status: str = "active"
    ) -> None:
        """Lazily mint a v1 concept_version for a concept that has none.

        Concepts that arrived via a raw file import (``_import_graph_to_db``)
        never got a ``concept_version`` row — only ``create_concept`` mints one.
        Before a diff-driven publish can bump such a concept to v2 we must give
        it its v1, owning the subject's currently-unowned triples (subject-IRI
        ownership rule, P0-1). Idempotent: no-op if a current version exists.

        ``status`` defaults to "active" (the versioning-event path needs a
        frozen/active v1). The file-import path passes status="draft" so
        imported concepts get a v1 that matches their governance status.
        """
        # Route through the single new-concept mint chokepoint: it is idempotent
        # (reuses the current row when one already exists), self-heals true
        # orphans, and never collides on the version number.
        v1 = self._mint_new_concept_version(
            concept_iri, context_name, actor=actor, status=status
        )
        rdf_triples_repo.reassign_subject_to_concept_version(
            self._db, concept_iri, v1.id, context_name=context_name
        )

    def _import_new_concept_from_graph(
        self, concept_iri: str, incoming_graph, context_name: str, actor: Optional[str]
    ) -> None:
        """Insert a brand-new concept's triples (v1) from the incoming graph.

        Preserves the concept's FILE-NATIVE IRI (unlike ``create_concept`` which
        fabricates ``collection/slug`` IRIs) so a re-upload keeps the ontology's
        own identifiers stable. Mints a v1 concept_version (same mechanic as
        ``create_concept``) and stamps every inserted triple with it. The
        subject's blank-node closure (owl:Restriction subgraphs etc.) is walked
        and skolemized so OWL class expressions survive.
        """
        subj = URIRef(concept_iri)
        # Collect the subject's outgoing triples + its blank-node closure.
        to_visit = [subj]
        seen_bnodes: set = set()
        rows: List[tuple] = []  # (subject_term, pred, obj)
        while to_visit:
            s = to_visit.pop()
            for p, o in incoming_graph.predicate_objects(s):
                rows.append((s, p, o))
                if isinstance(o, BNode) and str(o) not in seen_bnodes:
                    seen_bnodes.add(str(o))
                    to_visit.append(o)

        # Mint v1 through the single new-concept chokepoint. The diff put this
        # file-native IRI in the NEW bucket, but leftover concept_version rows can
        # still exist for it (deleted scheme sharing the IRI, a prior failed
        # upload, or the same IRI used in another context). The helper self-heals
        # true orphans (zero rdf_triples for the subject in THIS context), reuses
        # an existing current row for a defensively not-actually-new concept, and
        # never collides on uq_concept_version_iri_version /
        # uq_concept_version_current_per_iri.
        # Scenario D (2026-08-18): merge-uploaded NEW concepts land as draft (no
        # changeset gate), matching first-into-empty uploads (default_status
        # "draft") so all uploaded concepts follow per-concept review.
        v1 = self._mint_new_concept_version(
            concept_iri, context_name, actor=actor, status="draft"
        )

        for s, p, o in rows:
            subject_uri = (
                self._skolemize_bnode(s, context_name) if isinstance(s, BNode) else str(s)
            )
            if isinstance(o, BNode):
                object_value, object_is_uri, object_language, object_datatype = (
                    self._skolemize_bnode(o, context_name), True, "", "",
                )
            elif isinstance(o, Literal):
                object_value = str(o)
                object_is_uri = False
                object_language = o.language or ""
                object_datatype = str(o.datatype) if o.datatype else ""
            else:
                object_value, object_is_uri, object_language, object_datatype = (
                    str(o), True, "", "",
                )
            rdf_triples_repo.add_triple(
                self._db,
                subject_uri=subject_uri,
                predicate_uri=str(p),
                object_value=object_value,
                object_is_uri=object_is_uri,
                object_language=object_language,
                object_datatype=object_datatype,
                context_name=context_name,
                source_type="upload",
                source_identifier=concept_iri,
                created_by=actor,
                concept_version_id=v1.id,
            )

    def apply_upload_as_versioning_event(
        self, context_name: str, incoming_graph, actor: Optional[str] = None,
        conflict_mode: str = "block",
    ) -> Dict[str, Any]:
        """Apply a re-upload as ONE atomic bulk versioning event (P0-4).

        Diffs the incoming graph against the current stored triples for
        ``context_name`` (canonicalized with URDNA2015 inside
        ``compute_concept_diff``), then maps each bucket to the EXISTING
        versioning primitives:

          - MODIFIED -> ``publish_concept_version`` (demote+snapshot+swap = v2)
          - NEW      -> import file-native triples + mint v1
          - REMOVED  -> ``deprecate_concept`` ONLY (tombstone, never retire /
                        hard-delete, regardless of reference count)
          - UNCHANGED -> nothing (this is what makes a byte-identical re-upload
                        a no-op: ZERO new versions).

        conflict_mode governs cross-scheme IRI conflicts (subjects that already
        live in a DIFFERENT scheme) in the SAME atomic transaction:
          - 'block'  -> raise (conflicts here mean the preview should not have
                        been created; fail closed).
          - 'skip'   -> drop conflicting subjects before bucketing (they never
                        touch ``context_name`` or their home scheme).
          - 'update' -> apply the file's values to each conflicting concept in
                        its EXISTING (home) scheme (publish_concept_version),
                        and drop them from the target bucketing.

        ATOMICITY: the composed primitives each ``commit()`` internally. To make
        the whole changeset one Postgres transaction we neutralize the inner
        commits (redirect ``commit`` -> ``flush``) for the duration of the apply,
        then issue ONE real commit at the end. On ANY exception we restore
        ``commit`` and ``rollback()`` so the file's triples are NEVER left
        half-replaced (mid-apply failure => store unchanged). AFTER the commit we
        refresh the served graph ONCE via ``rebuild_graph_from_enabled`` (DB-first
        recovery contract: the DB is the source of truth; a graph-patch/rebuild
        failure leaves the DB correct and only the served copy stale).
        """
        from src.controller.concept_diff import compute_concept_diff

        mode = self._normalize_conflict_mode(conflict_mode)
        raw_conflicts = self._detect_cross_scheme_iri_conflicts(incoming_graph, context_name)
        if raw_conflicts and mode == "block":
            self._raise_on_cross_scheme_conflict(incoming_graph, context_name)

        conflict_iris = sorted({iri for iri, _ in raw_conflicts})
        # Bucket only the TARGET-scheme portion. Keep the full graph around for
        # the 'update' path (it extracts the conflicting subjects' field values).
        full_graph = incoming_graph
        target_graph = incoming_graph
        if raw_conflicts and mode in ("skip", "update"):
            target_graph = Graph()
            for t in incoming_graph:
                target_graph.add(t)
            self._strip_subjects_from_graph(target_graph, conflict_iris)

        current_triples = rdf_triples_repo.list_by_context(self._db, context_name)
        diff = compute_concept_diff(target_graph, current_triples)

        original_commit = self._db.commit
        try:
            # Neutralize the inner commits of the composed primitives so the whole
            # changeset lands in ONE transaction (atomicity contract).
            self._db.commit = self._db.flush  # type: ignore[assignment]

            if raw_conflicts and mode == "update":
                # Apply conflicting IRIs to their HOME scheme first (same txn).
                self._apply_cross_scheme_updates(full_graph, conflict_iris, actor)

            for iri in diff.modified:
                self._ensure_concept_version_v1(iri, context_name, actor)
                self.publish_concept_version(
                    iri, changes=diff.changes.get(iri), published_by=actor,
                    bypass_editable_gate=True,
                )

            for iri in diff.new:
                self._import_new_concept_from_graph(iri, target_graph, context_name, actor)

            for iri in diff.removed:
                self.deprecate_concept(iri, deprecated_by=actor, bypass_editable_gate=True)
        except Exception:
            self._db.commit = original_commit  # type: ignore[assignment]
            self._db.rollback()
            logger.error(
                "Upload versioning event failed for context '%s'; rolled back "
                "(store unchanged, no half-replace)", context_name, exc_info=True,
            )
            # A partial modified-bucket publish may have patched the in-memory
            # graph before the failure. The DB is now reverted, so reconcile the
            # served graph with the correct (reverted) DB — best effort, then
            # re-raise so the caller surfaces the failure.
            try:
                self.rebuild_graph_from_enabled()
            except Exception:
                logger.error("Recovery rebuild after rollback also failed", exc_info=True)
            raise
        finally:
            self._db.commit = original_commit  # type: ignore[assignment]

        # ONE real commit -> the whole bulk changeset is atomic.
        self._db.commit()

        # Refresh the served graph ONCE (DB-first recovery contract).
        try:
            self.rebuild_graph_from_enabled()
        except Exception:
            logger.error(
                "Graph rebuild after upload versioning event failed; DB is "
                "correct, served graph is stale until next reload", exc_info=True,
            )
        self._invalidate_cache()

        return diff.summary()

    # ------------------------------------------------------------------
    # P1-0: steward preview + confirm on re-upload (dry-run then apply-by-token)
    # ------------------------------------------------------------------
    def _preview_label(self, iri: str, incoming_graph) -> str:
        """Best-effort human label for a concept in a preview payload.

        Prefers the label carried by the INCOMING graph (new/modified concepts);
        falls back to the served graph (removed concepts, which are absent from
        the incoming file); finally to the bare IRI so the row is never blank.
        """
        subj = URIRef(iri)
        for g in (incoming_graph, getattr(self, "_graph", None)):
            if g is None:
                continue
            for pred in (SKOS.prefLabel, RDFS.label):
                val = g.value(subj, pred)
                if val is not None:
                    return str(val)
        return iri

    def list_triples_by_context(self, context_name: str) -> list:
        """Triples currently stored for a context (collection/file). Used by the
        import route to detect a re-upload (non-empty) vs a first import (empty)."""
        return rdf_triples_repo.list_by_context(self._db, context_name)

    def preview_upload(
        self,
        context_name: str,
        incoming_graph,
        source_filename: Optional[str] = None,
        conflict_mode: str = "block",
    ) -> Dict[str, Any]:
        """Dry-run a re-upload: compute the diff, stash the content, apply NOTHING.

        Runs the EXISTING ``compute_concept_diff`` against the currently stored
        triples for ``context_name`` and returns a preview the steward can review
        BEFORE anything is applied. The incoming content is stashed (keyed by an
        opaque ``preview_token``) so ``confirm_upload`` can apply it later without
        the user re-uploading. reference_count reuses the P0-6 primitive so the
        steward sees "removing X, referenced by N".

        conflict_mode governs cross-scheme IRI conflicts exactly as in
        ``import_rdf_to_collection``: 'block' raises (default); 'skip'/'update'
        fold the conflicts into the preview (returned under ``conflicts``) so the
        confirm step can apply the chosen mode. The mode is stashed as a marker
        triple so ``confirm``/apply recovers it migration-free.

        Returns::

            {preview_token, context_name, conflict_mode,
             summary: {unchanged, modified, new, removed},
             conflicts: [{iri, existing_context, existing_label}],
             modified: [{iri, label, reference_count}],
             new:      [{iri, label}],
             removed:  [{iri, label, reference_count}]}
        """
        from src.controller.concept_diff import compute_concept_diff
        from src.repositories.upload_preview_repository import upload_preview_repo

        mode = self._normalize_conflict_mode(conflict_mode)

        # Re-uploading INTO THE SAME context is versioning (allowed). Only refuse
        # when an incoming subject IRI already lives in a DIFFERENT scheme AND the
        # mode is 'block'. skip/update fold the conflicts into the preview.
        raw_conflicts = self._detect_cross_scheme_iri_conflicts(incoming_graph, context_name)
        if raw_conflicts and mode == "block":
            self._raise_on_cross_scheme_conflict(incoming_graph, context_name)

        conflict_iris = sorted({iri for iri, _ in raw_conflicts})
        # Diff the TARGET-scheme portion only (conflicts don't land here in
        # skip/update), but STASH the full graph so 'update' apply can still
        # extract the conflicting subjects' field values for the home scheme.
        diff_graph = incoming_graph
        if raw_conflicts and mode in ("skip", "update"):
            diff_graph = Graph()
            for t in incoming_graph:
                diff_graph.add(t)
            self._strip_subjects_from_graph(diff_graph, conflict_iris)

        current_triples = rdf_triples_repo.list_by_context(self._db, context_name)
        diff = compute_concept_diff(diff_graph, current_triples)

        # Stamp the origin filename into the incoming graph (per typed subject)
        # BEFORE serialization so it round-trips through the stashed content_text
        # and confirm_upload re-parses it for free (no schema migration needed).
        if source_filename:
            _concept_types = {SKOS.Concept, OWL.Class, RDFS.Class}
            typed_subjects = {
                s for s, _, o in incoming_graph.triples((None, RDF.type, None))
                if o in _concept_types
            }
            for subj in typed_subjects:
                # OVERWRITE (graph.set) rather than add-if-absent: a v2 re-upload
                # that already carries/inherits an old sourceFile must adopt the
                # CURRENT filename, not keep the stale one.
                incoming_graph.set((subj, ONTOS.sourceFile, Literal(source_filename)))

        # Persist the chosen mode as a marker triple so confirm/apply recovers it
        # (migration-free — no column on the stash).
        self._stamp_conflict_mode_marker(incoming_graph, mode)

        # Friendly labels for the conflicts surfaced in the preview payload.
        try:
            _coll_labels = {c["iri"]: c.get("label") for c in self.get_collections()}
        except Exception:
            _coll_labels = {}

        # Serialize the incoming graph back to turtle for the stash so confirm can
        # re-parse it deterministically regardless of the original wire format.
        content_text = incoming_graph.serialize(format="turtle")
        stash = upload_preview_repo.create(
            self._db,
            context_name=context_name,
            content_text=content_text,
            format="skos",  # stashed as turtle; confirm parses accordingly
            created_by=None,
        )
        self._db.commit()

        return {
            "preview_token": str(stash.token),
            "context_name": context_name,
            "conflict_mode": mode,
            "conflicts": [
                {
                    "iri": iri,
                    "existing_context": ctx,
                    "existing_label": _coll_labels.get(ctx),
                }
                for iri, ctx in raw_conflicts
            ],
            "summary": diff.summary(),
            "modified": [
                {
                    "iri": iri,
                    "label": self._preview_label(iri, incoming_graph),
                    "reference_count": self.reference_count(iri),
                }
                for iri in diff.modified
            ],
            "new": [
                {"iri": iri, "label": self._preview_label(iri, incoming_graph)}
                for iri in diff.new
            ],
            "removed": [
                {
                    "iri": iri,
                    "label": self._preview_label(iri, incoming_graph),
                    "reference_count": self.reference_count(iri),
                }
                for iri in diff.removed
            ],
        }

    @staticmethod
    def _load_stash_graph(stash) -> "Graph":
        """Re-parse a stashed upload preview back into an rdflib Graph.

        Shared by ``confirm_upload`` (apply-by-token) and ``gate_or_apply_upload``
        (the P3 governance gate) so the parse logic lives in exactly one place.
        Stashes are serialized as turtle (``format == 'skos'``) or xml.
        """
        graph = Graph()
        fmt = "turtle" if stash.format == "skos" else "xml"
        content_for_parse = (
            clean_truncated_turtle(stash.content_text) if fmt == "turtle" else stash.content_text
        )
        graph.parse(data=content_for_parse, format=fmt)
        return graph

    def confirm_upload(
        self, preview_token: str, actor: Optional[str] = None,
        conflict_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply a previously previewed re-upload by token, then consume the stash.

        Loads the stashed content, re-parses it to a graph and runs the EXISTING
        ``apply_upload_as_versioning_event`` (never reimplements apply), then
        deletes the stash row so a token is single-use. Unknown/already-consumed
        tokens raise ``ValueError`` (the route maps this to 404).

        conflict_mode: when None (the common case), recovered from the marker
            triple ``preview_upload`` stamped on the stashed graph, so the mode
            chosen at preview time survives to apply without a schema migration.
            An explicit value (e.g. from the confirm route body) overrides it.
        """
        from src.repositories.upload_preview_repository import upload_preview_repo

        stash = upload_preview_repo.get(self._db, preview_token)
        if stash is None:
            raise ValueError(f"Unknown or already-applied preview token: {preview_token}")

        context_name = stash.context_name
        graph = self._load_stash_graph(stash)

        mode = conflict_mode or self._read_conflict_mode_marker(graph) or "block"

        summary = self.apply_upload_as_versioning_event(
            context_name, graph, actor=actor, conflict_mode=mode
        )

        # Consume the stash (single-use). apply_* already committed the changeset.
        upload_preview_repo.delete(self._db, preview_token)
        self._db.commit()

        return summary

    # ------------------------------------------------------------------ #
    # P3: gate a BULK RDF upload behind ONE aggregate changeset approval  #
    # ------------------------------------------------------------------ #
    # A held changeset is carried on a DataAssetReview (AssetType
    # CONCEPT_CHANGESET) whose reviewed-asset FQN wraps the UploadPreviewDb
    # token: ``concept-changeset://<preview_token>``. The token stays ALIVE
    # (the stash is NOT consumed) until the approval resolves, so persistence
    # is migration-free — apply-on-approval just re-runs confirm_upload(token).
    CHANGESET_REVIEW_FQN_PREFIX = "concept-changeset://"

    @classmethod
    def changeset_review_fqn(cls, preview_token: str) -> str:
        """Wrap a preview token as the reviewed-asset FQN stored on the review."""
        return f"{cls.CHANGESET_REVIEW_FQN_PREFIX}{preview_token}"

    @classmethod
    def preview_token_from_changeset_fqn(cls, asset_fqn: str) -> Optional[str]:
        """Recover the preview token from a changeset reviewed-asset FQN (or None)."""
        if asset_fqn and asset_fqn.startswith(cls.CHANGESET_REVIEW_FQN_PREFIX):
            return asset_fqn[len(cls.CHANGESET_REVIEW_FQN_PREFIX):]
        return None

    def gate_or_apply_upload(
        self, context_name: str, preview_token: str, actor: Optional[str] = None,
        conflict_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Confirm entrypoint for a re-upload — ALWAYS applies directly.

        Scenario D (2026-08-18): the bulk-upload changeset approval gate is
        DISABLED. Regardless of whether a ``concept_changeset`` workflow is
        scoped to the collection, the upload applies immediately (concepts land
        as Draft and follow the normal per-concept review) — nothing is ever
        HELD behind an aggregate approval. Always returns
        ``{status:'applied', summary, governed:False}``.

        (Historical: this once fired an ``on_request_status_change`` trigger for
        ``EntityType.CONCEPT_CHANGESET`` and, when governed, held the upload
        behind ONE DataAssetReview. That branch was removed; the changeset
        primitives — apply_changeset_by_token / reject_changeset_by_token /
        changeset_review_fqn — remain only so any legacy held review still
        resolves. Re-instate the trigger block here to re-open gating.)
        """
        from src.repositories.upload_preview_repository import upload_preview_repo
        from src.controller.concept_diff import compute_concept_diff

        stash = upload_preview_repo.get(self._db, preview_token)
        if stash is None:
            raise ValueError(f"Unknown or already-applied preview token: {preview_token}")

        # Aggregate diff for the WHOLE upload (never per-concept).
        incoming_graph = self._load_stash_graph(stash)
        current_triples = rdf_triples_repo.list_by_context(self._db, context_name)
        diff = compute_concept_diff(incoming_graph, current_triples)
        summary = diff.summary()

        # Human label for the collection (falls back to the context name).
        collection = self.get_collection(context_name)
        collection_label = (collection or {}).get("label") or context_name

        # Aggregate reference_count over the concepts this changeset touches
        # (modified + removed — new concepts have none). One number for the
        # whole changeset, matching the "one upload = one approval" contract.
        touched = list(diff.modified) + list(diff.removed)
        aggregate_reference_count = sum(self.reference_count(iri) for iri in touched)

        # Scenario D (2026-08-18): file uploads always land directly as Draft and
        # follow per-concept review; the bulk concept_changeset approval gate is
        # intentionally disabled here. We keep the early stash-load / diff-summary
        # logic above (cheap and harmless), but SKIP the on_request_status_change
        # trigger and the GOVERNED hold branch — no new held changeset is ever
        # created. apply_changeset_by_token / reject_changeset_by_token /
        # changeset_review_fqn remain (existing held reviews may still reference
        # them); we simply stop CREATING new holds.
        applied = self.confirm_upload(
            preview_token, actor=actor, conflict_mode=conflict_mode
        )
        return {"status": "applied", "summary": applied, "governed": False}

    @staticmethod
    def _changeset_reviewer_from_executions(executions, actor) -> Optional[str]:
        """Best-effort reviewer email for a held changeset.

        Prefers a reviewer/approver surfaced by an executed workflow; falls back
        to the actor so the review is never orphaned without an assignee.
        """
        for ex in (executions or []):
            for attr in ("reviewer_email", "assigned_to", "approver_email"):
                val = getattr(ex, attr, None)
                if val:
                    return val
            data = getattr(ex, "entity_data", None) or getattr(ex, "context", None)
            if isinstance(data, dict):
                for key in ("reviewer_email", "assigned_to", "approver_email"):
                    if data.get(key):
                        return data[key]
        return actor

    def apply_changeset_by_token(
        self, preview_token: str, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """Apply a held changeset on APPROVAL — apply + consume the token.

        The approval callback for a CONCEPT_CHANGESET review. Delegates to the
        UNCHANGED ``confirm_upload`` (single-transaction bulk apply, then
        single-use consume of the stash), so the apply happens exactly once.
        """
        summary = self.confirm_upload(preview_token, actor=actor)
        logger.info(
            f"Concept changeset {preview_token} applied on approval by {actor}"
        )
        return {"status": "applied", "summary": summary}

    def reject_changeset_by_token(
        self, preview_token: str, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """Drop a held changeset on DENY/CANCEL — delete the stash, apply nothing.

        The reject callback for a CONCEPT_CHANGESET review. Deletes the held
        UploadPreviewDb token so nothing is ever applied; the uploader re-uploads
        a corrected file (a changeset is not edited in place).
        """
        from src.repositories.upload_preview_repository import upload_preview_repo

        deleted = upload_preview_repo.delete(self._db, preview_token)
        self._db.commit()
        logger.info(
            f"Concept changeset {preview_token} dropped (deleted={deleted}) by {actor}"
        )
        return {"status": "rejected", "deleted": bool(deleted)}

    def delete(self, model_id: str) -> bool:
        # Get the model before deleting to check if we need to delete the physical file
        model = semantic_models_repo.get(self._db, id=model_id)
        if not model:
            return False
        
        # If this was loaded from data/semantic_models/ directory, delete the physical file too
        if model.created_by == 'system@startup' and model.original_filename:
            try:
                file_path = self._data_dir / "semantic_models" / model.original_filename
                if file_path.exists() and file_path.is_file():
                    file_path.unlink()
                    logger.info(f"Deleted physical file: {file_path}")
            except Exception as e:
                logger.warning(f"Failed to delete physical file for model {model_id}: {e}")
        
        # Delete triples from rdf_triples table
        # Use sanitized name for human-readable context identifiers (consistent with create/replace)
        sanitized_name = _sanitize_context_name(model.name)
        context_name = f"urn:semantic-model:{sanitized_name}"
        try:
            deleted_count = rdf_triples_repo.remove_by_context(self._db, context_name)
            if deleted_count > 0:
                logger.info(f"Deleted {deleted_count} triples for semantic model '{model.name}' (context: {context_name})")
        except Exception as e:
            logger.warning(f"Failed to delete triples for semantic model '{model.name}': {e}")

        # Also delete the concept_version rows for concepts in this uploaded
        # semantic model, in the SAME transaction as the triple removal above.
        # Concept IRIs in an uploaded model are always ``<context_name>/...`` so
        # the prefix delete (LIKE-escaped in the repo) is exact and safe. Leaving
        # these rows behind orphaned them: a same-named re-upload then collided
        # with the unique constraints on (iri, version) / (iri WHERE is_current).
        try:
            from src.repositories.concept_versions_repository import concept_versions_repo
            concept_versions_repo.delete_for_collection(self._db, context_name)
        except Exception as e:
            logger.warning(f"Failed to delete concept_version rows for semantic model '{model.name}': {e}")

        # The lint decisions made on the model's findings go with it. In a
        # savepoint: on Postgres a failed statement would otherwise abort the
        # whole transaction, and the model delete below would fail with it.
        try:
            from src.repositories.ontology_lint_repository import ontology_lint_repo
            with self._db.begin_nested():
                ontology_lint_repo.delete_for_model(self._db, context_name)
        except Exception as e:
            logger.warning(
                "Failed to delete lint decisions for semantic model '%s': %s", model.name, e
            )

        # Delete from database
        obj = semantic_models_repo.remove(self._db, id=model_id)
        self._db.commit()  # Persist changes immediately since manager uses singleton session
        return obj is not None

    def preview(self, model_id: str, max_chars: int = 2000) -> Optional[SemanticModelPreview]:
        db_obj = semantic_models_repo.get(self._db, id=model_id)
        if not db_obj:
            return None
        return SemanticModelPreview(
            id=db_obj.id,
            name=db_obj.name,
            format=db_obj.format,  # type: ignore
            preview=db_obj.content_text[:max_chars] if db_obj.content_text else ""
        )

    def get_content(self, model_id: str) -> Optional[Dict[str, str]]:
        """Get the full content of a semantic model.
        
        For database models: returns content_text from DB.
        For file-based models (id starts with 'file-'): reads from filesystem.
        
        Returns:
            Dict with 'content', 'format', and 'name' keys, or None if not found.
        """
        # Handle file-based models (pseudo-IDs like 'file-databricks_ontology')
        if model_id.startswith('file-'):
            file_name = model_id[5:]  # Remove 'file-' prefix
            taxonomy_dir = self._data_dir / "taxonomies"
            
            # Try common extensions
            for ext in ['.ttl', '.rdf', '.owl', '.xml', '.n3', '.nt']:
                file_path = taxonomy_dir / f"{file_name}{ext}"
                if file_path.exists() and file_path.is_file():
                    try:
                        content = file_path.read_text(encoding='utf-8')
                        # Determine format from extension
                        fmt = 'skos' if ext in ['.ttl', '.n3', '.nt'] else 'rdfs'
                        return {
                            'content': content,
                            'format': fmt,
                            'name': file_name
                        }
                    except Exception as e:
                        logger.error(f"Failed to read file-based model '{file_name}': {e}")
                        return None
            
            # Try without adding extension (file_name might already include it)
            file_path = taxonomy_dir / file_name
            if file_path.exists() and file_path.is_file():
                try:
                    content = file_path.read_text(encoding='utf-8')
                    ext = file_path.suffix.lower()
                    fmt = 'skos' if ext in ['.ttl', '.n3', '.nt'] else 'rdfs'
                    return {
                        'content': content,
                        'format': fmt,
                        'name': file_name
                    }
                except Exception as e:
                    logger.error(f"Failed to read file-based model '{file_name}': {e}")
                    return None
            
            logger.warning(f"File-based model not found: {file_name}")
            return None
        
        # Handle database models
        db_obj = semantic_models_repo.get(self._db, id=model_id)
        if not db_obj:
            return None
        
        return {
            'content': db_obj.content_text or '',
            'format': db_obj.format,
            'name': db_obj.name
        }

    def _to_api(self, db_obj: SemanticModelDb) -> SemanticModelApi:
        return SemanticModelApi(
            id=db_obj.id,
            name=db_obj.name,
            display_name=db_obj.display_name,
            format=db_obj.format,  # type: ignore
            serialization=serialization_label_for_stored_model(
                original_filename=db_obj.original_filename,
                name=db_obj.name or "",
                legacy_format=db_obj.format or "",
            ),
            original_filename=db_obj.original_filename,
            content_type=db_obj.content_type,
            size_bytes=int(db_obj.size_bytes) if db_obj.size_bytes is not None and str(db_obj.size_bytes).isdigit() else None,
            enabled=db_obj.enabled,
            created_by=db_obj.created_by,
            updated_by=db_obj.updated_by,
            createdAt=db_obj.created_at,
            updatedAt=db_obj.updated_at,
        )

    # --- Graph Management ---
    def _parse_into_graph(self, content_text: str, fmt: str) -> None:
        """Parse content into the main graph.
        
        Auto-detects format from content since the fmt field is often unreliable.
        """
        if not content_text or not content_text.strip():
            return
            
        # Auto-detect format from content
        content_stripped = content_text.strip()
        if content_stripped.startswith('@prefix') or content_stripped.startswith('@base'):
            parse_format = 'turtle'
        elif content_stripped.startswith('{') or content_stripped.startswith('['):
            parse_format = 'json-ld'
        elif content_stripped.startswith('<?xml') or content_stripped.startswith('<rdf:RDF'):
            parse_format = 'xml'
        else:
            # Default to turtle for modern ontologies
            parse_format = 'turtle'

        if parse_format == 'turtle':
            content_text = clean_truncated_turtle(content_text)
        self._graph.parse(data=content_text, format=parse_format)

    def _parse_into_graph_context(self, content_text: str, fmt: str, context: Graph) -> None:
        """Parse content into a specific named graph context.
        
        Auto-detects format from content since the fmt field is often unreliable
        (e.g., 'rdfs' may contain Turtle, JSON-LD, or RDF/XML).
        """
        if not content_text or not content_text.strip():
            return
            
        # Auto-detect format from content
        content_stripped = content_text.strip()
        if content_stripped.startswith('@prefix') or content_stripped.startswith('@base'):
            parse_format = 'turtle'
        elif content_stripped.startswith('{') or content_stripped.startswith('['):
            parse_format = 'json-ld'
        elif content_stripped.startswith('<?xml') or content_stripped.startswith('<rdf:RDF'):
            parse_format = 'xml'
        else:
            # Default to turtle for modern ontologies
            parse_format = 'turtle'

        if parse_format == 'turtle':
            content_text = clean_truncated_turtle(content_text)
        context.parse(data=content_text, format=parse_format)

    # --- RDF Triple Persistence Methods ---
    
    def _skolemize_bnode(self, bnode: BNode, context_name: str) -> str:
        """Convert a blank node to a stable URI for persistence.

        Blank nodes are graph-local identifiers. To persist them, we convert
        them to URIs that include the context name for global uniqueness.

        IMPORTANT: ``str(bnode)`` is only stable if the bnode came from a graph
        that has been canonicalised (see ``_import_graph_to_db``). rdflib mints
        a fresh random id for every ``.parse()``, so without canonicalisation
        the same blank node yields a different URI on each import — the
        ``uq_rdf_triple`` constraint never matches and re-imports duplicate the
        triples without bound. Canonical bnode ids are content-derived and
        therefore reproducible across parses and process restarts.
        """
        return f"urn:ontos:bnode:{context_name}:{str(bnode)}"

    def _is_skolemized_bnode(self, uri_str: str) -> bool:
        """Check if a URI string is a skolemized blank node."""
        return uri_str.startswith("urn:ontos:bnode:")

    def _walk_rdf_list(self, context, list_head) -> List:
        """Walk an RDF Collection (rdf:List) and return all members.
        
        Works with both real BNodes and skolemized blank node URIRefs.
        """
        members = []
        current = list_head
        nil_str = str(RDF.nil)
        seen = set()
        while current and str(current) != nil_str:
            current_str = str(current)
            if current_str in seen:
                break
            seen.add(current_str)
            firsts = list(context.objects(current, RDF.first))
            if firsts:
                members.append(firsts[0])
            rests = list(context.objects(current, RDF.rest))
            current = rests[0] if rests else None
        return members

    def _extract_parents_from_owl_equivalent_class(self, context, concept_uri: URIRef) -> List[str]:
        """Extract implicit parent classes from owl:equivalentClass + owl:intersectionOf.
        
        OWL semantics: if A ≡ B ∩ C then A ⊑ B and A ⊑ C.
        Named classes in the intersection are treated as parents;
        restrictions and other blank node class expressions are skipped.
        """
        parents = []
        for eq_class in context.objects(concept_uri, OWL.equivalentClass):
            for intersection_list_head in context.objects(eq_class, OWL.intersectionOf):
                for member in self._walk_rdf_list(context, intersection_list_head):
                    member_str = str(member)
                    if (not isinstance(member, BNode)
                            and not self._is_skolemized_bnode(member_str)
                            and not member_str.startswith("http://www.w3.org/")
                            and member_str not in parents):
                        parents.append(member_str)
        return parents

    def _find_children_via_owl_equivalent_class(self, context, concept_uri: URIRef) -> List[str]:
        """Find classes that are implicit children via owl:equivalentClass + owl:intersectionOf.
        
        If B ≡ A ∩ ..., then B ⊑ A, so B is a child of A.
        """
        children = []
        concept_str = str(concept_uri)
        for subj in context.subjects(OWL.equivalentClass, None):
            subj_str = str(subj)
            if isinstance(subj, BNode) or self._is_skolemized_bnode(subj_str):
                continue
            parents = self._extract_parents_from_owl_equivalent_class(context, subj)
            if concept_str in parents and subj_str not in children:
                children.append(subj_str)
        return children

    def _import_graph_to_db(
        self,
        graph: Graph,
        context_name: str,
        source_type: str,
        source_identifier: str,
        created_by: Optional[str] = None,
    ) -> int:
        """Import all triples from an rdflib graph into the database.
        
        Uses bulk insert with ON CONFLICT DO NOTHING for idempotent imports.
        Blank nodes are skolemized to stable URIs.
        
        Args:
            graph: The rdflib Graph to import
            context_name: Named graph context (e.g., 'urn:taxonomy:databricks_ontology')
            source_type: Type of source ('file', 'upload', 'demo', 'link')
            source_identifier: Identifier for the source (filename, model_id, etc.)
            created_by: User who initiated the import
        
        Returns:
            Number of triples actually inserted (excludes duplicates)
        """
        # Canonicalise blank-node identifiers before persisting. rdflib assigns
        # random bnode ids on each parse, so without this the skolemised URIs
        # differ every import and the ON CONFLICT DO NOTHING dedup never fires —
        # re-imports of any ontology with blank nodes (OWL restrictions, SHACL
        # shapes, rdf:Lists) grow the table without bound. Canonicalisation
        # (RGDA1) derives stable, content-based bnode ids, so identical content
        # produces identical rows and re-imports become true no-ops.
        # Only pay the O(n log n) cost when blank nodes are actually present.
        if any(isinstance(t, BNode) for triple in graph for t in (triple[0], triple[2])):
            try:
                from rdflib.compare import to_canonical_graph
                graph = to_canonical_graph(graph)
            except Exception as e:
                logger.warning(
                    "Blank-node canonicalisation failed for %s:%s (%s); "
                    "falling back to raw import — re-imports may duplicate.",
                    source_type, source_identifier, e,
                )

        triples_to_insert = []

        for subj, pred, obj in graph:
            # Handle subject (can be URI or blank node)
            if isinstance(subj, BNode):
                subject_uri = self._skolemize_bnode(subj, context_name)
            else:
                subject_uri = str(subj)
            
            predicate_uri = str(pred)
            
            # Handle object (can be URI, blank node, or literal)
            if isinstance(obj, BNode):
                object_value = self._skolemize_bnode(obj, context_name)
                object_is_uri = True
                object_language = ''
                object_datatype = ''
            elif isinstance(obj, Literal):
                object_value = str(obj)
                object_is_uri = False
                object_language = obj.language if obj.language else ''
                object_datatype = str(obj.datatype) if obj.datatype else ''
            else:
                # URIRef
                object_value = str(obj)
                object_is_uri = True
                object_language = ''
                object_datatype = ''
            
            triples_to_insert.append({
                'subject_uri': subject_uri,
                'predicate_uri': predicate_uri,
                'object_value': object_value,
                'object_is_uri': object_is_uri,
                'object_language': object_language,
                'object_datatype': object_datatype,
                'context_name': context_name,
                'source_type': source_type,
                'source_identifier': source_identifier,
                'created_by': created_by,
            })
        
        if triples_to_insert:
            inserted = rdf_triples_repo.add_triples_bulk(self._db, triples_to_insert)
            self._db.commit()
            logger.info(f"Imported {inserted}/{len(triples_to_insert)} triples "
                       f"from {source_type}:{source_identifier} to context '{context_name}'")
            return inserted
        return 0

    def _sync_bundled_taxonomies(self) -> None:
        """Sync bundled taxonomy files from data/taxonomies/ to the database.
        
        Called on every startup. Uses ON CONFLICT DO NOTHING for idempotent
        behavior - existing triples are skipped, new/missing triples are added.
        This allows:
        - First run: imports everything
        - Subsequent runs: fast no-op for existing triples
        - New files added: automatically imported
        - Partial DB: self-healing backfill
        """
        taxonomy_dir = self._data_dir / "taxonomies"
        
        if not taxonomy_dir.exists() or not taxonomy_dir.is_dir():
            logger.warning(f"Taxonomy directory does not exist: {taxonomy_dir}")
            return
        
        taxonomy_files = list(taxonomy_dir.glob("*.ttl"))
        logger.info(f"Syncing {len(taxonomy_files)} bundled taxonomy files to database")
        
        for f in taxonomy_files:
            if not f.is_file():
                continue
            
            context_name = f"urn:taxonomy:{f.stem}"
            
            try:
                # Parse the TTL file into a temporary graph
                temp_graph = Graph()
                temp_graph.parse(f.as_posix(), format='turtle')
                triple_count = len(temp_graph)
                
                # Import to database (idempotent with ON CONFLICT DO NOTHING)
                inserted = self._import_graph_to_db(
                    graph=temp_graph,
                    context_name=context_name,
                    source_type='file',
                    source_identifier=f.name,
                    created_by='system@startup',
                )
                
                if inserted > 0:
                    logger.info(f"Synced taxonomy '{f.name}': {inserted} new triples "
                               f"(total in file: {triple_count})")
                else:
                    logger.debug(f"Taxonomy '{f.name}' already synced ({triple_count} triples)")
                    
            except Exception as e:
                logger.error(f"Failed to sync taxonomy {f.name}: {e}")
                self._db.rollback()

    def _get_disabled_context_names(self) -> set:
        """Build the set of rdf_triples context names belonging to disabled semantic models
        and to bundled ontologies that are switched off."""
        disabled_contexts: set = set()
        all_models = semantic_models_repo.get_multi(self._db)
        for m in all_models:
            if not m.enabled:
                sanitized = _sanitize_context_name(m.name)
                disabled_contexts.add(f"urn:semantic-model:{sanitized}")
        for name in self.disabled_bundled_taxonomies():
            disabled_contexts.add(f"urn:taxonomy:{name}")
        return disabled_contexts

    def _load_triples_from_db_to_graph(self) -> None:
        """Load triples from the database into the in-memory graph.
        
        This replaces direct file loading - the database is now the source of truth.
        Triples are organized into named graph contexts based on their context_name.
        Contexts belonging to disabled semantic models are skipped.
        """
        disabled_contexts = self._get_disabled_context_names()
        if disabled_contexts:
            logger.info(f"Skipping {len(disabled_contexts)} disabled contexts: {disabled_contexts}")

        # P0-2 write-time current/history split: the served hot graph is built
        # from CURRENT-ONLY triples. The is_current filter runs HERE, once, at
        # build time — downstream SPARQL/MCP reads carry NO version predicate.
        # list_current keeps unowned (scheme/collection/metadata) triples and
        # drops only history triples owned by a non-current concept-version.
        all_triples = rdf_triples_repo.list_current(self._db)
        loaded = 0
        skipped = 0

        for triple in all_triples:
            if triple.context_name in disabled_contexts:
                skipped += 1
                continue

            context = self._graph.get_context(triple.context_name)
            
            subj = URIRef(triple.subject_uri)
            pred = URIRef(triple.predicate_uri)
            
            if triple.object_is_uri:
                obj = URIRef(triple.object_value)
            else:
                if triple.object_language:
                    obj = Literal(triple.object_value, lang=triple.object_language)
                elif triple.object_datatype:
                    obj = Literal(triple.object_value, datatype=URIRef(triple.object_datatype))
                else:
                    obj = Literal(triple.object_value)
            
            context.add((subj, pred, obj))
            loaded += 1

        logger.info(f"Loaded {loaded} triples into graph (skipped {skipped} from disabled models)")

        # A rebuild against a bloated table is a prime moment to snapshot where
        # the rows come from (throttled + threshold-gated; no-op when healthy).
        try:
            rdf_triples_repo.maybe_log_bloat_diagnostics(self._db, trigger="rebuild")
        except Exception as e:
            logger.debug(f"Bloat diagnostic skipped: {e}")

        # Log stats by context
        contexts = rdf_triples_repo.list_contexts(self._db)
        for ctx in contexts:
            if ctx not in disabled_contexts:
                count = rdf_triples_repo.count_by_context(self._db, ctx)
                logger.debug(f"Loaded context '{ctx}': {count} triples")

    def _sync_entity_semantic_links_to_graph(self) -> None:
        """Sync semantic links from entity_semantic_links table to in-memory graph.
        
        This ensures that any links that weren't properly dual-written to rdf_triples
        (e.g., due to transaction timing or app_state not being available) are still
        available for graph queries.
        
        Links are added to the 'urn:semantic-links' context with the predicate
        http://ontos.app/ontology#semanticAssignment.
        """
        from src.repositories.semantic_links_repository import entity_semantic_links_repo
        
        context_name = "urn:semantic-links"
        context = self._graph.get_context(context_name)
        predicate = ONTOS.semanticAssignment
        
        links = entity_semantic_links_repo.list_all(self._db)
        added_count = 0
        
        for link in links:
            # Build the subject URI from entity_type and entity_id
            subject_uri = f"urn:ontos:{link.entity_type}:{link.entity_id}"
            subj = URIRef(subject_uri)
            obj = URIRef(link.iri)
            
            # Check if triple already exists in the graph
            if (subj, predicate, obj) not in context:
                context.add((subj, predicate, obj))
                added_count += 1
        
        if added_count > 0:
            logger.info(f"Synced {added_count} semantic links from entity_semantic_links to graph")
        else:
            logger.debug(f"All {len(links)} semantic links already present in graph")

    def _load_database_glossaries_into_graph(self) -> None:
        """Load database glossaries as RDF triples into named graphs"""
        try:
            # We'll need to import the business glossaries manager to avoid circular imports
            # For now, we'll defer this implementation
            logger.debug("Database glossary loading will be implemented when business glossaries manager is updated")
        except Exception as e:
            logger.warning(f"Failed to load database glossaries into graph: {e}")

    def _register_sources_as_collections(self) -> None:
        """Auto-register existing RDF sources as KnowledgeCollection entries.
        
        Scans all contexts in the in-memory graph and creates collection
        metadata in urn:meta:sources for any that aren't already registered.
        Imported sources are marked as non-editable by default.
        """
        from datetime import datetime
        
        META_CONTEXT = "urn:meta:sources"
        now = datetime.utcnow().isoformat() + "Z"
        
        # Get or create meta context
        meta_context = self._graph.get_context(URIRef(META_CONTEXT))
        
        # Find all existing collections
        existing_collections = set()
        for subj in meta_context.subjects(RDF.type, ONTOS.KnowledgeCollection):
            existing_collections.add(str(subj))
        
        registered_count = 0

        # Pre-build a map of sanitized model name -> stored display_name so we
        # can honor explicit titles set on uploaded models when registering
        # their `urn:semantic-model:*` contexts as collections.
        semantic_model_display_names: Dict[str, str] = {}
        try:
            for m in semantic_models_repo.get_multi(self._db, skip=0, limit=10_000):
                if not m.display_name:
                    continue
                sanitized = _sanitize_context_name(m.name)
                semantic_model_display_names[f"urn:semantic-model:{sanitized}"] = m.display_name.strip()
        except Exception as e:
            logger.debug(f"Could not preload semantic model display names: {e}")

        # Scan all contexts and register missing ones
        for context in self._graph.contexts():
            context_name = str(context.identifier)

            # Skip system contexts. This includes the dynamic, recomputed-every-
            # rebuild contexts (app entities, semantic links) — they are derived
            # views, not user collections, and must not be registered as
            # KnowledgeCollections (doing so pollutes the Collections list and
            # writes spurious timestamped metadata each time they first appear).
            if context_name in (
                "urn:x-rdflib:default",
                META_CONTEXT,
                "urn:app-entities",
                "urn:semantic-links",
                "urn:concept-alignments",
                "",
            ):
                continue
            
            # Skip if already registered
            if context_name in existing_collections:
                continue
            
            # Infer collection type and label from context name. Labels are
            # produced by `humanize_rdf_filename`, which strips known RDF
            # extensions and preserves common acronyms (FIBO, GS1, ...).
            if context_name.startswith("urn:taxonomy:"):
                coll_type = "taxonomy"
                suffix = context_name[len("urn:taxonomy:"):]
                label = humanize_rdf_filename(suffix) or suffix
            elif context_name.startswith("urn:glossary:"):
                coll_type = "glossary"
                suffix = context_name[len("urn:glossary:"):]
                label = humanize_rdf_filename(suffix) or suffix
            elif context_name.startswith("urn:ontology:"):
                coll_type = "ontology"
                suffix = context_name[len("urn:ontology:"):]
                label = humanize_rdf_filename(suffix) or suffix
            elif context_name.startswith("urn:semantic-model:"):
                coll_type = "ontology"
                explicit = semantic_model_display_names.get(context_name)
                if explicit:
                    label = explicit
                else:
                    suffix = context_name[len("urn:semantic-model:"):]
                    label = humanize_rdf_filename(suffix) or suffix
            else:
                coll_type = "ontology"
                suffix = context_name.split(":")[-1]
                label = humanize_rdf_filename(suffix) or suffix
            
            # Count concepts in this context
            concept_count = len(list(context.subjects(RDF.type, SKOS.Concept)))
            if concept_count == 0:
                # Also count RDFS classes
                concept_count = len(list(context.subjects(RDF.type, RDFS.Class)))
            
            logger.debug(f"Auto-registering source as collection: {context_name} ({concept_count} concepts)")
            
            # Create collection metadata triples
            coll_uri = URIRef(context_name)
            
            # Add to in-memory graph
            meta_context.add((coll_uri, RDF.type, ONTOS.KnowledgeCollection))
            meta_context.add((coll_uri, RDFS.label, Literal(label)))
            meta_context.add((coll_uri, ONTOS.collectionType, Literal(coll_type)))
            meta_context.add((coll_uri, ONTOS.scopeLevel, Literal("external")))
            meta_context.add((coll_uri, ONTOS.sourceType, Literal("imported")))
            meta_context.add((coll_uri, ONTOS.isEditable, Literal("false")))
            meta_context.add((coll_uri, ONTOS.status, Literal("active")))
            meta_context.add((coll_uri, ONTOS.createdAt, Literal(now, datatype=XSD.dateTime)))
            meta_context.add((coll_uri, ONTOS.createdBy, URIRef("urn:user:system")))
            
            # Also persist to database
            triples = [
                (context_name, str(RDF.type), str(ONTOS.KnowledgeCollection), True),
                (context_name, str(RDFS.label), label, False),
                (context_name, str(ONTOS.collectionType), coll_type, False),
                (context_name, str(ONTOS.scopeLevel), "external", False),
                (context_name, str(ONTOS.sourceType), "imported", False),
                (context_name, str(ONTOS.isEditable), "false", False),
                (context_name, str(ONTOS.status), "active", False),
                (context_name, str(ONTOS.createdAt), now, False),
                (context_name, str(ONTOS.createdBy), "urn:user:system", True),
            ]
            
            for subj, pred, obj, is_uri in triples:
                rdf_triples_repo.add_triple(
                    self._db,
                    subject_uri=subj,
                    predicate_uri=pred,
                    object_value=obj,
                    object_is_uri=is_uri,
                    context_name=META_CONTEXT,
                    source_type="collection",
                    source_identifier=context_name,
                    created_by="system",
                )
            
            registered_count += 1

        # Second pass: refresh labels of *existing* imported/system collections
        # whose stored `rdfs:label` no longer matches what the current humanizer
        # would produce. Skips user-editable collections so any manual edits via
        # the Collections tab are never overwritten.
        refreshed_count = 0
        managed_prefixes = (
            "urn:taxonomy:",
            "urn:glossary:",
            "urn:ontology:",
            "urn:semantic-model:",
        )
        for coll_iri in existing_collections:
            if not coll_iri.startswith(managed_prefixes):
                continue
            coll_uri = URIRef(coll_iri)
            is_editable_raw = self._get_literal(meta_context, coll_uri, ONTOS.isEditable)
            is_editable = (is_editable_raw or "").strip().lower() in {"true", "1"}
            if is_editable:
                continue

            # Compute expected label using the same priority chain as new rows.
            if coll_iri.startswith("urn:semantic-model:"):
                explicit = semantic_model_display_names.get(coll_iri)
                if explicit:
                    expected = explicit
                else:
                    suffix = coll_iri[len("urn:semantic-model:"):]
                    expected = humanize_rdf_filename(suffix) or suffix
            else:
                for prefix in managed_prefixes:
                    if coll_iri.startswith(prefix):
                        suffix = coll_iri[len(prefix):]
                        break
                expected = humanize_rdf_filename(suffix) or suffix

            current = self._get_literal(meta_context, coll_uri, RDFS.label)
            if not expected or current == expected:
                continue

            # Update in-memory graph
            meta_context.remove((coll_uri, RDFS.label, None))
            meta_context.add((coll_uri, RDFS.label, Literal(expected)))

            # Update persisted triple (delete old literal, insert new one)
            try:
                if current is not None:
                    rdf_triples_repo.remove_triple(
                        self._db,
                        subject_uri=coll_iri,
                        predicate_uri=str(RDFS.label),
                        object_value=current,
                        context_name=META_CONTEXT,
                    )
                rdf_triples_repo.add_triple(
                    self._db,
                    subject_uri=coll_iri,
                    predicate_uri=str(RDFS.label),
                    object_value=expected,
                    object_is_uri=False,
                    context_name=META_CONTEXT,
                    source_type="collection",
                    source_identifier=coll_iri,
                    created_by="system",
                )
            except Exception as e:
                logger.warning(
                    "Failed to persist refreshed label for %s: %s", coll_iri, e
                )
                continue

            logger.info(
                "Refreshed collection label %s: %r -> %r",
                coll_iri, current, expected,
            )
            refreshed_count += 1

        if registered_count > 0 or refreshed_count > 0:
            self._db.commit()
            if registered_count > 0:
                logger.info(f"Auto-registered {registered_count} sources as collections")
            if refreshed_count > 0:
                logger.info(f"Refreshed labels for {refreshed_count} imported collections")

    def rebuild_graph_from_enabled(self) -> None:
        """Rebuild the in-memory RDF graph from database and dynamic sources.
        
        The database (rdf_triples table) is the source of truth for:
        - Bundled taxonomies (synced from data/taxonomies/ on startup)
        - User-uploaded ontologies
        - Demo data
        - Semantic links
        
        Dynamic sources (computed, not stored):
        - Application entities (data domains, data products, data contracts)
        - Database glossaries
        """
        logger.info("Starting to rebuild graph from database and dynamic sources")
        self._graph = ConjunctiveGraph()

        # Defensively null every cached snapshot BEFORE we start mutating
        # state. If any subsequent step raises, callers must not see stale
        # data — they should see "no cache yet" and fall back to recompute.
        self._cache.clear()
        self._cached_concepts = None
        self._cached_taxonomies = None
        self._cached_stats = None

        # The singleton manager keeps a long-lived SQLAlchemy session; expire
        # any identity-map entries so it picks up triples that other request-
        # scoped sessions have just committed.
        try:
            self._db.expire_all()
        except Exception as e:
            logger.warning(f"Failed to expire DB session during rebuild: {e}")

        # Step 1: Sync bundled taxonomy files to database (idempotent)
        # This ensures any new/missing files are imported
        try:
            self._sync_bundled_taxonomies()
        except Exception as e:
            logger.error(f"Failed to sync bundled taxonomies: {e}")
        
        # Step 2: Load all triples from database into in-memory graph
        # This includes: taxonomies, user uploads, demo data, semantic links
        try:
            self._load_triples_from_db_to_graph()
        except Exception as e:
            logger.error(f"Failed to load triples from database: {e}")
        
        # Step 3: Load database-backed semantic models (legacy support)
        # These are models stored as content_text in semantic_models table
        # TODO: Migrate these to rdf_triples table as well
        items = semantic_models_repo.get_multi(self._db)
        for it in items:
            if not it.enabled:
                continue
            try:
                # Use sanitized name for human-readable context identifiers
                sanitized_name = _sanitize_context_name(it.name)
                context_name = f"urn:semantic-model:{sanitized_name}"
                context = self._graph.get_context(context_name)
                self._parse_into_graph_context(it.content_text or "", it.format, context)
                logger.debug(f"Loaded semantic model '{it.name}' into context '{context_name}'")
            except Exception as e:
                logger.warning(f"Skipping model '{it.name}' due to parse error: {e}")
        
        # Step 4: Load application entities (dynamically computed, not stored)
        try:
            self._load_app_entities_into_graph()
        except Exception as e:
            logger.warning(f"Failed to load application entities into graph: {e}")
        
        # Step 5: Load database glossaries (dynamically computed)
        self._load_database_glossaries_into_graph()
        
        # Step 6: Auto-register sources as KnowledgeCollections
        try:
            self._register_sources_as_collections()
        except Exception as e:
            logger.error(f"Failed to register sources as collections: {e}")
        
        # Step 7: Sync semantic links from entity_semantic_links table
        # This ensures any links that weren't properly dual-written to rdf_triples
        # are still present in the in-memory graph
        try:
            self._sync_entity_semantic_links_to_graph()
        except Exception as e:
            logger.warning(f"Failed to sync entity semantic links to graph: {e}")

        # Build persistent caches after graph is rebuilt
        try:
            self._build_persistent_caches_atomic()
        except Exception as e:
            logger.error(f"Failed to build persistent caches: {e}", exc_info=True)

        # P0-8: the served graph is now fresh — advance the freshness timestamp.
        self._graph_last_refreshed = datetime.now(timezone.utc)

    def _build_persistent_caches_atomic(self) -> None:
        """Build and save persistent caches atomically to disk.

        Uses atomic directory swap to prevent partial cache reads.
        Cache files are JSON-serialized for fast loading.
        """
        cache_dir = self._data_dir / "cache"
        temp_dir = self._data_dir / "cache_building"
        lock_file = self._data_dir / "cache" / "rebuild.lock"

        # Ensure lock directory exists
        lock_file.parent.mkdir(parents=True, exist_ok=True)

        # Prevent concurrent cache builds
        with FileLock(str(lock_file), timeout=300):
            logger.info("Building persistent caches...")

            # Clean temp directory
            if temp_dir.exists():
                shutil.rmtree(temp_dir)
            temp_dir.mkdir(parents=True)

            try:
                # Build all caches in temp directory
                # 1. All concepts
                logger.info("Computing all concepts for cache...")
                all_concepts = self._compute_all_concepts()
                concepts_data = [c.model_dump() for c in all_concepts]
                with open(temp_dir / "concepts_all.json", "w") as f:
                    json.dump(concepts_data, f)
                logger.info(f"Cached {len(all_concepts)} concepts")

                # 2. Taxonomies
                logger.info("Computing taxonomies for cache...")
                taxonomies = self._compute_taxonomies()
                taxonomies_data = [t.model_dump() for t in taxonomies]
                with open(temp_dir / "taxonomies.json", "w") as f:
                    json.dump(taxonomies_data, f)
                logger.info(f"Cached {len(taxonomies)} taxonomies")

                # 3. Stats (depends on concepts and taxonomies)
                logger.info("Computing stats for cache...")
                stats = self._compute_stats(all_concepts, taxonomies)
                with open(temp_dir / "stats.json", "w") as f:
                    json.dump(stats.model_dump(), f)
                logger.info("Cached stats")

                # Atomic swap: move temp files to final location
                cache_dir.mkdir(parents=True, exist_ok=True)
                for file in temp_dir.glob("*.json"):
                    final_path = cache_dir / file.name
                    # Remove old file if exists
                    if final_path.exists():
                        final_path.unlink()
                    # Move new file
                    file.rename(final_path)

                # Remove temp directory
                temp_dir.rmdir()

                # Update in-memory caches so subsequent API calls
                # see the freshly computed data immediately.
                self._cached_concepts = all_concepts
                self._cached_taxonomies = taxonomies
                self._cached_stats = stats

                logger.info("Persistent caches built successfully")

            except Exception as e:
                # Clean up temp directory on failure
                if temp_dir.exists():
                    shutil.rmtree(temp_dir)
                raise

    def _ensure_caches_warm(self) -> bool:
        """Repopulate both cache tiers from the current graph if they are cold.

        Read paths call this on a cache miss so a single request re-warms the
        caches for every subsequent read, instead of each request recomputing
        SPARQL over the whole graph forever (the post-invalidation slow path).

        Safe against staleness: it recomputes from ``self._graph``, which every
        mutation path keeps fresh (full rebuild, or incremental graph edit +
        invalidate). A warmed cache is therefore never staler than the graph.

        Returns True if the in-memory caches are populated on return.
        """
        if (
            self._cached_concepts is not None
            and self._cached_taxonomies is not None
            and self._cached_stats is not None
        ):
            return True
        try:
            # Reuse the atomic writer: it computes concepts/taxonomies/stats
            # from the current graph, writes the JSON files under the rebuild
            # lock, and sets self._cached_* — exactly what a warm-up needs.
            self._build_persistent_caches_atomic()
            return (
                self._cached_concepts is not None
                and self._cached_taxonomies is not None
                and self._cached_stats is not None
            )
        except Exception as e:
            logger.warning(f"Failed to warm semantic caches on read miss: {e}")
            return False

    def _compute_taxonomies(self) -> List:
        """Compute taxonomies without caching - used for building persistent cache"""
        from src.models.ontology import SemanticModel as SemanticModelOntology

        taxonomies = []

        # Check if graph has any triples
        total_triples = len(self._graph)
        context_count = len(list(self._graph.contexts()))
        logger.info(f"Graph has {total_triples} total triples and {context_count} contexts")

        # Get contexts from the graph
        for context in self._graph.contexts():
            logger.debug(f"Processing context: {context} (type: {type(context)})")

            # Get the context identifier
            if hasattr(context, 'identifier'):
                context_id = context.identifier
            else:
                logger.debug(f"Context has no identifier attribute: {context}")
                continue

            if not isinstance(context_id, URIRef):
                logger.debug(f"Context identifier is not URIRef: {context_id} ({type(context_id)})")
                continue

            context_str = str(context_id)
            logger.debug(f"Processing context with identifier: {context_str}")

            # Count concepts and properties in this context
            try:
                class_count_query = """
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
                        ?concept a owl:Class .
                    } UNION {
                        # Include any resource that is used as a class (has instances or subclasses)
                        ?concept rdfs:subClassOf ?parent .
                    } UNION {
                        ?instance a ?concept .
                        FILTER(?concept != rdfs:Class && ?concept != skos:Concept && ?concept != rdf:Property && ?concept != owl:Class)
                    } UNION {
                        # Include resources with semantic properties that make them conceptual
                        ?concept rdfs:label ?someLabel .
                        ?concept rdfs:comment ?someComment .
                    }
                    # Filter out blank nodes (anonymous classes, restrictions, etc.)
                    # Note: isBlank() + also filter urn:ontos:bnode: URIs (converted blank nodes)
                    FILTER(!isBlank(?concept))
                    FILTER(!STRSTARTS(STR(?concept), "urn:ontos:bnode:"))
                    
                    # Filter out basic RDF/RDFS/SKOS/OWL vocabulary terms
                    FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/1999/02/22-rdf-syntax-ns#"))
                    FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/2000/01/rdf-schema#"))
                    FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/2004/02/skos/core#"))
                    FILTER(!STRSTARTS(STR(?concept), "http://www.w3.org/2002/07/owl#"))
                }
                """

                count_results = list(context.query(class_count_query))
                concepts_count = int(count_results[0][0]) if count_results and count_results[0][0] is not None else 0

                properties_count = len(list(context.subjects(RDF.type, RDF.Property)))

                logger.debug(f"Context {context_str}: {concepts_count} concepts, {properties_count} properties")

            except Exception as e:
                logger.warning(f"Error counting concepts in context {context_str}: {e}")
                concepts_count = 0
                properties_count = 0

            # Determine taxonomy type and name
            if context_str.startswith("urn:taxonomy:"):
                source_type = "file"
                name = context_str.replace("urn:taxonomy:", "")
                format_str = "ttl"
            elif context_str.startswith("urn:semantic-model:"):
                source_type = "database"
                name = context_str.replace("urn:semantic-model:", "")
                format_str = "rdfs"
            elif context_str.startswith("urn:schema:"):
                source_type = "schema"
                name = context_str.replace("urn:schema:", "")
                format_str = "ttl"
            elif context_str.startswith("urn:glossary:"):
                source_type = "database"
                name = context_str.replace("urn:glossary:", "")
                format_str = "rdfs"
            else:
                source_type = "external"
                name = context_str
                format_str = None

            # Human title from owl:Ontology / skos:ConceptScheme in this named graph (bundled TTLs, etc.)
            skip_title_contexts = frozenset(
                ("urn:x-rdflib:default", "", "urn:meta:sources", "urn:semantic-links",
                 "urn:concept-alignments")
            )
            display_name: Optional[str] = None
            if context_str not in skip_title_contexts:
                try:
                    display_name = best_display_title_from_graph(context)
                except Exception as e:
                    logger.debug("Could not derive display title for context %s: %s", context_str, e)

            taxonomies.append(SemanticModelOntology(
                name=name,
                display_name=display_name,
                description=f"{source_type.title()} taxonomy: {name}",
                source_type=source_type,
                format=format_str,
                concepts_count=concepts_count,
                properties_count=properties_count
            ))

        return sorted(taxonomies, key=lambda t: (t.source_type, t.name))

    def _compute_stats(self, all_concepts: List, taxonomies: List) -> Any:
        """Compute stats without caching - used for building persistent cache"""
        from src.models.ontology import TaxonomyStats

        total_concepts = sum(t.concepts_count for t in taxonomies)
        total_properties = sum(t.properties_count for t in taxonomies)

        # Get concepts by type
        concepts_by_type = {}
        for concept in all_concepts:
            concept_type = concept.concept_type
            concepts_by_type[concept_type] = concepts_by_type.get(concept_type, 0) + 1

        # Count top-level concepts (those without parents)
        top_level_concepts = sum(1 for concept in all_concepts if not concept.parent_concepts)

        return TaxonomyStats(
            total_concepts=total_concepts,
            total_properties=total_properties,
            taxonomies=taxonomies,
            concepts_by_type=concepts_by_type,
            top_level_concepts=top_level_concepts
        )

    # Call after create/update/delete/enable/disable
    def on_models_changed(self) -> None:
        try:
            # rebuild_graph_from_enabled() already clears every cache tier and
            # then rebuilds both the in-memory snapshots and the persistent JSON
            # files from the fresh graph. Calling _invalidate_cache() afterwards
            # would delete those just-built files and null the snapshots again,
            # forcing every subsequent read to recompute SPARQL over the whole
            # graph — the root cause of the post-mutation slowdown. So do NOT
            # invalidate here; the rebuild is the authoritative refresh.
            self.rebuild_graph_from_enabled()
        except Exception as e:
            logger.error(f"Failed to rebuild RDF graph: {e}")
        self._schedule_glossary_reindex()

    def _invalidate_cache(self) -> None:
        """Clear all cache entries (in-memory + persistent file cache).

        Resets every cache pointer so subsequent reads recompute from the
        DB-backed graph. Critical for keeping the Concepts UI consistent
        after collection/concept/link mutations.
        """
        self._cache.clear()

        self._cached_concepts = None
        self._cached_taxonomies = None
        self._cached_stats = None

        # P0-8: every targeted write (create/update/publish/deprecate/retire)
        # calls this AFTER patching the served graph, so treat it as a freshness
        # bump — the graph now reflects the just-committed change.
        self._graph_last_refreshed = datetime.now(timezone.utc)

        cache_dir = self._data_dir / "cache"
        if cache_dir.exists():
            for cache_file in ["concepts_all.json", "taxonomies.json", "stats.json"]:
                cache_path = cache_dir / cache_file
                if cache_path.exists():
                    try:
                        cache_path.unlink()
                        logger.debug(f"Deleted persistent cache file: {cache_file}")
                    except Exception as e:
                        logger.warning(f"Failed to delete cache file {cache_file}: {e}")

        logger.info("Semantic models cache invalidated (in-memory and persistent)")
        self._schedule_glossary_reindex()

    # --- search index: glossary terms -------------------------------------
    # Concepts come out of the RDF graph via the concept cache, so they are
    # re-indexed as a set: every mutation path ends in _invalidate_cache() or
    # on_models_changed(), which schedule one debounced background refresh of
    # all glossary-term entries (a burst of edits costs one refresh).
    _GLOSSARY_REINDEX_DEBOUNCE_SECONDS = 1.0

    def _schedule_glossary_reindex(self) -> None:
        if getattr(self, "_search_manager", None) is None:
            return  # startup / tests: the initial index build covers it
        lock = self.__dict__.setdefault("_glossary_reindex_lock", threading.Lock())
        with lock:
            if self.__dict__.get("_glossary_reindex_pending"):
                return
            self._glossary_reindex_pending = True
        threading.Thread(
            target=self._run_glossary_reindex, name="glossary-reindex", daemon=True,
        ).start()

    def _run_glossary_reindex(self, debounce: Optional[float] = None) -> None:
        time.sleep(self._GLOSSARY_REINDEX_DEBOUNCE_SECONDS if debounce is None else debounce)
        # One refresh at a time: a refresh scheduled after this one clears the
        # pending flag reads the graph after this one wrote, so the newest
        # state always lands last.
        with self.__dict__.setdefault("_glossary_refresh_lock", threading.Lock()):
            with self.__dict__.setdefault("_glossary_reindex_lock", threading.Lock()):
                self._glossary_reindex_pending = False
            try:
                items = self.get_search_index_items()
                search_manager = getattr(self, "_search_manager", None)
                if search_manager is None:
                    return
                if not items:
                    # get_search_index_items() returns [] on errors too; don't let a
                    # failed read empty the glossary (an emptied graph is rare, and
                    # its leftover entries only cost a stale hit).
                    logger.warning(
                        "Glossary search refresh returned no terms; keeping the current entries."
                    )
                    return
                search_manager.replace_type("glossary-term", items)
                logger.info(f"Glossary search entries refreshed ({len(items)} terms).")
            except Exception as e:
                logger.warning(f"Glossary search refresh failed: {e}")

    def graph_freshness(self) -> Dict[str, Any]:
        """Explicit graph-freshness surface for the UI (P0-8, API contract §6).

        Returns:
          - last_refreshed: ISO ts of the last rebuild OR targeted patch of the
            served in-memory graph (so users SEE that their edit is live).
          - concept_count: current concepts in the served graph.
          - uc_synced_at / uc_next_sync_est: last successful uc_tag_sync run end
            and a rough next-run estimate — surfaced SEPARATELY so "not yet synced
            to UC" (eventual, ~4h) is not confused with "not saved". Reuses the
            same job-run source as get_tag_delivery_stats; null when unavailable.
        """
        # concept_count from taxonomy stats (cached, always fresh post-rebuild).
        try:
            concept_count = self.get_taxonomy_stats().total_concepts
        except Exception:
            logger.warning("graph_freshness: could not compute concept_count", exc_info=True)
            concept_count = 0

        uc_synced_at, uc_next_sync_est = self._uc_sync_timing()

        return {
            "last_refreshed": self._graph_last_refreshed.isoformat(),
            "concept_count": concept_count,
            "uc_synced_at": uc_synced_at,
            "uc_next_sync_est": uc_next_sync_est,
        }

    def _uc_sync_timing(self):
        """(last_successful_uc_tag_sync_end_iso, next_run_estimate_iso) or (None, None).

        Reuses the existing uc_tag_sync job-run history (same source as
        get_tag_delivery_stats). Does NOT invent a new job. The uc_tag_sync job
        runs on roughly a 4h cadence (PRD §2); estimate = last success + 4h.
        Returns (None, None) if the job never ran or timing isn't readable.
        """
        try:
            from src.repositories.workflow_job_runs_repository import workflow_job_run_repo
            runs = workflow_job_run_repo.get_recent_runs(self._db, workflow_id='uc_tag_sync', limit=20)
            for r in runs:
                if r.result_state == 'SUCCESS' and r.end_time:
                    synced = datetime.fromtimestamp(r.end_time / 1000, tz=timezone.utc)
                    nxt = synced + timedelta(hours=4)
                    return synced.isoformat(), nxt.isoformat()
        except Exception as e:
            logger.warning(f"graph_freshness: could not read uc_tag_sync timing: {e}")
        return None, None

    def reload_graph(self) -> Dict[str, Any]:
        """Force a full rebuild of the served graph and return freshness (P0-8).

        The user-facing 'Reload graph' backstop. rebuild_graph_from_enabled
        advances last_refreshed; we then return the freshness object.
        """
        self.rebuild_graph_from_enabled()
        return self.graph_freshness()

    @staticmethod
    def _extract_source_context(context_name: str) -> Optional[str]:
        """Map a named-graph IRI (`context_name`) to the human-friendly
        source bucket label used by `concepts-grouped` and the collection
        counters.

        Keep this as the single source of truth: every URN prefix the app
        understands MUST be handled here, otherwise concepts get dropped
        into the catch-all "Unassigned" bucket and their owning collection
        appears empty (Bug 4).
        """
        if not context_name:
            return None
        prefix_map = (
            ("urn:taxonomy:", None),
            ("urn:semantic-model:", None),
            ("urn:schema:", None),
            ("urn:glossary:", None),
            ("urn:ontology:", None),
        )
        for prefix, _ in prefix_map:
            if context_name.startswith(prefix):
                return context_name[len(prefix):]
        if context_name.startswith("urn:demo"):
            return "Demo Data"
        if context_name.startswith("urn:app-entities"):
            return "Application Entities"
        return None

    def _get_cached(self, key: str) -> Optional[Any]:
        """Get cached value if still valid"""
        if key in self._cache:
            cached = self._cache[key]
            if cached.is_valid():
                logger.debug(f"Cache hit for key: {key}")
                return cached.value
            else:
                logger.debug(f"Cache expired for key: {key}")
                del self._cache[key]
        return None

    def _set_cached(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        """Store value in cache with TTL"""
        self._cache[key] = CachedResult(value, ttl_seconds)
        logger.debug(f"Cached value for key: {key} (TTL: {ttl_seconds}s)")

    def query(
        self, sparql: str, max_results: int = 1000, timeout_seconds: int = 30,
        bindings: Optional[Dict[str, Any]] = None,
    ) -> List[dict]:
        """Execute a SPARQL query with security and safety constraints.
        
        Args:
            sparql: The SPARQL query string
            max_results: Maximum number of results to return (default: 1000)
            timeout_seconds: Query execution timeout in seconds (default: 30)
            bindings: Values for query variables (rdflib ``initBindings``), so
                user input is passed as data and never spliced into the query
            
        Returns:
            List of result dictionaries
            
        Raises:
            ValueError: If query validation fails or execution times out;
                a coded ``SparqlQueryRefusedError`` for SERVICE and dataset clauses
        """
        # Validate query first
        validation_error = SPARQLQueryValidator.validate(sparql)
        if validation_error:
            logger.warning(f"SPARQL query validation failed: {validation_error}")
            raise ValueError(f"Invalid SPARQL query: {validation_error}")
        
        # Log sanitized query for security auditing
        sanitized = SPARQLQueryValidator.sanitize_for_logging(sparql)
        logger.info(f"Executing validated SPARQL query: {sanitized}")
        
        # Refuse SERVICE and dataset clauses, then run the parsed query that was checked.
        prepared = SPARQLQueryValidator.prepare(sparql, dict(self._graph.namespaces()))

        results = []
        try:
            # Execute with timeout (Unix-like systems only)
            with timeout(timeout_seconds):
                qres = self._graph.query(prepared, initBindings=bindings or {})
                
                # Limit results to prevent memory exhaustion
                for idx, row in enumerate(qres):
                    if idx >= max_results:
                        logger.warning(f"Query results truncated at {max_results} rows")
                        break
                    
                    # rdflib QueryResult rows are tuple-like
                    result_row = {}
                    for var_idx, var in enumerate(qres.vars):
                        key = str(var)
                        val = row[var_idx]
                        result_row[key] = str(val) if val is not None else None
                    results.append(result_row)
                
                logger.info(f"SPARQL query completed successfully, returned {len(results)} results")
                
        except TimeoutError:
            logger.error(f"SPARQL query timeout after {timeout_seconds} seconds")
            raise ValueError(f"Query execution timeout - query too expensive (limit: {timeout_seconds}s)")
        except Exception as e:
            logger.error(f"SPARQL query execution error: {e}", exc_info=True)
            raise ValueError(f"Query execution failed: {str(e)}")
        
        return results

    # Simple prefix search over resources and properties (case-insensitive contains)
    def prefix_search(self, prefix: str, limit: int = 20) -> List[dict]:
        q = prefix.lower()
        seen = set()
        results: List[dict] = []
        for s, p, o in self._graph:
            for term, kind in ((s, 'resource'), (p, 'property')):
                if term is None:
                    continue
                name = str(term)
                if q in name.lower() and name not in seen:
                    results.append({ 'value': name, 'type': kind })
                    seen.add(name)
                    if len(results) >= limit:
                        return results
        return results

    # Search for classes/concepts with optional text filter
    def find_concept_iris_by_label(self, label: str, limit: int = 20) -> List[str]:
        """IRIs whose rdfs:label / skos:prefLabel / skos:altLabel equals ``label``
        (case variants, untagged or @en). Uses indexed literal lookups rather than
        SPARQL, so it is safe off the main thread and needs no query escaping."""
        text = (label or "").strip()
        if not text:
            return []
        variants = {text, text.lower(), text.upper(), text.title()}
        literals = [Literal(v) for v in variants] + [Literal(v, lang="en") for v in variants]
        found: List[str] = []
        for context in self._graph.contexts():
            for pred in (RDFS.label, SKOS.prefLabel, SKOS.altLabel):
                for lit in literals:
                    for subj in context.subjects(pred, lit):
                        iri = str(subj)
                        if not isinstance(subj, BNode) and iri not in found:
                            found.append(iri)
                            if len(found) >= limit:
                                return found
        return found

    def search_concepts(self, text_filter: str = "", limit: int = 50) -> List[dict]:
        sparql_query = f"""
        PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
        PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
        PREFIX owl: <http://www.w3.org/2002/07/owl#>
        SELECT DISTINCT ?class_iri ?label
        WHERE {{
            {{
                ?class_iri a rdfs:Class .
            }}
            UNION
            {{
                ?class_iri rdfs:subClassOf ?other .
            }}
            UNION
            {{
                ?class_iri a skos:Concept .
            }}
            UNION
            {{
                ?class_iri a owl:Class .
            }}
            OPTIONAL {{ ?class_iri rdfs:label ?label }}
            OPTIONAL {{ ?class_iri skos:prefLabel ?label }}
            {_TEXT_FILTER.format(subject='?class_iri') if text_filter.strip() else ''}
        }}
        ORDER BY ?class_iri
        LIMIT {int(limit)}
        """
        
        try:
            raw_results = self.query(sparql_query, bindings=_text_filter_bindings(text_filter))
            results = []
            for row in raw_results:
                class_iri = row.get('class_iri', '')
                label = row.get('label', '')
                
                # Use label if available, otherwise extract last part of IRI
                if label and label.strip():
                    display_name = label.strip()
                else:
                    # Extract the last segment after # or /
                    if '#' in class_iri:
                        display_name = class_iri.split('#')[-1]
                    elif '/' in class_iri:
                        display_name = class_iri.split('/')[-1]
                    else:
                        display_name = class_iri
                
                results.append({
                    'value': class_iri,
                    'label': display_name,
                    'type': 'class'
                })
            
            return results
        except Exception as e:
            # If SPARQL fails, fall back to empty results
            return []

    def search_concepts_by_type(
        self,
        text_filter: str,
        concept_types: List[str],
        limit: int = 50,
        source_context: Optional[str] = None,
    ) -> List[dict]:
        """Search the cached concept list, keeping only the given concept types.

        Unlike ``search_concepts`` (SPARQL, every row typed 'class'), this reads
        ``get_grouped_concepts()`` (system sources included, so imported or
        bundled classes stay selectable) and reports each concept's real
        ``concept_type``. Unknown types are ignored. The text filter is a
        case-insensitive contains on the primary label, all language labels
        and the IRI. ``source_context`` (optional) keeps only concepts of that
        scheme, matched exactly against each concept's group key (the
        collection's ``source_key``, e.g. 'finance').

        Returns the ``search_concepts`` shape plus each concept's group key:
        [{value, label, type, source_context}].
        """
        allowed = {
            t.strip().lower() for t in (concept_types or [])
            if t and t.strip().lower() in _VALID_CONCEPT_TYPES
        }
        if not allowed:
            return []
        needle = (text_filter or "").strip().lower()

        seen: set = set()
        results: List[dict] = []
        for concepts in self.get_grouped_concepts().values():
            for concept in concepts:
                if concept.iri in seen:
                    continue
                if source_context is not None and concept.source_context != source_context:
                    continue
                concept_type = _normalise_concept_type(concept.concept_type)
                if concept_type not in allowed:
                    continue
                if needle:
                    haystack = [concept.iri, concept.label or ""] + list((concept.labels or {}).values())
                    if not any(needle in (h or "").lower() for h in haystack):
                        continue
                seen.add(concept.iri)
                label = (concept.label or "").strip()
                if not label:
                    # Same fallback as search_concepts: last IRI segment
                    label = concept.iri.split('#')[-1] if '#' in concept.iri else concept.iri.split('/')[-1]
                results.append({
                    'value': concept.iri,
                    'label': label,
                    'type': concept_type,
                    'source_context': concept.source_context,
                })

        results.sort(key=lambda r: r['label'].lower())
        return results[:max(limit, 0)]

    def search_properties(self, text_filter: str = "", limit: int = 50) -> List[dict]:
        """Search for properties in the semantic models using SPARQL.

        Returns:
        - OWL properties (owl:ObjectProperty, owl:DatatypeProperty)
        - RDFS properties (rdfs:Property)
        """
        sparql_query = f"""
        PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
        PREFIX owl: <http://www.w3.org/2002/07/owl#>
        SELECT DISTINCT ?property_iri ?label
        WHERE {{
            {{
                ?property_iri a owl:ObjectProperty .
            }}
            UNION
            {{
                ?property_iri a owl:DatatypeProperty .
            }}
            UNION
            {{
                ?property_iri a rdfs:Property .
            }}
            OPTIONAL {{ ?property_iri rdfs:label ?label }}
            {_TEXT_FILTER.format(subject='?property_iri') if text_filter.strip() else ''}
        }}
        ORDER BY ?property_iri
        LIMIT {int(limit)}
        """

        try:
            raw_results = self.query(sparql_query, bindings=_text_filter_bindings(text_filter))
            results = []
            for row in raw_results:
                property_iri = row.get('property_iri', '')
                label = row.get('label', '')

                # Use label if available, otherwise extract last part of IRI
                if label and label.strip():
                    display_name = label.strip()
                else:
                    # Extract the last segment after # or /
                    if '#' in property_iri:
                        display_name = property_iri.split('#')[-1]
                    elif '/' in property_iri:
                        display_name = property_iri.split('/')[-1]
                    else:
                        display_name = property_iri

                results.append({
                    'value': property_iri,
                    'label': display_name,
                    'type': 'property'
                })

            return results
        except Exception as e:
            # If SPARQL fails, fall back to empty results
            return []

    def get_child_concepts(self, parent_iri: str, limit: int = 10) -> List[dict]:
        """Get child concepts of a given parent concept for suggestions."""
        if not parent_iri:
            return []
            
        try:
            parent_concept = self.get_concept_details(parent_iri)
            if not parent_concept or not parent_concept.child_concepts:
                return []
            
            # Convert child concept IRIs to the format expected by the dialog
            results = []
            for child_iri in parent_concept.child_concepts[:limit]:
                child_concept = self.get_concept_details(child_iri)
                if child_concept:
                    results.append({
                        'value': child_iri,
                        'label': child_concept.label,
                        'type': 'class'
                    })
            
            return results
        except Exception as e:
            logger.error(f"Failed to get child concepts for {parent_iri}: {e}")
            return []

    def find_best_ancestor_concept_iri(self, parent_iris: List[str]) -> str:
        """Find the first parent IRI in the hierarchy that has child concepts available."""
        if not parent_iris:
            return ""
        
        for parent_iri in parent_iris:
            if parent_iri:
                try:
                    child_concepts = self.get_child_concepts(parent_iri, limit=1)
                    if child_concepts:
                        return parent_iri
                except Exception as e:
                    logger.debug(f"Failed to get child concepts for {parent_iri}: {e}")
                    continue
        
        return ""

    def search_concepts_with_suggestions(self, text_filter: str = "", parent_iris: List[str] = None, limit: int = 50) -> dict:
        """Search for concepts with suggested child concepts first if parent_iris is provided.
        
        Args:
            text_filter: Text filter for concept search
            parent_iris: List of parent concept IRIs in hierarchy order (nearest first)
            limit: Maximum number of results to return
        """
        suggested = []
        other_results = []
        
        # Find the best parent concept from the hierarchy
        if parent_iris:
            best_parent_iri = self.find_best_ancestor_concept_iri(parent_iris)
            if best_parent_iri:
                suggested = self.get_child_concepts(best_parent_iri, limit=10)
        
        # Get all matching concepts
        all_results = self.search_concepts(text_filter, limit=limit)
        
        # Filter out suggested concepts from other results
        suggested_iris = {result['value'] for result in suggested}
        other_results = [result for result in all_results if result['value'] not in suggested_iris]
        
        return {
            'suggested': suggested,
            'other': other_results
        }

    def search_properties_with_suggestions(self, text_filter: str = "", parent_iris: List[str] = None, limit: int = 50) -> dict:
        """Search for properties with suggested child properties first if parent_iris is provided.

        Args:
            text_filter: Text filter for property search
            parent_iris: List of parent concept IRIs in hierarchy order (nearest first)
            limit: Maximum number of results to return
        """
        # For properties, we don't typically have parent-child hierarchies like concepts,
        # so we'll return empty suggestions and all properties as "other"
        suggested = []

        # Get all matching properties
        all_results = self.search_properties(text_filter, limit=limit)

        return {
            'suggested': suggested,
            'other': all_results
        }

    # Outgoing neighbors of a resource: returns distinct predicate/object pairs
    def neighbors(self, resource_iri: str, limit: int = 200) -> List[dict]:
        from rdflib import URIRef
        from rdflib.namespace import RDF
        results: List[dict] = []
        seen: set[tuple[str, str, str]] = set()  # (direction, predicate, display)
        count = 0
        uri = URIRef(resource_iri)
        label_cache: Dict[str, Dict[str, Dict[str, str]]] = {}

        def label_map(node: any) -> Dict[str, Dict[str, str]]:
            """Language-keyed labels of a resource, skos:prefLabel kept apart from rdfs:label."""
            if not isinstance(node, URIRef):
                return {'prefLabel': {}, 'rdfsLabel': {}}
            key = str(node)
            if key not in label_cache:
                maps = collect_label_maps(self._graph, node)
                label_cache[key] = maps
            return label_cache[key]

        def detect_type(node: any) -> str:
            if not isinstance(node, URIRef):
                return 'literal'
            try:
                for _ in self._graph.triples((None, node, None)):
                    return 'property'
            except Exception:
                pass
            try:
                for _ in self._graph.triples((node, RDF.type, RDF.Property)):
                    return 'property'
            except Exception:
                pass
            return 'resource'

        def add(direction: str, predicate, display_node, step_node):
            nonlocal count
            display_str = str(display_node)
            key = (direction, str(predicate), display_str)
            if key in seen:
                return
            seen.add(key)
            item = {
                'direction': direction,
                'predicate': str(predicate),
                'display': display_str,
                'displayType': detect_type(display_node),
                'displayLabels': label_map(display_node),
                'predicateLabels': label_map(predicate),
                'stepIri': str(step_node) if isinstance(step_node, URIRef) else None,
                'stepIsResource': isinstance(step_node, URIRef),
            }
            results.append(item)
            count += 1

        # 1) Outgoing (uri as subject) → show object
        for _, p, o in self._graph.triples((uri, None, None)):
            if count >= limit:
                break
            add('outgoing', p, o, o)

        # 2) Incoming (uri as object) → show subject
        for s, p, _ in self._graph.triples((None, None, uri)):
            if count >= limit:
                break
            add('incoming', p, s, s)

        # 3) Predicate usage (uri as predicate) → show both subject and object entries
        for s, _, o in self._graph.triples((None, uri, None)):
            if count >= limit:
                break
            add('predicate', uri, s, s)
            if count >= limit:
                break
            add('predicate', uri, o, o)

        return results

    def get_resource_description(
        self, resource_iri: str, expand_blank_depth: int = 1
    ) -> Dict[str, Any]:
        """Get full description of a resource: all direct triples plus expanded blank nodes.

        For SHACL shapes with nested sh:property [ ... ], the blank node contents
        (path, minInclusive, etc.) are included in expanded form so the UI can show them.
        """
        from rdflib import URIRef

        uri = URIRef(resource_iri)
        triples_out: List[Dict[str, Any]] = []

        def serialize_object(obj: Any) -> tuple[str, str, Any]:
            """Return (object_value, objectType, subject_ref_for_expansion or None).
            subject_ref_for_expansion is the node to use for (node, None, None) triples.
            """
            if isinstance(obj, Literal):
                return (str(obj), "literal", None)
            if isinstance(obj, URIRef):
                # Skolemized blank nodes are stored as URIs; expand them like bnodes
                obj_str = str(obj)
                if obj_str.startswith("urn:ontos:bnode:"):
                    return (obj_str, "bnode", obj)
                return (obj_str, "uri", None)
            if isinstance(obj, BNode):
                return (str(obj), "bnode", obj)
            return (str(obj), "literal", None)

        for _s, p, o in self._graph.triples((uri, None, None)):
            obj_val, obj_type, expand_subj = serialize_object(o)
            entry: Dict[str, Any] = {
                "predicate": str(p),
                "object": obj_val,
                "objectType": obj_type,
            }
            if obj_type == "bnode" and expand_subj is not None and expand_blank_depth >= 1:
                expanded: List[Dict[str, Any]] = []
                for _bs, bp, bo in self._graph.triples((expand_subj, None, None)):
                    bo_val, bo_type, _ = serialize_object(bo)
                    expanded.append({
                        "predicate": str(bp),
                        "object": bo_val,
                        "objectType": bo_type,
                    })
                entry["expanded"] = expanded
            triples_out.append(entry)

        return {"iri": resource_iri, "triples": triples_out}

    # --- App Entities & Incremental Link Updates ---

    def _load_app_entities_into_graph(self) -> None:
        """Load core application entities into the RDF graph with labels/types.

        Adds triples into the 'urn:app-entities' named graph so they persist across rebuilds.
        """
        from sqlalchemy import text as sql_text
        from rdflib.namespace import RDF

        context = self._graph.get_context("urn:app-entities")

        # Data Domains: table data_domains(id, name)
        try:
            rows = self._db.execute(sql_text("SELECT id, name FROM data_domains")).fetchall()
            for r in rows:
                subj = URIRef(f"urn:ontos:data_domain:{r[0]}")
                context.add((subj, RDF.type, URIRef("urn:ontos:entity-type:data_domain")))
                if r[1]:
                    context.add((subj, RDFS.label, Literal(str(r[1]))))
        except Exception as e:
            logger.debug(f"Skipping data domains load into graph: {e}")

        # Data Products: ODPS v1.0.0 schema - use data_products table with id and name fields
        try:
            rows = self._db.execute(sql_text("SELECT id, name FROM data_products")).fetchall()
            for r in rows:
                subj = URIRef(f"urn:ontos:data_product:{r[0]}")
                context.add((subj, RDF.type, URIRef("urn:ontos:entity-type:data_product")))
                if r[1]:
                    context.add((subj, RDFS.label, Literal(str(r[1]))))
        except Exception as e:
            logger.debug(f"Skipping data products load into graph: {e}")

        # Data Contracts: table data_contracts(id, name)
        try:
            rows = self._db.execute(sql_text("SELECT id, name FROM data_contracts")).fetchall()
            for r in rows:
                subj = URIRef(f"urn:ontos:data_contract:{r[0]}")
                # Add both internal type and ODCS standard type
                context.add((subj, RDF.type, URIRef("urn:ontos:entity-type:data_contract")))
                context.add((subj, RDF.type, URIRef("http://odcs.bitol.io/terms#DataContract")))
                if r[1]:
                    context.add((subj, RDFS.label, Literal(str(r[1]))))
        except Exception as e:
            logger.debug(f"Skipping data contracts load into graph: {e}")

        # Assets: polymorphic AssetDb rows (Table, View, Dataset, Dashboard, Notebook, Column, ...)
        # Joined to asset_types so we can emit a per-type rdf:type alongside the generic 'asset' type.
        try:
            rows = self._db.execute(sql_text(
                "SELECT a.id, a.name, at.name AS type_name "
                "FROM assets a LEFT JOIN asset_types at ON a.asset_type_id = at.id"
            )).fetchall()
            for r in rows:
                subj = URIRef(f"urn:ontos:asset:{r[0]}")
                context.add((subj, RDF.type, URIRef("urn:ontos:entity-type:asset")))
                if r[2]:
                    type_slug = str(r[2]).strip().lower().replace(' ', '_')
                    if type_slug:
                        context.add((subj, RDF.type, URIRef(f"urn:ontos:asset-type:{type_slug}")))
                if r[1]:
                    context.add((subj, RDFS.label, Literal(str(r[1]))))
        except Exception as e:
            logger.debug(f"Skipping assets load into graph: {e}")

    def add_entity_semantic_link_to_graph(self, entity_type: str, entity_id: str, iri: str, created_by: Optional[str] = None) -> None:
        """Incrementally add a single semantic link triple into the graph and database.
        
        Dual-write: Updates both the in-memory graph AND persists to rdf_triples table.
        The entity_semantic_links table is the primary record (written by SemanticLinksManager),
        this ensures the triple is also in rdf_triples for graph queries.
        """
        context_name = "urn:semantic-links"
        subject_uri = f"urn:ontos:{entity_type}:{entity_id}"
        predicate_uri = str(ONTOS.semanticAssignment)
        
        # Add to in-memory graph
        try:
            context = self._graph.get_context(context_name)
            subj = URIRef(subject_uri)
            obj = URIRef(iri)
            context.add((subj, ONTOS.semanticAssignment, obj))
        except Exception as e:
            logger.warning(f"Failed to add semantic link to in-memory graph: {e}")
        
        # Persist to database (dual-write)
        try:
            rdf_triples_repo.add_triple(
                db=self._db,
                subject_uri=subject_uri,
                predicate_uri=predicate_uri,
                object_value=iri,
                object_is_uri=True,
                context_name=context_name,
                source_type='link',
                source_identifier=f"{entity_type}:{entity_id}",
                created_by=created_by,
            )
            self._db.commit()
        except Exception as e:
            logger.warning(f"Failed to persist semantic link to database: {e}")

    def forget_entity_semantic_links(self, links: List[Tuple[str, str, str]]) -> None:
        """Take semantic links out of the in-memory graph only: their rows and ``rdf_triples`` rows were
        already deleted in the caller's transaction (entity delete cleanup, #1483). Best effort."""
        self._apply_entity_links_in_memory(links, add=False)

    def learn_entity_semantic_links(self, links: List[Tuple[str, str, str]]) -> None:
        """Put semantic links into the in-memory graph only (their rows were written by the caller)."""
        self._apply_entity_links_in_memory(links, add=True)

    def _apply_entity_links_in_memory(self, links: List[Tuple[str, str, str]], *, add: bool) -> None:
        if not links:
            return
        try:
            context = self._graph.get_context("urn:semantic-links")
            for entity_type, entity_id, iri in links:
                triple = (URIRef(f"urn:ontos:{entity_type}:{entity_id}"), ONTOS.semanticAssignment, URIRef(iri))
                (context.add if add else context.remove)(triple)
            self._invalidate_cache()
        except Exception as e:
            logger.warning(f"Failed to update the in-memory graph for {len(links)} semantic link(s): {e}")

    def learn_concept_alignment(self, source_iri: str, predicate_iri: str, target_iri: str) -> None:
        """Put an accepted concept alignment (``source`` skos:xMatch ``target``) into the
        in-memory graph only: the caller wrote and committed its ``rdf_triples`` row (#2189)."""
        self._apply_concept_alignment(source_iri, predicate_iri, target_iri, add=True)

    def forget_concept_alignment(
        self, source_iri: str, predicate_iri: str, target_iri: str
    ) -> None:
        self._apply_concept_alignment(source_iri, predicate_iri, target_iri, add=False)

    def _apply_concept_alignment(
        self, source_iri: str, predicate_iri: str, target_iri: str, *, add: bool
    ) -> None:
        try:
            context = self._graph.get_context("urn:concept-alignments")
            triple = (URIRef(source_iri), URIRef(predicate_iri), URIRef(target_iri))
            (context.add if add else context.remove)(triple)
            # No cache is invalidated: the concept list, taxonomies, stats, glossary search index
            # and alignment profiles are built from typed concept subjects and per-concept
            # triples, none of which is in this graph. neighbors() reads the graph live.
        except Exception as e:
            logger.warning("Failed to update the graph for a concept alignment: %s", e)

    def remove_entity_semantic_link_from_graph(self, entity_type: str, entity_id: str, iri: str) -> None:
        """Incrementally remove a single semantic link triple from the graph and database.
        
        Dual-write: Removes from both the in-memory graph AND rdf_triples table.
        """
        context_name = "urn:semantic-links"
        subject_uri = f"urn:ontos:{entity_type}:{entity_id}"
        predicate_uri = str(ONTOS.semanticAssignment)
        
        # Remove from in-memory graph
        try:
            context = self._graph.get_context(context_name)
            subj = URIRef(subject_uri)
            obj = URIRef(iri)
            context.remove((subj, ONTOS.semanticAssignment, obj))
        except Exception as e:
            logger.warning(f"Failed to remove semantic link from in-memory graph: {e}")
        
        # Remove from database (dual-write)
        try:
            rdf_triples_repo.remove_triple(
                db=self._db,
                subject_uri=subject_uri,
                predicate_uri=predicate_uri,
                object_value=iri,
                context_name=context_name,
            )
            self._db.commit()
        except Exception as e:
            logger.warning(f"Failed to remove semantic link from database: {e}")

    # --- New Ontology Methods ---
    
    def get_taxonomies(self) -> List[SemanticModelOntology]:
        """Get all available taxonomies/ontologies with their metadata"""
        # Prefer in-memory cache (always fresh after rebuild)
        if self._cached_taxonomies is not None:
            return self._cached_taxonomies

        # Cold start: fall back to persistent file cache. Populate the in-memory
        # snapshot too so we don't re-read + re-parse the file on every request.
        # (File presence implies no mutation since the last rebuild — invalidation
        # deletes these files — so loading it into memory is not a staleness risk.)
        cache_file = self._data_dir / "cache" / "taxonomies.json"
        if cache_file.exists():
            try:
                with open(cache_file, "r") as f:
                    data = json.load(f)
                    taxonomies = [SemanticModelOntology(**item) for item in data]
                    self._cached_taxonomies = taxonomies
                    return taxonomies
            except Exception as e:
                logger.warning(f"Failed to load taxonomies from persistent cache: {e}")

        # Cold cache: warm both tiers once so subsequent reads hit the cache
        # instead of recomputing per request. Falls back to a direct compute if
        # warming fails for any reason.
        if self._ensure_caches_warm() and self._cached_taxonomies is not None:
            return self._cached_taxonomies

        logger.warning("Persistent cache not found for taxonomies, computing live")
        taxonomies = self._compute_taxonomies()
        return taxonomies

    def _compute_all_concepts(self, taxonomy_name: str = None) -> List[OntologyConcept]:
        """Compute all concepts without caching - used for building persistent cache"""
        concepts = []

        # Determine which context NAMES to search. We derive the name set from
        # the UNION graph's quads (self._graph.quads) rather than iterating
        # self._graph.contexts(): the latter has been observed to omit / return
        # empty member graphs for some contexts (a whole scheme's concepts then
        # vanished from Explore though quads over the union clearly contain them).
        # get_context(name) below always returns a working handle onto the store.
        if taxonomy_name:
            target_contexts = {
                f"urn:taxonomy:{taxonomy_name}",
                f"urn:semantic-model:{taxonomy_name}",
                f"urn:schema:{taxonomy_name}",
                f"urn:glossary:{taxonomy_name}",
                f"urn:ontology:{taxonomy_name}",
            }
            context_names = sorted(target_contexts)
        else:
            names = set()
            for _s, _p, _o, ctx in self._graph.quads((None, None, None, None)):
                if ctx is None:
                    continue
                cid = getattr(ctx, 'identifier', ctx)
                cid = str(cid)
                if cid and cid != "urn:x-rdflib:default":
                    names.add(cid)
            context_names = sorted(names)

        contexts_to_search = [
            (name, self._graph.get_context(URIRef(name))) for name in context_names
        ]

        # rdf:type objects that mark a subject as an enumerable "concept" (class /
        # SKOS concept / property / individual). Collected via plain triple-pattern
        # lookups below.
        # NOTE: skos:ConceptScheme is deliberately EXCLUDED. A ConceptScheme is the
        # scheme's own top node (e.g. an uploaded file's <...#DefinitionApprovals>),
        # not a browseable concept — enumerating it produced a phantom concept named
        # after the file/scheme in Explore. The scheme header is surfaced separately
        # (collection metadata), not as a concept row.
        _CONCEPT_TYPE_OBJECTS = (
            RDFS.Class, OWL.Class, SKOS.Concept,
            RDF.Property, OWL.ObjectProperty, OWL.DatatypeProperty,
            OWL.AnnotationProperty, OWL.NamedIndividual,
        )
        # Vocabulary namespaces whose own terms must never be listed as concepts.
        _VOCAB_PREFIXES = (
            "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
            "http://www.w3.org/2000/01/rdf-schema#",
            "http://www.w3.org/2004/02/skos/core#",
            "http://www.w3.org/2002/07/owl#",
            "urn:ontos:bnode:",
        )

        for context_name, context in contexts_to_search:
            # Enumerate concept subjects via TRIPLE-PATTERN lookups, NOT SPARQL.
            # A per-context ``context.query(...)`` over a ConjunctiveGraph member
            # graph evaluates the UNION/OPTIONAL/BIND pattern inconsistently and
            # silently drops rows (observed live: 2 of 4 e2e-author concepts
            # returned, though every one is present in the store and the SAME
            # pattern over the UNION graph returns all 4). ``context.subjects()``
            # is a direct index scan and returns every match deterministically.
            try:
                seen_iris = set()
                unique_concept_iris = []

                def _add_subject(subj):
                    if isinstance(subj, BNode):
                        return
                    s = str(subj)
                    if s in seen_iris:
                        return
                    if any(s.startswith(p) for p in _VOCAB_PREFIXES):
                        return
                    seen_iris.add(s)
                    unique_concept_iris.append(s)

                # Typed subjects (class / concept / property / individual).
                for type_obj in _CONCEPT_TYPE_OBJECTS:
                    for subj in context.subjects(RDF.type, type_obj):
                        _add_subject(subj)
                # Untyped-but-structural: subjects with subClassOf / subPropertyOf
                # (inherited class/property that may lack an explicit rdf:type).
                for subj in context.subjects(RDFS.subClassOf, None):
                    _add_subject(subj)
                for subj in context.subjects(RDFS.subPropertyOf, None):
                    _add_subject(subj)

                logger.debug(f"Processing {len(unique_concept_iris)} unique concepts in context {context_name}")

                # Once per context: governed (editable) schemes default a
                # missing ontos:status to "draft" for display.
                context_editable = self._is_editable_collection_context(context_name)

                # Second pass: process each unique concept
                for concept_iri in unique_concept_iris:
                    concept_uri = URIRef(concept_iri)

                    label_maps = collect_label_maps(context, concept_uri)
                    labels = merge_label_maps(label_maps)

                    # Helper to find label by language with regional variant support (en-US, en-GB -> en)
                    def find_by_lang(d: dict, lang: str) -> str | None:
                        if lang in d:
                            return d[lang]
                        # Try regional variants (e.g., 'en' matches 'en-US', 'en-GB')
                        prefix = lang + '-'
                        for k, v in d.items():
                            if k.startswith(prefix):
                                return v
                        return None
                    
                    # Compute primary label with fallback chain: en/en-* > "" (no lang) > any > IRI local name
                    primary_label = (
                        find_by_lang(labels, 'en') or
                        labels.get('') or
                        (next(iter(labels.values()), None) if labels else None) or
                        concept_iri.split('#')[-1].split('/')[-1]
                    )

                    # Build comments dictionary from all available definitions/comments with language tags
                    comments = {}
                    # Get skos:definition values (preferred)
                    for def_literal in context.objects(concept_uri, SKOS.definition):
                        lang = getattr(def_literal, 'language', None) or ""
                        comments[lang] = str(def_literal)
                    # Get rdfs:comment values (fallback, don't overwrite definition)
                    for comment_literal in context.objects(concept_uri, RDFS.comment):
                        lang = getattr(comment_literal, 'language', None) or ""
                        if lang not in comments:
                            comments[lang] = str(comment_literal)
                    
                    # Compute primary comment with same fallback chain as labels
                    comment = (
                        find_by_lang(comments, 'en') or
                        comments.get('') or
                        (next(iter(comments.values()), None) if comments else None)
                    )

                    # Determine concept type with comprehensive type checking
                    # Check for classes first
                    if (concept_uri, RDF.type, RDFS.Class) in context:
                        concept_type = "class"
                    elif (concept_uri, RDF.type, OWL.Class) in context:
                        concept_type = "class"
                    # Check for SKOS concepts. (skos:ConceptScheme is NOT a concept
                    # type — the scheme header node is excluded from enumeration
                    # above, so it never reaches here.)
                    elif (concept_uri, RDF.type, SKOS.Concept) in context:
                        concept_type = "concept"
                    # Check for all property types
                    elif (concept_uri, RDF.type, RDF.Property) in context:
                        concept_type = "property"
                    elif (concept_uri, RDF.type, OWL.ObjectProperty) in context:
                        concept_type = "property"
                    elif (concept_uri, RDF.type, OWL.DatatypeProperty) in context:
                        concept_type = "property"
                    elif (concept_uri, RDF.type, OWL.AnnotationProperty) in context:
                        concept_type = "property"
                    # Check if it has subPropertyOf (inherited property)
                    elif any(context.objects(concept_uri, RDFS.subPropertyOf)):
                        concept_type = "property"
                    # Check if it has subClassOf but wasn't caught above (inherited class)
                    elif any(context.objects(concept_uri, RDFS.subClassOf)):
                        concept_type = "class"
                    # Check if it has owl:equivalentClass (defined class)
                    elif any(context.objects(concept_uri, OWL.equivalentClass)):
                        concept_type = "class"
                    # Named individuals
                    elif (concept_uri, RDF.type, OWL.NamedIndividual) in context:
                        concept_type = "individual"
                    else:
                        concept_type = "individual"

                    # Get parent concepts/properties. RDF/RDFS/OWL/SKOS
                    # vocabulary IRIs (owl:Class, owl:Thing, ...) are never valid
                    # parents and are filtered out of every source below.
                    # Asserted parents via rdfs:subClassOf (classes),
                    # rdfs:subPropertyOf (properties) and skos:broader (SKOS
                    # concepts + legacy classes), de-duplicated.
                    parent_concepts = self._direct_parent_iris(context, concept_uri)
                    # Handle owl:equivalentClass + owl:intersectionOf (A ≡ B ∩ C implies A ⊑ B)
                    for parent_iri in self._extract_parents_from_owl_equivalent_class(context, concept_uri):
                        if not _is_vocab_iri(parent_iri) and parent_iri not in parent_concepts:
                            parent_concepts.append(parent_iri)
                    # Handle rdf:type relationships (instance-to-class)
                    for parent_type in context.objects(concept_uri, RDF.type):
                        # Only include custom types, not basic RDF/RDFS/SKOS/OWL types
                        parent_type_str = str(parent_type)
                        if not _is_vocab_iri(parent_type_str) and parent_type_str not in parent_concepts:
                            parent_concepts.append(parent_type_str)

                    source_context = self._extract_source_context(context_name)

                    # For properties, extract domain/range and the property
                    # subtype so listings / tree views can render the right
                    # icon (object vs datatype vs annotation).
                    domain_val = None
                    range_val = None
                    property_type_val: Optional[str] = None
                    if concept_type == "property":
                        domains = list(context.objects(concept_uri, RDFS.domain))
                        domains = [d for d in domains if not isinstance(d, BNode) and not self._is_skolemized_bnode(str(d))]
                        domain_val = str(domains[0]) if domains else None
                        ranges = list(context.objects(concept_uri, RDFS.range))
                        ranges = [r for r in ranges if not isinstance(r, BNode) and not self._is_skolemized_bnode(str(r))]
                        range_val = str(ranges[0]) if ranges else None
                        _, property_type_val = self._detect_concept_type(context, concept_uri)

                    # Extract related concepts (skos:related)
                    related_concepts = [str(r) for r in context.objects(concept_uri, SKOS.related)]

                    # Governance status (ONTOS.status). Needed so the Explore
                    # list can render the Status column; without it every row
                    # showed a blank status. Falls back to the created default.
                    status_val = self._display_status(
                        self._get_literal(context, concept_uri, ONTOS.status),
                        concept_type,
                        context_editable,
                    )

                    # Per-concept guard: constructing a single OntologyConcept must
                    # NEVER be able to blank the whole context. A bad value in one
                    # concept (historically an ONTOS.status literal the enum didn't
                    # yet know about, e.g. 'published') raised a Pydantic
                    # ValidationError that the OUTER except swallowed, dropping every
                    # concept in the scheme from Explore. Now one bad concept is
                    # skipped and the rest still enumerate.
                    try:
                        concepts.append(OntologyConcept(
                            iri=concept_iri,
                            label=primary_label,
                            labels=labels,
                            label_maps=label_maps,
                            comment=comment,
                            comments=comments,
                            concept_type=concept_type,
                            property_type=property_type_val,
                            source_context=source_context,
                            parent_concepts=parent_concepts,
                            domain=domain_val,
                            range=range_val,
                            related_concepts=related_concepts,
                            status=status_val,
                            source_file=self._get_literal(context, concept_uri, ONTOS.sourceFile),
                        ))
                    except Exception as concept_err:
                        logger.warning(
                            f"Skipping concept {concept_iri} in context {context_name}: {concept_err}"
                        )
                        continue
            except Exception as e:
                logger.warning(f"Failed to query concepts in context {context_name}: {e}")

        # Second pass: populate child_concepts using O(n) dictionary lookup
        concept_map = {concept.iri: concept for concept in concepts}
        for concept in concepts:
            # For each parent of this concept, add this concept as a child
            for parent_iri in concept.parent_concepts:
                if parent_iri in concept_map:
                    parent_concept = concept_map[parent_iri]
                    if concept.iri not in parent_concept.child_concepts:
                        parent_concept.child_concepts.append(concept.iri)

        return concepts

    def get_concepts_by_taxonomy(self, taxonomy_name: str = None) -> List[OntologyConcept]:
        """Get concepts, optionally filtered by taxonomy"""
        # Check cache first
        cache_key = f"concepts_by_taxonomy:{taxonomy_name or 'all'}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        # Compute concepts
        concepts = self._compute_all_concepts(taxonomy_name)

        # Cache for 5 minutes
        self._set_cached(cache_key, concepts, ttl_seconds=300)
        return concepts
    
    def get_concept_details(self, concept_iri: str) -> Optional[OntologyConcept]:
        """Get detailed information about a specific concept"""
        concept = None
        
        # Search all contexts for this concept
        for context in self._graph.contexts():
            if not hasattr(context, 'identifier'):
                continue
            context_id = context.identifier
            context_name = str(context_id)
            # Accepted alignments name concepts as subjects but define none of them.
            if context_name == "urn:concept-alignments":
                continue
            
            # Check if concept exists in this context
            concept_uri = URIRef(concept_iri)
            if (concept_uri, None, None) not in context:
                continue
            
            # Get basic info
            label_maps = collect_label_maps(context, concept_uri)
            merged_labels = merge_label_maps(label_maps)
            label = (
                (merged_labels.get('en') or merged_labels.get('') or min(merged_labels.values()))
                if merged_labels
                else None
            )
            
            comments = list(context.objects(concept_uri, RDFS.comment))  
            comments.extend(list(context.objects(concept_uri, SKOS.definition)))
            comment = str(comments[0]) if comments else None
            
            # Determine type from rdf:type triples — same logic as
            # ``get_concept`` so the two read paths agree. Without this,
            # owl:ObjectProperty / owl:DatatypeProperty concepts fell into the
            # "individual" default and the UI badge was wrong.
            concept_type, _ = self._detect_concept_type(context, concept_uri)

            # Get parent concepts. RDF/RDFS/OWL/SKOS vocabulary IRIs
            # (owl:Class, owl:Thing, ...) are never valid parents and are
            # filtered out of every source below.
            # Asserted parents via rdfs:subClassOf / rdfs:subPropertyOf /
            # skos:broader (legacy classes may still carry skos:broader).
            parent_concepts = self._direct_parent_iris(context, concept_uri)
            # Handle owl:equivalentClass + owl:intersectionOf (A ≡ B ∩ C implies A ⊑ B)
            for parent_iri in self._extract_parents_from_owl_equivalent_class(context, concept_uri):
                if not _is_vocab_iri(parent_iri) and parent_iri not in parent_concepts:
                    parent_concepts.append(parent_iri)
            # Handle rdf:type relationships (instance-to-class)
            for parent_type in context.objects(concept_uri, RDF.type):
                # Only include custom types, not basic RDF/RDFS/SKOS/OWL types
                parent_type_str = str(parent_type)
                if not _is_vocab_iri(parent_type_str) and parent_type_str not in parent_concepts:
                    parent_concepts.append(parent_type_str)
            
            # Get child concepts: inverse of every parent predicate
            # (subClassOf / subPropertyOf / skos:broader), de-duplicated.
            child_concepts = []
            for pred in _PARENT_PREDICATES:
                for child in context.subjects(pred, concept_uri):
                    child_str = str(child)
                    if (
                        not isinstance(child, BNode)
                        and not self._is_skolemized_bnode(child_str)
                        and child_str not in child_concepts
                    ):
                        child_concepts.append(child_str)
            # Handle owl:equivalentClass + owl:intersectionOf (if B ≡ A ∩ ..., B is a child of A)
            for child_iri in self._find_children_via_owl_equivalent_class(context, concept_uri):
                if child_iri not in child_concepts:
                    child_concepts.append(child_iri)
            # Handle rdf:type relationships (find instances of this class)
            for child in context.subjects(RDF.type, concept_uri):
                if str(child) not in child_concepts:
                    child_concepts.append(str(child))
            
            source_context = self._extract_source_context(context_name)

            # Synonyms, examples, related, domain/range, governance, provenance.
            # Shared with get_concept so the detail view (this path) and the
            # knowledge CRUD path return the same fields.
            meta = self._extract_concept_metadata(context, concept_uri)

            concept = OntologyConcept(
                iri=concept_iri,
                label=label,
                labels=merged_labels,
                label_maps=label_maps,
                linked_label_maps={
                    related: collect_label_maps(self._graph, URIRef(related))
                    for related in {*parent_concepts, *child_concepts}
                },
                comment=comment,
                concept_type=concept_type,
                property_type=meta["property_type"],
                source_context=source_context,
                parent_concepts=parent_concepts,
                child_concepts=child_concepts,
                related_concepts=meta["related_concepts"],
                synonyms=meta["synonyms"],
                examples=meta["examples"],
                domain=meta["domain"],
                range=meta["range"],
                status=meta["status"],
                version=meta["version"],
                created_at=meta["created_at"],
                created_by=meta["created_by"],
                updated_at=meta["updated_at"],
                updated_by=meta["updated_by"],
                published_at=meta["published_at"],
                published_by=meta["published_by"],
                certified_at=meta["certified_at"],
                certified_by=meta["certified_by"],
                certification_expires_at=meta["certification_expires_at"],
                source_concept_iri=meta["source_concept_iri"],
                source_collection_iri=meta["source_collection_iri"],
                promotion_type=meta["promotion_type"],
                review_request_id=meta["review_request_id"],
                review_comment=meta.get("review_comment"),
                review_decision=meta.get("review_decision"),
                source_file=meta.get("source_file"),
            )
            break  # Found in first matching context
        
        return concept
    
    def get_concept_hierarchy(self, concept_iri: str) -> Optional[ConceptHierarchy]:
        """Get hierarchical relationships for a concept"""
        concept = self.get_concept_details(concept_iri)
        if not concept:
            return None
        
        # Get ancestors (recursive parent lookup)
        ancestors = []
        visited = set()
        
        def get_ancestors_recursive(iri: str):
            if iri in visited:
                return
            visited.add(iri)
            
            parent_concept = self.get_concept_details(iri)
            if not parent_concept:
                return
                
            for parent_iri in parent_concept.parent_concepts:
                parent = self.get_concept_details(parent_iri)
                if parent and parent not in ancestors:
                    ancestors.append(parent)
                    get_ancestors_recursive(parent_iri)
        
        for parent_iri in concept.parent_concepts:
            get_ancestors_recursive(parent_iri)
        
        # Get descendants (recursive child lookup)
        descendants = []
        visited = set()
        
        def get_descendants_recursive(iri: str):
            if iri in visited:
                return
            visited.add(iri)
            
            child_concept = self.get_concept_details(iri)
            if not child_concept:
                return
                
            for child_iri in child_concept.child_concepts:
                child = self.get_concept_details(child_iri)
                if child and child not in descendants:
                    descendants.append(child)
                    get_descendants_recursive(child_iri)
        
        for child_iri in concept.child_concepts:
            get_descendants_recursive(child_iri)
        
        # Get siblings (concepts that share the same parents)
        siblings = []
        if concept.parent_concepts:
            for parent_iri in concept.parent_concepts:
                parent = self.get_concept_details(parent_iri)
                if parent:
                    for sibling_iri in parent.child_concepts:
                        if sibling_iri != concept_iri:
                            sibling = self.get_concept_details(sibling_iri)
                            if sibling and sibling not in siblings:
                                siblings.append(sibling)
        
        return ConceptHierarchy(
            concept=concept,
            ancestors=ancestors,
            descendants=descendants,
            siblings=siblings
        )
    
    def search_ontology_concepts(self, query: str, taxonomy_name: str = None, limit: int = 50) -> List[ConceptSearchResult]:
        """Search for concepts by text query"""
        results = []
        
        # Get concepts to search through
        concepts = self.get_concepts_by_taxonomy(taxonomy_name)
        
        query_lower = query.lower()
        
        for concept in concepts:
            score = 0.0
            match_type = None
            
            # Check label match
            if concept.label and query_lower in concept.label.lower():
                score += 10.0
                match_type = 'label'
                # Exact match gets higher score
                if concept.label.lower() == query_lower:
                    score += 20.0
            
            # Check comment/description match
            if concept.comment and query_lower in concept.comment.lower():
                score += 5.0
                if not match_type:
                    match_type = 'comment'
            
            # Check IRI match
            if query_lower in concept.iri.lower():
                score += 3.0
                if not match_type:
                    match_type = 'iri'
            
            if score > 0:
                results.append(ConceptSearchResult(
                    concept=concept,
                    relevance_score=score,
                    match_type=match_type or 'iri'
                ))
        
        # Sort by relevance score (descending)
        results.sort(key=lambda x: x.relevance_score, reverse=True)
        
        return results[:limit]
    
    def get_taxonomy_stats(self) -> TaxonomyStats:
        """Get statistics about loaded taxonomies"""
        # Prefer in-memory cache (always fresh after rebuild)
        if self._cached_stats is not None:
            return self._cached_stats

        # Cold start: fall back to persistent file cache
        cache_file = self._data_dir / "cache" / "stats.json"
        if cache_file.exists():
            try:
                with open(cache_file, "r") as f:
                    data = json.load(f)
                    stats = TaxonomyStats(**data)
                    self._cached_stats = stats
                    return stats
            except Exception as e:
                logger.warning(f"Failed to load stats from persistent cache: {e}")

        # Cold cache: warm both tiers once so subsequent reads hit the cache.
        if self._ensure_caches_warm() and self._cached_stats is not None:
            return self._cached_stats

        logger.warning("Persistent cache not found for stats, computing live")
        taxonomies = self.get_taxonomies()
        all_concepts = self.get_concepts_by_taxonomy()
        stats = self._compute_stats(all_concepts, taxonomies)
        return stats

    def get_system_source_names(self) -> set:
        """Source-context names (the ``concepts-grouped`` bucket keys) of the
        built-in sources the app ships with, as opposed to user-authored ones.

        A source is "system" when it is either:
        - a bundled taxonomy file in ``data/taxonomies/`` (synced at startup into
          ``urn:taxonomy:<file stem>`` with ``created_by='system@startup'``), or
        - a semantic model row created at startup (``created_by='system@startup'``).

        Matching on the shipped file stems (not on the ``urn:taxonomy:`` prefix)
        matters: user-created taxonomy collections share that prefix.
        """
        try:
            models = semantic_models_repo.get_multi(self._db, skip=0, limit=10_000)
        except Exception as e:
            logger.debug(f"Could not load semantic models for system-source detection: {e}")
            models = []
        return self._system_source_names_of(models)

    def _system_source_names_of(self, models: List[Any]) -> set:
        """``get_system_source_names`` over model rows the caller already read."""
        names: set = set(self.bundled_taxonomy_names())
        for m in models:
            if (m.created_by or "") == "system@startup":
                names.add(_sanitize_context_name(m.name))
        return names

    def get_grouped_concepts(self) -> Dict[str, List[OntologyConcept]]:
        """Return all concepts grouped by their source context name.

        Group key is derived from OntologyConcept.source_context, or 'Unassigned' when missing.
        Concepts in each group are sorted by label (fallback to IRI).
        """
        # Prefer in-memory cache (always fresh after rebuild)
        if self._cached_concepts is not None:
            concepts = self._cached_concepts
        else:
            # Cold start: fall back to persistent file cache
            cache_file = self._data_dir / "cache" / "concepts_all.json"
            if cache_file.exists():
                try:
                    with open(cache_file, "r") as f:
                        data = json.load(f)
                        concepts = [OntologyConcept(**item) for item in data]
                        self._cached_concepts = concepts
                except Exception as e:
                    logger.warning(f"Failed to load concepts from persistent cache: {e}")
                    concepts = self.get_concepts_by_taxonomy()
            elif self._ensure_caches_warm() and self._cached_concepts is not None:
                # Cold cache: warm both tiers once so subsequent reads hit it.
                concepts = self._cached_concepts
            else:
                logger.warning("Persistent cache not found for concepts, computing live")
                concepts = self.get_concepts_by_taxonomy()

        # Group concepts by source_context
        grouped: Dict[str, List[OntologyConcept]] = {}
        for concept in concepts:
            source = concept.source_context or "Unassigned"
            if source not in grouped:
                grouped[source] = []
            grouped[source].append(concept)

        # Sort concepts within each group
        for source in grouped:
            grouped[source].sort(key=lambda c: (c.label or c.iri))

        return grouped

    def get_search_index_items(self) -> List[SearchIndexItem]:
        """Build SearchIndexItem entries for every indexed ontology concept.

        Backed by ``get_grouped_concepts()`` so it transparently uses the
        in-memory cache (post-rebuild), the persistent JSON cache (cold start),
        or a live computation if both are missing. Items emit ``type=glossary-term``
        which matches the existing search config in ``search_config.yaml``.
        """
        items: List[SearchIndexItem] = []
        try:
            grouped = self.get_grouped_concepts()
            for source_context, concepts in grouped.items():
                for c in concepts:
                    if not c.iri:
                        continue
                    title = c.label or c.iri.rsplit('#', 1)[-1].rsplit('/', 1)[-1]
                    tags: List[str] = []
                    if source_context and source_context != "Unassigned":
                        tags.append(source_context)
                    if c.concept_type:
                        tags.append(c.concept_type)
                    items.append(SearchIndexItem(
                        id=f"glossary-term::{c.iri}",
                        type="glossary-term",
                        title=title,
                        description=c.comment,
                        link=f"/concepts/browser?concept={urllib.parse.quote(c.iri, safe='')}",
                        tags=tags,
                        feature_id="semantic-models",
                        extra_data={"synonyms": " ".join(c.synonyms or [])},
                    ))
            logger.info(f"Prepared {len(items)} glossary terms for search index.")
        except Exception as e:
            logger.error(f"Failed to build glossary-term search index: {e}", exc_info=True)
        return items

    def get_properties_grouped(self) -> Dict[str, List[Dict[str, Any]]]:
        """Return all RDF/OWL properties grouped by their source context name.

        Queries owl:ObjectProperty, owl:DatatypeProperty, rdfs:Property from each
        context in the graph and returns them with source_context for grouping.

        Each property is returned as a dict with:
        - iri: The property IRI
        - label: Human-readable label
        - concept_type: Always "property" for tree compatibility
        - property_type: "object", "datatype", or "annotation"
        - domain: Domain class IRI (optional)
        - range: Range class/datatype IRI (optional)
        - comment: Description (optional)
        - source_context: The source taxonomy name
        - parent_concepts: Empty list for tree compatibility
        - child_concepts: Empty list for tree compatibility
        """
        grouped: Dict[str, List[Dict[str, Any]]] = {}

        for context in self._graph.contexts():
            if not hasattr(context, 'identifier'):
                continue
            context_id = context.identifier
            if not isinstance(context_id, URIRef):
                continue
            context_name = str(context_id)

            source_context = self._extract_source_context(context_name) or "Unassigned"

            # Query properties in this context
            try:
                # Find all property types
                properties_found = set()

                # owl:ObjectProperty
                for prop_uri in context.subjects(RDF.type, OWL.ObjectProperty):
                    properties_found.add((str(prop_uri), "object"))

                # owl:DatatypeProperty
                for prop_uri in context.subjects(RDF.type, OWL.DatatypeProperty):
                    properties_found.add((str(prop_uri), "datatype"))

                # owl:AnnotationProperty
                for prop_uri in context.subjects(RDF.type, OWL.AnnotationProperty):
                    properties_found.add((str(prop_uri), "annotation"))

                # rdfs:Property (generic)
                for prop_uri in context.subjects(RDF.type, RDF.Property):
                    # Only add if not already typed more specifically
                    prop_str = str(prop_uri)
                    if not any(prop_str == p[0] for p in properties_found):
                        properties_found.add((prop_str, "datatype"))  # Default to datatype

                for prop_iri, property_type in properties_found:
                    # Skip standard vocabulary properties
                    if any(prop_iri.startswith(prefix) for prefix in [
                        "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
                        "http://www.w3.org/2000/01/rdf-schema#",
                        "http://www.w3.org/2004/02/skos/core#",
                        "http://www.w3.org/2002/07/owl#"
                    ]):
                        continue

                    prop_uri = URIRef(prop_iri)

                    prop_label_maps = collect_label_maps(context, prop_uri)
                    labels_dict = merge_label_maps(prop_label_maps)

                    # Helper to find label by language with regional variant support
                    def find_by_lang(d: dict, lang: str) -> str | None:
                        if lang in d:
                            return d[lang]
                        prefix = lang + '-'
                        for k, v in d.items():
                            if k.startswith(prefix):
                                return v
                        return None
                    
                    # Compute primary label with fallback chain: en > "" (no lang) > any > IRI local name
                    primary_label = (
                        find_by_lang(labels_dict, 'en') or
                        labels_dict.get('') or
                        (next(iter(labels_dict.values()), None) if labels_dict else None) or
                        prop_iri.split('#')[-1].split('/')[-1]
                    )

                    # Build comments dictionary with all language variants
                    comments_dict = {}
                    # Get skos:definition values (preferred)
                    for def_literal in context.objects(prop_uri, SKOS.definition):
                        lang = getattr(def_literal, 'language', None) or ""
                        comments_dict[lang] = str(def_literal)
                    # Get rdfs:comment values (fallback, don't overwrite definition)
                    for comment_literal in context.objects(prop_uri, RDFS.comment):
                        lang = getattr(comment_literal, 'language', None) or ""
                        if lang not in comments_dict:
                            comments_dict[lang] = str(comment_literal)
                    
                    # Compute primary comment with fallback chain
                    primary_comment = (
                        find_by_lang(comments_dict, 'en') or
                        comments_dict.get('') or
                        (next(iter(comments_dict.values()), None) if comments_dict else None)
                    )

                    # Get domain
                    domains = list(context.objects(prop_uri, RDFS.domain))
                    domain = str(domains[0]) if domains else None

                    # Get range
                    ranges = list(context.objects(prop_uri, RDFS.range))
                    range_val = str(ranges[0]) if ranges else None

                    # Get parent properties via rdfs:subPropertyOf
                    parent_properties = []
                    for parent in context.objects(prop_uri, RDFS.subPropertyOf):
                        parent_str = str(parent)
                        # Skip OWL top properties and standard vocabulary
                        if not any(parent_str.startswith(prefix) for prefix in [
                            "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
                            "http://www.w3.org/2000/01/rdf-schema#",
                            "http://www.w3.org/2004/02/skos/core#",
                            "http://www.w3.org/2002/07/owl#"
                        ]):
                            parent_properties.append(parent_str)

                    # Build property dict compatible with concept structure
                    prop_dict = {
                        "iri": prop_iri,
                        "label": primary_label,
                        "labels": labels_dict,  # All labels with language tags
                        "label_maps": prop_label_maps,
                        "comment": primary_comment,
                        "comments": comments_dict,  # All comments with language tags
                        "concept_type": "property",  # For tree compatibility
                        "property_type": property_type,
                        "domain": domain,
                        "range": range_val,
                        "source_context": source_context,
                        "parent_concepts": parent_properties,
                        "child_concepts": [],  # Populated in second pass below
                        "tagged_assets": [],
                    }

                    if source_context not in grouped:
                        grouped[source_context] = []
                    grouped[source_context].append(prop_dict)

            except Exception as e:
                logger.warning(f"Failed to query properties in context {context_name}: {e}")

        # Second pass: populate child_concepts based on parent relationships
        # Build a flat map of all properties by IRI for O(n) lookup
        all_properties: Dict[str, Dict[str, Any]] = {}
        for source_props in grouped.values():
            for prop in source_props:
                all_properties[prop["iri"]] = prop

        # For each property, add it as a child to its parents
        for prop in all_properties.values():
            for parent_iri in prop["parent_concepts"]:
                if parent_iri in all_properties:
                    parent_prop = all_properties[parent_iri]
                    if prop["iri"] not in parent_prop["child_concepts"]:
                        parent_prop["child_concepts"].append(prop["iri"])

        # Sort properties within each group
        for source in grouped:
            grouped[source].sort(key=lambda p: (p.get("label") or p.get("iri")))

        return grouped

    # ========================================================================
    # KNOWLEDGE COLLECTION CRUD
    # ========================================================================

    def get_collections(self, include_switched_off: bool = True) -> List[Dict[str, Any]]:
        """Get all knowledge collections with hierarchy information.
        
        Collections are stored as triples in the urn:meta:sources context.
        Returns a flat list; use parent_collection_iri to build hierarchy.
        ``include_switched_off=False`` leaves out the collections of sources
        that are switched off (disabled models, bundled ontologies switched off);
        the listing uses it, lookups by IRI keep the default.
        """
        from src.models.ontology import KnowledgeCollection, CollectionType, ScopeLevel, SourceType
        
        META_CONTEXT = "urn:meta:sources"
        collections = []
        
        # Get all concepts grouped by source_context for efficient counting
        # This uses the comprehensive SPARQL query that properly unions all concept types
        grouped_concepts = self.get_grouped_concepts()
        
        # Query all Collection instances from the meta context
        try:
            context = self._graph.get_context(URIRef(META_CONTEXT))
            
            # Find all subjects that are ontos:KnowledgeCollection
            collection_iris = set()
            for subj in context.subjects(RDF.type, ONTOS.KnowledgeCollection):
                collection_iris.add(str(subj))
            # A switched-off source keeps its collection record.
            if not include_switched_off:
                collection_iris -= self._get_disabled_context_names()

            for coll_iri in collection_iris:
                coll_uri = URIRef(coll_iri)
                
                # Extract properties
                label = self._get_literal(context, coll_uri, RDFS.label)
                description = self._get_literal(context, coll_uri, RDFS.comment)
                coll_type = self._get_literal(context, coll_uri, ONTOS.collectionType) or "glossary"
                scope = self._get_literal(context, coll_uri, ONTOS.scopeLevel) or "enterprise"
                source_type = self._get_literal(context, coll_uri, ONTOS.sourceType) or "custom"
                source_url = self._get_literal(context, coll_uri, ONTOS.sourceUrl)
                parent_iri = self._get_uri(context, coll_uri, ONTOS.parentCollection)
                is_editable = self._get_literal(context, coll_uri, ONTOS.isEditable)
                status = self._get_literal(context, coll_uri, ONTOS.status) or "active"
                created_at = self._get_literal(context, coll_uri, ONTOS.createdAt)
                created_by = self._get_uri(context, coll_uri, ONTOS.createdBy)
                
                # Count concepts using the grouped concepts data. Concepts are
                # bucketed by _extract_source_context, so derive the key with
                # the SAME mapper ("urn:glossary:finance" -> "finance", but
                # "urn:demo" -> "Demo Data"); a bare IRI split would miss the
                # fixed-name buckets and report 0.
                source_key = self._extract_source_context(coll_iri) or coll_iri.split(":")[-1]
                concept_count = len(grouped_concepts.get(source_key, []))
                
                collections.append({
                    "iri": coll_iri,
                    "label": label or coll_iri.split(":")[-1],
                    "description": description,
                    "collection_type": coll_type,
                    "scope_level": scope,
                    "source_type": source_type,
                    "source_url": source_url,
                    "parent_collection_iri": parent_iri,
                    "is_editable": is_editable in ("true", "True", True, "1"),
                    "status": status,
                    "created_at": created_at,
                    "created_by": created_by,
                    "concept_count": concept_count,
                    "source_key": source_key,
                })
        except Exception as e:
            logger.warning(f"Failed to query collections: {e}")
        
        # Sort by scope level and label
        scope_order = {"enterprise": 0, "domain": 1, "department": 2, "team": 3, "project": 4, "external": 5}
        collections.sort(key=lambda c: (scope_order.get(c.get("scope_level", ""), 99), c.get("label", "")))
        
        return collections

    def _scheme_labels_by_source_key(self) -> Dict[str, str]:
        """Map each scheme's source key to its collection record label.

        Reads the collection records in the meta context directly (no concept
        grouping, unlike get_collections) and keys them with the same
        _extract_source_context mapper, so callers holding a concept's
        source_context can show the scheme's current (possibly renamed) name.
        First record wins on a duplicate key; empty labels are skipped.
        """
        labels: Dict[str, str] = {}
        context = self._graph.get_context(URIRef("urn:meta:sources"))
        for subj in context.subjects(RDF.type, ONTOS.KnowledgeCollection):
            coll_iri = str(subj)
            label = self._get_literal(context, subj, RDFS.label)
            if not label:
                continue
            source_key = self._extract_source_context(coll_iri) or coll_iri.split(":")[-1]
            labels.setdefault(source_key, label)
        return labels

    def get_collection(self, collection_iri: str) -> Optional[Dict[str, Any]]:
        """Get a single collection by IRI."""
        collections = self.get_collections()
        for coll in collections:
            if coll["iri"] == collection_iri:
                return coll
        return None

    # ========================================================================
    # ONTOLOGY LINT (structural quality checks, see ontology_lint.py)
    # ========================================================================

    def _lint_origins(self) -> Dict[str, Any]:
        """What tells an imported vocabulary from an authored model, read once
        for a whole lint run: the system source names, and for each uploaded
        model's context whether it came from the industry library."""
        rows = semantic_models_repo.get_multi(self._db, skip=0, limit=10_000)
        models: Dict[str, bool] = {}
        for model in rows:
            iri = f"urn:semantic-model:{_sanitize_context_name(model.name)}"
            models.setdefault(iri, (model.created_by or "").startswith("system@") or (
                (model.original_filename or "").endswith("_import.ttl")
            ))
        return {"system": self._system_source_names_of(rows), "models": models}

    def _is_third_party_collection(
        self, collection: Dict[str, Any], origins: Optional[Dict[str, Any]] = None
    ) -> bool:
        """An imported industry or standard vocabulary, as opposed to a model a
        person authored, uploaded or generated.

        Third party: the bundled taxonomies, models of the industry library
        (``<id>_import.ttl`` or created by a ``system@`` user) and any other
        source registered as imported (a graph context with no custom
        collection and no uploaded model behind it). A custom
        collection (the ontology generator saves into one), and a model a user
        uploaded, are not. ``origins``: the result of ``_lint_origins`` when the
        caller checks several collections.
        """
        # A custom collection is the user's, whatever its label or key says.
        if collection.get("source_type") == "custom":
            return False
        if origins is None:
            origins = self._lint_origins()
        if collection.get("source_key") in origins["system"]:
            return True
        return origins["models"].get(collection["iri"], True)

    def _lint_names(self, graph: Graph, iris: List[str]) -> Dict[str, str]:
        names: Dict[str, str] = {}
        for iri in iris:
            label = next(
                (str(o) for o in graph.objects(URIRef(iri), RDFS.label) if str(o).strip()), None
            ) or next(
                (str(o) for o in graph.objects(URIRef(iri), SKOS.prefLabel) if str(o).strip()),
                None,
            )
            names[iri] = label or re.split(r"[#/:]", iri.rstrip("/#"))[-1] or iri
        return names

    @staticmethod
    def _read_stable(read, attempts: int = 5):
        """Run a read of the shared graph; try again when another thread edited
        it while this one iterated (rdflib raises RuntimeError then)."""
        for attempt in range(attempts):
            try:
                return read()
            except RuntimeError:
                if attempt == attempts - 1:
                    raise

    def lint_known_iris(self) -> Set[str]:
        """The IRIs every loaded model declares (a domain or range may point to
        them). One scan of the store: compute it once per run, not per collection."""
        from src.controller import ontology_lint

        return self._read_stable(lambda: ontology_lint.declared_iris(self._graph))

    def _lint_snapshot(self, collection_iri: str) -> Graph:
        """A private copy of one collection's triples. The lint runs in a worker
        thread while requests may edit the shared graph."""
        context = self._graph.get_context(URIRef(collection_iri))

        def copy() -> Graph:
            snapshot = Graph()
            for triple in list(context):
                snapshot.add(triple)
            return snapshot

        return self._read_stable(copy)

    def lint_prepare(
        self,
        collection_iri: str,
        include_third_party: bool = False,
        include_dismissed: bool = False,
        rules: Optional[List[str]] = None,
        collection: Optional[Dict[str, Any]] = None,
        origins: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Every database read of a lint run, as plain data; None when the
        collection does not exist.

        ``collection`` and ``origins``: the collection's entry of
        ``get_collections`` and ``_lint_origins``, when the caller
        lints several collections (each is one read of everything).
        """
        from src.models.ontology_lint import LintResult
        from src.repositories.ontology_lint_repository import ontology_lint_repo

        if collection is None:
            collection = self.get_collection(collection_iri)
        if not collection:
            return None
        third_party = self._is_third_party_collection(collection, origins)
        result = LintResult(
            collection_iri=collection_iri,
            collection_label=collection.get("label"),
            third_party=third_party,
            excluded=third_party and not include_third_party,
        )
        decisions: Dict[Any, Any] = {}
        if not result.excluded:
            # Plain tuples: an ORM row must not be read from another thread.
            decisions = {
                key: (row.status, row.note, row.decided_by, row.decided_at)
                for key, row in ontology_lint_repo.decisions_for_model(
                    self._db, collection_iri
                ).items()
            }
        return {
            "result": result,
            "decisions": decisions,
            "include_dismissed": include_dismissed,
            "rules": rules,
        }

    def lint_run(
        self, plan: Dict[str, Any], known_iris: Optional[Set[str]] = None
    ) -> Dict[str, Any]:
        """The CPU-bound part of a lint run, on the in-memory graph only.

        Touches no database session, so it can run in a worker thread
        (``run_in_threadpool``), where it must run: a big model takes seconds.
        ``known_iris``: the result of ``lint_known_iris`` when the caller lints
        several collections.
        """
        from src.controller import ontology_lint
        from src.models.ontology_lint import LintFindingApi, LintSummary

        result = plan["result"].model_copy(deep=True)
        if result.excluded:
            return result.model_dump(mode="json")
        decisions, include_dismissed = plan["decisions"], plan["include_dismissed"]

        if result.third_party:
            size = len(self._graph.get_context(URIRef(result.collection_iri)))
            if size > ontology_lint.THIRD_PARTY_MAX_TRIPLES:
                result.excluded = result.too_large = True
                result.triples = size
                result.max_triples = ontology_lint.THIRD_PARTY_MAX_TRIPLES
                return result.model_dump(mode="json")

        graph = self._lint_snapshot(result.collection_iri)
        known = known_iris if known_iris is not None else self.lint_known_iris()
        findings = ontology_lint.run_lint(graph, known_iris=known, rules=plan["rules"])
        names = self._lint_names(graph, sorted({f.iri for f in findings}))

        summary = LintSummary()
        for finding in findings:
            status, note, decided_by, decided_at = decisions.get(
                (finding.rule_id, finding.iri), ("open", None, None, None)
            )
            if status == "dismissed":
                summary.dismissed += 1
                if not include_dismissed:
                    continue
            elif status == "accepted":
                summary.accepted += 1
            else:
                summary.open += 1
                by_sev, by_rule = summary.by_severity, summary.by_rule
                by_sev[finding.severity] = by_sev.get(finding.severity, 0) + 1
                by_rule[finding.rule_id] = by_rule.get(finding.rule_id, 0) + 1
            result.findings.append(LintFindingApi(
                rule_id=finding.rule_id,
                severity=finding.severity,
                iri=finding.iri,
                name=names.get(finding.iri, finding.iri),
                message_code=finding.message_code,
                message=finding.message,
                params=finding.params,
                fix_code=finding.fix_code,
                state=status,
                note=note,
                decided_by=decided_by,
                decided_at=decided_at,
            ))
        result.summary = summary
        return result.model_dump(mode="json")

    def lint_collection(
        self,
        collection_iri: str,
        include_third_party: bool = False,
        include_dismissed: bool = False,
        rules: Optional[List[str]] = None,
        known_iris: Optional[Set[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Lint one collection / semantic model; None when it does not exist.

        An imported industry or standard vocabulary is skipped (``excluded``)
        unless ``include_third_party``. Dismissed findings are left out unless
        ``include_dismissed``; accepted ones stay listed with their state.
        Blocking (database reads, then seconds of CPU on a big model): a request
        handler runs it with ``run_in_threadpool``.
        """
        plan = self.lint_prepare(collection_iri, include_third_party, include_dismissed, rules)
        return None if plan is None else self.lint_run(plan, known_iris)

    def lint_collections(
        self,
        include_third_party: bool = False,
        include_dismissed: bool = False,
        rules: Optional[List[str]] = None,
    ) -> List[tuple]:
        """Lint every switched-on collection: ``[(iri, result), ...]``.

        The collections, the uploaded models and the IRIs every model declares
        are each read once for the whole run, not once per collection.
        Blocking, like ``lint_collection``.
        """
        collections = self.get_collections(include_switched_off=False)
        origins = self._lint_origins()
        known = self.lint_known_iris()
        results = []
        for collection in collections:
            plan = self.lint_prepare(
                collection["iri"], include_third_party, include_dismissed, rules,
                collection=collection, origins=origins,
            )
            result = None if plan is None else self.lint_run(plan, known)
            results.append((collection["iri"], result))
        return results

    def collection_iri_of_model(self, model_id: str) -> Optional[str]:
        """The collection (context) IRI of an uploaded semantic model, None if unknown."""
        model = semantic_models_repo.get(self._db, id=model_id)
        if not model:
            return None
        return f"urn:semantic-model:{_sanitize_context_name(model.name)}"

    def _is_lint_finding(self, collection_iri: str, rule_id: str, iri: str) -> bool:
        """Whether ``rule_id`` reports ``iri`` in the collection right now."""
        from src.controller import ontology_lint

        if rule_id in ontology_lint.TERM_LOCAL_RULES:
            # One term's own triples: no copy of the collection, no run of the rule
            # over all of it (a click on a model of thousands of classes stays cheap).
            context = self._graph.get_context(URIRef(collection_iri))
            known = (
                self.lint_known_iris()
                if rule_id in ("property_unknown_domain", "property_unknown_range")
                else None
            )
            return self._read_stable(
                lambda: ontology_lint.finding_exists(context, rule_id, iri, known)
            )
        graph = self._lint_snapshot(collection_iri)
        return ontology_lint.finding_exists(
            graph, rule_id, iri, known_iris=self.lint_known_iris()
        )

    def set_lint_decision(
        self,
        collection_iri: str,
        rule_id: str,
        iri: str,
        action: str,
        note: Optional[str],
        decided_by: Optional[str],
    ) -> Dict[str, Any]:
        """Accept, dismiss or reopen a finding; the decision survives re-runs and restarts.

        Accept and dismiss need the finding to exist: ``iri`` must be a current
        finding of ``rule_id`` in the collection (checked on that term for a rule that
        reads only one term, else by running the rule over the collection).
        Reopen only removes a decision, so it takes any IRI.

        Raises ValueError("unknown_collection" | "unknown_rule" | "unknown_action"
        | "unknown_finding"). Blocking: a request handler runs it with
        ``run_in_threadpool``.
        """
        from src.controller.ontology_lint import RULES
        from src.repositories.ontology_lint_repository import (
            DECISION_ACCEPTED, DECISION_DISMISSED, ontology_lint_repo,
        )

        if not self.get_collection(collection_iri):
            raise ValueError("unknown_collection")
        if rule_id not in RULES:
            raise ValueError("unknown_rule")
        if action not in ("accept", "dismiss", "reopen"):
            raise ValueError("unknown_action")
        if action != "reopen" and not self._is_lint_finding(collection_iri, rule_id, iri):
            raise ValueError("unknown_finding")
        try:
            if action == "reopen":
                ontology_lint_repo.reopen(
                    self._db, model_iri=collection_iri, rule_id=rule_id, iri=iri
                )
                row = None
            else:
                row = ontology_lint_repo.set_decision(
                    self._db, model_iri=collection_iri, rule_id=rule_id, iri=iri,
                    status=DECISION_ACCEPTED if action == "accept" else DECISION_DISMISSED,
                    note=(note or "").strip() or None, decided_by=decided_by,
                )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        return {
            "collection_iri": collection_iri,
            "rule_id": rule_id,
            "iri": iri,
            "state": row.status if row else "open",
            "note": row.note if row else None,
            "decided_by": row.decided_by if row else None,
            "decided_at": row.decided_at if row else None,
        }

    def create_collection(
        self,
        label: str,
        collection_type: str = "glossary",
        scope_level: str = "enterprise",
        description: Optional[str] = None,
        parent_collection_iri: Optional[str] = None,
        is_editable: bool = True,
        created_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new knowledge collection.
        
        Creates triples in the urn:meta:sources context and an empty context
        for the collection's concepts.
        """
        from datetime import datetime
        
        META_CONTEXT = "urn:meta:sources"
        
        # Generate IRI from label
        sanitized = _sanitize_context_name(label.lower().replace(" ", "-"))
        prefix = "urn:glossary:" if collection_type == "glossary" else \
                 "urn:taxonomy:" if collection_type == "taxonomy" else "urn:ontology:"
        collection_iri = f"{prefix}{sanitized}"
        
        # Check if already exists
        existing = self.get_collection(collection_iri)
        if existing:
            raise ValueError(f"Collection already exists: {collection_iri}")
        
        # Create triples for the collection metadata
        now = datetime.utcnow().isoformat() + "Z"
        # A scheme is typed BOTH ontos:KnowledgeCollection (Ontos' registry
        # type, used by get_collections) and skos:ConceptScheme (the standard
        # SKOS type, for interoperability). The extra type lives only in the
        # urn:meta:sources context, which concept enumeration never scans.
        triples = [
            (collection_iri, str(RDF.type), str(ONTOS.KnowledgeCollection), True),
            (collection_iri, str(RDF.type), str(SKOS.ConceptScheme), True),
            (collection_iri, str(RDFS.label), label, False),
            (collection_iri, str(ONTOS.collectionType), collection_type, False),
            (collection_iri, str(ONTOS.scopeLevel), scope_level, False),
            (collection_iri, str(ONTOS.sourceType), "custom", False),
            (collection_iri, str(ONTOS.isEditable), str(is_editable).lower(), False),
            (collection_iri, str(ONTOS.status), "active", False),
            (collection_iri, str(ONTOS.createdAt), now, False),
        ]
        
        if description:
            triples.append((collection_iri, str(RDFS.comment), description, False))
        if parent_collection_iri:
            triples.append((collection_iri, str(ONTOS.parentCollection), parent_collection_iri, True))
        if created_by:
            user_uri = f"urn:user:{created_by}" if not created_by.startswith("urn:") else created_by
            triples.append((collection_iri, str(ONTOS.createdBy), user_uri, True))
        
        # Add to database
        for subj, pred, obj, is_uri in triples:
            rdf_triples_repo.add_triple(
                self._db,
                subject_uri=subj,
                predicate_uri=pred,
                object_value=obj,
                object_is_uri=is_uri,
                context_name=META_CONTEXT,
                source_type="collection",
                source_identifier=collection_iri,
                created_by=created_by,
            )
        
        # Also add to in-memory graph
        meta_context = self._graph.get_context(URIRef(META_CONTEXT))
        coll_uri = URIRef(collection_iri)
        meta_context.add((coll_uri, RDF.type, ONTOS.KnowledgeCollection))
        meta_context.add((coll_uri, RDF.type, SKOS.ConceptScheme))
        meta_context.add((coll_uri, RDFS.label, Literal(label)))
        meta_context.add((coll_uri, ONTOS.collectionType, Literal(collection_type)))
        meta_context.add((coll_uri, ONTOS.scopeLevel, Literal(scope_level)))
        meta_context.add((coll_uri, ONTOS.sourceType, Literal("custom")))
        meta_context.add((coll_uri, ONTOS.isEditable, Literal(str(is_editable).lower())))
        meta_context.add((coll_uri, ONTOS.status, Literal("active")))
        meta_context.add((coll_uri, ONTOS.createdAt, Literal(now, datatype=XSD.dateTime)))
        if description:
            meta_context.add((coll_uri, RDFS.comment, Literal(description)))
        if parent_collection_iri:
            meta_context.add((coll_uri, ONTOS.parentCollection, URIRef(parent_collection_iri)))
        if created_by:
            user_uri = f"urn:user:{created_by}" if not created_by.startswith("urn:") else created_by
            meta_context.add((coll_uri, ONTOS.createdBy, URIRef(user_uri)))
        
        self._db.commit()
        self._invalidate_cache()
        
        return self.get_collection(collection_iri)

    def update_collection(
        self,
        collection_iri: str,
        label: Optional[str] = None,
        description: Optional[str] = None,
        scope_level: Optional[str] = None,
        parent_collection_iri: Optional[str] = None,
        is_editable: Optional[bool] = None,
        updated_by: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update a knowledge collection's metadata."""
        from datetime import datetime
        
        META_CONTEXT = "urn:meta:sources"
        
        existing = self.get_collection(collection_iri)
        if not existing:
            return None
        
        coll_uri = URIRef(collection_iri)
        meta_context = self._graph.get_context(URIRef(META_CONTEXT))
        now = datetime.utcnow().isoformat() + "Z"
        
        updates = []
        if label is not None:
            # Remove old, add new
            rdf_triples_repo.remove_by_subject_predicate(self._db, collection_iri, str(RDFS.label), META_CONTEXT)
            updates.append((collection_iri, str(RDFS.label), label, False))
            meta_context.remove((coll_uri, RDFS.label, None))
            meta_context.add((coll_uri, RDFS.label, Literal(label)))
        
        if description is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, collection_iri, str(RDFS.comment), META_CONTEXT)
            updates.append((collection_iri, str(RDFS.comment), description, False))
            meta_context.remove((coll_uri, RDFS.comment, None))
            meta_context.add((coll_uri, RDFS.comment, Literal(description)))
        
        if scope_level is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, collection_iri, str(ONTOS.scopeLevel), META_CONTEXT)
            updates.append((collection_iri, str(ONTOS.scopeLevel), scope_level, False))
            meta_context.remove((coll_uri, ONTOS.scopeLevel, None))
            meta_context.add((coll_uri, ONTOS.scopeLevel, Literal(scope_level)))
        
        if parent_collection_iri is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, collection_iri, str(ONTOS.parentCollection), META_CONTEXT)
            if parent_collection_iri:  # Empty string means remove parent
                updates.append((collection_iri, str(ONTOS.parentCollection), parent_collection_iri, True))
                meta_context.add((coll_uri, ONTOS.parentCollection, URIRef(parent_collection_iri)))
            meta_context.remove((coll_uri, ONTOS.parentCollection, None))
        
        if is_editable is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, collection_iri, str(ONTOS.isEditable), META_CONTEXT)
            updates.append((collection_iri, str(ONTOS.isEditable), str(is_editable).lower(), False))
            meta_context.remove((coll_uri, ONTOS.isEditable, None))
            meta_context.add((coll_uri, ONTOS.isEditable, Literal(str(is_editable).lower())))
        
        # Update timestamp
        rdf_triples_repo.remove_by_subject_predicate(self._db, collection_iri, str(ONTOS.updatedAt), META_CONTEXT)
        updates.append((collection_iri, str(ONTOS.updatedAt), now, False))
        meta_context.remove((coll_uri, ONTOS.updatedAt, None))
        meta_context.add((coll_uri, ONTOS.updatedAt, Literal(now, datatype=XSD.dateTime)))
        
        if updated_by:
            user_uri = f"urn:user:{updated_by}" if not updated_by.startswith("urn:") else updated_by
            rdf_triples_repo.remove_by_subject_predicate(self._db, collection_iri, str(ONTOS.updatedBy), META_CONTEXT)
            updates.append((collection_iri, str(ONTOS.updatedBy), user_uri, True))
            meta_context.remove((coll_uri, ONTOS.updatedBy, None))
            meta_context.add((coll_uri, ONTOS.updatedBy, URIRef(user_uri)))
        
        # Add new triples to database
        for subj, pred, obj, is_uri in updates:
            rdf_triples_repo.add_triple(
                self._db,
                subject_uri=subj,
                predicate_uri=pred,
                object_value=obj,
                object_is_uri=is_uri,
                context_name=META_CONTEXT,
                source_type="collection",
                source_identifier=collection_iri,
                created_by=updated_by,
            )
        
        self._db.commit()
        self._invalidate_cache()
        
        return self.get_collection(collection_iri)

    def delete_collection(self, collection_iri: str, deleted_by: Optional[str] = None) -> bool:
        """Delete a knowledge collection and all its concepts.
        
        Only custom collections can be deleted. Imported collections should be
        disabled instead.
        """
        META_CONTEXT = "urn:meta:sources"
        
        existing = self.get_collection(collection_iri)
        if not existing:
            return False
        
        if existing.get("source_type") == "imported":
            raise ValueError("Cannot delete imported collections. Disable editing instead.")
        
        # Remove collection metadata from meta context
        rdf_triples_repo.remove_by_subject(self._db, collection_iri, META_CONTEXT)

        # Collect the DISTINCT subject IRIs actually present in this context
        # BEFORE removing the triples — this is the reliable set of concept IRIs
        # in the scheme regardless of namespace. IMPORTED concepts keep their
        # FILE's own namespace (e.g. https://ontos.example.org/sales#placesOrder),
        # which is NOT under the scheme's <collection_iri>/... prefix, so the
        # prefix match below misses them and their concept_version rows leak
        # (version history survived across repeated deletes -> "v6").
        from src.repositories.concept_versions_repository import concept_versions_repo
        context_rows = rdf_triples_repo.list_by_context(self._db, collection_iri)
        subject_iris = list({row.subject_uri for row in context_rows})

        # Remove all concepts in the collection's context
        rdf_triples_repo.remove_by_context(self._db, collection_iri)

        # Delete the concept_version rows for every concept in this collection,
        # in the SAME transaction as the rdf_triples deletion above. Leaving
        # these rows behind orphaned them: recreating a same-named scheme +
        # same-named concept then collided with the unique constraints on
        # (iri, version) / (iri WHERE is_current) -> IntegrityError
        # ("Failed to create concept") and the concept never appeared.
        #   1. Prefix match catches urn-prefixed <collection_iri>/<slug> concepts
        #      (cheap safety net).
        #   2. Explicit IRI match catches file-native IRIs (any namespace) that
        #      actually lived in this context but sit outside the prefix.
        concept_versions_repo.delete_for_collection(self._db, collection_iri)
        concept_versions_repo.delete_by_iris(self._db, subject_iris)

        # Notes, links, documents, cost items and tags of the collection and of
        # the concepts that lived only in it go with them, in the same
        # transaction (#1431). A subject that still has triples in another
        # collection (the same IRI loaded twice, or annotated elsewhere) keeps its.
        from src.controller.entity_data_cleanup import remove_entities_data, remove_entity_data
        remove_entity_data(self._db, entity_type="collection", entity_id=collection_iri, user=deleted_by)
        remove_entities_data(
            self._db, entity_type="concept",
            entity_ids=rdf_triples_repo.subjects_without_triples(self._db, subject_iris), user=deleted_by,
        )

        # Remove from in-memory graph
        meta_context = self._graph.get_context(URIRef(META_CONTEXT))
        coll_uri = URIRef(collection_iri)
        for triple in list(meta_context.triples((coll_uri, None, None))):
            meta_context.remove(triple)
        
        # Remove the collection's context from in-memory graph
        try:
            coll_context = self._graph.get_context(URIRef(collection_iri))
            self._graph.remove_context(coll_context)
        except Exception:
            pass
        
        from src.repositories.ontology_lint_repository import ontology_lint_repo
        ontology_lint_repo.delete_for_model(self._db, collection_iri)

        self._db.commit()
        self._invalidate_cache()
        
        return True

    # ========================================================================
    # CONCEPT CRUD
    # ========================================================================

    def _clear_named_parent_links(
        self,
        concept_iri: str,
        collection_iri: str,
        coll_context=None,
        **version_scope,
    ) -> None:
        """Remove every NAMED parent link (skos:broader / rdfs:subClassOf /
        rdfs:subPropertyOf) of ``concept_iri`` in ``collection_iri``.

        Blank-node objects (owl:Restriction etc. under rdfs:subClassOf) and
        RDF/RDFS/OWL/SKOS vocabulary objects (e.g. ``owl:Thing``) are not
        user-editable parents and are kept. ``version_scope`` is forwarded to
        ``remove_by_subject_predicate`` (e.g. ``concept_version_id=...``) so a
        publish only touches the new version's copied set. When
        ``coll_context`` is given the in-memory graph is cleared too.
        """
        concept_uri = URIRef(concept_iri)
        for pred in _PARENT_PREDICATES:
            rdf_triples_repo.remove_by_subject_predicate(
                self._db, concept_iri, str(pred), collection_iri,
                keep_object_prefixes=("urn:ontos:bnode:",) + _VOCAB_PARENT_PREFIXES,
                **version_scope,
            )
            if coll_context is not None:
                for obj in list(coll_context.objects(concept_uri, pred)):
                    if (
                        isinstance(obj, URIRef)
                        and not self._is_skolemized_bnode(str(obj))
                        and not _is_vocab_iri(obj)
                    ):
                        coll_context.remove((concept_uri, pred, obj))

    def _direct_parent_iris(self, graph, concept_uri) -> List[str]:
        """Asserted direct parents of ``concept_uri`` in ``graph``, read from
        ALL parent predicates (skos:broader, rdfs:subClassOf,
        rdfs:subPropertyOf) so classes, properties and SKOS concepts (incl.
        legacy classes stored with skos:broader) all report their parents.
        Blank nodes and RDF/RDFS/OWL/SKOS vocabulary IRIs are excluded and the
        result is de-duplicated (order preserved).
        """
        parents: List[str] = []
        for pred in _PARENT_PREDICATES:
            for obj in graph.objects(concept_uri, pred):
                obj_str = str(obj)
                if (
                    isinstance(obj, BNode)
                    or self._is_skolemized_bnode(obj_str)
                    or _is_vocab_iri(obj_str)
                    or obj_str in parents
                ):
                    continue
                parents.append(obj_str)
        return parents

    @staticmethod
    def _resolve_concept_rdf_types(
        concept_type: str,
        property_type: Optional[str],
    ) -> "tuple[List[URIRef], Optional[str]]":
        """Map a user-facing (concept_type, property_type) pair onto the RDF
        types to emit on the concept's subject and an optional explicit
        annotation value.

        Returns ``(rdf_types, explicit_concept_type_annotation)``:
          * ``rdf_types`` — one or more ``URIRef`` values to write as
            ``rdf:type`` triples.
          * ``explicit_concept_type_annotation`` — when non-None, also write a
            ``ontos:conceptType`` literal triple so the readback can recover
            the original user choice when the RDF type alone is ambiguous
            (today this is only used to round-trip ``"term"`` vs ``"concept"``,
            since both are ``skos:Concept``).
        """
        ct = _normalise_concept_type(concept_type)
        if ct == "class":
            return ([OWL.Class], None)
        if ct == "property":
            pt = _normalise_property_type(property_type)
            if pt == "datatype":
                return ([OWL.DatatypeProperty], None)
            if pt == "annotation":
                return ([OWL.AnnotationProperty], None)
            return ([OWL.ObjectProperty], None)
        if ct == "individual":
            return ([OWL.NamedIndividual], None)
        if ct == "term":
            return ([SKOS.Concept], "term")
        return ([SKOS.Concept], None)

    @staticmethod
    def _detect_concept_type(context, concept_uri) -> "tuple[str, Optional[str]]":
        """Reverse of ``_resolve_concept_rdf_types``: infer
        ``(concept_type, property_type)`` from the rdf:type triples present in
        ``context`` for ``concept_uri``.

        Detection order is most-specific to least-specific so that, e.g., a
        concept asserted as both ``rdf:Property`` and ``owl:DatatypeProperty``
        is reported as a datatype property rather than a generic object
        property.
        """
        types = {str(t) for t in context.objects(concept_uri, RDF.type)}
        property_type: Optional[str] = None
        concept_type: Optional[str] = None

        if str(OWL.DatatypeProperty) in types:
            concept_type, property_type = "property", "datatype"
        elif str(OWL.AnnotationProperty) in types:
            concept_type, property_type = "property", "annotation"
        elif str(OWL.ObjectProperty) in types:
            concept_type, property_type = "property", "object"
        elif str(RDF.Property) in types:
            concept_type, property_type = "property", "object"
        elif str(OWL.Class) in types or str(RDFS.Class) in types:
            concept_type = "class"
        elif str(OWL.NamedIndividual) in types:
            concept_type = "individual"
        elif str(SKOS.Concept) in types:
            # skos:ConceptScheme intentionally NOT mapped here — a scheme header
            # is not a browseable concept (it is excluded from enumeration too).
            concept_type = "concept"

        # ``ontos:conceptType`` annotation lets us distinguish "term" from
        # "concept" (both stored as skos:Concept). Only honour it if the value
        # is one we recognise.
        explicit = next(iter(context.objects(concept_uri, ONTOS.conceptType)), None)
        if explicit is not None:
            explicit_str = str(explicit).lower()
            if explicit_str in _VALID_CONCEPT_TYPES:
                concept_type = explicit_str

        return concept_type or "concept", property_type

    def create_concept(
        self,
        collection_iri: str,
        label: str,
        definition: Optional[str] = None,
        concept_type: str = "concept",
        property_type: Optional[str] = None,
        domain: Optional[str] = None,
        range: Optional[str] = None,
        synonyms: List[str] = None,
        examples: List[str] = None,
        broader_iris: List[str] = None,
        narrower_iris: List[str] = None,
        related_iris: List[str] = None,
        owners: List[Dict[str, Any]] = None,
        created_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new concept in a collection.

        Writes RDF triples in the collection's context. The rdf:type triple(s)
        emitted depend on ``concept_type`` and (for properties) ``property_type``
        — see ``_resolve_concept_rdf_types``. New concepts start with status
        ``draft``.

        owners: List of dicts with keys: user_uri, role (e.g., business_owner, data_steward)
        """
        from datetime import datetime

        # Verify collection exists and is editable
        collection = self.get_collection(collection_iri)
        if not collection:
            raise ValueError(f"Collection not found: {collection_iri}")
        if not collection.get("is_editable"):
            raise ValueError(f"Collection is not editable: {collection_iri}")

        # Normalise type inputs once so write + verify paths agree.
        normalised_concept_type = _normalise_concept_type(concept_type)
        normalised_property_type = (
            _normalise_property_type(property_type)
            if normalised_concept_type == "property"
            else None
        )
        rdf_types, explicit_annotation = self._resolve_concept_rdf_types(
            normalised_concept_type, normalised_property_type
        )

        # Domain/range are only meaningful for properties; silently ignore for
        # other concept types so the API stays forgiving when the dialog sends
        # stale form state.
        effective_domain = domain if normalised_concept_type == "property" else None
        effective_range = range if normalised_concept_type == "property" else None

        # Generate concept IRI
        sanitized = _sanitize_context_name(label.lower().replace(" ", "-"))
        concept_iri = f"{collection_iri}/{sanitized}"

        # Check if already exists
        existing = self.get_concept(concept_iri)
        if existing:
            raise ValueError(f"Concept already exists: {concept_iri}")

        now = datetime.utcnow().isoformat() + "Z"
        synonyms = synonyms or []
        examples = examples or []
        broader_iris = broader_iris or []
        narrower_iris = narrower_iris or []
        related_iris = related_iris or []
        owners = owners or []

        # Build triples. ``rdf:type`` is emitted once per resolved type so a
        # ``property`` concept gets exactly one of owl:ObjectProperty /
        # DatatypeProperty / AnnotationProperty (not the bare skos:Concept it
        # used to incorrectly get).
        triples: List[tuple] = []
        for rdf_type in rdf_types:
            triples.append((concept_iri, str(RDF.type), str(rdf_type), True))
        triples.extend([
            (concept_iri, str(SKOS.prefLabel), label, False),
            (concept_iri, str(ONTOS.status), "draft", False),
            (concept_iri, str(ONTOS.version), "1.0.0", False),
            (concept_iri, str(ONTOS.createdAt), now, False),
        ])
        if explicit_annotation:
            triples.append((concept_iri, str(ONTOS.conceptType), explicit_annotation, False))

        if definition:
            triples.append((concept_iri, str(SKOS.definition), definition, False))

        for syn in synonyms:
            triples.append((concept_iri, str(SKOS.altLabel), syn, False))

        for ex in examples:
            triples.append((concept_iri, str(SKOS.example), ex, False))

        # Parent links use the type-appropriate predicate: rdfs:subClassOf for
        # OWL classes, rdfs:subPropertyOf for properties, skos:broader otherwise.
        parent_predicate = _parent_predicate_for_type(normalised_concept_type)
        for broader in broader_iris:
            triples.append((concept_iri, str(parent_predicate), broader, True))

        # skos:narrower is a SKOS-only inverse. OWL/RDFS has no subclass inverse:
        # a class's children are recorded on the child (rdfs:subClassOf), so
        # classes/properties never get skos:narrower (the editor echoes the
        # current children back on save).
        writes_narrower = parent_predicate == SKOS.broader
        for narrower in (narrower_iris if writes_narrower else []):
            triples.append((concept_iri, str(SKOS.narrower), narrower, True))

        for related in related_iris:
            triples.append((concept_iri, str(SKOS.related), related, True))

        # Domain/range are emitted as URI-typed objects, matching how
        # _extract_concept_metadata reads them back (it skips bnodes / literals).
        if effective_domain:
            triples.append((concept_iri, str(RDFS.domain), effective_domain, True))
        if effective_range:
            triples.append((concept_iri, str(RDFS.range), effective_range, True))

        if created_by:
            user_uri = f"urn:user:{created_by}" if not created_by.startswith("urn:") else created_by
            triples.append((concept_iri, str(ONTOS.createdBy), user_uri, True))

        # Add to database
        for subj, pred, obj, is_uri in triples:
            rdf_triples_repo.add_triple(
                self._db,
                subject_uri=subj,
                predicate_uri=pred,
                object_value=obj,
                object_is_uri=is_uri,
                context_name=collection_iri,
                source_type="concept",
                source_identifier=concept_iri,
                created_by=created_by,
            )

        # Mirror into the in-memory graph so the next read does not have to
        # round-trip through the DB. Keep this aligned with the triple list
        # above — divergence here was the root cause of the property bug.
        coll_context = self._graph.get_context(URIRef(collection_iri))
        concept_uri = URIRef(concept_iri)
        for rdf_type in rdf_types:
            coll_context.add((concept_uri, RDF.type, rdf_type))
        coll_context.add((concept_uri, SKOS.prefLabel, Literal(label)))
        coll_context.add((concept_uri, ONTOS.status, Literal("draft")))
        coll_context.add((concept_uri, ONTOS.version, Literal("1.0.0")))
        coll_context.add((concept_uri, ONTOS.createdAt, Literal(now, datatype=XSD.dateTime)))
        if explicit_annotation:
            coll_context.add((concept_uri, ONTOS.conceptType, Literal(explicit_annotation)))

        if definition:
            coll_context.add((concept_uri, SKOS.definition, Literal(definition)))
        for syn in synonyms:
            coll_context.add((concept_uri, SKOS.altLabel, Literal(syn)))
        for ex in examples:
            coll_context.add((concept_uri, SKOS.example, Literal(ex)))
        for broader in broader_iris:
            coll_context.add((concept_uri, parent_predicate, URIRef(broader)))
        for narrower in (narrower_iris if writes_narrower else []):
            coll_context.add((concept_uri, SKOS.narrower, URIRef(narrower)))
        for related in related_iris:
            coll_context.add((concept_uri, SKOS.related, URIRef(related)))
        if effective_domain:
            coll_context.add((concept_uri, RDFS.domain, URIRef(effective_domain)))
        if effective_range:
            coll_context.add((concept_uri, RDFS.range, URIRef(effective_range)))
        if created_by:
            user_uri = f"urn:user:{created_by}" if not created_by.startswith("urn:") else created_by
            coll_context.add((concept_uri, ONTOS.createdBy, URIRef(user_uri)))

        # Mint the v1 concept_version row so a freshly-created concept is
        # versioned like a backfilled one (P0-1 backfill only versioned
        # PRE-EXISTING concepts). Without this, a later publish computes
        # max_version=0 -> new_version=1 and history is empty. Routed through the
        # single new-concept chokepoint, which self-heals orphaned leftover rows
        # (e.g. a deleted scheme that shared this sanitized IRI) and mints the
        # next free version so a same-named recreate never hits an IntegrityError.
        # A new concept starts as a draft. Assign every triple owned by this
        # subject IRI (subject-IRI ownership, same rule as the backfill + publish)
        # in the SAME commit.
        v1 = self._mint_new_concept_version(
            concept_iri, collection_iri, actor=created_by, status="draft"
        )
        rdf_triples_repo.reassign_subject_to_concept_version(
            self._db, concept_iri, v1.id, context_name=collection_iri
        )

        self._db.commit()

        # Add owners if provided
        for owner in owners:
            owner_user = owner.get("user_uri", "")
            owner_role = owner.get("role", "business_owner")
            if owner_user:
                # Normalize user URI
                if not owner_user.startswith("urn:"):
                    owner_user = f"urn:user:{owner_user}"
                try:
                    self.add_concept_owner(
                        concept_iri=concept_iri,
                        user_email=owner_user.replace("urn:user:", ""),
                        role=owner_role,
                        assigned_by=created_by,
                    )
                except Exception as e:
                    logger.warning(f"Failed to add owner {owner_user} to concept: {e}")
        
        self._invalidate_cache()
        
        return self.get_concept(concept_iri)

    def _is_editable_collection_context(self, context_name: str) -> bool:
        """True when ``context_name`` is a governed, collection-backed scheme
        (a KnowledgeCollection in ``urn:meta:sources`` with isEditable=true).
        Bundled/system ontologies and file taxonomies are not editable."""
        try:
            meta_context = self._graph.get_context(URIRef("urn:meta:sources"))
            raw = self._get_literal(meta_context, URIRef(str(context_name)), ONTOS.isEditable)
        except Exception:
            return False
        return (raw or "").strip().lower() in {"true", "1"}

    @staticmethod
    def _display_status(
        status: Optional[str], concept_type: Optional[str], editable: bool
    ) -> Optional[str]:
        """Display default for ``ontos:status``. Concepts saved before new
        entries were stamped Draft carry no status; in an editable scheme they
        behave as drafts (submit/edit/delete already treat missing as draft),
        so report "draft". Properties and read-only sources keep None. Read
        path only: nothing is written."""
        if status:
            return status
        if editable and (concept_type or "concept") in ("concept", "class", "individual", "term"):
            return "draft"
        return None

    def _extract_concept_metadata(self, context, concept_uri) -> Dict[str, Any]:
        """Extract SKOS annotations, property domain/range, ONTOS governance and
        lifecycle fields, provenance, and owners for a concept in a context.

        Shared by ``get_concept`` (REST: /knowledge/concepts) and
        ``get_concept_details`` (REST: /semantic-models/concepts) so the two read
        paths cannot drift apart again. Historically only ``get_concept`` read
        synonyms/examples/etc., which made them disappear on the concept detail
        page and in its edit dialog.
        """
        # SKOS annotations
        synonyms = [str(s) for s in context.objects(concept_uri, SKOS.altLabel)]
        examples = [str(e) for e in context.objects(concept_uri, SKOS.example)]
        related = [str(r) for r in context.objects(concept_uri, SKOS.related)]

        # Property type is derived from rdf:type so the UI can render the
        # right "Object Property / Datatype Property / Annotation Property"
        # label without hitting the heavier ``_detect_concept_type`` path.
        _, property_type = self._detect_concept_type(context, concept_uri)

        # Property domain/range (skip blank / skolemized nodes)
        domains = [
            d for d in context.objects(concept_uri, RDFS.domain)
            if not isinstance(d, BNode) and not self._is_skolemized_bnode(str(d))
        ]
        ranges = [
            r for r in context.objects(concept_uri, RDFS.range)
            if not isinstance(r, BNode) and not self._is_skolemized_bnode(str(r))
        ]
        domain_val = str(domains[0]) if domains else None
        range_val = str(ranges[0]) if ranges else None

        # Governance + lifecycle. Missing status in an editable scheme is
        # reported as "draft" (display default only, see _display_status).
        detected_type, _ = self._detect_concept_type(context, concept_uri)
        status = self._display_status(
            self._get_literal(context, concept_uri, ONTOS.status),
            detected_type,
            self._is_editable_collection_context(str(context.identifier)),
        )
        version = self._get_literal(context, concept_uri, ONTOS.version)
        created_at = self._get_literal(context, concept_uri, ONTOS.createdAt)
        created_by = self._get_uri(context, concept_uri, ONTOS.createdBy)
        updated_at = self._get_literal(context, concept_uri, ONTOS.updatedAt)
        updated_by = self._get_uri(context, concept_uri, ONTOS.updatedBy)
        published_at = self._get_literal(context, concept_uri, ONTOS.publishedAt)
        published_by = self._get_uri(context, concept_uri, ONTOS.publishedBy)
        certified_at = self._get_literal(context, concept_uri, ONTOS.certifiedAt)
        certified_by = self._get_uri(context, concept_uri, ONTOS.certifiedBy)
        cert_expires = self._get_literal(context, concept_uri, ONTOS.certificationExpiresAt)
        review_id = self._get_literal(context, concept_uri, ONTOS.reviewRequestId)
        review_comment = self._get_literal(context, concept_uri, ONTOS.reviewComment)
        review_decision = self._get_literal(context, concept_uri, ONTOS.reviewDecision)

        # Provenance
        source_concept = self._get_uri(context, concept_uri, ONTOS.sourceConceptIri)
        source_coll = self._get_uri(context, concept_uri, ONTOS.sourceCollectionIri)
        promotion_type = self._get_literal(context, concept_uri, ONTOS.promotionType)
        source_file = self._get_literal(context, concept_uri, ONTOS.sourceFile)

        # Owners
        owners = []
        for owner_uri in context.objects(concept_uri, ONTOS.hasOwner):
            owner_user = self._get_uri(context, owner_uri, ONTOS.ownershipUser)
            owner_role = self._get_literal(context, owner_uri, ONTOS.ownershipRole)
            owner_assigned = self._get_literal(context, owner_uri, ONTOS.ownershipAssignedAt)
            owner_by = self._get_uri(context, owner_uri, ONTOS.ownershipAssignedBy)
            if owner_user and owner_role:
                owners.append({
                    "user_uri": owner_user,
                    "role": owner_role,
                    "assigned_at": owner_assigned,
                    "assigned_by": owner_by,
                })

        return {
            "synonyms": synonyms,
            "examples": examples,
            "related_concepts": related,
            "property_type": property_type,
            "domain": domain_val,
            "range": range_val,
            "status": status,
            "version": version,
            "created_at": created_at,
            "created_by": created_by,
            "updated_at": updated_at,
            "updated_by": updated_by,
            "published_at": published_at,
            "published_by": published_by,
            "certified_at": certified_at,
            "certified_by": certified_by,
            "certification_expires_at": cert_expires,
            "source_concept_iri": source_concept,
            "source_collection_iri": source_coll,
            "promotion_type": promotion_type,
            "review_request_id": review_id,
            "review_comment": review_comment,
            "review_decision": review_decision,
            "source_file": source_file,
            "owners": owners,
        }

    def find_concept_iris(self, value: str) -> List[str]:
        """IRIs of the concepts (OWL/RDFS classes, SKOS concepts) ``value`` names.

        ``value`` is an IRI, a label (``skos:prefLabel`` / ``rdfs:label``), or,
        when no label matches, the IRI's local name; names compare
        case-insensitively. Several IRIs mean the name is ambiguous. To look up
        many names, build ``concept_name_index()`` once and call its ``find``.
        """
        return self.concept_name_index().find(value)

    def concept_name_index(self) -> 'ConceptNameIndex':
        """The concepts by IRI, label and local name, from one pass over the graph."""
        concept_types = (OWL.Class, RDFS.Class, SKOS.Concept)
        concepts = {
            str(subject)
            for kind in concept_types
            for subject in self._graph.subjects(RDF.type, kind)
            if isinstance(subject, URIRef)
        }
        labels: Dict[str, set] = {}
        for predicate in (SKOS.prefLabel, RDFS.label):
            for subject, label in self._graph.subject_objects(predicate):
                if isinstance(label, Literal) and str(subject) in concepts:
                    labels.setdefault(str(label).strip().casefold(), set()).add(str(subject))
        local_names: Dict[str, set] = {}
        for iri in concepts:
            local_names.setdefault(re.split(r'[#/:]', iri)[-1].casefold(), set()).add(iri)
        return ConceptNameIndex(concepts, labels, local_names)

    def get_concept_kinds(self, concept_iris: List[str]) -> Dict[str, Optional[str]]:
        """The kind (``concept_type``, as ``get_concept`` reports it) of each IRI.

        ``None`` for an IRI that no loaded context types: a link to a concept that
        isn't loaded is not an error here. Like ``get_concept``, the first context
        that types the IRI decides. One pass over the contexts; no concept payload
        is built, so a page of chips costs one cheap read.
        """
        kinds: Dict[str, Optional[str]] = {iri: None for iri in concept_iris}
        pending = {iri: URIRef(iri) for iri in kinds}
        for context in self._graph.contexts():
            if not pending:
                break
            if str(context.identifier) == "urn:x-rdflib:default":
                continue
            for iri, uri in list(pending.items()):
                if (uri, RDF.type, None) in context:
                    kinds[iri], _ = self._detect_concept_type(context, uri)
                    del pending[iri]
        return kinds

    def get_concept(self, concept_iri: str) -> Optional[Dict[str, Any]]:
        """Get a concept by IRI with all its properties and governance info."""
        concept_uri = URIRef(concept_iri)
        
        # Find which context contains this concept
        for context in self._graph.contexts():
            context_name = str(context.identifier)
            if context_name == "urn:x-rdflib:default":
                continue
            
            # Check if concept exists in this context
            if (concept_uri, RDF.type, None) in context:
                # Extract all properties
                label = self._get_literal(context, concept_uri, SKOS.prefLabel)
                if not label:
                    label = self._get_literal(context, concept_uri, RDFS.label)
                
                definition = self._get_literal(context, concept_uri, SKOS.definition)
                if not definition:
                    definition = self._get_literal(context, concept_uri, RDFS.comment)
                
                # Determine concept type from the canonical rdf:type triple(s).
                # Covers SKOS / OWL / RDF property variants and named individuals,
                # plus the ``ontos:conceptType`` override used to round-trip
                # "term" vs "concept".
                concept_type, _ = self._detect_concept_type(context, concept_uri)

                # Synonyms, examples, related, governance, provenance, owners.
                # ``meta["property_type"]`` mirrors the property-subtype detected
                # above so the response carries enough info for the editor to
                # restore form state.
                meta = self._extract_concept_metadata(context, concept_uri)
                
                # Get hierarchy. Exclude RDF/RDFS/OWL/SKOS vocabulary IRIs from
                # the parent list: bad data can attach `skos:broader owl:Class`
                # (or subClassOf owl:Thing), and those meta IRIs are never valid
                # parents and render as dead links in the UI.
                # Parents come from rdfs:subClassOf (classes),
                # rdfs:subPropertyOf (properties) AND skos:broader (SKOS
                # concepts + legacy classes written before the OWL rule).
                broader = self._direct_parent_iris(context, concept_uri)
                narrower = [str(n) for n in context.objects(concept_uri, SKOS.narrower)]

                # Also check owl:equivalentClass + owl:intersectionOf
                for parent_iri in self._extract_parents_from_owl_equivalent_class(context, concept_uri):
                    if not _is_vocab_iri(parent_iri) and parent_iri not in broader:
                        broader.append(parent_iri)
                
                # The concept's reported version must reflect the REAL current
                # concept_version number, not the frozen ``ONTOS.version`` literal
                # (hardcoded "1.0.0" at create, stale after any publish). When a
                # concept_version row exists, it is the source of truth. The
                # ONTOS.version triple is left intact for other readers.
                from src.repositories.concept_versions_repository import concept_versions_repo
                cv = concept_versions_repo.get_current(self._db, concept_iri)
                reported_version = str(cv.version) if cv is not None else meta["version"]

                return {
                    "iri": concept_iri,
                    "label": label,
                    "comment": definition,
                    "concept_type": concept_type,
                    "property_type": meta["property_type"],
                    "domain": meta["domain"],
                    "range": meta["range"],
                    "source_context": context_name,
                    "parent_concepts": broader,
                    "child_concepts": narrower,
                    "related_concepts": meta["related_concepts"],
                    "synonyms": meta["synonyms"],
                    "examples": meta["examples"],
                    "status": meta["status"],
                    "version": reported_version,
                    "owners": meta["owners"],
                    "created_at": meta["created_at"],
                    "created_by": meta["created_by"],
                    "updated_at": meta["updated_at"],
                    "updated_by": meta["updated_by"],
                    "published_at": meta["published_at"],
                    "published_by": meta["published_by"],
                    "certified_at": meta["certified_at"],
                    "certified_by": meta["certified_by"],
                    "certification_expires_at": meta["certification_expires_at"],
                    "source_concept_iri": meta["source_concept_iri"],
                    "source_collection_iri": meta["source_collection_iri"],
                    "promotion_type": meta["promotion_type"],
                    "review_request_id": meta["review_request_id"],
                    "review_comment": meta.get("review_comment"),
                    "review_decision": meta.get("review_decision"),
                    "source_file": meta.get("source_file"),
                    "tagged_assets": [],
                    "properties": [],
                }
        
        return None

    def update_concept(
        self,
        concept_iri: str,
        label: Optional[str] = None,
        definition: Optional[str] = None,
        concept_type: Optional[str] = None,
        property_type: Optional[str] = None,
        domain: Optional[str] = None,
        range: Optional[str] = None,
        synonyms: Optional[List[str]] = None,
        examples: Optional[List[str]] = None,
        broader_iris: Optional[List[str]] = None,
        narrower_iris: Optional[List[str]] = None,
        related_iris: Optional[List[str]] = None,
        updated_by: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update a concept's properties.

        Only concepts with status 'draft' can be freely edited. ``concept_type``
        / ``property_type`` / ``domain`` / ``range`` may also be changed in
        draft, which rewrites the concept's rdf:type triples (e.g. turning a
        mis-typed ``skos:Concept`` into an ``owl:ObjectProperty``).
        Published concepts require creating a new version.
        """
        from datetime import datetime

        existing = self.get_concept(concept_iri)
        if not existing:
            return None

        collection_iri = existing.get("source_context")
        if not collection_iri:
            raise ValueError("Cannot determine collection for concept")

        # Check if collection is editable
        collection = self.get_collection(collection_iri)
        if collection and not collection.get("is_editable"):
            raise ValueError(f"Collection is not editable: {collection_iri}")

        # Check status - only draft can be freely edited
        status = existing.get("status")
        if status and status not in ("draft", None):
            raise ValueError(f"Cannot edit concept with status '{status}'. Submit changes for review or create new version.")

        concept_uri = URIRef(concept_iri)
        coll_context = self._graph.get_context(URIRef(collection_iri))
        now = datetime.utcnow().isoformat() + "Z"

        updates = []

        # If the caller is changing the concept type (or just the property
        # subtype / domain / range), rewrite the affected triples. We compute
        # the target type pair using the current values as a fallback so a
        # caller who only passes ``property_type`` for an existing property
        # doesn't accidentally demote it to a ``skos:Concept`` — and a caller
        # who only patches ``range`` keeps the existing ``domain``.
        rdf_type_change = concept_type is not None or property_type is not None
        domain_in_patch = domain is not None
        range_in_patch = range is not None
        target_concept_type = _normalise_concept_type(
            concept_type if concept_type is not None else existing.get("concept_type")
        )
        target_property_type = (
            _normalise_property_type(
                property_type if property_type is not None else existing.get("property_type")
            )
            if target_concept_type == "property"
            else None
        )

        if rdf_type_change:
            # Wipe existing rdf:type and the ontos:conceptType annotation,
            # then re-emit. This is safe for draft concepts; we already
            # validated the collection is editable and status == draft.
            new_rdf_types, explicit_annotation = self._resolve_concept_rdf_types(
                target_concept_type, target_property_type
            )
            rdf_triples_repo.remove_by_subject_predicate(
                self._db, concept_iri, str(RDF.type), collection_iri
            )
            coll_context.remove((concept_uri, RDF.type, None))
            for rdf_type in new_rdf_types:
                updates.append((concept_iri, str(RDF.type), str(rdf_type), True))
                coll_context.add((concept_uri, RDF.type, rdf_type))

            rdf_triples_repo.remove_by_subject_predicate(
                self._db, concept_iri, str(ONTOS.conceptType), collection_iri
            )
            coll_context.remove((concept_uri, ONTOS.conceptType, None))
            if explicit_annotation:
                updates.append(
                    (concept_iri, str(ONTOS.conceptType), explicit_annotation, False)
                )
                coll_context.add(
                    (concept_uri, ONTOS.conceptType, Literal(explicit_annotation))
                )

        # Domain/range only make sense for properties. If the concept is
        # being transitioned *away* from property, clear any orphaned
        # triples. Otherwise replace each one only when explicitly present
        # in the PATCH so a "set range only" call preserves an existing
        # domain.
        if rdf_type_change and target_concept_type != "property":
            rdf_triples_repo.remove_by_subject_predicate(
                self._db, concept_iri, str(RDFS.domain), collection_iri
            )
            rdf_triples_repo.remove_by_subject_predicate(
                self._db, concept_iri, str(RDFS.range), collection_iri
            )
            coll_context.remove((concept_uri, RDFS.domain, None))
            coll_context.remove((concept_uri, RDFS.range, None))
        else:
            if domain_in_patch:
                rdf_triples_repo.remove_by_subject_predicate(
                    self._db, concept_iri, str(RDFS.domain), collection_iri
                )
                coll_context.remove((concept_uri, RDFS.domain, None))
                if domain:
                    updates.append((concept_iri, str(RDFS.domain), domain, True))
                    coll_context.add((concept_uri, RDFS.domain, URIRef(domain)))
            if range_in_patch:
                rdf_triples_repo.remove_by_subject_predicate(
                    self._db, concept_iri, str(RDFS.range), collection_iri
                )
                coll_context.remove((concept_uri, RDFS.range, None))
                if range:
                    updates.append((concept_iri, str(RDFS.range), range, True))
                    coll_context.add((concept_uri, RDFS.range, URIRef(range)))

        if label is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(SKOS.prefLabel), collection_iri)
            updates.append((concept_iri, str(SKOS.prefLabel), label, False))
            coll_context.remove((concept_uri, SKOS.prefLabel, None))
            coll_context.add((concept_uri, SKOS.prefLabel, Literal(label)))
        
        if definition is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(SKOS.definition), collection_iri)
            updates.append((concept_iri, str(SKOS.definition), definition, False))
            coll_context.remove((concept_uri, SKOS.definition, None))
            coll_context.add((concept_uri, SKOS.definition, Literal(definition)))
        
        if synonyms is not None:
            # Remove all existing synonyms
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(SKOS.altLabel), collection_iri)
            coll_context.remove((concept_uri, SKOS.altLabel, None))
            for syn in synonyms:
                updates.append((concept_iri, str(SKOS.altLabel), syn, False))
                coll_context.add((concept_uri, SKOS.altLabel, Literal(syn)))
        
        if examples is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(SKOS.example), collection_iri)
            coll_context.remove((concept_uri, SKOS.example, None))
            for ex in examples:
                updates.append((concept_iri, str(SKOS.example), ex, False))
                coll_context.add((concept_uri, SKOS.example, Literal(ex)))
        
        # Parent links: written with the predicate matching the (target)
        # concept type. ALL parent predicates are cleared first so the subject
        # ends up with one type-consistent set (a legacy class carrying
        # skos:broader is normalised to rdfs:subClassOf). A pure type change
        # without new parents re-predicates the existing asserted parents.
        parent_targets: Optional[List[str]] = None
        if broader_iris is not None:
            parent_targets = list(broader_iris)
        elif rdf_type_change:
            parent_targets = self._direct_parent_iris(coll_context, concept_uri)
        if parent_targets is not None:
            parent_predicate = _parent_predicate_for_type(target_concept_type)
            self._clear_named_parent_links(concept_iri, collection_iri, coll_context)
            for broader in parent_targets:
                updates.append((concept_iri, str(parent_predicate), broader, True))
                coll_context.add((concept_uri, parent_predicate, URIRef(broader)))
        
        if narrower_iris is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(SKOS.narrower), collection_iri)
            coll_context.remove((concept_uri, SKOS.narrower, None))
            # SKOS-only inverse; classes/properties keep children on the child.
            skos_typed = _parent_predicate_for_type(target_concept_type) == SKOS.broader
            for narrower in (narrower_iris if skos_typed else []):
                updates.append((concept_iri, str(SKOS.narrower), narrower, True))
                coll_context.add((concept_uri, SKOS.narrower, URIRef(narrower)))
        
        if related_iris is not None:
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(SKOS.related), collection_iri)
            coll_context.remove((concept_uri, SKOS.related, None))
            for related in related_iris:
                updates.append((concept_iri, str(SKOS.related), related, True))
                coll_context.add((concept_uri, SKOS.related, URIRef(related)))
        
        # Update timestamp
        rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.updatedAt), collection_iri)
        updates.append((concept_iri, str(ONTOS.updatedAt), now, False))
        coll_context.remove((concept_uri, ONTOS.updatedAt, None))
        coll_context.add((concept_uri, ONTOS.updatedAt, Literal(now, datatype=XSD.dateTime)))
        
        if updated_by:
            user_uri = f"urn:user:{updated_by}" if not updated_by.startswith("urn:") else updated_by
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.updatedBy), collection_iri)
            updates.append((concept_iri, str(ONTOS.updatedBy), user_uri, True))
            coll_context.remove((concept_uri, ONTOS.updatedBy, None))
            coll_context.add((concept_uri, ONTOS.updatedBy, URIRef(user_uri)))
        
        # Add to database
        for subj, pred, obj, is_uri in updates:
            rdf_triples_repo.add_triple(
                self._db,
                subject_uri=subj,
                predicate_uri=pred,
                object_value=obj,
                object_is_uri=is_uri,
                context_name=collection_iri,
                source_type="concept",
                source_identifier=concept_iri,
                created_by=updated_by,
            )

        # Ownership invariant: draft edits above re-add rows via add_triple
        # WITHOUT a concept_version_id, so the rewritten rows are born
        # NULL-owned. A versioned concept's live triples must all be owned by
        # its CURRENT concept_version or they drop out of list_current (the
        # served graph builder) and the concept vanishes. Re-stamp the subject's
        # rows to the current version before the commit, mirroring
        # create_concept. Un-versioned legacy concepts (no current row) are left
        # as-is. only_null_owned=True so we ONLY adopt the freshly-added rows and
        # never touch a prior version's frozen snapshot (moving those onto the
        # current version would destroy the snapshot AND collide with the current
        # version's identical rows -> IntegrityError).
        from src.repositories.concept_versions_repository import concept_versions_repo
        current_cv = concept_versions_repo.get_current(self._db, concept_iri)
        if current_cv is not None:
            rdf_triples_repo.reassign_subject_to_concept_version(
                self._db, concept_iri, current_cv.id, context_name=collection_iri,
                only_null_owned=True,
            )

        self._db.commit()
        self._invalidate_cache()

        return self.get_concept(concept_iri)

    # -- P0-3: atomic publish (single-concept version swap) --------------------
    # Human-field -> SKOS predicate map for applying `changes` on publish. Mirrors
    # update_concept's predicate choices so the two write paths cannot drift.
    _PUBLISH_LITERAL_FIELDS = {
        "label": SKOS.prefLabel,
        "definition": SKOS.definition,
        # Provenance: a re-uploaded (MODIFIED) concept must adopt the CURRENT
        # file's name, not keep the stale sourceFile copied from the demoted
        # version. Only rewritten when the incoming file carries a sourceFile
        # (concept_diff._extract_changes emits it), so a manual edit that omits
        # it leaves the existing value untouched.
        "source_file": ONTOS.sourceFile,
    }
    _PUBLISH_LIST_LITERAL_FIELDS = {
        "synonyms": SKOS.altLabel,
        "examples": SKOS.example,
    }
    # ``broader_iris`` is NOT mapped here: its predicate depends on the concept
    # type (subClassOf / subPropertyOf / broader) and is handled separately in
    # ``_apply_publish_changes_to_db``.
    _PUBLISH_LIST_URI_FIELDS = {
        "narrower_iris": SKOS.narrower,
        "related_iris": SKOS.related,
    }

    def publish_concept_version(
        self,
        concept_iri: str,
        changes: Optional[Dict[str, Any]] = None,
        change_note: Optional[str] = None,
        published_by: Optional[str] = None,
        bypass_editable_gate: bool = False,
    ) -> Dict[str, Any]:
        """Publish a new version of a concept — DB-first atomic swap (P0-3).

        Transaction (ONE Postgres commit):
          1. Demote the current ``concept_version`` -> history (is_current=false,
             status='superseded' — replaced by a newer version; the concept stays
             active, distinct from 'deprecated'=stop using the concept) and FLUSH,
             so the partial unique index
             ``uq_concept_version_current_per_iri`` never sees two current rows.
          2. Insert the new ``concept_version`` (version = max+1 for this iri,
             is_current=true, parent_version_id = the demoted row's id).
          3. Apply ``changes`` to the concept's rdf_triples (overwrite the human
             SKOS fields, matching update_concept's predicate choices).
          4. Reassign every triple owned by this subject IRI (triple-ownership
             rule) to the new concept_version_id.
          5. commit() — everything above lands atomically. The stable ``iri``
             never changes.

        Cross-store ordering (RECOVERY CONTRACT): the DB and the in-memory rdflib
        graph are two separate stores; there is NO XA between them. We commit the
        Postgres transaction FIRST, THEN patch the served graph (swap this
        concept's triples). If the graph patch throws, the DB is the source of
        truth and the served copy is merely stale for this one concept: we force
        a full rebuild (``rebuild_graph_from_enabled``) to reconcile, and
        re-raise so the endpoint surfaces a non-200 instead of pretending
        success. No DB rollback — this is a STALENESS failure, not data loss.
        """
        changes = changes or {}

        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")

        collection_iri = existing.get("source_context")
        if not collection_iri:
            raise ValueError("Cannot determine collection for concept")

        # Gate on editable scheme/collection (same guard as create/update).
        # The re-upload diff engine (P0-4) passes bypass_editable_gate=True:
        # for file-sourced collections (auto-registered as non-editable because
        # they are not hand-edited via the concept UI) re-upload IS the sanctioned
        # write channel, so the UI-editability gate must not block it.
        if not bypass_editable_gate:
            collection = self.get_collection(collection_iri)
            if collection and not collection.get("is_editable"):
                raise ValueError(f"Collection is not editable: {collection_iri}")

        # ---- snapshot-per-version swap inside ONE transaction (no commit yet) --
        # PRD "snapshots over deltas": the PRIOR version keeps its OWN frozen
        # triple set (its old field values) so "what was the previous definition?"
        # stays answerable and P0-4's diff engine has something to diff. We COPY
        # the concept's current triples into a new set owned by v2, then mutate
        # ONLY v2's copy. v1's rows are never touched.
        from src.repositories.concept_versions_repository import concept_versions_repo

        # 1. Demote current version row -> history metadata (is_current=false,
        #    status=superseded). Its triples STAY owned by this (demoted) id =
        #    v1's frozen snapshot.
        demoted = concept_versions_repo.demote_current(self._db, concept_iri)  # flushes

        # 2. Create the new current version row.
        new_version_num = concept_versions_repo.max_version(self._db, concept_iri) + 1
        new_cv = concept_versions_repo.create_version(  # flushes -> new_cv.id available
            self._db,
            iri=concept_iri,
            version=new_version_num,
            is_current=True,
            status="active",
            parent_version_id=(demoted.id if demoted else None),
            created_by=published_by,
        )

        # 3. COPY the concept's current triples into a NEW set owned by v2. The
        #    source is the demoted version's rows (the live set before this
        #    publish); if there is no demoted row (edge case), fall back to the
        #    subject's currently-owned rows. v1's rows are left untouched.
        source_version_id = demoted.id if demoted else None
        copied = rdf_triples_repo.copy_triples_to_version(
            self._db,
            subject_uri=concept_iri,
            source_concept_version_id=source_version_id,
            target_concept_version_id=new_cv.id,
            context_name=collection_iri,
            created_by=published_by,
        )

        # SAFETY NET (no-vanish invariant): if the scoped copy captured nothing
        # (legacy/edge data where the demoted version owned no rows, or the live
        # rows were NULL-owned), v2 would be born EMPTY and the concept would
        # drop out of list_current. Fall back to copying the subject's COMPLETE
        # current view into v2, stamped with the new version id, so v2 is never
        # empty. Skip the new version's own rows (there are none yet) and skip
        # any row already owned by new_cv.id. Accepted alignment links
        # (urn:concept-alignments) are not part of the concept: they stay
        # unowned, so a version never carries (or freezes) them.
        if copied == 0:
            for r in rdf_triples_repo.list_current_by_subject(self._db, concept_iri):
                if r.concept_version_id == new_cv.id:
                    continue
                if r.context_name == CONCEPT_ALIGNMENT_CONTEXT:
                    continue
                rdf_triples_repo.add_triple(
                    self._db,
                    subject_uri=r.subject_uri,
                    predicate_uri=r.predicate_uri,
                    object_value=r.object_value,
                    object_is_uri=r.object_is_uri,
                    object_language=r.object_language,
                    object_datatype=r.object_datatype,
                    context_name=r.context_name,
                    source_type=r.source_type,
                    source_identifier=r.source_identifier,
                    created_by=published_by or r.created_by,
                    concept_version_id=new_cv.id,
                )

        # 4. Apply the human-field changes to v2's SET ONLY (remove/add the
        #    changed predicates among rows owned by new_cv.id). DB-only here; the
        #    graph is patched AFTER commit per the recovery contract.
        self._apply_publish_changes_to_db(
            concept_iri, collection_iri, changes, published_by, target_version_id=new_cv.id,
            concept_type=existing.get("concept_type"),
        )

        # Optional change note as provenance on the NEW version's set.
        if change_note:
            rdf_triples_repo.add_triple(
                self._db,
                subject_uri=concept_iri,
                predicate_uri=str(ONTOS.changeNote),
                object_value=change_note,
                object_is_uri=False,
                context_name=collection_iri,
                source_type="concept",
                source_identifier=concept_iri,
                created_by=published_by,
                concept_version_id=new_cv.id,
            )

        # 5. ONE commit -> the whole swap is atomic. A concurrent reader sees
        #    all-old or all-new, never a torn mix.
        self._db.commit()

        # ---- Cross-store step: patch the served graph AFTER the DB commit -----
        try:
            self._swap_concept_in_graph(concept_iri, collection_iri)
        except Exception:
            # RECOVERY CONTRACT (P0-3): DB is already correct and committed; the
            # served graph patch failed, so the served copy is stale for this one
            # concept. Force a full rebuild to reconcile, then re-raise so the
            # endpoint returns a non-200/warning rather than silently claiming
            # success.
            logger.error(
                "Graph patch failed after DB commit for %s; forcing rebuild (recovery contract)",
                concept_iri, exc_info=True,
            )
            try:
                self.rebuild_graph_from_enabled()
            except Exception:
                logger.error("Recovery rebuild_graph_from_enabled also failed", exc_info=True)
            raise

        self._invalidate_cache()

        refreshed = self.get_concept(concept_iri) or {}
        return {
            "iri": concept_iri,
            "label": refreshed.get("label") or existing.get("label"),
            "new_version": new_version_num,
            "is_current": True,
        }

    def _apply_publish_changes_to_db(
        self,
        concept_iri: str,
        collection_iri: str,
        changes: Dict[str, Any],
        published_by: Optional[str],
        target_version_id=None,
        concept_type: Optional[str] = None,
    ) -> None:
        """Overwrite the human SKOS fields on the NEW version's triple set only.

        DB-only (no graph patch here — the graph is swapped after the commit).
        Only fields present in ``changes`` are touched. All removes/adds are
        SCOPED to rows owned by ``target_version_id`` (v2's copied set), so the
        prior version's frozen snapshot is never mutated.
        """
        for field, predicate in self._PUBLISH_LITERAL_FIELDS.items():
            if field in changes and changes[field] is not None:
                rdf_triples_repo.remove_by_subject_predicate(
                    self._db, concept_iri, str(predicate), collection_iri,
                    concept_version_id=target_version_id,
                )
                rdf_triples_repo.add_triple(
                    self._db, subject_uri=concept_iri, predicate_uri=str(predicate),
                    object_value=str(changes[field]), object_is_uri=False,
                    context_name=collection_iri, source_type="concept",
                    source_identifier=concept_iri, created_by=published_by,
                    concept_version_id=target_version_id,
                )

        for field, predicate in self._PUBLISH_LIST_LITERAL_FIELDS.items():
            if field in changes and changes[field] is not None:
                rdf_triples_repo.remove_by_subject_predicate(
                    self._db, concept_iri, str(predicate), collection_iri,
                    concept_version_id=target_version_id,
                )
                for val in changes[field]:
                    rdf_triples_repo.add_triple(
                        self._db, subject_uri=concept_iri, predicate_uri=str(predicate),
                        object_value=str(val), object_is_uri=False,
                        context_name=collection_iri, source_type="concept",
                        source_identifier=concept_iri, created_by=published_by,
                        concept_version_id=target_version_id,
                    )

        for field, predicate in self._PUBLISH_LIST_URI_FIELDS.items():
            if field in changes and changes[field] is not None:
                rdf_triples_repo.remove_by_subject_predicate(
                    self._db, concept_iri, str(predicate), collection_iri,
                    concept_version_id=target_version_id,
                )
                for val in changes[field]:
                    rdf_triples_repo.add_triple(
                        self._db, subject_uri=concept_iri, predicate_uri=str(predicate),
                        object_value=str(val), object_is_uri=True,
                        context_name=collection_iri, source_type="concept",
                        source_identifier=concept_iri, created_by=published_by,
                        concept_version_id=target_version_id,
                    )

        # Parent links: clear every named parent predicate on v2's set, then
        # re-add each parent with the type-appropriate predicate. A file
        # re-upload passes ``_parent_predicates`` ({iri: predicate}, from
        # concept_diff._extract_changes, {iri: [predicate, ...]}) so the stored
        # predicates mirror the file exactly (no churn on the next re-upload).
        if changes.get("broader_iris") is not None:
            default_pred = str(_parent_predicate_for_type(concept_type))
            hints = changes.get("_parent_predicates")
            if not isinstance(hints, dict):
                hints = {}
            self._clear_named_parent_links(
                concept_iri, collection_iri, concept_version_id=target_version_id,
            )
            for val in changes["broader_iris"]:
                preds = [
                    p for p in (hints.get(str(val)) or [])
                    if p in _PARENT_PREDICATE_STRS
                ] or [default_pred]
                for pred in dict.fromkeys(preds):
                    rdf_triples_repo.add_triple(
                        self._db, subject_uri=concept_iri, predicate_uri=pred,
                        object_value=str(val), object_is_uri=True,
                        context_name=collection_iri, source_type="concept",
                        source_identifier=concept_iri, created_by=published_by,
                        concept_version_id=target_version_id,
                    )

    def _swap_concept_in_graph(self, concept_iri: str, collection_iri: str) -> None:
        """Swap one concept's triples in the served in-memory graph (P0-3).

        Remove every triple with this subject from the collection context, then
        re-add ONLY the concept's CURRENT-version triples from the DB. Since
        publish now snapshots the prior version (its old rows remain in the DB
        owned by the demoted version), we must re-add the current set only —
        list_by_subject would leak the frozen v1 rows back into the served graph.
        Called AFTER the DB commit; a failure here triggers the recovery-contract
        rebuild in the caller.
        """
        concept_uri = URIRef(concept_iri)
        coll_context = self._graph.get_context(URIRef(collection_iri))
        # Remove the old view of this concept.
        coll_context.remove((concept_uri, None, None))
        # Re-add the CURRENT-version (+ unowned) rows for this subject only.
        for triple in rdf_triples_repo.list_current_by_subject(self._db, concept_iri):
            if triple.context_name != collection_iri:
                continue
            pred = URIRef(triple.predicate_uri)
            if triple.object_is_uri:
                obj = URIRef(triple.object_value)
            elif triple.object_language:
                obj = Literal(triple.object_value, lang=triple.object_language)
            elif triple.object_datatype:
                obj = Literal(triple.object_value, datatype=URIRef(triple.object_datatype))
            else:
                obj = Literal(triple.object_value)
            coll_context.add((concept_uri, pred, obj))

    # -- P0-2/§1-§2: version-info + historical-detail reads --------------------
    def get_concept_version_info(self, concept_iri: str) -> Optional[Dict[str, Any]]:
        """Current version + version history for one concept (API contract §1).

        Returns None if the concept isn't found. ``label`` is always populated
        (Simple view requirement). Lineage pointers come from the graph:
        ``replaces_iri`` from dct:replaces / prov:wasRevisionOf on this concept,
        ``replaced_by_iris`` from dct:isReplacedBy on this concept.
        """
        from src.repositories.concept_versions_repository import concept_versions_repo

        concept = self.get_concept(concept_iri)
        if not concept:
            return None

        label = concept.get("label") or concept_iri
        rows = concept_versions_repo.list_versions(self._db, concept_iri)  # newest-first
        versions = [
            {
                "version": r.version,
                "is_current": r.is_current,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "created_by": r.created_by,
            }
            for r in rows
        ]
        current = next((r for r in rows if r.is_current), rows[0] if rows else None)

        # Lineage from the served graph (current-only triples).
        concept_uri = URIRef(concept_iri)
        replaced_by_iris = [str(o) for o in self._graph.objects(concept_uri, DCT.isReplacedBy)]
        replaces = [str(o) for o in self._graph.objects(concept_uri, DCT.replaces)]
        replaces_iri = replaces[0] if replaces else None

        return {
            "iri": concept_iri,
            "label": label,
            "current_version": current.version if current else None,
            # Governance/workflow status (ONTOS.status from the graph, e.g.
            # "under_review") is what the Status column shows. Prefer it over the
            # concept_version ROW's lifecycle status ("active"/"superseded"),
            # which is a VERSIONING state, not the governance status. Fall back
            # to the version row only when the graph carries no status.
            "status": concept.get("status") or (current.status if current else None),
            "versions": versions,
            "replaces_iri": replaces_iri,
            "replaced_by_iris": replaced_by_iris,
        }

    def get_concept_version_detail(
        self, concept_iri: str, version: int
    ) -> Optional[Dict[str, Any]]:
        """Concept detail AS OF a specific version, by (iri, version) key (§2).

        Cold-path fetch: does NOT touch the hot graph. Reads the triples OWNED by
        that version's concept_version_id (its frozen snapshot), so an old version
        returns its OLD field values (e.g. the previous definition text). Returns
        None if that (iri, version) does not exist.
        """
        from src.repositories.concept_versions_repository import concept_versions_repo

        cv = concept_versions_repo.get_by_iri_version(self._db, concept_iri, version)
        if cv is None:
            return None

        # Read this version's OWN triples into a throwaway graph, then extract the
        # human fields exactly as get_concept would — but from the frozen snapshot.
        snap = Graph()
        concept_uri = URIRef(concept_iri)
        for t in rdf_triples_repo.list_by_concept_version(self._db, cv.id):
            pred = URIRef(t.predicate_uri)
            if t.object_is_uri:
                obj = URIRef(t.object_value)
            elif t.object_language:
                obj = Literal(t.object_value, lang=t.object_language)
            elif t.object_datatype:
                obj = Literal(t.object_value, datatype=URIRef(t.object_datatype))
            else:
                obj = Literal(t.object_value)
            snap.add((concept_uri, pred, obj))

        def _lit(pred):
            v = snap.value(concept_uri, pred)
            return str(v) if v is not None else None

        label = _lit(SKOS.prefLabel) or _lit(RDFS.label) or concept_iri
        definition = _lit(SKOS.definition) or _lit(RDFS.comment)
        detail = {
            "iri": concept_iri,
            "label": label,
            "definition": definition,
            "synonyms": [str(o) for o in snap.objects(concept_uri, SKOS.altLabel)],
            "examples": [str(o) for o in snap.objects(concept_uri, SKOS.example)],
            # All parent predicates (subClassOf / subPropertyOf / broader) so a
            # class version shows its parent like a SKOS concept does.
            "broader": self._direct_parent_iris(snap, concept_uri),
            "narrower": [str(o) for o in snap.objects(concept_uri, SKOS.narrower)],
            "related": [str(o) for o in snap.objects(concept_uri, SKOS.related)],
            "version": cv.version,
            "is_current": cv.is_current,
            "status": cv.status,
            "created_at": cv.created_at.isoformat() if cv.created_at else None,
            "created_by": cv.created_by,
        }
        return detail

    # -- P0-6: reference-count / safe-transition primitives -------------------
    def reference_count(self, concept_iri: str) -> int:
        """How many things reference this concept — the retire gate (P0-6).

        Counts:
          - rows in ``entity_semantic_links`` for this iri (physical UC/asset
            references — the IRI is the join key baked into UC tags), PLUS
          - concept->concept references: any OTHER concept pointing at this iri
            via skos:broader / skos:narrower / skos:related / rdfs:subClassOf /
            rdfs:subPropertyOf in
            the served graph.

        Retirement is gated on this being 0 (tombstone, never hard-delete).
        """
        from src.repositories.semantic_links_repository import entity_semantic_links_repo

        link_count = entity_semantic_links_repo.count_for_iri(self._db, concept_iri)

        # Concept->concept references in the hot graph. The iri appears as the
        # OBJECT of a relationship predicate from some other subject.
        concept_uri = URIRef(concept_iri)
        ref_predicates = (SKOS.broader, SKOS.narrower, SKOS.related, RDFS.subClassOf, RDFS.subPropertyOf)
        concept_refs = 0
        for pred in ref_predicates:
            for subj in self._graph.subjects(pred, concept_uri):
                if str(subj) != concept_iri:  # a concept referencing itself doesn't count
                    concept_refs += 1

        return link_count + concept_refs

    def deprecate_concept(
        self,
        concept_iri: str,
        replaced_by: Optional[List[str]] = None,
        deprecated_by: Optional[str] = None,
        bypass_editable_gate: bool = False,
    ) -> Dict[str, Any]:
        """Deprecate a concept (stop-using) — stays fully resolvable (P0-6).

        Sets concept status to ``deprecated`` (this is the CONCEPT-level
        stop-using signal, NOT the version-level ``superseded``). If ``replaced_by``
        IRIs are given (a 2B meaning-split), writes the lineage links so the old
        IRI still resolves and points forward, and each successor points back:
          - old  --dct:isReplacedBy-->  new   (forward pointer)
          - new  --prov:wasRevisionOf--> old  (provenance back-pointer)
          - new  --dct:replaces-->       old  (Dublin Core back-pointer)

        DB-first then graph patch, matching the create/update dual-write pattern.
        """
        from datetime import datetime

        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")

        collection_iri = existing.get("source_context")
        if not collection_iri:
            raise ValueError("Cannot determine collection for concept")
        # See publish_concept_version: the re-upload diff engine (P0-4) bypasses
        # the UI-editability gate because re-upload is the sanctioned write
        # channel for file-sourced (non-editable) collections.
        if not bypass_editable_gate:
            collection = self.get_collection(collection_iri)
            if collection and not collection.get("is_editable"):
                raise ValueError(f"Collection is not editable: {collection_iri}")

        replaced_by = replaced_by or []

        # Reference gate (CV2-UI-08): refuse deprecating a still-REFERENCED
        # concept UNLESS successor IRIs are supplied (the sanctioned 2B
        # meaning-split remap — the successors carry the meaning forward), or
        # the references have already been cleared. Deprecating an UNreferenced
        # concept needs no successors.
        #
        # This gate applies ONLY to the interactive/API path
        # (bypass_editable_gate=False). When bypass_editable_gate=True the caller
        # is the re-upload/versioning engine: a re-upload that removes a concept
        # is the file author's explicit tombstone and is legitimate even while
        # referenced, so the reference gate is intentionally skipped there
        # (mirrors the editable-gate bypass above).
        if not bypass_editable_gate:
            refs = self.reference_count(concept_iri)
            if refs > 0 and not replaced_by:
                raise ReferenceCountError(
                    f"Cannot deprecate concept while referenced by {refs} place(s) "
                    f"with no successor. Provide replacement concept(s) "
                    f"(deprecate-with-successors) or remap the references first.",
                    count=refs,
                )

        concept_uri = URIRef(concept_iri)
        coll_context = self._graph.get_context(URIRef(collection_iri))
        now = datetime.utcnow().isoformat() + "Z"

        # 1. status -> deprecated (overwrite existing status).
        rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.status), collection_iri)
        rdf_triples_repo.add_triple(
            self._db, subject_uri=concept_iri, predicate_uri=str(ONTOS.status),
            object_value="deprecated", object_is_uri=False, context_name=collection_iri,
            source_type="concept", source_identifier=concept_iri, created_by=deprecated_by,
        )
        coll_context.remove((concept_uri, ONTOS.status, None))
        coll_context.add((concept_uri, ONTOS.status, Literal("deprecated")))

        # 2. 2B split lineage links (idempotent add — ON CONFLICT DO NOTHING).
        for successor in replaced_by:
            succ_uri = URIRef(successor)
            # old --isReplacedBy--> new
            rdf_triples_repo.add_triple(
                self._db, subject_uri=concept_iri, predicate_uri=str(DCT.isReplacedBy),
                object_value=successor, object_is_uri=True, context_name=collection_iri,
                source_type="concept", source_identifier=concept_iri, created_by=deprecated_by,
            )
            coll_context.add((concept_uri, DCT.isReplacedBy, succ_uri))
            # new --wasRevisionOf--> old
            rdf_triples_repo.add_triple(
                self._db, subject_uri=successor, predicate_uri=str(PROV.wasRevisionOf),
                object_value=concept_iri, object_is_uri=True, context_name=collection_iri,
                source_type="concept", source_identifier=successor, created_by=deprecated_by,
            )
            coll_context.add((succ_uri, PROV.wasRevisionOf, concept_uri))
            # new --replaces--> old
            rdf_triples_repo.add_triple(
                self._db, subject_uri=successor, predicate_uri=str(DCT.replaces),
                object_value=concept_iri, object_is_uri=True, context_name=collection_iri,
                source_type="concept", source_identifier=successor, created_by=deprecated_by,
            )
            coll_context.add((succ_uri, DCT.replaces, concept_uri))

        self._db.commit()
        self._invalidate_cache()

        refreshed = self.get_concept(concept_iri) or {}
        return {
            "iri": concept_iri,
            "label": refreshed.get("label") or existing.get("label"),
            "status": "deprecated",
            "replaced_by": replaced_by,
        }

    def retire_concept(self, concept_iri: str, retired_by: Optional[str] = None) -> Dict[str, Any]:
        """Retire a concept to a tombstone — gated on reference_count == 0 (P0-6).

        If anything still references the concept, raises ``ReferenceCountError``
        (the route maps it to 409) — retirement is REFUSED. If nothing references
        it, sets status ``retired``; the concept row and triples STAY (tombstone,
        still resolvable). NEVER a hard delete.
        """
        from datetime import datetime

        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")

        collection_iri = existing.get("source_context")
        if not collection_iri:
            raise ValueError("Cannot determine collection for concept")
        collection = self.get_collection(collection_iri)
        if collection and not collection.get("is_editable"):
            raise ValueError(f"Collection is not editable: {collection_iri}")

        # Retire gate: refuse while still referenced.
        count = self.reference_count(concept_iri)
        if count > 0:
            raise ReferenceCountError(
                f"Cannot retire concept referenced by {count} place(s). "
                f"Remap references first.",
                count=count,
            )

        concept_uri = URIRef(concept_iri)
        coll_context = self._graph.get_context(URIRef(collection_iri))

        rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.status), collection_iri)
        rdf_triples_repo.add_triple(
            self._db, subject_uri=concept_iri, predicate_uri=str(ONTOS.status),
            object_value="retired", object_is_uri=False, context_name=collection_iri,
            source_type="concept", source_identifier=concept_iri, created_by=retired_by,
        )
        coll_context.remove((concept_uri, ONTOS.status, None))
        coll_context.add((concept_uri, ONTOS.status, Literal("retired")))

        self._db.commit()
        self._invalidate_cache()

        refreshed = self.get_concept(concept_iri) or {}
        return {
            "iri": concept_iri,
            "label": refreshed.get("label") or existing.get("label"),
            "status": "retired",
        }

    def delete_concept(self, concept_iri: str, deleted_by: Optional[str] = None) -> bool:
        """Delete a concept.
        
        Only concepts with status 'draft' can be deleted.
        Published concepts should be deprecated instead.
        """
        existing = self.get_concept(concept_iri)
        if not existing:
            return False
        
        collection_iri = existing.get("source_context")
        if not collection_iri:
            return False
        
        # Check if collection is editable
        collection = self.get_collection(collection_iri)
        if collection and not collection.get("is_editable"):
            raise ValueError(f"Collection is not editable: {collection_iri}")
        
        # Check status - only draft can be deleted
        status = existing.get("status")
        if status and status not in ("draft", None):
            raise ValueError(f"Cannot delete concept with status '{status}'. Deprecate it instead.")
        
        # Remove all triples for this concept
        rdf_triples_repo.remove_by_subject(self._db, concept_iri, collection_iri)

        # Also delete this concept's concept_version rows, in the SAME transaction
        # as the triple removal above. A deleted draft must not leave version rows
        # behind: orphaned rows (keyed by concept IRI) collide with the unique
        # constraints when a same-named concept is later recreated with the
        # identical IRI ("Failed to create concept"). Mirrors delete_collection,
        # which already calls delete_for_collection for the same reason.
        from src.repositories.concept_versions_repository import concept_versions_repo
        concept_versions_repo.delete_by_iri(self._db, concept_iri)

        # And its notes, links, documents, cost items and tags (#1431). A concept
        # migrated to another collection has moved them to its new IRI first.
        from src.controller.entity_data_cleanup import remove_entity_data
        remove_entity_data(self._db, entity_type="concept", entity_id=concept_iri, user=deleted_by)

        # Also remove any ownership records
        for owner in existing.get("owners", []):
            owner_iri = f"{concept_iri}/owner/{owner.get('user_uri', '').split(':')[-1]}"
            rdf_triples_repo.remove_by_subject(self._db, owner_iri, collection_iri)

        # Remove from in-memory graph
        concept_uri = URIRef(concept_iri)
        coll_context = self._graph.get_context(URIRef(collection_iri))
        for triple in list(coll_context.triples((concept_uri, None, None))):
            coll_context.remove(triple)
        
        self._db.commit()
        self._invalidate_cache()
        
        return True

    # ========================================================================
    # OWNERSHIP MANAGEMENT
    # ========================================================================

    def add_concept_owner(
        self,
        concept_iri: str,
        user_email: str,
        role: str,
        assigned_by: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Add an owner to a concept using named reification pattern.
        
        Creates a named Ownership node linked to the concept.
        """
        from datetime import datetime
        
        existing = self.get_concept(concept_iri)
        if not existing:
            return None
        
        collection_iri = existing.get("source_context")
        if not collection_iri:
            raise ValueError("Cannot determine collection for concept")
        
        # Check if collection is editable
        collection = self.get_collection(collection_iri)
        if collection and not collection.get("is_editable"):
            raise ValueError(f"Collection is not editable: {collection_iri}")
        
        # Generate ownership IRI
        sanitized_email = _sanitize_context_name(user_email.replace("@", "_at_"))
        ownership_iri = f"{concept_iri}/owner/{sanitized_email}"
        
        # Check if already exists
        for owner in existing.get("owners", []):
            if owner.get("user_uri", "").endswith(user_email):
                raise ValueError(f"User already has ownership: {user_email}")
        
        now = datetime.utcnow().isoformat() + "Z"
        user_uri = f"urn:user:{user_email}"
        
        triples = [
            (ownership_iri, str(RDF.type), str(ONTOS.Ownership), True),
            (ownership_iri, str(ONTOS.ownershipUser), user_uri, True),
            (ownership_iri, str(ONTOS.ownershipRole), role, False),
            (ownership_iri, str(ONTOS.ownershipAssignedAt), now, False),
            (concept_iri, str(ONTOS.hasOwner), ownership_iri, True),
        ]
        
        if assigned_by:
            assigner_uri = f"urn:user:{assigned_by}" if not assigned_by.startswith("urn:") else assigned_by
            triples.append((ownership_iri, str(ONTOS.ownershipAssignedBy), assigner_uri, True))
        
        # Add to database
        for subj, pred, obj, is_uri in triples:
            rdf_triples_repo.add_triple(
                self._db,
                subject_uri=subj,
                predicate_uri=pred,
                object_value=obj,
                object_is_uri=is_uri,
                context_name=collection_iri,
                source_type="ownership",
                source_identifier=concept_iri,
                created_by=assigned_by,
            )
        
        # Add to in-memory graph
        coll_context = self._graph.get_context(URIRef(collection_iri))
        ownership_uri = URIRef(ownership_iri)
        concept_uri = URIRef(concept_iri)
        
        coll_context.add((ownership_uri, RDF.type, ONTOS.Ownership))
        coll_context.add((ownership_uri, ONTOS.ownershipUser, URIRef(user_uri)))
        coll_context.add((ownership_uri, ONTOS.ownershipRole, Literal(role)))
        coll_context.add((ownership_uri, ONTOS.ownershipAssignedAt, Literal(now, datatype=XSD.dateTime)))
        coll_context.add((concept_uri, ONTOS.hasOwner, ownership_uri))
        if assigned_by:
            assigner_uri = f"urn:user:{assigned_by}" if not assigned_by.startswith("urn:") else assigned_by
            coll_context.add((ownership_uri, ONTOS.ownershipAssignedBy, URIRef(assigner_uri)))
        
        self._db.commit()
        self._invalidate_cache()
        
        return self.get_concept(concept_iri)

    def remove_concept_owner(
        self,
        concept_iri: str,
        user_email: str,
        removed_by: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Remove an owner from a concept."""
        existing = self.get_concept(concept_iri)
        if not existing:
            return None
        
        collection_iri = existing.get("source_context")
        if not collection_iri:
            raise ValueError("Cannot determine collection for concept")
        
        # Find the ownership IRI
        sanitized_email = _sanitize_context_name(user_email.replace("@", "_at_"))
        ownership_iri = f"{concept_iri}/owner/{sanitized_email}"
        
        # Remove from database
        rdf_triples_repo.remove_by_subject(self._db, ownership_iri, collection_iri)
        # Remove the specific hasOwner triple linking concept to this ownership
        rdf_triples_repo.remove_triple(
            self._db, concept_iri, str(ONTOS.hasOwner), ownership_iri, collection_iri
        )
        
        # Remove from in-memory graph
        coll_context = self._graph.get_context(URIRef(collection_iri))
        ownership_uri = URIRef(ownership_iri)
        concept_uri = URIRef(concept_iri)
        
        for triple in list(coll_context.triples((ownership_uri, None, None))):
            coll_context.remove(triple)
        coll_context.remove((concept_uri, ONTOS.hasOwner, ownership_uri))
        
        self._db.commit()
        self._invalidate_cache()
        
        return self.get_concept(concept_iri)

    # ========================================================================
    # LIFECYCLE STATUS TRANSITIONS
    # ========================================================================

    def update_concept_status(
        self,
        concept_iri: str,
        new_status: str,
        updated_by: Optional[str] = None,
        review_request_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update the status of a concept with validation.
        
        Valid transitions:
        - draft -> under_review (requires reviewers)
        - under_review -> approved | draft (reviewer action)
        - approved -> published (admin action)
        - published -> certified | deprecated
        - certified -> deprecated | archived
        - deprecated -> archived
        """
        from datetime import datetime
        
        VALID_TRANSITIONS = {
            "draft": ["under_review"],
            "under_review": ["approved", "draft"],  # draft = changes requested
            "approved": ["published"],
            "published": ["certified", "deprecated"],
            "certified": ["deprecated", "archived"],
            "deprecated": ["archived"],
            "archived": [],
        }
        
        existing = self.get_concept(concept_iri)
        if not existing:
            return None
        
        collection_iri = existing.get("source_context")
        current_status = existing.get("status") or "draft"
        
        # Validate transition
        allowed = VALID_TRANSITIONS.get(current_status, [])
        if new_status not in allowed:
            raise ValueError(f"Invalid status transition: {current_status} -> {new_status}. Allowed: {allowed}")

        # Reference-count gate (P0-6): a still-referenced concept must NOT be
        # retired to a terminal state via the raw status path — that bypasses
        # the retire gate / deprecate-with-successors flow. Deprecating a
        # referenced concept must go through deprecate_concept (which records
        # successors); retiring must go through retire_concept (0 refs). So
        # refuse deprecated/archived here while references remain.
        if new_status in ("deprecated", "archived"):
            count = self.reference_count(concept_iri)
            if count > 0:
                raise ReferenceCountError(
                    f"Cannot move concept to '{new_status}' while referenced by "
                    f"{count} place(s). Deprecate with successors, or remap the "
                    f"references first.",
                    count=count,
                )

        concept_uri = URIRef(concept_iri)
        coll_context = self._graph.get_context(URIRef(collection_iri))
        now = datetime.utcnow().isoformat() + "Z"
        
        # Update status
        rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.status), collection_iri)
        rdf_triples_repo.add_triple(
            self._db, concept_iri, str(ONTOS.status), new_status,
            False, None, None, collection_iri, "concept", concept_iri, updated_by
        )
        coll_context.remove((concept_uri, ONTOS.status, None))
        coll_context.add((concept_uri, ONTOS.status, Literal(new_status)))
        
        # Update timestamp
        rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.updatedAt), collection_iri)
        rdf_triples_repo.add_triple(
            self._db, concept_iri, str(ONTOS.updatedAt), now,
            False, None, None, collection_iri, "concept", concept_iri, updated_by
        )
        coll_context.remove((concept_uri, ONTOS.updatedAt, None))
        coll_context.add((concept_uri, ONTOS.updatedAt, Literal(now, datatype=XSD.dateTime)))
        
        # Handle status-specific fields
        if new_status == "under_review" and review_request_id:
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.reviewRequestId), collection_iri)
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(ONTOS.reviewRequestId), review_request_id,
                False, None, None, collection_iri, "concept", concept_iri, updated_by
            )
            coll_context.remove((concept_uri, ONTOS.reviewRequestId, None))
            coll_context.add((concept_uri, ONTOS.reviewRequestId, Literal(review_request_id)))
        
        if new_status == "published" and updated_by:
            user_uri = f"urn:user:{updated_by}" if not updated_by.startswith("urn:") else updated_by
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.publishedAt), collection_iri)
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.publishedBy), collection_iri)
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(ONTOS.publishedAt), now,
                False, None, None, collection_iri, "concept", concept_iri, updated_by
            )
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(ONTOS.publishedBy), user_uri,
                True, None, None, collection_iri, "concept", concept_iri, updated_by
            )
            coll_context.remove((concept_uri, ONTOS.publishedAt, None))
            coll_context.remove((concept_uri, ONTOS.publishedBy, None))
            coll_context.add((concept_uri, ONTOS.publishedAt, Literal(now, datatype=XSD.dateTime)))
            coll_context.add((concept_uri, ONTOS.publishedBy, URIRef(user_uri)))
        
        if new_status == "certified" and updated_by:
            from datetime import timedelta
            user_uri = f"urn:user:{updated_by}" if not updated_by.startswith("urn:") else updated_by
            expires = (datetime.utcnow() + timedelta(days=365)).isoformat() + "Z"
            
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.certifiedAt), collection_iri)
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.certifiedBy), collection_iri)
            rdf_triples_repo.remove_by_subject_predicate(self._db, concept_iri, str(ONTOS.certificationExpiresAt), collection_iri)
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(ONTOS.certifiedAt), now,
                False, None, None, collection_iri, "concept", concept_iri, updated_by
            )
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(ONTOS.certifiedBy), user_uri,
                True, None, None, collection_iri, "concept", concept_iri, updated_by
            )
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(ONTOS.certificationExpiresAt), expires,
                False, None, None, collection_iri, "concept", concept_iri, updated_by
            )
            coll_context.remove((concept_uri, ONTOS.certifiedAt, None))
            coll_context.remove((concept_uri, ONTOS.certifiedBy, None))
            coll_context.remove((concept_uri, ONTOS.certificationExpiresAt, None))
            coll_context.add((concept_uri, ONTOS.certifiedAt, Literal(now, datatype=XSD.dateTime)))
            coll_context.add((concept_uri, ONTOS.certifiedBy, URIRef(user_uri)))
            coll_context.add((concept_uri, ONTOS.certificationExpiresAt, Literal(expires, datatype=XSD.dateTime)))

        # Ownership invariant: the status/timestamp/publishedAt rows added above
        # go through add_triple WITHOUT a concept_version_id, so they are born
        # NULL-owned. Re-stamp ONLY those freshly-added NULL-owned rows to the
        # current version before the commit (mirrors create_concept /
        # update_concept) so a versioned concept never leaks NULL-owned payload
        # rows out of list_current. only_null_owned=True is CRITICAL here: after
        # a version publish the PRIOR version's frozen rows also live in this
        # context; re-stamping them onto the current version would destroy the
        # snapshot AND collide with the current version's identical rows
        # (IntegrityError -> the 500 the user hit when moving a concept to
        # Publish after it had already been versioned).
        from src.repositories.concept_versions_repository import concept_versions_repo
        current_cv = concept_versions_repo.get_current(self._db, concept_iri)
        if current_cv is not None:
            rdf_triples_repo.reassign_subject_to_concept_version(
                self._db, concept_iri, current_cv.id, context_name=collection_iri,
                only_null_owned=True,
            )

        self._db.commit()
        self._invalidate_cache()

        return self.get_concept(concept_iri)

    # ------------------------------------------------------------------ #
    # Concept review PING-PONG loop (P2)                                  #
    # ------------------------------------------------------------------ #
    # The concept IRI is stored on a ``DataAssetReview`` (AssetType
    # KNOWLEDGE_CONCEPT) using a scheme-prefixed FQN, mirroring the existing
    # ``mdm://`` / ``term-mapping://`` conventions so ``_determine_asset_type``
    # resolves the type deterministically and the reviewer-decision callback can
    # read the concept IRI straight back off the reviewed asset.
    CONCEPT_REVIEW_FQN_PREFIX = "knowledge-concept://"

    @classmethod
    def concept_review_fqn(cls, concept_iri: str) -> str:
        """Wrap a concept IRI as the reviewed-asset FQN stored on the review."""
        return f"{cls.CONCEPT_REVIEW_FQN_PREFIX}{concept_iri}"

    @classmethod
    def concept_iri_from_review_fqn(cls, asset_fqn: str) -> Optional[str]:
        """Recover the concept IRI from a reviewed-asset FQN (or None)."""
        if asset_fqn and asset_fqn.startswith(cls.CONCEPT_REVIEW_FQN_PREFIX):
            return asset_fqn[len(cls.CONCEPT_REVIEW_FQN_PREFIX):]
        return None

    def _compute_review_diff(self, concept_iri: str, current: Dict[str, Any]) -> Dict[str, Any]:
        """Field-level diff of the proposed concept vs its last frozen version.

        Compares the live (proposed) label / skos:definition / skos:broader
        against the highest non-current concept_version snapshot. When there is
        no prior version the diff is reported as ``initial``. Best-effort: any
        failure degrades to ``initial`` rather than blocking the submit.
        """
        try:
            from src.repositories.concept_versions_repository import concept_versions_repo
            versions = concept_versions_repo.list_versions(self._db, concept_iri)
            prior = [v for v in versions if not v.is_current]
            if not prior:
                return {"kind": "initial"}
            snap = max(prior, key=lambda v: v.version)
            old = self._concept_fields_from_version(snap.id)
            proposed = {
                "label": current.get("label"),
                "definition": current.get("comment"),
                "broader": sorted(current.get("parent_concepts") or []),
            }
            changed: Dict[str, Any] = {}
            for field in ("label", "definition", "broader"):
                if old.get(field) != proposed.get(field):
                    changed[field] = {"old": old.get(field), "new": proposed.get(field)}
            return {"kind": "update", "from_version": snap.version, "changed": changed}
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(f"Review diff computation failed for {concept_iri}: {e}")
            return {"kind": "initial"}

    def _concept_fields_from_version(self, concept_version_id) -> Dict[str, Any]:
        """Read label/definition/broader off a frozen concept-version snapshot."""
        rows = rdf_triples_repo.list_by_concept_version(self._db, concept_version_id)
        label = definition = None
        broader: List[str] = []
        for r in rows:
            if r.predicate_uri == str(SKOS.prefLabel):
                label = r.object_value
            elif r.predicate_uri == str(RDFS.label) and label is None:
                label = r.object_value
            elif r.predicate_uri == str(SKOS.definition):
                definition = r.object_value
            elif r.predicate_uri == str(RDFS.comment) and definition is None:
                definition = r.object_value
            elif (
                r.predicate_uri in _PARENT_PREDICATE_STRS
                and r.object_is_uri
                and not self._is_skolemized_bnode(r.object_value)
                and not _is_vocab_iri(r.object_value)
                and r.object_value not in broader
            ):
                broader.append(r.object_value)
        return {"label": label, "definition": definition, "broader": sorted(broader)}

    def _set_concept_annotation(
        self, concept_iri: str, predicate, value: Optional[str], updated_by: Optional[str] = None
    ) -> None:
        """Replace (or clear when value is None) a literal annotation on a concept.

        Used for the ping-pong bookkeeping annotations (``reviewComment`` /
        ``reviewDecision``) that must be visible to the owner without minting a
        new version. Commits its own change.
        """
        existing = self.get_concept(concept_iri)
        if not existing:
            return
        collection_iri = existing.get("source_context")
        if not collection_iri:
            return
        concept_uri = URIRef(concept_iri)
        coll_context = self._graph.get_context(URIRef(collection_iri))
        rdf_triples_repo.remove_by_subject_predicate(
            self._db, concept_iri, str(predicate), collection_iri
        )
        coll_context.remove((concept_uri, predicate, None))
        if value is not None:
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(predicate), value,
                False, None, None, collection_iri, "concept", concept_iri, updated_by,
            )
            coll_context.add((concept_uri, predicate, Literal(value)))
        # Keep the ownership invariant: freshly-added NULL-owned rows get
        # re-stamped onto the current version (mirrors update_concept_status).
        from src.repositories.concept_versions_repository import concept_versions_repo
        current_cv = concept_versions_repo.get_current(self._db, concept_iri)
        if current_cv is not None:
            rdf_triples_repo.reassign_subject_to_concept_version(
                self._db, concept_iri, current_cv.id, context_name=collection_iri,
                only_null_owned=True,
            )
        self._db.commit()
        self._invalidate_cache()

    def preview_submit_for_review(self, concept_iri: str) -> Dict[str, Any]:
        """Report whether submitting a draft for review would be GOVERNED.

        Read-only counterpart to ``submit_concept_for_review``: it runs ONLY
        the workflow MATCHING path (never fires/executes anything, opens no
        review, changes no status) so the submit dialog can tell the user in
        advance whether an approval workflow will gate the transition.

        Mirrors the trigger args ``submit_concept_for_review`` uses:
        ``on_request_status_change`` for ``EntityType.ONTOLOGY_CONCEPT``,
        draft -> under_review, no scope. Any registry failure degrades to
        ungoverned so the dialog never breaks.

        Returns ``{governed, workflow_names, workflow_count}``.
        """
        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")

        try:
            from src.common.workflow_triggers import get_trigger_registry
            from src.models.process_workflows import TriggerType, EntityType

            registry = get_trigger_registry(self._db)
            workflows_manager = registry._get_workflows_manager()
            matching = workflows_manager.get_workflows_for_trigger(
                trigger_type=TriggerType.ON_REQUEST_STATUS_CHANGE,
                entity_type=EntityType.ONTOLOGY_CONCEPT,
                scope_type=None,
                scope_id=None,
                from_status="draft",
                to_status="under_review",
            )
            return {
                "governed": bool(matching),
                "workflow_names": [w.name for w in matching],
                "workflow_count": len(matching),
            }
        except Exception as e:
            logger.warning(
                f"preview_submit_for_review lookup failed for {concept_iri}: {e}"
            )
            return {"governed": False, "workflow_names": [], "workflow_count": 0}

    def is_concept_author(
        self,
        concept_iri: str,
        user_email: Optional[str],
        concept: Optional[Dict[str, Any]] = None,
        username: Optional[str] = None,
    ) -> bool:
        """Whether ``user_email`` authored this concept, so may request its review without write access (#1783).

        The concept's Business Owners (the Owners panel, ``business_term``) are
        its authors; a concept without any is authored by its creator.
        ``concept`` is the concept already loaded by the caller (only its
        ``created_by`` is read); without it the concept is loaded here.
        Owner and creator identifiers match the caller's email or ``username``,
        trimmed, any case, without a ``user:`` / ``urn:user:`` prefix.
        Read-only: changes nothing.
        """
        from src.db_models.business_owners import BusinessOwnerDb

        from src.common.principal_match import identity_keys, principal_key

        me = identity_keys(user_email, username)
        if not me:
            return False
        existing = concept if concept is not None else self.get_concept(concept_iri)
        if not existing:
            return False
        owners = {
            owner
            for (email,) in self._db.query(BusinessOwnerDb.user_email).filter(
                BusinessOwnerDb.object_type == "business_term",
                BusinessOwnerDb.object_id == concept_iri,
                BusinessOwnerDb.is_active.is_(True),
            ).all()
            if (owner := principal_key(email))
        }
        if owners:
            return bool(owners & me)
        creator = principal_key(existing.get("created_by"))
        return bool(creator) and creator in me

    def submit_concept_for_review(
        self,
        concept_iri: str,
        reviewer_email: Optional[str],
        submitted_by: str,
        notes: Optional[str] = None,
        reset_mode: str = "reset_all",
    ) -> Dict[str, Any]:
        """Submit a draft concept for review (P2 ping-pong entry point).

        Behaviour:
          * Guards status == 'draft'.
          * Computes a field-level diff vs the last frozen version plus the
            concept's reference_count into a ``review_context`` dict.
          * Fires ``on_request_status_change`` (draft -> under_review) for
            ``EntityType.ONTOLOGY_CONCEPT``. If ANY workflow executes, the
            submission is GOVERNED (an approval gates the exit); if none match,
            it is UNGOVERNED (opt-in governance — plain status flip).
          * When a ``DataAssetReviewManager`` is reachable AND a reviewer is
            supplied, creates a ``DataAssetReview`` (AssetType KNOWLEDGE_CONCEPT)
            carrying the concept IRI, and stashes ``review_request_id`` on the
            concept. Ungoverned/no-reviewer submits stay zero-friction: they
            still transition to under_review, just without a backing review.

        Returns ``{concept, review_request_id, governed}``.
        """
        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")

        status = existing.get("status") or "draft"
        if status != "draft":
            raise ValueError(
                f"Can only submit draft concepts for review. Current status: {status}"
            )

        label = existing.get("label") or concept_iri

        # 1. Diff + reference-count context for the workflow/review payload.
        review_context: Dict[str, Any] = {
            "concept_iri": concept_iri,
            "label": label,
            "reference_count": self.reference_count(concept_iri),
            "diff": self._compute_review_diff(concept_iri, existing),
            "reviewer_email": reviewer_email,
            "reset_approvals_on_resubmit": reset_mode or "reset_all",
        }
        # surfaced in the approver notification payload (definition/type/scheme) so the reviewer sees what they're approving
        _definition = existing.get("comment") or existing.get("definition")  # concept detail model uses `comment` for the definition; include both fallbacks
        if _definition:
            review_context["definition"] = _definition
        if existing.get("concept_type"):
            review_context["concept_type"] = existing.get("concept_type")
        if existing.get("source_context"):
            review_context["source_context"] = existing.get("source_context")
            # Readable (possibly renamed) scheme name for the approver; the key
            # alone is often a file name. Best-effort: never blocks the submit.
            # get_concept may return the full graph IRI ("urn:glossary:x"), so
            # normalize through the same extractor that keys the label map.
            try:
                _sc = existing.get("source_context")
                _labels = self._scheme_labels_by_source_key()
                _source_label = _labels.get(self._extract_source_context(_sc) or _sc)
                if _source_label:
                    review_context["source_label"] = _source_label
            except Exception as e:
                logger.warning(f"Could not resolve scheme label for {concept_iri}: {e}")

        # 2. Fire the governance trigger. Governed iff a workflow executed.
        governed = False
        try:
            from src.common.workflow_triggers import get_trigger_registry
            from src.models.process_workflows import EntityType

            registry = get_trigger_registry(self._db)
            executions = registry.on_request_status_change(
                entity_type=EntityType.ONTOLOGY_CONCEPT,
                entity_id=concept_iri,
                from_status="draft",
                to_status="under_review",
                entity_name=label,
                entity_data=review_context,
                user_email=submitted_by,
                blocking=True,
            )
            governed = bool(executions)
        except Exception as e:
            # A trigger-registry failure must not sink an otherwise valid submit
            # (ungoverned path stays zero-friction).
            logger.warning(f"on_request_status_change trigger failed for {concept_iri}: {e}")

        # 3. Create the backing DataAssetReview when a review manager + reviewer
        #    are available. This is the sanctioned reuse of the review system.
        #    Skipped when governed: the concept workflow already routes the
        #    approval to the reviewer, and a DataAssetReview would fire a second,
        #    parallel approval (default 'Data Asset Review Request' -> DataSteward).
        review_request_id: Optional[str] = None
        review_mgr = get_app_state_manager("data_asset_review_manager")
        if review_mgr is not None and reviewer_email and not governed:
            try:
                from src.models.data_asset_reviews import DataAssetReviewRequestCreate

                # reset_approvals_on_resubmit is stashed on the review notes as a
                # machine-readable marker (no schema column exists — see the P2
                # follow-up TODO). Default 'reset_all' is fully implemented;
                # 'only_changer' is treated as reset_all until a column lands.
                effective_mode = reset_mode if reset_mode in ("reset_all", "only_changer") else "reset_all"
                stashed_notes = self._encode_reset_mode_in_notes(notes, effective_mode)
                req = DataAssetReviewRequestCreate(
                    requester_email=submitted_by,
                    reviewer_email=reviewer_email,
                    asset_fqns=[self.concept_review_fqn(concept_iri)],
                    title=f"Concept review: {label}",
                    notes=stashed_notes,
                )
                created = review_mgr.create_review_request(req, db=self._db)
                review_request_id = created.id
            except Exception as e:
                # Failing to open the review must not block the transition; log
                # and continue (the concept still moves to under_review).
                logger.error(
                    f"Failed to create DataAssetReview for concept {concept_iri}: {e}",
                    exc_info=True,
                )

        # 4. Clear any stale review comment from a prior ping-pong iteration.
        self._set_concept_annotation(concept_iri, ONTOS.reviewComment, None, submitted_by)

        # 5. ALWAYS transition draft -> under_review (governed or not).
        updated = self.update_concept_status(
            concept_iri=concept_iri,
            new_status="under_review",
            updated_by=submitted_by,
            review_request_id=review_request_id,
        )

        return {
            "concept": updated,
            "review_request_id": review_request_id,
            "governed": governed,
        }

    @staticmethod
    def _encode_reset_mode_in_notes(notes: Optional[str], mode: str) -> Optional[str]:
        """Append a machine-readable reset-mode marker to the review notes.

        There is no dedicated column for ``reset_approvals_on_resubmit`` (no
        migration in this task), so the mode is stashed as a trailing marker line
        on the review's ``notes`` field. ``_decode_reset_mode_from_notes`` reads
        it back.
        """
        marker = f"[reset_approvals_on_resubmit={mode}]"
        base = (notes or "").rstrip()
        return f"{base}\n{marker}".strip() if base else marker

    @staticmethod
    def _decode_reset_mode_from_notes(notes: Optional[str]) -> str:
        """Recover the reset mode from stashed notes; unknown -> reset_all."""
        import re
        if not notes:
            return "reset_all"
        m = re.search(r"\[reset_approvals_on_resubmit=(reset_all|only_changer)\]", notes)
        return m.group(1) if m else "reset_all"

    def withdraw_concept_review(
        self, concept_iri: str, withdrawn_by: str
    ) -> Dict[str, Any]:
        """Owner-initiated withdrawal: under_review -> draft, cancel the review.

        Guards status == 'under_review'. Cancels the linked DataAssetReview
        (ReviewRequestStatus.CANCELLED — which does NOT drive the concept
        callback) and clears ``ONTOS.reviewRequestId``. Notifies nothing beyond
        a log.
        """
        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")
        status = existing.get("status") or "draft"
        if status != "under_review":
            raise ValueError(
                f"Can only withdraw a concept that is under review. Current status: {status}"
            )

        review_request_id = existing.get("review_request_id")

        # Cancel the backing review first (CANCELLED is terminal + non-reflecting).
        if review_request_id:
            review_mgr = get_app_state_manager("data_asset_review_manager")
            if review_mgr is not None:
                try:
                    from src.models.data_asset_reviews import (
                        DataAssetReviewRequestUpdateStatus,
                        ReviewRequestStatus,
                    )
                    review_mgr.update_review_request_status(
                        review_request_id,
                        DataAssetReviewRequestUpdateStatus(
                            status=ReviewRequestStatus.CANCELLED,
                            notes="Withdrawn by owner",
                        ),
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to cancel review {review_request_id} on withdraw: {e}"
                    )

        # under_review -> draft
        updated = self.update_concept_status(
            concept_iri=concept_iri,
            new_status="draft",
            updated_by=withdrawn_by,
        )

        # Clear the review linkage + any pending comment.
        self._set_concept_annotation(concept_iri, ONTOS.reviewRequestId, None, withdrawn_by)
        self._set_concept_annotation(concept_iri, ONTOS.reviewComment, None, withdrawn_by)

        logger.info(f"Concept {concept_iri} review withdrawn by {withdrawn_by}")
        return {"concept": self.get_concept(concept_iri), "review_request_id": None}

    def apply_review_decision(
        self,
        concept_iri: str,
        decision: str,
        decided_by: Optional[str] = None,
        comments: Optional[str] = None,
        reset_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Reflect a reviewer decision onto the concept (send-back hook).

        Called from ``DataAssetReviewManager.update_review_request_status`` when a
        KNOWLEDGE_CONCEPT review reaches a terminal reviewer status.

          * ``approved``          -> under_review -> approved.
          * ``changes_requested`` -> under_review -> draft, carrying reviewer
            comments onto ``ONTOS.reviewComment`` for the owner.
          * ``denied``            -> under_review -> draft, flagged terminal-deny
            via ``ONTOS.reviewDecision`` (no hard delete).

        Idempotent-ish: if the concept is already in the decision's target state
        the call is a no-op; an otherwise illegal current status raises
        ``ValueError``.
        """
        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")
        current_status = existing.get("status") or "draft"

        if decision == "approved":
            if current_status == "approved":
                return {"concept": existing, "decision": decision}
            if current_status != "under_review":
                raise ValueError(
                    f"Cannot approve concept in status '{current_status}'"
                )
            updated = self.update_concept_status(
                concept_iri=concept_iri, new_status="approved", updated_by=decided_by
            )
            logger.info(f"Concept {concept_iri} approved by {decided_by}")
            self.record_review_decision_comment(
                concept_iri, decision, decided_by, comments
            )
            return {"concept": updated, "decision": decision}

        if decision in ("changes_requested", "denied"):
            already_sent_back = current_status == "draft"
            if already_sent_back:
                # Already sent back (idempotent) — still record the annotations.
                updated = existing
            elif current_status != "under_review":
                raise ValueError(
                    f"Cannot send back concept in status '{current_status}'"
                )
            else:
                updated = self.update_concept_status(
                    concept_iri=concept_iri, new_status="draft", updated_by=decided_by
                )
            if comments:
                self._set_concept_annotation(
                    concept_iri, ONTOS.reviewComment, comments, decided_by
                )
            self._set_concept_annotation(
                concept_iri, ONTOS.reviewDecision, decision, decided_by
            )
            logger.info(
                f"Concept {concept_iri} sent back to draft ({decision}) by {decided_by}"
            )
            # Idempotent repeat (already draft): only record a comment when the
            # reviewer actually said something new, so a duplicate reflection
            # (workflow + review callback) doesn't post a second bare decision.
            if not already_sent_back or comments:
                self.record_review_decision_comment(
                    concept_iri, decision, decided_by, comments
                )
            return {"concept": self.get_concept(concept_iri), "decision": decision}

        raise ValueError(f"Unknown review decision: {decision}")

    # Human prefix for each reviewer decision when mirrored into the entity
    # comment timeline.
    _REVIEW_DECISION_COMMENT_PREFIX = {
        "approved": "Approved",
        "changes_requested": "Changes requested",
        "denied": "Rejected",
    }

    def record_review_decision_comment(
        self,
        concept_iri: str,
        decision: str,
        decided_by: Optional[str] = None,
        comments: Optional[str] = None,
    ) -> None:
        """Mirror a reviewer decision into the concept's comment timeline.

        Writes an entity comment (same CommentsManager the data-product
        CommentSidebar reads) keyed ``entity_type='ontology_concept'``,
        ``entity_id=<concept IRI>``, authored by the reviewer. Text is
        ``"<Decision>: <comment>"`` or just ``"<Decision>"`` without a comment.

        Best-effort: a failure here is logged and swallowed so it never fails
        the review decision itself (the status change is already committed).
        """
        prefix = self._REVIEW_DECISION_COMMENT_PREFIX.get(decision)
        if not prefix:
            return
        note = (comments or "").strip()
        text = f"{prefix}: {note}" if note else prefix
        try:
            from src.controller.comments_manager import CommentsManager
            from src.models.comments import CommentCreate
            from src.models.process_workflows import EntityType

            CommentsManager().create_comment(
                self._db,
                data=CommentCreate(
                    entity_id=concept_iri,
                    entity_type=EntityType.ONTOLOGY_CONCEPT.value,
                    comment=text,
                ),
                user_email=decided_by or "system",
                # System-recorded on the reviewer's behalf: global (no project),
                # which create_comment only allows for admins.
                is_admin=True,
            )
        except Exception as e:
            logger.warning(
                f"Failed to record review-decision comment on concept "
                f"{concept_iri} ({decision}): {e}"
            )
            try:
                self._db.rollback()
            except Exception:
                pass

    # ========================================================================
    # COLLECTION EXPORT
    # ========================================================================

    def export_collection_as_turtle(self, collection_iri: str) -> str:
        """Export a collection's concepts as Turtle format.
        
        Returns the serialized RDF graph for the collection.
        """
        collection = self.get_collection(collection_iri)
        if not collection:
            raise ValueError(f"Collection not found: {collection_iri}")
        
        # Get the context for this collection
        try:
            coll_context = self._graph.get_context(URIRef(collection_iri))
            return coll_context.serialize(format='turtle')
        except Exception as e:
            logger.error(f"Failed to export collection: {e}")
            raise ValueError(f"Failed to export collection: {e}")

    def export_collection_as_rdfxml(self, collection_iri: str) -> str:
        """Export a collection's concepts as RDF/XML format.
        
        Returns the serialized RDF graph for the collection.
        """
        collection = self.get_collection(collection_iri)
        if not collection:
            raise ValueError(f"Collection not found: {collection_iri}")
        
        try:
            coll_context = self._graph.get_context(URIRef(collection_iri))
            return coll_context.serialize(format='xml')
        except Exception as e:
            logger.error(f"Failed to export collection: {e}")
            raise ValueError(f"Failed to export collection: {e}")

    def _detect_cross_scheme_iri_conflicts(
        self, incoming_graph, target_context: str
    ) -> List[tuple]:
        """Find incoming concept IRIs that already live in a DIFFERENT scheme.

        An IRI denotes ONE concept globally (the concept_version table keys
        is_current per IRI across all schemes). So the same subject IRI asserted
        into two different collections is not two concepts — it is one identity
        forked into two contexts with potentially divergent status. We refuse it
        at import time. Re-importing an IRI that already lives in THIS target
        context is legitimate (that is versioning) and is NOT a conflict.

        Returns a list of ``(iri, other_context)`` pairs, one per conflicting
        typed subject found in another non-empty context.
        """
        # Concept-identity types: only typed subjects carry a governed concept
        # identity, so only they can collide across schemes.
        _conflict_types = {
            SKOS.Concept, OWL.Class, RDFS.Class,
            OWL.ObjectProperty, OWL.DatatypeProperty, OWL.AnnotationProperty,
        }
        typed_subjects = {
            s for s, _, o in incoming_graph.triples((None, RDF.type, None))
            if o in _conflict_types and isinstance(s, URIRef)
        }

        conflicts: List[tuple] = []
        for subj in typed_subjects:
            subject_uri = str(subj)
            existing_rows = rdf_triples_repo.list_by_subject(self._db, subject_uri)
            other_contexts = {
                row.context_name
                for row in existing_rows
                # The alignment links of a concept live in an internal context of their own
                # (#2189): they are not a second scheme holding the concept. The other internal
                # contexts hold entity or collection subjects, never a typed concept.
                if row.context_name
                and row.context_name != target_context
                and row.context_name != CONCEPT_ALIGNMENT_CONTEXT
            }
            for other in sorted(other_contexts):
                conflicts.append((subject_uri, other))
        return conflicts

    def _raise_on_cross_scheme_conflict(
        self, incoming_graph, target_context: str
    ) -> None:
        """Raise ValueError (-> HTTP 400) if the import forks an IRI into a new scheme."""
        conflicts = self._detect_cross_scheme_iri_conflicts(incoming_graph, target_context)
        if not conflicts:
            return
        shown = conflicts[:5]
        detail = "; ".join(f"{iri} (already in {ctx})" for iri, ctx in shown)
        remaining = len(conflicts) - len(shown)
        if remaining > 0:
            detail += f"; and {remaining} more"
        raise ValueError(
            f"Import blocked: {len(conflicts)} concept IRI(s) already exist in "
            f"another scheme and an IRI identifies one concept globally. Give the "
            f"new concept a distinct IRI (e.g. a different namespace) or remove it, "
            f"then re-import. Conflicts: {detail}"
        )

    # A cross-scheme conflict is not always a dead-end: the same IRI + a new
    # definition can be a legitimate versioned UPDATE of the concept where it
    # already lives (an IRI denotes one concept globally). ``conflict_mode``
    # turns the block into a CHOICE:
    #   'block'  -> raise (default; preserves today's behavior).
    #   'skip'   -> import only the non-conflicting subjects into the target;
    #               leave conflicting IRIs owned by their existing scheme.
    #   'update' -> do NOT create conflicting IRIs in the target; instead apply
    #               the file's field values to each concept IN ITS EXISTING
    #               (home) scheme as a normal versioned update.
    _CONFLICT_MODES = ("block", "skip", "update")

    # Marker triple stashed on a preview so ``confirm``/apply can recover the
    # chosen mode without a schema migration (survives round-trip through the
    # serialized stash content).
    _CONFLICT_MODE_MARKER_SUBJECT = "urn:ontos:import#conflict-mode"

    def _normalize_conflict_mode(self, conflict_mode: Optional[str]) -> str:
        mode = (conflict_mode or "block").strip().lower()
        if mode not in self._CONFLICT_MODES:
            raise ValueError(
                f"Invalid conflict_mode '{conflict_mode}'. "
                f"Expected one of {self._CONFLICT_MODES}."
            )
        return mode

    @staticmethod
    def _strip_subjects_from_graph(graph, subject_iris) -> None:
        """Remove every triple whose subject is one of ``subject_iris`` (in-place)."""
        for iri in subject_iris:
            subj = URIRef(iri)
            for triple in list(graph.triples((subj, None, None))):
                graph.remove(triple)

    def _apply_cross_scheme_updates(
        self, full_graph, conflict_iris, actor: Optional[str]
    ) -> None:
        """Apply the incoming file's field values to each conflicting concept IN
        ITS EXISTING (home) scheme as a versioned update (the 'update' mode).

        Reuses the SAME field extraction the re-upload diff engine uses
        (``_extract_changes``) and the SAME versioning primitive
        (``publish_concept_version``), so 'update' produces the same field set as
        a normal MODIFIED bucket. Never forks the IRI into the target scheme.

        NO transaction management here — the CALLER wraps this in an atomic block
        (neutralized inner commits + one real commit) so a failure never
        half-applies. ``full_graph`` must still contain the conflicting subjects'
        triples (i.e. call this BEFORE stripping them from the target import).
        """
        from src.controller.concept_diff import _extract_changes

        for iri in conflict_iris:
            existing = self.get_concept(iri)
            if not existing:
                # No resolvable home concept (shouldn't happen — it was a
                # conflict); skip rather than fork it into the target.
                continue
            home_context = existing.get("source_context")
            self._ensure_concept_version_v1(iri, home_context, actor)
            self.publish_concept_version(
                iri,
                changes=_extract_changes(full_graph, iri),
                published_by=actor,
                bypass_editable_gate=True,
            )

    def _stamp_conflict_mode_marker(self, graph, conflict_mode: str) -> None:
        """Embed the chosen conflict_mode as a marker triple in a preview graph.

        The marker subject carries no concept rdf:type, so ``compute_concept_diff``
        ignores it and it is never imported as a concept. It only survives the
        stash round-trip so ``confirm``/apply can recover the mode migration-free.
        """
        graph.set((
            URIRef(self._CONFLICT_MODE_MARKER_SUBJECT),
            ONTOS.conflictMode,
            Literal(conflict_mode),
        ))

    def _read_conflict_mode_marker(self, graph) -> Optional[str]:
        val = graph.value(
            URIRef(self._CONFLICT_MODE_MARKER_SUBJECT), ONTOS.conflictMode
        )
        return str(val) if val is not None else None

    def detect_import_conflicts(
        self, collection_iri: str, content: str, format: str = "turtle"
    ) -> List[Dict[str, Any]]:
        """Detect cross-scheme IRI conflicts for a would-be import (a PRE-CHECK).

        Parses ``content`` and returns the list of typed subject IRIs that already
        live in ANOTHER scheme, so the UI can render the block/skip/update choice
        BEFORE importing rather than discovering the conflict via a failed import.

        Returns one dict per conflict::

            {"iri": <conflicting IRI>,
             "existing_context": <the OTHER scheme's context>,
             "existing_label": <friendly scheme label, or None if unresolved>}

        Empty list = no conflicts (import is safe in any mode).
        """
        graph = Graph()
        rdf_format = "turtle" if format.lower() in ("ttl", "turtle") else "xml"
        parse_input = clean_truncated_turtle(content) if rdf_format == "turtle" else content
        try:
            graph.parse(data=parse_input, format=rdf_format)
        except Exception as e:
            raise ValueError(f"Invalid {rdf_format} content: {e}")

        conflicts = self._detect_cross_scheme_iri_conflicts(graph, collection_iri)
        if not conflicts:
            return []

        # Resolve friendly scheme labels once (best-effort; None if unresolvable).
        try:
            labels = {c["iri"]: c.get("label") for c in self.get_collections()}
        except Exception:
            labels = {}

        def _concept_label(iri: str) -> str:
            """The CONFLICTING CONCEPT's own human label (NOT the scheme).

            Best-effort: try the concept's stored label; on any failure or empty
            value fall back to the IRI's last path segment so a lookup failure
            never breaks the conflict list.
            """
            try:
                concept = self.get_concept(iri)
                lbl = (concept or {}).get("label")
                if lbl:
                    return lbl
            except Exception:
                pass
            return iri.split("#")[-1].split("/")[-1]

        return [
            {
                "iri": iri,
                "label": _concept_label(iri),
                "existing_context": ctx,
                "existing_label": labels.get(ctx),
            }
            for iri, ctx in conflicts
        ]

    def import_rdf_to_collection(
        self,
        collection_iri: str,
        content: str,
        format: str = "turtle",
        imported_by: Optional[str] = None,
        default_status: Optional[str] = None,
        source_filename: Optional[str] = None,
        conflict_mode: str = "block",
    ) -> int:
        """Import RDF content into an existing collection.

        Parses the RDF and adds triples to the collection's context.
        Returns the number of triples imported.

        conflict_mode: how to handle incoming subject IRIs that already live in
            ANOTHER scheme (one IRI == one concept globally):
              - 'block'  (default): raise ValueError as today (dead-end preserved).
              - 'skip'   : strip the conflicting subjects; import only the rest.
              - 'update' : strip the conflicting subjects from the target import,
                           then apply the file's field values to each conflicting
                           concept IN ITS EXISTING scheme as a versioned update
                           (publish_concept_version), never forking it here.

        default_status: when set (e.g. "draft"), every typed subject (a
            skos:Concept / owl:Class / rdfs:Class) that does NOT already carry an
            ontos:status is stamped with that status before import. Used by the
            LLM generator save path so machine-drafted concepts land as Draft and
            flow through review, mirroring manual authoring (create_concept). Left
            None for verbatim imports (e.g. uploading a curated ontology file),
            which keep whatever status the source declares.
        """
        collection = self.get_collection(collection_iri)
        if not collection:
            raise ValueError(f"Collection not found: {collection_iri}")
        if not collection.get("is_editable"):
            raise ValueError(f"Collection is not editable: {collection_iri}")

        # Parse the content. LLM-generated Turtle is often truncated mid-statement,
        # which crashes rdflib's notation3 parser with an IndexError. Apply the
        # shared cleanup heuristic before parsing and translate parse failures
        # into ValueError so the route returns a 400 instead of a 500.
        temp_graph = Graph()
        rdf_format = "turtle" if format.lower() in ("ttl", "turtle") else "xml"
        if rdf_format == "turtle":
            content = clean_truncated_turtle(content)
        try:
            temp_graph.parse(data=content, format=rdf_format)
        except Exception as e:
            raise ValueError(f"Invalid {rdf_format} content: {e}")

        # Handle IRIs that already live in another scheme (one IRI == one concept
        # globally). Re-importing into THIS collection is allowed. The mode turns
        # the old hard-block into a choice.
        mode = self._normalize_conflict_mode(conflict_mode)
        conflicts = self._detect_cross_scheme_iri_conflicts(temp_graph, collection_iri)
        if conflicts and mode == "block":
            self._raise_on_cross_scheme_conflict(temp_graph, collection_iri)

        conflict_iris = sorted({iri for iri, _ in conflicts})
        if conflicts and mode in ("skip", "update"):
            # In BOTH skip and update the conflicting subjects must NOT be created
            # in the target scheme: strip them from the incoming graph so only the
            # non-conflicting subjects import here.
            self._strip_subjects_from_graph(temp_graph, conflict_iris)

        if conflicts and mode == "update":
            # Apply the file's field values to each conflicting concept IN ITS
            # EXISTING (home) scheme as a versioned update, atomically. Neutralize
            # inner commits so a failure cannot half-apply (mirror
            # apply_upload_as_versioning_event's atomic pattern). Re-parse the FULL
            # content because temp_graph has already had the conflicts stripped.
            incoming_full = Graph()
            incoming_full.parse(data=content, format=rdf_format)

            original_commit = self._db.commit
            try:
                self._db.commit = self._db.flush  # type: ignore[assignment]
                self._apply_cross_scheme_updates(incoming_full, conflict_iris, imported_by)
            except Exception:
                self._db.commit = original_commit  # type: ignore[assignment]
                self._db.rollback()
                logger.error(
                    "Cross-scheme 'update' import failed for '%s'; rolled back",
                    collection_iri, exc_info=True,
                )
                try:
                    self.rebuild_graph_from_enabled()
                except Exception:
                    logger.error("Recovery rebuild after rollback also failed", exc_info=True)
                raise
            finally:
                self._db.commit = original_commit  # type: ignore[assignment]

            # Persist the home-scheme updates now. _import_graph_to_db below only
            # commits when it has target triples to insert (which is false when
            # every incoming subject conflicted), so commit here to guarantee the
            # versioned updates land regardless.
            self._db.commit()
            try:
                self.rebuild_graph_from_enabled()
            except Exception:
                logger.error(
                    "Graph rebuild after cross-scheme 'update' import failed; DB "
                    "is correct, served graph stale until next reload", exc_info=True,
                )
            self._invalidate_cache()

        # Stamp a governance status on typed subjects that lack one (opt-in).
        # A subject is a concept/class if it has an rdf:type in the concept types;
        # only those get a status, and only if the source did not already set one.
        if default_status:
            _concept_types = {SKOS.Concept, OWL.Class, RDFS.Class}
            typed_subjects = {
                s for s, _, o in temp_graph.triples((None, RDF.type, None))
                if o in _concept_types
            }
            for subj in typed_subjects:
                if (subj, ONTOS.status, None) not in temp_graph:
                    temp_graph.add((subj, ONTOS.status, Literal(default_status)))

        # Stamp the origin filename as a per-subject provenance triple so each
        # imported concept records the file it came from (rather than only the
        # scheme label). Applies to typed subjects lacking an ontos:sourceFile.
        if source_filename:
            _concept_types = {SKOS.Concept, OWL.Class, RDFS.Class}
            typed_subjects = {
                s for s, _, o in temp_graph.triples((None, RDF.type, None))
                if o in _concept_types
            }
            for subj in typed_subjects:
                # OVERWRITE (graph.set) rather than add-if-absent: a v2 re-upload
                # that already carries/inherits an old sourceFile must adopt the
                # CURRENT filename, not keep the stale one.
                temp_graph.set((subj, ONTOS.sourceFile, Literal(source_filename)))

        # Import to database
        count = self._import_graph_to_db(
            graph=temp_graph,
            context_name=collection_iri,
            source_type="import",
            source_identifier=collection_iri,
            created_by=imported_by,
        )

        # Mint a v1 concept_version (as DRAFT) for each imported typed concept.
        # A raw file import never went through create_concept, so without this the
        # imported concepts would show "no version" while still offering "Save new
        # version". Mirror the typed_subjects comprehension used by the
        # default_status/source_filename blocks above (same _concept_types set).
        # _ensure_concept_version_v1 is idempotent (no-op when a current version
        # already exists), so re-uploads / cross-scheme cases are safe.
        _concept_types = {SKOS.Concept, OWL.Class, RDFS.Class}
        typed_subjects = {
            s for s, _, o in temp_graph.triples((None, RDF.type, None))
            if o in _concept_types
        }
        for subj in typed_subjects:
            self._ensure_concept_version_v1(
                str(subj), collection_iri, imported_by, status="draft"
            )
        # _import_graph_to_db committed the triples; _ensure_concept_version_v1
        # only flushes, so commit the freshly-minted version rows with the import
        # (mirrors create_concept committing after its mint).
        self._db.commit()

        # Also add to in-memory graph
        coll_context = self._graph.get_context(URIRef(collection_iri))
        for triple in temp_graph:
            coll_context.add(triple)

        self._invalidate_cache()

        return count

    # ========================================================================
    # COLLECTION HIERARCHY
    # ========================================================================

    def get_collections_with_hierarchy(self, include_switched_off: bool = True) -> List[Dict[str, Any]]:
        """Get collections organized as a hierarchy tree.
        
        Returns root collections with nested child_collections arrays.
        """
        all_collections = self.get_collections(include_switched_off=include_switched_off)
        
        # Build lookup map
        by_iri = {c["iri"]: c for c in all_collections}
        
        # Add child_collections to each
        for coll in all_collections:
            coll["child_collections"] = []
        
        # Build hierarchy
        roots = []
        for coll in all_collections:
            parent_iri = coll.get("parent_collection_iri")
            if parent_iri and parent_iri in by_iri:
                by_iri[parent_iri]["child_collections"].append(coll)
            else:
                roots.append(coll)
        
        # Sort children
        def sort_children(coll):
            scope_order = {"enterprise": 0, "domain": 1, "department": 2, "team": 3, "project": 4, "external": 5}
            coll["child_collections"].sort(key=lambda c: (scope_order.get(c.get("scope_level", ""), 99), c.get("label", "")))
            for child in coll["child_collections"]:
                sort_children(child)
        
        for root in roots:
            sort_children(root)
        
        return roots

    def get_collection_ancestors(self, collection_iri: str) -> List[Dict[str, Any]]:
        """Get all ancestor collections for a given collection."""
        all_collections = self.get_collections()
        by_iri = {c["iri"]: c for c in all_collections}
        
        ancestors = []
        current = by_iri.get(collection_iri)
        
        while current:
            parent_iri = current.get("parent_collection_iri")
            if parent_iri and parent_iri in by_iri:
                parent = by_iri[parent_iri]
                ancestors.append(parent)
                current = parent
            else:
                break
        
        ancestors.reverse()  # Root first
        return ancestors

    def get_collection_descendants(self, collection_iri: str) -> List[Dict[str, Any]]:
        """Get all descendant collections for a given collection."""
        all_collections = self.get_collections()
        
        descendants = []
        stack = [collection_iri]
        
        while stack:
            current_iri = stack.pop()
            for coll in all_collections:
                if coll.get("parent_collection_iri") == current_iri:
                    descendants.append(coll)
                    stack.append(coll["iri"])
        
        return descendants

    # ========================================================================
    # PROMOTION AND MIGRATION
    # ========================================================================

    def promote_concept(
        self,
        concept_iri: str,
        target_collection_iri: str,
        deprecate_source: bool = True,
        promoted_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Promote a concept to a higher-scope collection.
        
        Creates a copy in the target collection with provenance tracking.
        Optionally deprecates the original.
        """
        from datetime import datetime
        
        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")
        
        source_collection_iri = existing.get("source_context")
        target_collection = self.get_collection(target_collection_iri)
        
        if not target_collection:
            raise ValueError(f"Target collection not found: {target_collection_iri}")
        if not target_collection.get("is_editable"):
            raise ValueError(f"Target collection is not editable: {target_collection_iri}")
        
        # Generate new IRI in target collection
        label = existing.get("label") or concept_iri.split("/")[-1]
        sanitized = _sanitize_context_name(label.lower().replace(" ", "-"))
        new_iri = f"{target_collection_iri}/{sanitized}"
        
        # Check if already exists
        if self.get_concept(new_iri):
            raise ValueError(f"Concept already exists in target: {new_iri}")
        
        # Create new concept with provenance. Forward property_type/domain/range
        # so a promoted property keeps its OWL property nature instead of
        # collapsing back to skos:Concept.
        new_concept = self.create_concept(
            collection_iri=target_collection_iri,
            label=label,
            definition=existing.get("comment"),
            concept_type=existing.get("concept_type", "concept"),
            property_type=existing.get("property_type"),
            domain=existing.get("domain"),
            range=existing.get("range"),
            synonyms=existing.get("synonyms", []),
            examples=existing.get("examples", []),
            broader_iris=existing.get("parent_concepts", []),
            narrower_iris=existing.get("child_concepts", []),
            related_iris=existing.get("related_concepts", []),
            created_by=promoted_by,
        )
        
        # Add provenance triples
        now = datetime.utcnow().isoformat() + "Z"
        provenance_triples = [
            (new_iri, str(ONTOS.sourceConceptIri), concept_iri, True),
            (new_iri, str(ONTOS.sourceCollectionIri), source_collection_iri, True),
            (new_iri, str(ONTOS.promotionType), "promoted", False),
            (new_iri, str(ONTOS.promotedAt), now, False),
        ]
        if promoted_by:
            user_uri = f"urn:user:{promoted_by}" if not promoted_by.startswith("urn:") else promoted_by
            provenance_triples.append((new_iri, str(ONTOS.promotedBy), user_uri, True))
        
        for subj, pred, obj, is_uri in provenance_triples:
            rdf_triples_repo.add_triple(
                self._db, subj, pred, obj, is_uri,
                None, None, target_collection_iri, "concept", new_iri, promoted_by
            )
        
        # Update in-memory graph
        target_context = self._graph.get_context(URIRef(target_collection_iri))
        new_uri = URIRef(new_iri)
        target_context.add((new_uri, ONTOS.sourceConceptIri, URIRef(concept_iri)))
        target_context.add((new_uri, ONTOS.sourceCollectionIri, URIRef(source_collection_iri)))
        target_context.add((new_uri, ONTOS.promotionType, Literal("promoted")))
        target_context.add((new_uri, ONTOS.promotedAt, Literal(now, datatype=XSD.dateTime)))
        if promoted_by:
            user_uri = f"urn:user:{promoted_by}" if not promoted_by.startswith("urn:") else promoted_by
            target_context.add((new_uri, ONTOS.promotedBy, URIRef(user_uri)))
        
        # Deprecate original if requested
        if deprecate_source:
            self.update_concept_status(concept_iri, "deprecated", promoted_by)
            # Add seeAlso to point to promoted version
            rdf_triples_repo.add_triple(
                self._db, concept_iri, str(RDFS.seeAlso), new_iri,
                True, None, None, source_collection_iri, "concept", concept_iri, promoted_by
            )
            source_context = self._graph.get_context(URIRef(source_collection_iri))
            source_context.add((URIRef(concept_iri), RDFS.seeAlso, URIRef(new_iri)))
        
        self._db.commit()
        self._invalidate_cache()
        
        return self.get_concept(new_iri)

    def migrate_concept(
        self,
        concept_iri: str,
        target_collection_iri: str,
        delete_source: bool = False,
        migrated_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Migrate a concept to a different collection (not necessarily in hierarchy).
        
        Similar to promote but uses 'migrated' provenance type.
        Can optionally delete the source concept (only if draft).
        """
        from datetime import datetime
        
        existing = self.get_concept(concept_iri)
        if not existing:
            raise ValueError(f"Concept not found: {concept_iri}")
        
        source_collection_iri = existing.get("source_context")
        target_collection = self.get_collection(target_collection_iri)
        
        if not target_collection:
            raise ValueError(f"Target collection not found: {target_collection_iri}")
        if not target_collection.get("is_editable"):
            raise ValueError(f"Target collection is not editable: {target_collection_iri}")
        
        # Generate new IRI in target collection
        label = existing.get("label") or concept_iri.split("/")[-1]
        sanitized = _sanitize_context_name(label.lower().replace(" ", "-"))
        new_iri = f"{target_collection_iri}/{sanitized}"
        
        # Check if already exists
        if self.get_concept(new_iri):
            raise ValueError(f"Concept already exists in target: {new_iri}")
        
        # Create new concept with provenance. See ``promote_concept`` for why
        # we forward property_type / domain / range here.
        new_concept = self.create_concept(
            collection_iri=target_collection_iri,
            label=label,
            definition=existing.get("comment"),
            concept_type=existing.get("concept_type", "concept"),
            property_type=existing.get("property_type"),
            domain=existing.get("domain"),
            range=existing.get("range"),
            synonyms=existing.get("synonyms", []),
            examples=existing.get("examples", []),
            broader_iris=existing.get("parent_concepts", []),
            narrower_iris=existing.get("child_concepts", []),
            related_iris=existing.get("related_concepts", []),
            created_by=migrated_by,
        )
        
        # Add provenance triples
        now = datetime.utcnow().isoformat() + "Z"
        provenance_triples = [
            (new_iri, str(ONTOS.sourceConceptIri), concept_iri, True),
            (new_iri, str(ONTOS.sourceCollectionIri), source_collection_iri, True),
            (new_iri, str(ONTOS.promotionType), "migrated", False),
            (new_iri, str(ONTOS.promotedAt), now, False),
        ]
        if migrated_by:
            user_uri = f"urn:user:{migrated_by}" if not migrated_by.startswith("urn:") else migrated_by
            provenance_triples.append((new_iri, str(ONTOS.promotedBy), user_uri, True))
        
        for subj, pred, obj, is_uri in provenance_triples:
            rdf_triples_repo.add_triple(
                self._db, subj, pred, obj, is_uri,
                None, None, target_collection_iri, "concept", new_iri, migrated_by
            )
        
        # Update in-memory graph
        target_context = self._graph.get_context(URIRef(target_collection_iri))
        new_uri = URIRef(new_iri)
        target_context.add((new_uri, ONTOS.sourceConceptIri, URIRef(concept_iri)))
        target_context.add((new_uri, ONTOS.sourceCollectionIri, URIRef(source_collection_iri)))
        target_context.add((new_uri, ONTOS.promotionType, Literal("migrated")))
        target_context.add((new_uri, ONTOS.promotedAt, Literal(now, datatype=XSD.dateTime)))
        
        # Delete or deprecate original. A deleted source's notes, links, documents,
        # cost items and tags move to the migrated concept first (#1431), so the
        # delete doesn't remove them.
        from src.controller.entity_data_cleanup import move_entity_data
        status = existing.get("status") or "draft"
        if delete_source:
            if status and status != "draft":
                raise ValueError("Cannot delete non-draft concept. Will deprecate instead.")
            move_entity_data(self._db, entity_type="concept", from_id=concept_iri, to_id=new_iri)
            self.delete_concept(concept_iri, migrated_by)
        elif status == "draft":
            # Draft concepts cannot transition to deprecated; delete instead
            move_entity_data(self._db, entity_type="concept", from_id=concept_iri, to_id=new_iri)
            self.delete_concept(concept_iri, migrated_by)
        else:
            self.update_concept_status(concept_iri, "deprecated", migrated_by)
        
        self._db.commit()
        self._invalidate_cache()
        
        return self.get_concept(new_iri)

    def get_coverage_metrics(self, semantic_links_manager) -> CoverageResponse:
        """Compute semantic enrichment coverage metrics per scheme.

        Fetches all concepts grouped by source_context, then batch-queries semantic links
        to compute coverage per scheme: concepts with >=1 link, distinct product/contract/asset
        link counts.

        Args:
            semantic_links_manager: SemanticLinksManager instance for link lookups.

        Returns:
            CoverageResponse with per-scheme metrics and totals.
        """
        # Get all concepts grouped by source_context, excluding built-in system
        # sources (bundled ontologies/taxonomies) so totals reflect only the
        # user's own schemes. Same identification rules as the Explore
        # ``include_system=false`` filter (see get_system_source_names).
        system_sources = self.get_system_source_names()
        grouped_concepts = {
            source: concepts
            for source, concepts in self.get_grouped_concepts().items()
            if source not in system_sources
        }

        # Pending term-mapping suggestions per concept IRI. Drives the per-scheme
        # "suggested" count (and hence whether the Enrich matrix Review button is
        # enabled). Best-effort: a term-mapping subsystem hiccup must not sink the
        # whole coverage response, so fall back to an empty map (suggested=0).
        pending_by_iri: Dict[str, int] = {}
        last_run_by_scheme: Dict[str, str] = {}
        try:
            from src.repositories.term_mapping_repository import (
                mapping_suggestion_repo,
                mapping_run_repo,
            )
            pending_by_iri = mapping_suggestion_repo.count_pending_by_target_concept(
                semantic_links_manager._db
            )
            # Runs store ontology_contexts as full graph IRIs (e.g.
            # "urn:glossary:finance"), but the coverage rows below key on the
            # short source-context bucket ("finance") from
            # _extract_source_context. Normalize the run map through the SAME
            # extractor so last_run_at actually lands on its scheme row (else
            # every .get(scheme) misses and the Last-run column stays empty).
            raw_last_run = mapping_run_repo.last_run_at_by_context(
                semantic_links_manager._db
            )
            last_run_by_scheme = {}
            for ctx_iri, run_iso in raw_last_run.items():
                bucket = self._extract_source_context(ctx_iri) or ctx_iri
                # Multiple IRIs can normalize to one bucket; keep the newest run.
                existing = last_run_by_scheme.get(bucket)
                if existing is None or run_iso > existing:
                    last_run_by_scheme[bucket] = run_iso
        except Exception as e:
            logger.warning(f"coverage: could not load term-mapping run data: {e}")
            pending_by_iri = {}
            last_run_by_scheme = {}

        # Entity types that belong to each layer
        product_layer_types = {'data_product'}
        contract_layer_types = {'data_contract', 'data_contract_schema', 'data_contract_property'}
        asset_layer_types = {'asset', 'uc_catalog', 'uc_schema', 'uc_table', 'uc_column'}

        # Rows show the scheme record's (possibly renamed) label; ``scheme``
        # stays the raw key the frontend uses in pending-suggestions URLs.
        # Sources without a record fall back to the key.
        scheme_labels = self._scheme_labels_by_source_key()

        scheme_rows: List[CoverageSchemeRow] = []
        total_concepts = 0
        total_with_links = 0
        total_suggested = 0
        total_products_set = set()
        total_contracts_set = set()
        total_assets_set = set()

        for source_context, concepts in sorted(grouped_concepts.items()):
            scheme = source_context  # 'Unassigned' or a taxonomy name
            total_concepts += len(concepts)

            # Extract all IRIs from concepts in this scheme
            iris = [c.iri for c in concepts if c.iri]
            if not iris:
                # Empty scheme (no concepts with IRIs)
                scheme_rows.append(CoverageSchemeRow(
                    scheme=scheme,
                    label=(scheme_labels.get(scheme) or scheme) if scheme != "Unassigned" else None,
                    concepts=len(concepts),
                    coverage_pct=0,
                    products=0,
                    contracts=0,
                    assets=0,
                    suggested=0,
                    last_run_at=last_run_by_scheme.get(scheme),
                ))
                continue

            # Batch-fetch links for all IRIs in this scheme. The repo is a
            # module-level singleton (not an attribute of the links manager), so
            # import and use it directly.
            from src.repositories.semantic_links_repository import entity_semantic_links_repo
            links = entity_semantic_links_repo.list_for_iris(
                semantic_links_manager._db, iris
            )

            # Group links by IRI to track which concepts have >=1 link
            links_by_iri = {}
            for link in links:
                if link.iri not in links_by_iri:
                    links_by_iri[link.iri] = []
                links_by_iri[link.iri].append(link)

            # Count concepts with at least one link
            concepts_with_links = len(links_by_iri)
            total_with_links += concepts_with_links
            coverage_pct = int(100 * concepts_with_links / len(concepts)) if concepts else 0

            # Pending suggestions awaiting review for this scheme's concepts.
            scheme_suggested = sum(pending_by_iri.get(iri, 0) for iri in iris)
            total_suggested += scheme_suggested

            # Deduplicate entity_ids by layer within this scheme
            scheme_products = set()
            scheme_contracts = set()
            scheme_assets = set()

            for link in links:
                if link.entity_type in product_layer_types:
                    scheme_products.add(link.entity_id)
                    total_products_set.add(link.entity_id)
                elif link.entity_type in contract_layer_types:
                    scheme_contracts.add(link.entity_id)
                    total_contracts_set.add(link.entity_id)
                elif link.entity_type in asset_layer_types:
                    scheme_assets.add(link.entity_id)
                    total_assets_set.add(link.entity_id)

            scheme_rows.append(CoverageSchemeRow(
                scheme=scheme,
                label=(scheme_labels.get(scheme) or scheme) if scheme != "Unassigned" else None,
                concepts=len(concepts),
                coverage_pct=coverage_pct,
                products=len(scheme_products),
                contracts=len(scheme_contracts),
                assets=len(scheme_assets),
                suggested=scheme_suggested,
                last_run_at=last_run_by_scheme.get(scheme),
            ))

        # Compute totals
        total_coverage_pct = int(100 * total_with_links / total_concepts) if total_concepts > 0 else 0
        totals = CoverageSchemeRow(
            scheme="__total__",
            label=None,
            concepts=total_concepts,
            coverage_pct=total_coverage_pct,
            products=len(total_products_set),
            contracts=len(total_contracts_set),
            assets=len(total_assets_set),
            suggested=total_suggested,
        )

        return CoverageResponse(schemes=scheme_rows, totals=totals)

    def get_pending_suggestions_for_scheme(
        self, db, scheme: str
    ) -> List[SchemePendingSuggestion]:
        """List PENDING term-mapping suggestions whose target concept belongs to
        ``scheme`` (a source_context / scheme key from the coverage matrix).

        Mirrors how ``get_coverage_metrics`` derives the per-scheme ``suggested``
        count (pending suggestions whose target_concept_iri is one of the scheme's
        concept IRIs) but LISTS the rows so the Enrich Map "Review suggested
        matches" surface can accept + apply them. Each item carries its run id so
        the FE can POST to /api/term-mappings/runs/{run_id}/decisions and /apply.

        Returns [] for an unknown or empty scheme.
        """
        grouped = self.get_grouped_concepts()
        concepts = grouped.get(scheme, [])
        iris = [c.iri for c in concepts if c.iri]
        if not iris:
            return []
        from src.repositories.term_mapping_repository import mapping_suggestion_repo
        from src.controller.term_mapping.scoring import confidence_bucket

        rows = mapping_suggestion_repo.list_pending_by_target_concepts(db, iris)
        return [
            SchemePendingSuggestion(
                id=str(r.id),
                run_id=str(r.run_id),
                source_entity_type=r.source_entity_type,
                source_entity_id=r.source_entity_id,
                source_label=r.source_label,
                target_concept_iri=r.target_concept_iri,
                target_concept_label=r.target_concept_label,
                confidence=r.confidence,
                reason=r.reason,
                confidence_bucket=confidence_bucket(r.confidence, getattr(r, "auto_apply", None)),
            )
            for r in rows
        ]

    def get_tag_delivery_stats(self, db) -> 'TagDeliveryStats':
        """Real tag-delivery stats for the Enrich Tags row.

        eligible = concept->asset semantic links (what semantic_assignment tags
        target). pending = eligible links created AFTER the last successful
        uc_tag_sync run end_time (the new links a re-run would deliver); if the
        job never ran successfully, everything eligible is pending. synced =
        eligible - pending. Also reports last-run state/time and install status.

        This is a 'changes since last sync' signal from data we already have
        (link created_at vs job end_time), not a UC-verified tag count. Links
        carry no updated_at, so in-place edits are not counted as pending.
        """
        from datetime import datetime, timezone
        from src.models.semantic_models import TagDeliveryStats
        from src.repositories.semantic_links_repository import entity_semantic_links_repo
        from src.repositories.workflow_job_runs_repository import workflow_job_run_repo

        ASSET_LAYER = {'asset', 'uc_catalog', 'uc_schema', 'uc_table', 'uc_column'}

        # Eligible = concept->asset links.
        all_links = entity_semantic_links_repo.list_all(db)
        eligible_links = [l for l in all_links if l.entity_type in ASSET_LAYER]
        eligible = len(eligible_links)

        # Last SUCCESSFUL uc_tag_sync run (end_time is ms epoch).
        last_state: Optional[str] = None
        last_at: Optional[str] = None
        installed = False
        last_success_end_ms: Optional[int] = None
        try:
            runs = workflow_job_run_repo.get_recent_runs(db, workflow_id='uc_tag_sync', limit=20)
            installed = len(runs) > 0
            if runs:
                # Most recent run overall (for state/time display).
                newest = runs[0]
                last_state = newest.result_state or newest.life_cycle_state
                if newest.end_time:
                    last_at = datetime.fromtimestamp(newest.end_time / 1000, tz=timezone.utc).isoformat()
                # Most recent SUCCESS drives the pending cutoff.
                for r in runs:
                    if r.result_state == 'SUCCESS' and r.end_time:
                        last_success_end_ms = r.end_time
                        break
        except Exception as e:
            logger.warning(f"tag-delivery-stats: could not read job runs: {e}")

        # Pending = eligible links created since the last successful sync.
        # Collect the actual items (not just a count) so the UI can drill in.
        from src.models.semantic_models import TagPendingItem

        # --- Enrichment maps (best-effort; built once, small result sets) so the
        # UI can show the CONCEPT + its SCHEME and the physical ASSET name rather
        # than a raw UUID/urn. Failures degrade gracefully to None.
        scheme_labels: Dict[str, Optional[str]] = {}
        try:
            for c in self.get_collections():
                scheme_labels[c["iri"]] = c.get("label")
        except Exception as e:
            logger.warning(f"tag-delivery-stats: could not load scheme labels: {e}")

        concept_scheme_cache: Dict[str, Optional[str]] = {}

        def _scheme_for(concept_iri: str) -> Optional[str]:
            if concept_iri not in concept_scheme_cache:
                ctx = None
                try:
                    c = self.get_concept(concept_iri)
                    ctx = (c or {}).get("source_context")
                except Exception:
                    ctx = None
                concept_scheme_cache[concept_iri] = ctx
            return concept_scheme_cache[concept_iri]

        # Resolve asset (AssetDb UUID) names in one batch.
        asset_names: Dict[str, str] = {}
        try:
            asset_ids = {l.entity_id for l in eligible_links if l.entity_type == 'asset'}
            if asset_ids:
                from src.repositories.assets_repository import asset_repo
                for a in asset_repo.get_multi(db, skip=0, limit=100_000):
                    if str(a.id) in asset_ids:
                        asset_names[str(a.id)] = a.name
        except Exception as e:
            logger.warning(f"tag-delivery-stats: could not resolve asset names: {e}")

        def _asset_name_for(l) -> Optional[str]:
            if l.entity_type == 'asset':
                return asset_names.get(l.entity_id)  # human name, or None -> FE falls back
            # uc_* entity_ids are FQNs; the last segment is the readable object name.
            return str(l.entity_id).split('.')[-1] if l.entity_id else None

        def _to_item(l) -> 'TagPendingItem':
            created = getattr(l, 'created_at', None)
            scheme = _scheme_for(l.iri)
            return TagPendingItem(
                entity_id=l.entity_id,
                entity_type=l.entity_type,
                iri=l.iri,
                label=getattr(l, 'label', None),
                created_at=created.isoformat() if created is not None else None,
                scheme=scheme,
                scheme_label=scheme_labels.get(scheme) if scheme else None,
                asset_name=_asset_name_for(l),
            )

        if last_success_end_ms is None:
            pending_links = list(eligible_links)  # never synced successfully → all pending
        else:
            cutoff = datetime.fromtimestamp(last_success_end_ms / 1000, tz=timezone.utc)
            pending_links = []
            for l in eligible_links:
                created = getattr(l, 'created_at', None)
                if created is None:
                    continue
                # Normalize naive timestamps to UTC for a safe comparison.
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created > cutoff:
                    pending_links.append(l)

        pending = len(pending_links)
        pending_items = [_to_item(l) for l in pending_links]

        return TagDeliveryStats(
            eligible=eligible,
            pending=pending,
            synced=max(eligible - pending, 0),
            last_run_state=last_state,
            last_run_at=last_at,
            job_installed=installed,
            pending_items=pending_items,
        )

    # ========================================================================
    # HELPER METHODS
    # ========================================================================

    def _get_literal(self, context, subject: URIRef, predicate) -> Optional[str]:
        """Get a literal value from a triple."""
        for obj in context.objects(subject, predicate):
            if isinstance(obj, Literal):
                return str(obj)
            elif isinstance(obj, str):
                return obj
        return None

    def _get_uri(self, context, subject: URIRef, predicate) -> Optional[str]:
        """Get a URI value from a triple."""
        for obj in context.objects(subject, predicate):
            if isinstance(obj, URIRef):
                return str(obj)
            elif isinstance(obj, str) and (obj.startswith("urn:") or obj.startswith("http")):
                return obj
        return None

