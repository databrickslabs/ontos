"""The read-only lint_ontology MCP / assistant tool."""

import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import asyncio
from unittest.mock import MagicMock

import pytest
from rdflib import URIRef

from src.common.features import FeatureAccessLevel
from src.controller.semantic_models_manager import SemanticModelsManager
from src.models.semantic_models import SemanticModelCreate
from src.tools.base import ToolCaller, ToolContext
from src.tools.registry import create_default_registry

TTL = """
@prefix : <http://example.com/lint#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:A a owl:Class ; rdfs:label "A" ; rdfs:comment "a" .
:B a owl:Class ; rdfs:comment "b" ; rdfs:subClassOf :A .
:C a owl:Class ; rdfs:label "C" ; rdfs:comment "c" ; rdfs:subClassOf :D .
:D a owl:Class ; rdfs:label "D" ; rdfs:comment "d" ; rdfs:subClassOf :C .
"""
B_IRI = "http://example.com/lint#B"


@pytest.fixture
def manager(db_session, tmp_path):
    data_dir = tmp_path / "sm"
    (data_dir / "taxonomies").mkdir(parents=True)
    return SemanticModelsManager(db=db_session, data_dir=data_dir)


@pytest.fixture
def collection(manager):
    coll = manager.create_collection(label="Lint Me", collection_type="ontology",
                                     created_by="t@x")
    manager._graph.get_context(URIRef(coll["iri"])).parse(data=TTL, format="turtle")
    return coll["iri"]


def _ctx(manager, levels=None):
    caller = ToolCaller(email="sue@example.com", auth_path="test",
                        permissions=dict(levels if levels is not None
                                         else {"semantic-models": FeatureAccessLevel.READ_ONLY}))
    return ToolContext(db=MagicMock(), settings=MagicMock(), caller=caller,
                       semantic_models_manager=manager)


def _run(manager, args, levels=None):
    registry = create_default_registry()
    return asyncio.run(registry.execute("lint_ontology", _ctx(manager, levels), args))


def test_the_tool_is_registered_read_only_with_a_semantic_scope():
    tool = create_default_registry().get("lint_ontology")
    assert tool.required_scope == "semantic:read"
    assert tool.required_permission == ("semantic-models", FeatureAccessLevel.READ_ONLY)
    assert tool.required_params == []


def test_it_returns_the_findings_of_a_collection(manager, collection):
    res = _run(manager, {"collection_iri": collection})
    assert res.success, res.error
    data = res.data
    assert data["collections_checked"] == [collection]
    ids = {(f["rule_id"], f["iri"]) for f in data["findings"]}
    assert ("missing_label", B_IRI) in ids
    assert any(r == "subclass_cycle" for r, _ in ids)
    # The same findings the REST run returns, errors first.
    rest = manager.lint_collection(collection)["findings"]
    assert {(f["rule_id"], f["iri"]) for f in rest} == ids
    assert data["findings"][0]["severity"] == "error"
    assert data["by_severity"]["error"] == 2
    assert data["findings"][0]["collection_iri"] == collection


def test_min_severity_and_limit_narrow_the_result(manager, collection):
    only_errors = _run(manager, {"collection_iri": collection, "min_severity": "error"}).data
    assert {f["severity"] for f in only_errors["findings"]} == {"error"}
    limited = _run(manager, {"collection_iri": collection, "limit": 1}).data
    assert len(limited["findings"]) == 1 and limited["truncated"] is True
    assert limited["total_findings"] > 1


def test_a_bad_min_severity_and_an_unknown_collection_are_coded_errors(manager, collection):
    bad = _run(manager, {"collection_iri": collection, "min_severity": "fatal"})
    assert bad.success is False and bad.error_code == "invalid_min_severity"
    missing = _run(manager, {"collection_iri": "urn:glossary:nope"})
    assert missing.success is False and missing.error_code == "collection_not_found"


def test_dismissed_findings_are_left_out_unless_asked(manager, collection):
    manager.set_lint_decision(collection, "missing_label", B_IRI, "dismiss", None, "a@x")
    quiet = _run(manager, {"collection_iri": collection}).data["findings"]
    assert ("missing_label", B_IRI) not in {(f["rule_id"], f["iri"]) for f in quiet}
    shown = _run(manager, {"collection_iri": collection, "include_dismissed": True}).data
    assert any(f["state"] == "dismissed" for f in shown["findings"])


def test_without_a_collection_it_checks_authored_ones_and_skips_third_party(manager, collection):
    manager.create(SemanticModelCreate(
        name="lib", format="rdfs", content_text=TTL, original_filename="x_import.ttl"),
        "system@industry-library")
    manager.rebuild_graph_from_enabled()
    data = _run(manager, {}).data
    assert collection in data["collections_checked"]
    assert "urn:semantic-model:lib" in data["skipped_third_party"]
    assert all(f["collection_iri"] != "urn:semantic-model:lib" for f in data["findings"])


def test_it_respects_the_callers_permission_on_semantic_models(manager, collection):
    for levels in ({}, {"semantic-models": FeatureAccessLevel.NONE},
                   {"data-products": FeatureAccessLevel.ADMIN}):
        res = _run(manager, {"collection_iri": collection}, levels)
        assert res.success is False
        assert res.error_code == "tool_not_permitted"


def test_the_tool_reads_everything_once_and_off_the_loop(manager, collection, monkeypatch):
    from src.tests.unit.test_ontology_lint_routes import watch_db_threads

    scans = []
    real_known = manager.lint_known_iris
    monkeypatch.setattr(manager, "lint_known_iris", lambda: scans.append(1) or real_known())
    seen = watch_db_threads(monkeypatch, manager)

    def run_all() -> list:
        seen["db"].clear()
        seen["worker"].clear()
        scans.clear()
        res = _run(manager, {})
        assert res.success, res.error
        assert seen["worker"] and not any(seen["worker"])
        # No database read on the event loop's thread.
        assert seen["db"] and [label for label, on_loop in seen["db"] if on_loop] == []
        assert scans == [1]  # one scan of the IRIs every model declares
        return [label for label, _ in seen["db"]]

    few = run_all()
    for n in range(3):
        manager.create_collection(label=f"More {n}", collection_type="ontology", created_by="t@x")
    many = run_all()
    # One listing and one read of the models for the whole run, whatever the
    # number of collections.
    assert many.count("get_collections") == 1 and "get_collection" not in many
    assert many.count("get_multi") == few.count("get_multi")


def test_by_severity_counts_open_findings_like_the_rest_summary(manager, collection):
    manager.set_lint_decision(collection, "missing_label", B_IRI, "accept", None, "a@x")
    data = _run(manager, {"collection_iri": collection, "include_dismissed": True}).data
    rest = manager.lint_collection(collection, include_dismissed=True)["summary"]
    # The accepted finding is listed with its state but not counted.
    assert any(f["state"] == "accepted" for f in data["findings"])
    assert data["by_severity"] == {
        sev: rest["by_severity"].get(sev, 0) for sev in ("error", "warning", "info")
    }
    assert data["by_severity"]["warning"] == 0


def test_a_too_large_third_party_vocabulary_is_reported_as_skipped(
    manager, collection, monkeypatch
):
    from src.controller import ontology_lint

    monkeypatch.setattr(manager, "_is_third_party_collection", lambda *_a, **_k: True)
    monkeypatch.setattr(ontology_lint, "THIRD_PARTY_MAX_TRIPLES", 1)
    res = _run(manager, {"collection_iri": collection, "include_third_party": True})
    assert res.success, res.error
    assert res.data["findings"] == [] and res.data["collections_checked"] == []
    [skipped] = res.data["skipped_too_large"]
    assert skipped["collection_iri"] == collection and skipped["max_triples"] == 1
    assert skipped["triples"] > 1
