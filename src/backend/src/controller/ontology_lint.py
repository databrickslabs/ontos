"""Structural quality checks (lint) for a semantic model.

Pure rdflib, no reasoner: every rule is decided from the declarations in one
named graph (a collection / semantic model), with an optional set of IRIs that
other loaded models declare, so a domain or range defined in another model is
not reported as unknown.

The rules re-implement, against rdflib, the kind of modelling mistakes that the
public OOPS! (OntOlogy Pitfall Scanner!) catalogue describes: unlabelled or
undocumented terms, properties without a domain or range, cycles in the class
hierarchy, unconnected classes, contradictory property characteristics and the
like. No code of OOPS! or of any other tool is used; the rule ids and texts are
ours.

A finding carries a rule id, a severity, the IRI it applies to, a message code
with parameters (the UI translates them; ``message`` is the English fallback)
and a suggested-fix code. Findings only report: nothing here blocks a save, a
publish or an approval.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, Iterator, List, Optional, Set

from rdflib import BNode, Graph, Literal, URIRef
from rdflib.namespace import DCTERMS, OWL, RDF, RDFS, SKOS, XSD
from rdflib.term import Node

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"
SEVERITIES = (SEVERITY_ERROR, SEVERITY_WARNING, SEVERITY_INFO)

MESSAGE_PREFIX = "ontology_lint.message."
FIX_PREFIX = "ontology_lint.fix."

DC_ELEMENTS = "http://purl.org/dc/elements/1.1/"
ONTOS_NS = "http://ontos.app/ontology#"

_CLASS_TYPES = (OWL.Class, RDFS.Class)
_PROPERTY_TYPES = (
    OWL.ObjectProperty,
    OWL.DatatypeProperty,
    OWL.AnnotationProperty,
    RDF.Property,
    OWL.FunctionalProperty,
    OWL.InverseFunctionalProperty,
    OWL.TransitiveProperty,
    OWL.SymmetricProperty,
    OWL.AsymmetricProperty,
    OWL.ReflexiveProperty,
    OWL.IrreflexiveProperty,
)
_LABEL_PREDICATES = (RDFS.label, SKOS.prefLabel, DCTERMS.title, URIRef(DC_ELEMENTS + "title"))
_COMMENT_PREDICATES = (
    RDFS.comment,
    SKOS.definition,
    DCTERMS.description,
    URIRef(DC_ELEMENTS + "description"),
)
# Vocabulary namespaces whose terms are always known and never linted.
_VOCAB_PREFIXES = (str(RDF), str(RDFS), str(OWL), str(XSD), str(SKOS))

# Predicates that do not connect a class to another one: typing, annotations
# and the app's own bookkeeping.
_NON_STRUCTURAL = {
    RDF.type,
    RDFS.isDefinedBy,
    RDFS.seeAlso,
    OWL.versionInfo,
    OWL.deprecated,
    SKOS.inScheme,
    SKOS.topConceptOf,
}

# (characteristic, characteristic) pairs that cannot hold together.
_CHARACTERISTICS = {
    "functional": OWL.FunctionalProperty,
    "inverse_functional": OWL.InverseFunctionalProperty,
    "transitive": OWL.TransitiveProperty,
    "symmetric": OWL.SymmetricProperty,
    "asymmetric": OWL.AsymmetricProperty,
    "reflexive": OWL.ReflexiveProperty,
    "irreflexive": OWL.IrreflexiveProperty,
}
_CONTRADICTIONS = (
    ("transitive", "functional"),
    ("transitive", "inverse_functional"),
    ("transitive", "asymmetric"),
    ("transitive", "irreflexive"),
    ("symmetric", "asymmetric"),
    ("reflexive", "irreflexive"),
    ("reflexive", "asymmetric"),
)

# The datatypes of XSD 1.1 (local names) that a literal or a range may use.
KNOWN_XSD_DATATYPES = frozenset(
    {
        "string", "boolean", "decimal", "float", "double", "duration", "dateTime", "time",
        "date", "gYearMonth", "gYear", "gMonthDay", "gDay", "gMonth", "hexBinary",
        "base64Binary", "anyURI", "QName", "NOTATION", "normalizedString", "token",
        "language", "NMTOKEN", "NMTOKENS", "Name", "NCName", "ID", "IDREF", "IDREFS",
        "ENTITY", "ENTITIES", "integer", "nonPositiveInteger", "negativeInteger", "long",
        "int", "short", "byte", "nonNegativeInteger", "unsignedLong", "unsignedInt",
        "unsignedShort", "unsignedByte", "positiveInteger", "yearMonthDuration",
        "dayTimeDuration", "dateTimeStamp", "anyType", "anySimpleType", "anyAtomicType",
    }
)


@dataclass(frozen=True)
class RuleSpec:
    """One lint rule: its default severity and the code of its suggested fix."""

    rule_id: str
    severity: str
    fix: str
    description: str


RULES: Dict[str, RuleSpec] = {
    spec.rule_id: spec
    for spec in (
        RuleSpec("missing_label", SEVERITY_WARNING, "add_label",
                 "A class, property or concept has no label."),
        RuleSpec("missing_comment", SEVERITY_INFO, "add_comment",
                 "A class, property or concept has no comment or definition."),
        RuleSpec("property_missing_domain", SEVERITY_INFO, "add_domain",
                 "A property declares no rdfs:domain."),
        RuleSpec("property_missing_range", SEVERITY_INFO, "add_range",
                 "A property declares no rdfs:range."),
        RuleSpec("property_unknown_domain", SEVERITY_WARNING, "declare_or_fix_domain",
                 "The rdfs:domain of a property is not a declared class."),
        RuleSpec("property_unknown_range", SEVERITY_WARNING, "declare_or_fix_range",
                 "The rdfs:range of a property is not a declared class or datatype."),
        RuleSpec("subclass_cycle", SEVERITY_ERROR, "break_cycle",
                 "A class is its own ancestor through rdfs:subClassOf."),
        RuleSpec("unconnected_class", SEVERITY_INFO, "connect_class",
                 "A class has no relation to any other class or property."),
        RuleSpec("invalid_datatype", SEVERITY_ERROR, "fix_datatype",
                 "A literal or a range uses an unknown or malformed XSD datatype."),
        RuleSpec("contradictory_characteristics", SEVERITY_ERROR, "drop_characteristic",
                 "A property declares characteristics that cannot hold together."),
        RuleSpec("disjoint_subclass", SEVERITY_ERROR, "remove_disjointness_or_subclass",
                 "A class is a subclass of a class it is declared disjoint with."),
        RuleSpec("duplicate_label", SEVERITY_WARNING, "rename_or_merge",
                 "Two or more terms share the same label."),
    )
}


@dataclass(frozen=True)
class LintFinding:
    """One finding of a lint run."""

    rule_id: str
    severity: str
    iri: str
    message_code: str
    params: Dict[str, Any] = field(default_factory=dict)
    fix_code: str = ""
    message: str = ""  # English fallback of the message code


def _finding(
    rule_id: str, iri: Node, message: str, message_code: Optional[str] = None, **params: Any
) -> LintFinding:
    spec = RULES[rule_id]
    return LintFinding(
        rule_id=rule_id,
        severity=spec.severity,
        iri=str(iri),
        message_code=message_code or MESSAGE_PREFIX + rule_id,
        params=params,
        fix_code=FIX_PREFIX + spec.fix,
        message=message,
    )


def _is_vocab(iri: Node) -> bool:
    return isinstance(iri, URIRef) and str(iri).startswith(_VOCAB_PREFIXES)


def _local_name(iri: str) -> str:
    return iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1].rsplit(":", 1)[-1] or iri


def declared_iris(graph: Graph) -> Set[str]:
    """IRIs a graph declares as class, datatype or SKOS concept (the ``known``
    set a domain or range may point to)."""
    known: Set[str] = set()
    for type_ in (*_CLASS_TYPES, RDFS.Datatype, SKOS.Concept):
        for subject in graph.subjects(RDF.type, type_):
            if isinstance(subject, URIRef):
                known.add(str(subject))
    return known


def _typed(graph: Graph, types: Iterable[URIRef]) -> List[URIRef]:
    found: Set[URIRef] = set()
    for type_ in types:
        for subject in graph.subjects(RDF.type, type_):
            if isinstance(subject, URIRef) and not _is_vocab(subject):
                found.add(subject)
    return sorted(found, key=str)


def _has_any(graph: Graph, subject: Node, predicates: Iterable[URIRef]) -> bool:
    for predicate in predicates:
        for obj in graph.objects(subject, predicate):
            if isinstance(obj, Literal) and str(obj).strip():
                return True
    return False


def _object_iris(graph: Graph, subject: Node, predicate: URIRef) -> List[Node]:
    return list(graph.objects(subject, predicate))


def _is_known_target(node: Node, known: Set[str]) -> bool:
    """Whether a domain/range value is acceptable: an anonymous expression
    (union, restriction) is not judged; an IRI must be declared or built in."""
    if isinstance(node, BNode):
        return True
    return _is_vocab(node) or str(node) in known


_QUIET = threading.local()


class _QuietInLint(logging.Filter):
    """Drops the records of the thread that is linting; others are untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not getattr(_QUIET, "active", False)


_RDFLIB_TERM_LOGGER = logging.getLogger("rdflib.term")
if not any(isinstance(f, _QuietInLint) for f in _RDFLIB_TERM_LOGGER.filters):
    _RDFLIB_TERM_LOGGER.addFilter(_QuietInLint())


@contextmanager
def _quiet_rdflib() -> Iterator[None]:
    """rdflib logs a traceback for every ill-typed literal it casts.

    A filter on the calling thread, not the logger's level: overlapping runs
    in other threads cannot leave the level changed.
    """
    previous = getattr(_QUIET, "active", False)
    _QUIET.active = True
    try:
        yield
    finally:
        _QUIET.active = previous


# --------------------------------------------------------------------------- #
# Rules. Each takes the graph and the sets it needs and yields findings.
# --------------------------------------------------------------------------- #


def _check_labels(graph: Graph, terms: List[URIRef]) -> Iterator[LintFinding]:
    for term in terms:
        if not _has_any(graph, term, _LABEL_PREDICATES):
            yield _finding("missing_label", term, "The term has no label.")
        if not _has_any(graph, term, _COMMENT_PREDICATES):
            yield _finding("missing_comment", term, "The term has no comment or definition.")


def _check_domains_and_ranges(
    graph: Graph, properties: List[URIRef], known: Set[str]
) -> Iterator[LintFinding]:
    for prop in properties:
        # Annotation properties are used on anything: no domain is expected.
        is_annotation = (prop, RDF.type, OWL.AnnotationProperty) in graph
        domains = _object_iris(graph, prop, RDFS.domain)
        ranges = _object_iris(graph, prop, RDFS.range)
        if not domains and not is_annotation:
            yield _finding("property_missing_domain", prop, "The property has no rdfs:domain.")
        if not ranges and not is_annotation:
            yield _finding("property_missing_range", prop, "The property has no rdfs:range.")
        for domain in domains:
            if not _is_known_target(domain, known):
                yield _finding(
                    "property_unknown_domain", prop,
                    f"The domain {domain} is not a declared class.", target=str(domain),
                )
        for rng in ranges:
            # An unknown XSD datatype is reported by ``invalid_datatype``.
            if isinstance(rng, URIRef) and str(rng).startswith(str(XSD)):
                continue
            if not _is_known_target(rng, known):
                yield _finding(
                    "property_unknown_range", prop,
                    f"The range {rng} is not a declared class or datatype.", target=str(rng),
                )


# A cycle report lists at most this many members; ``total`` has the real size.
MAX_CYCLE_MEMBERS = 20

Edges = Dict[URIRef, List[URIRef]]


def _superclass_edges(graph: Graph) -> Edges:
    """child -> parents over every ``rdfs:subClassOf`` triple of the graph.

    Typed or not: a class that is only mentioned (never declared) still takes
    part in the hierarchy. A class listing itself is not an edge (see
    ``_self_subclasses``).
    """
    parents: Dict[URIRef, Set[URIRef]] = defaultdict(set)
    for child, parent in graph.subject_objects(RDFS.subClassOf):
        if (
            isinstance(child, URIRef) and isinstance(parent, URIRef) and child != parent
            and not _is_vocab(child) and not _is_vocab(parent)
        ):
            parents[child].add(parent)
    return {child: sorted(found, key=str) for child, found in parents.items()}


def _self_subclasses(graph: Graph) -> List[URIRef]:
    return sorted(
        {
            s for s in graph.subjects(RDFS.subClassOf, None)
            if isinstance(s, URIRef) and (s, RDFS.subClassOf, s) in graph and not _is_vocab(s)
        },
        key=str,
    )


def _strongly_connected_components(edges: Edges) -> List[List[URIRef]]:
    """Tarjan's algorithm, iterative (a deep hierarchy must not hit the
    recursion limit). Linear in nodes + edges.

    Components come out successors first: a component is listed after every
    component its members point to.
    """
    nodes = set(edges)
    for targets in edges.values():
        nodes.update(targets)
    index: Dict[URIRef, int] = {}
    low: Dict[URIRef, int] = {}
    on_stack: Set[URIRef] = set()
    stack: List[URIRef] = []
    components: List[List[URIRef]] = []
    counter = 0
    for root in sorted(nodes, key=str):
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(edges.get(root, ())))]
        while work:
            node, successors = work[-1]
            descended = False
            for nxt in successors:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(edges.get(nxt, ()))))
                    descended = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if descended:
                continue
            work.pop()
            if work:
                caller = work[-1][0]
                low[caller] = min(low[caller], low[node])
            if low[node] == index[node]:
                component: List[URIRef] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                components.append(component)
    return components


def _check_subclass_cycles(
    graph: Graph, components: List[List[URIRef]]
) -> Iterator[LintFinding]:
    """Every class of a strongly connected component of the hierarchy is on a
    cycle; the component is reported as a set (it is not a path)."""
    in_cycle: Set[URIRef] = set()
    for component in components:
        if len(component) < 2:
            continue
        members = sorted(component, key=str)
        shown = [str(m) for m in members[:MAX_CYCLE_MEMBERS]]
        in_cycle.update(members)
        for cls in members:
            yield _finding(
                "subclass_cycle", cls,
                "The class is its own ancestor through rdfs:subClassOf.",
                members=shown, total=len(members),
            )
    # A class that lists itself as its own parent is a one-step cycle.
    for cls in _self_subclasses(graph):
        if cls not in in_cycle:
            yield _finding(
                "subclass_cycle", cls,
                "The class is its own ancestor through rdfs:subClassOf.",
                members=[str(cls)], total=1,
            )


def _check_unconnected_classes(graph: Graph, classes: List[URIRef]) -> Iterator[LintFinding]:
    if len(classes) < 2:
        return  # a model with one class has nothing to connect it to

    def structural(predicate: Node) -> bool:
        if predicate in _NON_STRUCTURAL:
            return False
        text = str(predicate)
        return not text.startswith((DC_ELEMENTS, str(DCTERMS), ONTOS_NS))

    for cls in classes:
        connected = False
        for predicate, obj in graph.predicate_objects(cls):
            if structural(predicate) and not isinstance(obj, Literal) and not _is_vocab(obj):
                connected = True
                break
        if not connected:
            for subject, predicate in graph.subject_predicates(cls):
                if structural(predicate) and subject != cls:
                    connected = True
                    break
        if not connected:
            yield _finding("unconnected_class", cls, "The class is not related to anything.")


def _check_datatypes(graph: Graph, properties: List[URIRef]) -> Iterator[LintFinding]:
    reported: Set[str] = set()

    def unknown(datatype: Node) -> bool:
        text = str(datatype)
        return text.startswith(str(XSD)) and text[len(str(XSD)):] not in KNOWN_XSD_DATATYPES

    for prop in properties:
        for rng in graph.objects(prop, RDFS.range):
            if isinstance(rng, URIRef) and unknown(rng):
                reported.add(str(prop))
                yield _finding(
                    "invalid_datatype", prop,
                    f"{rng} is not an XSD datatype.", datatype=str(rng), value=None,
                )
    with _quiet_rdflib():
        for subject, _predicate, obj in graph:
            if not isinstance(obj, Literal) or obj.datatype is None:
                continue
            if isinstance(subject, BNode) or str(subject) in reported:
                continue
            if unknown(obj.datatype):
                reported.add(str(subject))
                yield _finding(
                    "invalid_datatype", subject,
                    f"{obj.datatype} is not an XSD datatype.", datatype=str(obj.datatype),
                    value=str(obj),
                )
            elif str(obj.datatype).startswith(str(XSD)) and obj.ill_typed:
                reported.add(str(subject))
                yield _finding(
                    "invalid_datatype", subject,
                    f"'{obj}' is not a valid {_local_name(str(obj.datatype))}.",
                    datatype=str(obj.datatype), value=str(obj),
                )


def _check_characteristics(graph: Graph, properties: List[URIRef]) -> Iterator[LintFinding]:
    for prop in properties:
        held = {
            name for name, type_ in _CHARACTERISTICS.items() if (prop, RDF.type, type_) in graph
        }
        clashes = [pair for pair in _CONTRADICTIONS if pair[0] in held and pair[1] in held]
        if clashes:
            names = sorted({name for pair in clashes for name in pair})
            yield _finding(
                "contradictory_characteristics", prop,
                "The property declares characteristics that cannot hold together: "
                + ", ".join(names) + ".",
                characteristics=names,
            )


def _disjoint_pairs(graph: Graph) -> Set[frozenset]:
    pairs: Set[frozenset] = set()
    for a, b in graph.subject_objects(OWL.disjointWith):
        if isinstance(a, URIRef) and isinstance(b, URIRef):
            pairs.add(frozenset((a, b)))
    for group in graph.subjects(RDF.type, OWL.AllDisjointClasses):
        members = [
            m for head in graph.objects(group, OWL.members) for m in _rdf_list(graph, head)
            if isinstance(m, URIRef)
        ]
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                pairs.add(frozenset((a, b)))
    return pairs


def _rdf_list(graph: Graph, head: Node) -> List[Node]:
    items: List[Node] = []
    seen: Set[Node] = set()
    while head and head != RDF.nil and head not in seen:
        seen.add(head)
        items.extend(graph.objects(head, RDF.first))
        head = next(iter(graph.objects(head, RDF.rest)), None)
    return items


def _disjoint_ancestors(
    edges: Edges, components: List[List[URIRef]], watched: Set[URIRef]
) -> Dict[URIRef, FrozenSet[URIRef]]:
    """For each node, the ``watched`` classes reachable through its parents
    (itself included when it is on a cycle with one).

    One pass over the components, parents first, so the cost is the edges times
    the number of watched classes, not the depth of the hierarchy squared.
    """
    index_of: Dict[URIRef, int] = {}
    for i, component in enumerate(components):
        for member in component:
            index_of[member] = i
    reach: List[FrozenSet[URIRef]] = []
    empty: FrozenSet[URIRef] = frozenset()
    for i, component in enumerate(components):
        own = {m for m in component if m in watched}
        upper = {
            index_of[p] for m in component for p in edges.get(m, ()) if index_of[p] != i
        }
        sets = [reach[j] for j in upper if reach[j]]
        if not own and not sets:
            reach.append(empty)
        elif not own and len(sets) == 1:
            reach.append(sets[0])
        else:
            reach.append(frozenset(own).union(*sets))
    return {node: reach[i] for node, i in index_of.items()}


def _check_disjoint_subclass(
    graph: Graph, classes: List[URIRef], edges: Edges, components: List[List[URIRef]]
) -> Iterator[LintFinding]:
    """A class below two classes that are declared disjoint, or below a class
    it is itself declared disjoint with."""
    pairs = _disjoint_pairs(graph)
    if not pairs:
        return
    partners: Dict[URIRef, Set[URIRef]] = defaultdict(set)
    for pair in pairs:
        if len(pair) != 2:
            continue
        a, b = tuple(pair)
        partners[a].add(b)
        partners[b].add(a)
    above = _disjoint_ancestors(edges, components, set(partners))
    for cls in classes:
        found: Set[URIRef] = set()
        for parent in edges.get(cls, ()):
            found |= above.get(parent, frozenset())
        found.discard(cls)
        if not found:
            continue
        for ancestor in sorted(found & partners.get(cls, set()), key=str):
            yield _finding(
                "disjoint_subclass", cls,
                f"The class is a subclass of {ancestor}, which it is disjoint with.",
                other=str(ancestor),
            )
        for first in sorted(found & set(partners), key=str):
            for second in sorted(partners[first] & found, key=str):
                if str(first) < str(second):
                    yield _finding(
                        "disjoint_subclass", cls,
                        f"The class is a subclass of {first} and of {second}, "
                        "which are disjoint.",
                        message_code=MESSAGE_PREFIX + "disjoint_parents",
                        via=str(first), other=str(second),
                    )


def _normalise_label(value: Literal) -> tuple:
    return (" ".join(str(value).split()).casefold(), (value.language or "").lower())


def _check_duplicate_labels(graph: Graph, terms: List[URIRef]) -> Iterator[LintFinding]:
    by_label: Dict[tuple, Set[URIRef]] = defaultdict(set)
    shown: Dict[tuple, str] = {}
    for term in terms:
        for predicate in _LABEL_PREDICATES:
            for value in graph.objects(term, predicate):
                if isinstance(value, Literal) and str(value).strip():
                    key = _normalise_label(value)
                    by_label[key].add(term)
                    shown.setdefault(key, str(value))
    for key, members in sorted(by_label.items(), key=lambda item: item[0]):
        if len(members) < 2:
            continue
        ordered = sorted(members, key=str)
        for term in ordered:
            others = [str(o) for o in ordered if o != term]
            yield _finding(
                "duplicate_label", term,
                f"The label '{shown[key]}' is shared with {len(others)} other term(s).",
                label=shown[key], others=others[:5], total=len(ordered),
            )


def run_lint(
    graph: Graph,
    known_iris: Optional[Set[str]] = None,
    rules: Optional[Iterable[str]] = None,
) -> List[LintFinding]:
    """Lint one graph and return its findings, ordered by severity then IRI.

    ``known_iris``: IRIs other loaded models declare, so a domain or range
    defined elsewhere is not unknown. ``rules``: restrict to these rule ids.
    """
    selected = set(rules) if rules is not None else set(RULES)
    known = set(known_iris or ()) | declared_iris(graph)
    classes = _typed(graph, _CLASS_TYPES)
    properties = _typed(graph, _PROPERTY_TYPES)
    class_set = set(classes)
    concepts = [c for c in _typed(graph, (SKOS.Concept,)) if c not in class_set]
    terms = sorted({*classes, *properties, *concepts}, key=str)

    cache: List[Any] = []

    def hierarchy() -> tuple:
        # Built once, and only when a rule that reads the hierarchy runs.
        if not cache:
            edges = _superclass_edges(graph)
            cache.append((edges, _strongly_connected_components(edges)))
        return cache[0]

    checks = (
        ({"missing_label", "missing_comment"}, lambda: _check_labels(graph, terms)),
        (
            {"property_missing_domain", "property_missing_range",
             "property_unknown_domain", "property_unknown_range"},
            lambda: _check_domains_and_ranges(graph, properties, known),
        ),
        ({"subclass_cycle"}, lambda: _check_subclass_cycles(graph, hierarchy()[1])),
        ({"unconnected_class"}, lambda: _check_unconnected_classes(graph, classes)),
        ({"invalid_datatype"}, lambda: _check_datatypes(graph, properties)),
        ({"contradictory_characteristics"}, lambda: _check_characteristics(graph, properties)),
        (
            {"disjoint_subclass"},
            lambda: _check_disjoint_subclass(graph, classes, *hierarchy()),
        ),
        ({"duplicate_label"}, lambda: _check_duplicate_labels(graph, terms)),
    )
    findings: List[LintFinding] = []
    for rule_ids, run in checks:
        if rule_ids & selected:
            findings.extend(f for f in run() if f.rule_id in selected)

    # One finding per (rule, IRI): the key a decision is stored under.
    unique: Dict[tuple, LintFinding] = {}
    for finding in findings:
        unique.setdefault((finding.rule_id, finding.iri), finding)
    order = {severity: index for index, severity in enumerate(SEVERITIES)}
    return sorted(
        unique.values(),
        key=lambda f: (order.get(f.severity, len(order)), f.rule_id, f.iri),
    )
