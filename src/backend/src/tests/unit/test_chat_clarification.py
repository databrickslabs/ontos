"""Ask Ontos asks which reading is meant for an ambiguous term, then continues (#2188)."""
import json
from types import SimpleNamespace

import pytest

from src.common.features import FeatureAccessLevel
from src.controller.llm_search_manager import LLMSearchManager
from src.models.llm_search import ChatMessageCreate
from src.models.ontology import ConceptSearchResult, OntologyConcept
from src.tools.base import ToolCaller

FIN = "urn:fin#Revenue"
MKT = "urn:mkt#Revenue"


def _concept(iri, collection, comment):
    return ConceptSearchResult(
        concept=OntologyConcept(iri=iri, label="Revenue", comment=comment,
                                concept_type="concept", source_context=collection),
        relevance_score=38.0, match_type="label",
    )


class _Semantic:
    def __init__(self, results):
        self._results = results

    def search_ontology_concepts(self, term, limit=50):
        return list(self._results)


class _ScriptedLLM:
    """Replies from a script and records what the manager sent."""

    def __init__(self, script):
        self._script = list(script)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._script.pop(0)


def _answer(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=text, tool_calls=None))])


def _search_call(call_id="c1", term="revenue"):
    call = SimpleNamespace(id=call_id, function=SimpleNamespace(
        name="search_glossary_terms", arguments=json.dumps({"term": term})))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=None, tool_calls=[call]))])


CALLER = ToolCaller(
    email="u@example.com", auth_path="ask_ontos",
    permissions={"semantic-models": FeatureAccessLevel.READ_ONLY},
)


def _manager(db_session, monkeypatch, llm, results, clarification_enabled=True):
    settings = SimpleNamespace(
        LLM_ENABLED=True, LLM_ENDPOINT="e", LLM_SYSTEM_PROMPT=None,
        LLM_CLARIFICATION_ENABLED=clarification_enabled,
    )
    manager = LLMSearchManager(
        db=db_session, settings=settings,
        semantic_models_manager=_Semantic(results),
    )
    monkeypatch.setattr(manager, "_get_openai_client", lambda user_token=None: llm)
    return manager


TWO = [_concept(FIN, "finance", "Income from sales"), _concept(MKT, "marketing", "Signed deals")]


@pytest.mark.asyncio
async def test_an_ambiguous_term_ends_the_turn_with_options_and_no_guess(db_session, monkeypatch):
    llm = _ScriptedLLM([_search_call(), _answer("A guess I must never send")])
    manager = _manager(db_session, monkeypatch, llm, TWO)

    response = await manager.chat(
        "What is revenue?", "u@example.com", caller=CALLER, allow_clarification=True
    )

    clarification = response.message.clarification
    assert clarification is not None and clarification.code == "ambiguous_term"
    assert clarification.params == {"term": "revenue"}
    assert [o.id for o in clarification.options] == [FIN, MKT]
    assert clarification.options[1].reworded_query == "What is revenue? (Revenue, marketing)"
    assert clarification.reply_field == "clarification_reply"
    assert "guess" not in response.message.content
    assert "1. Revenue (finance)" in response.message.content  # usable without the options UI
    assert len(llm.calls) == 1  # the model was not asked for an answer
    # The model never saw the clarification arguments in the tool schemas.
    for tool in llm.calls[0]["tools"]:
        assert "allow_clarification" not in tool["function"]["parameters"]["properties"]
    stored = manager._session_store.get(db_session, response.session_id)
    assert stored.messages[-1].content == response.message.content


@pytest.mark.asyncio
async def test_a_clarification_stops_the_rest_of_the_batch(db_session, monkeypatch):
    """A write after the ambiguous search in one batch is not run, but answered."""
    search = SimpleNamespace(id="c1", function=SimpleNamespace(
        name="search_glossary_terms", arguments=json.dumps({"term": "revenue"})))
    write = SimpleNamespace(id="c2", function=SimpleNamespace(
        name="create_domain", arguments=json.dumps({"name": "Revenue"})))
    batch = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=None, tool_calls=[search, write]))])
    llm = _ScriptedLLM([batch, _answer("unused")])
    manager = _manager(db_session, monkeypatch, llm, TWO)
    executed = []
    real_execute = manager._tool_registry.execute

    async def _spy(name, ctx, args):
        executed.append(name)
        return await real_execute(name, ctx, args)

    monkeypatch.setattr(manager._tool_registry, "execute", _spy)

    response = await manager.chat(
        "Create a revenue domain", "u@example.com", caller=CALLER, allow_clarification=True
    )

    assert response.message.clarification is not None
    assert executed == ["search_glossary_terms"]
    stored = manager._session_store.get(db_session, response.session_id)
    tool_results = {m.tool_call_id: m for m in stored.messages if m.tool_call_id}
    assert set(tool_results) == {"c1", "c2"}
    assert json.loads(tool_results["c2"].content)["skipped"] is True


@pytest.mark.asyncio
async def test_the_flag_off_answers_as_before(db_session, monkeypatch):
    llm = _ScriptedLLM([_search_call(), _answer("Revenue is income.")])
    manager = _manager(db_session, monkeypatch, llm, TWO)

    response = await manager.chat(
        "What is revenue?", "u@example.com", caller=CALLER, allow_clarification=False
    )

    assert response.message.content == "Revenue is income."
    assert response.message.clarification is None
    tool_result = json.loads(llm.calls[1]["messages"][-1]["content"])
    assert "needs_clarification" not in tool_result and "alternatives" not in tool_result


@pytest.mark.asyncio
async def test_an_unambiguous_term_answers_as_before(db_session, monkeypatch):
    llm = _ScriptedLLM([_search_call(), _answer("Revenue is income.")])
    manager = _manager(db_session, monkeypatch, llm, TWO[:1])

    response = await manager.chat(
        "What is revenue?", "u@example.com", caller=CALLER, allow_clarification=True
    )

    assert response.message.content == "Revenue is income."
    assert response.message.clarification is None


@pytest.mark.asyncio
async def test_the_reply_continues_with_the_chosen_option(db_session, monkeypatch):
    llm = _ScriptedLLM([_search_call(), _answer("Revenue is income from sales.")])
    manager = _manager(db_session, monkeypatch, llm, TWO)

    response = await manager.chat(
        "What is revenue? (Revenue, finance)", "u@example.com", caller=CALLER,
        allow_clarification=True, clarification_choice=FIN,
    )

    assert response.message.content == "Revenue is income from sales."
    assert response.message.clarification is None
    tool_result = json.loads(llm.calls[1]["messages"][-1]["content"])
    assert [t["iri"] for t in tool_result["terms"]] == [FIN]
    assert tool_result["clarification_applied"] == {"choice": FIN}
    assert "Clarification already answered" in llm.calls[0]["messages"][0]["content"]


@pytest.mark.asyncio
async def test_a_second_ambiguity_lists_the_alternatives_and_never_asks(
    db_session, monkeypatch
):
    llm = _ScriptedLLM([_search_call(), _answer("Best match, alternatives: marketing.")])
    manager = _manager(db_session, monkeypatch, llm, TWO)

    # The reply names an option the next search can't narrow to: still ambiguous.
    response = await manager.chat(
        "What is revenue? (Cost, finance)", "u@example.com", caller=CALLER,
        allow_clarification=True, clarification_choice="urn:fin#Cost",
    )

    assert response.message.clarification is None
    assert response.message.content.startswith("Best match")
    tool_result = json.loads(llm.calls[1]["messages"][-1]["content"])
    assert "needs_clarification" not in tool_result
    assert [a["id"] for a in tool_result["alternatives"]] == [FIN, MKT]


@pytest.mark.asyncio
async def test_a_new_question_after_a_clarification_may_ask_again(db_session, monkeypatch):
    llm = _ScriptedLLM([_search_call(), _answer("unused")])
    manager = _manager(db_session, monkeypatch, llm, TWO)

    response = await manager.chat(
        "And what is revenue now?", "u@example.com", caller=CALLER, allow_clarification=True
    )

    assert response.message.clarification is not None


# --- the request flag and the admin setting ----------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("request_flag, setting, asks", [
    (None, True, False),    # a client that doesn't send the flag: as before
    (False, True, False),
    (True, True, True),
    (True, False, False),   # an admin turned it off: a true request is ignored
    (False, False, False),
])
async def test_the_chat_asks_only_when_the_request_and_the_setting_allow_it(
    db_session, monkeypatch, request_flag, setting, asks
):
    llm = _ScriptedLLM([_search_call(), _answer("Revenue is income.")])
    manager = _manager(db_session, monkeypatch, llm, TWO, clarification_enabled=setting)
    kwargs = {} if request_flag is None else {"allow_clarification": request_flag}

    response = await manager.chat("What is revenue?", "u@example.com", caller=CALLER, **kwargs)

    assert (response.message.clarification is not None) is asks
    if not asks:
        assert response.message.content == "Revenue is income."
        tool_result = json.loads(llm.calls[1]["messages"][-1]["content"])
        assert "needs_clarification" not in tool_result and "alternatives" not in tool_result
        assert [t["iri"] for t in tool_result["terms"]] == [FIN, MKT]


@pytest.mark.asyncio
async def test_a_reply_is_ignored_when_the_setting_is_off(db_session, monkeypatch):
    llm = _ScriptedLLM([_search_call(), _answer("Revenue is income.")])
    manager = _manager(db_session, monkeypatch, llm, TWO, clarification_enabled=False)

    await manager.chat(
        "What is revenue? (Revenue, finance)", "u@example.com", caller=CALLER,
        allow_clarification=True, clarification_choice=FIN,
    )

    tool_result = json.loads(llm.calls[1]["messages"][-1]["content"])
    assert [t["iri"] for t in tool_result["terms"]] == [FIN, MKT]
    assert "clarification_applied" not in tool_result
    assert "Clarification already answered" not in llm.calls[0]["messages"][0]["content"]


def test_the_api_does_not_ask_unless_the_client_sends_the_flag():
    request = ChatMessageCreate(content="What is revenue?")
    assert request.allow_clarification is False and request.clarification_reply is None
    reply = ChatMessageCreate(content="x", allow_clarification=True,
                              clarification_reply={"option_id": FIN})
    assert reply.allow_clarification is True and reply.clarification_reply.option_id == FIN
