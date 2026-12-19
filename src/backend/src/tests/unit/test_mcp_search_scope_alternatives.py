"""search:read also unlocks the search_* tools of the searchable features (#1871).

Only the read search tools accept it. get_*, write tools and the tools of features
search:read doesn't grant (teams, projects) keep their own scope.
"""
import pytest

from src.tools.caller import scope_allows
from src.tools.data_contracts import SearchDataContractsTool
from src.tools.data_products import SearchDataProductsTool
from src.tools.domains import SearchDomainsTool
from src.tools.semantic_models import SearchGlossaryTermsTool
from src.tools.tags import SearchTagsTool
from src.tools.teams import SearchTeamsTool
from src.tools.projects import SearchProjectsTool


SEARCH_TOOLS = [
    SearchDataProductsTool, SearchDataContractsTool, SearchDomainsTool,
    SearchGlossaryTermsTool, SearchTagsTool,
]


@pytest.mark.parametrize("tool_cls", SEARCH_TOOLS, ids=lambda c: c.name)
def test_search_read_unlocks_the_searchable_search_tools(tool_cls):
    assert "search:read" in tool_cls.alternative_scopes
    assert scope_allows(tool_cls.required_scope, tool_cls.alternative_scopes, ["search:read"])


@pytest.mark.parametrize("tool_cls", SEARCH_TOOLS, ids=lambda c: c.name)
def test_the_tools_own_scope_still_works(tool_cls):
    assert scope_allows(tool_cls.required_scope, tool_cls.alternative_scopes,
                        [tool_cls.required_scope])


def test_search_read_does_not_unlock_teams_or_projects():
    for tool_cls in (SearchTeamsTool, SearchProjectsTool):
        assert not scope_allows(tool_cls.required_scope, tool_cls.alternative_scopes,
                                ["search:read"])


def test_search_read_does_not_unlock_a_get_or_write_tool():
    # Tools that aren't search_* keep their scope: search:read gives them nothing.
    assert not scope_allows("data-products:read", (), ["search:read"])
    assert not scope_allows("data-products:write", (), ["search:read"])
    assert not scope_allows("contracts:write", (), ["search:read"])


def test_wildcards_still_allow_everything():
    assert scope_allows("contracts:read", ("search:read",), ["*"])
    assert scope_allows("contracts:read", (), ["contracts:*"])
