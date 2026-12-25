"""Loading or clearing demo data refreshes the knowledge graph (#2212).

The packs write ``rdf_triples`` straight through SQL, behind the back of the
SemanticModelsManager, whose in-memory graph is built at startup. Without a
refresh, a loaded pack's concepts answered 404 until a restart, and a cleared
pack's concepts were still served.

The routes read a one-concept pack here (the real packs are Postgres SQL), and the
concept is resolved through ``GET /api/knowledge/concepts/by-iri`` as the concept
chips on the demo pages resolve it.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.common.manager_dependencies import get_audit_manager

CONCEPT_IRI = "http://demo.ontos.app/concepts#CacheRefreshProbe"
BY_IRI = "/api/knowledge/concepts/by-iri"

# SQLite has no NOW(); the packs' other syntax (multi-row VALUES, true/false) it runs.
# The ids are written as the tests' SQLite keeps a UUID column (32 hex digits, no
# dashes), so the clear, which looks the pack's ids up through that column, finds them.
ONE_CONCEPT_PACK = f"""
INSERT INTO rdf_triples (id, subject_uri, predicate_uri, object_value, object_is_uri, context_name, source_type, source_identifier, created_by, created_at) VALUES
('0f2212a1000040008000000000000001', '{CONCEPT_IRI}', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', CURRENT_TIMESTAMP),
('0f2212a1000040008000000000000002', '{CONCEPT_IRI}', 'http://www.w3.org/2000/01/rdf-schema#label', 'Cache Refresh Probe', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', CURRENT_TIMESTAMP);
"""


@pytest.fixture(autouse=True)
def audit():
    app.dependency_overrides[get_audit_manager] = lambda: MagicMock()
    yield
    app.dependency_overrides.pop(get_audit_manager, None)


@pytest.fixture
def one_concept_pack(monkeypatch):
    """The retail pack is the one-concept pack, the other packs are empty."""
    real_read_text = Path.read_text

    def _read_text(self, *args, **kwargs):
        if self.name == "demo_data_retail.sql":
            return ONE_CONCEPT_PACK
        if self.name.startswith("demo_data_") and self.suffix == ".sql":
            return ""
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _read_text)


def test_load_and_clear_refresh_the_concepts(client: TestClient, one_concept_pack):
    assert client.get(BY_IRI, params={"iri": CONCEPT_IRI}).status_code == 404

    res = client.post("/api/settings/demo-data/load?preset=retail")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "success", res.json()["failures"]
    assert res.json()["warnings"] == []

    res = client.get(BY_IRI, params={"iri": CONCEPT_IRI})
    assert res.status_code == 200, res.text

    res = client.delete("/api/settings/demo-data")
    assert res.status_code == 200, res.text
    assert res.json()["deleted_counts"].get("rdf_triples") == 2, res.json()
    assert res.json()["warnings"] == []

    assert client.get(BY_IRI, params={"iri": CONCEPT_IRI}).status_code == 404


def test_failed_graph_rebuild_is_reported_not_hidden(
    client: TestClient, one_concept_pack, monkeypatch
):
    """The data still loads and clears, but the response says the concepts are stale."""
    manager = app.state.semantic_models_manager

    def _fail():
        raise RuntimeError("graph rebuild failed")

    monkeypatch.setattr(manager, "rebuild_graph_from_enabled", _fail)

    res = client.post("/api/settings/demo-data/load?preset=retail")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "success", res.json()["failures"]
    assert [w["code"] for w in res.json()["warnings"]] == ["demo_graph_refresh_failed"]

    res = client.delete("/api/settings/demo-data")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "success"
    assert [w["code"] for w in res.json()["warnings"]] == ["demo_graph_refresh_failed"]
