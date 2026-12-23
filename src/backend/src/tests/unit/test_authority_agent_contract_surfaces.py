"""ARF agent contract: the manager, the REST route and the MCP tool (database-backed).

The builder is pinned in test_authority_agent_contract.py. Here the inputs come from the
database (the family's concept links, the AR's own basis override, the app basis setting),
and the two surfaces answer the same contract: GET .../agent-contract and get_agent_contract.
"""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from src.common.features import FeatureAccessLevel
from src.controller import authority_settings as asettings
from src.controller.authority_resolution_manager import STATUS_ACTIVE, AuthorityResolutionManager
from src.db_models.semantic_links import EntitySemanticLinkDb
from src.models.authority_resolution import AuthorityRelationCreate, PrerequisiteInput
from src.tools.base import TOOL_NOT_PERMITTED_CODE, ToolCaller, ToolContext
from src.tools.registry import create_default_registry

FEATURE = "authority-resolution"
SEMANTIC = "semantic-models"
RO = FeatureAccessLevel.READ_ONLY
IRI = "https://example.com/concepts/promotion"


def _active_ar(mgr, db, slug, **kwargs):
    kwargs.setdefault("criteria", [{"name": "Not blocked", "rule": "ASSERT TRUE"}])
    kwargs.setdefault(
        "domain_context",
        {
            "scope": [{"leftOperand": "arf:market", "operator": "eq", "rightOperand": "DE"}],
            "params": {},
        },
    )
    rel = mgr.create_relation(
        db,
        AuthorityRelationCreate(
            name="Promo budget", slug=slug, action="approve", object_type="data_product", **kwargs
        ),
        caller_is_admin=True,
    )
    rel.status = STATUS_ACTIVE
    db.commit()
    return rel


def _link_concept(db, family_id):
    db.add(
        EntitySemanticLinkDb(
            entity_id=family_id, entity_type="authority_relation", iri=IRI, label="Promotion"
        )
    )
    db.commit()


# ----------------------------------------------------------------- manager


def test_the_manager_reads_the_family_concept_link_and_the_scope(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-linked")
    _link_concept(db_session, rel.version_family_id or rel.id)

    contract = mgr.agent_contract(db_session, rel, caller_reads_semantic_links=True)

    assert contract["ar_id"] == "agent-contract-linked"
    assert contract["concepts"] == [{"iri": IRI, "label": "Promotion"}]
    assert [t["name"] for t in contract["tools"]] == [
        "resolve_authority",
        "find_authority_for_concept",
    ]
    assert contract["tools"][1]["example"]["concept_iri"] == IRI
    assert contract["tools"][0]["example"]["context"] == {"market": "DE"}
    assert contract["relation"]["ready"] is True


def test_without_a_link_the_contract_has_no_find_stanza(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-unlinked")
    contract = mgr.agent_contract(db_session, rel)
    assert [t["name"] for t in contract["tools"]] == ["resolve_authority"]
    assert contract["concepts"] == []


def test_an_app_sp_ar_hides_its_concept_links_from_a_non_admin(db_session):
    """Review (lower a): find_authority_for_concept leaves an app_sp chain out for a non-admin, so
    its concept IRIs and labels stay out of the contract too."""
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-app-sp", resolver_auth="app_sp")
    _link_concept(db_session, rel.version_family_id or rel.id)

    hidden = mgr.agent_contract(db_session, rel, caller_reads_semantic_links=True)
    shown = mgr.agent_contract(
        db_session, rel, caller_is_admin=True, caller_reads_semantic_links=True
    )

    assert hidden["concepts"] == []
    assert [t["name"] for t in hidden["tools"]] == ["resolve_authority"]
    assert IRI not in json.dumps(hidden)
    assert "Promotion" not in json.dumps(hidden)
    assert not any("No business concept" in w for w in hidden["warnings"])
    assert shown["concepts"] == [{"iri": IRI, "label": "Promotion"}]
    assert [t["name"] for t in shown["tools"]] == [
        "resolve_authority",
        "find_authority_for_concept",
    ]


def test_an_ar_that_reaches_an_app_sp_prerequisite_hides_its_concepts_from_a_non_admin(db_session):
    mgr = AuthorityResolutionManager()
    _active_ar(mgr, db_session, "agent-contract-upstream-sp", resolver_auth="app_sp")
    rel = _active_ar(
        mgr,
        db_session,
        "agent-contract-downstream",
        prerequisites=[PrerequisiteInput(prerequisite_family_slug="agent-contract-upstream-sp")],
    )
    _link_concept(db_session, rel.version_family_id or rel.id)

    assert mgr.agent_contract(db_session, rel, caller_reads_semantic_links=True)["concepts"] == []
    admin = mgr.agent_contract(
        db_session, rel, caller_is_admin=True, caller_reads_semantic_links=True
    )
    assert admin["concepts"] != []

def test_a_caller_without_read_on_semantic_models_gets_no_concept_links(db_session):
    """Review (lower a): the concept IRIs and labels are semantic-links data, so the contract needs
    the same Read-only on Semantic Models as /api/semantic-links/entity/... (a Security Officer
    without it sees no links). Left out, not reported missing."""
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-no-semantic")
    _link_concept(db_session, rel.version_family_id or rel.id)

    hidden = mgr.agent_contract(db_session, rel, caller_is_admin=True)
    shown = mgr.agent_contract(db_session, rel, caller_is_admin=True, caller_reads_semantic_links=True)

    assert hidden["concepts"] == []
    assert [t["name"] for t in hidden["tools"]] == ["resolve_authority"]
    assert IRI not in json.dumps(hidden)
    assert "Promotion" not in json.dumps(hidden)
    assert not any("No business concept" in w for w in hidden["warnings"])
    assert shown["concepts"] == [{"iri": IRI, "label": "Promotion"}]
    assert [t["name"] for t in shown["tools"]] == ["resolve_authority", "find_authority_for_concept"]


def test_the_ar_basis_override_wins_over_the_app_setting(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-strict", authority_basis_enforcement="strict")
    contract = mgr.agent_contract(db_session, rel)
    assert contract["policy"]["basis_mode"] == "strict"
    assert [v["verdict"] for v in contract["policy"]["verdicts"]] == ["no_authority"]


def test_without_an_override_the_app_basis_setting_applies(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-app-setting")
    contract = mgr.agent_contract(db_session, rel)
    assert contract["policy"]["basis_mode"] == asettings.effective(db_session)["basis_mode"]


def test_a_read_resolves_the_slug_to_the_active_version(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-family")
    contract = mgr.agent_contract(
        db_session, mgr.resolve_relation_ref(db_session, "agent-contract-family")
    )
    assert contract["relation"]["id"] == rel.id


def _assert_handle_reaches_the_described_row(mgr, db, contract):
    assert mgr.resolve_relation_ref(db, contract["ar_id"]).id == contract["relation"]["id"]


def test_an_older_active_version_is_pinned_by_id_and_describes_its_own_scope(db_session):
    """Review (blocker 1): v1 and v2 are both active and v2 adds a scope key. The slug reaches v2,
    so v1's contract must call by its id and list only v1's scope."""
    mgr = AuthorityResolutionManager()
    v1 = _active_ar(mgr, db_session, "agent-contract-two-active")
    v2 = mgr.create_new_version(db_session, v1.id, "2.0.0")
    v2.domain_context = {
        "scope": [
            {"leftOperand": "arf:market", "operator": "eq", "rightOperand": "DE"},
            {"leftOperand": "arf:channel", "operator": "eq", "rightOperand": "web"},
        ],
        "params": {},
    }
    v2.status = STATUS_ACTIVE
    db_session.commit()
    assert mgr.resolve_relation_ref(db_session, "agent-contract-two-active").id == v2.id

    old = mgr.agent_contract(db_session, v1)
    new = mgr.agent_contract(db_session, v2)

    assert old["ar_id"] == v1.id
    assert [s["key"] for s in old["scope"]] == ["market"]
    assert old["relation"]["ready"] is True
    assert old["tools"][0]["example"]["ar_id"] == v1.id
    _assert_handle_reaches_the_described_row(mgr, db_session, old)
    assert new["ar_id"] == "agent-contract-two-active"
    assert [s["key"] for s in new["scope"]] == ["market", "channel"]
    _assert_handle_reaches_the_described_row(mgr, db_session, new)


def test_a_draft_newer_version_is_pinned_by_id_and_not_ready_while_the_slug_reaches_the_active_one(
    db_session,
):
    """Review (blocker 1): a draft v2 over an active v1. The slug reaches v1, so v2's contract must
    call by its own id and say it is not usable yet; v1's contract keeps the slug."""
    mgr = AuthorityResolutionManager()
    v1 = _active_ar(mgr, db_session, "agent-contract-draft-newer")
    v2 = mgr.create_new_version(db_session, v1.id, "2.0.0")
    assert mgr.resolve_relation_ref(db_session, "agent-contract-draft-newer").id == v1.id

    draft = mgr.agent_contract(db_session, v2)
    active = mgr.agent_contract(db_session, v1)

    assert draft["ar_id"] == v2.id
    assert draft["relation"]["ready"] is False
    assert "Not usable yet" in draft["prompt"]
    _assert_handle_reaches_the_described_row(mgr, db_session, draft)
    assert active["ar_id"] == "agent-contract-draft-newer"
    assert active["relation"]["ready"] is True
    _assert_handle_reaches_the_described_row(mgr, db_session, active)


# ----------------------------------------------------------------- REST route


def _grant_route(monkeypatch, routes, granted):
    """Stub the route's permission checks: the caller holds exactly the (feature, level) pairs given."""
    monkeypatch.setattr(
        routes, "_may", lambda request, user, auth, feature, level: (feature, level) in granted
    )


def _route_contract(routes, db, relation_id):
    return asyncio.run(
        routes.get_agent_contract(
            relation_id=relation_id,
            db=db,
            request=MagicMock(),
            user=MagicMock(),
            auth_manager=MagicMock(),
            _=True,
        )
    )


def test_the_route_answers_404_for_an_unknown_relation(db_session):
    import src.routes.authority_resolution_routes as routes

    with pytest.raises(HTTPException) as exc:
        _route_contract(routes, db_session, "no-such-ar")
    assert exc.value.status_code == 404
    assert exc.value.detail == "Authority Relation not found"


def test_the_route_answers_the_contract_of_the_ar(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    monkeypatch.setattr(routes, "_may", lambda *args: False)
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-route")
    out = _route_contract(routes, db_session, "agent-contract-route")
    assert out["ar_id"] == "agent-contract-route"
    assert '## Authority check: "Promo budget" ("agent-contract-route", version "1.0.0")' in out["prompt"]
    assert out["relation"]["id"] == rel.id


def test_the_route_hides_an_unexpected_failure_and_keeps_an_error_id(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-boom")

    def boom(*args, **kwargs):
        raise RuntimeError("SELECT secret_table FROM somewhere")

    monkeypatch.setattr(routes.manager, "agent_contract", boom)
    monkeypatch.setattr(routes, "_may", lambda *args: False)
    with pytest.raises(HTTPException) as exc:
        _route_contract(routes, db_session, rel.id)
    assert exc.value.status_code == 500
    assert "secret_table" not in str(exc.value.detail)
    assert "error id" in str(exc.value.detail)


def test_the_route_hides_an_app_sp_ar_concepts_unless_the_caller_is_an_admin(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-route-sp", resolver_auth="app_sp")
    _link_concept(db_session, rel.version_family_id or rel.id)

    _grant_route(monkeypatch, routes, {(FEATURE, RO), ("semantic-models", RO)})
    assert _route_contract(routes, db_session, rel.id)["concepts"] == []

    _grant_route(monkeypatch, routes, {(FEATURE, routes.ADMIN), ("semantic-models", RO)})
    assert _route_contract(routes, db_session, rel.id)["concepts"] == [{"iri": IRI, "label": "Promotion"}]


def test_the_route_gives_the_concept_links_only_with_read_on_semantic_models(db_session, monkeypatch):
    import src.routes.authority_resolution_routes as routes

    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-route-semantic")
    _link_concept(db_session, rel.version_family_id or rel.id)

    _grant_route(monkeypatch, routes, {(FEATURE, RO)})
    without = _route_contract(routes, db_session, rel.id)
    assert without["concepts"] == []
    assert [t["name"] for t in without["tools"]] == ["resolve_authority"]
    assert IRI not in json.dumps(without)

    _grant_route(monkeypatch, routes, {(FEATURE, RO), ("semantic-models", RO)})
    with_links = _route_contract(routes, db_session, rel.id)
    assert with_links["concepts"] == [{"iri": IRI, "label": "Promotion"}]
    assert [t["name"] for t in with_links["tools"]] == ["resolve_authority", "find_authority_for_concept"]


def test_the_route_is_read_only_on_the_feature():
    import src.routes.authority_resolution_routes as routes
    from src.common.authorization import PermissionChecker

    route = next(
        r
        for r in routes.router.routes
        if getattr(r, "path", "").endswith("/agent-contract") and "GET" in r.methods
    )
    checker = next(
        d.call for d in route.dependant.dependencies if isinstance(d.call, PermissionChecker)
    )
    assert checker.feature_id == FEATURE
    assert checker.required_level == RO


# ----------------------------------------------------------------- MCP tool


def _ctx(db, caller):
    return ToolContext(db=db, settings=MagicMock(), caller=caller)


def _caller(level):
    return _caller_with({FEATURE: level} if level else {})


def _caller_with(permissions):
    return ToolCaller(email="reader@example.com", auth_path="test", permissions=permissions)


def _keyless_caller(level):
    """A keyless MCP API key: the level, no identity to resolve as."""
    return ToolCaller(email=None, auth_path="test", permissions={FEATURE: level})


def test_the_mcp_tool_returns_the_contract_for_a_read_only_caller(db_session):
    mgr = AuthorityResolutionManager()
    _active_ar(mgr, db_session, "agent-contract-tool")
    res = asyncio.run(
        create_default_registry().execute(
            "get_agent_contract", _ctx(db_session, _caller(RO)), {"ar_id": "agent-contract-tool"},
        )
    )
    assert res.success is True
    assert res.data["ar_id"] == "agent-contract-tool"
    assert [t["name"] for t in res.data["tools"]] == ["resolve_authority"]
    assert "call the Ontos tool `resolve_authority`" in res.data["prompt"]


def test_the_mcp_tool_for_a_keyless_key_has_no_resolve_stanza_and_says_it_cannot_resolve(db_session):
    """A keyless key (Read-only, no identity) is offered get_agent_contract but not resolve_authority,
    so the contract must not send it to resolve (#2171)."""
    mgr = AuthorityResolutionManager()
    _active_ar(mgr, db_session, "agent-contract-tool-keyless")
    res = asyncio.run(
        create_default_registry().execute(
            "get_agent_contract", _ctx(db_session, _keyless_caller(RO)),
            {"ar_id": "agent-contract-tool-keyless"}
        )
    )
    assert res.success is True
    assert res.data["tools"] == []
    assert "call the Ontos tool `resolve_authority`" not in res.data["prompt"]
    assert "This key cannot call `resolve_authority`" in res.data["prompt"]
    assert "Leave `actor_identity` out" not in res.data["prompt"]


def test_the_mcp_tool_refuses_a_caller_without_the_level(db_session):
    res = asyncio.run(
        create_default_registry().execute(
            "get_agent_contract", _ctx(db_session, _caller(None)), {"ar_id": "anything"}
        )
    )
    assert res.success is False
    assert res.error_code == TOOL_NOT_PERMITTED_CODE


def test_the_mcp_tool_hides_an_app_sp_ar_concepts_from_a_read_only_caller(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-tool-sp", resolver_auth="app_sp")
    _link_concept(db_session, rel.version_family_id or rel.id)
    registry = create_default_registry()

    read_only = asyncio.run(
        registry.execute(
            "get_agent_contract",
            _ctx(db_session, _caller_with({FEATURE: RO, SEMANTIC: RO})),
            {"ar_id": "agent-contract-tool-sp"},
        )
    )
    admin = asyncio.run(
        registry.execute(
            "get_agent_contract",
            _ctx(db_session, _caller_with({FEATURE: FeatureAccessLevel.ADMIN, SEMANTIC: RO})),
            {"ar_id": "agent-contract-tool-sp"},
        )
    )

    assert read_only.success is True and admin.success is True
    assert read_only.data["concepts"] == []
    assert IRI not in json.dumps(read_only.data)
    assert admin.data["concepts"] == [{"iri": IRI, "label": "Promotion"}]


def test_the_mcp_tool_gives_the_concept_links_only_with_read_on_semantic_models(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session, "agent-contract-tool-semantic")
    _link_concept(db_session, rel.version_family_id or rel.id)
    registry = create_default_registry()

    def run(permissions):
        return asyncio.run(
            registry.execute(
                "get_agent_contract",
                _ctx(db_session, _caller_with(permissions)),
                {"ar_id": "agent-contract-tool-semantic"},
            )
        )

    without = run({FEATURE: RO})
    with_links = run({FEATURE: RO, SEMANTIC: RO})

    assert without.success is True and with_links.success is True
    assert without.data["concepts"] == []
    assert [t["name"] for t in without.data["tools"]] == ["resolve_authority"]
    assert IRI not in json.dumps(without.data)
    assert with_links.data["concepts"] == [{"iri": IRI, "label": "Promotion"}]


def test_the_mcp_tool_says_when_the_ar_is_unknown(db_session):
    res = asyncio.run(
        create_default_registry().execute(
            "get_agent_contract", _ctx(db_session, _caller(RO)), {"ar_id": "no-such-ar"}
        )
    )
    assert res.success is False
    assert "not found" in res.error


def test_the_mcp_tool_is_registered_on_the_authority_scope():
    tool = create_default_registry().get("get_agent_contract")
    assert tool is not None
    assert tool.required_scope == "authority:read"
    assert tool.required_permission == (FEATURE, RO)
    assert tool.required_params == ["ar_id"]
