"""MCP search tools: clarification is opt-in per call and additive (#2188)."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import src.routes.mcp_routes as mcp_routes
import src.tools.caller as tool_caller
from src.common.features import FeatureAccessLevel
from src.models.ontology import ConceptSearchResult, OntologyConcept
from src.models.users import UserInfo
from src.routes.mcp_routes import MCPHandler

SUE = UserInfo(email="sue@example.com", username="sue@example.com", user="Sue", ip=None,
               groups=["g"])
FIN, MKT = "urn:fin#Revenue", "urn:mkt#Revenue"


def _result(iri, collection, comment):
    return ConceptSearchResult(
        concept=OntologyConcept(iri=iri, label="Revenue", comment=comment,
                                concept_type="concept", source_context=collection),
        relevance_score=38.0, match_type="label",
    )


class _Semantic:
    def search_ontology_concepts(self, term, limit=50):
        return [_result(FIN, "finance", "Income from sales"),
                _result(MKT, "marketing", "Signed deals")]


@pytest.fixture
def handler(monkeypatch):
    async def _levels(email, groups, request, user_username=None):
        return {"semantic-models": FeatureAccessLevel.READ_ONLY}

    monkeypatch.setattr(tool_caller, "resolve_effective_permissions", _levels)
    monkeypatch.setattr(mcp_routes, "get_obo_workspace_client", lambda *a, **k: object())
    users_manager = MagicMock()
    users_manager.get_current_user.return_value = SUE
    app = SimpleNamespace(state=SimpleNamespace(
        workspace_client=object(), users_manager=users_manager,
        semantic_models_manager=_Semantic()))
    request = SimpleNamespace(headers={"x-forwarded-access-token": "t"}, app=app,
                              state=SimpleNamespace(), client=SimpleNamespace(host="127.0.0.1"))
    return MCPHandler(
        db=None, settings=MagicMock(),
        token_info=SimpleNamespace(id="t1", name="tok", created_by="a@x", scopes=["*"]),
        request=request, audit_manager=MagicMock(), session_id="s1",
    )


def _call(handler, **arguments):
    result = asyncio.run(handler._handle_tools_call(
        {"name": "search_glossary_terms", "arguments": {"term": "revenue", **arguments}}))
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


def test_mcp_search_does_not_ask_unless_the_client_opts_in(handler):
    data = _call(handler)
    assert "needs_clarification" not in data and "clarification" not in data
    assert [t["iri"] for t in data["terms"]] == [FIN, MKT]


@pytest.mark.parametrize("flag", ["false", "False", "0", "", "no", 0, None])
def test_a_false_string_flag_does_not_opt_in(handler, flag):
    data = _call(handler, allow_clarification=flag)
    assert "needs_clarification" not in data and "clarification" not in data


def test_a_true_string_flag_opts_in(handler):
    assert _call(handler, allow_clarification="true")["needs_clarification"] is True


def test_an_opted_in_client_gets_options_and_still_the_results(handler):
    data = _call(handler, allow_clarification=True)
    assert data["needs_clarification"] is True
    options = data["clarification"]["options"]
    assert 2 <= len(options) <= 5
    fields = {"id", "label", "context", "definition", "reworded_query", "follow_up"}
    assert fields <= set(options[0])
    assert data["clarification"]["message"]
    assert [t["iri"] for t in data["terms"]] == [FIN, MKT]  # clients that ignore the field


def test_the_follow_up_call_continues_with_the_chosen_option(handler):
    ask = _call(handler, allow_clarification=True)
    follow_up = ask["clarification"]["options"][1]["follow_up"]
    assert follow_up["tool"] == "search_glossary_terms"
    data = _call(handler, **follow_up["arguments"])
    assert [t["iri"] for t in data["terms"]] == [MKT]
    assert data["clarification_applied"] == {"choice": MKT}
    assert "needs_clarification" not in data


def test_the_mcp_tool_list_documents_the_new_arguments(handler):
    tools = asyncio.run(handler._handle_tools_list({}))["tools"]
    for name in ("search_glossary_terms", "global_search"):
        tool = next(t for t in tools if t["name"] == name)
        new = {"allow_clarification", "clarification_choice"}
        assert new <= set(tool["inputSchema"]["properties"])
        assert not new & set(tool["inputSchema"]["required"])
