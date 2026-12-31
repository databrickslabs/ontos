"""REST endpoints of the ontology lint: run, decide (accept / dismiss / reopen)."""

import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
from rdflib import URIRef

from src.app import app
from src.common.app_state import set_app_state_manager
from src.common.authorization import PermissionChecker
from src.common.features import FeatureAccessLevel
from src.routes import semantic_models_routes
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


class _Audit:
    def __init__(self):
        self.calls = []

    def log_action(self, *_args, **kwargs):
        self.calls.append(kwargs)

    def log_event(self, *_args, **_kwargs):
        return None


@pytest.fixture
def manager(db_session, tmp_path):
    data_dir = tmp_path / "sm"
    (data_dir / "taxonomies").mkdir(parents=True)
    manager = SemanticModelsManager(db=db_session, data_dir=data_dir)
    audit = _Audit()
    app.state.semantic_models_manager = manager
    app.state.audit_manager = audit
    set_app_state_manager("semantic_models_manager", manager)
    manager.audit = audit
    yield manager
    for attr in ("semantic_models_manager", "audit_manager"):
        if hasattr(app.state, attr):
            delattr(app.state, attr)


@pytest.fixture
def collection(manager):
    coll = manager.create_collection(label="Lint Me", collection_type="ontology",
                                     created_by="t@x")
    manager._graph.get_context(URIRef(coll["iri"])).parse(data=TTL, format="turtle")
    return coll["iri"]


def _levels(path, method):
    for route in semantic_models_routes.router.routes:
        route_path = getattr(route, "path", "")
        if route_path == path and method in getattr(route, "methods", ()):
            return [d.call.required_level for d in route.dependant.dependencies
                    if isinstance(d.call, PermissionChecker)]
    raise AssertionError(f"no route {method} {path}")


def test_the_run_needs_read_only_and_a_decision_needs_read_write():
    assert _levels("/api/knowledge/collections/{collection_iri:path}/lint", "GET") \
        == [FeatureAccessLevel.READ_ONLY]
    assert _levels("/api/semantic-models/{model_id}/lint", "GET") == [FeatureAccessLevel.READ_ONLY]
    assert _levels("/api/knowledge/lint/decisions", "POST") == [FeatureAccessLevel.READ_WRITE]


def test_lint_a_collection_returns_findings_with_code_params_and_fix(client, collection):
    r = client.get(f"/api/knowledge/collections/{collection}/lint")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["collection_iri"] == collection and body["excluded"] is False
    finding = next(f for f in body["findings"]
                   if f["rule_id"] == "missing_label" and f["iri"] == B_IRI)
    assert finding["severity"] == "warning" and finding["state"] == "open"
    assert finding["message_code"] == "ontology_lint.message.missing_label"
    assert finding["fix_code"] == "ontology_lint.fix.add_label"
    assert finding["message"] and finding["params"] == {}
    assert body["summary"]["open"] == len(body["findings"])


def test_the_lint_route_does_not_shadow_the_collection_get(client, collection):
    r = client.get(f"/api/knowledge/collections/{collection}")
    assert r.status_code == 200 and r.json()["iri"] == collection


def test_lint_an_unknown_collection_is_a_coded_404(client, manager):
    r = client.get("/api/knowledge/collections/urn:glossary:nope/lint")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "collection_not_found"
    assert r.json()["detail"]["params"] == {"collection_iri": "urn:glossary:nope"}


def test_lint_an_uploaded_model_by_id(client, manager):
    created = manager.create(SemanticModelCreate(
        name="up-model", format="rdfs", content_text=TTL, original_filename="a.ttl"), "ann@x")
    manager.rebuild_graph_from_enabled()
    r = client.get(f"/api/semantic-models/{created.id}/lint")
    assert r.status_code == 200, r.text
    assert r.json()["collection_iri"] == "urn:semantic-model:up-model"
    assert any(f["rule_id"] == "missing_label" for f in r.json()["findings"])
    missing = client.get("/api/semantic-models/nope/lint")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "semantic_model_not_found"


def test_a_third_party_model_is_excluded_by_default_and_included_on_request(client, manager):
    created = manager.create(SemanticModelCreate(
        name="lib", format="rdfs", content_text=TTL, original_filename="fibo_import.ttl"),
        "system@industry-library")
    manager.rebuild_graph_from_enabled()
    default = client.get(f"/api/semantic-models/{created.id}/lint").json()
    assert default["third_party"] is True and default["excluded"] is True
    assert default["findings"] == []
    asked = client.get(f"/api/semantic-models/{created.id}/lint?include_third_party=true").json()
    assert asked["excluded"] is False and asked["findings"]


def _decide(client, collection, action, rule="missing_label", iri=B_IRI, note=None):
    return client.post("/api/knowledge/lint/decisions", json={
        "collection_iri": collection, "rule_id": rule, "iri": iri, "action": action,
        "note": note})


def test_dismiss_accept_and_reopen_over_http(client, manager, collection):
    run = f"/api/knowledge/collections/{collection}/lint"
    r = _decide(client, collection, "dismiss", note="not a problem")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "dismissed" and r.json()["note"] == "not a problem"
    assert r.json()["decided_by"]
    assert not any(f["rule_id"] == "missing_label" and f["iri"] == B_IRI
                   for f in client.get(run).json()["findings"])
    shown = client.get(run + "?include_dismissed=true").json()
    assert any(f["state"] == "dismissed" for f in shown["findings"])
    assert shown["summary"]["dismissed"] == 1

    assert _decide(client, collection, "accept").json()["state"] == "accepted"
    accepted = [f for f in client.get(run).json()["findings"]
                if f["rule_id"] == "missing_label" and f["iri"] == B_IRI]
    assert accepted and accepted[0]["state"] == "accepted"

    assert _decide(client, collection, "reopen").json()["state"] == "open"
    reopened = [f for f in client.get(run).json()["findings"]
                if f["rule_id"] == "missing_label" and f["iri"] == B_IRI]
    assert reopened and reopened[0]["state"] == "open"


def test_a_decision_is_audited(client, manager, collection):
    _decide(client, collection, "dismiss")
    assert [c["action"] for c in manager.audit.calls] == ["LINT_DISMISS"]
    assert manager.audit.calls[0]["details"]["rule_id"] == "missing_label"


@pytest.mark.parametrize("payload,status,code", [
    ({"rule_id": "nope"}, 400, "unknown_lint_rule"),
    ({"collection_iri": "urn:glossary:nope"}, 404, "collection_not_found"),
])
def test_a_bad_decision_is_a_coded_error(client, manager, collection, payload, status, code):
    body = {"collection_iri": collection, "rule_id": "missing_label", "iri": B_IRI,
            "action": "dismiss", **payload}
    r = client.post("/api/knowledge/lint/decisions", json=body)
    assert r.status_code == status and r.json()["detail"]["code"] == code


def test_an_unknown_action_is_a_coded_400(client, manager, collection):
    r = client.post("/api/knowledge/lint/decisions", json={
        "collection_iri": collection, "rule_id": "missing_label", "iri": B_IRI,
        "action": "delete"})
    assert r.status_code == 400
    assert r.json()["detail"] == {
        "code": "unknown_lint_action", "message": "Unknown lint action",
        "params": {"action": "delete"},
    }


@pytest.mark.parametrize("payload", [
    {"iri": "x"},                                       # not a term of the collection
    {"iri": "http://example.com/lint#A"},               # A has a label: no finding
    {"rule_id": "missing_comment"},                     # B has a comment
])
def test_a_decision_on_something_that_is_not_a_finding_is_a_coded_404(
    client, manager, collection, payload
):
    from src.db_models.ontology_lint import OntologyLintDecisionDb

    body = {"collection_iri": collection, "rule_id": "missing_label", "iri": B_IRI,
            "action": "dismiss", **payload}
    r = client.post("/api/knowledge/lint/decisions", json=body)
    assert r.status_code == 404
    detail = r.json()["detail"]
    assert detail["code"] == "lint_finding_not_found"
    assert detail["params"] == {"rule_id": body["rule_id"], "iri": body["iri"]}
    assert manager._db.query(OntologyLintDecisionDb).count() == 0
    # Reopen only removes a decision: any IRI is fine.
    body["action"] = "reopen"
    assert client.post("/api/knowledge/lint/decisions", json=body).status_code == 200


def watch_db_threads(monkeypatch, manager):
    """Record, for each database read of a lint request and for the CPU-bound
    worker, whether it ran on the event loop's thread. The worker also gets a
    session that fails on any use."""
    import asyncio

    from src.controller import semantic_models_manager as manager_module
    from src.repositories import ontology_lint_repository as lint_repo_module

    seen = {"db": [], "worker": []}

    def on_loop() -> bool:
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    class NoSession:
        def __getattr__(self, name):
            raise AssertionError(f"the lint worker used the database session ({name})")

    def spy_db(owner, name, label):
        real = getattr(owner, name)

        def wrapper(*args, **kwargs):
            seen["db"].append((label, on_loop()))
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    spy_db(manager, "get_collection", "get_collection")
    spy_db(manager, "get_collections", "get_collections")
    spy_db(manager, "collection_iri_of_model", "model")
    spy_db(manager, "_is_third_party_collection", "third_party")
    spy_db(manager_module.semantic_models_repo, "get_multi", "get_multi")
    spy_db(lint_repo_module.ontology_lint_repo, "decisions_for_model", "decisions")

    real_run = manager.lint_run

    def run(*args, **kwargs):
        seen["worker"].append(on_loop())
        real_db, manager._db = manager._db, NoSession()
        try:
            return real_run(*args, **kwargs)
        finally:
            manager._db = real_db

    monkeypatch.setattr(manager, "lint_run", run)
    return seen


def test_a_lint_run_reads_the_database_and_computes_off_the_loop(
    client, manager, collection, monkeypatch
):
    seen = watch_db_threads(monkeypatch, manager)
    created = manager.create(SemanticModelCreate(
        name="up-loop", format="rdfs", content_text=TTL, original_filename="a.ttl"), "ann@x")
    manager.rebuild_graph_from_enabled()
    seen["db"].clear()  # the setup above is not the request
    assert client.get(f"/api/knowledge/collections/{collection}/lint").status_code == 200
    assert client.get(f"/api/semantic-models/{created.id}/lint").status_code == 200
    # Every database read ran on a worker thread: none held the event loop.
    labels = {label for label, _ in seen["db"]}
    assert labels >= {"get_collection", "model", "third_party", "get_multi", "decisions"}
    assert [label for label, on_loop in seen["db"] if on_loop] == []
    assert seen["worker"] == [False, False]


def test_concurrent_lint_requests_each_use_their_own_request_session(
    client, manager, collection, monkeypatch, tmp_path
):
    """The manager singleton's ``_db`` is a ManagerSession: in the worker it
    resolves to the session of the request that started the worker, so two lint
    requests in flight at once never share a session (and none is shared with
    the startup one)."""
    import asyncio
    import threading

    import httpx
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.common import database
    from src.common.database import Base, ManagerSession

    engine = create_engine(f"sqlite:///{tmp_path / 'scoped.db'}")
    Base.metadata.create_all(engine)
    manager_db = ManagerSession(sessionmaker(bind=engine))
    monkeypatch.setattr(database, "_MANAGER_FACTORY_OVERRIDE", None)
    monkeypatch.setattr(manager, "_db", manager_db)

    both_in_flight = threading.Barrier(2, timeout=10)
    seen = []
    real_prepare = manager.lint_prepare

    def prepare(*args, **kwargs):
        both_in_flight.wait()  # the two workers overlap
        scope, session = database._MANAGER_SCOPE.get(), manager_db.current()
        seen.append((scope, session, scope is not None and scope.sessions.get(manager_db)))
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(manager, "lint_prepare", prepare)

    async def two_at_once():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            url = f"/api/knowledge/collections/{collection}/lint"
            return await asyncio.gather(http.get(url), http.get(url))

    try:
        responses = asyncio.run(two_at_once())
    finally:
        manager_db.dispose()
        engine.dispose()
    assert [r.status_code for r in responses] == [200, 200]
    (scope_a, session_a, own_a), (scope_b, session_b, own_b) = seen
    # Each worker ran in its request's scope, on that scope's session.
    assert scope_a is not None and scope_b is not None and scope_a is not scope_b
    assert own_a is session_a and own_b is session_b
    assert session_a is not session_b
    assert manager_db._unscoped == []  # no session opened outside a request
