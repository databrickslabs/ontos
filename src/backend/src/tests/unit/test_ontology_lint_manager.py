"""Ontology lint through SemanticModelsManager: third-party scope, persisted
decisions (accept / dismiss / reopen) and clean-up."""

import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import OWL, RDF, RDFS

from src.controller.semantic_models_manager import SemanticModelsManager
from src.models.semantic_models import SemanticModelCreate

TTL = """
@prefix : <http://example.com/lint#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:A a owl:Class ; rdfs:label "A" ; rdfs:comment "a" .
:B a owl:Class ; rdfs:comment "b" ; rdfs:subClassOf :A .
"""
B_IRI = "http://example.com/lint#B"


@pytest.fixture
def manager(db_session, tmp_path):
    data_dir = tmp_path / "sm"
    (data_dir / "taxonomies").mkdir(parents=True)
    return SemanticModelsManager(db=db_session, data_dir=data_dir)


def _custom_collection(manager, label="Lint Me"):
    coll = manager.create_collection(label=label, collection_type="ontology", created_by="t@x")
    graph = manager._graph.get_context(URIRef(coll["iri"]))
    graph.parse(data=TTL, format="turtle")
    return coll["iri"]


def _rules(result):
    return {(f["rule_id"], f["iri"]): f for f in result["findings"]}


def test_a_custom_collection_is_linted(manager):
    iri = _custom_collection(manager)
    result = manager.lint_collection(iri)
    assert result["excluded"] is False and result["third_party"] is False
    found = _rules(result)
    assert ("missing_label", B_IRI) in found
    finding = found[("missing_label", B_IRI)]
    assert finding["state"] == "open" and finding["severity"] == "warning"
    assert finding["name"] == "B"
    assert result["summary"]["open"] == len(result["findings"])
    assert result["summary"]["by_severity"]["warning"] >= 1


def test_an_unknown_collection_is_none(manager):
    assert manager.lint_collection("urn:glossary:nope") is None


def test_a_dismissal_survives_a_rerun_and_a_restart_and_can_be_reopened(manager, db_session):
    iri = _custom_collection(manager)
    manager.set_lint_decision(iri, "missing_label", B_IRI, "dismiss", "fine here", "ann@x")

    assert ("missing_label", B_IRI) not in _rules(manager.lint_collection(iri))
    again = manager.lint_collection(iri, include_dismissed=True)
    kept = _rules(again)[("missing_label", B_IRI)]
    assert kept["state"] == "dismissed" and kept["note"] == "fine here"
    assert kept["decided_by"] == "ann@x" and again["summary"]["dismissed"] == 1

    # A restart: a new manager over the same database sees the same decision.
    restarted = SemanticModelsManager(db=db_session, data_dir=manager._data_dir)
    restarted._graph.get_context(URIRef(iri)).parse(data=TTL, format="turtle")
    assert ("missing_label", B_IRI) not in _rules(restarted.lint_collection(iri))

    manager.set_lint_decision(iri, "missing_label", B_IRI, "reopen", None, "ann@x")
    reopened = _rules(manager.lint_collection(iri))[("missing_label", B_IRI)]
    assert reopened["state"] == "open" and reopened["note"] is None


def test_an_accepted_finding_stays_listed_with_its_state(manager):
    iri = _custom_collection(manager)
    manager.set_lint_decision(iri, "missing_label", B_IRI, "accept", None, "ann@x")
    result = manager.lint_collection(iri)
    assert _rules(result)[("missing_label", B_IRI)]["state"] == "accepted"
    assert result["summary"]["accepted"] == 1
    assert "missing_label" not in result["summary"]["by_rule"]


def test_a_decision_changes_from_accepted_to_dismissed_in_place(manager):
    iri = _custom_collection(manager)
    manager.set_lint_decision(iri, "missing_label", B_IRI, "accept", "n1", "a@x")
    out = manager.set_lint_decision(iri, "missing_label", B_IRI, "dismiss", "n2", "b@x")
    assert out["state"] == "dismissed" and out["note"] == "n2" and out["decided_by"] == "b@x"
    from src.db_models.ontology_lint import OntologyLintDecisionDb
    assert manager._db.query(OntologyLintDecisionDb).count() == 1


def test_a_decision_is_scoped_to_its_model_rule_and_iri(manager):
    one, two = _custom_collection(manager, "One"), _custom_collection(manager, "Two")
    c_iri = "http://example.com/lint#C"
    for coll in (one, two):
        # C has neither a label nor a comment: two findings on one IRI.
        manager._graph.get_context(URIRef(coll)).add(
            (URIRef(c_iri), RDF.type, OWL.Class))
        manager._graph.get_context(URIRef(coll)).add(
            (URIRef(c_iri), RDFS.subClassOf, URIRef("http://example.com/lint#A")))
    manager.set_lint_decision(one, "missing_label", c_iri, "dismiss", None, "a@x")
    found_one, found_two = (_rules(manager.lint_collection(c)) for c in (one, two))
    assert ("missing_label", c_iri) not in found_one      # dismissed in this model
    assert ("missing_comment", c_iri) in found_one        # the other rule stays open
    assert ("missing_label", B_IRI) in found_one          # the same rule on another IRI
    assert ("missing_label", c_iri) in found_two          # the same finding in another model


def test_a_decision_validates_collection_rule_and_action(manager):
    iri = _custom_collection(manager)
    for args, code in (
        (("urn:glossary:nope", "missing_label", B_IRI, "dismiss"), "unknown_collection"),
        ((iri, "no_such_rule", B_IRI, "dismiss"), "unknown_rule"),
        ((iri, "missing_label", B_IRI, "delete"), "unknown_action"),
        ((iri, "missing_label", "x", "dismiss"), "unknown_finding"),
        ((iri, "missing_comment", B_IRI, "accept"), "unknown_finding"),
    ):
        with pytest.raises(ValueError, match=code):
            manager.set_lint_decision(*args, None, "a@x")


def test_deleting_a_collection_removes_its_decisions(manager):
    from src.db_models.ontology_lint import OntologyLintDecisionDb
    iri = _custom_collection(manager)
    manager.set_lint_decision(iri, "missing_label", B_IRI, "dismiss", None, "a@x")
    assert manager._db.query(OntologyLintDecisionDb).count() == 1
    manager.delete_collection(iri, "t@x")
    assert manager._db.query(OntologyLintDecisionDb).count() == 0


def _upload(manager, name, created_by, filename="mine.ttl"):
    manager.create(SemanticModelCreate(
        name=name, format="rdfs", content_text=TTL, original_filename=filename,
    ), created_by=created_by)
    manager.rebuild_graph_from_enabled()
    return f"urn:semantic-model:{name}"


def test_an_uploaded_model_is_linted_by_default(manager):
    iri = _upload(manager, "my-model", "ann@x")
    result = manager.lint_collection(iri)
    assert result["third_party"] is False and result["excluded"] is False
    assert ("missing_label", B_IRI) in _rules(result)


@pytest.mark.parametrize("created_by,filename", [
    ("system@industry-library", "x.ttl"),
    ("ann@x", "fibo_import.ttl"),
])
def test_an_industry_library_import_is_excluded_unless_asked(manager, created_by, filename):
    iri = _upload(manager, "industry-model", created_by, filename)
    skipped = manager.lint_collection(iri)
    assert skipped["third_party"] is True and skipped["excluded"] is True
    assert skipped["findings"] == []
    asked = manager.lint_collection(iri, include_third_party=True)
    assert asked["excluded"] is False and ("missing_label", B_IRI) in _rules(asked)


def test_a_bundled_taxonomy_is_third_party(db_session, tmp_path):
    data_dir = tmp_path / "sm"
    (data_dir / "taxonomies").mkdir(parents=True)
    (data_dir / "taxonomies" / "std.ttl").write_text(TTL)
    manager = SemanticModelsManager(db=db_session, data_dir=data_dir)
    result = manager.lint_collection("urn:taxonomy:std")
    assert result is not None and result["third_party"] and result["excluded"]
    assert manager.lint_collection("urn:taxonomy:std", include_third_party=True)["findings"]


def test_a_class_declared_in_another_model_is_not_unknown(manager):
    iri = _custom_collection(manager)
    manager._graph.get_context(URIRef("urn:glossary:other")).parse(data="""
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        <http://other.org/Person> a owl:Class .""", format="turtle")
    manager._graph.get_context(URIRef(iri)).parse(data="""
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
        <http://example.com/lint#owns> a owl:ObjectProperty ;
            rdfs:domain <http://other.org/Person> ; rdfs:range <http://example.com/lint#A> .""",
        format="turtle")
    rules = {rule for rule, _ in _rules(manager.lint_collection(iri))}
    assert "property_unknown_domain" not in rules


def test_a_custom_collection_named_like_a_bundled_source_is_not_third_party(
    manager, monkeypatch
):
    iri = _custom_collection(manager, "Ontos Ontology")
    key = next(c for c in manager.get_collections() if c["iri"] == iri)["source_key"]
    monkeypatch.setattr(manager, "_system_source_names_of", lambda _rows: {key})
    result = manager.lint_collection(iri)
    assert result["third_party"] is False and result["excluded"] is False
    assert ("missing_label", B_IRI) in _rules(result)


def test_the_lint_reads_a_private_copy_of_the_collection(manager):
    iri = _custom_collection(manager)
    live = manager._graph.get_context(URIRef(iri))
    snapshot = manager._lint_snapshot(iri)
    assert snapshot is not live and set(snapshot) == set(live)
    live.add((URIRef(B_IRI), RDFS.label, Literal("later")))
    assert (URIRef(B_IRI), RDFS.label, Literal("later")) not in snapshot


def test_a_read_that_hits_a_concurrent_edit_is_tried_again(manager):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("Set changed size during iteration")
        return "ok"

    assert manager._read_stable(flaky) == "ok" and len(calls) == 3
    with pytest.raises(RuntimeError):
        manager._read_stable(lambda: (_ for _ in ()).throw(RuntimeError("x")), attempts=2)


def test_one_scan_for_the_known_iris_serves_every_collection(manager, monkeypatch):
    from src.controller import ontology_lint

    first, second = _custom_collection(manager, "One"), _custom_collection(manager, "Two")
    scans = []
    real = ontology_lint.declared_iris
    # A run also reads its own (small) graph; count the scans of the whole store.
    def counting(graph):
        if graph is manager._graph:
            scans.append(1)
        return real(graph)

    monkeypatch.setattr(ontology_lint, "declared_iris", counting)
    known = manager.lint_known_iris()
    manager.lint_collection(first, known_iris=known)
    manager.lint_collection(second, known_iris=known)
    assert len(scans) == 1


def test_two_first_decisions_on_one_finding_do_not_fail(manager, monkeypatch):
    """The loser of the race on the unique key updates the winner's row."""
    from sqlalchemy.orm import Query

    from src.db_models.ontology_lint import OntologyLintDecisionDb
    from src.repositories.ontology_lint_repository import ontology_lint_repo

    iri = _custom_collection(manager)
    manager.set_lint_decision(iri, "missing_label", B_IRI, "accept", "winner", "a@x")
    real_first, calls = Query.first, []

    def blind_first(self):
        # The loser looked before the winner committed: it saw no row.
        calls.append(1)
        return None if len(calls) == 1 else real_first(self)

    monkeypatch.setattr(Query, "first", blind_first)
    row = ontology_lint_repo.set_decision(
        manager._db, model_iri=iri, rule_id="missing_label", iri=B_IRI,
        status="dismissed", note="loser", decided_by="b@x",
    )
    assert row.status == "dismissed" and row.note == "loser"
    assert manager._db.query(OntologyLintDecisionDb).count() == 1


def test_an_ontology_saved_by_the_generator_is_linted_by_default(manager):
    # What the ontology generator's save does: a custom collection, then the
    # generated Turtle imported into it.
    coll = manager.create_collection(label="Generated", collection_type="ontology",
                                     created_by="ann@x")
    manager.import_rdf_to_collection(
        collection_iri=coll["iri"], content=TTL, format="turtle", imported_by="ann@x",
        default_status="draft",
    )
    result = manager.lint_collection(coll["iri"])
    assert result["third_party"] is False and result["excluded"] is False
    assert ("missing_label", B_IRI) in _rules(result)


def test_an_imported_source_with_no_model_row_is_third_party(manager):
    # A graph context registered as imported: neither a custom collection
    # nor an uploaded model.
    manager._graph.get_context(URIRef("urn:ontology:linked")).parse(data=TTL, format="turtle")
    manager._register_sources_as_collections()
    entry = next(c for c in manager.get_collections() if c["iri"] == "urn:ontology:linked")
    assert entry["source_type"] == "imported"
    result = manager.lint_collection("urn:ontology:linked")
    assert result["third_party"] is True and result["excluded"] is True


def test_a_third_party_vocabulary_over_the_size_limit_is_not_linted(manager, monkeypatch):
    from src.controller import ontology_lint

    big = _upload(manager, "industry-big", "system@industry-library")
    own = _custom_collection(manager)
    size = len(manager._graph.get_context(URIRef(big)))
    monkeypatch.setattr(ontology_lint, "THIRD_PARTY_MAX_TRIPLES", size - 1)
    asked = manager.lint_collection(big, include_third_party=True)
    assert asked["too_large"] is True and asked["excluded"] is True
    assert asked["triples"] == size and asked["max_triples"] == size - 1
    assert asked["findings"] == []
    # The user's own models have no limit.
    mine = manager.lint_collection(own)
    assert len(manager._graph.get_context(URIRef(own))) > size - 1
    assert mine["too_large"] is False and ("missing_label", B_IRI) in _rules(mine)
    # At the limit it is linted.
    monkeypatch.setattr(ontology_lint, "THIRD_PARTY_MAX_TRIPLES", size)
    at_limit = manager.lint_collection(big, include_third_party=True)
    assert at_limit["too_large"] is False and at_limit["findings"]


def test_a_decision_on_a_per_term_rule_does_not_copy_or_lint_the_collection(manager, monkeypatch):
    iri = _custom_collection(manager)
    from src.controller import ontology_lint

    def fail(*args, **kwargs):
        raise AssertionError("the whole collection was read")

    monkeypatch.setattr(manager, "_lint_snapshot", fail)
    monkeypatch.setattr(ontology_lint, "run_lint", fail)
    out = manager.set_lint_decision(iri, "missing_label", B_IRI, "dismiss", None, "a@x")
    assert out["state"] == "dismissed"
    # A non-finding is still refused.
    with pytest.raises(ValueError, match="unknown_finding"):
        manager.set_lint_decision(iri, "missing_comment", B_IRI, "accept", None, "a@x")


def test_a_decision_on_a_whole_graph_rule_still_checks_the_finding(manager):
    cycle = TTL + ":X a owl:Class ; rdfs:subClassOf :Y . :Y a owl:Class ; rdfs:subClassOf :X ."
    coll = manager.create_collection(label="Cycle", collection_type="ontology", created_by="t@x")
    manager._graph.get_context(URIRef(coll["iri"])).parse(data=cycle, format="turtle")
    x_iri = "http://example.com/lint#X"
    out = manager.set_lint_decision(coll["iri"], "subclass_cycle", x_iri, "accept", None, "a@x")
    assert out["state"] == "accepted"
    with pytest.raises(ValueError, match="unknown_finding"):
        manager.set_lint_decision(coll["iri"], "subclass_cycle", B_IRI, "accept", None, "a@x")
