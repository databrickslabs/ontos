"""ARF decision correlation: a decision carries its case, the decision it follows, and its trace and span.

A recorded resolve keeps the caller's ids. Each prerequisite it walked is written as a child row
(source ``prerequisite``) under it, with the case and trace copied and no usage counted. A read-only
or dry-run resolve writes nothing. The case's chain is listed by ``case_id``.
"""
import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from src.common.features import FeatureAccessLevel
from src.controller import authority_settings as asettings
from src.controller.authority_resolution_manager import (
    STATUS_ACTIVE,
    VERDICT_APPROVED,
    VERDICT_DENIED,
    AuthorityHasHistoryError,
    AuthorityInvalidError,
    AuthorityResolutionManager,
)
from src.db_models.authority_resolution import AuthorityDecisionDb
from src.models.authority_resolution import (
    CORRELATION_ID_MAX_LENGTH,
    AuthorityRelationCreate,
    CorrelationIdError,
    CriterionInput,
    PrerequisiteInput,
    ResolveRequest,
    check_correlation_id,
    correlation_from_args,
)
from src.models.users import UserInfo
from src.repositories.authority_resolution_repository import authority_decision_repo

RO = FeatureAccessLevel.READ_ONLY
USE = FeatureAccessLevel.USE
FEATURE = "authority-resolution"
PASS_CHECK = CriterionInput(name="Not blocked", rule="ASSERT TRUE")
# Refuses a market of RU: a prerequisite with this rule denies the chain above it.
NO_RUSSIA = {"permission": {"constraint": [
    {"leftOperand": "arf:market", "operator": "isNoneOf", "rightOperand": ["RU"]},
]}}


@pytest.fixture(autouse=True)
def _basis_gate_off(db_session):
    """These ARs cite no policy; the basis gate would make every verdict conditional. Not under test here."""
    asettings.update(db_session, caller_is_admin=True, basis_mode_value="off")


def _ar(mgr, db, slug, *, rule=None, prerequisites=()):
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug, rule=rule, criteria=[PASS_CHECK],
        prerequisites=[PrerequisiteInput(prerequisite_family_slug=p) for p in prerequisites],
    ), caller_is_admin=True)
    rel.status = STATUS_ACTIVE
    db.flush()
    return rel


def _rows(db, relation_id=None):
    query = db.query(AuthorityDecisionDb)
    if relation_id is not None:
        query = query.filter(AuthorityDecisionDb.relation_id == relation_id)
    return query.all()


def _ctx(db, caller):
    from src.tools.base import ToolContext
    return ToolContext(db=db, settings=MagicMock(), caller=caller)


def _caller(level, email=None):
    from src.tools.base import ToolCaller
    return ToolCaller(email=email, auth_path="test", permissions={FEATURE: level})


def _route_user(email):
    return UserInfo(email=email, username=email, user=email, ip=None)


# ----------------------------------------------------------- boundary validation

def test_a_correlation_id_keeps_the_documented_charset_and_blank_means_absent():
    assert check_correlation_id("case_id", "case-42.a:b/c_d") == "case-42.a:b/c_d"
    assert check_correlation_id("trace_id", "4bf92f3577b34da6a3ce929d0e0e4736") == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert check_correlation_id("case_id", "x" * CORRELATION_ID_MAX_LENGTH) == "x" * CORRELATION_ID_MAX_LENGTH
    assert check_correlation_id("case_id", None) is None
    assert check_correlation_id("case_id", "") is None


@pytest.mark.parametrize("value", ["x" * (CORRELATION_ID_MAX_LENGTH + 1), "a b", "a;drop", "-leading", "a\nb"])
def test_a_correlation_id_outside_the_rule_is_refused_naming_the_field(value):
    with pytest.raises(CorrelationIdError, match="case_id") as exc:
        check_correlation_id("case_id", value)
    assert exc.value.code == "authority_invalid"


def test_a_correlation_id_must_be_a_string():
    with pytest.raises(CorrelationIdError, match="trace_id must be a string"):
        check_correlation_id("trace_id", 123)


def test_the_request_model_refuses_a_bad_id_and_keeps_the_ids_out_of_the_request():
    from src.routes.authority_resolution_routes import _resolve_req_dict

    with pytest.raises(ValidationError):
        ResolveRequest(case_id="bad id")
    with pytest.raises(ValidationError):
        ResolveRequest(parent_decision_id="x" * (CORRELATION_ID_MAX_LENGTH + 1))

    payload = ResolveRequest(actor_identity="a@x", case_id="case-1", trace_id="t-1")
    assert payload.correlation() == {"case_id": "case-1", "parent_decision_id": None,
                                     "trace_id": "t-1", "span_id": None}
    # The ids are not decision parameters: they never reach the rule's request or its context.
    req = _resolve_req_dict(payload)
    assert "case_id" not in req and "trace_id" not in req


def test_the_mcp_tool_refuses_a_bad_id_before_any_resolve(db_session, monkeypatch):
    import src.tools.authority_resolution as artools
    from src.tools.authority_resolution import ResolveAuthorityTool

    def must_not_run(*args, **kwargs):
        raise AssertionError("resolve ran for an invalid id")

    monkeypatch.setattr(artools._manager, "resolve", must_not_run)
    out = asyncio.run(ResolveAuthorityTool().execute(
        _ctx(db_session, _caller(USE, "u@x")), ar_id="whatever", case_id="no spaces allowed"))
    assert out.success is False
    assert out.error_code == "authority_invalid"
    assert "case_id" in out.error


def test_correlation_from_args_takes_only_the_four_ids():
    assert correlation_from_args({"ar_id": "x", "case_id": "c", "span_id": None}) == {
        "case_id": "c", "parent_decision_id": None, "trace_id": None, "span_id": None,
    }


# ----------------------------------------------------------- recorded decisions

def test_a_recorded_resolve_keeps_its_correlation_and_returns_the_decision_id(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-solo")
    out = mgr.resolve(db_session, "corr-solo", {"actor_identity": "a@x"}, record=True,
                      correlation={"case_id": "case-1", "trace_id": "t-1", "span_id": "s-1"})
    assert out["verdict"] == VERDICT_APPROVED
    row = db_session.get(AuthorityDecisionDb, out["decision_id"])
    assert (row.case_id, row.trace_id, row.span_id, row.parent_decision_id) == ("case-1", "t-1", "s-1", None)
    assert row.source == "rest"


def test_a_read_only_resolve_records_nothing_and_has_no_decision_id(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-readonly")
    out = mgr.resolve(db_session, "corr-readonly", {"actor_identity": "a@x"}, record=False,
                      correlation={"case_id": "case-ro"})
    assert out["verdict"] == VERDICT_APPROVED
    assert out["decision_id"] is None
    assert _rows(db_session) == []


def test_a_known_parent_decision_is_stored_and_an_unknown_one_is_refused(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-parent")
    first = mgr.resolve(db_session, "corr-parent", {"actor_identity": "a@x"}, record=True)
    second = mgr.resolve(db_session, "corr-parent", {"actor_identity": "a@x"}, record=True,
                         correlation={"parent_decision_id": first["decision_id"]})
    assert db_session.get(AuthorityDecisionDb, second["decision_id"]).parent_decision_id == first["decision_id"]

    before = len(_rows(db_session))
    with pytest.raises(AuthorityInvalidError) as exc:
        mgr.resolve(db_session, "corr-parent", {"actor_identity": "a@x"}, record=True,
                    correlation={"parent_decision_id": "no-such-decision"})
    assert exc.value.params["field"] == "parent_decision_id"
    assert len(_rows(db_session)) == before


def test_the_mcp_tool_records_the_correlation_for_a_use_caller(db_session, monkeypatch):
    import src.tools.authority_resolution as artools
    from src.tools.authority_resolution import ResolveAuthorityTool

    async def run_here(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(artools, "run_in_threadpool", run_here)
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "corr-mcp")
    out = asyncio.run(ResolveAuthorityTool().execute(
        _ctx(db_session, _caller(USE, "u@x")), ar_id=rel.id, actor_identity="a@x",
        case_id="case-mcp", trace_id="trace-mcp", span_id="span-mcp"))
    assert out.success and out.data["verdict"] == VERDICT_APPROVED
    row = db_session.get(AuthorityDecisionDb, out.data["decision_id"])
    assert (row.case_id, row.trace_id, row.span_id) == ("case-mcp", "trace-mcp", "span-mcp")


# ----------------------------------------------------------- prerequisite child rows

def test_a_recorded_prerequisite_is_a_child_row_and_counts_no_usage(db_session):
    mgr = AuthorityResolutionManager()
    up = _ar(mgr, db_session, "corr-up")
    down = _ar(mgr, db_session, "corr-down", prerequisites=["corr-up"])
    out = mgr.resolve(db_session, "corr-down", {"actor_identity": "a@x"}, record=True,
                      correlation={"case_id": "case-9", "trace_id": "trace-9"})
    child, = _rows(db_session, relation_id=up.id)
    assert child.source == "prerequisite"
    assert child.parent_decision_id == out["decision_id"]
    assert child.case_id == "case-9" and child.trace_id == "trace-9"
    assert child.verdict == VERDICT_APPROVED
    assert child.relation_version == up.version
    db_session.refresh(up)
    db_session.refresh(down)
    assert up.usage_count == 0 and up.approved_count == 0
    assert down.usage_count == 1 and down.approved_count == 1


def test_a_denying_prerequisite_is_recorded_as_denied_under_the_blocked_decision(db_session):
    mgr = AuthorityResolutionManager()
    up = _ar(mgr, db_session, "corr-deny-up", rule=NO_RUSSIA)
    _ar(mgr, db_session, "corr-deny-down", prerequisites=["corr-deny-up"])
    out = mgr.resolve(db_session, "corr-deny-down", {"actor_identity": "a@x", "market": "RU"}, record=True)
    assert out["verdict"] == VERDICT_DENIED
    root = db_session.get(AuthorityDecisionDb, out["decision_id"])
    assert root.verdict == VERDICT_DENIED
    child, = _rows(db_session, relation_id=up.id)
    assert child.verdict == VERDICT_DENIED and child.parent_decision_id == root.id
    db_session.refresh(up)
    assert up.denied_count == 0


def test_nested_prerequisites_hang_under_the_decision_that_walked_them(db_session):
    mgr = AuthorityResolutionManager()
    a = _ar(mgr, db_session, "corr-chain-a")
    b = _ar(mgr, db_session, "corr-chain-b", prerequisites=["corr-chain-a"])
    _ar(mgr, db_session, "corr-chain-c", prerequisites=["corr-chain-b"])
    out = mgr.resolve(db_session, "corr-chain-c", {"actor_identity": "a@x"}, record=True,
                      correlation={"case_id": "case-chain"})
    child_b, = _rows(db_session, relation_id=b.id)
    grandchild_a, = _rows(db_session, relation_id=a.id)
    assert child_b.parent_decision_id == out["decision_id"]
    assert grandchild_a.parent_decision_id == child_b.id
    assert grandchild_a.case_id == "case-chain"


def test_a_read_only_resolve_or_a_dry_run_writes_no_prerequisite_rows(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-quiet-up")
    down = _ar(mgr, db_session, "corr-quiet-down", prerequisites=["corr-quiet-up"])
    mgr.resolve(db_session, "corr-quiet-down", {"actor_identity": "a@x"}, record=False)
    mgr.test_relation(db_session, down.id, {"actor_identity": "a@x"},
                      caller_can_write=True, caller_is_admin=True)
    assert _rows(db_session) == []


def test_a_prerequisite_row_is_history_when_its_version_is_deleted(db_session):
    mgr = AuthorityResolutionManager()
    draft = mgr.create_relation(db_session, AuthorityRelationCreate(
        name="Draft with a walk", slug="corr-history", criteria=[PASS_CHECK],
    ), caller_is_admin=True)
    db_session.add(AuthorityDecisionDb(
        id="corr-history-child", relation_id=draft.id, relation_version=draft.version,
        source="prerequisite", verdict=VERDICT_APPROVED,
    ))
    db_session.flush()
    with pytest.raises(AuthorityHasHistoryError) as exc:
        mgr.delete_relation(db_session, draft.id)
    assert exc.value.params["decisions"] == 1


# ----------------------------------------------------------- the chain of one case

def test_the_case_listing_returns_the_chain_oldest_first_and_only_that_case(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-list-up")
    _ar(mgr, db_session, "corr-list-down", prerequisites=["corr-list-up"])
    top = mgr.resolve(db_session, "corr-list-down", {"actor_identity": "a@x"}, record=True,
                      correlation={"case_id": "case-list"})
    mgr.resolve(db_session, "corr-list-down", {"actor_identity": "a@x"}, record=True,
                correlation={"case_id": "case-other"})

    chain = authority_decision_repo.list_for_case(db_session, case_id="case-list")
    assert [r.source for r in chain] == ["rest", "prerequisite"]
    assert chain[0].id == top["decision_id"]
    assert chain[1].parent_decision_id == top["decision_id"]
    assert all(r.case_id == "case-list" for r in chain)


def test_the_case_route_lists_the_chain_and_refuses_a_bad_or_missing_case(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-route-up")
    _ar(mgr, db_session, "corr-route-down", prerequisites=["corr-route-up"])
    mgr.resolve(db_session, "corr-route-down", {"actor_identity": "a@x"}, record=True,
                correlation={"case_id": "case-route"})
    monkeypatch.setattr(routes, "_may", lambda *a, **k: False)

    rows = asyncio.run(routes.list_case_decisions(
        db=db_session, request=MagicMock(), case_id="case-route", limit=200,
        user=_route_user("ro@x"), auth_manager=None))
    assert [r["source"] for r in rows] == ["rest", "prerequisite"]
    assert rows[1]["parent_decision_id"] == rows[0]["id"]
    assert rows[0]["case_id"] == "case-route"

    for bad in ("", "a b"):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(routes.list_case_decisions(
                db=db_session, request=MagicMock(), case_id=bad, limit=200,
                user=_route_user("ro@x"), auth_manager=None))
        assert exc.value.status_code == 400


def test_the_resolve_route_hands_the_correlation_to_the_manager(monkeypatch):
    import src.routes.authority_resolution_routes as routes

    seen = {}

    def spy(db, ar_ref, req, record=True, **kwargs):
        seen.update(kwargs)
        return {"verdict": "approved", "decision_id": "d-1"}

    monkeypatch.setattr(routes.manager, "resolve", spy)
    monkeypatch.setattr(routes.manager, "require_admin_for_app_sp", lambda *a, **k: None)
    monkeypatch.setattr(routes, "_may", lambda *a, **k: True)
    payload = ResolveRequest(actor_identity="u@x", case_id="case-r", trace_id="t-r")
    out = routes.resolve("ar", db=None, request=MagicMock(), user=_route_user("u@x"), auth_manager=None,
                         payload=payload, record=None)
    assert out["decision_id"] == "d-1"
    assert seen["correlation"] == {"case_id": "case-r", "parent_decision_id": None,
                                   "trace_id": "t-r", "span_id": None}


def test_the_resolve_route_answers_a_refused_parent_as_a_coded_400(monkeypatch):
    import src.routes.authority_resolution_routes as routes

    def refuse(*args, **kwargs):
        raise AuthorityInvalidError("The parent decision was not found.", field="parent_decision_id")

    monkeypatch.setattr(routes.manager, "resolve", refuse)
    monkeypatch.setattr(routes.manager, "require_admin_for_app_sp", lambda *a, **k: None)
    monkeypatch.setattr(routes, "_may", lambda *a, **k: True)
    with pytest.raises(HTTPException) as exc:
        routes.resolve("ar", db=None, request=MagicMock(), user=_route_user("u@x"), auth_manager=None,
                       payload=ResolveRequest(actor_identity="u@x", parent_decision_id="gone"), record=None)
    assert exc.value.status_code == 400
    assert exc.value.detail == "The parent decision was not found."
