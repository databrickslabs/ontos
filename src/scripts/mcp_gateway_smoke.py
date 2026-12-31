#!/usr/bin/env python3
"""Smoke test for the Ontos MCP endpoint (https://<app>/mcp), as Genie Code calls it.

Checks, in order:
  1. ``initialize`` (and ``notifications/initialized``) succeed.
  2. ``tools/list`` returns tools. The names are printed, so you can compare what a
     read-scoped token sees with what an admin token sees.
  3. One read-only tool call succeeds (default: ``search_domains``).
  4. One write tool (default: ``create_domain``) is REFUSED. It is called with empty
     arguments, so even if it were let through no data can be created.

Usage:
    # Token from an environment variable (never from a file)
    export ONTOS_MCP_TOKEN=...            # a Databricks OAuth access token
    python scripts/mcp_gateway_smoke.py --url https://<app-host>/mcp

    # Token from the Databricks CLI profile (runs `databricks auth token -p <profile>`)
    python scripts/mcp_gateway_smoke.py --profile my-profile --url https://<app-host>/mcp

    # Send no MCP-Session-Id, to check Ontos works without a session
    python scripts/mcp_gateway_smoke.py --profile my-profile --url https://<app-host>/mcp \\
        --no-session

The token must be a Databricks OAuth token: personal access tokens do not work for apps.

Exit code 0 when every check passes, 1 when a check fails, 2 on a usage or token error.
The token is never printed.
"""

import argparse
import json
import os
import http.client
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_TOKEN_ENV = "ONTOS_MCP_TOKEN"
DEFAULT_READ_TOOL = "search_domains"
DEFAULT_READ_ARGS = '{"query": "*", "limit": 1}'
DEFAULT_WRITE_TOOL = "create_domain"
TIMEOUT_SECONDS = 60

# What counts as "refused by the token's scope ceiling": the JSON-RPC code Ontos returns for
# a missing scope (-32002), or the exact text Unity Gateway returns as a tool result when its
# tool selection excludes the tool. An HTTP 401/403 does not count (an expired token or a
# proxy refusal says nothing about the scope), nor does Ontos's own feature-level refusal
# ("Not allowed: this tool needs the 'read-write' level").
MISSING_SCOPE_CODE = -32002
GATEWAY_NOT_ALLOWED_TEXT = "Tool not allowed by MCP service configuration"


class SmokeError(Exception):
    """A usage or token problem (exit code 2)."""


class HttpResult:
    """Status, headers and decoded JSON-RPC body of one POST."""

    def __init__(self, status: int, headers: Dict[str, str], body: Optional[Dict[str, Any]]):
        self.status = status
        self.headers = headers
        self.body = body


def get_token(env_name: str, profile: Optional[str]) -> str:
    """The bearer token: from ``profile`` via the Databricks CLI, else from the env var."""
    if profile:
        try:
            out = subprocess.run(
                ["databricks", "auth", "token", "-p", profile, "-o", "json"],
                capture_output=True, text=True, check=True, timeout=60,
            )
            parsed = json.loads(out.stdout)
            token = parsed.get("access_token", "") if isinstance(parsed, dict) else ""
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            raise SmokeError(
                f"Could not get a token from `databricks auth token -p {profile}`: "
                f"{type(e).__name__}"
            ) from None
    else:
        token = os.environ.get(env_name, "")
    if not token:
        raise SmokeError(f"No token: set ${env_name} or pass --profile <databricks-profile>.")
    return token


def parse_body(raw: str) -> Optional[Dict[str, Any]]:
    """A JSON-RPC body that is plain JSON or a Server-Sent Events stream."""
    raw = raw.strip()
    if not raw:
        return None
    if raw.startswith("{"):
        return json.loads(raw)
    last: Optional[Dict[str, Any]] = None
    for line in raw.splitlines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data.startswith("{") and data != "{}":
                last = json.loads(data)
    return last


def post(url: str, token: str, payload: Dict[str, Any], session_id: Optional[str],
         extra_headers: Optional[Dict[str, str]] = None) -> HttpResult:
    """POST one JSON-RPC message. HTTP errors are returned, not raised."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    headers.update(extra_headers or {})
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            status, resp_headers, raw = resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except (OSError, http.client.HTTPException) as read_err:
            # The error response body broke while being read.
            raise SmokeError(
                f"Request to {url} failed: HTTP {e.code}, then {type(read_err).__name__}"
            ) from None
        status, resp_headers = e.code, dict(e.headers or {})
    except urllib.error.URLError as e:
        raise SmokeError(f"Could not reach {url}: {type(e.reason).__name__}") from None
    except (OSError, http.client.HTTPException) as e:
        # A read timeout (TimeoutError) or a broken response (http.client errors).
        raise SmokeError(f"Request to {url} failed: {type(e).__name__}") from None
    try:
        body = parse_body(raw.decode("utf-8", errors="replace"))
    except ValueError:
        body = None
    return HttpResult(status, resp_headers, body)


def _header(headers: Dict[str, str], name: str) -> Optional[str]:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def rpc_result(result: HttpResult) -> Dict[str, Any]:
    """The JSON-RPC ``result`` as an object; ``{}`` when it is absent or not an object."""
    value = (result.body or {}).get("result")
    return value if isinstance(value, dict) else {}


def rpc_error(result: HttpResult) -> Optional[Dict[str, Any]]:
    err = (result.body or {}).get("error")
    return err if isinstance(err, dict) else None


def is_refusal(result: HttpResult) -> Tuple[bool, str]:
    """Whether a tools/call was refused by the scope ceiling, and why."""
    err = rpc_error(result)
    if err and err.get("code") == MISSING_SCOPE_CODE:
        return True, f"JSON-RPC {err['code']}: {err.get('message', '')}"
    tool_result = rpc_result(result)
    if tool_result.get("isError") and GATEWAY_NOT_ALLOWED_TEXT in json.dumps(tool_result):
        # Unity Gateway returns "Tool not allowed by MCP service configuration." as a tool
        # result when tool selection excludes the tool.
        return True, "tool result isError (not allowed by MCP service configuration)"
    return False, f"HTTP {result.status}, body {json.dumps(result.body)[:200]}"


def run_checks(url: str, token: str, read_tool: str, read_args: Dict[str, Any],
               write_tool: str, check_write: bool,
               extra_headers: Optional[Dict[str, str]] = None,
               use_session: bool = True) -> List[Tuple[str, bool, str]]:
    """Run the checks; return (name, passed, detail) for each."""
    results: List[Tuple[str, bool, str]] = []
    counter = iter(range(1, 100))

    def call(method: str, params: Dict[str, Any], session: Optional[str]) -> HttpResult:
        payload = {"jsonrpc": "2.0", "id": next(counter), "method": method, "params": params}
        return post(url, token, payload, session, extra_headers)

    init = call("initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "ontos-mcp-smoke", "version": "1"},
    }, None)
    init_ok = init.status == 200 and rpc_error(init) is None and bool(rpc_result(init))
    results.append(("initialize", init_ok, f"HTTP {init.status}"))
    if not init_ok:
        return results
    session = _header(init.headers, "Mcp-Session-Id") if use_session else None

    notify = post(url, token, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                  session, extra_headers)
    results.append(("notifications/initialized", notify.status in (200, 202),
                    f"HTTP {notify.status}"))

    listing = call("tools/list", {}, session)
    tools = rpc_result(listing).get("tools")
    tools = tools if isinstance(tools, list) else []
    names = sorted(t.get("name", "") for t in tools if isinstance(t, dict))
    results.append(("tools/list", bool(names), f"{len(names)} tools: {', '.join(names)}"))
    if check_write:
        hidden = write_tool not in names
        results.append((f"tools/list hides write tool {write_tool}", hidden,
                        "absent" if hidden else "present (token has the write scope?)"))

    read = call("tools/call", {"name": read_tool, "arguments": read_args}, session)
    read_result = rpc_result(read)
    read_ok = (read.status == 200 and rpc_error(read) is None
               and read_result.get("isError") is False)
    results.append((f"tools/call {read_tool} (read-only)", read_ok,
                    f"HTTP {read.status}, isError={read_result.get('isError')}"))

    if check_write:
        # Empty arguments: even if the call got through, nothing could be created.
        write = call("tools/call", {"name": write_tool, "arguments": {}}, session)
        refused, why = is_refusal(write)
        results.append((f"tools/call {write_tool} refused", refused, why))
    return results


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "Ontos MCP smoke test").split("\n")[0])
    parser.add_argument("--url", required=True,
                        help="MCP URL of the Ontos app: https://<app-host>/mcp")
    parser.add_argument("--token-env", default=DEFAULT_TOKEN_ENV,
                        help=f"environment variable with the token (default {DEFAULT_TOKEN_ENV})")
    parser.add_argument("--profile", help="Databricks CLI profile; gets the token from the CLI")
    parser.add_argument("--read-tool", default=DEFAULT_READ_TOOL)
    parser.add_argument("--read-args", default=DEFAULT_READ_ARGS, help="JSON arguments")
    parser.add_argument("--write-tool", default=DEFAULT_WRITE_TOOL)
    parser.add_argument("--skip-write-check", action="store_true",
                        help="use with an admin-scoped token, where the write tool is allowed")
    parser.add_argument("--no-session", action="store_true",
                        help="do not send the MCP-Session-Id that initialize returns")
    parser.add_argument("--header", action="append", default=[], metavar="NAME=VALUE",
                        help="extra request header, e.g. X-API-Key=... (repeatable)")
    args = parser.parse_args(argv)

    try:
        read_args = json.loads(args.read_args)
        if not isinstance(read_args, dict):
            raise SmokeError("--read-args must be a JSON object, for example '{\"query\": \"*\"}'.")
        token = get_token(args.token_env, args.profile)
        extra = dict(h.split("=", 1) for h in args.header)
        results = run_checks(args.url, token, args.read_tool, read_args, args.write_tool,
                             not args.skip_write_check, extra, not args.no_session)
    except (SmokeError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    failed = 0
    for name, passed, detail in results:
        print(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}")
        failed += 0 if passed else 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
