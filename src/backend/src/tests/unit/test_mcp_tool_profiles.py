"""MCP tool profiles (#2191): named tool sets with a mandatory floor.

A profile only narrows: tools/list and tools/call apply it first, then the token
scopes and the caller's role gate what is left.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from pydantic import ValidationError

import src.routes.mcp_routes as mcp_routes
import src.tools.caller as tool_caller
from src.common import mcp_tool_profiles as profiles
from src.common.config import Settings
from src.common.features import FeatureAccessLevel, get_feature_config
from src.common.mcp_tool_profiles import (
    DEFAULT_MCP_TOOL_PROFILE,
    McpToolProfileConfigError,
    McpToolProfileUnknownError,
    load_mcp_tool_profiles,
    resolve_mcp_tool_profile,
)
from src.models.users import UserInfo
from src.routes.mcp_routes import MCP_TOOL_NOT_IN_PROFILE, MCPError, MCPHandler
from src.models.mcp import JSONRPCRequest
from src.tools.registry import create_default_registry

SUE = UserInfo(email="sue@example.com", username="sue@example.com", user="Sue", ip=None,
               groups=["g"])
FORWARDED = {"x-forwarded-access-token": "user-token"}


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def registered():
    return set(create_default_registry().list_tool_names())


def _handler(profile="full", scopes=("*",), headers=None, audit=None, settings=None):
    settings = settings or SimpleNamespace(MCP_TOOL_PROFILE=profile)
    users_manager = MagicMock()
    users_manager.get_current_user.return_value = SUE
    app = SimpleNamespace(state=SimpleNamespace(workspace_client=object(),
                                                users_manager=users_manager))
    request = SimpleNamespace(headers=headers or {}, app=app, state=SimpleNamespace(),
                              client=SimpleNamespace(host="127.0.0.1"))
    return MCPHandler(
        db=None, settings=settings,
        token_info=SimpleNamespace(id="t1", name="tok", created_by="a@x", scopes=list(scopes)),
        request=request, audit_manager=audit or MagicMock(), session_id="s1",
    )


def _listed(handler):
    return {t["name"] for t in _run(handler._handle_tools_list({}))["tools"]}


def _call(handler, name):
    return _run(handler._handle_tools_call({"name": name, "arguments": {}}))


# ---------------------------------------------------------------- the definitions


def _profile(name):
    return resolve_mcp_tool_profile(name, create_default_registry().list_tool_names())


def test_every_registered_tool_is_in_a_profile(registered):
    """A new tool must be classified: add it to the profiles in mcp_tool_profiles.yaml."""
    config = load_mcp_tool_profiles()
    # ``tools: all`` (full) cannot hide a tool, so only the explicit profiles classify.
    classified = set(config.full_only).union(
        *(t for t in config.profiles.values() if t is not None)
    )
    assert sorted(registered - classified) == []


def test_a_full_only_tool_is_in_no_other_profile():
    config = load_mcp_tool_profiles()
    for name, tools in config.profiles.items():
        if tools is not None:
            assert sorted(config.full_only & tools) == [], name


def test_no_profile_names_a_tool_that_is_not_registered(registered):
    config = load_mcp_tool_profiles()
    for name, tools in config.profiles.items():
        if tools is not None:
            assert sorted(tools - registered) == [], name
    assert sorted(config.floor - registered) == []
    assert sorted(config.full_only - registered) == []


def test_the_floor_is_in_every_profile():
    config = load_mcp_tool_profiles()
    assert {"get_app_state", "search_ontos_handbook", "global_search"} <= config.floor
    assert config.profiles
    for name, tools in config.profiles.items():
        assert tools is None or config.floor <= tools, name


def test_the_default_profile_exposes_every_tool(registered):
    assert _profile(DEFAULT_MCP_TOOL_PROFILE) == registered


def test_the_read_only_profile_has_no_write_scoped_tool():
    registry = create_default_registry()
    for name in _profile("read-only"):
        scope = getattr(registry.get(name), "required_scope", None) or ""
        assert not scope.endswith(":write"), name


def test_profiles_are_nested_read_only_curator_full():
    names = ("read-only", "curator", "full")
    read_only, curator, full = (_profile(n) for n in names)
    assert read_only < curator < full


def test_an_unknown_profile_is_refused_with_a_code():
    with pytest.raises(McpToolProfileUnknownError) as e:
        resolve_mcp_tool_profile("read_only")
    assert e.value.code == "mcp_tool_profile_unknown"
    assert e.value.params["profile"] == "read_only"
    assert "read-only" in e.value.params["available"]


def test_blank_profile_means_the_default():
    assert _profile("  ") == _profile(DEFAULT_MCP_TOOL_PROFILE)


def _write(tmp_path, doc):
    path = tmp_path / "profiles.yaml"
    path.write_text(yaml.safe_dump(doc))
    return path


@pytest.mark.parametrize("doc", [
    {"floor": ["a"], "profiles": {}},                                   # no profile
    {"floor": [], "profiles": {"p": {"tools": ["a"]}}},                 # no floor
    {"floor": ["a"], "profiles": {"p": {"tools": "a"}}},                # not a list
    {"floor": ["a"], "profiles": {"full": {"tools": ["a"]}, "x": {}}},  # no tools key
    {"floor": ["a"]},
    ["not", "a", "mapping"],
])
def test_a_malformed_definition_is_a_config_error(tmp_path, doc):
    with pytest.raises(McpToolProfileConfigError) as e:
        load_mcp_tool_profiles(_write(tmp_path, doc))
    assert e.value.code == "mcp_tool_profiles_invalid"


@pytest.mark.parametrize("key", [True, False, 1, None])
def test_a_profile_named_by_a_non_string_key_is_a_config_error(tmp_path, key):
    """YAML 1.1 reads an unquoted ``on`` or ``no`` as a boolean: it must be refused,
    not stored as 'True' where no setting could ever select it."""
    path = _write(tmp_path, {
        "floor": ["f"], "profiles": {"full": {"tools": "all"}, key: {"tools": ["a"]}},
    })
    with pytest.raises(McpToolProfileConfigError) as e:
        load_mcp_tool_profiles(path)
    assert e.value.code == "mcp_tool_profiles_invalid"
    assert e.value.params["where"] == "profiles"
    assert "quote" in str(e.value)


def test_an_unquoted_yaml_boolean_profile_name_is_refused(tmp_path):
    path = tmp_path / "profiles.yaml"
    path.write_text("floor: [f]\nprofiles:\n  full: {tools: all}\n  on: {tools: [a]}\n")
    with pytest.raises(McpToolProfileConfigError):
        load_mcp_tool_profiles(path)


def test_an_empty_full_only_key_is_an_empty_list(tmp_path):
    """``full_only:`` with no value reads as None: it must not stop startup."""
    path = tmp_path / "profiles.yaml"
    path.write_text("floor: [f]\nfull_only:\nprofiles:\n  full: {tools: all}\n")
    assert load_mcp_tool_profiles(path).full_only == frozenset()


def test_the_floor_is_added_to_every_profile(tmp_path):
    config = load_mcp_tool_profiles(_write(tmp_path, {
        "floor": ["f"], "profiles": {"full": {"tools": ["a"]}, "small": {"tools": []}},
    }))
    assert config.profiles["small"] == {"f"}
    assert config.profiles["full"] == {"a", "f"}


def test_a_tools_all_profile_is_every_registered_tool_even_a_new_one(tmp_path, monkeypatch):
    path = _write(tmp_path, {"floor": ["f"], "profiles": {"full": {"tools": "all"}}})
    assert load_mcp_tool_profiles(path).profiles["full"] is None
    monkeypatch.setattr(profiles, "DEFAULT_PROFILES_PATH", path)
    profiles._load_default.cache_clear()
    try:
        assert resolve_mcp_tool_profile("full", ["a", "brand_new_tool"]) == {"a", "brand_new_tool"}
        with pytest.raises(ValueError):
            resolve_mcp_tool_profile("full")
    finally:
        profiles._load_default.cache_clear()


def test_the_default_profile_must_be_defined(tmp_path):
    path = _write(tmp_path, {"floor": ["f"], "profiles": {"p": {"tools": ["a"]}}})
    with pytest.raises(McpToolProfileConfigError):
        load_mcp_tool_profiles(path)


# ---------------------------------------------------------------- startup


def _settings(tmp_path, monkeypatch, profile):
    monkeypatch.setenv("APP_AUDIT_LOG_DIR", str(tmp_path))
    if profile is None:
        monkeypatch.delenv("MCP_TOOL_PROFILE", raising=False)
    else:
        monkeypatch.setenv("MCP_TOOL_PROFILE", profile)
    return Settings(_env_file=None)


def test_the_server_refuses_to_start_on_an_unknown_profile(tmp_path, monkeypatch, caplog):
    with caplog.at_level("CRITICAL"), pytest.raises(ValidationError) as e:
        _settings(tmp_path, monkeypatch, "reed-only")
    assert "reed-only" in str(e.value) and "read-only" in str(e.value)
    assert any("mcp_tool_profile_unknown" in r.getMessage() for r in caplog.records)


def test_a_known_profile_starts_and_unset_means_the_default(tmp_path, monkeypatch):
    assert _settings(tmp_path, monkeypatch, "read-only").MCP_TOOL_PROFILE == "read-only"
    assert _settings(tmp_path, monkeypatch, None).MCP_TOOL_PROFILE == DEFAULT_MCP_TOOL_PROFILE
    assert _settings(tmp_path, monkeypatch, "  curator ").MCP_TOOL_PROFILE == "curator"


@pytest.mark.parametrize("breakage", ["missing", "malformed", "invalid"])
def test_a_broken_profile_file_is_logged_critical_and_stops_startup(
    tmp_path, monkeypatch, caplog, breakage
):
    path = tmp_path / "profiles.yaml"
    if breakage == "malformed":
        path.write_text("floor: [a\nprofiles: {")
    elif breakage == "invalid":
        path.write_text("floor: []\nprofiles: {}\n")
    monkeypatch.setattr(profiles, "DEFAULT_PROFILES_PATH", path)
    profiles._load_default.cache_clear()
    try:
        with caplog.at_level("CRITICAL"), pytest.raises(Exception):
            _settings(tmp_path, monkeypatch, None)
    finally:
        profiles._load_default.cache_clear()
    assert any("MCP tool profile definitions are unusable" in r.getMessage()
               for r in caplog.records if r.levelname == "CRITICAL")


# ---------------------------------------------------------------- tools/list


@pytest.fixture
def verified_admin(monkeypatch):
    """A forwarded token for SUE, who holds the admin level on every feature."""
    async def _levels(email, groups, request, user_username=None):
        return {name: FeatureAccessLevel.ADMIN for name in get_feature_config()}

    monkeypatch.setattr(tool_caller, "resolve_effective_permissions", _levels)
    monkeypatch.setattr(mcp_routes, "get_obo_workspace_client", lambda *a, **k: object())


def test_listing_with_the_default_setting_keeps_every_tool(
    registered, verified_admin, tmp_path, monkeypatch
):
    """The default profile keeps today's exposure (a token with every scope sees all)."""
    unset = _settings(tmp_path, monkeypatch, None)
    assert _listed(_handler(headers=FORWARDED, settings=unset)) == registered
    assert _listed(_handler("full", headers=FORWARDED)) == registered


@pytest.mark.parametrize("settings", [
    SimpleNamespace(),                          # no MCP_TOOL_PROFILE at all
    SimpleNamespace(MCP_TOOL_PROFILE=None),
    SimpleNamespace(MCP_TOOL_PROFILE=True),
    MagicMock(),                                # a bare mock has no string profile
])
def test_a_handler_without_a_profile_name_fails_closed_instead_of_serving_full(settings):
    with pytest.raises(McpToolProfileConfigError) as e:
        _handler(settings=settings)
    assert e.value.code == "mcp_tool_profiles_invalid"
    assert e.value.params["where"] == "MCP_TOOL_PROFILE"


@pytest.mark.parametrize("profile", ["read-only", "curator", "full"])
def test_listing_is_the_profile_for_a_token_with_every_scope(profile, verified_admin):
    listed = _listed(_handler(profile, headers=FORWARDED))
    assert listed == _profile(profile)


def test_the_floor_is_listed_even_for_the_smallest_token_scopes():
    # No scope is needed for app state and the handbook; global search needs search:read.
    listed = _listed(_handler("read-only", scopes=["search:read"]))
    assert {"get_app_state", "search_ontos_handbook", "global_search"} <= listed


def test_a_profile_never_adds_a_tool_the_token_scopes_deny():
    listed = _listed(_handler("full", scopes=["domains:read"]))
    assert "get_domain" in listed and "search_domains" in listed
    assert "create_domain" not in listed and "get_team" not in listed


def test_scopes_still_narrow_inside_the_profile():
    profile = _profile("curator")
    listed = _listed(_handler("curator", scopes=["tags:read", "tags:write"]))
    assert "create_tag" in listed and "delete_tag" not in listed
    assert listed <= profile
    assert "create_domain" not in listed


def test_an_unknown_profile_on_a_handler_fails_closed():
    with pytest.raises(McpToolProfileUnknownError):
        _handler("nope")


# ---------------------------------------------------------------- tools/call


def test_a_tool_outside_the_profile_is_refused_with_a_code_and_audited():
    audit = MagicMock()
    handler = _handler("read-only", audit=audit)
    with pytest.raises(MCPError) as e:
        _call(handler, "delete_domain")
    assert e.value.code == MCP_TOOL_NOT_IN_PROFILE
    assert e.value.data == {
        "code": "mcp_tool_not_in_profile", "tool_name": "delete_domain", "profile": "read-only",
    }
    actions = [c.kwargs["action"] for c in audit.log_action.call_args_list]
    assert actions == ["PROFILE_VIOLATION"]
    assert audit.log_action.call_args.kwargs["success"] is False


def test_the_profile_check_comes_before_the_identity_check():
    """A forwarded token that cannot be verified still gets PROFILE_VIOLATION for a tool
    outside the profile, not IDENTITY_REJECTED."""
    audit = MagicMock()
    handler = _handler("read-only", headers=FORWARDED, audit=audit)
    handler._request.app.state.users_manager.get_current_user.side_effect = RuntimeError("nope")
    response = _run(handler.handle(JSONRPCRequest(
        id=1, method="tools/call", params={"name": "delete_domain", "arguments": {}},
    )))
    assert response.error.code == MCP_TOOL_NOT_IN_PROFILE
    actions = [c.kwargs["action"] for c in audit.log_action.call_args_list]
    assert actions == ["PROFILE_VIOLATION"]


def test_a_profile_violation_by_a_forwarded_user_does_not_name_the_token_creator():
    """The profile check runs before the identity is verified, so the row's username is
    the token's creator; the forwarded email is in the details, marked unverified."""
    audit = MagicMock()
    headers = {**FORWARDED, "X-Forwarded-Email": "sue@example.com"}
    handler = _handler("read-only", headers=headers, audit=audit)
    response = _run(handler.handle(JSONRPCRequest(
        id=1, method="tools/call", params={"name": "delete_domain", "arguments": {}},
    )))
    assert response.error.code == MCP_TOOL_NOT_IN_PROFILE
    kwargs = audit.log_action.call_args.kwargs
    assert kwargs["action"] == "PROFILE_VIOLATION"
    assert kwargs["details"]["forwarded_user_unverified"] == "sue@example.com"
    assert kwargs["username"] == "a@x"   # the token's creator, not a verified user


def test_a_profile_violation_on_the_keyless_path_records_the_verified_user():
    """resolve_mcp_principal verified the forwarded user before the handler was built, so
    the row names that user as verified, not as ``forwarded_user_unverified``."""
    audit = MagicMock()
    headers = {**FORWARDED, "X-Forwarded-Email": "sue@example.com"}
    handler = _handler("read-only", headers=headers, audit=audit)
    handler._request.state.mcp_verified_user = SUE
    with pytest.raises(MCPError):
        _call(handler, "delete_domain")
    details = audit.log_action.call_args.kwargs["details"]
    assert details["forwarded_user"] == (SUE.email or SUE.username)
    assert "forwarded_user_unverified" not in details


def test_a_profile_violation_without_a_forwarded_token_has_no_forwarded_user():
    audit = MagicMock()
    handler = _handler("read-only", headers={"X-Forwarded-Email": "sue@example.com"}, audit=audit)
    with pytest.raises(MCPError):
        _call(handler, "delete_domain")
    assert "forwarded_user_unverified" not in audit.log_action.call_args.kwargs["details"]


def test_a_tool_inside_the_profile_still_runs():
    handler = _handler("read-only")

    async def _fake(ctx, **kwargs):
        from src.tools.base import ToolResult
        return ToolResult(success=True, data={"ran": True})

    handler._tool_registry.get("get_app_state").execute = _fake
    out = _call(handler, "get_app_state")
    assert out["isError"] is False


def test_an_unregistered_tool_is_still_not_found():
    with pytest.raises(MCPError) as e:
        _call(_handler("read-only"), "no_such_tool")
    assert e.value.code == mcp_routes.JSONRPC_METHOD_NOT_FOUND


def test_the_scope_check_still_applies_inside_the_profile():
    handler = _handler("full", scopes=["domains:read"])
    with pytest.raises(MCPError) as e:
        _call(handler, "create_domain")
    assert e.value.code == mcp_routes.MCP_AUTH_MISSING_SCOPE


def test_the_role_check_still_applies_inside_the_profile(monkeypatch):
    """create_domain is in curator and the token allows it; a Read-only role does not."""
    async def _levels(email, groups, request, user_username=None):
        return {"data-domains": FeatureAccessLevel.READ_ONLY}

    monkeypatch.setattr(tool_caller, "resolve_effective_permissions", _levels)
    monkeypatch.setattr(mcp_routes, "get_obo_workspace_client", lambda *a, **k: object())
    assert "create_domain" in _profile("curator")
    handler = _handler("curator", headers=FORWARDED)
    assert "create_domain" in _listed(handler)
    out = _call(handler, "create_domain")
    assert out["isError"] is True
    assert out["structuredContent"]["error_code"] == "tool_not_permitted"


def test_a_role_that_allows_a_tool_does_not_bring_it_into_the_profile(monkeypatch):
    async def _levels(email, groups, request, user_username=None):
        return {"data-domains": FeatureAccessLevel.ADMIN}

    monkeypatch.setattr(tool_caller, "resolve_effective_permissions", _levels)
    monkeypatch.setattr(mcp_routes, "get_obo_workspace_client", lambda *a, **k: object())
    handler = _handler("curator", headers=FORWARDED)
    with pytest.raises(MCPError) as e:
        _call(handler, "delete_domain")
    assert e.value.code == MCP_TOOL_NOT_IN_PROFILE


def test_the_module_reads_the_definitions_from_one_file():
    assert profiles.DEFAULT_PROFILES_PATH.name == "mcp_tool_profiles.yaml"
    assert profiles.DEFAULT_PROFILES_PATH.exists()
