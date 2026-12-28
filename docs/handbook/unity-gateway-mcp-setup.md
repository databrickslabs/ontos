# Connecting Genie Code to Ontos as a custom MCP server on Databricks Apps

Ontos runs as a **Databricks App**, so the supported way to give **Genie Code** its tools is
the **custom MCP server on Databricks Apps** path: Genie Code calls `https://<app>/mcp`
directly. This page is the recipe, the identity Ontos sees, the grants, and the checks to run
on a real workspace. It extends [genie-one-mcp-setup.md](genie-one-mcp-setup.md), the legacy
connection recipe that Genie One still needs (see [Genie One](#genie-one)).

> **Status: not yet run on a live workspace.** The recipe is assembled from the public
> Databricks documentation (listed at the end, read on 2026-12-23) and the Ontos code. Steps
> the documentation does not confirm are marked **[Unconfirmed]**. Fill in the
> [Verification](#verification) table on a real workspace before relying on it.
>
> **Known blocker for this path: Ontos is not stateless.** See
> [Statelessness](#statelessness). Genie Code's custom-server path requires a stateless app.

## Why not Unity Gateway registration {#gateway-note}

Registering Ontos as an external MCP in Unity Gateway (UC `EXECUTE` grants, gateway audit) is
**not supported for an app deployed on Databricks Apps**. The external MCP servers page says,
under Limitations:

> Registering Genie, Databricks Apps, or Unity Catalog entity sources as your own MCP isn't
> supported. Use a Databricks-provided MCP or connect directly to your server on Databricks
> Apps ([custom-mcp](https://docs.databricks.com/aws/en/agents/mcp-tools/custom-mcp.md)).

(https://docs.databricks.com/aws/en/ai-gateway/register-mcp-service.md#limitations). So
the gateway controls (`EXECUTE`, tool selection, service policies, gateway audit) do not apply
to Ontos; access is the app's `CAN USE` plus Ontos's own role and scope gating. Registering
the app's public URL as a generic external server is not documented as a workaround.
**[Unconfirmed]**: nobody has tried it on a real workspace; do not rely on it.

## Prerequisites {#prerequisites}

- Ontos deployed as a Databricks App in the **same workspace** as Genie Code, serving MCP at
  `https://<app-host>/mcp` (native path since #937; `/api/mcp` is a legacy alias).
- An **active keyless-default MCP token** in Ontos, scoped **read-only**. Its scopes are the
  ceiling for every call that arrives without an `X-API-Key`. Create it in Settings → **MCP**
  (the page is titled "MCP API Tokens") with **Create Token** and the switch **Use as keyless
  default**, or mark an existing token with the "Make this the keyless default token" action on
  its row. Only one token is the keyless default at a time; a new one supersedes the old.
- The app has **user authorization scopes** configured. Without them the app proxy does not
  forward `x-forwarded-access-token`, and Ontos refuses the call with
  `The caller's identity could not be verified.`
- Streamable HTTP transport: Ontos answers JSON-RPC `POST` with JSON or, when the client sends
  `Accept: text/event-stream`, an SSE stream. It supports protocol versions `2025-06-18`,
  `2025-03-26` and `2024-11-05`.
- A workspace in a [region that supports Model Serving](https://docs.databricks.com/aws/en/resources/feature-region-support.md#model-serving-aws)
  (external MCP servers are only available there).
- A way to resolve [Statelessness](#statelessness).

## The URL {#url}

`https://<app-host>/mcp`, where `<app-host>` is the host of the app URL on the app's Overview
page (`databricks apps get <app-name>` shows the `url` field). Append `/mcp` to the app URL; do
not use the Unity Gateway URL form.

## Authentication and identity {#identity}

Callers need **`CAN USE` on the app** and a **Databricks OAuth token**. Personal access tokens
are not supported for MCP servers on Databricks Apps. Genie Code signs in as the user and calls
the app; the Databricks app proxy forwards that user's token to Ontos as
`x-forwarded-access-token`. **[Unconfirmed]** that Genie Code forwards the signed-in user's own
token (check V3).

Ontos then decides in this order (`src/backend/src/routes/mcp_routes.py`):

1. With **no `X-API-Key`**, the request is accepted only when a keyless-default token exists and
   the request carries `x-forwarded-access-token`. The caller is whoever `current_user.me()`
   returns for that token. `X-Forwarded-Email` alone is refused.
2. The **caller's Ontos roles** apply as in the REST API: feature levels for changes, and the
   read rules for data products and contracts (items the caller may not read are answered as
   not found).
3. The **keyless-default token's scopes** are a ceiling on top: they decide which tools appear
   in `tools/list` and which can be called, for every caller. `tools/list` also depends on the
   caller: a tool that could only refuse this caller is left out (`BaseTool.listed_for`).

| Caller | `current_user.me()` is | Ontos roles used |
|---|---|---|
| A user in Genie Code | the user | the user's own roles (via groups) |
| A service principal | the service principal | the roles of its groups |

A read-scoped keyless-default token therefore sees only read tools in `tools/list` and gets
`-32002 Missing required scope` for a write tool, even when the user is an Ontos admin. Ontos
audit entries use the feature `mcp`, and what they record differs by action:

- `TOOL_CALL` names the signed-in user and records `identity_mode` and `auth_path`
  (`mcp_forwarded_token`).
- `SCOPE_VIOLATION` carries the tool, the required scope and the token, but no `identity_mode`
  or `auth_path`.
- `IDENTITY_REJECTED` never names a verified user (the identity was not verified). On the
  keyless path the username is `anonymous`; on the tool path it is the creator of the
  keyless-default token.

## Grants {#grants}

| Who | What | Where |
|---|---|---|
| Each user or group | `CAN USE` on the Ontos app | App → Permissions |
| Each user | A workspace entitlement that allows Genie Code (account-only users cannot use MCP tools) | Account console |
| Each user or group | An Ontos role that allows what they should do | Ontos, Settings → Roles; see [roles-and-rbac.md](roles-and-rbac.md#permission-model) |

No Unity Catalog grant is involved **for the MCP access path**: there is no MCP securable, so
no `EXECUTE`, and end users need no `USE CONNECTION`. That does not cover the data the tools
read. The tools that read Unity Catalog (`get_table_schema`, `execute_analytics_query`,
`explore_catalog_schema`, `list_catalogs`, `get_catalog_details`, `list_schemas`) run as the
caller through the forwarded token and fail closed when it cannot be used, so each user also
needs the Unity Catalog privileges on the catalogs, schemas and tables they ask about. Two
things use the app service principal instead. The Authority Relation chains that resolve as
it (`resolver_auth=app_sp`) are admin-gated: `resolve_authority` runs such a chain only for an
Admin caller, and `find_authority_for_concept` leaves those relations out of its candidates
for anyone else. `preview_access_release` is not gated that way: it reads Unity Catalog
object kinds with the app's client, only reads metadata, and needs just Read-only on
`access-policies`.

## Add it in Genie Code {#genie-code}

1. Open the Genie Code pane → ⋮ → **Customizations** → **Connectors**.
2. Next to **From your organization**, click **Add MCP server**.
3. Choose **Custom MCP server** and select the Ontos app.
4. Click **Save**. The server is available to Genie Code immediately; ask for something that
   needs a tool, for example "Search Ontos for customer data products".

Docs requirements for this option: the app is deployed in the same workspace, is reached at
`https://<server-url>/mcp`, and is **stateless** (their example sets
`stateless_http=True`). If you see CORS errors, the workspace URL may need to be an allowed
origin of the app (**[Unconfirmed]** for Ontos).

## Genie One {#genie-one}

The Genie One page documents custom MCP only for servers **registered as an MCP service in
Unity Catalog**, which excludes Databricks Apps (see [above](#gateway-note)); it documents no
direct custom-app option. For Genie One, the **legacy UC HTTP connection** of
[genie-one-mcp-setup.md](genie-one-mcp-setup.md) is what exists, labelled legacy: the
docs say legacy MCP connections (UC connections not registered as MCP services) do not run
through Unity Gateway, so no gateway grants, policies or audit apply, and the identity is the
connection's service principal. **[Unconfirmed]** that new legacy connections can still be
created; the HTTP connection page now points MCP use to MCP services.

## Statelessness {#statelessness}

What `src/backend/src/routes/mcp_routes.py` does today:

- **Requests without a session id are accepted.** A non-`initialize` POST with no
  `MCP-Session-Id` header is processed normally (`mcp_handler` only validates an id when one is
  sent).
- **Unknown ids are refused.** An id that is not in the process's `_sessions` dict gets a
  JSON-RPC error `-32600 Session not found` in an HTTP 200 body (`mcp_handler`); the GET SSE
  endpoint (`mcp_sse_stream`) answers HTTP 404.
- **Every `initialize` mints a new id** and returns it in the `MCP-Session-Id` response header
  (`mcp_handler`, `generate_session_id`), so a spec-following client echoes it on later calls.
- **There is no stateless mode** or setting. The sessions live in the module-level dict
  `_sessions`, in process memory.
- **What the session holds is not needed for a call**: only `created_at`, `token_name`,
  `client_info` and `initialized` (set in `mcp_handler`, `mcp_sse_stream` and the `initialize` handler). Identity,
  scopes and tools are resolved per request.
- **Workers and replicas:** the app starts a single `uvicorn.run(app, ...)` process
  (the `uvicorn.run` call under `__main__` in `src/backend/src/app.py`, started by the `command` in `src/app.yaml`), so there is one worker. With
  more than one worker or replica, an id minted by one process is unknown to the others and
  the call fails with `Session not found`. A restart of the one process does the same for
  clients that kept an id. Whether Databricks Apps ever runs more than one instance of an app
  is **[Unconfirmed]**.

Consequence: Ontos works with a client that never sends a session id, or when a single process
stays up. A client that echoes the id from `initialize` (Genie Code's behaviour is
**[Unconfirmed]**, check V6) breaks after a restart. **Known blocker:** making Ontos fully
stateless (a setting that stops minting and validating ids) is not part of this change and is
the next slice of #2187.

## Smoke test {#smoke-test}

`src/scripts/mcp_gateway_smoke.py` lists the tools, calls one read-only tool and checks that a
write tool is refused. It talks to the app's `/mcp` URL directly (path B). It uses the
standard library only and takes the token from an environment variable or from the Databricks
CLI, never from a file.

```bash
# Token from an environment variable (a Databricks OAuth token; PATs do not work for Apps)
export ONTOS_MCP_TOKEN="$(databricks auth token -p <profile> -o json | jq -r .access_token)"
python src/scripts/mcp_gateway_smoke.py --url https://<app-host>/mcp

# Or let the script fetch the token from the CLI profile
python src/scripts/mcp_gateway_smoke.py --profile <profile> --url https://<app-host>/mcp
```

Exit code 0 means every check passed, 1 a failed check, 2 a usage, token or network error. The
write check passes only when the call is refused with `-32002 Missing required scope`, which is
the scope ceiling V2 is meant to prove, or when the gateway returns the tool result
`Tool not allowed by MCP service configuration` (its tool selection excludes the tool). An HTTP 401 or 403 (an expired token, the app proxy) or
Ontos's own feature-level refusal ("Not allowed: this tool needs the 'read-write' level") fails
it instead of passing. Use `--skip-write-check` with an admin-scoped token. The write tool is
called with empty arguments, so nothing can be created even if it is allowed.
Defaults: read tool `search_domains`, write tool `create_domain`; override with `--read-tool`,
`--read-args` and `--write-tool`. The script keeps the `MCP-Session-Id` that `initialize`
returns; add `--no-session` to send none, which shows whether Ontos works without a session id.

## Verification {#verification}

**This recipe has to be run on a real workspace before it is treated as tested.** Use a
read-only keyless-default token and a non-admin test user. Record the result of each check.

| # | Check | Expected | Result |
|---|---|---|---|
| V1 | Smoke test against `https://<app-host>/mcp` with the user's OAuth token | `initialize`, `tools/list`, read call: PASS | _pending_ |
| V2 | Same run: `tools/list` lists only read tools, and `create_domain` is refused | `create_domain` absent; call refused with `-32002 Missing required scope` | _pending_ |
| V3 | Add the Ontos app in Genie Code (Custom MCP server) and ask "Search Ontos for customer data products"; read the Ontos audit log (feature `mcp`) | Tool call returns results; the entry names the signing-in user, `auth_path` is `mcp_forwarded_token` | _pending_ |
| V4 | Two users with different Ontos roles ask for a restricted data product | Results differ as in the Ontos UI | _pending_ |
| V5 | A user without `CAN USE` on the app | Refused by the app proxy (HTTP 401/403); no Ontos audit entry | _pending_ |
| V6 | Statelessness: run the smoke test with and without `--no-session`; restart the app and repeat the Genie Code call | Record whether Genie Code sends `MCP-Session-Id`, and whether `Session not found` appears after the restart | _pending_ |
| V7 | CORS: watch the browser console while Genie Code connects | No CORS error, or the allowed-origin change needed | _pending_ |
| V8 | Genie One through the legacy connection of [genie-one-mcp-setup.md](genie-one-mcp-setup.md) (optional) | Tool call returns results; confirms new legacy connections can still be created | _pending_ |

Date, workspace type, who ran it, and any deviations: _pending_.

## Troubleshooting {#troubleshooting}

- **`-32001 The caller's identity could not be verified.`** The request reached Ontos without
  `x-forwarded-access-token` (the app has no user authorization scopes) or `current_user.me()`
  rejected it. The `IDENTITY_REJECTED` audit entry has the reason.
- **`-32001 Invalid or missing API key`** No active keyless-default token in Ontos.
- **`-32002 Missing required scope`** The keyless-default token lacks the tool's scope. This is
  the expected refusal for write tools with a read-scoped token.
- **HTTP 401/403 from the app** The token is not a Databricks OAuth token (a PAT does not
  work), or the identity has no `CAN USE` on the app.
- **`-32600 Session not found`** The client sent a session id this process does not know;
  see [Statelessness](#statelessness).

## Sources {#sources}

Public Databricks documentation relied on (read 2026-12-23):

- https://docs.databricks.com/aws/en/agents/mcp-tools/index.md
- https://docs.databricks.com/aws/en/ai-gateway/register-mcp-service.md
- https://docs.databricks.com/aws/en/ai-gateway/mcp-protocol-support.md
- https://docs.databricks.com/aws/en/agents/mcp-tools/authentication-networking.md
- https://docs.databricks.com/aws/en/agents/mcp-tools/custom-mcp.md
- https://docs.databricks.com/aws/en/query-federation/http.md
- https://docs.databricks.com/aws/en/genie-one/external-sources.md
- https://docs.databricks.com/aws/en/genie-code/mcp.md

## Cross-references {#cross-references}

- [genie-one-mcp-setup.md](genie-one-mcp-setup.md): the legacy single-credential recipe and notebook SDK cells
- [mcp-and-ask-ontos.md](mcp-and-ask-ontos.md): tokens, scopes, keyless MCP, JSON-RPC surface
- [roles-and-rbac.md](roles-and-rbac.md#permission-model): how roles and token scopes combine

_Last verified against codebase: 2026-12-23 (documentation recipe not yet run live)_
