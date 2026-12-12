"""Concept synonyms feed the product search index (#1608).

The served (current) graph's skos:altLabel values for a concept IRI are what a
product linked to that concept indexes; draft versions and other predicates don't.
"""
import uuid

from rdflib.namespace import SKOS

from src.repositories.rdf_triples_repository import rdf_triples_repo

REVENUE = f"https://example.org/onto#revenue-{uuid.uuid4().hex[:8]}"
ALT = str(SKOS.altLabel)


def test_current_alt_labels_are_returned_per_concept(db_session):
    rdf_triples_repo.add_triple(db_session, REVENUE, ALT, "sales", object_is_uri=False)
    rdf_triples_repo.add_triple(db_session, REVENUE, ALT, "turnover", object_is_uri=False)
    rdf_triples_repo.add_triple(db_session, REVENUE, str(SKOS.definition), "money in", object_is_uri=False)
    db_session.flush()

    found = rdf_triples_repo.current_objects_for_subjects(
        db_session, [REVENUE, REVENUE, "https://example.org/onto#unlinked"], ALT,
    )

    assert sorted(found[REVENUE]) == ["sales", "turnover"]
    assert "https://example.org/onto#unlinked" not in found


def test_no_subjects_no_lookup(db_session):
    assert rdf_triples_repo.current_objects_for_subjects(db_session, [], ALT) == {}


def _linked_product(db_session, iri):
    import uuid as _uuid
    from src.db_models.data_products import DataProductDb
    from src.db_models.semantic_links import EntitySemanticLinkDb
    product = DataProductDb(
        id=str(_uuid.uuid4()), api_version="v1.0.0", kind="DataProduct",
        status="active", name="Quarterly Report", version="1.0.0",
    )
    db_session.add(product)
    db_session.add(EntitySemanticLinkDb(
        entity_id=str(product.id), entity_type="data_product", iri=iri, label="Revenue",
    ))
    db_session.flush()
    return product


def test_a_synonym_finds_the_linked_product(db_session):
    """End to end through the products manager: "sales" as an altLabel of the concept
    Revenue finds the product linked to Revenue (#1608)."""
    from src.common.search_config_loader import SearchConfigLoader
    from src.controller import search_scoring
    from src.controller.data_products_manager import DataProductsManager

    revenue = f"https://example.org/onto#revenue-e2e-{uuid.uuid4().hex[:8]}"
    rdf_triples_repo.add_triple(db_session, revenue, ALT, "sales", object_is_uri=False)
    product = _linked_product(db_session, revenue)
    db_session.flush()

    manager = DataProductsManager(db=db_session)
    api = manager.get_product(product.id)
    item = manager._build_search_index_item(api)
    assert "sales" in item.tags

    config = SearchConfigLoader().load(force_reload=True)
    found = search_scoring.search_index([item], "sales", config, limit=10, offset=0, include_facets=False)
    assert [r["id"] for r in found["results"]] == [str(product.id)]

    batch = [i for i in manager.get_search_index_items() if i.id == item.id]
    assert batch and "sales" in batch[0].tags
