"""The asset types an output port can link come from the ontology, not the UI.

The relationships endpoint lists, per relationship, the asset type names that are
valid targets (declared range plus subclasses), and the validator that gates
``POST /api/entity-relationships`` decides with the same code.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest
from rdflib import ConjunctiveGraph, Literal, URIRef
from rdflib.namespace import OWL, RDF, RDFS

from src.controller.entity_relationships_manager import EntityRelationshipsManager
from src.controller.ontology_schema_manager import ONTOS, OntologySchemaManager

TTL = Path(__file__).resolve().parents[2] / "data" / "taxonomies" / "ontos-ontology.ttl"
USER_CTX = URIRef("urn:taxonomy:user-uploaded")


def _make_osm(extra=None):
    graph = ConjunctiveGraph()
    graph.get_context(URIRef(OntologySchemaManager.BASE_ONTOLOGY_CONTEXT)).parse(
        str(TTL), format="turtle"
    )
    if extra:
        extra(graph.get_context(USER_CTX))
    return OntologySchemaManager(SimpleNamespace(_graph=graph))


def _port_targets(osm):
    rels = osm.get_relationships("OutputPort")
    return {r.property_name: r.target_asset_types for r in rels.outgoing if r.target_asset_types}


@pytest.fixture(scope="module")
def osm():
    return _make_osm()


def test_port_targets_come_from_the_ontology(osm):
    targets = _port_targets(osm)

    assert targets["portHasTable"] == ["Table"]
    assert targets["portHasDataset"] == ["Dataset"]
    assert targets["portHasEndpoint"] == ["API Endpoint"]
    assert targets["portHasModel"] == ["ML Model"]
    # A Metric View is a View, so a port delivers it through portHasView
    assert targets["portHasView"] == ["View", "Metric View"]


def test_container_types_are_not_targets(osm):
    offered = {name for names in _port_targets(osm).values() for name in names}
    assert not offered & {"Schema", "Catalog"}


@pytest.mark.parametrize("target, expected", [
    ("View", True),
    ("Metric View", True),
    ("Schema", False),
    ("Table", False),
])
def test_validator_and_endpoint_agree_on_portHasView(osm, target, expected):
    offered = target in _port_targets(osm)["portHasView"]
    assert offered is expected

    manager = EntityRelationshipsManager(osm)
    if expected:
        assert manager._validate_relationship("OutputPort", target, "portHasView")
    else:
        with pytest.raises(ValueError):
            manager._validate_relationship("OutputPort", target, "portHasView")


def test_validator_rejects_a_schema_on_every_port_predicate(osm):
    manager = EntityRelationshipsManager(osm)
    for predicate in _port_targets(osm):
        with pytest.raises(ValueError):
            manager._validate_relationship("OutputPort", "Schema", predicate)


def test_a_deeper_subclass_is_a_valid_target():
    def add(ctx):
        sub = ONTOS.CertifiedMetricView
        ctx.add((sub, RDF.type, RDFS.Class))
        ctx.add((sub, RDFS.subClassOf, ONTOS.MetricView))
        ctx.add((sub, RDFS.label, Literal("Certified Metric View", lang="en")))
        ctx.add((sub, ONTOS.modelTier, Literal("asset")))

    osm = _make_osm(add)
    # The deeper subclass is not an asset type of the base ontology, so the picker
    # does not list it, but the validator follows the whole chain.
    assert "Certified Metric View" not in _port_targets(osm)["portHasView"]
    EntityRelationshipsManager(osm)._validate_relationship(
        "OutputPort", "CertifiedMetricView", "portHasView"
    )


def test_a_new_port_property_is_offered_without_a_frontend_change():
    def add(ctx):
        prop = ONTOS.portHasNotebook
        ctx.add((prop, RDF.type, OWL.ObjectProperty))
        ctx.add((prop, RDFS.label, Literal("port has notebook", lang="en")))
        ctx.add((prop, RDFS.domain, ONTOS.OutputPort))
        ctx.add((prop, RDFS.range, ONTOS.Notebook))

    osm = _make_osm(add)

    assert _port_targets(osm)["portHasNotebook"] == ["Notebook"]
    assert EntityRelationshipsManager(osm)._validate_relationship(
        "OutputPort", "Notebook", "portHasNotebook"
    )
