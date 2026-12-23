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


@pytest.mark.parametrize("rule", sorted(RULES))
def test_every_rule_is_covered_by_a_fixture(rule):
    """Guards a new rule from landing without a test in this file."""
    source = open(__file__).read()
    assert f'"{rule}"' in source


def test_every_rule_and_fix_has_ui_text_in_the_english_locale():
    """The UI translates message/fix codes; a rule without text would fall back
    to the English message and miss the other locales."""
    import json
    from pathlib import Path

    locale = (Path(__file__).resolve().parents[4]
              / "frontend/src/i18n/locales/en/semantic-models.json")
    lint = json.loads(locale.read_text(encoding="utf-8"))["lint"]
    assert set(lint["rules"]) == set(RULES)
    assert set(lint["messages"]) == set(RULES)
    fixes = {spec.fix for spec in RULES.values()}
    assert set(lint["fixes"]) == fixes
    for rule_id, spec in RULES.items():
        finding = ontology_lint._finding(rule_id, ontology_lint.URIRef(NS + "x"), "m")
        assert finding.message_code == f"ontology_lint.message.{rule_id}"
        assert finding.fix_code == f"ontology_lint.fix.{spec.fix}"
