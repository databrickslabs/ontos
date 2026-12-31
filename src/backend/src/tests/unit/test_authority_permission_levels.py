"""ARF 1.2.0 batch 1: permission levels, MCP scope mapping, atomic usage counters,
filtered reads, coded errors and the default grants (#859 review findings
B2, B3 (gate only), S11, S13, S14, R7, the MCP scope gap, 1491-6, 1495-4).
"""
import asyncio
import importlib.util
import json
from pathlib import Path
from unittest.mock import MagicMock
import uuid

import pytest

from src.common.features import FeatureAccessLevel
from src.controller.authority_resolution_manager import (
    AuthorityInvalidError,
    AuthorityPermissionError,
    AuthorityResolutionManager,
    AuthorityStatusError,
    STATUS_ACTIVE,
    VERDICT_APPROVED,
)
from src.db_models.authority_resolution import AuthorityDecisionDb, AuthorityRelationDb
from src.db_models.compliance import CompliancePolicyDb
from src.models.authority_resolution import AuthorityRelationCreate
from src.repositories.authority_resolution_repository import authority_dna_run_repo
RO = FeatureAccessLevel.READ_ONLY
USE = FeatureAccessLevel.USE
RW = FeatureAccessLevel.READ_WRITE
ADMIN = FeatureAccessLevel.ADMIN
FEATURE = "authority-resolution"


# An always-passing enabled check: a version needs one to resolve (B5). The DSL
# treats a missing operand in != as unequal, so this passes for any request.
PASS_CHECK = {"name": "Not blocked", "rule": "ASSERT TRUE"}


def _make_ar(mgr, db, *, slug=None, name="AR", caller_is_admin=True, **kwargs):
    kwargs.setdefault("criteria", [PASS_CHECK])
    return mgr.create_relation(db, AuthorityRelationCreate(name=name, slug=slug, **kwargs),
                               caller_is_admin=caller_is_admin)


def _active_ar(mgr, db, slug):
    rel = _make_ar(mgr, db, slug=slug)
    rel.status = STATUS_ACTIVE
    db.commit()
    return rel


# ----------------------------------------------------------- admin-only actions

def test_non_admin_cannot_retire_and_a_writer_reaches_the_activation_gates(db_session):
    """#859 review (2026-12-12): a Read-write user who didn't author the version may activate it;
    the gates then decide. Retiring stays Admin-only."""
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-activate")
    db_session.commit()
    with pytest.raises(AuthorityStatusError) as exc:
        mgr.set_status(db_session, rel.id, STATUS_ACTIVE, caller_is_admin=False, caller="someone.else@x.com")
    assert exc.value.params["reason"] == "not_measured"
    with pytest.raises(AuthorityPermissionError):
        mgr.set_status(db_session, rel.id, "retired", caller_is_admin=False)
    db_session.refresh(rel)
    assert rel.status == "draft"


def test_non_admin_can_move_between_draft_and_needs_review(db_session):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-review")
    db_session.commit()
    updated = mgr.set_status(db_session, rel.id, "needs_review", caller_is_admin=False)
    assert updated.status == "needs_review"


def test_non_admin_cannot_create_with_app_sp_identity(db_session):
    mgr = AuthorityResolutionManager()
    with pytest.raises(AuthorityPermissionError) as exc:
        _make_ar(mgr, db_session, slug="levels-sp-create", resolver_auth="app_sp", caller_is_admin=False)
    assert exc.value.params["field"] == "resolver_auth"
    db_session.rollback()
    assert mgr.resolve_relation_ref(db_session, "levels-sp-create") is None


def test_non_admin_cannot_switch_to_app_sp_but_keeps_an_admin_setting(db_session):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-sp-update", resolver_auth="obo")
    db_session.commit()
    with pytest.raises(AuthorityPermissionError):
        mgr.update_relation(db_session, rel.id, _update(resolver_auth="app_sp"), caller_is_admin=False)
    db_session.refresh(rel)
    assert rel.resolver_auth == "obo"

    admin_rel = _make_ar(mgr, db_session, slug="levels-sp-admin", resolver_auth="app_sp")
    db_session.commit()
    # Re-sending the value an Admin already set is not a change: a Read-write
    # author can still edit the other fields of that AR.
    updated = mgr.update_relation(db_session, admin_rel.id,
                                  _update(resolver_auth="app_sp", description="edited"),
                                  caller_is_admin=False)
    assert updated.description == "edited" and updated.resolver_auth == "app_sp"


def test_non_admin_cannot_set_the_dna_ceiling(db_session):
    mgr = AuthorityResolutionManager()
    with pytest.raises(AuthorityPermissionError) as exc:
        _make_ar(mgr, db_session, slug="levels-ceiling", dna_max_threshold=0.9, caller_is_admin=False)
    assert exc.value.params["field"] == "dna_max_threshold"
    db_session.rollback()

    rel = _make_ar(mgr, db_session, slug="levels-ceiling-default", caller_is_admin=False)
    db_session.commit()
    assert rel.dna_max_threshold == 0.3
    with pytest.raises(AuthorityPermissionError):
        mgr.update_relation(db_session, rel.id, _update(dna_max_threshold=0.5), caller_is_admin=False)
    admin_set = mgr.update_relation(db_session, rel.id, _update(dna_max_threshold=0.5), caller_is_admin=True)
    assert admin_set.dna_max_threshold == 0.5


def test_non_admin_cannot_set_a_recompute_schedule(db_session):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-cron")
    db_session.commit()
    with pytest.raises(AuthorityPermissionError) as exc:
        mgr.update_relation(db_session, rel.id, _update(schedule_cron="0 6 * * *"), caller_is_admin=False)
    assert exc.value.params["field"] == "schedule_cron"


def _update(**fields):
    from src.models.authority_resolution import AuthorityRelationUpdate
    return AuthorityRelationUpdate(**fields)


# --------------------------------------------------------- app_sp test/resolve

def _sp_ar_with_pinned_market(mgr, db, slug):
    from src.models.authority_resolution import ResourceRefInput
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name=f"SP {slug}", slug=slug, resolver_auth="app_sp", criteria=[PASS_CHECK],
        resource_refs=[ResourceRefInput(
            field_path="actor_identity", ref_type="mcp_tool",
            mcp_service_name="mcp-services/hr.org.ontos_identity", mcp_tool_name="get_role_holder",
            mcp_params={"market": "{{ ctx.market }}"}, mcp_result_pointer="$.approver",
        )],
    ), caller_is_admin=True)
    rel.domain_context = {"params": {"market": "DE"}}
    rel.status = STATUS_ACTIVE
    db.commit()
    return rel


class _Client:
    calls = []

    def __init__(self, ws, service_name, deadline=None):
        pass

    def call_tool(self, name, arguments):
        _Client.calls.append(arguments)
        return {"approver": "someone@example.com"}


def test_read_only_test_without_a_caller_is_refused(db_session):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-test-ro")
    db_session.commit()
    with pytest.raises(AuthorityPermissionError):
        mgr.test_relation(db_session, rel.id, {}, caller_can_write=False, caller_is_admin=True)


def test_read_only_test_runs_as_the_caller_as_signer(db_session):
    """A Read-only caller dry-runs as themselves: the signer is forced to them (#1780)."""
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-test-ro-self")
    db_session.commit()
    out = mgr.test_relation(db_session, rel.id, {"actor_identity": "Me@Example.com"},
                            caller_can_write=False, caller_is_admin=False,
                            caller_identity="me@example.com")
    assert "verdict" in out


def test_read_only_test_without_a_signer_uses_the_caller(db_session):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-test-ro-blank")
    db_session.commit()
    req = AuthorityResolutionManager._self_signed_dry_run({"value": 1}, "me@example.com")
    assert req["actor_identity"] == "me@example.com"
    out = mgr.test_relation(db_session, rel.id, {}, caller_can_write=False, caller_is_admin=False,
                            caller_identity="me@example.com")
    assert "verdict" in out


def test_read_only_test_refuses_another_signer(db_session):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-test-ro-other")
    db_session.commit()
    with pytest.raises(AuthorityPermissionError) as exc:
        mgr.test_relation(db_session, rel.id, {"actor_identity": "boss@example.com"},
                          caller_can_write=False, caller_is_admin=False,
                          caller_identity="me@example.com")
    assert "only as yourself" in str(exc.value)


def test_read_only_signer_cannot_be_set_through_the_arf_actor_key():
    req = AuthorityResolutionManager._self_signed_dry_run(
        {"actor_identity": "me@example.com", "arf:actor": "boss@example.com"}, "me@example.com",
    )
    assert req == {"actor_identity": "me@example.com"}


def test_read_only_test_of_an_app_sp_ar_stays_admin_only(db_session):
    mgr = AuthorityResolutionManager()
    rel = _sp_ar_with_pinned_market(mgr, db_session, "levels-test-ro-sp")
    with pytest.raises(AuthorityPermissionError):
        mgr.test_relation(db_session, rel.id, {}, caller_can_write=False, caller_is_admin=False,
                          caller_identity="me@example.com", mcp_client_factory=_Client,
                          app_ws_factory=lambda: object())


def test_non_admin_cannot_test_an_app_sp_ar(db_session):
    mgr = AuthorityResolutionManager()
    rel = _sp_ar_with_pinned_market(mgr, db_session, "levels-test-sp")
    with pytest.raises(AuthorityPermissionError):
        mgr.test_relation(db_session, rel.id, {}, caller_can_write=True, caller_is_admin=False,
                          mcp_client_factory=_Client, app_ws_factory=lambda: object())
    out = mgr.test_relation(db_session, rel.id, {}, caller_can_write=True, caller_is_admin=True,
                            mcp_client_factory=_Client, app_ws_factory=lambda: object())
    assert out["verdict"] == VERDICT_APPROVED


def test_app_sp_params_never_take_caller_request_fields(db_session):
    """B2: a request field named like a param is not templated into an app_sp call."""
    mgr = AuthorityResolutionManager()
    rel = _sp_ar_with_pinned_market(mgr, db_session, "levels-sp-template")
    _Client.calls = []
    out = mgr.resolve(db_session, rel.id, {"market": "US", "request": "x", "actor_identity": "a"},
                      record=False, app_ws_factory=lambda: object(), mcp_client_factory=_Client)
    assert out["verdict"] == VERDICT_APPROVED
    assert _Client.calls == [{"market": "DE"}]


# ------------------------------------------------------- resolve and decisions

def test_read_only_resolve_writes_no_decision_row(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-resolve-ro")
    out = mgr.resolve(db_session, "levels-resolve-ro", {"actor_identity": "a"}, record=False)
    db_session.commit()
    assert out["verdict"] == VERDICT_APPROVED
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).count() == 0
    db_session.refresh(rel)
    assert rel.usage_count == 0


def test_recorded_resolve_writes_a_decision_row(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-resolve-rw")
    mgr.resolve(db_session, "levels-resolve-rw", {"actor_identity": "a"}, record=True)
    db_session.commit()
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).count() == 1
    db_session.refresh(rel)
    assert rel.usage_count == 1 and rel.approved_count == 1


def test_usage_counter_is_incremented_in_the_database(db_session):
    """S14: the increment is ``col = col + 1`` in SQL. A read-modify-write would
    write 1 here, because this session still holds usage_count == 0 while the
    database has moved on to 10."""
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-atomic")
    assert rel.usage_count == 0  # the ORM object is loaded and stale from here on
    db_session.query(AuthorityRelationDb).filter(AuthorityRelationDb.id == rel.id).update(
        {AuthorityRelationDb.usage_count: 10}, synchronize_session=False)
    mgr.resolve(db_session, "levels-atomic", {"actor_identity": "a"}, record=True)
    db_session.flush()
    stored = db_session.query(AuthorityRelationDb.usage_count).filter(
        AuthorityRelationDb.id == rel.id).scalar()
    assert stored == 11


# ---------------------------------------------------------------- MCP scopes

def test_authority_scope_maps_to_the_feature():
    from src.tools.caller import SCOPE_FEATURES, scope_read_levels
    assert SCOPE_FEATURES["authority"] == FEATURE
    # A keyless API key is consumer-only (2026-10-30): every authority scope, and *, is
    # Read-only for it (#1294 landing review). Use and write scopes only cap user tokens.
    for scopes in (["authority:read"], ["authority:use"], ["authority:write"], ["authority:*"],
                   ["authority:use", "authority:write"], ["*"]):
        assert scope_read_levels(scopes)[FEATURE] == RO, scopes
    assert scope_read_levels(["search:read"]) == {f: RO for f in (
        "data-products", "data-contracts", "data-domains", "tags", "semantic-models")}


def _ctx(db, caller):
    from src.tools.base import ToolContext
    return ToolContext(db=db, settings=MagicMock(), caller=caller)


def _caller(level, email=None):
    from src.tools.base import ToolCaller
    return ToolCaller(email=email, auth_path="test", permissions={FEATURE: level} if level else {})


@pytest.fixture
def inline_threadpool(monkeypatch):
    """The tools run the manager in a worker thread; the test session is not thread-safe."""
    import src.tools.authority_resolution as artools

    async def run_here(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(artools, "run_in_threadpool", run_here)
    return artools


def test_resolve_authority_records_only_for_a_use_capable_caller(db_session, inline_threadpool):
    from src.tools.authority_resolution import ResolveAuthorityTool
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-mcp-resolve")
    tool = ResolveAuthorityTool()

    # Read-only resolves as itself and is not recorded.
    read_only = asyncio.run(tool.execute(
        _ctx(db_session, _caller(RO, "a@x")), ar_id=rel.id, actor_identity="a@x"))
    assert read_only.success and read_only.data["verdict"] == VERDICT_APPROVED
    db_session.commit()
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).count() == 0

    # Use records for anyone.
    user = asyncio.run(tool.execute(_ctx(db_session, _caller(USE, "u@x")), ar_id=rel.id, actor_identity="a@x"))
    assert user.success
    db_session.commit()
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).count() == 1

    writer = asyncio.run(tool.execute(_ctx(db_session, _caller(RW, "w@x")), ar_id=rel.id, actor_identity="a@x"))
    assert writer.success
    db_session.commit()
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).count() == 2


def test_resolve_authority_refuses_a_read_only_caller_for_someone_else(db_session, inline_threadpool):
    from src.tools.authority_resolution import ResolveAuthorityTool
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-mcp-others")
    tool = ResolveAuthorityTool()

    other = asyncio.run(tool.execute(
        _ctx(db_session, _caller(RO, "ro@x")), ar_id=rel.id, actor_identity="someone.else@x"))
    assert other.success is False
    assert other.error_code == "authority_permission_denied"
    assert "Use" in other.error

    # A blank actor becomes the caller, matched case-insensitively.
    blank = asyncio.run(tool.execute(_ctx(db_session, _caller(RO, "RO@x")), ar_id=rel.id))
    assert blank.success
    own = asyncio.run(tool.execute(_ctx(db_session, _caller(RO, "RO@x")), ar_id=rel.id, actor_identity="ro@X"))
    assert own.success

    # A caller without an email (API key) names nobody, and no caller is refused.
    anonymous = asyncio.run(tool.execute(_ctx(db_session, _caller(RO)), ar_id=rel.id, actor_identity="a@x"))
    assert anonymous.success is False
    no_caller = asyncio.run(tool.execute(_ctx(db_session, None), ar_id=rel.id, actor_identity="a@x"))
    assert no_caller.success is False
    db_session.commit()
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).count() == 0


@pytest.mark.parametrize("scopes", [["authority:use"], ["authority:write"], ["authority:*"], ["*"]])
def test_a_keyless_api_key_never_resolves_for_others_records_or_recomputes(db_session, inline_threadpool, scopes):
    """A key with no forwarded user has no identity and no role. Whatever its scopes, it may
    look an AR up but not resolve for someone (it is nobody), record, or recompute DNA."""
    from types import SimpleNamespace
    from src.tools.authority_resolution import ComputeDnaCoefficientTool, ResolveAuthorityTool
    from src.tools.base import ToolContext, check_tool_permission
    from src.tools.caller import mcp_api_key_caller
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "keyless-" + "-".join(s.replace(":", "").replace("*", "all") for s in scopes))
    caller = mcp_api_key_caller(SimpleNamespace(scopes=scopes))
    caller.token_scopes = tuple(scopes)
    ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
    assert caller.permissions[FEATURE] == RO
    out = asyncio.run(ResolveAuthorityTool().execute(ctx, ar_id=rel.id, actor_identity="cfo@corp"))
    assert out.success is False
    assert check_tool_permission(ComputeDnaCoefficientTool(), ctx) is not None
    db_session.commit()
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).count() == 0


def _keyless_handler(scopes):
    from types import SimpleNamespace
    from src.routes.mcp_routes import MCPHandler
    app = SimpleNamespace(state=SimpleNamespace(workspace_client=object(), users_manager=MagicMock()))
    request = SimpleNamespace(headers={}, app=app, state=SimpleNamespace(),
                              client=SimpleNamespace(host="127.0.0.1"))
    return MCPHandler(db=None, settings=MagicMock(),
                      token_info=SimpleNamespace(id="t1", name="tok", created_by="admin@x", scopes=scopes),
                      request=request, audit_manager=None, session_id="s1")


@pytest.mark.parametrize("scopes", [["authority:read"], ["authority:use"], ["*"]])
def test_tools_list_does_not_offer_a_keyless_key_resolve_authority(scopes):
    """A keyless key has no one to resolve as: tools/list leaves resolve_authority out and
    keeps find_authority_for_concept, which still ranks candidates for it (review of #1926)."""
    names = {t["name"] for t in asyncio.run(_keyless_handler(scopes)._handle_tools_list({}))["tools"]}
    assert "resolve_authority" not in names
    assert "find_authority_for_concept" in names
    assert "get_agent_contract" in names  # a read: the keyless key is allowed it


def test_resolve_authority_is_listed_for_a_caller_with_an_identity_or_use():
    from src.tools.authority_resolution import FindAuthorityForConceptTool, ResolveAuthorityTool
    resolve = ResolveAuthorityTool()
    assert resolve.listed_for(_caller(RO, email="ro@x")) is True
    assert resolve.listed_for(_caller(USE)) is True  # Use resolves for a named actor
    assert resolve.listed_for(_caller(RO)) is False
    assert resolve.listed_for(None) is False
    assert FindAuthorityForConceptTool().listed_for(_caller(RO)) is True
    # A Use level under a read-scoped token is not Use (the same rule as the call).
    scoped = _caller(USE)
    scoped.token_scopes = ("authority:read",)
    assert resolve.listed_for(scoped) is False


def test_a_keyless_concept_lookup_ranks_without_a_dry_run(db_session, inline_threadpool, monkeypatch):
    """With no identity and no actor named, the lookup runs without the dry run; naming an
    actor is still refused, and a caller with an identity still dry-runs as themselves."""
    from types import SimpleNamespace
    import src.tools.authority_resolution as artools
    from src.tools.base import ToolContext
    from src.tools.caller import mcp_api_key_caller

    seen = {}

    def spy(db, concept_iri, **kwargs):
        seen.update(kwargs)
        return {"candidates": [], "resolved": None, "reason": "no_authority",
                "prerequisites_checked": kwargs["dry_run"]}

    monkeypatch.setattr(artools._manager, "find_authority_for_concept", spy)
    caller = mcp_api_key_caller(SimpleNamespace(scopes=["*"]))
    caller.token_scopes = ("*",)
    ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
    tool = artools.FindAuthorityForConceptTool()

    for request in (None, {}, {"actor_identity": "  "}):
        seen.clear()
        out = asyncio.run(tool.execute(ctx, concept_iri="urn:c", request=request))
        assert out.success is True, out.error
        assert seen["dry_run"] is False and out.data["prerequisites_checked"] is False

    seen.clear()
    out = asyncio.run(tool.execute(ctx, concept_iri="urn:c", request={"actor_identity": "cfo@corp"}))
    assert out.success is False and not seen

    ctx_me = ToolContext(db=db_session, settings=MagicMock(), caller=_caller(RO, email="ro@x"))
    out = asyncio.run(tool.execute(ctx_me, concept_iri="urn:c"))
    assert out.success is True
    assert seen["dry_run"] is True and seen["request"]["actor_identity"] == "ro@x"


def test_the_test_route_asks_the_fact_gap_rule_instead_of_assuming_it(monkeypatch):
    """test_resolve discloses fact gaps by may_see_fact_gaps, not a constant (review of #1926)."""
    import src.routes.authority_resolution_routes as routes
    from src.models.authority_resolution import ResolveRequest

    seen = {}
    monkeypatch.setattr(routes.manager, "test_relation",
                        lambda db, rid, req, **kw: seen.update(kw) or {"verdict": "approved"})
    asked = []

    def rule(actor, user, can):
        asked.append((actor, can))
        return "sentinel"

    monkeypatch.setattr(routes, "may_see_fact_gaps", rule)
    user = _route_user("ro@x")
    monkeypatch.setattr(routes, "_may", lambda *a, **k: False)
    routes.test_resolve("ar", db=None, request=MagicMock(), user=user, auth_manager=None,
                        payload=ResolveRequest())
    assert seen["disclose_fact_gaps"] == "sentinel" and asked == [("ro@x", False)]

    monkeypatch.setattr(routes, "_may", lambda *a, **k: True)
    asked.clear()
    routes.test_resolve("ar", db=None, request=MagicMock(), user=user, auth_manager=None,
                        payload=ResolveRequest(actor_identity="other@x"))
    assert asked == [("other@x", True)]


def test_compute_tool_needs_read_write_on_the_feature(db_session):
    from src.tools.authority_resolution import ComputeDnaCoefficientTool, ResolveAuthorityTool
    from src.tools.base import check_tool_permission

    compute = ComputeDnaCoefficientTool()
    assert compute.required_scope == "authority:write"
    assert compute.required_permission == (FEATURE, RW)
    assert check_tool_permission(compute, _ctx(db_session, _caller(RO))) is not None
    assert check_tool_permission(compute, _ctx(db_session, _caller(RW))) is None
    assert check_tool_permission(compute, _ctx(db_session, None)) is not None

    resolve = ResolveAuthorityTool()
    assert resolve.required_permission == (FEATURE, RO)
    assert check_tool_permission(resolve, _ctx(db_session, _caller(RO))) is None


# ----------------------------------------------------------- filtered checks

def _check(db, name, category):
    row = CompliancePolicyDb(
        id=str(uuid.uuid4()), name=name, rule="ASSERT obj.value <= 1",
        category=category, is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def test_reusable_checks_are_limited_to_the_arf_category(db_session):
    mgr = AuthorityResolutionManager()
    arf = _check(db_session, "ARF check zz", "Authority Decision")
    other = _check(db_session, "Compliance check zz", "Maturity")
    db_session.commit()

    names = lambda rows: {r.id for r in rows}  # noqa: E731
    limited = names(mgr.list_reusable_checks(db_session, caller_can_read_compliance=False))
    assert arf.id in limited and other.id not in limited

    full = names(mgr.list_reusable_checks(db_session, caller_can_read_compliance=True))
    assert {arf.id, other.id} <= full

    # A category filter narrows, and cannot widen past the ARF category.
    assert other.id not in names(mgr.list_reusable_checks(
        db_session, category="Maturity", caller_can_read_compliance=False))
    assert arf.id in names(mgr.list_reusable_checks(
        db_session, category="Authority Decision", caller_can_read_compliance=False))


# ------------------------------------------------------------- coded errors

def test_route_failure_hides_exception_text_and_carries_an_error_id():
    from src.routes.authority_resolution_routes import _failure
    err = _failure("test", RuntimeError("SELECT secret FROM hr.payroll.salaries: 403 Forbidden"))
    assert err.status_code == 500
    assert err.detail["code"] == "authority_failed"
    error_id = err.detail["params"]["errorId"]
    assert error_id in err.detail["message"]
    shown = json.dumps(err.detail)
    assert "hr.payroll" not in shown and "Forbidden" not in shown and "SELECT" not in shown


def test_coded_validation_error_keeps_its_code_for_the_client():
    from src.routes.authority_resolution_routes import _failure
    exc = AuthorityInvalidError("Evidence table 'x' must be a plain catalog.schema.table name.")
    err = _failure("test", exc, coded_status=400)
    assert err.status_code == 400
    assert err.detail == str(exc)
    assert err.__cause__ is exc
    assert exc.code == "authority_invalid"


def test_refusal_is_a_coded_403():
    from src.routes.authority_resolution_routes import _failure
    err = _failure("test", AuthorityPermissionError("Only an Admin can set an AR to 'active'.",
                                                   required_level="Admin"))
    assert err.status_code == 403
    assert err.__cause__.code == "authority_permission_denied"


def test_permission_check_failure_is_diagnosable_without_the_text():
    from src.common.api_errors import PERMISSION_CHECK_FAILED_CODE, permission_check_failure
    err = permission_check_failure(FEATURE, KeyError("'Read-Write-typo'"))
    assert err.status_code == 500
    assert err.detail["code"] == PERMISSION_CHECK_FAILED_CODE
    assert err.detail["params"]["feature"] == FEATURE
    assert "Read-Write-typo" not in json.dumps(err.detail)
    assert err.detail["params"]["errorId"] in err.detail["message"]


def test_failed_dna_run_stores_a_generic_message(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-dna-error")
    db_session.commit()

    def warehouse_error(*_args, **_kwargs):
        raise RuntimeError("Table hr.payroll.salaries not found for principal a@example.com")

    monkeypatch.setattr(mgr, "_collect_evidence", warehouse_error)
    with pytest.raises(RuntimeError):
        mgr.compute_dnaco(db_session, rel.id)
    run = authority_dna_run_repo.list_for_relation(db_session, relation_id=rel.id)[0]
    assert run.status == "failed"
    assert "hr.payroll" not in run.error_message and "example.com" not in run.error_message
    assert "error id" in run.error_message


def test_validation_message_from_the_manager_is_kept(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="levels-dna-empty")
    db_session.commit()
    with pytest.raises(AuthorityInvalidError, match="No evidence rows"):
        mgr.compute_dnaco(db_session, rel.id, rows=[])
    run = authority_dna_run_repo.list_for_relation(db_session, relation_id=rel.id)[0]
    assert "No evidence rows" in run.error_message


# ------------------------------------------------------------- default grants

def _load_migration():
    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "ak4_authority_resolution_grants.py"
    spec = importlib.util.spec_from_file_location("ak4_authority_resolution_grants", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_grant_migration_chains_on_the_current_head():
    migration = _load_migration()
    assert migration.revision == "ak4_authority_resolution_grants"
    assert migration.down_revision == "ak3_merge_ak2_s2"


# A pre-ARF install's features (v1.1.0.1): the seeder writes every one of them on each row.
_V110_FEATURES = (
    'data-domains', 'data-products', 'data-contracts', 'datasets', 'data-catalog', 'teams',
    'projects', 'business-glossary', 'semantic-models', 'term-mapping', 'compliance',
    'process-workflows', 'estate-manager', 'master-data', 'security-features', 'entitlements',
    'entitlements-sync', 'data-asset-reviews', 'catalog-commander', 'comments', 'access-grants',
    'settings-data-product-types', 'settings-lifecycle-stage-groups',
)


def _seeded_row(migration, role, which=1):
    """A role row as the v1.1 seeder stored it (``which``: 0 the code default, 1 settings.yaml)."""
    if role == "Admin":
        return {feature: "Admin" for feature in _V110_FEATURES}
    seed = migration.SEEDED_DEFINITIONS[role][which]
    return {feature: seed.get(feature, "None") for feature in _V110_FEATURES}


@pytest.mark.parametrize("role, expected", [
    ("Admin", "Admin"),
    ("Data Governance Officer", "Admin"),
    ("Data Steward", "Read/Write"),
    ("Security Officer", "Read-only"),
    ("Data Producer", "Read-only"),
    ("Data Consumer", "Read-only"),
])
@pytest.mark.parametrize("which", [0, 1])
def test_grant_migration_levels_per_seeded_role(role, expected, which):
    migration = _load_migration()
    row = _seeded_row(migration, role, which)
    assert migration.grants_to_add(role, row) == {FEATURE: expected}
    # The seeder wrote every feature, the new one at 'None' on a later start
    assert migration.grants_to_add(role, {**row, FEATURE: "None"}) == {FEATURE: expected}


# A pre-ARF v1.0.x install's features (v1.0.0 to v1.0.2): no datasets, settings-* or concept rows.
_V10_FEATURES = (
    'data-domains', 'data-products', 'data-contracts', 'data-catalog', 'teams', 'projects',
    'business-glossary', 'semantic-models', 'term-mapping', 'compliance', 'process-workflows',
    'estate-manager', 'master-data', 'security-features', 'entitlements', 'entitlements-sync',
    'data-asset-reviews', 'catalog-commander', 'comments', 'access-grants',
)


@pytest.mark.parametrize("role, expected", [
    ("Data Governance Officer", "Admin"),
    ("Data Steward", "Read/Write"),
    ("Data Producer", "Read-only"),
])
def test_grant_migration_reads_a_v1_0_code_default_row_as_seeded(role, expected):
    """v1.0.x seeded these from the code default with access-grants at Read-only (#1294 review)."""
    migration = _load_migration()
    seed = migration._SEED_CODE_V10[role]
    row = {feature: seed.get(feature, "None") for feature in _V10_FEATURES}
    assert migration.grants_to_add(role, row) == {FEATURE: expected}
    changed = {**row, "data-products": "Read-only" if row["data-products"] != "Read-only" else "None"}
    assert migration.grants_to_add(role, changed) == {}


def test_grant_migration_skips_a_row_an_admin_changed():
    """Lars's decision (2026-12-13): the same rule as ODRL's v1, ab3 and ab4."""
    migration = _load_migration()
    steward = {**_seeded_row(migration, "Data Steward"), "data-products": "Read-only"}
    assert migration.grants_to_add("Data Steward", steward) == {}
    admin = {**_seeded_row(migration, "Admin"), "data-products": "Read/Write"}
    assert migration.grants_to_add("Admin", admin) == {}
    # A role outside the default set gets nothing; nor does an empty or partial row
    assert migration.grants_to_add("Custom Role", _seeded_row(migration, "Data Consumer")) == {}
    assert migration.grants_to_add("Data Consumer", {}) == {}
    assert migration.grants_to_add("Data Consumer", None) == {}
    assert migration.grants_to_add("Data Consumer", {"semantic-models": "Read-only"}) == {}


def test_grant_migration_never_changes_a_level_already_set():
    migration = _load_migration()
    consumer = {**_seeded_row(migration, "Data Consumer"), FEATURE: "Read/Write"}
    assert migration.grants_to_add("Data Consumer", consumer) == {}  # at or above: kept
    dgo = {**_seeded_row(migration, "Data Governance Officer"), FEATURE: "Read-only"}
    assert migration.grants_to_add("Data Governance Officer", dgo) == {}  # an admin's level
    odd = {**_seeded_row(migration, "Data Steward"), FEATURE: {"level": "x"}}
    assert migration.grants_to_add("Data Steward", odd) == {}  # not an access level


@pytest.mark.parametrize("role, extra", [
    # ab3 (#1937): the steward's compliance; ab4 (#1975): the concept features; ODRL's v1 / seed
    ("Data Steward", {"compliance": "Read/Write", "semantic-models": "Read/Write",
                      "term-mapping": "Read/Write", "access-policies": "Read/Write"}),
    ("Data Governance Officer", {"semantic-models": "Admin", "term-mapping": "Admin",
                                 "access-policies": "Admin"}),
    ("Data Consumer", {"semantic-models": "Read-only", "access-policies": "None"}),
    ("Data Producer", {"semantic-models": "Read-only", "access-policies": "None"}),
    ("Security Officer", {"access-policies": "Admin"}),
])
def test_grant_migration_accepts_the_other_1_2_migrations_keys(role, extra):
    """Whichever order Alembic runs ab3, ab4, v1 and ak4 in, a seeded row gets the grant."""
    migration = _load_migration()
    row = {**_seeded_row(migration, role), **extra}
    assert migration.grants_to_add(role, row) == {FEATURE: migration._GRANTS[role]}
    # ...but only at the levels they set
    if role == "Data Steward":
        assert migration.grants_to_add(role, {**row, "compliance": "Admin"}) == {}


def _load_version(name):
    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _development_grants():
    """role -> the features development's 1.2 role migrations set, read from the migrations."""
    ab3 = _load_version("ab3_steward_compliance_rw")
    ab4 = _load_version("ab4_consumer_semantic_read")
    ab5 = _load_version("ab5_officer_projects_read")
    o5 = _load_version("o5_compliance_values_grant")
    v1 = _load_version("v1_access_policies")
    out = {role: dict(features) for role, features in ab4.GRANTS.items()}
    out.setdefault("Data Steward", {})[ab3.GRANT_FEATURE] = ab3.GRANT_LEVEL
    out.setdefault(ab5.ROLE, {}).update(ab5.GRANTS)
    for role, level in o5.GRANTS.items():
        out.setdefault(role, {})[o5.GRANT_FEATURE] = level
    for role, level in v1._GRANT_LEVELS.items():
        out.setdefault(role, {})[v1.GRANT_FEATURE] = level
    return out, _load_version("v81_drop_retired_entitlements").RETIRED_FEATURE_IDS


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("role", [
    "Data Governance Officer", "Data Steward", "Security Officer", "Data Producer", "Data Consumer",
])
def test_grant_migration_grants_a_row_developments_migrations_ran_on_first(role, which):
    """On an install that already runs development, its 1.2 role migrations (ab3, ab4, ab5, o5,
    v1, v81) ran before ak4. Their grants must not make a seeded row look admin-edited, or the
    role gets no Authority Resolution access on upgrade. A new role migration that sets a key
    ak4 doesn't know fails here."""
    migration = _load_migration()
    grants, retired = _development_grants()
    row = {**_seeded_row(migration, role, which), **grants.get(role, {})}
    row = {feature: level for feature, level in row.items() if feature not in retired}
    assert migration.grants_to_add(role, row) == {FEATURE: migration._GRANTS[role]}


def test_grant_migration_reads_older_rows_as_seeded():
    migration = _load_migration()
    row = _seeded_row(migration, "Data Producer")
    # 'None' for the two features that allowed it before 4849ee91; the legacy 'security' id
    older = {**row, "process-workflows": "None", "access-grants": "None"}
    assert migration.grants_to_add("Data Producer", older) == {FEATURE: "Read-only"}
    so = _seeded_row(migration, "Security Officer")
    so["security"] = so.pop("security-features")
    assert migration.grants_to_add("Security Officer", so) == {FEATURE: "Read-only"}


def test_new_install_defaults_match_the_migration():
    from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS
    migration = _load_migration()
    for role, level in migration._GRANTS.items():
        if role == "Admin":
            continue  # Admin is granted every feature by default
        assert DEFAULT_ROLE_PERMISSIONS[role][FEATURE] == FeatureAccessLevel(level), role


def test_settings_yaml_default_roles_match_the_migration():
    import yaml
    migration = _load_migration()
    path = Path(__file__).resolve().parents[2] / "data" / "settings.yaml"
    roles = {r["name"]: r for r in yaml.safe_load(path.read_text())["roles"]}
    for role, level in migration._GRANTS.items():
        if role == "Admin":
            continue
        assert roles[role]["feature_permissions"][FEATURE] == level, role


# ---------------------------------------------- batch-1 review follow-up


def _prereq_pair(mgr, db, *, upstream_sp=True):
    """A Read/Write-authored head (obo) whose prerequisite is an app_sp AR."""
    from src.models.authority_resolution import PrerequisiteInput
    _make_ar(mgr, db, slug="fu-upstream", resolver_auth="app_sp" if upstream_sp else "obo")
    head = mgr.create_relation(db, AuthorityRelationCreate(
        name="FU head", slug="fu-head",
        prerequisites=[PrerequisiteInput(prerequisite_family_slug="fu-upstream")],
    ))
    db.commit()
    return head


def test_dry_run_is_refused_when_a_prerequisite_is_app_sp(db_session):
    """#2: the dry run walks the chain and calls an upstream app_sp ref as the SP."""
    mgr = AuthorityResolutionManager()
    head = _prereq_pair(mgr, db_session)
    with pytest.raises(AuthorityPermissionError) as exc:
        mgr.test_relation(db_session, head.id, {}, caller_can_write=True, caller_is_admin=False)
    assert exc.value.params["ar"] == "fu-upstream"
    out = mgr.test_relation(db_session, head.id, {}, caller_can_write=True, caller_is_admin=True)
    assert "verdict" in out


def test_dry_run_allowed_for_non_admin_when_the_chain_has_no_app_sp(db_session):
    mgr = AuthorityResolutionManager()
    head = _prereq_pair(mgr, db_session, upstream_sp=False)
    out = mgr.test_relation(db_session, head.id, {}, caller_can_write=True, caller_is_admin=False)
    assert "verdict" in out


def test_set_status_needs_admin_to_take_an_ar_into_or_out_of_service(db_session):
    """#3: the rule applies on either side of the change, both directions."""
    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="fu-status")
    db_session.commit()

    # Read-write moves between draft and needs_review (neither side in service).
    assert mgr.set_status(db_session, rel.id, "needs_review", caller_is_admin=False).status == "needs_review"
    assert mgr.set_status(db_session, rel.id, "draft", caller_is_admin=False).status == "draft"

    # Into service: a Read-write user who didn't author it reaches the activation gates (#859 review).
    with pytest.raises(AuthorityStatusError):
        mgr.set_status(db_session, rel.id, STATUS_ACTIVE, caller_is_admin=False, caller="someone.else@x.com")

    # Out of service: an active AR can't be taken down by a non-Admin.
    rel.status = STATUS_ACTIVE
    db_session.commit()
    with pytest.raises(AuthorityPermissionError) as exc:
        mgr.set_status(db_session, rel.id, "needs_review", caller_is_admin=False)
    assert exc.value.params["from"] == STATUS_ACTIVE
    assert db_session.query(AuthorityRelationDb).get(rel.id).status == STATUS_ACTIVE

    # A retired AR goes back only to active (S3), and only with an Admin and fresh affirmations.
    rel.status = "retired"
    db_session.commit()
    with pytest.raises(AuthorityPermissionError):
        mgr.set_status(db_session, rel.id, "draft", caller_is_admin=False)
    with pytest.raises(AuthorityStatusError) as exc:
        mgr.set_status(db_session, rel.id, "draft", caller_is_admin=True)
    assert exc.value.params["reason"] == "transition_not_allowed"


def _route_user(email):
    from src.models.users import UserInfo
    return UserInfo(email=email, username=email, user=email, ip=None)


def _resolve_as(monkeypatch, held, *, user_email="ro@x", actor=None, record=None):
    """Call the resolve route as a caller holding the levels in ``held``; returns what the manager got."""
    import src.routes.authority_resolution_routes as routes
    from src.models.authority_resolution import ResolveRequest

    seen = {}

    def spy(db, ar_ref, req, record=True, **kwargs):
        seen["record"] = record
        seen["actor"] = req.get("actor_identity")
        seen["source"] = kwargs.get("source")
        return {"verdict": "approved"}

    monkeypatch.setattr(routes.manager, "resolve", spy)
    monkeypatch.setattr(routes.manager, "require_admin_for_app_sp", lambda *a, **k: None)
    def has(request, user, am, fid, level):
        from src.common.features import ACCESS_LEVEL_ORDER
        return any(ACCESS_LEVEL_ORDER[h] >= ACCESS_LEVEL_ORDER[level] for h in held)

    monkeypatch.setattr(routes, "_may", has)
    routes.resolve("ar", db=None, request=MagicMock(), user=_route_user(user_email), auth_manager=None,
                   payload=ResolveRequest(actor_identity=actor), record=record)
    return seen


def test_resolve_route_records_by_default_for_use_callers_only(monkeypatch):
    """#6 and Use: the default record follows the Use level, as MCP does."""
    from fastapi import HTTPException
    assert _resolve_as(monkeypatch, {USE}, actor="someone.else@x")["record"] is True
    assert _resolve_as(monkeypatch, {USE}, actor="someone.else@x", record=False)["record"] is False
    assert _resolve_as(monkeypatch, {RW}, actor="someone.else@x")["record"] is True
    assert _resolve_as(monkeypatch, {RO}, actor="ro@x")["record"] is False
    assert _resolve_as(monkeypatch, {RO}, actor="ro@x", record=False)["record"] is False

    # A Read-only caller can't ask to record, even as themselves: 403 naming Use.
    with pytest.raises(HTTPException) as exc:
        _resolve_as(monkeypatch, {RO}, actor="ro@x", record=True)
    assert exc.value.status_code == 403
    assert exc.value.detail["params"]["required_level"] == "Use"


def test_resolve_route_lets_read_only_resolve_only_as_the_caller(monkeypatch):
    from fastapi import HTTPException

    # Blank actor becomes the caller's email (the same rule as the #1780 self dry-run).
    assert _resolve_as(monkeypatch, {RO}, actor=None)["actor"] == "ro@x"
    # A named self is matched case-insensitively and comes back as the canonical identity.
    assert _resolve_as(monkeypatch, {RO}, actor="RO@X")["actor"] == "ro@x"

    with pytest.raises(HTTPException) as exc:
        _resolve_as(monkeypatch, {RO}, actor="someone.else@x")
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "authority_permission_denied"
    assert exc.value.detail["params"] == {"required_level": "Use"}

    # Use and above resolve for anyone and keep the actor they name.
    assert _resolve_as(monkeypatch, {USE}, actor="someone.else@x")["actor"] == "someone.else@x"
    assert _resolve_as(monkeypatch, {RW}, actor="someone.else@x")["actor"] == "someone.else@x"
    assert _resolve_as(monkeypatch, {RW}, actor=None)["actor"] is None


def test_read_only_test_route_matches_the_signer_by_username_too(monkeypatch):
    """A Read-only caller's dry run is keyed on the email, so a username signer is canonicalized to it."""
    import src.routes.authority_resolution_routes as routes
    from src.models.authority_resolution import ResolveRequest

    seen = {}

    def spy(db, relation_id, req, **kwargs):
        seen["actor"] = req.get("actor_identity")
        return {"verdict": "approved"}

    monkeypatch.setattr(routes.manager, "test_relation", spy)
    monkeypatch.setattr(routes, "_may", lambda *a, **k: False)
    user = _route_user("ro@x")
    user.username = "ro-user"
    user.user = "ro-user"
    routes.test_resolve("ar", db=None, request=MagicMock(), user=user, auth_manager=None,
                        payload=ResolveRequest(actor_identity="RO-USER"))
    assert seen["actor"] == "ro@x"


def test_authority_levels_order_use_between_read_only_and_read_write():
    from src.common.features import ACCESS_LEVEL_ORDER, APP_FEATURES
    assert ACCESS_LEVEL_ORDER[RO] < ACCESS_LEVEL_ORDER[USE] < ACCESS_LEVEL_ORDER[RW]
    assert ACCESS_LEVEL_ORDER[FeatureAccessLevel.FILTERED] < ACCESS_LEVEL_ORDER[RW]
    assert ACCESS_LEVEL_ORDER[USE] < ACCESS_LEVEL_ORDER[FeatureAccessLevel.FILTERED]
    assert APP_FEATURES[FEATURE]["allowed_levels"] == [
        FeatureAccessLevel.NONE, RO, USE, RW, ADMIN,
    ]
    # Use is offered on no other feature.
    for feature_id, config in APP_FEATURES.items():
        if feature_id != FEATURE:
            assert USE not in config["allowed_levels"], feature_id


def test_token_scope_caps_recording(db_session):
    """#7: a read-scoped token never records, even for a Read-write user."""
    from src.tools.authority_resolution import _may_record
    from src.tools.base import ToolCaller, ToolContext

    def ctx(scopes, level=RW):
        caller = ToolCaller(email="rw@x", auth_path="t", permissions={FEATURE: level}, token_scopes=scopes)
        return ToolContext(db=db_session, settings=MagicMock(), caller=caller)

    assert _may_record(ctx(("authority:read",))) is False
    assert _may_record(ctx(("search:read",))) is False
    assert _may_record(ctx(("authority:write",))) is True
    assert _may_record(ctx(("authority:*",))) is True
    assert _may_record(ctx(("*",))) is True
    assert _may_record(ctx(None)) is True  # Ask Ontos: no token restriction

    # Use records with the authority:use scope, and only with it (or a write scope).
    assert _may_record(ctx(("authority:use",), level=USE)) is True
    assert _may_record(ctx(("authority:read",), level=USE)) is False
    assert _may_record(ctx(("authority:use",), level=RO)) is False

    read_only_user = ToolCaller(email="ro@x", auth_path="t", permissions={FEATURE: RO}, token_scopes=None)
    assert _may_record(ToolContext(db=db_session, settings=MagicMock(), caller=read_only_user)) is False
    use_user = ToolCaller(email="u@x", auth_path="t", permissions={FEATURE: USE}, token_scopes=None)
    assert _may_record(ToolContext(db=db_session, settings=MagicMock(), caller=use_user)) is True


def test_read_scoped_forwarded_user_token_never_records_through_the_handler(monkeypatch, db_session):
    """#7 end to end: the MCP handler's forwarded-user path carries the token's scopes."""
    from types import SimpleNamespace
    import src.routes.mcp_routes as mcp_routes
    import src.tools.authority_resolution as artools
    from src.tools.base import ToolCaller

    seen = []
    monkeypatch.setattr(artools._manager, "resolve",
                        lambda *a, **k: seen.append(k.get("record")) or {"verdict": "approved"})

    async def fake_verify(request, settings):
        return SimpleNamespace(email="rw@x", username="rw@x", groups=[])

    async def fake_caller(user, request, auth_path, db=None):
        return ToolCaller(email=user.email, auth_path=auth_path, permissions={FEATURE: RW})

    monkeypatch.setattr(mcp_routes, "verify_forwarded_user", fake_verify)
    monkeypatch.setattr(mcp_routes, "resolve_tool_caller", fake_caller)

    def handler(scopes):
        request = SimpleNamespace(
            headers={"x-forwarded-access-token": "user-token"},
            app=SimpleNamespace(state=SimpleNamespace()),
            client=SimpleNamespace(host="127.0.0.1"),
        )
        token = SimpleNamespace(name="tok", created_by="rw@x", scopes=scopes, id=None)
        return mcp_routes.MCPHandler(db=db_session, settings=MagicMock(), token_info=token,
                                     request=request, audit_manager=None, session_id="s")

    call = {"name": "resolve_authority", "arguments": {"ar_id": "any"}}
    asyncio.run(handler(["authority:read"])._handle_tools_call(call))
    asyncio.run(handler(["authority:read", "authority:write"])._handle_tools_call(call))
    assert seen == [False, True]


def test_participant_refusals_are_coded_403s_that_keep_their_message(db_session):
    """#8: the specific refusal reaches the client with its own code."""
    from src.controller.authority_resolution_manager import (
        AuthorityNotAReviewerError, AuthorityNotNamedError, AuthorityReviewerNotApproverError,
    )
    from src.routes.authority_resolution_routes import _failure
    from src.models.authority_resolution import AffirmationInput

    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db_session, AuthorityRelationCreate(
        name="FU affirm", affirmations=[AffirmationInput(role="Approver", principal="alice@x.com")]))
    db_session.commit()
    aff = mgr.to_read_dict(db_session, rel)["affirmations"][0]
    with pytest.raises(AuthorityNotNamedError) as exc:
        mgr.affirm(db_session, aff["id"], affirmed_by="mallory@x.com", user=_user("mallory@x.com"))
    assert isinstance(exc.value, PermissionError)

    for error, code in [
        (AuthorityNotNamedError("Only the named participant can record this affirmation."),
         "authority_not_named_participant"),
        (AuthorityReviewerNotApproverError("This participant is a reviewer, not an approver."),
         "authority_reviewer_not_approver"),
        (AuthorityNotAReviewerError("This participant is not a reviewer."), "authority_not_a_reviewer"),
    ]:
        err = _failure("affirm", error)
        assert err.status_code == 403
        assert err.detail == str(error)
        assert err.__cause__.code == code


def test_failed_run_and_its_response_share_one_error_id(db_session, monkeypatch):
    """#9: one id for the run row and the response, and the failure is logged once."""
    from src.routes.authority_resolution_routes import _failure
    from src.common.api_errors import log_failure

    mgr = AuthorityResolutionManager()
    rel = _make_ar(mgr, db_session, slug="fu-dna-id")
    db_session.commit()

    def warehouse_error(*_args, **_kwargs):
        raise RuntimeError("secret table hr.payroll")

    monkeypatch.setattr(mgr, "_collect_evidence", warehouse_error)
    with pytest.raises(RuntimeError) as exc:
        mgr.compute_dnaco(db_session, rel.id)
    run = authority_dna_run_repo.list_for_relation(db_session, relation_id=rel.id)[0]
    response = _failure("compute_dnaco", exc.value, coded_status=502, unexpected_status=502)

    error_id = response.detail["params"]["errorId"]
    assert error_id in run.error_message
    assert error_id == exc.value.error_id
    assert log_failure("again", exc.value) == error_id  # reused, not re-minted


def test_client_failure_payload_and_error_id_reuse():
    from src.common.api_errors import client_failure
    exc = RuntimeError("SELECT 1 FROM hr.payroll")
    first = client_failure("tag", exc, code="c", message="Failed ({errorId}).")
    assert first["code"] == "c"
    assert first["message"] == f"Failed ({first['params']['errorId']})."
    assert "hr.payroll" not in first["message"]
    assert client_failure("other", exc, code="c", message="x")["params"]["errorId"] == first["params"]["errorId"]


# -------------------------------------------- grant migration, run for real

_STAMP = "2020-01-01 00:00:00"


def _role_db():
    from sqlalchemy import create_engine, text
    migration = _load_migration()
    engine = create_engine("sqlite://")
    edited = {**_seeded_row(migration, "Data Steward"), "data-products": "Read-only"}
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT, "
            "updated_at TIMESTAMP)"
        ))
        rows = [
            ("r-admin", "Admin", _seeded_row(migration, "Admin")),
            ("r-dgo", "Data Governance Officer", _seeded_row(migration, "Data Governance Officer", 0)),
            ("r-steward", "Data Steward", edited),
            ("r-so", "Security Officer", _seeded_row(migration, "Security Officer")),
            ("r-consumer", "Data Consumer", {**_seeded_row(migration, "Data Consumer"), FEATURE: "Read/Write"}),
            ("r-producer", "Data Producer", {**_seeded_row(migration, "Data Producer"), FEATURE: "None"}),
            ("r-custom", "Custom Role", {}),
            ("r-empty", "Data Producer", None),
        ]
        for role_id, name, perms in rows:
            conn.execute(text("INSERT INTO app_roles VALUES (:i, :n, :p, :u)"), {
                "i": role_id, "n": name, "p": json.dumps(perms) if perms is not None else None, "u": _STAMP,
            })
    return engine


def _run_migration(engine, step_name):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    migration = _load_migration()
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(migration, step_name)()


def _role_perms(engine):
    from sqlalchemy import text
    with engine.connect() as conn:
        return {role_id: json.loads(raw) if raw else None for role_id, raw in conn.execute(
            text("SELECT id, feature_permissions FROM app_roles")).fetchall()}


def _stamps(engine):
    from sqlalchemy import text
    with engine.connect() as conn:
        return {role_id: str(stamp) for role_id, stamp in conn.execute(
            text("SELECT id, updated_at FROM app_roles")).fetchall()}


def test_grant_migration_upgrade_changes_only_seeded_rows(caplog):
    import logging
    engine = _role_db()
    before = _role_perms(engine)
    with caplog.at_level(logging.WARNING, logger="alembic.runtime.migration"):
        _run_migration(engine, "upgrade")
    perms, stamps = _role_perms(engine), _stamps(engine)

    for role_id, level in (("r-admin", "Admin"), ("r-dgo", "Admin"), ("r-so", "Read-only"),
                           ("r-producer", "Read-only")):
        assert perms[role_id] == {**before[role_id], FEATURE: level}, role_id
        assert stamps[role_id] != _STAMP, role_id  # stamped like a role edit
    # The admin-edited Steward row is left alone, with a warning telling how to grant it
    assert perms["r-steward"] == before["r-steward"] and FEATURE not in perms["r-steward"]
    assert stamps["r-steward"] == _STAMP
    assert "Data Steward role r-steward doesn't match a seeded definition" in caplog.text
    assert "set Authority Resolution to Read/Write" in caplog.text
    # A real grant is never lowered, a custom role is untouched, an empty row is reported
    assert perms["r-consumer"] == before["r-consumer"] and stamps["r-consumer"] == _STAMP
    assert perms["r-custom"] == {} and stamps["r-custom"] == _STAMP
    assert perms["r-empty"] is None
    assert "Data Producer role r-empty: feature permissions are empty" in caplog.text


def test_grant_migration_upgrade_is_idempotent():
    engine = _role_db()
    _run_migration(engine, "upgrade")
    once = _role_perms(engine)
    _run_migration(engine, "upgrade")
    assert _role_perms(engine) == once


def test_grant_migration_downgrade_removes_only_its_own_levels():
    engine = _role_db()
    before = _role_perms(engine)
    _run_migration(engine, "upgrade")
    _run_migration(engine, "downgrade")
    perms = _role_perms(engine)
    assert FEATURE not in perms["r-dgo"] and FEATURE not in perms["r-so"]
    assert perms["r-steward"] == before["r-steward"]
    # The Consumer's Read/Write was not set by this migration: kept.
    assert perms["r-consumer"] == {**before["r-consumer"]}


def _user(email, groups=None):
    from types import SimpleNamespace
    return SimpleNamespace(email=email, username=email, user=email, groups=groups or [])


@pytest.fixture(autouse=True)
def _basis_gate_off(db_session):
    """These tests check rules and the lifecycle, not the policy basis. The gate is off here; its own
    tests (test_authority_basis_gate.py) set the mode they need."""
    from src.db_models.app_settings import AppSettingDb as _AppSettingDb
    db_session.add(_AppSettingDb(key="authority_basis_enforcement", value="off"))
    db_session.commit()


@pytest.fixture(autouse=True)
def _allow_the_test_evidence_catalog(monkeypatch):
    """The evidence fixtures read the table c.s.t; the catalog allow-list (empty by default) is set here."""
    from src.controller.authority_resolution_manager import AuthorityResolutionManager as _M
    # Set only where the branch has the allow-list; the attribute is absent from the shared-schema lineage.
    monkeypatch.setattr(_M, "evidence_allowed_catalogs", staticmethod(lambda db: ["c"]), raising=False)


# ------------------------------------------- one self-actor rule (#1294 round 2)

def _who(email=None, username=None):
    from types import SimpleNamespace
    return SimpleNamespace(email=email, username=username, user=username or email, groups=[])


def test_resolve_actor_is_the_caller_below_use_and_anyone_at_use():
    from src.controller.authority_resolution_manager import (
        AuthorityInvalidError, AuthorityPermissionError, resolve_actor,
    )
    ro = _who("ro@x", "ro-user")
    assert resolve_actor(ro, None, may_use=False) == "ro@x"
    assert resolve_actor(ro, "  ", may_use=False) == "ro@x"
    assert resolve_actor(ro, "RO@X", may_use=False) == "ro@x"
    assert resolve_actor(ro, "ro-USER", may_use=False) == "ro@x"
    with pytest.raises(AuthorityPermissionError) as exc:
        resolve_actor(ro, "someone@x", may_use=False)
    assert exc.value.params["required_level"] == "Use"
    assert resolve_actor(ro, "someone@x", may_use=True) == "someone@x"
    assert resolve_actor(ro, None, may_use=True) is None
    with pytest.raises(AuthorityInvalidError):
        resolve_actor(ro, 123, may_use=True)
    with pytest.raises(AuthorityInvalidError):
        resolve_actor(ro, ["x"], may_use=False)


def test_a_username_only_caller_resolves_as_the_username_not_needs_use():
    from src.controller.authority_resolution_manager import resolve_actor, AuthorityPermissionError
    bare = _who(None, "ro-user")
    assert resolve_actor(bare, None, may_use=False) == "ro-user"
    assert resolve_actor(bare, "RO-USER", may_use=False) == "ro-user"
    with pytest.raises(AuthorityPermissionError):
        resolve_actor(bare, "someone", may_use=False)
    with pytest.raises(AuthorityPermissionError):
        resolve_actor(_who(None, None), None, may_use=False)


def test_use_is_granted_only_with_a_token_that_grants_it():
    from src.tools.authority_resolution import _use_granted
    from src.tools.base import ToolCaller, ToolContext

    def ctx(level, scopes):
        caller = ToolCaller(email="rw@x", auth_path="t", permissions={FEATURE: level}, token_scopes=scopes)
        return ToolContext(db=None, settings=MagicMock(), caller=caller)

    assert _use_granted(ctx(RW, ("authority:read",))) is False
    assert _use_granted(ctx(RW, ("search:read",))) is False
    assert _use_granted(ctx(RW, ("authority:use",))) is True
    assert _use_granted(ctx(RW, ("authority:write",))) is True
    assert _use_granted(ctx(RW, ("authority:*",))) is True
    assert _use_granted(ctx(RW, None)) is True            # UI / Ask Ontos: no token
    assert _use_granted(ctx(RO, ("authority:use",))) is False
    assert _use_granted(ctx(USE, ("authority:read",))) is False


def test_a_read_write_user_on_a_read_scoped_token_cannot_resolve_for_others(db_session, inline_threadpool):
    from src.tools.authority_resolution import ResolveAuthorityTool
    from src.tools.base import ToolCaller, ToolContext
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-read-token")
    caller = ToolCaller(email="rw@x", auth_path="t", permissions={FEATURE: RW}, token_scopes=("authority:read",))
    ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
    refused = asyncio.run(ResolveAuthorityTool().execute(ctx, ar_id=rel.id, actor_identity="a@x"))
    assert refused.success is False and refused.error_code == "authority_permission_denied"
    self_ok = asyncio.run(ResolveAuthorityTool().execute(ctx, ar_id=rel.id, actor_identity="rw@x"))
    assert self_ok.success


def test_a_non_text_actor_is_a_coded_failure_not_a_crash(db_session, inline_threadpool):
    from src.tools.authority_resolution import ResolveAuthorityTool
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-int-actor")
    out = asyncio.run(ResolveAuthorityTool().execute(_ctx(db_session, _caller(USE, "u@x")),
                                                     ar_id=rel.id, actor_identity=123))
    assert out.success is False and out.error_code == "authority_invalid"


def test_a_username_only_mcp_caller_resolves_as_itself(db_session, inline_threadpool):
    from src.tools.authority_resolution import ResolveAuthorityTool
    from src.tools.base import ToolCaller
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "levels-username-only")
    caller = ToolCaller(email=None, username="ro-user", auth_path="t", permissions={FEATURE: RO})
    out = asyncio.run(ResolveAuthorityTool().execute(_ctx(db_session, caller), ar_id=rel.id))
    assert out.success
    refused = asyncio.run(ResolveAuthorityTool().execute(_ctx(db_session, caller), ar_id=rel.id,
                                                          actor_identity="someone"))
    assert refused.success is False and refused.error_code == "authority_permission_denied"


def test_scope_authority_read_is_implied_by_use_and_write():
    from src.tools.caller import scope_allows
    assert scope_allows("authority:read", (), ["authority:use"]) is True
    assert scope_allows("authority:read", (), ["authority:write"]) is True
    assert scope_allows("authority:read", (), ["authority:*"]) is True
    assert scope_allows("authority:read", (), ["search:read"]) is False
    assert scope_allows("authority:read", (), []) is False
    # resolve_authority also takes authority:use on its own; the read tools take it through the implication.
    assert scope_allows("authority:read", ("authority:use",), ["authority:use"]) is True


def test_concept_lookup_route_dry_run_is_self_only_below_use(monkeypatch):
    import src.routes.authority_resolution_routes as routes
    from fastapi import HTTPException
    from src.models.authority_resolution import FindAuthorityForConceptRequest

    seen = {}

    def spy(db, concept, context, domains, request, **kwargs):
        seen["actor"] = request.get("actor_identity")
        return {"resolved": None}

    monkeypatch.setattr(routes.manager, "find_authority_for_concept", spy)
    monkeypatch.setattr(routes, "_may", lambda req, user, am, fid, level: level == RO)
    user = _route_user("ro@x")
    payload = FindAuthorityForConceptRequest(concept_iri="urn:c", request={"actor_identity": "a@x"})
    with pytest.raises(HTTPException) as exc:
        routes.resolve_by_concept(db=None, request=MagicMock(), payload=payload, user=user, auth_manager=None)
    assert exc.value.status_code == 403 and exc.value.detail["params"]["required_level"] == "Use"

    payload = FindAuthorityForConceptRequest(concept_iri="urn:c", request={})
    routes.resolve_by_concept(db=None, request=MagicMock(), payload=payload, user=user, auth_manager=None)
    assert seen["actor"] == "ro@x"

    monkeypatch.setattr(routes, "_may", lambda req, user, am, fid, level: True)
    payload = FindAuthorityForConceptRequest(concept_iri="urn:c", request={"actor_identity": "a@x"})
    routes.resolve_by_concept(db=None, request=MagicMock(), payload=payload, user=user, auth_manager=None)
    assert seen["actor"] == "a@x"


def test_a_non_writer_test_is_self_only_and_refused_for_others_as_read_write(monkeypatch):
    """Test of someone else stays Read-write: a Read-only or Use caller is refused naming Read/Write."""
    import src.routes.authority_resolution_routes as routes
    from fastapi import HTTPException
    from src.models.authority_resolution import ResolveRequest

    monkeypatch.setattr(routes.manager, "test_relation", lambda *a, **k: {"verdict": "approved"})
    monkeypatch.setattr(routes, "_may", lambda *a, **k: False)
    user = _route_user("u@x")
    with pytest.raises(HTTPException) as exc:
        routes.test_resolve("ar", db=None, request=MagicMock(), user=user, auth_manager=None,
                            payload=ResolveRequest(actor_identity="someone@x"))
    assert exc.value.status_code == 403
    assert exc.value.detail["params"]["required_level"] == "Read/Write"


# ----------------------------------------------------------- decision channel (#1294 review)

def test_each_recorded_decision_names_the_channel_it_came_through(db_session):
    from src.controller.authority_resolution_manager import DECISION_SOURCE_MCP
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "channel-manager")
    req = {"actor_identity": "a@x"}
    mgr.resolve(db_session, "channel-manager", dict(req))  # the REST default
    mgr.resolve(db_session, "channel-manager", dict(req), source=DECISION_SOURCE_MCP)
    mgr.resolve(db_session, "channel-manager", dict(req), record=False, source=DECISION_SOURCE_MCP)
    db_session.commit()
    rows = db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).all()
    assert sorted(r.source for r in rows) == ["mcp", "rest"]


def test_rest_resolve_route_passes_the_rest_channel(monkeypatch):
    from src.controller.authority_resolution_manager import DECISION_SOURCE_REST
    seen = _resolve_as(monkeypatch, {USE}, actor="someone.else@x")
    assert seen["source"] == DECISION_SOURCE_REST


def test_mcp_resolve_records_under_the_mcp_channel(db_session, inline_threadpool):
    from src.tools.authority_resolution import ResolveAuthorityTool
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "channel-mcp")
    out = asyncio.run(ResolveAuthorityTool().execute(
        _ctx(db_session, _caller(USE, "u@x")), ar_id=rel.id, actor_identity="a@x"))
    assert out.success
    db_session.commit()
    rows = db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).all()
    assert [r.source for r in rows] == ["mcp"]


def test_compute_tool_passes_the_calling_user_as_requested_by(db_session, monkeypatch):
    import src.tools.authority_resolution as artools
    from src.tools.authority_resolution import ComputeDnaCoefficientTool
    from src.tools.base import ToolCaller, ToolContext
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "compute-requester")
    seen = {}

    def spy(db, relation_id, rows=None, *, requested_by=None):
        seen["requested_by"] = requested_by
        return None

    monkeypatch.setattr(artools._manager, "compute_dnaco", spy)
    caller = ToolCaller(email=None, auth_path="test", username="rw.user",
                        permissions={FEATURE: RW})
    out = asyncio.run(ComputeDnaCoefficientTool().execute(
        ToolContext(db=db_session, settings=MagicMock(), caller=caller), ar_id=rel.id))
    # The spy returns no run, so the tool reports not found; the requester is what this test pins.
    assert seen["requested_by"] == "rw.user"
    assert out.success is False
