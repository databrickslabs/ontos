"""Publishing a concept version leaves its accepted alignment links unowned (#2189 review).

When the scoped copy of ``publish_concept_version`` captures nothing, its safety net copies
the subject's whole current view into the new version. An accepted alignment link
(``urn:concept-alignments``) is not part of the concept: it must stay one unowned row, not be
copied into (and frozen with) a concept version.
"""
from unittest.mock import patch

from src.controller.concept_alignment.types import CONCEPT_ALIGNMENT_CONTEXT
from src.db_models.rdf_triples import RdfTripleDb
from src.repositories.rdf_triples_repository import rdf_triples_repo

from .test_versioning_ownership_invariant import (  # noqa: F401  (fixtures)
    _make_concept,
    make_collection,
    semantic_models_manager,
)

CLOSE_MATCH = "http://www.w3.org/2004/02/skos/core#closeMatch"


def _alignment_rows(db, iri):
    return (
        db.query(RdfTripleDb)
        .filter(
            RdfTripleDb.subject_uri == iri, RdfTripleDb.context_name == CONCEPT_ALIGNMENT_CONTEXT
        )
        .all()
    )


def test_the_safety_net_does_not_copy_alignment_links_into_a_version(
    client, make_collection, semantic_models_manager, db_session  # noqa: F811
):
    source = _make_concept(client, make_collection()["iri"], "Customer", "a buyer of goods")
    target = _make_concept(client, make_collection()["iri"], "Client", "a buyer of goods")
    rdf_triples_repo.add_triple(
        db_session,
        subject_uri=source,
        predicate_uri=CLOSE_MATCH,
        object_value=target,
        object_is_uri=True,
        context_name=CONCEPT_ALIGNMENT_CONTEXT,
        source_type="alignment",
        source_identifier=f"{source}|{target}",
        created_by="steward",
    )
    db_session.commit()

    # The scoped copy finds nothing: the safety net runs
    with patch.object(rdf_triples_repo, "copy_triples_to_version", return_value=0):
        r = client.post(
            "/api/semantic-models/concepts/version/publish",
            json={"iri": source, "changes": {"definition": "a person who buys goods"}},
        )
    assert r.status_code == 200, r.text

    rows = _alignment_rows(db_session, source)
    assert [(x.object_value, x.concept_version_id) for x in rows] == [(target, None)]
