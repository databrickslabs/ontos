"""MCP ``tools/list`` offers a caller the tools it may run, and no others (#2205).

Every registered tool is compared with ``check_tool_permission``, the check
``tools/call`` applies, so a tool added later is covered without a new test.
"""
import asyncio
import logging
from types import SimpleNamespace

import pytest

from src.common.features import FeatureAccessLevel, get_feature_config
from src.routes.mcp_routes import MCPHandler
from src.tools.base import (
    ANY_CALLER,
    BaseTool,
    ToolCaller,
    ToolContext,
    ToolResult,
    check_tool_permission,
)
from src.tools.caller import MCP_FORWARDED_TOKEN_AUTH_PATH, mcp_api_key_caller, scope_allows
from src.tools.registry import create_default_registry

REGISTRY = create_default_registry()

# It refuses a caller with no one to resolve for, beyond its declared level (#2171).
STRICTER_THAN_DECLARED = {"resolve_authority"}


def _user(level: FeatureAccessLevel) -> ToolCaller:
    return ToolCaller(
        email="user@example.com",
        auth_path=MCP_FORWARDED_TOKEN_AUTH_PATH,
        permissions=dict.fromkeys(get_feature_config(), level),
    )


def _keyless(scopes=("*",)) -> ToolCaller:
    return mcp_api_key_caller(SimpleNamespace(scopes=list(scopes)))


def _listed(caller: ToolCaller, scopes=("*",), registry=REGISTRY) -> set[str]:
    """The tool names the real ``tools/list`` handler answers this caller with."""
    handler = MCPHandler.__new__(MCPHandler)
    handler._tool_registry = registry
    handler._token_info = SimpleNamespace(scopes=list(scopes))
    handler._caller = caller
    return {t["name"] for t in asyncio.run(handler._handle_tools_list({}))["tools"]}


def _runnable(caller: ToolCaller, scopes=("*",)) -> set[str]:
    """The tools ``tools/call`` would let this caller run."""
    ctx = ToolContext(db=None, settings=None, caller=caller)
    return {
        t.name for t in REGISTRY.list_tools()
        if scope_allows(t.required_scope, t.alternative_scopes, scopes)
        and check_tool_permission(t, ctx) is None
    }


@pytest.mark.parametrize(
    "caller",
    [_user(FeatureAccessLevel.READ_ONLY), _user(FeatureAccessLevel.ADMIN), _user(FeatureAccessLevel.NONE)],
    ids=["read-only", "admin", "no-levels"],
)
def test_a_user_is_offered_exactly_the_tools_they_may_run(caller):
    assert _listed(caller) == _runnable(caller)


@pytest.mark.parametrize("scopes", [("*",), ("data-products:*",), ("search:read",)])
def test_a_keyless_key_is_offered_exactly_the_tools_it_may_run(scopes):
    caller = _keyless(scopes)
    assert _listed(caller, scopes) == _runnable(caller, scopes) - STRICTER_THAN_DECLARED


def test_a_keyless_star_key_is_offered_reads_but_no_writes_or_user_tools():
    listed = _listed(_keyless())
    assert {"search_domains", "get_data_product", "get_concept_hierarchy"} <= listed
    assert not {"delete_data_product", "compute_dna_coefficient", "resolve_authority"} & listed
    assert not {t.name for t in REGISTRY.list_tools() if t.requires_user_identity} & listed


def test_an_admin_with_a_star_token_is_offered_every_tool():
    assert _listed(_user(FeatureAccessLevel.ADMIN)) == set(REGISTRY.list_tool_names())


def test_permissions_never_widen_what_the_token_scopes_allow():
    listed = _listed(_user(FeatureAccessLevel.ADMIN), ("domains:read",))
    assert "search_domains" in listed
    assert not {"delete_data_product", "search_data_products"} & listed


class _Tool(BaseTool):
    name = "probe"

    async def execute(self, ctx, **kwargs):
        return ToolResult(success=True)


def test_a_tool_that_declares_no_permission_is_not_offered():
    assert _Tool().listed_for(_user(FeatureAccessLevel.ADMIN)) is False


def test_an_any_caller_tool_that_needs_a_user_is_offered_to_users_only():
    tool = _Tool()
    tool.required_permission = ANY_CALLER
    assert tool.listed_for(None) is True
    tool.requires_user_identity = True
    assert tool.listed_for(_user(FeatureAccessLevel.NONE)) is True
    assert tool.listed_for(_keyless()) is False
    assert tool.listed_for(None) is False


def test_listing_logs_no_refusals_but_a_refused_call_does(caplog):
    caller = _keyless()
    with caplog.at_level(logging.WARNING, logger="src.tools.base"):
        _listed(caller)
        assert not caplog.records
        check_tool_permission(
            REGISTRY.get("delete_data_product"), ToolContext(db=None, settings=None, caller=caller)
        )
        assert "refused" in caplog.text
