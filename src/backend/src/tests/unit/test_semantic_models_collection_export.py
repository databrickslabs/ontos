"""
Unit tests for SemanticModelsManager collection RDF export.

Regression coverage for the 404-on-download bug: in-app created (modifiable)
collections such as business glossaries are stored only as triples in the
rdf_triples table, never as uploaded files. Exporting must generate RDF from
those persisted triples rather than relying on a possibly-unhydrated in-memory
graph context.
"""
import pytest
from rdflib import ConjunctiveGraph

from src.controller.semantic_models_manager import SemanticModelsManager


@pytest.fixture
def manager(db_session):
    """A SemanticModelsManager backed by the in-memory test session."""
    return SemanticModelsManager(db=db_session)


class TestCollectionExport:
    def _create_glossary_with_concept(self, manager):
        collection = manager.create_collection(
            label="NEBW Export Glossary",
            collection_type="glossary",
            is_editable=True,
            created_by="tester@example.com",
        )
        iri = collection["iri"]
        manager.create_concept(
            collection_iri=iri,
            label="Customer",
            definition="A person or organization that buys goods or services.",
            created_by="tester@example.com",
        )
        return iri

    def test_export_turtle_from_persisted_triples(self, manager):
        """Turtle export reflects the persisted concept triples."""
        iri = self._create_glossary_with_concept(manager)

        ttl = manager.export_collection_as_turtle(iri)

        assert ttl and isinstance(ttl, str)
        assert "Customer" in ttl

    def test_export_survives_empty_in_memory_context(self, manager):
        """Export must not 404 when the in-memory graph context is empty/stale.

        Simulates the reported bug by wiping the in-memory graph after the
        collection is persisted; the DB triples are the source of truth so the
        export still succeeds.
        """
        iri = self._create_glossary_with_concept(manager)

        # Drop everything the manager holds in memory.
        manager._graph = ConjunctiveGraph()

        ttl = manager.export_collection_as_turtle(iri)
        assert "Customer" in ttl

        rdfxml = manager.export_collection_as_rdfxml(iri)
        assert rdfxml and "Customer" in rdfxml

    def test_export_unknown_collection_raises(self, manager):
        """A genuinely missing collection still raises (→ 404 at the route)."""
        with pytest.raises(ValueError):
            manager.export_collection_as_turtle("urn:glossary:does-not-exist")

    def test_export_leaves_out_superseded_concept_versions(self, manager, db_session):
        """Triples owned by a non-current concept version must not be exported."""
        from src.db_models.concept_versions import ConceptVersionDb
        from src.db_models.rdf_triples import RdfTripleDb

        iri = self._create_glossary_with_concept(manager)
        old = ConceptVersionDb(iri=f"{iri}#customer", version=1, is_current=False)
        db_session.add(old)
        db_session.flush()
        db_session.add(RdfTripleDb(
            subject_uri=f"{iri}#customer",
            predicate_uri="http://www.w3.org/2004/02/skos/core#prefLabel",
            object_value="SupersededCustomerLabel",
            object_is_uri=False,
            context_name=iri,
            concept_version_id=old.id,
        ))
        db_session.flush()

        ttl = manager.export_collection_as_turtle(iri)
        assert "Customer" in ttl
        assert "SupersededCustomerLabel" not in ttl
