"""Concept alignment (#2189): signals, informative score, coverage, bands, demotion."""

import pytest

from src.controller.concept_alignment.engine import (
    LEXICAL_CANDIDATES,
    MAX_POSTING,
    AlignmentEngine,
    profiles_from_concepts,
)
from src.controller.concept_alignment.scoring import (
    DEMOTE_DEFINITIONS,
    DEMOTE_PARENTS,
    LOW_COVERAGE,
    classify,
    informative_score,
)
from src.controller.concept_alignment.signals import (
    WEIGHTS,
    all_signals,
    definition_signal,
    embedding_signal,
    label_signal,
    label_similarity,
    parent_signal,
    synonym_signal,
)
from src.controller.concept_alignment.types import (
    BROAD_MATCH,
    CLOSE_MATCH,
    EXACT_MATCH,
    ConceptProfile,
    SignalResult,
)


def P(iri, label, **kw):
    return ConceptProfile(iri=iri, label=label, context=kw.pop("context", "urn:a"), **kw)


class TestLabelSignal:
    def test_same_words_are_one_whatever_the_case_plural_or_separator(self):
        assert label_similarity("Customer Account", "customer_accounts") == 1.0
        assert label_similarity("customerAccount", "Customer Account") == 1.0

    def test_different_words_score_low(self):
        assert label_similarity("Invoice", "Shipment") < 0.5

    def test_partial_overlap_is_between(self):
        assert 0.4 < label_similarity("Savings Account", "Account") < 1.0

    def test_empty_label_scores_zero(self):
        assert label_similarity("", "Account") == 0.0


class TestSynonymSignal:
    def test_not_informative_without_any_synonym(self):
        s = synonym_signal(P("a", "Client"), P("b", "Customer"))
        assert s.score is None and s.reason == "no_synonyms"

    def test_synonym_of_one_side_matches_the_label_of_the_other(self):
        s = synonym_signal(P("a", "Client", alt_labels=["Customer"]), P("b", "Customer"))
        assert s.score == 1.0
        assert "Customer" in s.detail

    def test_two_preferred_labels_alone_do_not_count(self):
        s = synonym_signal(P("a", "Customer", alt_labels=["Buyer"]), P("b", "Customer"))
        assert s.score is not None and s.score < 1.0


class TestParentSignal:
    def test_not_informative_when_either_side_has_no_parents(self):
        assert (
            parent_signal(P("a", "X", parent_labels=["Party"]), P("b", "Y")).reason == "no_parents"
        )
        assert parent_signal(P("a", "X"), P("b", "Y")).score is None

    def test_same_parents_score_one(self):
        s = parent_signal(
            P("a", "X", parent_labels=["Party"]), P("b", "Y", parent_labels=["parties"])
        )
        assert s.score == 1.0

    def test_unrelated_parents_score_low(self):
        s = parent_signal(
            P("a", "X", parent_labels=["Party"]), P("b", "Y", parent_labels=["Ledger"])
        )
        assert s.score < 0.4


class TestDefinitionSignal:
    def test_not_informative_without_definitions(self):
        assert (
            definition_signal(P("a", "X"), P("b", "Y", definition="A person who buys goods")).score
            is None
        )

    def test_short_definitions_are_not_informative(self):
        assert (
            definition_signal(
                P("a", "X", definition="Buyer"), P("b", "Y", definition="Buyer")
            ).score
            is None
        )

    def test_overlapping_definitions_score_high(self):
        s = definition_signal(
            P("a", "X", definition="A person or company that buys goods or services"),
            P("b", "Y", definition="A company or person who buys goods and services"),
        )
        assert s.score > 0.7

    def test_unrelated_definitions_score_zero(self):
        s = definition_signal(
            P("a", "X", definition="A bank account holding customer deposits"),
            P("b", "Y", definition="Identifier of a cloud service subscription tenant"),
        )
        assert s.score == 0.0


class TestEmbeddingSignal:
    def test_not_informative_without_a_vector(self):
        s = embedding_signal(None)
        assert s.score is None and s.reason == "no_embedding"

    def test_cosine_is_clamped(self):
        assert embedding_signal(1.4).score == 1.0
        assert embedding_signal(-0.2).score == 0.0
        assert embedding_signal(0.83).score == 0.83


class TestInformativeScore:
    def test_signals_that_do_not_apply_are_left_out_of_the_score(self):
        signals = [
            SignalResult("label", 1.0, 0.35),
            SignalResult("synonym", None, 0.20, reason="no_synonyms"),
            SignalResult("parent", None, 0.15, reason="no_parents"),
            SignalResult("definition", None, 0.15, reason="no_definition"),
            SignalResult("embedding", None, 0.15, reason="no_embedding"),
        ]
        score, coverage = informative_score(signals)
        assert score == 1.0  # not dragged down by the missing ones
        assert coverage == 0.35  # but reported as thin evidence

    def test_partial_evidence_renormalises(self):
        signals = [
            SignalResult("label", 1.0, 0.35),
            SignalResult("definition", 0.0, 0.15),
            SignalResult("synonym", None, 0.20),
        ]
        score, coverage = informative_score(signals)
        assert score == pytest.approx(0.35 / 0.50, abs=1e-3)
        assert coverage == pytest.approx(0.50, abs=1e-3)

    def test_full_evidence_has_full_coverage(self):
        signals = [SignalResult(n, 0.5, w) for n, w in WEIGHTS.items()]
        assert informative_score(signals) == (0.5, 1.0)

    def test_nothing_applies(self):
        assert informative_score([SignalResult("label", None, 0.35)]) == (0.0, 0.0)


def _classify(src, tgt, emb=None):
    return classify(src, tgt, all_signals(src, tgt, emb))


class TestBands:
    def test_exact_needs_a_high_score_and_enough_coverage(self):
        src = P(
            "a",
            "Customer",
            definition="A person or company that buys goods or services",
            alt_labels=["Client"],
            parent_labels=["Party"],
        )
        tgt = P(
            "b",
            "Customer",
            definition="A person or company that buys goods or services",
            alt_labels=["Client"],
            parent_labels=["Party"],
            context="urn:b",
        )
        v = _classify(src, tgt, emb=0.95)
        assert v["link_type"] == EXACT_MATCH
        assert v["evidence_coverage"] == 1.0 and not v["low_evidence"]

    def test_name_only_match_is_close_not_exact_and_flagged(self):
        v = _classify(P("a", "Customer"), P("b", "Customers", context="urn:b"))
        assert v["score"] == 1.0
        assert v["evidence_coverage"] == pytest.approx(0.35)
        assert v["link_type"] == CLOSE_MATCH
        assert v["low_evidence"] is True
        assert [d.code for d in v["demotions"]] == [LOW_COVERAGE]

    def test_close_band(self):
        v = _classify(
            P("a", "Customer Account"), P("b", "Customer Accounts Record", context="urn:b")
        )
        assert v is not None and v["link_type"] == CLOSE_MATCH

    def test_broad_needs_a_direction_hint(self):
        v = _classify(P("a", "Savings Account"), P("b", "Account", context="urn:b"))
        assert v["link_type"] == BROAD_MATCH
        assert "part of" in v["broader_hint"]

    def test_broad_from_a_parent_with_the_target_name(self):
        src = P("a", "Deposit", parent_labels=["Product"])
        tgt = P("b", "Product", context="urn:b")
        # label similarity alone is low; the parent hint needs the score band too
        v = _classify(src, tgt, emb=0.8)
        assert v is None or v["link_type"] == BROAD_MATCH

    def test_unrelated_pair_is_dropped(self):
        assert _classify(P("a", "Invoice"), P("b", "Shipment", context="urn:b")) is None

    def test_mid_score_without_direction_is_never_broad(self):
        v = _classify(P("a", "Order Line"), P("b", "Line Item", context="urn:b"))
        assert v is None or v["link_type"] != BROAD_MATCH

    def test_embedding_raises_the_score_of_a_weak_lexical_pair(self):
        src, tgt = (
            P("a", "Vendor", definition="A company that supplies goods to the business"),
            P(
                "b",
                "Supplier",
                definition="A company that supplies goods to the business",
                context="urn:b",
            ),
        )
        without = _classify(src, tgt)
        with_emb = _classify(src, tgt, emb=0.92)
        assert with_emb is not None
        assert without is None or with_emb["score"] >= without["score"]
        assert with_emb["evidence_coverage"] > (without["evidence_coverage"] if without else 0)


class TestSameNameDifferentMeaning:
    def test_same_name_with_unrelated_definitions_is_demoted_not_hidden(self):
        src = P("a", "Account", definition="A bank account holding customer deposits and balances")
        tgt = P(
            "b",
            "Account",
            definition="A company record in the sales CRM for a prospect",
            context="urn:b",
        )
        v = _classify(src, tgt)
        assert v is not None  # still listed
        assert v["link_type"] == CLOSE_MATCH  # never exact
        assert DEMOTE_DEFINITIONS in [d.code for d in v["demotions"]]
        plain = _classify(P("a", "Account"), P("b", "Account", context="urn:b"))
        assert v["rank_score"] < plain["rank_score"]

    def test_same_name_with_unrelated_parents_is_demoted(self):
        src = P("a", "Account", parent_labels=["Ledger"])
        tgt = P("b", "Account", parent_labels=["Organisation"], context="urn:b")
        v = _classify(src, tgt)
        assert DEMOTE_PARENTS in [d.code for d in v["demotions"]]

    def test_matching_definitions_do_not_demote(self):
        d = "A bank account holding customer deposits and balances"
        v = _classify(
            P("a", "Account", definition=d), P("b", "Account", definition=d, context="urn:b")
        )
        assert not [x for x in v["demotions"] if x.code != LOW_COVERAGE]


class TestEngine:
    def _engine(self):
        return AlignmentEngine(
            [
                P(
                    "t:customer",
                    "Customer",
                    context="urn:fibo",
                    definition="A party that buys goods",
                ),
                P("t:account", "Account", context="urn:fibo"),
                P("t:shipment", "Shipment", context="urn:fibo"),
                P("s:self", "Customer", context="urn:mine"),
                P("s:sibling", "Customers", context="urn:mine"),
                P("t:prop", "customer", context="urn:fibo", kind="property"),
                P("t:old", "Customer", context="urn:old", status="retired"),
            ]
        )

    def test_candidates_come_from_other_collections_and_rank_by_score(self):
        eng = self._engine()
        src = eng.by_iri["s:self"]
        got = eng.suggest(src)
        iris = [s.target_iri for s in got]
        assert iris[0] == "t:customer"
        assert "s:sibling" not in iris  # same collection by default
        assert "t:prop" not in iris  # a property is not a candidate for a class
        assert "t:old" not in iris  # retired
        assert "t:shipment" not in iris

    def test_same_collection_on_request(self):
        eng = self._engine()
        got = eng.suggest(eng.by_iri["s:self"], include_same_collection=True)
        assert "s:sibling" in [s.target_iri for s in got]

    def test_excluded_pairs_are_not_suggested_in_either_direction(self):
        eng = self._engine()
        got = eng.suggest(eng.by_iri["s:self"], excluded_pairs={("t:customer", "s:self")})
        assert "t:customer" not in [s.target_iri for s in got]

    def test_embedding_only_candidate_is_recalled(self):
        eng = AlignmentEngine(
            [
                P(
                    "t:supplier",
                    "Supplier",
                    context="urn:b",
                    definition="A company that supplies goods",
                ),
                P(
                    "s:vendor",
                    "Vendor",
                    context="urn:a",
                    definition="A company that supplies goods",
                ),
            ]
        )
        none = eng.suggest(eng.by_iri["s:vendor"])
        assert none == []  # lexical only: nothing to go on
        got = eng.suggest(eng.by_iri["s:vendor"], embedding_similarities={"t:supplier": 0.9})
        assert [s.target_iri for s in got] == ["t:supplier"]
        by = {x.name: x for x in got[0].signals}
        assert by["embedding"].informative and not by["synonym"].informative

    def test_origin_is_reported(self):
        eng = self._engine()
        got = eng.suggest(
            eng.by_iri["s:self"], origin_of=lambda c: "bundled" if c == "urn:fibo" else "collection"
        )
        assert got[0].target_origin == "bundled"

    def test_limit(self):
        eng = AlignmentEngine(
            [P(f"t:{i}", "Customer", context=f"urn:c{i}") for i in range(8)]
            + [P("s", "Customer", context="urn:mine")]
        )
        assert len(eng.suggest(eng.by_iri["s"], limit=3)) == 3


class TestRecall:
    """Lexical recall: what can take a place among the candidates, and what is recalled at all."""

    def test_ineligible_targets_do_not_take_the_places(self):
        # More same-collection twins than there are places: the other collection's one still counts
        twins = [P(f"s:{i}", "Customer", context="urn:mine") for i in range(LEXICAL_CANDIDATES + 5)]
        eng = AlignmentEngine(
            [P("s", "Customer", context="urn:mine"), *twins, P("t", "Customers", context="urn:b")]
        )
        assert [x.target_iri for x in eng.suggest(eng.by_iri["s"])] == ["t"]

    def test_decided_pairs_do_not_take_the_places(self):
        others = [
            P(f"o:{i}", "Customer", context=f"urn:o{i}") for i in range(LEXICAL_CANDIDATES + 5)
        ]
        eng = AlignmentEngine(
            [P("s", "Customer", context="urn:mine"), *others, P("t", "Customers", context="urn:b")]
        )
        decided = {("s", o.iri) for o in others}
        assert [x.target_iri for x in eng.suggest(eng.by_iri["s"], excluded_pairs=decided)] == ["t"]

    @pytest.mark.parametrize("status", ["retired", "deprecated", "archived", "superseded"])
    def test_concepts_on_their_way_out_are_not_targets(self, status):
        eng = AlignmentEngine(
            [
                P("s", "Customer", context="urn:mine"),
                P("old", "Customer", context="urn:b", status=status),
                P("t", "Customer", context="urn:c", status="published"),
            ]
        )
        assert [x.target_iri for x in eng.suggest(eng.by_iri["s"])] == ["t"]

    def test_two_letter_words_recall(self):
        eng = AlignmentEngine(
            [P("s", "PO Line", context="urn:a"), P("t", "PO Header", context="urn:b")]
        )
        assert "t" in [c.iri for c in eng.lexical_candidates(eng.by_iri["s"])]

    def test_the_same_name_recalls_however_common_its_word(self):
        noise = [P(f"n:{i}", "Savings Account", context="urn:n") for i in range(MAX_POSTING + 1)]
        eng = AlignmentEngine(
            [P("s", "Account", context="urn:a"), *noise, P("t", "Account", context="urn:b")]
        )
        assert "t" in [x.target_iri for x in eng.suggest(eng.by_iri["s"])]

    def test_common_words_recall_together(self):
        n = MAX_POSTING + 1
        noise = [P(f"c:{i}", "Customer Segment", context="urn:n") for i in range(n)]
        noise += [P(f"a:{i}", "Bank Account", context="urn:n") for i in range(n)]
        eng = AlignmentEngine(
            [
                P("s", "Customer Bank Account", context="urn:a"),
                *noise,
                P("t", "Customer Account", context="urn:b"),
            ]
        )
        assert "t" in [c.iri for c in eng.lexical_candidates(eng.by_iri["s"])]

    def test_reports_how_many_candidates_were_scored(self):
        eng = AlignmentEngine(
            [
                P("s", "Customer", context="urn:mine"),
                P("t1", "Customer", context="urn:b"),
                P("t2", "Customers", context="urn:c"),
                P("same", "Customer", context="urn:mine"),
                P("x", "Shipment", context="urn:b"),
            ]
        )
        found, scored = eng.suggest_scored(eng.by_iri["s"], limit=1)
        assert len(found) == 1 and scored == 2


def test_profiles_from_concepts_resolves_parent_labels():
    from types import SimpleNamespace as NS

    concepts = [
        NS(
            iri="x:p",
            label="Party",
            comment="",
            synonyms=[],
            parent_concepts=[],
            source_context="urn:a",
            concept_type="class",
            status=None,
        ),
        NS(
            iri="http://ex/o#c",
            label=None,
            comment="A buyer",
            synonyms=["Client", ""],
            parent_concepts=["x:p"],
            source_context="urn:a",
            concept_type="class",
            status=NS(value="draft"),
        ),
        NS(
            iri="x:i",
            label="Bob",
            comment="",
            synonyms=[],
            parent_concepts=[],
            source_context="urn:a",
            concept_type="individual",
            status=None,
        ),
        NS(
            iri="x:s",
            label="skipme",
            comment="",
            synonyms=[],
            parent_concepts=[],
            source_context="urn:meta",
            concept_type="class",
            status=None,
        ),
    ]
    got = profiles_from_concepts(concepts, skip_contexts=["urn:meta"])
    assert [p.iri for p in got] == ["x:p", "http://ex/o#c"]
    c = got[1]
    assert c.label == "c" and c.alt_labels == ["Client"] and c.parent_labels == ["Party"]
    assert c.status == "draft"


class TestNameNeutral:
    def test_a_different_name_is_not_a_veto_when_other_signals_agree(self):
        d = "A company that supplies goods to the business"
        v = _classify(
            P("a", "Vendor", definition=d),
            P("b", "Supplier", definition=d, context="urn:b"),
            emb=0.92,
        )
        assert v is not None and v["link_type"] == CLOSE_MATCH  # never exact with different names

    def test_one_other_signal_alone_is_not_enough(self):
        d = "A company that supplies goods to the business"
        assert (
            _classify(
                P("a", "Vendor", definition=d), P("b", "Supplier", definition=d, context="urn:b")
            )
            is None
        )
