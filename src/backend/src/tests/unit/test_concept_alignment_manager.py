"""Concept alignment (#2189): candidates from the real concept list, accept/reject persistence,
embeddings when present and the lexical fallback when not."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from rdflib import RDF, URIRef

from src.controller.concept_alignment.types import CONCEPT_ALIGNMENT_CONTEXT, LINK_TYPE_IRIS
from src.controller.concept_alignment_manager import AlignmentError, ConceptAlignmentManager
from src.controller.semantic_models_manager import SemanticModelsManager
from src.db_models.concept_alignments import ConceptAlignmentDecisionDb
from src.db_models.rdf_triples import RdfTripleDb

MINE = "urn:glossary:mine"
FIBO = "urn:semantic-model:fibo"
BUNDLED = "urn:taxonomy:industry"

TTL_MINE = """
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ex: <http://mine/> .
ex:Customer a skos:Concept ; skos:prefLabel "Customer" ; skos:altLabel "Client" ;
  skos:definition "A person or company that buys goods or services from the business" .
ex:Account a skos:Concept ; skos:prefLabel "Account" ;
  skos:definition "A bank account holding customer deposits and balances" .
ex:Vendor a skos:Concept ; skos:prefLabel "Vendor" ;
  skos:definition "A company that supplies goods to the business" .
"""
TTL_FIBO = """
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ex: <http://fibo/> .
ex:Customer a skos:Concept ; skos:prefLabel "Customer" ; skos:altLabel "Client" ;
  skos:definition "A person or company that buys goods or services from a business" .
ex:Account a skos:Concept ; skos:prefLabel "Account" ;
  skos:definition "A company record in the sales CRM for a prospect or lead" .
ex:Savings a skos:Concept ; skos:prefLabel "Savings Account" ; skos:broader ex:Account .
"""
TTL_BUNDLED = """
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ex: <http://bundled/> .
ex:Supplier a skos:Concept ; skos:prefLabel "Supplier" ;
  skos:definition "A company that supplies goods to the business" .
"""


@pytest.fixture
def smm(db_session, tmp_path):
    with patch.object(SemanticModelsManager, "rebuild_graph_from_enabled", lambda self: None):
        m = SemanticModelsManager(db_session, data_dir=tmp_path)
    for ctx, ttl in ((MINE, TTL_MINE), (FIBO, TTL_FIBO), (BUNDLED, TTL_BUNDLED)):
        m._graph.get_context(URIRef(ctx)).parse(data=ttl, format="turtle")
    m.bundled_taxonomy_names = lambda: ["industry"]
    m.get_collections = lambda **k: [
        {"iri": c, "label": c.rsplit(":", 1)[-1].title()} for c in (MINE, FIBO, BUNDLED)
    ]
    m._cached_concepts = None
    m._ensure_caches_warm = lambda: False
    m.get_concepts_by_taxonomy = lambda *a, **k: m._compute_all_concepts()
    m.__dict__["_cache"] = {}
    # a stable concept list, as after a graph rebuild
    m._cached_concepts = m._compute_all_concepts()
    return m


@pytest.fixture(autouse=True)
def _fresh_engine_cache():
    ConceptAlignmentManager._cache = None
    yield
    ConceptAlignmentManager._cache = None


def _mgr(db, smm, search=None):
    return ConceptAlignmentManager(db, smm, search)


def _semantic_search(sims):
    backend = SimpleNamespace(
        semantic_enabled=True,
        vector_rank=MagicMock(return_value=[(f"glossary-term::{i}", s) for i, s in sims.items()]),
    )
    return SimpleNamespace(backend=backend), backend


def test_candidates_come_from_other_collections_and_bundled_ontologies(db_session, smm):
    got = _mgr(db_session, smm).suggest_for_concept("http://mine/Customer")
    top = got.suggestions[0]
    assert top.target_iri == "http://fibo/Customer"
    assert top.target_origin == "collection" and top.target_collection_iri == FIBO
    assert [s.target_iri for s in got.suggestions if s.target_iri.startswith("http://mine/")] == []
    # the lexical fallback says so
    assert got.run.embedding_used is False and got.run.embedding_skipped == "embeddings_unavailable"
    by = {s.name: s for s in top.signals}
    assert by["label"].informative and by["synonym"].informative and by["definition"].informative
    assert not by["parent"].informative and by["parent"].reason_code == "no_parents"
    assert not by["embedding"].informative and by["embedding"].reason_code == "no_embedding"
    assert top.evidence_coverage == pytest.approx(0.70)


def test_the_run_reports_the_candidates_scored_not_every_concept(db_session, smm):
    got = _mgr(db_session, smm).suggest_for_concept("http://mine/Customer")
    # Customer of the other collection only: the same collection and unrelated names are not
    # candidates (the concept list holds every concept of the three collections)
    assert got.run.candidates_considered == 1


def test_collections_are_listed_once_per_concept_list(db_session, smm):
    """The collections and bundled names are cached with the engine: a cache hit lists nothing."""
    real = smm.get_collections
    listed, bundled = [], []
    smm.get_collections = lambda **k: listed.append(1) or real(**k)
    smm.bundled_taxonomy_names = lambda: bundled.append(1) or ["industry"]
    m = _mgr(db_session, smm)
    first = m.suggest_for_concept("http://mine/Customer")
    m.suggest_for_concept("http://mine/Vendor")
    m.suggest_for_collection(MINE)
    assert listed == [1] and bundled == [1]
    assert first.suggestions[0].target_collection == "Fibo"
    # a new concept list (after a rebuild, or a collection rename) lists them again
    smm._cached_concepts = smm._compute_all_concepts()
    m.suggest_for_concept("http://mine/Customer")
    assert listed == [1, 1]


def test_bundled_ontology_is_a_target_when_embeddings_say_so(db_session, smm):
    search, backend = _semantic_search({"http://bundled/Supplier": 0.91})
    got = _mgr(db_session, smm, search).suggest_for_concept("http://mine/Vendor")
    assert [s.target_iri for s in got.suggestions] == ["http://bundled/Supplier"]
    s = got.suggestions[0]
    assert s.target_origin == "bundled"
    assert {x.name: x for x in s.signals}["embedding"].score == 0.91
    assert got.run.embedding_used is True and got.run.embedding_skipped is None
    kwargs = backend.vector_rank.call_args.kwargs
    assert kwargs["type_filter"] == "glossary-term" and kwargs["allowed_features"] == [
        "semantic-models"
    ]


def test_without_embeddings_the_same_pair_is_not_suggested(db_session, smm):
    got = _mgr(db_session, smm).suggest_for_concept("http://mine/Vendor")
    assert got.suggestions == []


def test_a_failing_embedding_endpoint_degrades_to_lexical(db_session, smm):
    backend = SimpleNamespace(
        semantic_enabled=True, vector_rank=MagicMock(side_effect=RuntimeError("boom"))
    )
    got = _mgr(db_session, smm, SimpleNamespace(backend=backend)).suggest_for_concept(
        "http://mine/Customer"
    )
    assert got.suggestions and got.run.embedding_used is False


def test_same_name_different_meaning_is_demoted_not_hidden(db_session, smm):
    got = _mgr(db_session, smm).suggest_for_concept("http://mine/Account")
    s = next(x for x in got.suggestions if x.target_iri == "http://fibo/Account")
    assert s.link_type == "skos:closeMatch"
    assert [d.code for d in s.demotions] == ["same_name_different_definition"]
    # the broader "Account" of another collection is offered for the more specific "Savings Account"
    got2 = _mgr(db_session, smm).suggest_for_concept("http://fibo/Savings")
    broad = next(x for x in got2.suggestions if x.target_iri == "http://mine/Account")
    assert broad.link_type == "skos:broadMatch"


def test_unknown_concept_is_a_coded_error(db_session, smm):
    with pytest.raises(AlignmentError) as e:
        _mgr(db_session, smm).suggest_for_concept("http://mine/Nope")
    assert e.value.code == "concept_not_found" and e.value.status == 404


class TestFullContextNames:
    """Collections are told apart by their full graph name, not the short key after
    ``urn:<kind>:``, which graphs of different kinds can share."""

    TTL = """
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ex: <http://{ns}/> .
ex:Supplier a skos:Concept ; skos:prefLabel "Supplier" ;
  skos:definition "A company that supplies goods to the business" .
"""

    def _add(self, smm, context, ns, label=None):
        smm._graph.get_context(URIRef(context)).parse(data=self.TTL.format(ns=ns), format="turtle")
        listed = smm.get_collections()
        smm.get_collections = lambda **k: [
            *listed,
            {"iri": context, "label": label or context.rsplit(":", 1)[-1].title()},
        ]
        smm._cached_concepts = smm._compute_all_concepts()

    def test_a_user_collection_named_like_a_bundled_ontology_is_not_bundled(self, db_session, smm):
        self._add(smm, "urn:glossary:industry", "usr", "My industry")
        search, _ = _semantic_search({"http://bundled/Supplier": 0.91, "http://usr/Supplier": 0.91})
        got = _mgr(db_session, smm, search).suggest_for_concept("http://mine/Vendor")
        by = {s.target_iri: s for s in got.suggestions}
        assert by["http://bundled/Supplier"].target_origin == "bundled"
        assert by["http://bundled/Supplier"].target_collection_iri == BUNDLED
        mine = by["http://usr/Supplier"]
        assert mine.target_origin == "collection"
        assert mine.target_collection_iri == "urn:glossary:industry"
        assert mine.target_collection == "My industry"

    def test_a_collection_page_lists_only_its_own_kind(self, db_session, smm):
        self._add(smm, "urn:glossary:industry", "usr")
        search, _ = _semantic_search({"http://mine/Vendor": 0.91})
        m = _mgr(db_session, smm, search)
        got = m.suggest_for_collection("urn:glossary:industry")
        assert got.concepts_total == 1
        assert [i.concept_iri for i in got.items] == ["http://usr/Supplier"]
        assert m.suggest_for_collection(BUNDLED).concepts_total == 1

    def test_a_user_collection_named_like_an_internal_one_is_aligned(self, db_session, smm):
        self._add(smm, "urn:taxonomy:ontos-ontology", "app")  # the app's own ontology
        self._add(smm, "urn:glossary:ontos-ontology", "usr")
        search, _ = _semantic_search({"http://usr/Supplier": 0.91, "http://app/Supplier": 0.91})
        got = _mgr(db_session, smm, search).suggest_for_concept("http://mine/Vendor")
        iris = [s.target_iri for s in got.suggestions]
        assert "http://usr/Supplier" in iris
        assert "http://app/Supplier" not in iris  # the internal graph is still left out


class TestAccept:
    def test_writes_the_typed_link_and_remembers_the_decision(self, db_session, smm):
        m = _mgr(db_session, smm)
        smm.learn_concept_alignment = MagicMock()
        row = m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        assert row.decision == "accepted" and row.link_type == "skos:exactMatch"
        triple = (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).one()
        )
        assert triple.subject_uri == "http://mine/Customer"
        assert triple.predicate_uri == LINK_TYPE_IRIS[row.link_type]
        assert triple.object_value == "http://fibo/Customer" and triple.object_is_uri
        smm.learn_concept_alignment.assert_called_once_with(
            "http://mine/Customer", LINK_TYPE_IRIS[row.link_type], "http://fibo/Customer"
        )
        stored = db_session.query(ConceptAlignmentDecisionDb).one()
        assert stored.decided_by == "ann" and stored.evidence["signals"]

    def test_the_steward_can_pick_another_type(self, db_session, smm):
        row = _mgr(db_session, smm).accept(
            "http://mine/Customer", "http://fibo/Customer", "skos:broadMatch", "ann"
        )
        assert row.link_type == "skos:broadMatch"

    def test_an_accepted_pair_is_not_suggested_again(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        got = m.suggest_for_concept("http://mine/Customer")
        assert "http://fibo/Customer" not in [s.target_iri for s in got.suggestions]
        assert [a.target_iri for a in got.accepted] == ["http://fibo/Customer"]
        assert got.accepted[0].target_label == "Customer"

    def test_accepting_twice_is_idempotent(self, db_session, smm):
        m = _mgr(db_session, smm)
        a = m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        b = m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        assert a.id == b.id
        assert (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).count()
            == 1
        )

    def test_changing_the_type_replaces_the_link(self, db_session, smm):
        m = _mgr(db_session, smm)
        smm.forget_concept_alignment = MagicMock()
        m.accept("http://mine/Customer", "http://fibo/Customer", "skos:closeMatch", "ann")
        m.accept("http://mine/Customer", "http://fibo/Customer", "skos:exactMatch", "ann")
        triples = (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).all()
        )
        assert [t.predicate_uri for t in triples] == [LINK_TYPE_IRIS["skos:exactMatch"]]
        assert db_session.query(ConceptAlignmentDecisionDb).count() == 1
        smm.forget_concept_alignment.assert_called_once()

    def test_a_pair_below_every_band_needs_a_type(self, db_session, smm):
        with pytest.raises(AlignmentError) as e:
            _mgr(db_session, smm).accept("http://mine/Vendor", "http://fibo/Customer", None, "ann")
        assert e.value.code == "link_type_required"

    def test_bad_requests(self, db_session, smm):
        m = _mgr(db_session, smm)
        for args, code in (
            (("http://mine/Customer", "http://mine/Customer", None), "same_concept"),
            (("http://mine/Customer", "http://fibo/Customer", "skos:related"), "invalid_link_type"),
            (("http://mine/Customer", "http://nowhere/X", None), "concept_not_found"),
        ):
            with pytest.raises(AlignmentError) as e:
                m.accept(*args, "ann")
            assert e.value.code == code
        assert (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).count()
            == 0
        )

    @pytest.mark.parametrize("status", ["retired", "deprecated", "archived", "superseded"])
    def test_a_target_on_its_way_out_is_refused(self, db_session, smm, status):
        m = _mgr(db_session, smm)
        m._engine().by_iri["http://fibo/Customer"].status = status
        with pytest.raises(AlignmentError) as e:
            m.accept("http://mine/Customer", "http://fibo/Customer", "skos:exactMatch", "ann")
        assert e.value.code == "target_inactive" and e.value.params["status"] == status
        assert db_session.query(ConceptAlignmentDecisionDb).count() == 0
        assert (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).count()
            == 0
        )

    def test_a_property_and_a_class_are_not_aligned(self, db_session, smm):
        m = _mgr(db_session, smm)
        m._engine().by_iri["http://fibo/Customer"].kind = "property"
        with pytest.raises(AlignmentError) as e:
            m.accept("http://mine/Customer", "http://fibo/Customer", "skos:exactMatch", "ann")
        assert e.value.code == "target_kind_mismatch"
        assert db_session.query(ConceptAlignmentDecisionDb).count() == 0

    def test_re_accepting_puts_a_lost_triple_back(self, db_session, smm):
        m = _mgr(db_session, smm)
        a = m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        # the triple was deleted by hand (the migration's cleanup notes), the row was kept
        db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).delete()
        db_session.commit()
        smm.learn_concept_alignment = MagicMock()
        b = m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        assert a.id == b.id
        triple = (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).one()
        )
        assert (triple.subject_uri, triple.predicate_uri, triple.object_value) == (
            "http://mine/Customer",
            LINK_TYPE_IRIS[a.link_type],
            "http://fibo/Customer",
        )
        smm.learn_concept_alignment.assert_called_once_with(
            "http://mine/Customer", LINK_TYPE_IRIS[a.link_type], "http://fibo/Customer"
        )

    def test_nothing_is_written_by_listing(self, db_session, smm):
        _mgr(db_session, smm).suggest_for_concept("http://mine/Customer")
        assert db_session.query(ConceptAlignmentDecisionDb).count() == 0
        assert (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).count()
            == 0
        )

    def test_remove_takes_the_link_back_and_the_pair_returns(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        assert m.remove_accepted("http://mine/Customer", "http://fibo/Customer") is True
        assert (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).count()
            == 0
        )
        assert m.remove_accepted("http://mine/Customer", "http://fibo/Customer") is False
        got = m.suggest_for_concept("http://mine/Customer")
        assert got.suggestions[0].target_iri == "http://fibo/Customer"


class TestReject:
    def test_a_rejected_pair_is_not_suggested_again_from_either_side(self, db_session, smm):
        m = _mgr(db_session, smm)
        row = m.reject(
            "http://mine/Customer", "http://fibo/Customer", "different party role", "ann"
        )
        assert row.decision == "rejected" and row.note == "different party role"
        got = m.suggest_for_concept("http://mine/Customer")
        assert "http://fibo/Customer" not in [s.target_iri for s in got.suggestions]
        assert got.rejected_count == 1
        back = m.suggest_for_concept("http://fibo/Customer")
        assert "http://mine/Customer" not in [s.target_iri for s in back.suggestions]
        # it is persisted, not held in memory: a new manager sees it
        again = _mgr(db_session, smm).suggest_for_concept("http://mine/Customer")
        assert "http://fibo/Customer" not in [s.target_iri for s in again.suggestions]

    def test_rejecting_writes_no_link(self, db_session, smm):
        _mgr(db_session, smm).reject("http://mine/Customer", "http://fibo/Customer", None, "ann")
        assert (
            db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT).count()
            == 0
        )

    def test_reset_brings_the_pair_back(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.reject("http://mine/Customer", "http://fibo/Customer", None, "ann")
        assert m.reset_rejections("http://mine/Customer") == 1
        got = m.suggest_for_concept("http://mine/Customer")
        assert got.suggestions[0].target_iri == "http://fibo/Customer" and got.rejected_count == 0

    def test_reset_of_one_concept_leaves_the_others(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.reject("http://mine/Customer", "http://fibo/Customer", None, "ann")
        m.reject("http://mine/Account", "http://fibo/Account", None, "ann")
        assert m.reset_rejections("http://mine/Customer") == 1
        assert db_session.query(ConceptAlignmentDecisionDb).count() == 1
        assert m.reset_rejections(None) == 1

    def test_an_accepted_pair_cannot_be_rejected(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.accept("http://mine/Customer", "http://fibo/Customer", None, "ann")
        with pytest.raises(AlignmentError) as e:
            m.reject("http://mine/Customer", "http://fibo/Customer", None, "ann")
        assert e.value.code == "already_accepted" and e.value.status == 409

    def test_accept_after_reject_replaces_the_rejection(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.reject("http://mine/Customer", "http://fibo/Customer", None, "ann")
        m.accept("http://mine/Customer", "http://fibo/Customer", "skos:closeMatch", "ann")
        row = db_session.query(ConceptAlignmentDecisionDb).one()
        assert row.decision == "accepted"


class TestCollection:
    def test_lists_the_concepts_of_a_collection_with_suggestions(self, db_session, smm):
        got = _mgr(db_session, smm).suggest_for_collection(MINE)
        by = {i.concept_iri: i for i in got.items}
        assert "http://mine/Customer" in by and "http://mine/Account" in by
        assert got.concepts_total == 3 and got.concepts_checked == 3
        assert by["http://mine/Customer"].suggestions[0].target_iri == "http://fibo/Customer"
        assert got.run.embedding_used is False

    def test_pages(self, db_session, smm):
        got = _mgr(db_session, smm).suggest_for_collection(MINE, offset=1, limit=1)
        assert got.concepts_checked == 1 and got.offset == 1 and got.concepts_total == 3

    def test_large_collections_skip_the_embedding_signal(self, db_session, smm, monkeypatch):
        monkeypatch.setattr("src.controller.concept_alignment_manager.EMBEDDING_COLLECTION_MAX", 1)
        search, backend = _semantic_search({"http://bundled/Supplier": 0.9})
        got = _mgr(db_session, smm, search).suggest_for_collection(MINE)
        assert (
            got.run.embedding_used is False and got.run.embedding_skipped == "collection_too_large"
        )
        backend.vector_rank.assert_not_called()

    def test_unknown_collection(self, db_session, smm):
        with pytest.raises(AlignmentError) as e:
            _mgr(db_session, smm).suggest_for_collection("urn:glossary:none")
        assert e.value.code == "collection_not_found"

    def test_rejected_pairs_are_left_out(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.reject("http://mine/Customer", "http://fibo/Customer", None, "ann")
        got = m.suggest_for_collection(MINE)
        by = {i.concept_iri: i for i in got.items}
        assert "http://mine/Customer" not in by


def test_the_accepted_link_is_loaded_into_the_graph_and_hidden_from_concept_lists(db_session, smm):
    smm.learn_concept_alignment(
        "http://mine/Customer", LINK_TYPE_IRIS["skos:closeMatch"], "http://fibo/Customer"
    )
    ctx = smm._graph.get_context(URIRef(CONCEPT_ALIGNMENT_CONTEXT))
    assert (
        URIRef("http://mine/Customer"),
        URIRef(LINK_TYPE_IRIS["skos:closeMatch"]),
        URIRef("http://fibo/Customer"),
    ) in ctx
    assert all(c.source_context != CONCEPT_ALIGNMENT_CONTEXT for c in smm._compute_all_concepts())
    smm.forget_concept_alignment(
        "http://mine/Customer", LINK_TYPE_IRIS["skos:closeMatch"], "http://fibo/Customer"
    )
    assert len(ctx) == 0


def _stored(db_session):
    """(rows as (source, target, type), triples as (subject, predicate, object))."""
    rows = {
        (r.source_iri, r.target_iri, r.link_type, r.decision)
        for r in db_session.query(ConceptAlignmentDecisionDb).all()
    }
    triples = {
        (t.subject_uri, t.predicate_uri, t.object_value)
        for t in db_session.query(RdfTripleDb).filter_by(context_name=CONCEPT_ALIGNMENT_CONTEXT)
    }
    return rows, triples


A, B = "http://mine/Customer", "http://fibo/Customer"


class TestDirection:
    """A pair decided one way and then the other keeps its row and its triple together."""

    def test_reject_then_accept_the_other_way_then_remove(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.reject(B, A, None, "ann")
        m.accept(A, B, "skos:broadMatch", "ann")
        rows, triples = _stored(db_session)
        assert rows == {(A, B, "skos:broadMatch", "accepted")}
        assert triples == {(A, LINK_TYPE_IRIS["skos:broadMatch"], B)}
        assert m.remove_accepted(A, B) is True
        assert _stored(db_session) == (set(), set())

    def test_accept_then_accept_the_other_way_then_remove(self, db_session, smm):
        m = _mgr(db_session, smm)
        smm.forget_concept_alignment = MagicMock()
        m.accept(B, A, "skos:closeMatch", "ann")
        for link_type in ("skos:broadMatch", "skos:closeMatch"):
            m.accept(A, B, link_type, "ann")
            rows, triples = _stored(db_session)
            assert rows == {(A, B, link_type, "accepted")}
            assert triples == {(A, LINK_TYPE_IRIS[link_type], B)}
            m.accept(B, A, link_type, "ann")  # and back
            rows, triples = _stored(db_session)
            assert rows == {(B, A, link_type, "accepted")}
            assert triples == {(B, LINK_TYPE_IRIS[link_type], A)}
        # the graph was told to drop each triple that was replaced
        assert smm.forget_concept_alignment.call_args_list[0].args == (
            B,
            LINK_TYPE_IRIS["skos:closeMatch"],
            A,
        )
        assert m.remove_accepted(A, B) is True  # either direction finds it
        assert _stored(db_session) == (set(), set())

    def test_accept_the_other_way_leaves_no_old_triple_in_the_graph(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.accept(B, A, "skos:closeMatch", "ann")
        m.accept(A, B, "skos:closeMatch", "ann")
        ctx = smm._graph.get_context(URIRef(CONCEPT_ALIGNMENT_CONTEXT))
        assert set(ctx) == {(URIRef(A), URIRef(LINK_TYPE_IRIS["skos:closeMatch"]), URIRef(B))}
        m.remove_accepted(B, A)
        assert len(ctx) == 0


class TestPairLock:
    """Opposite-direction decisions at once: each one locks the unordered pair before it reads
    it (the wait itself is pinned on Postgres in test_concept_alignment_pair_lock_pg)."""

    def _spy(self, monkeypatch):
        from src.repositories import concept_alignments_repository as repo_mod

        calls = []
        repo = repo_mod.concept_alignments_repo
        real_get = repo.get_pair
        monkeypatch.setattr(repo, "lock_pair", lambda db, a, b: calls.append(("lock", {a, b})))

        def get(db, a, b):
            calls.append(("read", {a, b}))
            return real_get(db, a, b)

        monkeypatch.setattr(repo, "get_pair", get)
        return calls

    def test_accept_reject_and_remove_lock_the_pair_before_reading_it(
        self, db_session, smm, monkeypatch
    ):
        calls = self._spy(monkeypatch)
        m = _mgr(db_session, smm)
        m.accept(B, A, "skos:closeMatch", "ann")
        m.remove_accepted(A, B)
        m.reject(A, B, None, "ann")
        locks = [i for i, c in enumerate(calls) if c[0] == "lock"]
        reads = [i for i, c in enumerate(calls) if c[0] == "read"]
        assert len(locks) == 3 and all(c[1] == {A, B} for c in calls)
        # every read of the pair comes after a lock taken in the same call
        assert all(any(lk < r for lk in locks) for r in reads)
        assert calls[0][0] == "lock"

    def test_the_key_is_the_same_from_either_side(self):
        from src.repositories.concept_alignments_repository import concept_alignments_repo as r

        assert r.pair_lock_key(A, B) == r.pair_lock_key(B, A)
        assert r.pair_lock_key(A, B) != r.pair_lock_key(A, "http://other/C")

    def test_the_lock_is_a_noop_on_sqlite(self, db_session):
        from src.repositories.concept_alignments_repository import concept_alignments_repo as r

        r.lock_pair(db_session, A, B)  # no advisory locks on SQLite: nothing is sent


class TestSeenFromTheOtherEnd:
    """The accepted list names the other end of a link, whichever side it was made from."""

    SAVINGS, ACCOUNT = "http://fibo/Savings", "http://mine/Account"

    def test_a_link_made_from_the_other_side_names_the_other_concept(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.accept(self.SAVINGS, self.ACCOUNT, "skos:broadMatch", "ann")  # made from Savings
        from_account = m.suggest_for_concept(self.ACCOUNT).accepted
        assert [(d.target_label, d.concept_missing) for d in from_account] == [
            ("Savings Account", False)
        ]
        # the row still names the direction of the stored link
        assert (from_account[0].source_iri, from_account[0].target_iri) == (
            self.SAVINGS,
            self.ACCOUNT,
        )
        from_savings = m.suggest_for_concept(self.SAVINGS).accepted
        assert [d.target_label for d in from_savings] == ["Account"]

    def test_a_link_to_a_concept_that_is_gone_is_flagged(self, db_session, smm):
        m = _mgr(db_session, smm)
        m.accept(A, B, "skos:closeMatch", "ann")
        # the collection of B is deleted: the link and its row stay
        smm._graph.remove_context(smm._graph.get_context(URIRef(FIBO)))
        smm._cached_concepts = smm._compute_all_concepts()
        accepted = m.suggest_for_concept(A).accepted
        assert [(d.target_iri, d.target_label, d.concept_missing) for d in accepted] == [
            (B, None, True)
        ]
        assert m.remove_accepted(A, B) is True  # and it can still be taken back


class TestStoredScoreIsTheShownScore:
    @staticmethod
    def _signals(*a, **k):
        from src.controller.concept_alignment.types import SignalResult

        return [
            SignalResult("label", 0.0, 0.35),
            SignalResult("synonym", 0.9, 0.20, "x ~ y"),
            SignalResult("definition", 0.9, 0.15, "x ~ y"),
        ]

    def test_accept_and_reject_store_the_lifted_score(self, db_session, smm):
        from src.controller.concept_alignment.scoring import informative_score

        signals = self._signals()
        raw, _ = informative_score(signals)
        assert raw < 0.5  # the plain mean would be low: the different name pulls it down
        m = _mgr(db_session, smm)
        with patch("src.controller.concept_alignment_manager.all_signals", self._signals):
            m.accept(A, B, "skos:closeMatch", "ann")
            accepted = db_session.query(ConceptAlignmentDecisionDb).one().score
            m.remove_accepted(A, B)
            m.reject(A, B, None, "ann")
            rejected = db_session.query(ConceptAlignmentDecisionDb).one().score
        assert accepted == pytest.approx(0.9)
        assert rejected == pytest.approx(0.9)


class TestEmbeddingCalls:
    def test_a_decision_stores_the_score_shown_with_embeddings(self, db_session, smm):
        """The panel always sends the link type: the stored score, coverage and evidence must
        still include the embedding signal the suggestion was scored with."""
        search, backend = _semantic_search({B: 0.5})
        m = _mgr(db_session, smm, search)
        shown = next(s for s in m.suggest_for_concept(A).suggestions if s.target_iri == B)
        assert {x.name: x for x in shown.signals}["embedding"].score == 0.5
        m.accept(A, B, "skos:closeMatch", "ann")
        row = db_session.query(ConceptAlignmentDecisionDb).one()
        assert row.score == pytest.approx(shown.score) and row.score < 1.0
        assert row.evidence_coverage == pytest.approx(shown.evidence_coverage)
        stored = {x["name"]: x for x in row.evidence["signals"]}
        assert stored["embedding"]["score"] == 0.5

    def test_a_rejection_stores_the_score_shown_with_embeddings(self, db_session, smm):
        src, tgt = "http://mine/Account", "http://fibo/Account"
        search, _ = _semantic_search({tgt: 0.95})
        m = _mgr(db_session, smm, search)
        shown = next(s for s in m.suggest_for_concept(src).suggestions if s.target_iri == tgt)
        m.reject(src, tgt, None, "ann")
        row = db_session.query(ConceptAlignmentDecisionDb).one()
        assert row.score == pytest.approx(shown.score)
        assert row.evidence_coverage == pytest.approx(shown.evidence_coverage)
        assert {x["name"]: x for x in row.evidence["signals"]}["embedding"]["score"] == 0.95

    def test_one_embedding_call_per_decision(self, db_session, smm):
        search, backend = _semantic_search({B: 0.9})
        _mgr(db_session, smm, search).accept(A, B, "skos:closeMatch", "ann")
        assert backend.vector_rank.call_count == 1

    def test_accept_without_a_type_needs_the_embedding_for_the_proposal(self, db_session, smm):
        search, backend = _semantic_search({B: 0.9})
        _mgr(db_session, smm, search).accept(A, B, None, "ann")
        assert backend.vector_rank.call_count == 1


def test_an_accepted_alignment_is_not_a_cross_scheme_conflict(db_session, smm):
    """Re-importing the collection of an aligned concept must not fail on the alignment context."""
    from rdflib import Graph

    from src.repositories.rdf_triples_repository import rdf_triples_repo

    # the concept as an import stored it, in its own collection
    rdf_triples_repo.add_triple(
        db_session,
        subject_uri=A,
        predicate_uri=str(RDF.type),
        object_value="http://www.w3.org/2004/02/skos/core#Concept",
        object_is_uri=True,
        context_name=MINE,
    )
    _mgr(db_session, smm).accept(A, B, "skos:closeMatch", "ann")
    incoming = Graph()
    incoming.add((URIRef(A), RDF.type, URIRef("http://www.w3.org/2004/02/skos/core#Concept")))
    assert smm._detect_cross_scheme_iri_conflicts(incoming, MINE) == []
    # a real second scheme is still a conflict
    rdf_triples_repo.add_triple(
        db_session,
        subject_uri=A,
        predicate_uri=str(RDF.type),
        object_value="http://www.w3.org/2004/02/skos/core#Concept",
        object_is_uri=True,
        context_name=FIBO,
    )
    assert smm._detect_cross_scheme_iri_conflicts(incoming, MINE) == [(A, FIBO)]


def test_alignments_do_not_touch_the_caches(db_session, smm):
    concepts = smm._cached_concepts
    smm._cache["x"] = "kept"
    smm.learn_concept_alignment(A, LINK_TYPE_IRIS["skos:closeMatch"], B)
    smm.forget_concept_alignment(A, LINK_TYPE_IRIS["skos:closeMatch"], B)
    assert smm._cached_concepts is concepts and smm._cache["x"] == "kept"


def test_concept_details_ignore_the_alignment_graph(db_session, tmp_path):
    with patch.object(SemanticModelsManager, "rebuild_graph_from_enabled", lambda self: None):
        m = SemanticModelsManager(db_session, data_dir=tmp_path)
    # the alignment graph exists before the concept's own graph
    m.learn_concept_alignment(A, LINK_TYPE_IRIS["skos:closeMatch"], B)
    m._graph.get_context(URIRef(MINE)).parse(data=TTL_MINE, format="turtle")
    detail = m.get_concept_details(A)
    assert detail.label == "Customer" and detail.source_context == "mine"
