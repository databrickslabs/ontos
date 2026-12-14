"""
Unit tests for user-defined asset-type relationship CRUD.

Relationships were previously read-only, loaded only from the Ontos RDF. These
tests cover the new write path: user-defined relationships persist as
owl:ObjectProperty triples in a dedicated context and become visible through the
existing get_relationships() read path, while Ontos-RDF relationships stay
read-only.
"""
import pytest
from pydantic import ValidationError

from src.controller.semantic_models_manager import SemanticModelsManager
from src.controller.ontology_schema_manager import OntologySchemaManager
from src.models.ontology_schema import (
    RelationshipDefinitionCreate,
    RelationshipDefinitionUpdate,
)

ONTOS = "http://ontos.app/ontology#"
SOURCE = f"{ONTOS}DataProduct"
TARGET = f"{ONTOS}DataDomain"


@pytest.fixture
def manager(db_session):
    smm = SemanticModelsManager(db=db_session)
    return OntologySchemaManager(smm)


class TestRelationshipCrud:
    def test_create_relationship_appears_in_reads(self, manager):
        created = manager.create_relationship(
            RelationshipDefinitionCreate(
                source_type_iri=SOURCE,
                target_type_iri=TARGET,
                label="Owned By Domain",
                cardinality="0..*",
            ),
            created_by="tester@example.com",
        )
        assert created.property_iri.startswith("urn:ontos:custom-property:")
        assert created.property_name == "ownedByDomain"
        assert created.source_type_iri == SOURCE
        assert created.target_type_iri == TARGET

        # Visible as an outgoing relationship on the source type.
        rels = manager.get_relationships(SOURCE)
        assert any(r.property_iri == created.property_iri for r in rels.outgoing)
        # And as an incoming relationship on the target type.
        incoming = manager.get_relationships(TARGET)
        assert any(r.property_iri == created.property_iri for r in incoming.incoming)

        # Listed as a custom relationship.
        assert any(r.property_iri == created.property_iri for r in manager.list_custom_relationships())

    def test_create_rejects_unknown_class(self, manager):
        with pytest.raises(ValueError):
            manager.create_relationship(
                RelationshipDefinitionCreate(
                    source_type_iri=f"{ONTOS}NotARealClass",
                    target_type_iri=TARGET,
                    label="Bad",
                )
            )

    def test_update_relationship(self, manager):
        created = manager.create_relationship(
            RelationshipDefinitionCreate(
                source_type_iri=SOURCE, target_type_iri=TARGET, label="Rel One"
            )
        )
        updated = manager.update_relationship(
            created.property_iri,
            RelationshipDefinitionUpdate(label="Rel Renamed", cardinality="1..1"),
        )
        assert updated.label == "Rel Renamed"
        assert updated.cardinality == "1..1"

    def test_delete_relationship(self, manager):
        created = manager.create_relationship(
            RelationshipDefinitionCreate(
                source_type_iri=SOURCE, target_type_iri=TARGET, label="Temp Rel"
            )
        )
        manager.delete_relationship(created.property_iri)
        assert not any(
            r.property_iri == created.property_iri
            for r in manager.list_custom_relationships()
        )
        rels = manager.get_relationships(SOURCE)
        assert not any(r.property_iri == created.property_iri for r in rels.outgoing)

    def test_cannot_delete_ontos_relationship(self, manager):
        """An Ontos-RDF object property must not be deletable via this path."""
        # Grab a genuine ontology relationship, if any exist for the source type.
        rels = manager.get_relationships(SOURCE)
        ontos_rels = [r for r in rels.outgoing if r.property_iri.startswith(ONTOS)]
        if not ontos_rels:
            pytest.skip("No Ontos-RDF relationships on source type to guard against")
        with pytest.raises(ValueError):
            manager.delete_relationship(ontos_rels[0].property_iri)


class TestRelationshipCrudHardening:
    def test_writes_are_committed(self, manager, db_session, monkeypatch):
        """Writes are committed by the manager itself, not by a later graph rebuild."""
        from src.repositories.rdf_triples_repository import rdf_triples_repo

        monkeypatch.setattr(manager._smm, "rebuild_graph_from_enabled", lambda *a, **k: None)
        monkeypatch.setattr(manager, "_relationship_definition", lambda iri, lang=None: iri)
        iri = manager.create_relationship(
            RelationshipDefinitionCreate(source_type_iri=SOURCE, target_type_iri=TARGET, label="Durable")
        )
        db_session.rollback()
        assert rdf_triples_repo.list_by_subject(db_session, iri)

    def test_mint_checks_persisted_triples(self, manager):
        """A name already persisted (graph stale in this worker) gets a new IRI."""
        first = manager.create_relationship(
            RelationshipDefinitionCreate(source_type_iri=SOURCE, target_type_iri=TARGET, label="Relates To")
        )
        # Simulate a worker whose graph has not seen the first relationship.
        manager._graph.remove((None, None, None))
        assert manager._mint_property_iri(manager._smm._db, "relatesTo") != first.property_iri

    def test_supplied_property_name_is_slugified(self, manager):
        created = manager.create_relationship(
            RelationshipDefinitionCreate(
                source_type_iri=SOURCE, target_type_iri=TARGET, label="X", property_name="owned by#x/y"
            )
        )
        assert created.property_iri == "urn:ontos:custom-property:ownedByXY"
        assert created.property_name == "ownedByXY"

    def test_datatype_target_is_rejected(self, manager):
        with pytest.raises(ValueError):
            manager.create_relationship(
                RelationshipDefinitionCreate(
                    source_type_iri=SOURCE,
                    target_type_iri="http://www.w3.org/2001/XMLSchema#string",
                    label="To A Literal",
                )
            )

    def test_urn_class_iri_is_not_prefixed(self, manager):
        assert manager._resolve_class_iri("urn:glossary:x#Foo") == "urn:glossary:x#Foo"
        assert manager._resolve_class_iri("DataProduct") == SOURCE

    def test_delete_refused_while_entity_links_use_it(self, manager, db_session):
        from src.db_models.entity_relationships import EntityRelationshipDb

        created = manager.create_relationship(
            RelationshipDefinitionCreate(source_type_iri=SOURCE, target_type_iri=TARGET, label="Linked")
        )
        db_session.add(EntityRelationshipDb(
            source_type="DataProduct", source_id="p1",
            target_type="DataDomain", target_id="d1",
            relationship_type=created.property_iri,
        ))
        db_session.flush()
        with pytest.raises(ValueError, match="entity link"):
            manager.delete_relationship(created.property_iri)

    def test_cardinality_and_display_context_are_validated(self):
        with pytest.raises(ValidationError):
            RelationshipDefinitionCreate(
                source_type_iri=SOURCE, target_type_iri=TARGET, label="X", cardinality="many"
            )
        with pytest.raises(ValidationError):
            RelationshipDefinitionUpdate(display_context="foo")

    def test_entity_links_accept_custom_relationships(self, manager):
        from src.controller.entity_relationships_manager import EntityRelationshipsManager

        created = manager.create_relationship(
            RelationshipDefinitionCreate(source_type_iri=SOURCE, target_type_iri=TARGET, label="Owned By Domain")
        )
        erm = EntityRelationshipsManager.__new__(EntityRelationshipsManager)
        erm._osm = manager
        assert erm._normalize_relationship_type(created.property_iri) == created.property_iri
        assert erm._normalize_relationship_type("ownedByDomain") == created.property_iri
        assert erm._validate_relationship("DataProduct", "DataDomain", created.property_iri) == "Owned By Domain"
