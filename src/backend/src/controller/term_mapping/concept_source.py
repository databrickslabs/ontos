"""Concept lookup for the term-mapping suggester.

Concept candidates come ONLY from customer ontologies (rows in the
``semantic_models`` DB table, mirrored into the RDF graph under
``urn:semantic-model:*`` contexts) plus any shipped taxonomies the steward has
explicitly opted into per run.

The internal ``urn:taxonomy:ontos-ontology`` context defines Ontos's own Asset
typing schema (Table, Column, DataProduct…) and is **never** a valid
assignment target — this module rejects any caller that tries to include it.
"""
from __future__ import annotations

from typing import Iterable, List, Optional, Sequence, Set, TYPE_CHECKING

from rdflib import RDF, RDFS, OWL, Namespace, URIRef
from rdflib.namespace import SKOS

from src.common.logging import get_logger

from .types import ConceptCandidate

if TYPE_CHECKING:
    from src.controller.semantic_models_manager import SemanticModelsManager

logger = get_logger(__name__)


# Contexts that are NEVER selectable as a concept source for term-mapping.
# `ontos-ontology` defines internal Asset typing. The remaining `urn:meta:*` /
# `urn:semantic-links` / `urn:app-entities` etc. are internal app indices and
# carry no business semantics worth mapping to.
INTERNAL_BLOCKED_CONTEXTS: Set[str] = {
    "urn:taxonomy:ontos-ontology",
    "urn:semantic-links",
    "urn:concept-alignments",
    "urn:app-entities",
    "urn:meta:sources",
}

# Shipped customer-usable taxonomies. Excluded from defaults but selectable
# per-run via include_shipped. See PRD concept-source rules.
SHIPPED_OPT_IN_CONTEXTS: Set[str] = {
    "urn:taxonomy:databricks_ontology",
    "urn:taxonomy:odcs-ontology",
}

# Uploaded RDF sources land here; kept as a named constant for messages and
# back-compat, but it is no longer the ONLY valid concept source (see below).
CUSTOMER_CONTEXT_PREFIX = "urn:semantic-model:"
DEMO_CONTEXT = "urn:demo"

# Any concept scheme is a valid source: authored/imported schemes
# (urn:glossary / urn:taxonomy / urn:ontology) and uploaded RDF sources
# (urn:semantic-model). Ontos does not gate the suggester by provenance — a
# scheme is a scheme. Internal indexes stay blocked; shipped taxonomies stay
# opt-in (excluded from defaults to avoid noise, selectable via include_shipped).
CONCEPT_SCHEME_PREFIXES = (
    "urn:semantic-model:",
    "urn:glossary:",
    "urn:taxonomy:",
    "urn:ontology:",
)


class InvalidContextError(ValueError):
    """Raised when a caller tries to use an internal/blocked context."""


def is_customer_context(ctx: str) -> bool:
    """A valid, user-selectable concept-scheme context: any concept scheme that
    is not an internal index and not a shipped opt-in taxonomy."""
    if ctx in INTERNAL_BLOCKED_CONTEXTS or ctx in SHIPPED_OPT_IN_CONTEXTS:
        return False
    return ctx == DEMO_CONTEXT or ctx.startswith(CONCEPT_SCHEME_PREFIXES)


def is_shipped_context(ctx: str) -> bool:
    return ctx in SHIPPED_OPT_IN_CONTEXTS


def validate_contexts(
    ontology_contexts: Sequence[str],
    include_shipped: Sequence[str],
) -> List[str]:
    """Validate the run's selected contexts and return the full effective list.

    Rules:
      * INTERNAL_BLOCKED_CONTEXTS are rejected outright (HTTP 422 surface).
      * ontology_contexts items must be selectable concept schemes.
      * include_shipped items must be in SHIPPED_OPT_IN_CONTEXTS.
    """
    seen: List[str] = []

    for ctx in ontology_contexts:
        if ctx in INTERNAL_BLOCKED_CONTEXTS:
            raise InvalidContextError(
                f"Context '{ctx}' is internal to Ontos and not assignable. "
                f"Select a concept scheme instead."
            )
        if ctx in SHIPPED_OPT_IN_CONTEXTS:
            raise InvalidContextError(
                f"Context '{ctx}' is a shipped taxonomy. Pass it via "
                f"include_shipped, not ontology_contexts."
            )
        if not is_customer_context(ctx):
            raise InvalidContextError(
                f"Context '{ctx}' is not a selectable concept scheme "
                f"(expected one of {CONCEPT_SCHEME_PREFIXES})."
            )
        if ctx not in seen:
            seen.append(ctx)

    for ctx in include_shipped:
        if ctx in INTERNAL_BLOCKED_CONTEXTS:
            raise InvalidContextError(
                f"Context '{ctx}' is internal to Ontos and not assignable."
            )
        if ctx not in SHIPPED_OPT_IN_CONTEXTS:
            raise InvalidContextError(
                f"Context '{ctx}' is not on the shipped opt-in list. "
                f"Allowed shipped contexts: {sorted(SHIPPED_OPT_IN_CONTEXTS)}."
            )
        if ctx not in seen:
            seen.append(ctx)

    return seen


class ConceptSource:
    """Read-side wrapper around SemanticModelsManager that scopes lookups to
    a fixed set of RDF graph contexts.

    Holds the candidate list in memory (one list per run) — customer
    ontologies are small enough (hundreds, maybe low thousands of concepts)
    that pre-loading is faster than re-querying per target.
    """

    def __init__(
        self,
        semantic_models_manager: "SemanticModelsManager",
        contexts: Sequence[str],
    ):
        self._smm = semantic_models_manager
        self._contexts: List[str] = list(contexts)
        self._classes: List[ConceptCandidate] = []
        self._properties: List[ConceptCandidate] = []
        self._loaded = False

    @property
    def contexts(self) -> List[str]:
        return list(self._contexts)

    def load(self) -> None:
        """Pull all class + property concepts from the configured contexts.

        Iterates over the rdflib ConjunctiveGraph's named graphs directly
        rather than via SPARQL — gives us context-scoped traversal without
        depending on the FROM-clause behaviour of every rdflib version.
        """
        if self._loaded:
            return

        graph = self._smm._graph  # ConjunctiveGraph

        wanted: Set[str] = set(self._contexts)
        classes_seen: dict[str, ConceptCandidate] = {}
        props_seen: dict[str, ConceptCandidate] = {}

        for context in graph.contexts():
            ctx_name = str(context.identifier)
            if ctx_name not in wanted:
                continue

            for subject in _classes_in_context(context):
                iri = str(subject)
                if iri in classes_seen:
                    continue
                classes_seen[iri] = ConceptCandidate(
                    iri=iri,
                    label=_pick_label(context, subject),
                    comment=_pick_comment(context, subject),
                    source_context=ctx_name,
                    parent_iris=_parents(context, subject),
                    is_class=True,
                )

            for subject in _properties_in_context(context):
                iri = str(subject)
                if iri in props_seen:
                    continue
                props_seen[iri] = ConceptCandidate(
                    iri=iri,
                    label=_pick_label(context, subject),
                    comment=_pick_comment(context, subject),
                    source_context=ctx_name,
                    parent_iris=_parents(context, subject),
                    is_class=False,
                    range_type=_pick_range(context, subject),
                )

        self._classes = sorted(classes_seen.values(), key=lambda c: c.iri)
        self._properties = sorted(props_seen.values(), key=lambda c: c.iri)
        self._loaded = True
        logger.info(
            "ConceptSource loaded %d classes + %d properties from %d contexts: %s",
            len(self._classes),
            len(self._properties),
            len(wanted),
            sorted(wanted),
        )

    def classes(self) -> List[ConceptCandidate]:
        if not self._loaded:
            self.load()
        return self._classes

    def properties(self) -> List[ConceptCandidate]:
        if not self._loaded:
            self.load()
        return self._properties


def resolve_default_customer_contexts(
    semantic_models_manager: "SemanticModelsManager",
) -> List[str]:
    """Default = every selectable concept scheme present in the graph:
    authored/imported schemes (urn:glossary / urn:taxonomy / urn:ontology) and
    uploaded RDF sources (urn:semantic-model). Internal indexes and shipped
    opt-in taxonomies are excluded (via is_customer_context). Disabled rows are
    already filtered out by SemanticModelsManager."""
    graph = semantic_models_manager._graph
    contexts: List[str] = []
    for ctx in graph.contexts():
        name = str(ctx.identifier)
        if is_customer_context(name) and name not in contexts:
            contexts.append(name)
    return sorted(contexts)


def available_shipped_contexts(
    semantic_models_manager: "SemanticModelsManager",
) -> List[str]:
    """The shipped opt-in taxonomies a run can include: the ones not switched
    off in Settings -> RDF Sources. Read from the saved setting, so it doesn't
    depend on this worker's graph having been rebuilt."""
    switched_off = {
        f"urn:taxonomy:{name}" for name in semantic_models_manager.disabled_bundled_taxonomies()
    }
    return sorted(SHIPPED_OPT_IN_CONTEXTS - switched_off)


def list_selectable_contexts(
    semantic_models_manager: "SemanticModelsManager",
) -> List[dict]:
    """Every selectable concept-scheme context present in the graph, with a
    friendly label and concept count — for the run-config dialog's picker.

    This is the SAME set the bulk-run engine defaults to
    (``resolve_default_customer_contexts`` / ``is_customer_context``): authored
    or imported schemes (urn:glossary / urn:taxonomy / urn:ontology) AND uploaded
    RDF sources (urn:semantic-model). It is provenance-agnostic on purpose — a
    scheme built on the Explore/Define page is just as valid a mapping source as
    an uploaded file. Internal indexes stay blocked; shipped opt-in taxonomies
    are surfaced via the separate include_shipped list, not here.

    Returns ``[{context, label, concept_count}]`` sorted by label. Labels come
    from the KnowledgeCollection registry (RDFS.label / display_name) when the
    context maps to a registered collection, else the sanitized suffix.
    """
    smm = semantic_models_manager
    graph = smm._graph

    # Map context IRI -> friendly label from the collection registry.
    label_by_ctx: dict = {}
    try:
        for coll in smm.get_collections():
            iri = coll.get("iri")
            if iri:
                label_by_ctx[iri] = coll.get("label") or _context_suffix(iri)
    except Exception:  # registry is best-effort; fall back to suffixes
        pass

    out: List[dict] = []
    for ctx in graph.contexts():
        name = str(ctx.identifier)
        if not is_customer_context(name):
            continue
        concept_count = sum(1 for _ in _classes_in_context(ctx)) + sum(
            1 for _ in _properties_in_context(ctx)
        )
        # RDFLib stores may retain an empty named context after its triples are
        # removed. Do not expose those stale contexts in the mapping picker.
        if concept_count == 0:
            continue
        out.append(
            {
                "context": name,
                "label": label_by_ctx.get(name) or _context_suffix(name),
                "concept_count": concept_count,
            }
        )
    out.sort(key=lambda r: (r["label"] or "").lower())
    return out


def _context_suffix(ctx: str) -> str:
    """Human-ish fallback label: the part after the urn:<kind>: prefix."""
    for prefix in CONCEPT_SCHEME_PREFIXES:
        if ctx.startswith(prefix):
            return ctx[len(prefix):]
    return ctx


def resolve_inline_default_contexts(
    semantic_models_manager: "SemanticModelsManager",
) -> List[str]:
    """Inline-suggester default = every context that isn't internal-blocked
    and isn't a shipped opt-in taxonomy.

    Broader than ``resolve_default_customer_contexts`` because the inline
    path is non-persistent / non-audit: the goal is to maximise useful
    matches in the picker, even when the user's customer ontology happens
    to be loaded from a file (e.g. demo data under ``urn:demo``) rather
    than registered as a proper ``urn:semantic-model:*`` row.

    Bulk-run defaults stay strict (customer ontologies only) because
    those decisions get persisted and audited."""
    graph = semantic_models_manager._graph
    contexts: List[str] = []
    for ctx in graph.contexts():
        name = str(ctx.identifier)
        if name in INTERNAL_BLOCKED_CONTEXTS:
            continue
        if is_shipped_context(name):
            continue
        if name not in contexts:
            contexts.append(name)
    return sorted(contexts)


# ---------- Helpers (private) ----------

_CLASS_TYPES = (
    RDFS.Class,
    OWL.Class,
    SKOS.Concept,
)


def _classes_in_context(context) -> Iterable[URIRef]:
    seen: Set[URIRef] = set()
    for cls_type in _CLASS_TYPES:
        for s in context.subjects(RDF.type, cls_type):
            if isinstance(s, URIRef) and s not in seen:
                seen.add(s)
                yield s
    # Also: anything declared as a subClassOf is a class even if rdf:type is
    # implicit. Matches semantic_models_manager.search_concepts logic.
    for s in context.subjects(RDFS.subClassOf, None):
        if isinstance(s, URIRef) and s not in seen:
            seen.add(s)
            yield s


_PROPERTY_TYPES = (
    OWL.ObjectProperty,
    OWL.DatatypeProperty,
    RDF.Property,
)


def _properties_in_context(context) -> Iterable[URIRef]:
    seen: Set[URIRef] = set()
    for prop_type in _PROPERTY_TYPES:
        for s in context.subjects(RDF.type, prop_type):
            if isinstance(s, URIRef) and s not in seen:
                seen.add(s)
                yield s


def _pick_label(context, subject) -> str:
    for label in context.objects(subject, RDFS.label):
        return str(label)
    for label in context.objects(subject, SKOS.prefLabel):
        return str(label)
    iri = str(subject)
    return iri.split("#")[-1].split("/")[-1]


def _pick_comment(context, subject) -> str:
    for c in context.objects(subject, RDFS.comment):
        return str(c)
    for c in context.objects(subject, SKOS.definition):
        return str(c)
    return ""


def _pick_range(context, subject) -> str:
    for r in context.objects(subject, RDFS.range):
        return str(r)
    return ""


def _parents(context, subject) -> List[str]:
    parents: List[str] = []
    for parent in context.objects(subject, RDFS.subClassOf):
        if isinstance(parent, URIRef):
            parents.append(str(parent))
    for parent in context.objects(subject, RDFS.subPropertyOf):
        if isinstance(parent, URIRef):
            parents.append(str(parent))
    return parents
