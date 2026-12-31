# Authority Resolution: MCP how-to

This page is for an agent or workflow outside Ontos that asks Ontos whether a decision is authorized. It covers the five Authority Resolution tools, the scopes they need, what a recorded decision requires, and example calls.

For what the verdicts mean and how ARs are authored, read the [Authority Resolution Guide](/user-docs/authority-resolution-guide). For the evidence schema behind the DNA-Coefficient (decision-log only), read the [ADM schema setup](/user-docs/authority-resolution-adm-setup).

> **Beta.** The tool names and arguments are stable for 1.2.0. Verdicts and their meanings are described in the guide.

## Tools

| Tool | Scope | Feature level | Purpose |
|------|-------|---------------|---------|
| `resolve_authority` | `authority:read` or `authority:use` | Read-only (self only); Use to resolve for others and record | Resolve a decision against one AR. |
| `find_authority_for_concept` | `authority:read` (or `authority:use`, `authority:write`) | Read-only; dry runs only as the caller below Use | Find which AR governs a decision about a business concept. |
| `get_authority_relation` | `authority:read` (or `authority:use`, `authority:write`) | Read-only | Fetch one AR: status, maturity, DNA-Coefficient (decision-log only), affirmations. |
| `get_agent_contract` | `authority:read` (or `authority:use`, `authority:write`) | Read-only | The integration contract of one AR: the tool stanzas, the request fields its rules read, the duties and the prompt fragment. |
| `compute_dna_coefficient` | `authority:write` | Read-write | Recompute the DNA-Coefficient (decision-log only) of an AR from its evidence. |

### `resolve_authority`

Arguments:

| Argument | Required | Type | Meaning |
|----------|----------|------|---------|
| `ar_id` | yes | string | AR id or slug. A slug resolves to the family's active version. |
| `actor_identity` | no | string | The principal making the decision. A claim unless verified (see below). |
| `action` | no | string | The governed action, for example `approve`. |
| `object_id` | no | string | Identifier of the object the decision acts on. |
| `value` | no | number | Numeric value for threshold checks. |
| `cosign_present` | no | boolean | Whether a required co-sign is present. |
| `escalated` | no | boolean | Whether an over-threshold value was escalated. |
| `context` | no | object | Decision context checked against the AR's scope and read by checks. |

Example:

```json
{
  "ar_id": "trade-promotion-budget-approval",
  "actor_identity": "a.rivera@example.com",
  "action": "approve",
  "object_id": "promo-2026-117",
  "value": 0.12,
  "cosign_present": true,
  "context": { "market": "DE", "legal_entity": "LE-01" }
}
```

`context` adds keys to the request. It never overrides a typed field you set (here `value` and `action` win over any `context` entry of the same name).

The checks read request fields as `obj.<field>`: `obj.value`, `obj.market`, `obj.mfa_verified`, and so on. A **threshold is not a request field.** It is a parameter of the AR (`ctx.threshold`), set by its author on the AR's domain context. A caller cannot supply it: a `threshold` key in the request is dropped, and an AR without that parameter returns `conflict`.

Response (abridged; the fields below are the ones a caller acts on):

```json
{
  "verdict": "conditional",
  "reason": null,
  "relation_id": "3f1c0a52-...",
  "relation_slug": "trade-promotion-budget-approval",
  "relation_version": "1.2.0",
  "dna_magnitude": 0.04,
  "dna_direction": "positive",
  "pending_duties": [{ "...": "the duty the decision is waiting on" }],
  "scope_check": [{ "...": "one entry per scope operand" }],
  "prerequisite_chain": [],
  "resolved_refs": [{ "...": "where each AR field value came from" }],
  "policy": { "...": "the cited policy reference as it stood at decision time" },
  "fact_gaps": []
}
```

`fact_gaps` lists why a fact a rule read could not be read (`no_schema`, `no_identity`, `identity_unverified`, `no_entitlement`, `no_role`, `read_failed`). A fact gap makes the verdict `indeterminate` (not approved, not refused), and these codes explain it. Who sees what: the codes about the person (`no_identity`, `identity_unverified`, `no_entitlement`, `no_role`) and the reason of a check that read that person's facts go only to a caller with Use, or to the person the request names (`actor_identity` is the caller). Anyone else gets those codes left out and a generic reason, so a Read-only caller can't probe another person's identity link or entitlement; `no_schema` and `read_failed` stay visible, because they are about the AR's setup. The verdict itself is always returned, and the recorded decision keeps everything. `reads_facts` in the result (and on each prerequisite hop) says whether a person's facts were read.

Whether a decision was recorded is not in the body. A recorded resolve appears in the AR's decision list (`GET /api/authority/relations/{relation_id}/decisions`). Each row names its channel in `source`: `mcp` for the MCP tool, `rest` for the REST resolve route. The optional `?source=` filter returns one channel; `?source=mcp` no longer includes REST-recorded decisions. Rows recorded before the REST channel was named stay `mcp`.

The `verdict` is one of:

| Verdict | Act on it |
|---------|-----------|
| `approved` | Proceed. |
| `conditional` | Proceed only after every item in `pending_duties` is done. |
| `denied` | Stop. `reason` says which check failed. |
| `indeterminate` | Not approved, and not refused: a request field the rule reads was missing. `missing_fields` names them. Supply them and resolve again, or escalate. |
| `no_authority` | No active AR matches, or the context is outside its scope. Defer to a human. |
| `conflict` | The AR is misconfigured. Causes: a parameter the AR needs is missing, a rule is malformed, the prerequisite chain has a cycle, or a prerequisite resolves to a conflict. Do not retry with more context; escalate to the AR owner. |

`reason` is set for `denied`, `indeterminate`, `no_authority` and `conflict`. Clauses that were applied are cited in the reason as `[ref version §x]`.

### `find_authority_for_concept`

Use it when you do not know the AR id.

```json
{
  "concept_iri": "https://example.com/concepts/promotion",
  "context": { "brand": "Brand A", "market": "DE" },
  "domains": ["Trade Promotions"],
  "request": { "action": "approve", "value": 0.12 }
}
```

The response ranks candidates with match scores, domain overlap and unmet prerequisites. `resolved` is the AR slug to pass to `resolve_authority`, and it is set only when exactly one AR applies. Otherwise `reason` is `ambiguous`, `prerequisites_unmet` or `no_authority`. Pick from the candidates or defer to a human. `prerequisites_checked` is false when the dry run was skipped (a caller with no identity, such as a keyless API key). Then a single candidate isn't `resolved`: `reason` is `prerequisites_unchecked`, since one of its prerequisites might still deny.

### `get_authority_relation`

```json
{ "ar_id": "trade-promotion-budget-approval" }
```

Returns the AR with its status, maturity level, DNA-Coefficient (decision-log only) fields and affirmations.

### `get_agent_contract`

```json
{ "ar_id": "trade-promotion-budget-approval" }
```

Returns what an agent needs to call this AR, generated from the AR's current definition:

- `tools`: the `resolve_authority` stanza (and `find_authority_for_concept` when a business concept is linked to the AR; a keyless API key gets no `resolve_authority` stanza, see below): the argument names, which are required, and an example call built from the AR's scope. A scope on a typed operand (`arf:value`, `arf:actor`, `arf:action`, `arf:objectId`, `arf:cosignPresent`, `arf:escalated`) is that argument; any other scope key is sent in `context`. `find_authority_for_concept` has no typed arguments and reads the scope from `context` only, so its example keeps the scope values there. The example's `ar_id` is the slug only when this version is the family's active one; for any other version it is that version's id, so the call reaches the version the contract describes.
- `request_fields`: the fields the AR's rules and checks read, with the type inferred from the rule and whether to send each as an argument or in `context`.
- `ar_parameters` and `server_supplied`: what the AR sets itself (for example `ctx.threshold`) and what Ontos reads on its own (`policy_ref.*`, `fact.*`). Do not send these.
- `duties`: the duties a `conditional` verdict can carry.
- `policy`: the cited policy reference and which verdicts its validity can return.
- `prompt`: a system-prompt fragment that says how to act on each verdict.
- `warnings`: what to check before wiring an agent, as readable sentences. `warning_details` has the same warnings as `{code, message, params}`, so a UI can translate them by `code`.

It records nothing. A caller with Read-only on the feature gets the same answer, except for the concept links and the `find_authority_for_concept` stanza. Those need Read-only on Semantic Models too (as `/api/semantic-links` does), so a caller without it gets neither. For an AR whose chain resolves as the app SP, only an Admin gets them (as `find_authority_for_concept` leaves that AR out for others). A keyless API key (no identity, no Use) is not offered `resolve_authority`, so its contract has no resolve stanza, and its `prompt` says the key cannot resolve, to hand the decision to a caller that can, and leaves out the scope values and request fields a resolve is sent with. `find_authority_for_concept` is still offered to it for the concept lookup. The REST route is `GET /api/authority/relations/{relation_id}/agent-contract`.

### `compute_dna_coefficient`

```json
{ "ar_id": "trade-promotion-budget-approval" }
```

Re-evaluates the AR's criteria against the observed decisions in its evidence slice and returns the run: `status`, `sampled_count`, `divergent_count`, `magnitude`, `direction`, `per_dimension_scores`, and `error_message` when the run failed. It also updates the AR's cached DNA values and stores a run record. Use it when evidence has landed or the criteria changed and the cached value may be stale.

## Scopes and levels

An MCP token carries scopes. Matching is exact: a token's scope list must contain the tool's scope, or `*`, or the wildcard `<prefix>:*`. `authority:use` and `authority:write` each also cover `authority:read` for the authority read tools, so a token with only `authority:use` can resolve and look relations up. `authority:write` does **not** cover the other tools' read scopes.

- `authority:read` lets a token call the four read tools.
- `authority:use` lets a token call `resolve_authority` and record its decisions (with the Use level), and call the read tools too.
- `authority:write` lets a token call the read tools and `compute_dna_coefficient`, and record resolves.
- `authority:*` includes all of these.
- `*` includes everything.

Scopes only narrow what a token may do. The user behind the token also needs the feature level (Read-only for the read tools, Use to resolve for others or record, Read-write for the write tool). See the [Permissions section](/user-docs/authority-resolution-guide#permissions) of the guide. An API key with no user behind it (no forwarded user token) has no identity and no role: it gets Read-only on Authority Resolution whatever its scopes, so it can look relations up but not resolve, record or recompute. `tools/list` doesn't offer it `resolve_authority`, and its `find_authority_for_concept` ranks the candidates without the prerequisite dry run (the response says `prerequisites_checked: false`, and never sets `resolved`). An agent that records decisions signs in as a principal that holds Use.

## Recording a decision

`resolve_authority` returns a verdict for every caller. It **records** the decision (a row in the decision log) only when all three hold:

1. The token can call the tool: it has `authority:read`, `authority:use`, `authority:*` or `*`.
2. The token allows recording: no token restriction (Ask Ontos), or the token has `authority:use`, `authority:write`, `authority:*` or `*`.
3. The user has **Use** on `authority-resolution` (Read-write includes it).

So a recorded resolve needs a token that can record (`authority:use` or `authority:write`, or `authority:*`, or `*`) and the Use level. A read-scoped token never records, even for a user with Use or Read-write.

A read-only caller resolves only as itself: `actor_identity` must be the caller (a blank one means the caller, matched by email or username). A read-only caller gets the verdict without a record, and naming anyone else is refused with a 403 that names the required level Use. A caller can also pass `record=false` on the REST route to get a verdict without a row.

## Identity

`actor_identity` is what the calling agent says the principal is. Ontos maps it to an entity through `source_identity_map`, and uses the mapping only when the link is **VERIFIED**. An unknown or ambiguous actor fails closed: checks that depend on identity do not pass. Treat `actor_identity` as a claim unless your own system has verified it.

## Errors

Failures return a coded error with a message and, for server errors, an error id to quote to an administrator. Check the `error` field and the HTTP status before reading the verdict.

## Not a security boundary

A verdict is an input to the calling agent or workflow. It does not stop a downstream system from acting, and Ontos does not enforce it in Unity Catalog. See [Not a security boundary](/user-docs/authority-resolution-guide#not-a-security-boundary).
