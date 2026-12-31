"""REST surface of the concept alignment suggestions (#2189) and the read-only MCP tool."""

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.app import app
from src.common.features import FeatureAccessLevel
from src.db_models.concept_alignments import ConceptAlignmentDecisionDb
from src.tools.base import ToolCaller, ToolContext
from src.tools.registry import create_default_registry

from .test_concept_alignment_manager import smm, _fresh_engine_cache  # noqa: F401

CUSTOMER = "http://mine/Customer"
FIBO_CUSTOMER = "http://fibo/Customer"
BASE = "/api/concept-alignments"


@pytest.fixture
def api(client, smm):  # noqa: F811
    app.state.semantic_models_manager = smm
    app.state.search_manager = None
    audit = MagicMock()
    app.state.audit_manager = audit
    client.audit = audit
    yield client
    del app.state.semantic_models_manager
    del app.state.audit_manager


def test_list_suggestions_for_a_concept(api):
    r = api.get(f"{BASE}/concept", params={"iri": CUSTOMER})
    assert r.status_code == 200, r.text
    body = r.json()
    top = body["suggestions"][0]
    assert top["target_iri"] == FIBO_CUSTOMER and top["link_type"] == "skos:exactMatch"
    assert top["evidence_coverage"] == pytest.approx(0.7)
    names = {s["name"]: s for s in top["signals"]}
    assert (
        names["parent"]["informative"] is False and names["parent"]["reason_code"] == "no_parents"
    )
    assert names["embedding"]["informative"] is False
    assert body["run"]["embedding_used"] is False


def test_unknown_concept_has_a_coded_404(api):
    r = api.get(f"{BASE}/concept", params={"iri": "http://mine/Nope"})
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "concept_not_found"


def test_list_suggestions_for_a_collection(api):
    r = api.get(f"{BASE}/collection", params={"iri": "urn:glossary:mine"})
    assert r.status_code == 200, r.text
    assert any(i["concept_iri"] == CUSTOMER for i in r.json()["items"])


def test_a_collection_page_is_at_most_100_concepts(api):
    ok = api.get(f"{BASE}/collection", params={"iri": "urn:glossary:mine", "limit": 100})
    assert ok.status_code == 200, ok.text
    r = api.get(f"{BASE}/collection", params={"iri": "urn:glossary:mine", "limit": 101})
    assert r.status_code == 422


def test_accept_stores_the_link_and_reject_is_remembered(api, db_session):
    r = api.post(f"{BASE}/accept", json={"source_iri": CUSTOMER, "target_iri": FIBO_CUSTOMER})
    assert r.status_code == 200, r.text
    assert r.json()["link_type"] == "skos:exactMatch" and r.json()["decision"] == "accepted"
    again = api.get(f"{BASE}/concept", params={"iri": CUSTOMER}).json()
    assert FIBO_CUSTOMER not in [s["target_iri"] for s in again["suggestions"]]
    assert [a["target_iri"] for a in again["accepted"]] == [FIBO_CUSTOMER]

    r = api.delete(f"{BASE}/accepted", params={"source_iri": CUSTOMER, "target_iri": FIBO_CUSTOMER})
    assert r.status_code == 204
    r = api.post(
        f"{BASE}/reject",
        json={"source_iri": CUSTOMER, "target_iri": FIBO_CUSTOMER, "note": "not the same role"},
    )
    assert r.status_code == 200 and r.json()["decision"] == "rejected"
    gone = api.get(f"{BASE}/concept", params={"iri": CUSTOMER}).json()
    assert FIBO_CUSTOMER not in [s["target_iri"] for s in gone["suggestions"]]
    assert gone["rejected_count"] == 1

    r = api.post(f"{BASE}/reset-rejections", json={"concept_iri": CUSTOMER})
    assert r.status_code == 200 and r.json() == {"removed": 1}
    back = api.get(f"{BASE}/concept", params={"iri": CUSTOMER}).json()
    assert back["suggestions"][0]["target_iri"] == FIBO_CUSTOMER
    assert db_session.query(ConceptAlignmentDecisionDb).count() == 0
    actions = [
        (c.kwargs["action"], c.kwargs["success"]) for c in api.audit.log_action.call_args_list
    ]
    assert actions == [("ACCEPT", True), ("REMOVE", True), ("REJECT", True), ("RESET", True)]
    assert all(
        c.kwargs["feature"] == "concept-alignments" for c in api.audit.log_action.call_args_list
    )


def test_errors_are_coded_and_never_carry_exception_text(api):
    r = api.post(f"{BASE}/accept", json={"source_iri": CUSTOMER, "target_iri": CUSTOMER})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "same_concept"
    r = api.post(
        f"{BASE}/accept",
        json={"source_iri": CUSTOMER, "target_iri": FIBO_CUSTOMER, "link_type": "skos:related"},
    )
    assert r.status_code == 422  # not one of the three link types
    r = api.delete(f"{BASE}/accepted", params={"source_iri": CUSTOMER, "target_iri": FIBO_CUSTOMER})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "alignment_not_found"


def test_the_routes_need_the_semantic_models_feature(api):
    from src.common.authorization import PermissionChecker
    from src.routes import concept_alignment_routes as routes

    levels = {}
    for route in routes.router.routes:
        checkers = [
            d.call for d in route.dependant.dependencies if isinstance(d.call, PermissionChecker)
        ]
        assert len(checkers) == 1, route.path
        levels[(tuple(sorted(route.methods)), route.path)] = (
            checkers[0].feature_id,
            checkers[0].required_level,
        )
    for (methods, path), (feature, level) in levels.items():
        assert feature == "semantic-models"
        assert level == (
            FeatureAccessLevel.READ_ONLY if methods == ("GET",) else FeatureAccessLevel.READ_WRITE
        ), path


class TestTool:
    def _ctx(self, db, smm, level=FeatureAccessLevel.READ_ONLY):  # noqa: F811
        caller = ToolCaller(
            email="a@example.com", auth_path="test", permissions={"semantic-models": level}
        )
        return ToolContext(
            db=db,
            settings=MagicMock(),
            caller=caller,
            semantic_models_manager=smm,
            search_manager=None,
        )

    def test_lists_suggestions_read_only(self, db_session, smm):  # noqa: F811
        res = asyncio.run(
            create_default_registry().execute(
                "list_concept_alignment_suggestions",
                self._ctx(db_session, smm),
                {"concept_iri": CUSTOMER},
            )
        )
        assert res.success is True, res.error
        top = res.data["suggestions"][0]
        assert top["target_iri"] == FIBO_CUSTOMER and top["link_type"] == "skos:exactMatch"
        assert top["evidence_coverage"] == pytest.approx(0.7)
        assert {s["name"] for s in top["signals"] if not s["informative"]} == {
            "parent",
            "embedding",
        }
        assert res.data["embedding_used"] is False
        assert db_session.query(ConceptAlignmentDecisionDb).count() == 0

    def test_unknown_concept_is_a_coded_failure(self, db_session, smm):  # noqa: F811
        res = asyncio.run(
            create_default_registry().execute(
                "list_concept_alignment_suggestions",
                self._ctx(db_session, smm),
                {"concept_iri": "http://mine/Nope"},
            )
        )
        assert res.success is False and res.error_code == "concept_not_found"

    def test_needs_the_feature_level(self, db_session, smm):  # noqa: F811
        res = asyncio.run(
            create_default_registry().execute(
                "list_concept_alignment_suggestions",
                self._ctx(db_session, smm, FeatureAccessLevel.NONE),
                {"concept_iri": CUSTOMER},
            )
        )
        assert res.success is False

    def _run(self, ctx, args):
        return asyncio.run(
            create_default_registry().execute("list_concept_alignment_suggestions", ctx, args)
        )

    def test_runs_the_manager_off_the_event_loop(self, db_session, smm, monkeypatch):  # noqa: F811
        """Profile build, SQL and the embedding call are synchronous: on the loop, one call
        waiting on the serving endpoint would freeze every other request."""
        from src.controller.concept_alignment_manager import ConceptAlignmentManager as M

        seen = []
        real = M.suggest_for_concept

        def spy(self, *a, **k):
            try:
                asyncio.get_running_loop()
                seen.append(True)
            except RuntimeError:
                seen.append(False)
            return real(self, *a, **k)

        monkeypatch.setattr(M, "suggest_for_concept", spy)
        res = self._run(self._ctx(db_session, smm), {"concept_iri": CUSTOMER})
        assert res.success is True, res.error
        assert seen == [False]

    def test_unreadable_targets_are_dropped_before_the_limit(
        self, db_session, smm, monkeypatch  # noqa: F811
    ):
        from src.tools import read_access

        # "Account" has two suggestions; the first one is a node the caller can't read
        hidden = "http://fibo/Savings"
        monkeypatch.setattr(read_access, "iri_is_unreadable", lambda ctx, iri: iri == hidden)
        res = self._run(
            self._ctx(db_session, smm), {"concept_iri": "http://mine/Account", "max_suggestions": 1}
        )
        assert res.success is True, res.error
        assert [s["target_iri"] for s in res.data["suggestions"]] == ["http://fibo/Account"]
        assert res.data["total_found"] == 1

    def test_a_limit_that_is_not_a_number_falls_back_to_the_default(
        self, db_session, smm  # noqa: F811
    ):
        res = self._run(
            self._ctx(db_session, smm), {"concept_iri": CUSTOMER, "max_suggestions": "many"}
        )
        assert res.success is True, res.error
        assert [s["target_iri"] for s in res.data["suggestions"]] == [FIBO_CUSTOMER]

    def test_it_declares_a_read_scope_and_level(self):
        tool = create_default_registry().get("list_concept_alignment_suggestions")
        assert tool.required_scope == "semantic:read"
        assert tool.required_permission == ("semantic-models", FeatureAccessLevel.READ_ONLY)


def test_every_handler_runs_off_the_event_loop(api, monkeypatch):
    """The manager is synchronous (SQL, scoring, the embedding call): a handler must not run on
    the event loop, or one slow request freezes every other one."""
    from src.routes import concept_alignment_routes as routes

    handlers = [r.endpoint for r in routes.router.routes]
    assert len(handlers) == 6
    assert not [h.__name__ for h in handlers if inspect.iscoroutinefunction(h)]

    seen = []

    def on_loop() -> bool:
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    from src.controller.concept_alignment_manager import ConceptAlignmentManager as M

    real = M.suggest_for_concept

    def spy(self, *a, **k):
        seen.append(on_loop())
        return real(self, *a, **k)

    monkeypatch.setattr(M, "suggest_for_concept", spy)
    assert api.get(f"{BASE}/concept", params={"iri": CUSTOMER}).status_code == 200
    assert seen == [False]


def test_removing_a_missing_link_is_audited_as_a_failure(api):
    r = api.delete(f"{BASE}/accepted", params={"source_iri": CUSTOMER, "target_iri": FIBO_CUSTOMER})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "alignment_not_found"
    call = api.audit.log_action.call_args
    assert call.kwargs["action"] == "REMOVE" and call.kwargs["success"] is False
    assert call.kwargs["details"]["error_code"] == "alignment_not_found"


def test_reset_needs_a_concept_and_never_clears_every_rejection(api, db_session):
    api.post(f"{BASE}/reject", json={"source_iri": CUSTOMER, "target_iri": FIBO_CUSTOMER})
    for body in ({}, {"concept_iri": ""}):
        assert api.post(f"{BASE}/reset-rejections", json=body).status_code == 422
    assert db_session.query(ConceptAlignmentDecisionDb).count() == 1
    assert not [c for c in api.audit.log_action.call_args_list if c.kwargs["action"] == "RESET"]


def test_the_accepted_list_names_the_other_end_over_rest(api):
    # Labels that differ ("Savings Account" -> "Account"), so the list can't pass by naming
    # the viewed concept itself.
    savings, account = "http://fibo/Savings", "http://mine/Account"
    r = api.post(
        f"{BASE}/accept",
        json={"source_iri": savings, "target_iri": account, "link_type": "skos:broadMatch"},
    )
    assert r.status_code == 200, r.text
    body = api.get(f"{BASE}/concept", params={"iri": account}).json()
    assert body["concept_label"] == "Account"
    assert [(a["source_iri"], a["target_iri"]) for a in body["accepted"]] == [(savings, account)]
    assert body["accepted"][0]["target_label"] == "Savings Account"
    assert not body["accepted"][0]["concept_missing"]
