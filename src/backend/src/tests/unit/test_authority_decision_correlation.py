"""ARF decision correlation: a decision carries its case, the decision it follows, and its trace and span.

A recorded resolve keeps the caller's ids. Each prerequisite it walked is written as a child row
(source ``prerequisite``) under it, with the case and trace copied and no usage counted. A read-only
or dry-run resolve writes nothing. The case's chain is listed by ``case_id``.
"""
import asyncio
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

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
    CORRELATION_FIELDS,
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


def test_a_bad_id_is_a_coded_refusal_from_correlation_not_a_pydantic_error():
    # The model accepts the value and correlation() checks it, so the routes answer the coded 400.
    with pytest.raises(CorrelationIdError, match="case_id"):
        ResolveRequest(case_id="bad id").correlation()
    with pytest.raises(CorrelationIdError, match="parent_decision_id"):
        ResolveRequest(parent_decision_id="x" * (CORRELATION_ID_MAX_LENGTH + 1)).correlation()

    payload = ResolveRequest(actor_identity="a@x", case_id="case-1", trace_id="t-1")
    assert payload.correlation() == {"case_id": "case-1", "parent_decision_id": None,
                                     "trace_id": "t-1", "span_id": None}
    from src.routes.authority_resolution_routes import _resolve_req_dict
    assert "case_id" not in _resolve_req_dict(payload)


def test_a_correlation_key_in_params_or_context_never_reaches_the_rule_request():
    from src.routes.authority_resolution_routes import _resolve_req_dict
    payload = ResolveRequest(
        actor_identity="a@x", case_id="case-top",
        params={"case_id": "smuggled", "market": "DE"},
        context={"trace_id": "smuggled", "span_id": "smuggled", "parent_decision_id": "smuggled",
                 "market": "CH", "legal_entity": "NBG-CH"},
    )
    req = _resolve_req_dict(payload)
    assert req["market"] == "DE" and req["legal_entity"] == "NBG-CH"
    assert not set(CORRELATION_FIELDS) & set(req)


def test_the_mcp_tool_keeps_correlation_keys_in_context_out_of_the_rule_request(db_session, monkeypatch):
    import src.tools.authority_resolution as artools
    from src.tools.authority_resolution import ResolveAuthorityTool

    seen = {}

    def spy(db, ar_ref, req, **kwargs):
        seen["req"], seen["correlation"] = req, kwargs.get("correlation")
        return {"verdict": VERDICT_APPROVED}

    async def run_here(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(artools._manager, "resolve", spy)
    monkeypatch.setattr(artools._manager, "require_admin_for_app_sp", lambda *a, **k: None)
    monkeypatch.setattr(artools, "run_in_threadpool", run_here)
    out = asyncio.run(ResolveAuthorityTool().execute(
        _ctx(db_session, _caller(USE, "u@x")), ar_id="any", actor_identity="a@x", case_id="case-top",
        context={"case_id": "smuggled", "trace_id": "smuggled", "market": "DE"}))
    assert out.success
    assert seen["req"]["market"] == "DE"
    assert not set(CORRELATION_FIELDS) & set(seen["req"])
    assert seen["correlation"]["case_id"] == "case-top" and seen["correlation"]["trace_id"] is None


def test_the_mcp_tool_refuses_a_bad_id_before_any_resolve(db_session, monkeypatch):
    import src.tools.authority_resolution as artools
    from src.tools.authority_resolution import ResolveAuthorityTool

    # The tool turns any exception into a failed result, so the calls are recorded, not inferred.
    resolve_calls = []
    monkeypatch.setattr(artools._manager, "resolve", lambda *a, **k: resolve_calls.append((a, k)) or {})
    out = asyncio.run(ResolveAuthorityTool().execute(
        _ctx(db_session, _caller(USE, "u@x")), ar_id="whatever", case_id="no spaces allowed"))
    assert resolve_calls == []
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


def test_a_parent_must_be_in_the_same_case_and_a_child_without_one_inherits_it(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-case")
    top = mgr.resolve(db_session, "corr-case", {"actor_identity": "a@x"}, record=True,
                      correlation={"case_id": "case-a"})
    before = len(_rows(db_session))
    with pytest.raises(AuthorityInvalidError, match="another case") as exc:
        mgr.resolve(db_session, "corr-case", {"actor_identity": "a@x"}, record=True,
                    correlation={"case_id": "case-b", "parent_decision_id": top["decision_id"]})
    assert exc.value.params["field"] == "parent_decision_id"
    assert len(_rows(db_session)) == before

    inherited = mgr.resolve(db_session, "corr-case", {"actor_identity": "a@x"}, record=True,
                            correlation={"parent_decision_id": top["decision_id"]})
    row = db_session.get(AuthorityDecisionDb, inherited["decision_id"])
    assert (row.case_id, row.parent_decision_id) == ("case-a", top["decision_id"])


def test_a_child_with_a_case_cannot_hang_under_a_parent_with_none_and_an_evidence_row_is_no_parent(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "corr-nocase")
    loose = mgr.resolve(db_session, "corr-nocase", {"actor_identity": "a@x"}, record=True)
    with pytest.raises(AuthorityInvalidError, match="another case"):
        mgr.resolve(db_session, "corr-nocase", {"actor_identity": "a@x"}, record=True,
                    correlation={"case_id": "case-x", "parent_decision_id": loose["decision_id"]})

    db_session.add(AuthorityDecisionDb(
        id="corr-evidence-row", relation_id=rel.id, relation_version=rel.version,
        source="evidence", verdict=VERDICT_APPROVED,
    ))
    db_session.flush()
    with pytest.raises(AuthorityInvalidError, match="evidence row") as exc:
        mgr.resolve(db_session, "corr-nocase", {"actor_identity": "a@x"}, record=True,
                    correlation={"parent_decision_id": "corr-evidence-row"})
    assert exc.value.params["field"] == "parent_decision_id"


def test_a_caller_who_may_not_record_gets_the_same_answer_for_any_parent_id(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "corr-probe")
    existing = mgr.resolve(db_session, "corr-probe", {"actor_identity": "a@x"}, record=True)
    for parent in ("no-such-decision", existing["decision_id"]):
        out = mgr.resolve(db_session, "corr-probe", {"actor_identity": "a@x"}, record=False,
                          may_record=False, correlation={"parent_decision_id": parent})
        assert (out["verdict"], out["decision_id"]) == (VERDICT_APPROVED, None)
    dry = mgr.test_relation(db_session, rel.id, {"actor_identity": "a@x"}, caller_can_write=True,
                            caller_is_admin=True, may_record=False,
                            correlation={"parent_decision_id": "no-such-decision"})
    assert dry["verdict"] == VERDICT_APPROVED

    with pytest.raises(AuthorityInvalidError, match="not found"):
        mgr.test_relation(db_session, rel.id, {"actor_identity": "a@x"}, caller_can_write=True,
                          caller_is_admin=True, may_record=True,
                          correlation={"parent_decision_id": "no-such-decision"})


def test_the_dry_run_route_checks_the_ids_and_hands_them_to_the_manager(monkeypatch):
    import src.routes.authority_resolution_routes as routes

    seen = {}

    def spy(db, ar_ref, req, **kwargs):
        seen.update(kwargs)
        return {"verdict": "approved"}

    monkeypatch.setattr(routes.manager, "test_relation", spy)
    monkeypatch.setattr(routes, "_may", lambda *a, **k: True)
    payload = ResolveRequest(actor_identity="u@x", case_id="case-t", parent_decision_id="p-1")
    routes.test_resolve("ar", db=None, request=MagicMock(), user=_route_user("u@x"), auth_manager=None,
                        payload=payload, _=True)
    assert seen["correlation"] == {"case_id": "case-t", "parent_decision_id": "p-1",
                                   "trace_id": None, "span_id": None}
    assert seen["may_record"] is True


def test_the_resolve_route_checks_the_parent_for_a_use_caller_even_without_a_record(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    monkeypatch.setattr(routes, "_may", lambda *a, **k: True)
    monkeypatch.setattr(routes.manager, "require_admin_for_app_sp", lambda *a, **k: None)
    _ar(AuthorityResolutionManager(), db_session, "corr-route-norec")
    with pytest.raises(HTTPException) as exc:
        routes.resolve("corr-route-norec", db=db_session, request=MagicMock(), user=_route_user("u@x"),
                       auth_manager=None, payload=ResolveRequest(actor_identity="u@x", parent_decision_id="gone"),
                       record=False)
    assert exc.value.status_code == 400
    assert exc.value.detail == "The parent decision was not found."


def test_the_dry_run_and_resolve_routes_answer_a_bad_id_as_a_coded_400(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    monkeypatch.setattr(routes, "_may", lambda *a, **k: True)
    monkeypatch.setattr(routes.manager, "require_admin_for_app_sp", lambda *a, **k: None)
    bad = ResolveRequest(actor_identity="u@x", span_id="a b")
    for call in (
        lambda: routes.test_resolve("ar", db=db_session, request=MagicMock(), user=_route_user("u@x"),
                                    auth_manager=None, payload=bad, _=True),
        lambda: routes.resolve("ar", db=db_session, request=MagicMock(), user=_route_user("u@x"),
                               auth_manager=None, payload=bad, record=None),
    ):
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == 400
        assert "span_id" in exc.value.detail

    with pytest.raises(HTTPException) as exc:
        routes.test_resolve("ar", db=db_session, request=MagicMock(), user=_route_user("u@x"), auth_manager=None,
                            payload=ResolveRequest(actor_identity="u@x", parent_decision_id="gone"), _=True)
    assert exc.value.status_code == 400
    assert exc.value.detail == "The parent decision was not found."


def test_the_parent_foreign_key_carries_the_name_the_migration_gives_it():
    fk, = AuthorityDecisionDb.__table__.c.parent_decision_id.foreign_keys
    assert fk.name == "fk_authority_decisions_parent_decision_id"
    assert fk.ondelete == "SET NULL"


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
    assert row.requested_by == "u@x"


@pytest.mark.parametrize("actor", [None, "", "cfo@corp"])
def test_a_keyless_key_cannot_record_correlation_or_spoof_requested_by(db_session, monkeypatch, actor):
    """A keyless key (no identity, Read-only) sends correlation ids and a parent, with a context
    that tries to smuggle one. The refusal comes before the manager's resolve: the resolve is never
    called, so no row is written and no parent is looked up, whether or not it names an actor.
    The tool turns any exception into a failed result, so the calls are recorded rather than
    inferred from the result."""
    from types import SimpleNamespace
    import src.tools.authority_resolution as artools
    from src.tools.authority_resolution import ResolveAuthorityTool
    from src.tools.base import ToolContext
    from src.tools.caller import mcp_api_key_caller

    resolve_calls = []
    monkeypatch.setattr(artools._manager, "resolve", lambda *a, **k: resolve_calls.append((a, k)) or {})
    caller = mcp_api_key_caller(SimpleNamespace(scopes=["*"]))
    caller.token_scopes = ("*",)
    ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "keyless-corr")
    out = asyncio.run(ResolveAuthorityTool().execute(
        ctx, ar_id=rel.id, actor_identity=actor, case_id="case-keyless",
        parent_decision_id="no-such-parent", trace_id="trace-keyless",
        context={"case_id": "smuggled", "requested_by": "boss@corp"}))
    assert resolve_calls == []
    assert out.success is False
    assert out.error_code == "authority_permission_denied"
    assert out.error == (
        "AuthorityPermissionError: Resolving as a caller needs an identity, or the Use level on "
        "Authority Resolution; this caller has neither."
    )
    db_session.commit()
    assert _rows(db_session, rel.id) == []


def test_a_prerequisite_row_records_the_requester_even_under_an_unlinked_decision(db_session):
    """The top decision has no case and no parent, so it keeps no requester; the prerequisite row
    under it has a parent, so it names the caller (the guide's rule for rows with a parent)."""
    mgr = AuthorityResolutionManager()
    up = _ar(mgr, db_session, "corr-who-plain-up")
    _ar(mgr, db_session, "corr-who-plain-down", prerequisites=["corr-who-plain-up"])
    top = mgr.resolve(db_session, "corr-who-plain-down", {"actor_identity": "a@x"}, record=True,
                      correlation={"requested_by": "linker@x"})
    assert db_session.get(AuthorityDecisionDb, top["decision_id"]).requested_by is None
    child, = _rows(db_session, relation_id=up.id)
    assert (child.source, child.parent_decision_id, child.case_id) == ("prerequisite", top["decision_id"], None)
    assert child.requested_by == "linker@x"


# ----------------------------------------------------------- prerequisite child rows

def test_a_recorded_prerequisite_is_a_child_row_and_counts_no_usage(db_session):
    mgr = AuthorityResolutionManager()
    up = _ar(mgr, db_session, "corr-up")
    down = _ar(mgr, db_session, "corr-down", prerequisites=["corr-up"])
    out = mgr.resolve(db_session, "corr-down", {"actor_identity": "a@x"}, record=True,
                      correlation={"case_id": "case-9", "trace_id": "trace-9", "span_id": "span-9"})
    child, = _rows(db_session, relation_id=up.id)
    assert child.source == "prerequisite"
    assert child.parent_decision_id == out["decision_id"]
    # The walk ran inside the one resolve call the span names, so the child carries its case, trace and span.
    assert (child.case_id, child.trace_id, child.span_id) == ("case-9", "trace-9", "span-9")
    assert child.verdict == VERDICT_APPROVED
    assert child.relation_version == up.version
    # The prerequisite's own decisions list shows the row it gave while another AR walked it.
    listed = authority_decision_repo.list_for_relation(db_session, relation_id=up.id)
    assert [(r.id, r.source) for r in listed] == [(child.id, "prerequisite")]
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

    body = asyncio.run(routes.list_case_decisions(
        db=db_session, request=MagicMock(), case_id="case-route", limit=200, offset=0,
        user=_route_user("ro@x"), auth_manager=None))
    rows = body["decisions"]
    assert [r["source"] for r in rows] == ["rest", "prerequisite"]
    assert rows[1]["parent_decision_id"] == rows[0]["id"]
    assert rows[0]["case_id"] == "case-route"
    assert (body["total"], body["has_more"]) == (2, False)

    for bad in ("", "a b"):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(routes.list_case_decisions(
                db=db_session, request=MagicMock(), case_id=bad, limit=200, offset=0,
                user=_route_user("ro@x"), auth_manager=None))
        assert exc.value.status_code == 400


def test_the_case_route_pages_the_chain_and_says_when_more_is_left(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-page")
    for _ in range(3):
        mgr.resolve(db_session, "corr-page", {"actor_identity": "a@x"}, record=True,
                    correlation={"case_id": "case-page"})
    monkeypatch.setattr(routes, "_may", lambda *a, **k: False)

    def page(offset, limit):
        return asyncio.run(routes.list_case_decisions(
            db=db_session, request=MagicMock(), case_id="case-page", limit=limit, offset=offset,
            user=_route_user("ro@x"), auth_manager=None))

    first = page(0, 2)
    assert (first["total"], len(first["decisions"]), first["has_more"]) == (3, 2, True)
    last = page(2, 2)
    assert (last["total"], len(last["decisions"]), last["has_more"]) == (3, 1, False)
    assert last["decisions"][0]["id"] not in {r["id"] for r in first["decisions"]}


def test_a_case_chain_puts_each_parent_before_its_children_when_timestamps_tie(db_session):
    rel = _ar(AuthorityResolutionManager(), db_session, "corr-tie")
    same = datetime(2026, 12, 16, 12, 0, 0)
    shared = {"relation_id": rel.id, "relation_version": rel.version, "verdict": VERDICT_APPROVED,
              "case_id": "case-tie", "created_at": same}
    # The ids sort the children first, so a (created_at, id) order would put them before the parent.
    db_session.add_all([
        AuthorityDecisionDb(id="zz-parent", source="rest", **shared),
        AuthorityDecisionDb(id="mm-child", source="prerequisite", parent_decision_id="zz-parent", **shared),
        AuthorityDecisionDb(id="aa-grandchild", source="prerequisite", parent_decision_id="mm-child", **shared),
    ])
    db_session.flush()
    chain = authority_decision_repo.list_for_case(db_session, case_id="case-tie")
    assert [r.id for r in chain] == ["zz-parent", "mm-child", "aa-grandchild"]


def test_the_paging_ids_and_the_page_rows_follow_the_chain_order(db_session):
    rel = _ar(AuthorityResolutionManager(), db_session, "corr-paging-ids")
    same = datetime(2026, 12, 16, 12, 0, 0)
    shared = {"relation_id": rel.id, "relation_version": rel.version, "verdict": VERDICT_APPROVED,
              "case_id": "case-paging", "created_at": same}
    db_session.add_all([
        AuthorityDecisionDb(id="zz-top", source="rest", **shared),
        AuthorityDecisionDb(id="mm-kid", source="prerequisite", parent_decision_id="zz-top", **shared),
        AuthorityDecisionDb(id="aa-kid", source="prerequisite", parent_decision_id="zz-top", **shared),
    ])
    db_session.flush()
    chain_ids = [r.id for r in authority_decision_repo.list_for_case(db_session, case_id="case-paging")]
    assert authority_decision_repo.case_chain_ids(db_session, case_id="case-paging") == chain_ids
    # Equal timestamps: the siblings fall back to id order.
    assert chain_ids == ["zz-top", "aa-kid", "mm-kid"]
    page = authority_decision_repo.list_by_ids(db_session, ids=["aa-kid", "missing", "zz-top"])
    assert [r.id for r in page] == ["aa-kid", "zz-top"]


def test_roots_are_oldest_first_by_creation_not_by_id(db_session):
    rel = _ar(AuthorityResolutionManager(), db_session, "corr-roots")
    base = {"relation_id": rel.id, "relation_version": rel.version, "verdict": VERDICT_APPROVED,
            "source": "rest", "case_id": "case-roots"}
    db_session.add_all([
        AuthorityDecisionDb(id="aa-late", created_at=datetime(2026, 12, 16, 12, 0, 5), **base),
        AuthorityDecisionDb(id="zz-early", created_at=datetime(2026, 12, 16, 12, 0, 1), **base),
    ])
    db_session.flush()
    chain = authority_decision_repo.list_for_case(db_session, case_id="case-roots")
    assert [r.id for r in chain] == ["zz-early", "aa-late"]


def test_a_row_whose_parent_is_outside_the_case_is_a_root_and_a_cycle_drops_no_row(db_session):
    rel = _ar(AuthorityResolutionManager(), db_session, "corr-orphan")
    same = {"relation_id": rel.id, "relation_version": rel.version, "verdict": VERDICT_APPROVED,
            "source": "prerequisite", "case_id": "case-orph", "created_at": datetime(2026, 12, 16, 12, 0, 0)}
    db_session.add_all([
        AuthorityDecisionDb(id="yy-elsewhere", **{**same, "case_id": "case-other", "source": "rest"}),
        AuthorityDecisionDb(id="bb-orphan", parent_decision_id="yy-elsewhere", **same),
        AuthorityDecisionDb(id="zz-root", **{**same, "source": "rest"}),
        AuthorityDecisionDb(id="cyc-a", parent_decision_id="cyc-b", **same),
        AuthorityDecisionDb(id="cyc-b", parent_decision_id="cyc-a", **same),
    ])
    db_session.flush()
    chain = authority_decision_repo.list_for_case(db_session, case_id="case-orph")
    # The orphan is a root, sorted with the real root; the cycle has no root, so its rows come last.
    assert [r.id for r in chain] == ["bb-orphan", "zz-root", "cyc-a", "cyc-b"]


def test_siblings_under_one_parent_are_listed_oldest_first(db_session):
    rel = _ar(AuthorityResolutionManager(), db_session, "corr-sibs")
    base = {"relation_id": rel.id, "relation_version": rel.version, "verdict": VERDICT_APPROVED,
            "source": "prerequisite", "case_id": "case-sibs"}
    db_session.add_all([
        AuthorityDecisionDb(id="sib-parent", **{**base, "source": "rest"}, created_at=datetime(2026, 12, 16, 12, 0, 0)),
        AuthorityDecisionDb(id="aa-later", parent_decision_id="sib-parent", **base,
                            created_at=datetime(2026, 12, 16, 12, 0, 5)),
        AuthorityDecisionDb(id="zz-earlier", parent_decision_id="sib-parent", **base,
                            created_at=datetime(2026, 12, 16, 12, 0, 1)),
    ])
    db_session.flush()
    chain = authority_decision_repo.list_for_case(db_session, case_id="case-sibs")
    assert [r.id for r in chain] == ["sib-parent", "zz-earlier", "aa-later"]


def test_a_case_chain_deeper_than_the_recursion_limit_lists_in_order(db_session):
    import sys

    rel = _ar(AuthorityResolutionManager(), db_session, "corr-deep")
    depth = sys.getrecursionlimit() + 100
    same = datetime(2026, 12, 16, 12, 0, 0)
    # Each row is the child of the one before it. The ids fall down the chain, so an order by id
    # would put every child before its parent.
    ids = [f"deep-{depth - i:05d}" for i in range(depth)]
    db_session.add_all([
        AuthorityDecisionDb(
            id=rid, relation_id=rel.id, relation_version=rel.version, verdict=VERDICT_APPROVED,
            source="prerequisite", case_id="case-deep", created_at=same,
            parent_decision_id=ids[i - 1] if i else None,
        )
        for i, rid in enumerate(ids)
    ])
    db_session.flush()
    chain = authority_decision_repo.list_for_case(db_session, case_id="case-deep")
    assert [r.id for r in chain] == ids


def test_the_case_route_answers_a_chain_deeper_than_the_recursion_limit_with_200(db_session, monkeypatch):
    import sys

    import src.routes.authority_resolution_routes as routes

    rel = _ar(AuthorityResolutionManager(), db_session, "corr-deep-route")
    depth = sys.getrecursionlimit() + 100
    same = datetime(2026, 12, 16, 12, 0, 0)
    ids = [f"deep-r-{depth - i:05d}" for i in range(depth)]
    db_session.add_all([
        AuthorityDecisionDb(
            id=rid, relation_id=rel.id, relation_version=rel.version, verdict=VERDICT_APPROVED,
            source="prerequisite", case_id="case-deep-route", created_at=same,
            parent_decision_id=ids[i - 1] if i else None,
        )
        for i, rid in enumerate(ids)
    ])
    db_session.flush()
    monkeypatch.setattr(routes, "_may", lambda *a, **k: False)
    body = asyncio.run(routes.list_case_decisions(
        db=db_session, request=MagicMock(), case_id="case-deep-route", limit=500, offset=0,
        user=_route_user("ro@x"), auth_manager=None))
    assert body["total"] == depth
    assert body["has_more"] is True
    assert [r["id"] for r in body["decisions"]] == ids[:500]


def test_a_walked_prerequisite_chain_deeper_than_the_recursion_limit_is_recorded_in_order(db_session):
    import sys

    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "corr-walk-deep")
    depth = sys.getrecursionlimit() + 100
    db_session.add(AuthorityDecisionDb(
        id="walk-top", relation_id=rel.id, relation_version=rel.version, verdict=VERDICT_APPROVED,
        source="rest", case_id="case-walk",
    ))
    db_session.flush()
    # The walk's nodes, built from the deepest node up: node i holds node i+1 as its only child.
    nodes = []
    for i in reversed(range(depth)):
        decision = {"id": f"walk-{i:05d}", "relation_id": rel.id, "relation_version": rel.version,
                    "verdict": VERDICT_APPROVED, "reason": None, "provenance": None}
        nodes = [{"decision": decision, "children": nodes}]
    mgr._record_walked_decisions(
        db_session, parent_id="walk-top", nodes=nodes, req={"actor_identity": "a@x", "action": "use"},
        correlation={"case_id": "case-walk", "trace_id": None, "span_id": None},
    )
    chain = authority_decision_repo.list_for_case(db_session, case_id="case-walk")
    assert [r.id for r in chain] == ["walk-top"] + [f"walk-{i:05d}" for i in range(depth)]
    assert chain[1].parent_decision_id == "walk-top"
    assert chain[-1].parent_decision_id == f"walk-{depth - 2:05d}"


def test_a_walk_is_written_in_pre_order_with_siblings_in_walk_order(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "corr-walk-order")
    db_session.add(AuthorityDecisionDb(
        id="order-top", relation_id=rel.id, relation_version=rel.version, verdict=VERDICT_APPROVED,
        source="rest", case_id="case-order",
    ))
    db_session.flush()

    def node(name, *children):
        decision = {"id": name, "relation_id": rel.id, "relation_version": rel.version,
                    "verdict": VERDICT_APPROVED, "reason": None, "provenance": None}
        return {"decision": decision, "children": list(children)}

    nodes = [node("A", node("A1", node("A1a")), node("A2")), node("B")]
    written = []
    real_create = authority_decision_repo.create

    def spy(db, *, obj_in):
        written.append((obj_in["id"], obj_in["parent_decision_id"]))
        return real_create(db, obj_in=obj_in)

    monkeypatch.setattr(authority_decision_repo, "create", spy)
    mgr._record_walked_decisions(
        db_session, parent_id="order-top", nodes=nodes, req={"actor_identity": "a@x"},
        correlation={"case_id": "case-order"},
    )
    assert written == [
        ("A", "order-top"), ("A1", "A"), ("A1a", "A1"), ("A2", "A"), ("B", "order-top"),
    ]


def test_a_linked_decision_records_its_requester_and_an_unlinked_one_does_not(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "corr-who")
    linked = mgr.resolve(db_session, "corr-who", {"actor_identity": "a@x"}, record=True,
                         correlation={"case_id": "case-who", "requested_by": "linker@x"})
    trace_only = mgr.resolve(db_session, "corr-who", {"actor_identity": "a@x"}, record=True,
                             correlation={"trace_id": "t-who", "requested_by": "linker@x"})
    plain = mgr.resolve(db_session, "corr-who", {"actor_identity": "a@x"}, record=True,
                        correlation={"requested_by": "linker@x"})
    assert db_session.get(AuthorityDecisionDb, linked["decision_id"]).requested_by == "linker@x"
    assert db_session.get(AuthorityDecisionDb, trace_only["decision_id"]).requested_by is None
    assert db_session.get(AuthorityDecisionDb, plain["decision_id"]).requested_by is None
    # A row linked only by a parent (the parent has no case) is linked too.
    under_plain = mgr.resolve(db_session, "corr-who", {"actor_identity": "a@x"}, record=True,
                              correlation={"parent_decision_id": plain["decision_id"], "requested_by": "linker@x"})
    row = db_session.get(AuthorityDecisionDb, under_plain["decision_id"])
    assert (row.case_id, row.parent_decision_id, row.requested_by) == (None, plain["decision_id"], "linker@x")


def test_a_prerequisite_child_row_records_the_same_requester(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "corr-who-up")
    _ar(mgr, db_session, "corr-who-down", prerequisites=["corr-who-up"])
    top = mgr.resolve(db_session, "corr-who-down", {"actor_identity": "a@x"}, record=True,
                      correlation={"case_id": "case-who-kid", "requested_by": "linker@x"})
    chain = authority_decision_repo.list_for_case(db_session, case_id="case-who-kid")
    assert [r.source for r in chain] == ["rest", "prerequisite"]
    assert [r.requested_by for r in chain] == ["linker@x", "linker@x"]
    assert chain[0].id == top["decision_id"]


def test_the_resolve_route_records_the_authenticated_caller_and_never_a_request_field(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    monkeypatch.setattr(routes, "_may", lambda *a, **k: True)
    monkeypatch.setattr(routes.manager, "require_admin_for_app_sp", lambda *a, **k: None)
    _ar(AuthorityResolutionManager(), db_session, "corr-caller")
    out = routes.resolve(
        "corr-caller", db=db_session, request=MagicMock(), user=_route_user("caller@x"), auth_manager=None,
        payload=ResolveRequest(actor_identity="a@x", case_id="case-caller", params={"requested_by": "spoof@x"}),
        record=True,
    )
    assert db_session.get(AuthorityDecisionDb, out["decision_id"]).requested_by == "caller@x"

    monkeypatch.setattr(routes, "_may", lambda *a, **k: False)
    body = asyncio.run(routes.list_case_decisions(
        db=db_session, request=MagicMock(), case_id="case-caller", limit=200, offset=0,
        user=_route_user("ro@x"), auth_manager=None))
    assert [r["requested_by"] for r in body["decisions"]] == ["caller@x"]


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
                                   "trace_id": "t-r", "span_id": None, "requested_by": "u@x"}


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
