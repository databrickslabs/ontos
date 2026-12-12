"""The embedder calls the workspace serving endpoints even when the chat model's
LLM_BASE_URL points elsewhere (#1096 review)."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.common import llm_client
from src.common.search_embeddings import DatabricksEmbedder


def test_embeddings_use_the_serving_endpoints_not_the_chat_base_url(monkeypatch):
    captured = {}

    def fake_create(settings, *, user_token=None, base_url=None):
        captured["base_url"] = base_url
        return MagicMock()

    monkeypatch.setattr(llm_client, "create_openai_client", fake_create)
    monkeypatch.setattr(llm_client, "_workspace_url", lambda settings: "https://ws.example.com")
    settings = SimpleNamespace(
        LLM_BASE_URL="https://gateway.example.com/unity", LLM_ENDPOINT="chat-model")

    embedder = DatabricksEmbedder(settings, "databricks-gte-large-en", 1024)
    embedder._get_client()

    assert captured["base_url"] == "https://ws.example.com/serving-endpoints"


def test_an_unresolvable_workspace_fails_loudly(monkeypatch):
    import pytest

    monkeypatch.setattr(llm_client, "_workspace_url", lambda settings: None)
    embedder = DatabricksEmbedder(SimpleNamespace(), "databricks-gte-large-en", 1024)
    with pytest.raises(RuntimeError, match="workspace host"):
        embedder._get_client()
