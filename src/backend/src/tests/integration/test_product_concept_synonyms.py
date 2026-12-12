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
