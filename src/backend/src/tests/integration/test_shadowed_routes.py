"""Routes that an earlier route of the same method shadowed answer again (#2068).

Starlette dispatches to the first route whose pattern matches, so a later
route that an earlier one matches never runs:

* ``DELETE /api/workflows/executions`` went to ``DELETE /api/workflows/{workflow_id}``
  and answered 404 "Workflow not found".
* ``GET /api/data-catalog/tables/{fqn}/lineage``, ``/impact`` and
  ``/columns/{column}/lineage`` went to ``GET /api/data-catalog/tables/{fqn:path}``,
  which looked up a table named ``<fqn>/lineage``.
* ``DELETE /api/knowledge/concepts/{iri}/owners/{email}`` went to
  ``DELETE /api/knowledge/concepts/{iri:path}``, which looked up a concept named
  ``<iri>/owners/<email>``.

The guard at the end checks every route of the app.
"""
import re
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.routing import APIRoute

from src.app import app
from src.common.app_state import set_app_state_manager
from src.common.workspace_client import get_obo_workspace_client
from src.controller.semantic_models_manager import SemanticModelsManager
from src.db_models.process_workflows import WorkflowExecutionDb
from src.models.data_catalog import ImpactAnalysis, LineageGraph, TableInfo
from src.routes import data_catalog_routes

FQN = "main.sales.orders"


# --------------------------------------------------------------------------
# Data catalog: lineage, column lineage and impact
# --------------------------------------------------------------------------

class _FakeCatalog:
    def __init__(self):
        self.calls = []

    def get_table_details(self, fqn):
        self.calls.append(("details", fqn))
        catalog, schema, name = (fqn.split(".") + ["", "", ""])[:3]
        return TableInfo(full_name=fqn, name=name or fqn, schema_name=schema, catalog_name=catalog)

    def get_table_lineage(self, fqn, direction):
        self.calls.append(("lineage", fqn, direction))
        return LineageGraph(root_node=fqn, direction=direction)

    def get_column_lineage(self, fqn, column, direction):
        self.calls.append(("column_lineage", fqn, column, direction))
        return LineageGraph(root_node=f"{fqn}.{column}", direction=direction)

    def get_impact_analysis(self, fqn, column):
        self.calls.append(("impact", fqn, column))
        return ImpactAnalysis(source_table=fqn, source_column=column)


@pytest.fixture
def catalog(monkeypatch):
    fake = _FakeCatalog()
    monkeypatch.setattr(data_catalog_routes, "_get_manager", lambda *_a, **_k: fake)
    app.dependency_overrides[get_obo_workspace_client] = lambda: MagicMock()
    yield fake
    app.dependency_overrides.pop(get_obo_workspace_client, None)


def test_table_lineage_reaches_its_handler(client, catalog):
    response = client.get(f"/api/data-catalog/tables/{FQN}/lineage?direction=upstream")

    assert response.status_code == 200, response.text
    assert response.json()["root_node"] == FQN
    assert catalog.calls == [("lineage", FQN, "upstream")]


def test_table_lineage_still_validates_the_direction(client, catalog):
    response = client.get(f"/api/data-catalog/tables/{FQN}/lineage?direction=sideways")

    assert response.status_code == 422, response.text
    assert catalog.calls == []


def test_column_lineage_reaches_its_handler(client, catalog):
    response = client.get(f"/api/data-catalog/tables/{FQN}/columns/order_id/lineage")

    assert response.status_code == 200, response.text
    assert response.json()["root_node"] == f"{FQN}.order_id"
    assert catalog.calls == [("column_lineage", FQN, "order_id", "both")]


def test_impact_reaches_its_handler(client, catalog):
    response = client.get(f"/api/data-catalog/tables/{FQN}/impact?column=order_id")

    assert response.status_code == 200, response.text
    assert response.json()["source_table"] == FQN
    assert catalog.calls == [("impact", FQN, "order_id")]


def test_table_details_are_unchanged(client, catalog):
    response = client.get(f"/api/data-catalog/tables/{FQN}")

    assert response.status_code == 200, response.text
    assert response.json()["full_name"] == FQN
    assert catalog.calls == [("details", FQN)]


def test_an_encoded_fqn_reaches_the_lineage_handler(client, catalog):
    """The frontend sends the FQN through encodeURIComponent."""
    response = client.get("/api/data-catalog/tables/main.sales.orders%20v2/lineage")

    assert response.status_code == 200, response.text
    assert catalog.calls == [("lineage", "main.sales.orders v2", "both")]


# --------------------------------------------------------------------------
# Knowledge: removing a concept owner through the path-form alias
# --------------------------------------------------------------------------

@pytest.fixture
def semantic_models_manager(db_session, tmp_path: Path):
    data_dir = tmp_path / "sm_data"
    (data_dir / "cache").mkdir(parents=True, exist_ok=True)
    (data_dir / "taxonomies").mkdir(parents=True, exist_ok=True)
    manager = SemanticModelsManager(db=db_session, data_dir=data_dir)
    app.state.semantic_models_manager = manager
    set_app_state_manager("semantic_models_manager", manager)

    class _Noop:
        def __getattr__(self, _name):
            return lambda *_a, **_k: {"created": 0, "updated": 0}

    app.state.ontology_schema_manager = _Noop()
    app.state.audit_manager = _Noop()
    yield manager
    for attr in ("semantic_models_manager", "ontology_schema_manager", "audit_manager"):
        if hasattr(app.state, attr):
            delattr(app.state, attr)


@pytest.fixture
def concept(client, semantic_models_manager):
    collection = client.post("/api/knowledge/collections", json={
        "label": f"Owners {uuid.uuid4().hex[:8]}", "collection_type": "glossary",
        "scope_level": "enterprise"})
    assert collection.status_code == 200, collection.text
    created = client.post("/api/knowledge/concepts", json={
        "collection_iri": collection.json()["iri"], "label": "Owned Term"})
    assert created.status_code == 200, created.text
    return created.json()


def _owner_emails(body):
    return {(o.get("user_uri") or "").rsplit(":", 1)[-1] for o in body.get("owners") or []}


def test_path_form_owner_removal_reaches_its_handler(client, concept):
    iri, email = concept["iri"], "steward@example.com"
    added = client.post(f"/api/knowledge/concepts/{iri}/owners",
                        json={"user_email": email, "role": "data_steward"})
    assert added.status_code == 200, added.text
    assert email in _owner_emails(added.json())

    removed = client.delete(f"/api/knowledge/concepts/{iri}/owners/{email}")

    assert removed.status_code == 200, removed.text
    assert email not in _owner_emails(removed.json())
    # The concept itself is still there
    after = client.get("/api/knowledge/concepts/by-iri", params={"iri": iri})
    assert after.status_code == 200, after.text
    assert email not in _owner_emails(after.json())


def test_path_form_delete_of_a_concept_named_like_an_owner_path_still_deletes_it(
        client, semantic_models_manager, monkeypatch):
    """The owner route now takes ``<iri>/owners/<x>``; a concept with that IRI is still deleted."""
    whole = "http://example.org/teams/owners/alice"
    deleted = []
    monkeypatch.setattr(semantic_models_manager, "get_concept",
                        lambda iri: {"iri": iri} if iri == whole else None)
    monkeypatch.setattr(semantic_models_manager, "delete_concept",
                        lambda iri, *_a, **_k: deleted.append(iri) or True)

    response = client.delete(f"/api/knowledge/concepts/{whole}")

    assert response.status_code == 200, response.text
    assert deleted == [whole]


def test_path_form_concept_delete_is_unchanged(client, concept):
    deleted = client.delete(f"/api/knowledge/concepts/{concept['iri']}")

    assert deleted.status_code == 200, deleted.text
    gone = client.get("/api/knowledge/concepts/by-iri", params={"iri": concept["iri"]})
    assert gone.status_code == 404


# --------------------------------------------------------------------------
# Workflows: bulk delete of executions
# --------------------------------------------------------------------------

def _execution(db_session, status):
    row = WorkflowExecutionDb(id=str(uuid.uuid4()), workflow_id=f"wf-{uuid.uuid4().hex[:8]}",
                              status=status, triggered_by="admin@example.com")
    db_session.add(row)
    db_session.commit()
    return row.id


def test_bulk_execution_delete_reaches_its_handler(client, db_session):
    failed = _execution(db_session, "failed")
    running = _execution(db_session, "running")

    response = client.delete("/api/workflows/executions?status=failed")

    assert response.status_code == 200, response.text
    assert response.json()["count"] >= 1
    db_session.expire_all()
    assert db_session.get(WorkflowExecutionDb, failed) is None
    assert db_session.get(WorkflowExecutionDb, running) is not None


def test_bulk_execution_delete_still_needs_a_filter(client):
    response = client.delete("/api/workflows/executions")

    assert response.status_code == 400, response.text
    assert "filter" in response.text


def test_workflow_delete_by_id_is_unchanged(client):
    response = client.delete(f"/api/workflows/{uuid.uuid4()}")

    assert response.status_code == 404, response.text
    assert "Workflow not found" in response.text


# --------------------------------------------------------------------------
# Guard: no route of the app is shadowed by an earlier one
# --------------------------------------------------------------------------

# Fixed by its own PR; drop the entry once that PR is merged.
PENDING = {
    "GET /api/data-contracts/my-drafts": "#2065, fixed by #2067",
}


def _app_routes():
    """Every route of the app, in the order the app tries them."""
    try:
        from fastapi.routing import iter_route_contexts
    except ImportError:  # FastAPI before included routers became lazy
        return [r for r in app.routes if isinstance(r, APIRoute)]
    return [r for r in iter_route_contexts(app.router.routes) if r.methods]


# A value each convertor accepts, so a typed parameter gets a URL it matches
_SAMPLES = {"int": "1", "float": "1.5", "uuid": "00000000-0000-0000-0000-000000000001"}


def _sample(path):
    """A URL the route itself matches: one segment per parameter."""
    return re.sub(r"\{[^}:]+(?::(\w+))?\}", lambda m: _SAMPLES.get(m.group(1), "x1"), path)


def test_the_guard_sees_the_whole_app():
    paths = {r.path for r in _app_routes()}

    assert len(paths) > 300
    assert "/api/workflows/executions" in paths
    assert "/api/data-catalog/tables/{table_fqn:path}/lineage" in paths
    assert "/api/knowledge/concepts/{concept_iri:path}/owners/{user_email}" in paths


def test_the_guard_reports_a_shadowed_route():
    """The check used below catches the original bug's shape."""
    from fastapi import APIRouter

    router = APIRouter()
    router.add_api_route("/t/{fqn:path}", lambda: None, methods=["GET"])
    router.add_api_route("/t/{fqn:path}/lineage", lambda: None, methods=["GET"])

    assert _shadowed(router.routes) == ["GET /t/{fqn:path}/lineage (by /t/{fqn:path})"]


def test_the_guard_reports_a_route_shadowed_by_a_typed_parameter():
    from fastapi import APIRouter

    router = APIRouter()
    router.add_api_route("/n/{a:int}", lambda: None, methods=["DELETE"])
    router.add_api_route("/n/{b:int}", lambda: None, methods=["DELETE"])
    router.add_api_route("/n/latest", lambda: None, methods=["DELETE"])

    assert _shadowed(router.routes) == ["DELETE /n/{b:int} (by /n/{a:int})"]


def _shadowed(routes):
    """Routes that an earlier route of the same method takes a URL from.

    One sample URL per route is tried, so a route that an earlier one
    shadows only for some values (say a multi-segment ``:path`` value) is
    not reported.
    """
    found = []
    for i, route in enumerate(routes):
        sample = _sample(route.path)
        assert route.path_regex.match(sample), f"no sample URL for {route.path}"
        for method in sorted(route.methods):
            # An identical path matches too: a second registration never runs
            earlier = next((e for e in routes[:i]
                            if method in e.methods and e.path_regex.match(sample)), None)
            if earlier is not None:
                found.append(f"{method} {route.path} (by {earlier.path})")
    return found


def test_no_route_of_the_app_is_shadowed_by_an_earlier_one():
    """A route whose path an earlier route of the same method matches never runs.

    The app's routes are checked in dispatch order, across routers, so a
    route shadowed by another router's earlier route fails too.
    """
    shadowed = [s for s in _shadowed(_app_routes()) if s.split(" (by")[0] not in PENDING]

    assert shadowed == []
