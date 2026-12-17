"""The entity hierarchy lists each child once per parent (#1734).

The Relationships tree on an asset page keys a node's children by type and id.
``hasTable`` is defined for several domains, so the inverse pass got it once per
definition and listed the table's dataset twice when the dataset was at the
depth limit (not expanded, so not marked visited): React logged "Encountered two
children with the same key" for each repeated child.
"""
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from rdflib import ConjunctiveGraph, URIRef

from src.controller.entity_relationships_manager import EntityRelationshipsManager
from src.controller.ontology_schema_manager import OntologySchemaManager
from src.db_models.entity_relationships import EntityRelationshipDb

TTL = Path(__file__).resolve().parents[2] / "data" / "taxonomies" / "ontos-ontology.ttl"


@pytest.fixture(scope="module")
def osm():
    graph = ConjunctiveGraph()
    graph.get_context(URIRef(OntologySchemaManager.BASE_ONTOLOGY_CONTEXT)).parse(
        str(TTL), format="turtle")
    return OntologySchemaManager(SimpleNamespace(_graph=graph))


@pytest.fixture
def manager(osm, monkeypatch):
    manager = EntityRelationshipsManager(osm)
    # Every entity resolves: the test is about the tree, not the lookups
    monkeypatch.setattr(
        manager, "_resolve_entity", lambda db, entity_type, entity_id, req=None: {"name": entity_id})
    return manager


def _link(db, source, relationship, target):
    db.add(EntityRelationshipDb(
        source_type=source[0], source_id=source[1], target_type=target[0],
        target_id=target[1], relationship_type=relationship))


def _repeated(node):
    """(parent, child) pairs where a child is listed more than once, the whole tree."""
    counts = Counter((c.entity_type, c.entity_id) for c in node.children)
    found = [((node.entity_type, node.entity_id), k) for k, n in counts.items() if n > 1]
    for child in node.children:
        found += _repeated(child)
    return found


def test_the_hierarchy_relationship_is_defined_more_than_once(osm):
    # The precondition of the bug: without it the test below proves nothing
    table = EntityRelationshipsManager(osm)._normalize_entity_type("Table")
    inverse = osm.get_hierarchy_relationships_inverse(table)
    names = Counter(r.property_name for r in inverse)
    assert names["hasTable"] > 1


def test_a_table_lists_its_dataset_once(db_session, manager):
    _link(db_session, ("Dataset", "ds-1"), "hasTable", ("Table", "t-1"))
    _link(db_session, ("Table", "t-1"), "hasColumn", ("Column", "c-1"))
    db_session.flush()

    # The dataset is at the depth limit: it is not expanded, so not marked visited
    tree = manager.get_entity_hierarchy(db_session, "Table", "t-1", max_depth=1)

    assert sorted((c.entity_type, c.entity_id) for c in tree.children) == [
        ("Column", "c-1"), ("Dataset", "ds-1"),
    ]
    assert _repeated(tree) == []


def test_a_system_lists_each_table_once_under_each_parent(db_session, manager):
    # The asset page case: a system's tables, each in a dataset with other tables
    for t in ("t-1", "t-2"):
        _link(db_session, ("Table", t), "belongsToSystem", ("System", "sys-1"))
        _link(db_session, ("Dataset", "ds-1"), "hasTable", ("Table", t))
    db_session.flush()

    # As the tree loads a root's children (max_depth=2): datasets at the limit
    tree = manager.get_entity_hierarchy(db_session, "System", "sys-1", max_depth=2)

    assert {(c.entity_type, c.entity_id) for c in tree.children} == {("Table", "t-1"), ("Table", "t-2")}
    assert _repeated(tree) == []


def test_each_relationship_is_queried_once_per_node(db_session, manager, monkeypatch):
    # belongsToSystem is defined for many asset types: one query per property
    from src.controller import entity_relationships_manager as erm

    queried = []
    real = erm.entity_relationship_repo.query_filtered

    def counting(db, **kwargs):
        queried.append(kwargs["relationship_type"])
        return real(db, **kwargs)

    monkeypatch.setattr(erm.entity_relationship_repo, "query_filtered", counting)
    _link(db_session, ("Table", "t-1"), "belongsToSystem", ("System", "sys-1"))
    db_session.flush()

    manager.get_entity_hierarchy(db_session, "System", "sys-1", max_depth=1)

    assert Counter(queried)["belongsToSystem"] == 1
