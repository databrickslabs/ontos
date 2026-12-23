"""POST /api/llm-search/chat asks which reading is meant for an ambiguous term (#2188).

A scripted LLM searches the glossary for "revenue", which two collections define.
A client that sends ``allow_clarification=true`` gets a clarification with the options;
without it, or with the admin setting off, the model answers as before; replying with
an option continues with it.
"""
import json
import uuid
from types import SimpleNamespace

import pytest

from src.app import app
from src.common import config as config_module
from src.common.authorization import get_user_details_from_sdk
from src.controller.llm_search_manager import LLMSearchManager
from src.db_models.settings import AppRoleDb
from src.models.ontology import ConceptSearchResult, OntologyConcept
from src.models.users import UserInfo

FIN, MKT = 'urn:fin#Revenue', 'urn:mkt#Revenue'


def _concept(iri, collection, comment):
    return ConceptSearchResult(
        concept=OntologyConcept(iri=iri, label='Revenue', comment=comment,
                                concept_type='concept', source_context=collection),
        relevance_score=38.0, match_type='label',
    )


class _Semantic:
    def search_ontology_concepts(self, term, limit=50):
        return [_concept(FIN, 'finance', 'Income from sales'),
                _concept(MKT, 'marketing', 'Signed deals')]


class _ScriptedLLM:
    def __init__(self, script):
        self._script = list(script)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._script.pop(0)


def _msg(content=None, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=content, tool_calls=tool_calls))])


def _search():
    call = SimpleNamespace(id='call-1', function=SimpleNamespace(
        name='search_glossary_terms', arguments=json.dumps({'term': 'revenue'})))
    return _msg(tool_calls=[call])


@pytest.fixture
def chat(client, db_session, test_settings, monkeypatch):
    test_settings.LLM_ENABLED = True
    test_settings.LLM_ENDPOINT = 'test-endpoint'
    test_settings.LLM_SYSTEM_PROMPT = None
    monkeypatch.setattr(config_module, 'get_settings', lambda: test_settings)
    group = f'clarify-{uuid.uuid4().hex[:6]}'
    db_session.add(AppRoleDb(
        id=str(uuid.uuid4()), name=f'Clarify {group}', description='test role',
        feature_permissions=json.dumps({'semantic-models': 'Read-only'}),
        assigned_groups=json.dumps([group]), home_sections='[]',
        approval_privileges='{}', is_admin=False,
    ))
    db_session.commit()
    user = UserInfo(email=f'{group}@example.com', username=group, user=group,
                    ip='127.0.0.1', groups=[group])

    async def _user():
        return user

    app.dependency_overrides[get_user_details_from_sdk] = _user
    had = hasattr(app.state, 'semantic_models_manager')
    previous = getattr(app.state, 'semantic_models_manager', None)
    app.state.semantic_models_manager = _Semantic()

    def _post(script, **body):
        llm = _ScriptedLLM(script)
        monkeypatch.setattr(LLMSearchManager, '_get_openai_client',
                            lambda self, user_token=None: llm)
        resp = client.post('/api/llm-search/chat', json={'content': 'What is revenue?', **body})
        assert resp.status_code == 200, resp.text
        return resp.json(), llm

    yield _post
    if had:
        app.state.semantic_models_manager = previous
    else:
        del app.state.semantic_models_manager


def test_an_ambiguous_term_returns_the_options_when_the_client_asks(chat):
    body, llm = chat([_search(), _msg('never sent')], allow_clarification=True)
    clarification = body['message']['clarification']
    assert clarification['code'] == 'ambiguous_term'
    assert [o['id'] for o in clarification['options']] == [FIN, MKT]
    assert body['message']['content'].startswith('"revenue"')
    assert len(llm.calls) == 1


def test_a_client_that_sends_no_flag_gets_the_answer_as_before(chat):
    body, _ = chat([_search(), _msg('Revenue is income.')])
    assert body['message']['content'] == 'Revenue is income.'
    assert body['message']['clarification'] is None


def test_the_admin_setting_off_ignores_a_true_flag(chat, test_settings):
    test_settings.LLM_CLARIFICATION_ENABLED = False
    body, _ = chat([_search(), _msg('Revenue is income.')], allow_clarification=True)
    assert body['message']['content'] == 'Revenue is income.'
    assert body['message']['clarification'] is None


def test_the_reply_continues_with_the_chosen_option(chat):
    body, llm = chat([_search(), _msg('Income from sales.')],
                     allow_clarification=True, clarification_reply={'option_id': MKT})
    assert body['message']['content'] == 'Income from sales.'
    tool_result = json.loads(llm.calls[1]['messages'][-1]['content'])
    assert [t['iri'] for t in tool_result['terms']] == [MKT]
