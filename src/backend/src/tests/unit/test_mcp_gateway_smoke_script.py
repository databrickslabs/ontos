"""Tests for src/scripts/mcp_gateway_smoke.py, with the HTTP layer mocked."""

import http.client
import importlib.util
import io
import json
import subprocess
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "mcp_gateway_smoke.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("mcp_gateway_smoke", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


smoke = _load_script()
URL = "https://app.example.com/mcp"


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.status = status
        self.headers = headers or {}
        self._raw = body if isinstance(body, bytes) else body.encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _rpc(result=None, error=None):
    body = {"jsonrpc": "2.0", "id": 1}
    body.update({"error": error} if error else {"result": result})
    return json.dumps(body)


def _http_error(status, body=""):
    return urllib.error.HTTPError(URL, status, "err", {}, io.BytesIO(body.encode()))


def _server(monkeypatch, *, tools, read_ok=True, write="scope"):
    """Mock urlopen as an Ontos server.

    ``write``: scope | gateway | http401 | http403 | feature_level | allowed.
    """
    calls = []

    def fake_urlopen(req, timeout=0):
        payload = json.loads(req.data)
        calls.append((payload, dict(req.header_items())))
        method = payload["method"]
        if method == "initialize":
            return FakeResponse(_rpc({"protocolVersion": "2025-06-18"}),
                                headers={"MCP-Session-Id": "sess1"})
        if method == "notifications/initialized":
            return FakeResponse("", status=202)
        if method == "tools/list":
            return FakeResponse(_rpc({"tools": [{"name": n} for n in tools]}))
        name = payload["params"]["name"]
        if name == "search_domains":
            return FakeResponse(_rpc({"content": [], "isError": not read_ok}))
        if write == "scope":
            return FakeResponse(_rpc(error={"code": -32002, "message": "Missing required scope"}))
        if write == "gateway":
            return FakeResponse(_rpc(error={"code": -32003, "message": "blocked"}))
        if write == "http401":
            raise _http_error(401)
        if write == "http403":
            raise _http_error(403)
        if write == "feature_level":
            return FakeResponse(_rpc({"isError": True, "content": [{"type": "text", "text":
                "Not allowed: this tool needs the 'read-write' level."}]}))
        return FakeResponse(_rpc({"content": [], "isError": False}))

    monkeypatch.setattr(smoke.urllib.request, "urlopen", fake_urlopen)
    return calls


def _by_name(results):
    return {name: (passed, detail) for name, passed, detail in results}


def _run(check_write=True):
    return smoke.run_checks(URL, "tok", "search_domains", {"query": "*"}, "create_domain",
                            check_write)


def test_all_checks_pass_for_a_read_scoped_token(monkeypatch):
    calls = _server(monkeypatch, tools=["search_domains", "get_domain"])
    results = _by_name(_run())
    assert all(passed for passed, _ in results.values()), results
    assert "2 tools: get_domain, search_domains" in results["tools/list"][1]
    # The session id from initialize is sent on every later call; the token as a bearer.
    later = [h for p, h in calls if p["method"] != "initialize"]
    assert all(h["Mcp-session-id"] == "sess1" for h in later)
    assert calls[0][1]["Authorization"] == "Bearer tok"


def test_write_scope_refusal_is_recognised(monkeypatch):
    _server(monkeypatch, tools=["search_domains"], write="scope")
    results = _by_name(_run())
    assert results["tools/call create_domain refused"][0] is True


@pytest.mark.parametrize("write", ["http401", "http403", "gateway", "feature_level"])
def test_write_failures_that_are_not_the_scope_ceiling_do_not_pass(monkeypatch, write):
    # An expired token (401), a proxy refusal (403), another JSON-RPC refusal, and Ontos's own
    # feature-level refusal all say nothing about the token's scope ceiling.
    _server(monkeypatch, tools=["search_domains"], write=write)
    results = _by_name(_run())
    assert results["tools/call create_domain refused"][0] is False


def test_write_that_gets_through_fails(monkeypatch):
    _server(monkeypatch, tools=["search_domains", "create_domain"], write="allowed")
    results = _by_name(_run())
    assert results["tools/call create_domain refused"][0] is False
    assert results["tools/list hides write tool create_domain"][0] is False


def test_no_session_sends_no_session_header(monkeypatch):
    calls = _server(monkeypatch, tools=["search_domains"])
    results = smoke.run_checks(URL, "tok", "search_domains", {"query": "*"}, "create_domain",
                               True, None, use_session=False)
    assert all(passed for _, passed, _ in results)
    assert not [h for _, h in calls if "Mcp-session-id" in h]


def test_write_call_uses_empty_arguments(monkeypatch):
    calls = _server(monkeypatch, tools=["search_domains"])
    _run()
    write_call = [p for p, _ in calls if p.get("params", {}).get("name") == "create_domain"]
    assert write_call[0]["params"]["arguments"] == {}


def test_skip_write_check_makes_no_write_call(monkeypatch):
    calls = _server(monkeypatch, tools=["search_domains", "create_domain"])
    results = _by_name(_run(check_write=False))
    assert all(passed for passed, _ in results.values())
    assert not [p for p, _ in calls if p.get("params", {}).get("name") == "create_domain"]


def test_failed_read_call_is_reported(monkeypatch):
    _server(monkeypatch, tools=["search_domains"], read_ok=False)
    assert _by_name(_run())["tools/call search_domains (read-only)"][0] is False


def test_stops_after_a_failed_initialize(monkeypatch):
    def deny(req, timeout=0):
        raise _http_error(401, "no")

    monkeypatch.setattr(smoke.urllib.request, "urlopen", deny)
    results = _run()
    assert [(n, p) for n, p, _ in results] == [("initialize", False)]


def test_sse_body_is_parsed():
    msg = '{"jsonrpc":"2.0","id":1,"result":{"a":1}}'
    body = f"event: open\ndata: {{}}\n\nevent: message\ndata: {msg}\n\n"
    assert smoke.parse_body(body)["result"] == {"a": 1}
    assert smoke.parse_body("") is None


def test_gateway_tool_not_allowed_result_counts_as_refusal():
    body = {"result": {"isError": True, "content": [
        {"type": "text", "text": "Tool not allowed by MCP service configuration."}]}}
    refused, _ = smoke.is_refusal(smoke.HttpResult(200, {}, body))
    assert refused is True


def test_token_from_env(monkeypatch):
    monkeypatch.setenv("MY_TOK", "abc")
    assert smoke.get_token("MY_TOK", None) == "abc"


def test_missing_token_is_a_usage_error(monkeypatch):
    monkeypatch.delenv("MY_TOK", raising=False)
    with pytest.raises(smoke.SmokeError):
        smoke.get_token("MY_TOK", None)


def test_token_from_cli_profile(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return MagicMock(stdout=json.dumps({"access_token": "from-cli"}))

    monkeypatch.setattr(smoke.subprocess, "run", fake_run)
    assert smoke.get_token("IGNORED", "prof") == "from-cli"
    assert seen["cmd"][:5] == ["databricks", "auth", "token", "-p", "prof"]


def test_cli_failure_does_not_leak_output(monkeypatch):
    def boom(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd, stderr="secret-ish")

    monkeypatch.setattr(smoke.subprocess, "run", boom)
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.get_token("X", "prof")
    assert "secret-ish" not in str(exc.value)


def test_main_exit_codes_and_no_token_in_output(monkeypatch, capsys):
    monkeypatch.setenv("ONTOS_MCP_TOKEN", "super-secret-token")
    _server(monkeypatch, tools=["search_domains"])
    assert smoke.main(["--url", URL]) == 0
    out = capsys.readouterr()
    assert "super-secret-token" not in out.out + out.err

    _server(monkeypatch, tools=["search_domains"], write="allowed")
    assert smoke.main(["--url", URL]) == 1

    monkeypatch.delenv("ONTOS_MCP_TOKEN")
    assert smoke.main(["--url", URL]) == 2


@pytest.mark.parametrize("exc", [TimeoutError("read timed out"), http.client.IncompleteRead(b"x"),
                                 ConnectionResetError()])
def test_network_errors_become_a_usage_error_not_a_traceback(monkeypatch, exc, capsys):
    def boom(req, timeout=0):
        raise exc

    monkeypatch.setenv("ONTOS_MCP_TOKEN", "tok")
    monkeypatch.setattr(smoke.urllib.request, "urlopen", boom)
    with pytest.raises(smoke.SmokeError):
        _run()
    assert smoke.main(["--url", URL]) == 2


@pytest.mark.parametrize("value", ["[1]", '"x"', "3", "null"])
def test_read_args_must_be_a_json_object(monkeypatch, value):
    monkeypatch.setenv("ONTOS_MCP_TOKEN", "tok")
    _server(monkeypatch, tools=["search_domains"])
    assert smoke.main(["--url", URL, "--read-args", value]) == 2


def test_main_works_without_a_docstring(monkeypatch):
    monkeypatch.setenv("ONTOS_MCP_TOKEN", "tok")
    _server(monkeypatch, tools=["search_domains"])
    monkeypatch.setattr(smoke, "__doc__", None)
    assert smoke.main(["--url", URL]) == 0


@pytest.mark.parametrize("result", ['[1]', '"x"', "3", "null"])
def test_a_json_rpc_result_that_is_not_an_object_is_a_failed_check_not_a_traceback(
        monkeypatch, result):
    """Every call returns a non-object ``result``: the checks fail, nothing raises."""
    def fake_urlopen(req, timeout=0):
        return FakeResponse('{"jsonrpc": "2.0", "id": 1, "result": %s}' % result,
                            headers={"MCP-Session-Id": "s"})

    monkeypatch.setattr(smoke.urllib.request, "urlopen", fake_urlopen)
    assert not all(passed for _, passed, _ in _run())
    monkeypatch.setenv("ONTOS_MCP_TOKEN", "tok")
    assert smoke.main(["--url", URL]) == 1


@pytest.mark.parametrize("stage, failing_check", [
    ("tools/list", "tools/list"),
    ("tools/call", "tools/call search_domains (read-only)"),
])
def test_non_object_result_after_initialize_fails_that_check(monkeypatch, stage, failing_check):
    def fake_urlopen(req, timeout=0):
        method = json.loads(req.data)["method"]
        if method == "initialize":
            return FakeResponse(_rpc({"protocolVersion": "2025-06-18"}),
                                headers={"MCP-Session-Id": "s"})
        if method == "notifications/initialized":
            return FakeResponse("", status=202)
        if method == stage:
            return FakeResponse('{"jsonrpc": "2.0", "id": 2, "result": ["x"]}')
        return FakeResponse(_rpc({"tools": [{"name": "search_domains"}], "isError": False}))

    monkeypatch.setattr(smoke.urllib.request, "urlopen", fake_urlopen)
    results = _by_name(_run(check_write=False))
    assert results["initialize"][0] is True
    assert results[failing_check][0] is False


@pytest.mark.parametrize("stdout", ["[1]", '"x"', "null", "3"])
def test_cli_token_output_that_is_not_an_object_is_a_usage_error(monkeypatch, stdout, capsys):
    monkeypatch.setattr(smoke.subprocess, "run", lambda cmd, **kw: MagicMock(stdout=stdout))
    with pytest.raises(smoke.SmokeError):
        smoke.get_token("X", "prof")
    assert smoke.main(["--url", URL, "--profile", "prof"]) == 2


@pytest.mark.parametrize("exc", [TimeoutError("read timed out"), http.client.IncompleteRead(b"x"),
                                 ConnectionResetError()])
def test_error_body_that_fails_to_read_is_a_usage_error_not_a_traceback(monkeypatch, exc):
    class BrokenBody(io.BytesIO):
        def read(self, *args, **kwargs):
            raise exc

    def fake_urlopen(req, timeout=0):
        raise urllib.error.HTTPError(URL, 502, "bad gateway", {}, BrokenBody())

    monkeypatch.setenv("ONTOS_MCP_TOKEN", "tok")
    monkeypatch.setattr(smoke.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(smoke.SmokeError):
        _run()
    assert smoke.main(["--url", URL]) == 2
