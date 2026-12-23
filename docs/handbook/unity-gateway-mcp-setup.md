# Registering Ontos in Unity Gateway (Genie One and Genie Code)

This guide registers the Ontos MCP endpoint (`https://<app>/mcp`) as an **external MCP
server in Unity Gateway**, so that **Genie One** and **Genie Code** can call Ontos tools
and admins manage access to them with the Unity Catalog grants and audit they already use
for other MCP servers.

It extends [genie-one-mcp-setup.md](genie-one-mcp-setup.md), which creates a legacy Unity
Catalog HTTP connection with one service-principal credential. Read that page first for the
keyless-default token and the notebook SDK cells; this page covers what is different when the
server is registered as a **Unity Gateway MCP**.

> **Status: not yet run on a live workspace.** The recipe below is assembled from the public
> Databricks documentation (listed at the end) and from the Ontos code. Steps the
> documentation does not confirm are marked **[Unconfirmed]**. Run the
> [Verification](#verification) section on a real workspace and fill in the results before
> relying on it. The documentation was read on 2026-12-23 (pages dated 2026-12-17).

## Pick a path {#paths}

| Path | Governed by | Identity Ontos sees | Documented for an Ontos-like app? |
|---|---|---|---|
| **A. Unity Gateway MCP** (this page) | UC grants (`EXECUTE`), tool selection, policies, audit | Depends on the connection (see [Identity](#identity)) | **[Unconfirmed]**. The docs say registering a *Databricks Apps source* as an MCP service is not supported; whether a connection to the app's public URL is accepted is the first [verification check](#verification) |
| **B. Custom MCP server in Genie Code** | App permission `CAN USE` only; no gateway grants or audit | The signed-in user (the app proxy forwards their token) | Yes: Genie Code → Customizations → Connectors → Add MCP server → Custom MCP server |
| **C. Legacy UC connection** ([genie-one-mcp-setup.md](genie-one-mcp-setup.md)) | `USE CONNECTION` | The connection's service principal | Works today; the docs state such legacy connections do not run through the gateway, so no gateway controls apply |

If check V1 fails, path A is not available for an app-hosted Ontos; use B (Genie Code) or C
(Genie One).

## Prerequisites {#prerequisites}

- **Ontos** deployed as a Databricks App in the same workspace, with `/mcp` live (native path
  since #937; `/api/mcp` remains as a legacy alias).
- An **active keyless-default MCP token** in Ontos (Settings → MCP Tokens), scoped
  **read-only**. Its scopes are the ceiling for every call that arrives without an
  `X-API-Key`, whoever the caller is.
- The app has **user authorization scopes** configured. Without them the Databricks app proxy
  does not forward `x-forwarded-access-token`, and Ontos refuses the call
  (`The caller's identity could not be verified.`).
- A workspace in a [region that supports Model Serving](https://docs.databricks.com/aws/en/resources/feature-region-support.md#model-serving-aws).
- For whoever registers the MCP: the **Workspace access** entitlement (Consumer access cannot
  register), `USE CATALOG` and `USE SCHEMA` on the parent catalog and schema, `CREATE SERVICE`
  on the schema, and `CREATE CONNECTION` on the schema (or `USE CONNECTION` on an existing
  connection).
- Network access from the workspace to the app. See
  [MCP networking](https://docs.databricks.com/aws/en/agents/mcp-tools/networking.md).
- Transport: Unity Gateway needs **Streamable HTTP**. Ontos answers JSON-RPC `POST` with
  JSON or, when the client sends `Accept: text/event-stream`, an SSE stream. It supports the
  protocol versions `2025-06-18`, `2025-03-26` and `2024-11-05` and echoes the one the client
  asks for.

## Step 1: Choose the credential the connection sends {#credential}

The gateway calls Ontos with **the credential stored in the connection**, not with the
caller's Databricks token: it strips `Authorization`, `Cookie`, `X-Api-Key`, `X-Databricks-*`
and `X-Forwarded-*` from the client's request, so the user's own token never reaches Ontos.
The credential in the connection must itself be a **Databricks OAuth token for the app**,
because the app proxy sits in front of Ontos.

| Auth method of the connection | Who Ontos sees | Use it when |
|---|---|---|
| **OAuth User-to-Machine Per User**, pointed at the workspace's own OIDC endpoints | Each signed-in user | You want per-user Ontos roles. **[Unconfirmed]** that the workspace OIDC server accepts a connection-registered OAuth app for an app audience, and the `resource` parameter that Databricks sends for per-user connections |
| **OAuth Machine-to-Machine** (a service principal) | The service principal | One shared, read-only identity is enough. This is the setup of [genie-one-mcp-setup.md](genie-one-mcp-setup.md) |
| OAuth User-to-Machine Shared | The one user who signed in | Not recommended: every caller is that user |
| Bearer token | Not usable | Personal access tokens are not supported for MCP servers on Databricks Apps |
| Dynamic Client Registration | Not applicable | Ontos does not host an OAuth authorization server |

## Step 2: Create the connection {#connection}

Create a **schema-level** HTTP connection (Catalog Explorer → Add → Create a connection →
type **HTTP**, or inside **Create new connection** in the MCP registration form).

Fields for **OAuth User-to-Machine Per User** (per-user identity):

| Field | Value |
|---|---|
| Connection name | `ontos_mcp` |
| Host | `https://<app-host>` (the app URL from the app's Overview page) |
| Port | `443` |
| Base path | `/mcp` |
| Client ID / Client secret | An OAuth app you registered for this use ([Register an OAuth client](https://docs.databricks.com/aws/en/integrations/enable-disable-oauth.md#enable-custom-app-ui)); leave the secret empty for a public client |
| OAuth scope | The app's user authorization scopes (for example `all-apis`) **[Unconfirmed]** |
| Authorization endpoint | `https://<workspace-host>/oidc/v1/authorize` **[Unconfirmed]** |
| Token endpoint | `https://<workspace-host>/oidc/v1/token` |

Add `https://<workspace-host>/login/oauth/http.html` to the OAuth app's allowed redirect URLs.

Fields for **OAuth Machine-to-Machine** (shared service principal): `host`, `port`
(`443`) and `base_path` (`/mcp`) as above, plus `client_id` and `client_secret` of the service
principal, `oauth_scope` `all-apis`, and `token_endpoint` `https://<workspace-host>/oidc/v1/token`.
Create the service principal, its secret and its `CAN_USE` grant on the app as in
[Part 1 of the Genie One guide](genie-one-mcp-setup.md). Do **not** set `is_mcp_connection`:
that flag is for the legacy connection.

REST equivalent (`databricks api post /api/2.1/unity-catalog/connections --json @connection.json`),
for the M2M variant; keep the file out of source control:

```json
{
  "name": "ontos_mcp",
  "parent": "schemas/<catalog>.<schema>",
  "connection_type": "HTTP",
  "options": {
    "host": "https://<app-host>",
    "port": "443",
    "base_path": "/mcp",
    "client_id": "<sp-application-id>",
    "client_secret": "<sp-secret-or-uc-secret-reference>",
    "oauth_scope": "all-apis",
    "token_endpoint": "https://<workspace-host>/oidc/v1/token"
  }
}
```

The `parent` field and the schema-level connection are from the MCP API reference; the
option names are the ones of the HTTP connection documentation.

## Step 3: Register the MCP {#register}

1. Open **Unity Gateway** → **MCPs** → **+ MCP** → **Connect an existing MCP server**.
2. Choose the catalog and schema and an MCP name (for example `ontos`). The name cannot be
   changed later.
3. Select the `ontos_mcp` connection.
4. Click **Create & load tools** (for per-user OAuth, click **Login** first and sign in).
5. Under **Tools**, choose the tools to expose. Recommended: **Select manually** or
   **Advanced** with the prefixes `search_*` and `get_*`, and leave **Automatically include
   tools added to this server in the future** off. Exclusion patterns (`!create_*`) are not
   supported. Unselected tools are absent from `tools/list`, and a call to one returns
   `Tool not allowed by MCP service configuration.`
6. Click **Create MCP Service**.

The MCP URL, for clients that need one, is
`https://<workspace-host>/ai-gateway/mcp-services/<catalog>.<schema>.<name>`.

Automation: `POST /api/2.1/unity-catalog/mcp-services?parent=schemas/<catalog>.<schema>&mcp_service_id=<name>`
with `{"config": {"source_connection": {"name": "connections/<catalog>.<schema>.ontos_mcp"}}}`
(see the MCP API reference).

## Step 4: Grants {#grants}

| Who | What | Where |
|---|---|---|
| Each user or group that may call the tools | `EXECUTE` on the MCP, `USE CATALOG` on its catalog, `USE SCHEMA` on its schema | MCP → **Permissions** tab, or `databricks grants update mcp_service <catalog>.<schema>.<name> --json '{"changes":[{"principal":"<group>","add":["EXECUTE"]}]}'` |
| Each user (per-user path) or the service principal (shared path) | `CAN USE` on the **Ontos app** | App → Permissions |
| Each user | A workspace entitlement: Workspace access, or Consumer access with the grant above. Account-only users cannot use MCP tools | Account console |
| Authors and admins only | `USE CONNECTION` on `ontos_mcp` | Catalog → Connections. End users do **not** need it; it allows using the connection outside the MCP's tool selection and policies |
| Each user (or the service principal's group) | An Ontos role that allows what they should do | Ontos, Settings → Roles. See [roles-and-rbac.md](roles-and-rbac.md#permission-model) |

For per-user OAuth, each user must also sign in once at
`https://<workspace-host>/mcp-service-login?name=<catalog>.<schema>.<name>` (or from the MCP
page in Unity Gateway → **Login**); tool calls that need it return a link.

## Step 5: Add it in Genie One or Genie Code {#clients}

**Genie One:** on the home page click **+** at the bottom left of the prompt bar →
**Connectors** → **Browse connectors** → find the MCP (`ontos`) → sign in if asked. Then ask
something that needs a tool, for example "Search Ontos for customer data products". If the
tool does not trigger, name it: "use Ontos".

**Genie Code:** open the Genie Code pane → ⋮ → **Customizations** → **Connectors** →
**From your organization → Add MCP server** → **UC MCP Service** → select the Ontos MCP →
**Save**.

**Genie Agents** (formerly Genie Spaces) and **AI Playground** also take registered MCPs:
Sources → Add in the agent, or Tools → + Add tool → MCP Servers → External MCP servers in
Playground. A Genie Agent allows at most 10 MCP connections, and service principals cannot use
MCP tools there.

**Path B** (Genie Code only, no gateway): Customizations → Connectors → Add MCP server →
**Custom MCP server** → select the Ontos app. Requirements from the docs: same workspace,
served at `https://<app>/mcp`, and the app must be **stateless**. Ontos keeps its MCP sessions
in process memory and answers `Session not found` for an unknown `MCP-Session-Id`;
**[Unconfirmed]** whether Genie Code replays the id across Ontos restarts or replicas
(check V8). CORS settings may also need your workspace URL as an allowed origin
**[Unconfirmed]** for Ontos.

## Identity: what Ontos sees on a gateway call {#identity}

Ontos decides in this order (`src/backend/src/routes/mcp_routes.py`):

1. **No `X-API-Key`** (what the gateway sends): accepted only when a keyless-default token
   exists and the request carries `x-forwarded-access-token` (set by the Databricks app proxy
   from the OAuth token the gateway sent). The caller is whoever `current_user.me()` returns for
   that token. The `X-Forwarded-Email` header alone is refused.
2. The **caller's Ontos roles** then apply as in the REST API: feature levels for changes,
   and the read rules for data products and contracts (items the caller may not read are
   answered as not found).
3. The **token's scopes** are a ceiling on top: the keyless-default token's scopes decide which
   tools appear in `tools/list` and which can be called, for every caller.

| Connection | `current_user.me()` is | Ontos roles used | Scope ceiling |
|---|---|---|---|
| OAuth U2M Per User | the user who signed in | the user's own roles (via groups) | keyless-default token |
| OAuth M2M | the service principal | the roles of the service principal's groups | keyless-default token |
| OAuth U2M Shared | the one user who signed in | that user's roles, for everyone | keyless-default token |

A read-scoped keyless-default token therefore sees only the read tools in `tools/list`
and gets `-32002 Missing required scope` for a write tool, even when the user is an Ontos
admin. Audit entries (`mcp` feature: `TOOL_CALL`, `SCOPE_VIOLATION`, `IDENTITY_REJECTED`)
name the verified user and record `identity_mode` and `auth_path` (`mcp_forwarded_token`).

An `X-API-Key` token is not part of this recipe: a connection carries one credential, and the
Databricks token for the app proxy already uses the `Authorization` header. A fixed extra
header through the connection's `custom_headers` option could carry it **[Unconfirmed]**.

## What the gateway adds and what stays in Ontos {#responsibilities}

| Concern | Unity Gateway | Ontos |
|---|---|---|
| Who may call the MCP at all | `EXECUTE` on the MCP plus `USE CATALOG`/`USE SCHEMA` | App `CAN USE` |
| Which tools are visible | Tool selection per MCP; blocked calls return `-32003` or a tool result `Tool not allowed by MCP service configuration.` | Scope filter on `tools/list`; scope refusal `-32002` |
| What the caller may do in Ontos | Nothing | Roles and feature levels, read rules, token scopes |
| Policies, rate limits | Service policies (Beta), QPM rate limit on `tools/call` (HTTP 429, `-32005`) | None specific to MCP |
| Credential storage | UC connection (secrets can be UC secret references) | Keyless-default token |
| Audit | `system.access.audit` (`service_name = 'mcpService'`, `action_name = 'mcpCall'`), `system.ai_gateway.usage` | Ontos audit log (`mcp` feature), under the verified user |

Gateway audit shows the Databricks caller and the tool; Ontos audit shows the Ontos-side
decision. Correlate them by time and tool name.

## Smoke test {#smoke-test}

`src/scripts/mcp_gateway_smoke.py` lists the tools, calls one read-only tool and checks that a
write tool is refused. It uses the standard library only and takes the token from an
environment variable or from the Databricks CLI, never from a file.

```bash
# Direct to Ontos (needs a Databricks OAuth token for the app; PATs do not work)
export ONTOS_MCP_TOKEN="$(databricks auth token -p <profile> -o json | jq -r .access_token)"
python src/scripts/mcp_gateway_smoke.py --url https://<app-host>/mcp

# Through the gateway, token fetched by the script
python src/scripts/mcp_gateway_smoke.py --profile <profile> \
  --url https://<workspace-host>/ai-gateway/mcp-services/<catalog>.<schema>.<name>
```

Exit code 0 means every check passed. Use `--skip-write-check` with an admin-scoped token. The
write tool is called with empty arguments, so nothing can be created even if it is allowed.
Defaults: read tool `search_domains`, write tool `create_domain`; override with
`--read-tool`, `--read-args` and `--write-tool`.

## Verification {#verification}

**This recipe has to be run on a real workspace before it is treated as tested.** Use a
read-only keyless-default token and a non-admin test user. Record the result of each check.

| # | Check | Expected | Result |
|---|---|---|---|
| V1 | Register the MCP (Step 3) with the connection to the app URL | Registration succeeds and **Create & load tools** lists tools. A rejection that mentions Databricks Apps means path A is not available | _pending_ |
| V2 | Smoke test through the gateway URL as a user with `EXECUTE` | `initialize`, `tools/list`, read call: PASS | _pending_ |
| V3 | `tools/list` as the read-scoped caller | Only read tools; `create_domain` absent | _pending_ |
| V4 | Call `create_domain` as the read-scoped caller | Refused: `-32002` from Ontos, or `-32003` if tool selection excludes it | _pending_ |
| V5 | Same smoke test as a user **without** `EXECUTE` | Refused by the gateway (`-32007` or a tool result with `isError`), no Ontos audit entry | _pending_ |
| V6 | Identity: in the Ontos audit log (feature `mcp`) read the entry of V2 | Username is the signing-in user (per-user) or the service principal (shared); `auth_path` `mcp_forwarded_token` | _pending_ |
| V7 | Gateway audit: query `system.access.audit` for `mcpCall` on the MCP | One row per call with the caller, tool name and status | _pending_ |
| V8 | Add the MCP in Genie One and ask "Search Ontos for customer data products"; repeat in Genie Code; restart the app and repeat | Tool call returns results; no `Session not found` | _pending_ |
| V9 | Per-user path: two users with different Ontos roles see different results for a restricted data product | Results differ as in the Ontos UI | _pending_ |

Date, workspace type, who ran it, and any deviations: _pending_.

## Troubleshooting {#troubleshooting}

- **`-32001 The caller's identity could not be verified.`** The request reached Ontos without
  `x-forwarded-access-token` (the app has no user authorization scopes) or `current_user.me()`
  rejected it. The `IDENTITY_REJECTED` audit entry has the reason.
- **`-32001 Invalid or missing API key`** No active keyless-default token in Ontos.
- **`-32002 Missing required scope`** The keyless-default token lacks the tool's scope. This is
  the expected refusal for write tools with a read-scoped token.
- **Gateway `-32006` or a sign-in link** The caller has not signed in on the MCP sign-in page.
- **HTTP 401/403 from the app** The connection's token is not a Databricks OAuth token, or
  the identity has no `CAN USE` on the app.
- **`Session not found`** Ontos restarted or another replica answered; see check V8.

## Sources {#sources}

Public Databricks documentation relied on (read 2026-12-23):

- https://docs.databricks.com/aws/en/agents/mcp-tools/index.md
- https://docs.databricks.com/aws/en/ai-gateway/register-mcp-service.md
- https://docs.databricks.com/aws/en/ai-gateway/govern-mcp-service.md
- https://docs.databricks.com/aws/en/ai-gateway/mcp-service-reference.md
- https://docs.databricks.com/aws/en/ai-gateway/mcp-protocol-support.md
- https://docs.databricks.com/aws/en/agents/mcp-tools/authentication-networking.md
- https://docs.databricks.com/aws/en/agents/mcp-tools/custom-mcp.md
- https://docs.databricks.com/aws/en/query-federation/http.md
- https://docs.databricks.com/aws/en/genie-one/external-sources.md
- https://docs.databricks.com/aws/en/genie-code/mcp.md
- https://docs.databricks.com/aws/en/genie-agents/external-tools.md
- https://docs.databricks.com/aws/en/agents/mcp-tools/unity-ontology.md
- https://docs.databricks.com/aws/en/unity-ontology/index.md

## Cross-references {#cross-references}

- [genie-one-mcp-setup.md](genie-one-mcp-setup.md): the legacy single-credential recipe and notebook SDK cells
- [mcp-and-ask-ontos.md](mcp-and-ask-ontos.md): tokens, scopes, keyless MCP, JSON-RPC surface
- [roles-and-rbac.md](roles-and-rbac.md#permission-model): how roles and token scopes combine

_Last verified against codebase: 2026-12-23 (documentation recipe not yet run live)_
