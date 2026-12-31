"""Property domains/ranges: owl:unionOf is expanded to its named classes.

The single ``domain`` / ``range`` fields drop blank-node class expressions, so a
property whose domain is "Review or Complaint" used to report no domain at all.
``domains`` / ``ranges`` list every named class, which lets the graph draw it.
"""

from pathlib import Path
from unittest.mock import patch

import pytest
from rdflib import BNode, Dataset, Literal, URIRef
from rdflib.collection import Collection
from rdflib.namespace import OWL, RDF, RDFS, SKOS, XSD

from src.controller.semantic_models_manager import SemanticModelsManager

EX = "urn:ontology:test/"
CTX = URIRef("urn:ontology:test")


@pytest.fixture
def manager(db_session):
    with patch.object(SemanticModelsManager, "rebuild_graph_from_enabled", lambda self: None):
        mgr = SemanticModelsManager(db_session, data_dir=Path("/tmp/ontos-test-semantic"))
    return mgr


def _union(ctx, members, node=None):
    node = node if node is not None else BNode()
    head = BNode()
    Collection(ctx, head, members)
    ctx.add((node, OWL.unionOf, head))
    return node


@pytest.fixture
def graph(manager):
    # Like the manager's graph: queries see every named graph
    cg = Dataset(default_union=True)
    ctx = cg.get_context(CTX)
    review, complaint, booking, person = (
        URIRef(EX + n) for n in ("review", "complaint", "booking", "person")
    )
    for c in (review, complaint, booking, person):
        ctx.add((c, RDF.type, OWL.Class))

    def prop(name, kind=OWL.ObjectProperty):
        p = URIRef(EX + name)
        ctx.add((p, RDF.type, kind))
        ctx.add((p, SKOS.prefLabel, Literal(name)))
        return p

    # Union domain, named range
    submitted_by = prop("submitted-by")
    ctx.add((submitted_by, RDFS.domain, _union(ctx, [review, complaint])))
    ctx.add((submitted_by, RDFS.range, person))
    # Named domain and range
    booked_by = prop("booked-by")
    ctx.add((booked_by, RDFS.domain, booking))
    ctx.add((booked_by, RDFS.range, person))
    # Nested union, as stored after import (skolemized blank nodes), with a duplicate
    about = prop("about")
    outer = URIRef("urn:ontos:bnode:outer")
    inner = _union(ctx, [complaint, booking], URIRef("urn:ontos:bnode:inner"))
    _union(ctx, [review, inner, review], outer)
    ctx.add((about, RDFS.domain, outer))
    ctx.add((about, RDFS.range, booking))
    # Intersection names no single class: nothing is listed
    narrowed = prop("narrowed")
    inter, head = BNode(), BNode()
    Collection(ctx, head, [review, complaint])
    ctx.add((inter, OWL.intersectionOf, head))
    ctx.add((narrowed, RDFS.domain, inter))
    # Datatype property: the range is a datatype IRI, kept as is
    submitted_at = prop("submitted-at", OWL.DatatypeProperty)
    ctx.add((submitted_at, RDFS.domain, _union(ctx, [review, complaint])))
    ctx.add((submitted_at, RDFS.range, XSD.dateTime))

    manager._graph = cg
    return manager


def _listed(manager):
    return {
        c.iri.rsplit("/", 1)[-1]: c
        for c in manager._compute_all_concepts()
        if c.concept_type == "property"
    }


def test_listing_expands_a_union_domain(graph):
    c = _listed(graph)["submitted-by"]
    assert c.domain is None  # the single field still names one class only
    assert c.domains == [EX + "review", EX + "complaint"]
    assert c.ranges == [EX + "person"]


def test_listing_keeps_a_named_domain_and_range(graph):
    c = _listed(graph)["booked-by"]
    assert (c.domain, c.range) == (EX + "booking", EX + "person")
    assert (c.domains, c.ranges) == ([EX + "booking"], [EX + "person"])


def test_nested_skolemized_union_is_flattened_and_deduplicated(graph):
    c = _listed(graph)["about"]
    assert c.domains == [EX + "review", EX + "complaint", EX + "booking"]


def test_intersection_lists_no_class(graph):
    assert _listed(graph)["narrowed"].domains == []


def test_datatype_range_is_listed_as_is(graph):
    c = _listed(graph)["submitted-at"]
    assert c.domains == [EX + "review", EX + "complaint"]
    assert c.ranges == [str(XSD.dateTime)]


def test_concept_details_carry_the_expanded_ends(graph):
    c = graph.get_concept_details(EX + "submitted-by")
    assert c.domains == [EX + "review", EX + "complaint"]
    assert c.ranges == [EX + "person"]


def test_class_has_no_ends(graph):
    classes = [c for c in graph._compute_all_concepts() if c.concept_type == "class"]
    assert classes and all(c.domains == [] and c.ranges == [] for c in classes)
