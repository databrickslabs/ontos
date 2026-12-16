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


def _settings(host: str, **extra):
    base = dict(
        DATABRICKS_HOST=host, DATABRICKS_TOKEN="dapi-test", DATABRICKS_CONFIG_PROFILE=None,
        LLM_BASE_URL=None, LLM_ENDPOINT=None,
    )
    base.update(extra)
    return SimpleNamespace(**base)


def test_the_real_client_factory_builds_the_serving_endpoints_client():
    """No mock of create_openai_client: the explicit base_url path must not touch the
    LLM target (it raised UnboundLocalError before, #1096 review of 15 Dec)."""
    embedder = DatabricksEmbedder(
        _settings("ws.example.com", LLM_ENDPOINT="system.ai.chat",
                  LLM_BASE_URL="https://gateway.example.com/unity"),
        "databricks-gte-large-en", 1024,
    )
    client = embedder._get_client()
    assert str(client.base_url).rstrip("/") == "https://ws.example.com/serving-endpoints"


def test_explicit_base_url_must_not_be_empty():
    import pytest

    with pytest.raises(RuntimeError, match="base_url"):
        llm_client.create_openai_client(_settings("ws.example.com"), base_url="")


def test_embed_calls_the_endpoint_through_the_real_client():
    """End to end over HTTP: real create_openai_client, real OpenAI client, a local stub."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server API
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.update(path=self.path, auth=self.headers.get("Authorization"), body=body)
            data = [{"object": "embedding", "index": i, "embedding": [0.5, 0.25, float(i)]}
                    for i in range(len(body["input"]))]
            out = json.dumps({"object": "list", "data": data, "model": body["model"],
                              "usage": {"prompt_tokens": 3, "total_tokens": 3}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        embedder = DatabricksEmbedder(
            _settings(f"http://127.0.0.1:{server.server_port}"), "databricks-gte-large-en", 3,
        )
        vectors = embedder.embed(["client churn", "revenue"])
    finally:
        server.shutdown()
        server.server_close()

    assert vectors == [[0.5, 0.25, 0.0], [0.5, 0.25, 1.0]]
    assert seen["path"] == "/serving-endpoints/embeddings"
    assert seen["auth"] == "Bearer dapi-test"
    assert seen["body"]["model"] == "databricks-gte-large-en"
    assert embedder.stats.snapshot()["tokens"] == 3
