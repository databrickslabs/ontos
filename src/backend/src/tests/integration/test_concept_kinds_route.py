"""``GET /api/knowledge/concepts/kinds`` (#1625): the kind of each linked concept, in one
read, with ``null`` (not a 404) for an IRI that isn't loaded."""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.app import app
from src.common.app_state import set_app_state_manager
from src.controller.semantic_models_manager import SemanticModelsManager
from src.routes.semantic_models_routes import MAX_CONCEPT_KIND_IRIS


@pytest.fixture
def semantic_models_manager(db_session: Session, tmp_path: Path):
    data_dir = tmp_path / "sm_data"
    (data_dir / "cache").mkdir(parents=True, exist_ok=True)
    (data_dir / "taxonomies").mkdir(parents=True, exist_ok=True)
    manager = SemanticModelsManager(db=db_session, data_dir=data_dir)
    app.state.semantic_models_manager = manager
    set_app_state_manager("semantic_models_manager", manager)

    class _NoopOSM:
        def sync_asset_types(self, *_args, **_kwargs):
            return {"created": 0, "updated": 0}

    class _NoopAudit:
        def log_action(self, *_args, **_kwargs):
            return None

        def log_event(self, *_args, **_kwargs):
            return None

    app.state.ontology_schema_manager = _NoopOSM()
    app.state.audit_manager = _NoopAudit()
    yield manager
    for attr in ("semantic_models_manager", "ontology_schema_manager", "audit_manager"):
        if hasattr(app.state, attr):
            delattr(app.state, attr)


@pytest.fixture
def make_concept(client: TestClient, semantic_models_manager):
    def _make(label: str, concept_type: str | None = None) -> dict:
        r = client.post(
            "/api/knowledge/collections",
            json={
                "label": f"Kinds Coll {uuid.uuid4().hex[:8]}",
                "collection_type": "glossary",
                "scope_level": "enterprise",
            },
        )
        assert r.status_code == 200, r.text
        body = {"collection_iri": r.json()["iri"], "label": label}
        if concept_type:
            body["concept_type"] = concept_type
        r = client.post("/api/knowledge/concepts", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    return _make


def test_kinds_answer_the_kind_get_concept_reports(client: TestClient, make_concept):
    term = make_concept("Kinds Term", "term")
    klass = make_concept("Kinds Class", "class")

    r = client.get("/api/knowledge/concepts/kinds", params=[("iri", term["iri"]), ("iri", klass["iri"])])

    assert r.status_code == 200, r.text
    kinds = r.json()["kinds"]
    for concept in (term, klass):
        by_iri = client.get("/api/knowledge/concepts/by-iri", params={"iri": concept["iri"]}).json()
        assert kinds[concept["iri"]] == by_iri["concept_type"]
    assert kinds[term["iri"]] == "term"
    assert kinds[klass["iri"]] == "class"


def test_an_iri_that_is_not_loaded_is_null_not_404(client: TestClient, make_concept):
    term = make_concept("Kinds Known")

    r = client.get(
        "/api/knowledge/concepts/kinds",
        params=[("iri", term["iri"]), ("iri", "urn:does-not-exist")],
    )

    assert r.status_code == 200, r.text
    assert r.json()["kinds"]["urn:does-not-exist"] is None
    assert r.json()["kinds"][term["iri"]] is not None


def test_blank_and_repeated_iris_are_answered_once(client: TestClient, semantic_models_manager):
    r = client.get(
        "/api/knowledge/concepts/kinds",
        params=[("iri", "urn:x:a"), ("iri", " urn:x:a "), ("iri", "  ")],
    )

    assert r.status_code == 200, r.text
    assert r.json() == {"kinds": {"urn:x:a": None}}


def test_iri_is_required(client: TestClient, semantic_models_manager):
    assert client.get("/api/knowledge/concepts/kinds").status_code == 422


def test_more_iris_than_the_limit_are_refused(client: TestClient, semantic_models_manager):
    params = [("iri", f"urn:x:{i}") for i in range(MAX_CONCEPT_KIND_IRIS + 1)]
    assert client.get("/api/knowledge/concepts/kinds", params=params).status_code == 422


def test_the_limit_counts_distinct_iris(client: TestClient, semantic_models_manager):
    params = [("iri", f"urn:x:{i}") for i in range(MAX_CONCEPT_KIND_IRIS)] + [("iri", "urn:x:0"), ("iri", " ")]
    r = client.get("/api/knowledge/concepts/kinds", params=params)
    assert r.status_code == 200, r.text
    assert len(r.json()["kinds"]) == MAX_CONCEPT_KIND_IRIS


def test_the_route_is_not_taken_by_the_deprecated_path_form(client: TestClient, semantic_models_manager):
    """``/knowledge/concepts/{concept_iri:path}`` would read ``kinds`` as an IRI (404)."""
    r = client.get("/api/knowledge/concepts/kinds", params={"iri": "urn:x:b"})
    assert r.status_code == 200, r.text
