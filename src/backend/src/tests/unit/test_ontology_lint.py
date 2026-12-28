"""Ontology lint rules: one positive and one negative fixture per rule."""

import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
from rdflib import Graph

from src.controller import ontology_lint
from src.controller.ontology_lint import RULES, run_lint

PREFIXES = """
@prefix : <http://example.com/o#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""
NS = "http://example.com/o#"


def _graph(body: str) -> Graph:
    graph = Graph()
    graph.parse(data=PREFIXES + body, format="turtle")
    return graph


def _hits(body: str, rule: str, **kwargs):
    return [f for f in run_lint(_graph(body), **kwargs) if f.rule_id == rule]


def _iris(findings):
    return sorted(f.iri for f in findings)


# A model with no finding at all: two connected, labelled, documented classes
# and a fully described property.
CLEAN = """
:A a owl:Class ; rdfs:label "A" ; rdfs:comment "The A." .
:B a owl:Class ; rdfs:label "B" ; rdfs:comment "The B." ; rdfs:subClassOf :A .
:p a owl:ObjectProperty ; rdfs:label "p" ; rdfs:comment "Links." ;
   rdfs:domain :B ; rdfs:range :A .
"""


def test_a_clean_model_has_no_finding():
    assert run_lint(_graph(CLEAN)) == []


def test_every_rule_has_a_severity_and_a_fix():
    assert RULES
    for spec in RULES.values():
        assert spec.severity in ontology_lint.SEVERITIES
        assert spec.fix and spec.description


def test_a_finding_carries_code_params_and_fix():
    finding = _hits(CLEAN + ":C a owl:Class ; rdfs:subClassOf :A .", "missing_label")[0]
    assert finding.iri == NS + "C"
    assert finding.severity == "warning"
    assert finding.message_code == "ontology_lint.message.missing_label"
    assert finding.fix_code == "ontology_lint.fix.add_label"
    assert finding.message


# -- missing_label / missing_comment ---------------------------------------


def test_missing_label_positive():
    hits = _hits(CLEAN + ":C a owl:Class ; rdfs:comment 'x' ; rdfs:subClassOf :A .",
                 "missing_label")
    assert _iris(hits) == [NS + "C"]


def test_missing_label_negative_for_each_label_predicate():
    body = CLEAN + """
    :C a owl:Class ; skos:prefLabel "C" ; rdfs:comment "c" ; rdfs:subClassOf :A .
    :D a skos:Concept ; rdfs:label "D" ; skos:definition "d" .
    """
    assert _hits(body, "missing_label") == []


def test_a_blank_label_counts_as_missing():
    hits = _hits(CLEAN + ':C a owl:Class ; rdfs:label "  " ; rdfs:subClassOf :A .',
                 "missing_label")
    assert _iris(hits) == [NS + "C"]


def test_missing_comment_positive_on_a_property_and_a_concept():
    body = CLEAN + """
    :q a owl:DatatypeProperty ; rdfs:label "q" ; rdfs:domain :A ; rdfs:range xsd:string .
    :K a skos:Concept ; skos:prefLabel "K" .
    """
    assert _iris(_hits(body, "missing_comment")) == [NS + "K", NS + "q"]


def test_missing_comment_negative_with_a_definition():
    body = CLEAN + ':K a skos:Concept ; skos:prefLabel "K" ; skos:definition "A K." .'
    assert _hits(body, "missing_comment") == []


# -- domain and range -------------------------------------------------------


def test_missing_domain_and_range_positive():
    body = CLEAN + ':r a owl:ObjectProperty ; rdfs:label "r" ; rdfs:comment "r" .'
    assert _iris(_hits(body, "property_missing_domain")) == [NS + "r"]
    assert _iris(_hits(body, "property_missing_range")) == [NS + "r"]


def test_missing_domain_and_range_negative_and_annotation_properties_are_exempt():
    body = CLEAN + ':note a owl:AnnotationProperty ; rdfs:label "n" ; rdfs:comment "n" .'
    assert _hits(body, "property_missing_domain") == []
    assert _hits(body, "property_missing_range") == []


def test_unknown_domain_and_range_positive():
    body = CLEAN + """
    :r a owl:ObjectProperty ; rdfs:label "r" ; rdfs:comment "r" ;
       rdfs:domain :Ghost ; rdfs:range :Phantom .
    """
    domain = _hits(body, "property_unknown_domain")
    rng = _hits(body, "property_unknown_range")
    assert _iris(domain) == [NS + "r"] and domain[0].params == {"target": NS + "Ghost"}
    assert _iris(rng) == [NS + "r"] and rng[0].params == {"target": NS + "Phantom"}


def test_unknown_domain_and_range_negative_for_builtin_and_anonymous_targets():
    body = CLEAN + """
    :r a owl:DatatypeProperty ; rdfs:label "r" ; rdfs:comment "r" ;
       rdfs:domain [ a owl:Class ; owl:unionOf ( :A :B ) ] ; rdfs:range xsd:string .
    :s a owl:ObjectProperty ; rdfs:label "s" ; rdfs:comment "s" ;
       rdfs:domain owl:Thing ; rdfs:range rdfs:Literal .
    """
    assert _hits(body, "property_unknown_domain") == []
    assert _hits(body, "property_unknown_range") == []


def test_a_class_declared_in_another_model_is_known():
    body = CLEAN + ':r a owl:ObjectProperty ; rdfs:label "r" ; rdfs:comment "r" ; ' \
                   'rdfs:domain <http://other.org/Person> ; rdfs:range :A .'
    assert _iris(_hits(body, "property_unknown_domain")) == [NS + "r"]
    assert _hits(body, "property_unknown_domain",
                 known_iris={"http://other.org/Person"}) == []


# -- subclass cycles --------------------------------------------------------


def test_subclass_cycle_positive_reports_every_member():
    body = """
    :A a owl:Class ; rdfs:label "A" ; rdfs:comment "a" ; rdfs:subClassOf :C .
    :B a owl:Class ; rdfs:label "B" ; rdfs:comment "b" ; rdfs:subClassOf :A .
    :C a owl:Class ; rdfs:label "C" ; rdfs:comment "c" ; rdfs:subClassOf :B .
    :D a owl:Class ; rdfs:label "D" ; rdfs:comment "d" ; rdfs:subClassOf :A .
    """
    hits = _hits(body, "subclass_cycle")
    assert _iris(hits) == [NS + "A", NS + "B", NS + "C"]
    assert hits[0].severity == "error"
    assert hits[0].params["members"] == [NS + "A", NS + "B", NS + "C"]


def test_a_cycle_lists_all_its_members_as_a_sorted_set():
    # A -> B -> C -> A and A -> D -> A share A: one component of four classes.
    body = """
    :A a owl:Class ; rdfs:label "A" ; rdfs:comment "a" ; rdfs:subClassOf :B, :D .
    :B a owl:Class ; rdfs:label "B" ; rdfs:comment "b" ; rdfs:subClassOf :C .
    :C a owl:Class ; rdfs:label "C" ; rdfs:comment "c" ; rdfs:subClassOf :A .
    :D a owl:Class ; rdfs:label "D" ; rdfs:comment "d" ; rdfs:subClassOf :A .
    """
    hits = _hits(body, "subclass_cycle")
    assert _iris(hits) == [NS + n for n in "ABCD"]
    for hit in hits:
        assert hit.params["members"] == [NS + n for n in "ABCD"]
        assert hit.params["total"] == 4


def test_a_cycle_through_an_undeclared_class_is_found():
    body = """
    :X a owl:Class ; rdfs:label "X" ; rdfs:comment "x" ; rdfs:subClassOf :Y .
    :Y rdfs:subClassOf :X .
    """
    assert _iris(_hits(body, "subclass_cycle")) == [NS + "X", NS + "Y"]


def test_a_long_cycle_lists_a_capped_set_with_the_real_size():
    n = ontology_lint.MAX_CYCLE_MEMBERS + 5
    body = "".join(
        f":C{i:03d} a owl:Class ; rdfs:subClassOf :C{(i + 1) % n:03d} .\n" for i in range(n)
    )
    hits = _hits(body, "subclass_cycle")
    assert len(hits) == n
    assert len(hits[0].params["members"]) == ontology_lint.MAX_CYCLE_MEMBERS
    assert hits[0].params["total"] == n


def test_a_class_that_is_its_own_parent_is_a_cycle():
    assert _iris(_hits(CLEAN + ":S a owl:Class ; rdfs:subClassOf :S .", "subclass_cycle")) \
        == [NS + "S"]


def test_subclass_cycle_negative_for_a_plain_hierarchy():
    assert _hits(CLEAN, "subclass_cycle") == []


# -- unconnected classes ----------------------------------------------------


def test_unconnected_class_positive():
    hits = _hits(CLEAN + ':Lonely a owl:Class ; rdfs:label "L" ; rdfs:comment "l" .',
                 "unconnected_class")
    assert _iris(hits) == [NS + "Lonely"]


def test_unconnected_class_negative_when_connected_by_any_structural_link():
    body = CLEAN + """
    :Sub a owl:Class ; rdfs:subClassOf :A .
    :Used a owl:Class .
    :t a owl:ObjectProperty ; rdfs:domain :A ; rdfs:range :Used .
    """
    assert _hits(body, "unconnected_class") == []


def test_a_subclass_of_owl_thing_or_an_annotation_does_not_connect():
    body = CLEAN + ':Lonely a owl:Class ; rdfs:subClassOf owl:Thing ; ' \
                   'rdfs:seeAlso <http://x.org/> .'
    assert _iris(_hits(body, "unconnected_class")) == [NS + "Lonely"]


def test_a_class_that_types_individuals_is_connected():
    body = CLEAN + """
    :Typed a owl:Class ; rdfs:label "T" ; rdfs:comment "t" .
    :alice a :Typed .
    :Lonely a owl:Class ; rdfs:label "L" ; rdfs:comment "l" .
    """
    assert _iris(_hits(body, "unconnected_class")) == [NS + "Lonely"]


def test_a_model_with_a_single_class_is_not_judged_unconnected():
    assert _hits(":A a owl:Class .", "unconnected_class") == []


# -- datatypes --------------------------------------------------------------


def test_invalid_datatype_positive_unknown_range_and_malformed_literal():
    body = CLEAN + """
    :age a owl:DatatypeProperty ; rdfs:label "age" ; rdfs:comment "a" ;
         rdfs:domain :A ; rdfs:range xsd:strng .
    :A rdfs:seeAlso "abc"^^xsd:integer .
    """
    hits = _hits(body, "invalid_datatype")
    assert _iris(hits) == [NS + "A", NS + "age"]
    by_iri = {f.iri: f for f in hits}
    assert by_iri[NS + "age"].params["datatype"].endswith("#strng")
    assert by_iri[NS + "A"].params["value"] == "abc"


def test_an_unknown_xsd_literal_datatype_is_reported():
    body = CLEAN + ':A rdfs:seeAlso "x"^^<http://www.w3.org/2001/XMLSchema#nope> .'
    assert _iris(_hits(body, "invalid_datatype")) == [NS + "A"]


def test_invalid_datatype_negative_for_valid_and_custom_datatypes():
    body = CLEAN + """
    :age a owl:DatatypeProperty ; rdfs:label "age" ; rdfs:comment "a" ;
         rdfs:domain :A ; rdfs:range xsd:integer .
    :A rdfs:seeAlso "12"^^xsd:integer, "2024-01-31"^^xsd:date, "x"^^:Custom .
    """
    assert _hits(body, "invalid_datatype") == []


# -- contradictory characteristics -------------------------------------------


def test_contradictory_characteristics_positive():
    body = CLEAN + """
    :t a owl:ObjectProperty, owl:TransitiveProperty, owl:FunctionalProperty ;
       rdfs:label "t" ; rdfs:comment "t" ; rdfs:domain :A ; rdfs:range :A .
    :u a owl:ObjectProperty, owl:SymmetricProperty, owl:AsymmetricProperty ;
       rdfs:label "u" ; rdfs:comment "u" ; rdfs:domain :A ; rdfs:range :A .
    """
    hits = _hits(body, "contradictory_characteristics")
    assert _iris(hits) == [NS + "t", NS + "u"]
    assert {f.iri: f.params["characteristics"] for f in hits}[NS + "t"] \
        == ["functional", "transitive"]


def test_contradictory_characteristics_negative_for_compatible_ones():
    body = CLEAN + """
    :t a owl:ObjectProperty, owl:TransitiveProperty, owl:SymmetricProperty ;
       rdfs:label "t" ; rdfs:comment "t" ; rdfs:domain :A ; rdfs:range :A .
    :f a owl:ObjectProperty, owl:FunctionalProperty, owl:IrreflexiveProperty ;
       rdfs:label "f" ; rdfs:comment "f" ; rdfs:domain :A ; rdfs:range :A .
    """
    assert _hits(body, "contradictory_characteristics") == []


# -- disjointness traps ------------------------------------------------------


def test_disjoint_subclass_positive_direct_and_inherited():
    body = CLEAN + """
    :C a owl:Class ; rdfs:subClassOf :B .
    :A owl:disjointWith :B .
    :D a owl:Class ; rdfs:subClassOf :C .
    :Dj a owl:AllDisjointClasses ; owl:members ( :D :A ) .
    """
    hits = _hits(body, "disjoint_subclass")
    assert NS + "B" in _iris(hits)  # B is a subclass of A and disjoint with A
    assert NS + "D" in _iris(hits)  # D descends from A and is disjoint with A


def test_a_class_below_two_disjoint_classes_is_reported():
    body = CLEAN + """
    :P a owl:Class ; rdfs:label "P" ; rdfs:comment "p" ; rdfs:subClassOf :A .
    :Q a owl:Class ; rdfs:label "Q" ; rdfs:comment "q" ; rdfs:subClassOf :A .
    :R a owl:Class ; rdfs:label "R" ; rdfs:comment "r" ; rdfs:subClassOf :P, :Q .
    :P owl:disjointWith :Q .
    """
    hits = _hits(body, "disjoint_subclass")
    assert _iris(hits) == [NS + "R"]
    assert hits[0].message_code == "ontology_lint.message.disjoint_parents"
    assert {hits[0].params["via"], hits[0].params["other"]} == {NS + "P", NS + "Q"}


def test_a_class_inheriting_both_disjoint_classes_from_far_up_is_reported():
    body = CLEAN + """
    :P a owl:Class ; rdfs:label "P" ; rdfs:comment "p" .
    :Q a owl:Class ; rdfs:label "Q" ; rdfs:comment "q" .
    :P1 a owl:Class ; rdfs:subClassOf :P . :P2 a owl:Class ; rdfs:subClassOf :P1 .
    :Q1 a owl:Class ; rdfs:subClassOf :Q .
    :R a owl:Class ; rdfs:subClassOf :P2, :Q1 .
    :Dj a owl:AllDisjointClasses ; owl:members ( :P :Q ) .
    """
    assert NS + "R" in _iris(_hits(body, "disjoint_subclass"))


def test_a_class_below_only_one_of_two_disjoint_classes_is_not_reported():
    body = CLEAN + """
    :P a owl:Class ; rdfs:label "P" ; rdfs:comment "p" .
    :Q a owl:Class ; rdfs:label "Q" ; rdfs:comment "q" .
    :R a owl:Class ; rdfs:label "R" ; rdfs:comment "r" ; rdfs:subClassOf :P, :A .
    :P owl:disjointWith :Q .
    """
    assert _hits(body, "disjoint_subclass") == []


def test_disjoint_subclass_negative_for_unrelated_disjoint_classes():
    body = CLEAN + """
    :C a owl:Class ; rdfs:label "C" ; rdfs:comment "c" ; rdfs:subClassOf :A .
    :C owl:disjointWith :B .
    """
    assert _hits(body, "disjoint_subclass") == []


# -- duplicate labels -------------------------------------------------------


def test_duplicate_label_positive_ignores_case_and_spacing():
    body = CLEAN + """
    :C a owl:Class ; rdfs:label "  a  " ; rdfs:comment "c" ; rdfs:subClassOf :A .
    """
    hits = _hits(body, "duplicate_label")
    assert _iris(hits) == [NS + "A", NS + "C"]
    by_iri = {f.iri: f.params for f in hits}
    assert by_iri[NS + "A"]["others"] == [NS + "C"] and by_iri[NS + "A"]["total"] == 2
    assert by_iri[NS + "C"]["others"] == [NS + "A"]


def test_duplicate_label_negative_for_distinct_languages_and_labels():
    body = """
    :A a owl:Class ; rdfs:label "Thing"@en ; rdfs:comment "a" .
    :C a owl:Class ; rdfs:label "Thing"@pt ; rdfs:comment "c" ; rdfs:subClassOf :A .
    """
    assert _hits(body, "duplicate_label") == []
    assert _hits(CLEAN, "duplicate_label") == []


# -- run options -------------------------------------------------------------


def test_rules_restrict_the_run_and_findings_are_ordered_by_severity():
    body = ":A a owl:Class . :B a owl:Class . :A rdfs:subClassOf :B . :B rdfs:subClassOf :A ."
    graph = _graph(body)
    only = run_lint(graph, rules=["missing_label"])
    assert {f.rule_id for f in only} == {"missing_label"}
    severities = [f.severity for f in run_lint(graph)]
    assert severities == sorted(severities, key=ontology_lint.SEVERITIES.index)


def test_vocabulary_terms_and_blank_nodes_are_never_linted():
    body = "owl:Thing a owl:Class . [ a owl:Class ] rdfs:subClassOf :A . :A a owl:Class ."
    assert [f for f in run_lint(_graph(body)) if f.iri.startswith("http://www.w3.org")] == []


# One minimal model per rule that must raise it, on top of CLEAN (which raises none).
POSITIVE = {
    "missing_label": ':X a owl:Class ; rdfs:comment "x" ; rdfs:subClassOf :A .',
    "missing_comment": ':X a owl:Class ; rdfs:label "X" ; rdfs:subClassOf :A .',
    "property_missing_domain": ':q a owl:ObjectProperty ; rdfs:label "q" ; '
                               'rdfs:comment "q" ; rdfs:range :A .',
    "property_missing_range": ':q a owl:ObjectProperty ; rdfs:label "q" ; '
                              'rdfs:comment "q" ; rdfs:domain :A .',
    "property_unknown_domain": ':q a owl:ObjectProperty ; rdfs:label "q" ; '
                               'rdfs:comment "q" ; rdfs:domain :Nowhere ; rdfs:range :A .',
    "property_unknown_range": ':q a owl:ObjectProperty ; rdfs:label "q" ; '
                              'rdfs:comment "q" ; rdfs:domain :A ; rdfs:range :Nowhere .',
    "subclass_cycle": ":A rdfs:subClassOf :B .",
    "unconnected_class": ':X a owl:Class ; rdfs:label "X" ; rdfs:comment "x" .',
    "invalid_datatype": ':d a owl:DatatypeProperty ; rdfs:label "d" ; rdfs:comment "d" ; '
                        'rdfs:domain :A ; rdfs:range xsd:nope .',
    "contradictory_characteristics": ':p a owl:SymmetricProperty, owl:AsymmetricProperty .',
    "disjoint_subclass": ":A owl:disjointWith :B .",
    "duplicate_label": ':X a owl:Class ; rdfs:label "a" ; rdfs:comment "x" ; '
                       'rdfs:subClassOf :A .',
}


def test_every_rule_has_a_positive_fixture():
    """Guards a new rule from landing without a model that raises it."""
    assert set(POSITIVE) == set(RULES)


@pytest.mark.parametrize("rule", sorted(RULES))
def test_each_rule_is_raised_by_its_fixture(rule):
    assert _hits(CLEAN, rule) == []
    assert _hits(CLEAN + POSITIVE[rule], rule), f"{rule} not raised by its fixture"


def test_every_rule_and_fix_has_ui_text_in_the_english_locale():
    """The UI translates message/fix codes; a rule without text would fall back
    to the English message and miss the other locales."""
    import json
    from pathlib import Path

    locale = (Path(__file__).resolve().parents[4]
              / "frontend/src/i18n/locales/en/semantic-models.json")
    lint = json.loads(locale.read_text(encoding="utf-8"))["lint"]
    assert set(lint["rules"]) == set(RULES)
    # disjoint_subclass has a second wording (a class below two disjoint classes).
    assert set(lint["messages"]) == set(RULES) | {"disjoint_parents"}
    fixes = {spec.fix for spec in RULES.values()}
    assert set(lint["fixes"]) == fixes
    for rule_id, spec in RULES.items():
        finding = ontology_lint._finding(rule_id, ontology_lint.URIRef(NS + "x"), "m")
        assert finding.message_code == f"ontology_lint.message.{rule_id}"
        assert finding.fix_code == f"ontology_lint.fix.{spec.fix}"


# -- XSD datatypes -----------------------------------------------------------


def test_xsd_any_atomic_type_is_a_known_datatype():
    body = CLEAN + ":q a owl:DatatypeProperty ; rdfs:range xsd:anyAtomicType .\n"
    assert [f for f in _hits(body, "invalid_datatype") if f.iri == NS + "q"] == []


# -- size: a run stays near-linear -------------------------------------------


def _synthetic(n: int, closed: bool = False) -> Graph:
    """n classes in one subClassOf chain, n concepts and one disjoint pair."""
    from rdflib import Literal, URIRef
    from rdflib.namespace import OWL, RDF, RDFS, SKOS

    graph = Graph()
    for i in range(n):
        cls, concept = URIRef(f"{NS}C{i}"), URIRef(f"{NS}K{i}")
        graph.add((cls, RDF.type, OWL.Class))
        graph.add((cls, RDFS.label, Literal(f"c{i}")))
        graph.add((cls, RDFS.comment, Literal("x")))
        graph.add((concept, RDF.type, SKOS.Concept))
        graph.add((concept, RDFS.label, Literal(f"k{i}")))
        graph.add((concept, RDFS.comment, Literal("x")))
        if i:
            graph.add((cls, RDFS.subClassOf, URIRef(f"{NS}C{i - 1}")))
    if closed:
        graph.add((URIRef(f"{NS}C0"), RDFS.subClassOf, URIRef(f"{NS}C{n - 1}")))
    graph.add((URIRef(f"{NS}C0"), OWL.disjointWith, URIRef(f"{NS}C{n // 2}")))
    return graph


def test_a_deep_hierarchy_is_linted_in_a_few_seconds():
    # The quadratic version needed ~20 s for a 10k-deep chain; this takes well
    # under a second. The budget is 10x that, so a slow machine does not flake.
    import time

    graph = _synthetic(10_000)
    started = time.perf_counter()
    findings = run_lint(graph)
    assert time.perf_counter() - started < 8
    assert {f.rule_id for f in findings} >= {"disjoint_subclass"}

    closed = _synthetic(10_000, closed=True)
    started = time.perf_counter()
    cycles = [f for f in run_lint(closed) if f.rule_id == "subclass_cycle"]
    assert time.perf_counter() - started < 8
    assert len(cycles) == 10_000
    assert cycles[0].params["total"] == 10_000


def test_the_cost_grows_roughly_linearly_with_the_model():
    import time

    def best(n: int) -> float:
        graph = _synthetic(n)
        times = []
        for _ in range(3):
            started = time.process_time()
            run_lint(graph)
            times.append(time.process_time() - started)
        return min(times)

    small, large = best(3_000), best(12_000)
    # 4x the model: ~4x the time when linear, ~16x when quadratic.
    assert large < max(small, 0.02) * 10


def _chain_with_disjoint_classes(n: int, group: bool = False) -> Graph:
    """n classes in one subClassOf chain and many disjointness axioms: a pair
    every 4 classes, or one owl:AllDisjointClasses over every other class."""
    from rdflib import BNode, URIRef
    from rdflib.collection import Collection
    from rdflib.namespace import OWL, RDF, RDFS

    graph = Graph()
    chain = [URIRef(f"{NS}C{i}") for i in range(n)]
    for i, cls in enumerate(chain):
        graph.add((cls, RDF.type, OWL.Class))
        if i:
            graph.add((cls, RDFS.subClassOf, chain[i - 1]))
    if group:
        members, head = BNode(), BNode()
        Collection(graph, head, chain[::2])
        graph.add((members, RDF.type, OWL.AllDisjointClasses))
        graph.add((members, OWL.members, head))
    else:
        for i in range(0, n - 2, 4):
            graph.add((chain[i], OWL.disjointWith, chain[i + 2]))
    return graph


@pytest.mark.parametrize(
    ("n", "group"), [(3_000, False), (300, True)], ids=["pairs", "all_disjoint_group"]
)
def test_a_deep_chain_with_many_disjoint_classes_stays_linear(monkeypatch, n, group):
    # Every class below C2 sits under a disjoint pair. The quadratic version
    # built one finding per pair of disjoint ancestors for every class, then
    # kept one: about 1.1 million findings for either graph here (a group of k
    # classes is k(k-1)/2 pairs), and 11 s and 2 GB for a 4,000-class chain.
    import time
    import tracemalloc

    graph = _chain_with_disjoint_classes(n, group=group)
    made = []
    original = ontology_lint._finding
    monkeypatch.setattr(
        ontology_lint, "_finding",
        lambda rule_id, *a, **k: made.append(rule_id) or original(rule_id, *a, **k),
    )
    tracemalloc.start()
    started = time.perf_counter()
    try:
        findings = run_lint(graph, rules=["disjoint_subclass"])
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(findings) == n - 2  # every class from C2 down
    assert len(made) == len(findings)  # one finding built per class, none thrown away
    assert elapsed < 3
    assert peak < 64 * 1024 * 1024


def test_the_hierarchy_is_walked_once_per_run(monkeypatch):
    calls = []
    original = ontology_lint._strongly_connected_components
    monkeypatch.setattr(
        ontology_lint, "_strongly_connected_components",
        lambda edges: calls.append(1) or original(edges),
    )
    run_lint(_synthetic(50))
    assert len(calls) == 1


def test_rdflib_noise_is_silenced_only_in_the_linting_thread():
    import logging
    import threading

    logger = logging.getLogger("rdflib.term")
    before = logger.level
    seen = []
    handler = logging.Handler()
    handler.emit = lambda record: seen.append(record.getMessage())
    logger.addHandler(handler)
    try:
        with ontology_lint._quiet_rdflib():
            logger.warning("inside")
            other = threading.Thread(target=lambda: logger.warning("other thread"))
            other.start()
            other.join()
        logger.warning("after")
    finally:
        logger.removeHandler(handler)
    assert logger.level == before
    assert seen == ["other thread", "after"]


# --- finding_exists: the check a decision makes, on one term ---------------------------

MIXED = """
:A a owl:Class ; rdfs:label "A" ; rdfs:comment "The A." .
:NoLabel a owl:Class ; rdfs:comment "c" ; rdfs:subClassOf :A .
:Concept a skos:Concept .
:Labelled a skos:Concept ; skos:prefLabel "x" ; skos:definition "d" .
:op a owl:ObjectProperty ; rdfs:label "op" ; rdfs:domain :Gone ; rdfs:range :Gone2 .
:bare a rdf:Property .
:ann a owl:AnnotationProperty .
:dp a owl:DatatypeProperty ; rdfs:label "dp" ; rdfs:comment "c" ;
   rdfs:domain :A ; rdfs:range xsd:string .
:both a owl:FunctionalProperty , owl:InverseFunctionalProperty ; rdfs:label "b" .
:sym a owl:SymmetricProperty , owl:AsymmetricProperty ; rdfs:label "s" .
:untyped rdfs:label "free" .
:u2 rdfs:domain :A .
"""


@pytest.mark.parametrize("rule_id", sorted(RULES))
def test_finding_exists_agrees_with_running_the_rule(rule_id):
    graph = _graph(MIXED)
    known = {f"{NS}Extra"}
    reported = {f.iri for f in run_lint(graph, known_iris=known, rules=[rule_id])}
    # Every subject of the graph, plus IRIs it does not mention and a built-in vocabulary IRI.
    candidates = {str(s) for s in graph.subjects() if not isinstance(s, type(None))}
    candidates |= {f"{NS}nothing", "http://www.w3.org/2002/07/owl#Thing", NS + "Gone"}
    for iri in sorted(candidates):
        assert ontology_lint.finding_exists(graph, rule_id, iri, known) == (iri in reported), iri


def test_a_term_local_rule_does_not_run_the_whole_lint(monkeypatch):
    graph = _graph(MIXED)
    monkeypatch.setattr(
        ontology_lint, "run_lint", lambda *a, **k: pytest.fail("the rule ran over the graph")
    )
    for rule_id in ontology_lint.TERM_LOCAL_RULES:
        ontology_lint.finding_exists(graph, rule_id, NS + "NoLabel")
    assert ontology_lint.finding_exists(graph, "missing_label", NS + "NoLabel") is True


def test_the_term_local_rules_are_rules():
    assert ontology_lint.TERM_LOCAL_RULES <= set(RULES)
    # Rules that look across terms are never checked on one term.
    for rule_id in ("subclass_cycle", "disjoint_subclass", "duplicate_label",
                    "unconnected_class", "invalid_datatype"):
        assert rule_id not in ontology_lint.TERM_LOCAL_RULES
