# Authority Resolution Guide

Authority Resolution (ARF, the Authority Resolution Framework) lets you write down **who may decide what, under which conditions**, and then answer that question for a decision an agent or workflow is about to make. Each answer is deterministic, cites the clauses it applied, and can be recorded.

This guide covers the beta in Ontos 1.2.0: the concepts, the lifecycle of an Authority Relation, review and activation, the decision checks, maturity levels, permissions, and the limits of the beta. The MCP tools are in [Authority Resolution: MCP how-to](/user-docs/authority-resolution-mcp). The shared evidence schema and its setup are in [Authority Resolution: ADM schema setup](/user-docs/authority-resolution-adm-setup).

> **Beta.** Authority Resolution is marked beta in the navigation. Read [Beta limits](#beta-limits) before relying on it for a decision.

## Table of Contents

1. [Concepts](#concepts)
2. [Lifecycle of an Authority Relation](#lifecycle-of-an-authority-relation)
3. [Review and affirmations](#review-and-affirmations)
4. [Separation of duties](#separation-of-duties)
5. [Decision checks](#decision-checks)
6. [The DNA-Coefficient (decision-log only)](#the-dna-coefficient-decision-log-only)
7. [Maturity levels](#maturity-levels)
8. [Policy references](#policy-references)
9. [Resolving a decision](#resolving-a-decision)
10. [Permissions](#permissions)
11. [Not a security boundary](#not-a-security-boundary)
12. [Beta limits](#beta-limits)

---

## Concepts

An **Authority Relation (AR)** is a versioned statement of authority. It has these parts:

| Part | What it holds |
|------|---------------|
| **Actor** | The role or principal that may decide (for example, a regional approver). |
| **Action** | The governed action, as an action code (for example `approve`). |
| **Object** | What the decision acts on: a business concept, a data product or an asset. |
| **Domain context** | The scope the authority holds within, and its parameters. The scope is matched against the decision context at resolve time. The parameters (for example `threshold`) are read by checks as `ctx.<name>`. |
| **Justification** | A **policy reference**: the source document the authority rests on. It is metadata. Ontos does not enforce it (see [Policy references](#policy-references)). |
| **Checks** | The decision checks the AR owns. They run at every resolve. See [Decision checks](#decision-checks). |
| **DNA-Coefficient (decision-log only)** | A measurement of how far lived decisions diverge from the documented authority. See [The DNA-Coefficient (decision-log only)](#the-dna-coefficient-decision-log-only). |

A relation can name prerequisite relations. A resolve walks them first.

The actor, action and object describe whom and what the AR covers. A resolve doesn't compare them with the request; the checks do. To limit who may decide, write a check, for example `obj.actor_identity IN ['a@example.com']`.

## Lifecycle of an Authority Relation

An AR version moves through these statuses:

```
draft  ->  needs_review  ->  active  ->  retired
  ^            |               |
  +------------+               +-- New Version --> new draft (the active version stays as it was)
```

- **Draft.** Editable. Only a draft can change.
- **Needs review.** The version is in review. Affirmations are collected here.
- **Active.** Activated by a Read-write user other than its author (see Separation of duties). The version resolves decisions. Active versions are **immutable**: an edit needs **New Version**, which copies the version into a new draft.
- **Retired.** Taken out of service. A retired version comes back only after fresh affirmations.

Rules that apply across the lifecycle:

- **Any change to a draft's definition resets the DNA measurement and all affirmations.** Each DNA run and each affirmation stores a hash of the definition. Activation compares the hash with the current definition, so a measurement or affirmation made against an older definition never counts.
- **Activating a version retires the previous active version** of the same family.
- **New Version copies the version's checks, domains, tags, owners and metadata.** Each version is a self-contained snapshot. Changing a check on version 2 never changes version 1.
- **Delete is refused once a version has history.** A version with recorded decisions (through MCP or REST), with prerequisite rows it gave while another relation walked it (see [Decision correlation](#decision-correlation)), or one that was ever activated, cannot be deleted: the API answers 409 and the message says to retire it instead. Delete does not retire automatically. Retire the version with a status change, which keeps its history. A draft that was never activated can be deleted, and its DNA runs and evidence rows go with it.
- **Activation needs a gate: an ODRL rule or at least one enabled check.** With neither, a resolve returns `no_authority`. When a check fails definitely, the decision is refused, even if a check listed before it can't be decided.

## Review and affirmations

Before an admin can activate a version, the named reviewers must affirm it. By default the affirmations must also cover all three functions: an affirmer whose function (the affirmation's role category) is business, one whose function is technical, and one whose function is governance. An admin can relax this in the Authority Resolution settings (`authority_require_three_functions`), and then the approvals alone are enough. A resolve reports `tri_functional`: whether every function has affirmed the current definition. It is a report, not a gate: an active version keeps resolving, and the gate is the activation. Each function needs a different person: one user who matches several participant rows (by email, username or group) can affirm only one of them. Activation refused for missing functions names them (`functions_missing`).

1. The author starts a **review** from the AR detail view. Each named reviewer receives a notification.
2. A reviewer opens the review, reads the definition and the DNA result, and submits an outcome. Submitting approves the reviewer's **Asset Review** (the review runs on the `authority-relation-review-request` workflow). The request completes once every reviewer has submitted.
3. An outcome of *needs clarification* is not approval. An unknown outcome is refused and nothing is recorded.
4. Affirmations are tied to the definition hash. A later draft change resets them (see the lifecycle rules above).

The review workflow notifies the named reviewer directly. It adds no further Data Steward approval step.

## Separation of duties

These rules apply on top of the permission levels:

- **The AR's creator or last definition editor cannot affirm it.**
- **Activation needs Read-write, and the author can't activate.** A Read-write user can activate a version, unless they authored it (the author can't, unless a workspace admin or an Ontos Admin waives it on the record). Retiring, taking an active version out of service and bringing a retired one back are Admin only. Admins also set the DNA ceiling, set `app_sp` references, set the shared ADM schema and per-AR overrides, and recompute all.
- **Business roles** on affirmations are validated against the configured roles.

## Decision checks

A check is a rule the decision must satisfy. Checks are **owned by the AR version**: each check has a name, a rule, a failure message, a dimension, a weight, a direction, a clause label, an enabled flag and an order. No Compliance Checks row backs it. The same Compliance DSL engine evaluates it.

### Add check

In the AR editor, **Add check** offers three sources:

1. **New.** Write the check in the AR, with the rule builder or as a raw rule.
2. **From an ARF template.** A small set shipped with Ontos, defined in code. See [Template request parameters](#template-request-parameters).
3. **Copy from Compliance.** Copies any visible Compliance Check's rule into the AR, with a "copied from" note. There is **no live link**: a later change to the Compliance Check does not reach the AR. This needs Compliance read permission. AR authors need no Compliance permission for the other two sources.

"Save to the Compliance library" arrives in 1.3.0.

A check must be one complete rule. Text after a complete expression is refused on save: `obj.value <= 0.15 obj.escalated = TRUE` would otherwise check only `obj.value <= 0.15`. A stored check like that makes a resolve answer `conflict` until it is fixed. A number and its text form are the same value in a check (`'1234'` equals `1234`), so a list such as `ctx.blocked` matches an `object_id` whichever form either side has.

### Templates

| Template | Rule | Notes |
|----------|------|-------|
| MFA required | `obj.mfa_verified = True` | Request param `mfa_verified`. |
| No segregation-of-duties conflict | `obj.sod_conflict = False` | Request param `sod_conflict`. |
| Amount within threshold | `obj.value <= ctx.threshold` | Needs a `threshold` parameter in the AR's domain context. Without it the verdict is `conflict`. |
| No self-grant | `LOWER(obj.grantee) != LOWER(obj.actor_identity)` | A missing grantee or actor makes the verdict `indeterminate`. The comparison ignores case and surrounding spaces, and a grantee that names the caller by username counts as the caller. Another person's username isn't mapped to their email, so send both in the same form. |
| Justification reference within its validity window | `policy_ref.cited = True AND policy_ref.expired = False` | Enforced at every resolve when added as a decision check. To report instead of block, use it as a **Maturity gate** (see below). |

A **co-sign** is not a check. It is a **duty** (the decision is *conditional* until the co-signer acts), so it is written in the ODRL rule editor. Its unmet duties come back as `pending_duties`.

### Validity window as a Maturity gate

The justification-window template is the one to run on a schedule. Scheduled Compliance runs do not cover ARs, so a Maturity gate using that rule is how you see which ARs cite an expired policy reference, without blocking any decision. Maturity evaluation then lists those ARs; no decision changes.

## The DNA-Coefficient (decision-log only)

The DNA-Coefficient (decision-log only) measures whether the documented authority matches lived practice. It is computed from the **observed decisions** in the AR's evidence slice, read from the shared ADM schema (see [ADM schema setup](/user-docs/authority-resolution-adm-setup)). It measures the **decision log only**: every DNA run and the API report `instruments: ["decision_log"]`. Verifiable (signed) decisions are 1.3.0, so the coefficient is not evidence of what was signed.

- **Position** (signed, −1 to +1). A weighted signed mean per dimension, and a combined position. The sign says which way decisions diverge: positive or negative.
- **Magnitude** (0 to 1). The share of sampled decisions that diverge on **any** weighted check, counted per decision row. Divergences do not cancel out.
- **Ceiling.** The activation ceiling is an Admin-set limit on the **magnitude**. An AR above its ceiling cannot be activated. The default ceiling is 0.3.
- **Maximum age.** A measurement older than the AR's maximum age (the AR's own `dna_max_age_days`, else the app setting `authority_dna_max_age_days`, 90 days by default) no longer supports an approval. The resolve becomes `conditional` with the pending duty `remeasure_dna`; measuring again fulfils it. The resolve records the measurement's age and the maximum in its provenance (`dna_freshness`). Only an Admin can set the AR's maximum.
- **Policy references re-measure.** A change to a cited reference's validity window, or a newer version of it coming into effect (its window has started), means the AR's measurement is stale: the resolve becomes conditional on `remeasure_dna`, and activation is refused (`policy_changed`) until the next measurement. Creating a draft version changes nothing for the ARs that cite the current one. Each affected active AR gets a timeline entry.
- **Structural score.** Shown for information. It does not gate anything. It checks five essentials of the definition (a documented basis, a governed object, a declared evidence slice, an enabled check or rule, an approver). Each DNA run keeps the score with the items missing, and each recorded decision keeps the same breakdown in its provenance (`structural`).
- **Display.** Two dimensions are one −1..+1 line with a marker per dimension and the combined marker. Three or more dimensions are shown as bars.

Checks with weight 0 are informational: they are reported but do not affect the position or the magnitude.

Sampling is deterministic. The same evidence snapshot, AR id, version and window produce the same sample. A DNA run records how many decisions were sampled and whether the read was truncated. Each run also discloses what the sample holds: the sampled observations by observation status (every status, REPORTED, CORROBORATED, DISPUTED and any other, counted as they are), the observations left out of the measurement (not DNA-contributing, including those with no flag, and out of scope), and the rows a check could not read (missing an operand, with the unknown-actor and fact-gap rows as context that may overlap it). Disputed evidence is counted, not hidden; the disclosure does not change which rows are sampled.

DNA reads `fact.*` names and identity links as of each event's time, so a historical decision is measured against the entitlements, roles and identity links that held then.

A schedule (cron) is validated when it is set or changed; an unchanged schedule is not re-validated on save. The scheduled recompute skips an AR whose schedule is invalid (reported as `invalid_schedule`) and skips retired ARs.

## Maturity levels

Maturity is a level the AR reaches by meeting the gates of each level. The seeded levels are:

| Level | Name | Gates |
|-------|------|-------|
| L1 | Documented | The AR has a name. |
| L2 | Object-Resolved | The relation names the object it governs. |
| L3 | DNA-Measured | Evidence is bound and the DNA-Coefficient (decision-log only) is measured. |
| L4 | N-Functionally-Affirmed | The DNA-Coefficient (decision-log only) is within its ceiling, **every required approver** has affirmed the current definition (fully affirmed), and **each function** (business, technical, governance) has an affirmer (affirmed by each function). |

Affirmations count only against the current definition hash, so an affirmation of an older definition does not count. An affirmation's function is its role category. Without the L4 gates, the AR stays at L3.

Maturity gates are Compliance-style checks. They report whether an AR meets a level; they do not block decisions unless a gate is also added as a decision check.

## Policy references

A policy reference points at the source document an authority rests on: the name, an external id, a description, a version, valid-from and valid-to dates, an optional URL and an owner team.

- **References are shared.** One reference, one record per source-document version, can be cited by many ARs. The **cited-by** list shows which ARs cite it.
- **References are metadata, with one configurable gate.** Nothing is approved or blocked by a reference's status, and there is no approve or withdraw step. What an expired, not-yet-valid or superseded reference does to a decision is the **policy-basis enforcement** setting (Settings › Maturity Levels, Authority Resolution settings; the default is `conditional`):
  - `off`: the reference's validity is ignored when deciding.
  - `conditional` (default): an approval on a bad basis becomes `conditional`. An AR that cites no reference gets the duty `cite_or_confirm_basis`; an expired, not-yet-valid or superseded reference gets `confirm_basis_exception`. An Admin accepts the basis problems with a recorded exception, which fulfils the duty. A new problem (for example a newer version of the reference coming into effect) needs a new exception. The exception needs a reason, and the Admin records it from the AR details view. An AR that cites no reference needs a citation or a recorded exception too.
  - `strict`: a bad basis, or no reference at all, refuses the decision with `no_authority` and a coded `reason_code` (`basis_expired`, `basis_not_yet_valid`, `basis_superseded` or `basis_uncited`). A recorded exception does not lift the refusal.

  An Admin can set a different mode on one AR. The decision records the basis check in its provenance (`basis`: the mode, the problems and what the gate did).
- **Editing and deleting.** Create, edit and delete need Read-write. A reference cited by any AR version cannot be deleted (409, `authority_policy_in_use`); remove the citations first.
- **Clause labels are free text.** Decision reasons cite the clause as `[ref version §x]`. Ontos does not validate the label against the source document.
- **Expiry is exposed to checks.** `policy_ref.cited`, `policy_ref.valid_from`, `policy_ref.valid_to` and `policy_ref.expired` are readable by checks. A check can also enforce the window per AR: add the window template as a decision check (enforced at resolve) or as a Maturity gate (reported).
- **The approvers verify the reference themselves** by reading the document and checking it against the AR's values.

## Resolving a decision

A resolve takes the AR (id or slug), the decision parameters and a **context**, and returns one verdict:

| Verdict | Meaning |
|---------|---------|
| `approved` | Every check and the scope passed; no duty is pending. |
| `conditional` | Permitted once the listed `pending_duties` are fulfilled (for example, a co-approval). Ontos reports the duties; it doesn't hold the action back. The caller must not act until they are fulfilled. To refuse instead, use `strict` policy-basis enforcement. |
| `denied` | A check failed. The response gives the reason. |
| `indeterminate` | Not approved and not refused. A request field a rule reads was absent, so the rule could not be decided. `missing_fields` names the fields. Supply them and resolve again, or escalate. An unanswered prohibition or constraint lands here, not in `denied`. |
| `no_authority` | No active AR matches, or the context is outside the AR's scope. A missing context key counts as outside scope. Defer to a human. |
| `conflict` | The AR is misconfigured: a parameter the AR needs is missing (for example `ctx.threshold`), a rule is malformed, the prerequisite chain has a cycle, or a prerequisite itself resolves to a conflict. The caller cannot fix it by sending more context. Escalate to the AR owner: fix the AR, do not retry with more context. |

The response lists the scope checks (`scope_check`), the prerequisite relations walked (`prerequisite_chain`) and where each value came from (`resolved_refs`). A resolve is recorded only for a caller with Use (see [Permissions](#permissions)).

`fact_gaps` lists why a fact a rule read could not be read, as codes (`no_schema`, `no_identity`, `identity_unverified`, `no_entitlement`, `no_role`, `read_failed`). The [ADM schema setup](/user-docs/authority-resolution-adm-setup#facts-available-to-checks) explains each code. Who sees what: the codes about the person (`no_identity`, `identity_unverified`, `no_entitlement`, `no_role`) and the reason of a check that read that person's facts go only to a caller with Use, or to the person the request names (`actor_identity` is the caller). Anyone else gets those codes left out and a generic reason, so a Read-only caller can't probe another person's identity link or entitlement; `no_schema` and `read_failed` stay visible, because they are about the AR's setup. The verdict itself is always returned, and the recorded decision keeps everything. `reads_facts` in the result (and on each prerequisite hop) says whether a person's facts were read. The decisions list on the AR applies the same rule per decision.

Context adds keys to the request but never overrides a typed field the caller set (for example `value` or `action`). `ctx.*` values come only from the AR's domain-context parameters: request keys in the `ctx`, `req`, `ref_` and `policy_ref` namespaces are dropped.

### Decision correlation

A decision can name its agent case, the decision it follows, and its trace and span. The four ids are `case_id`, `parent_decision_id`, `trace_id` and `span_id`. Each is optional. A value is letters, digits and `. _ : / -`, at most 128 characters; a blank value counts as absent, and any other bad value is refused with a 400 that names the field. Send them at the top level of the request. A correlation key in `context` or `params` is dropped and never reaches the rule.

- **Recorded for a caller with Use.** A recorded resolve keeps the ids on its decision, and the response's `decision_id` is that row (null when nothing was recorded). A Read-only resolve or dry run checks the ids' shape only and looks up no parent, so it cannot tell which decision ids exist.
- **Parent.** `parent_decision_id` must name an existing decision that is not an evidence row, and that belongs to the same case. A decision with a parent and no case of its own takes the parent's case. A decision that names a case other than its parent's, including any case when the parent has none, is refused with a 400 that names `parent_decision_id`, and nothing is recorded. A decision with no case may name a parent that has no case; neither row is in a case.
- **Prerequisite rows.** Each prerequisite a recorded resolve walks is written as its own decision, with source `prerequisite`, under the decision that walked it (`parent_decision_id`). Nested walks form a tree. A prerequisite row carries the case, trace, span and requester of the walk, and it does not count in that relation's usage counters. The decision list of the relation that was walked shows these rows too, and that relation can't be deleted while it has any.
- **Span.** A span names one resolve call made by the caller. The prerequisite rows of that call carry the same span as their top decision; the tree is in `parent_decision_id`.
- **Requester.** A row that has a case or a parent also records `requested_by`: the identity of the caller who authenticated. The server sets it; a `requested_by` key in the request is ignored. Any caller with Use can link a decision into a case another agent started, by naming one of its decisions, and nothing blocks that. `requested_by` shows who did it, so a case's owner can review the links. A row with only a trace id has no requester. Decisions recorded before this field existed have none.
- **Dry runs** check the ids the same way as a resolve and write no rows.
- **Listing a case.** `GET /api/authority/decisions?case_id=...` returns the case's decisions across relations as a chain: each parent before its children, roots and siblings oldest first. `limit` (default 200, at most 500) and `offset` page through it. The response is `{"decisions": [...], "total": n, "has_more": bool}`; `total` counts the whole case, and `has_more` is true while more rows follow the page. Each row in `decisions` carries `case_id`, `parent_decision_id`, `trace_id`, `span_id` and `requested_by`. The listing is Read-only, like a relation's decision list.
- **Cost of a page.** Putting the chain in order needs every row's id and parent, so each page reads those columns (id, parent and creation time) for the whole case and then loads the full rows of its own page only. The cost of a page therefore grows with the size of the case, and the listing has no cap on it. Ordering the chain in the database (a recursive query) would remove that cost; it is not done.

## Permissions

The feature is `authority-resolution` in Settings › Roles. Five levels:

| Level | What it can do |
|-------|----------------|
| **None** | No access. |
| **Read-only** | View ARs, policy references, decisions and DNA runs. Resolve and test only as yourself: the actor must be you (a blank actor means you). A resolve is not recorded. Naming anyone else is refused, and the refusal names the level Use. |
| **Use** | Everything in Read-only, but resolve for anyone and record the resolve, and see the fact details of the people a resolve reads. No authoring, DNA runs, reviews or affirmations, and no test of someone else's draft. Use is not granted by default. |
| **Read-write** | Everything in Use, plus: author drafts, run DNA, re-evaluate maturity, start and submit reviews and affirmations, test any AR, activate a version (not one you authored), use the MCP write tools. |
| **Admin** | Everything in Read-write, plus: retire, take an active version out of service, bring a retired version back, set the DNA ceiling, set `app_sp` references, set the shared ADM schema and per-AR overrides, set the policy-basis enforcement (app-wide and per AR), record or withdraw a basis exception, delete ARs, recompute all. |

Separation of duties applies on top of these levels (see above).

Default grants for new installs, and the grant migration for existing installs:

| Role | Level |
|------|-------|
| Admin | Admin |
| Data Governance Officer | Admin |
| Data Steward | Read-write |
| Security Officer | Read-only |
| Data Producer | Read-only |
| Data Consumer | Read-only |

The migration grants these levels only to a seeded role that still matches a definition Ontos shipped. A role an administrator changed is left as it is (a warning is logged), and a level already set is never lowered. No role gets Use by default: give it to agent service principals and to roles that resolve decisions for other people (Settings › Roles).

## Not a security boundary

Authority Resolution gives **decisions to cooperating agents and workflows**. It does not enforce access in Unity Catalog, in the warehouse or in any downstream system. An agent that ignores the verdict can still act. Use the verdict as a gate in the process that calls it.

The `actor_identity` an agent passes is a **claim**. Ontos checks it against `source_identity_map` only when the link is **VERIFIED**. An unknown or ambiguous actor fails closed. Anything else is taken as the caller says it is.

## Beta limits

- **Single DNA instrument.** The DNA-Coefficient (decision-log only) is measured from the decision log only. Verifiable (signed) decisions are 1.3.0.
- **Cross-domain object resolution is not validated.** `arf:resolvesTo` across process, system and real-world identifiers is not checked. The object binds to an Ontos catalog object or a business concept only. Validate the binding before production use.
- **Delegations match at role level only.** There is no sub-delegation depth and no walk up the parent chain yet. A delegated authority matches on the role named, not on who delegated it.
- **One instrument gates activation.** The decision log is the only instrument, and it alone gates activation. Recommend the beta only for restricted, risk-assessed use, with the three-function affirmation in place.
- **No historical DNA reproduction.** A past DNA run cannot be reproduced yet; the run records its basis, but it is not re-executed.
- **No AR chains yet.** Chains of relations, document extraction and signed decision tokens are 1.3.0.
- **Policy references are metadata.** Only the policy-basis gate reads their validity (see [Policy references](#policy-references)). Enforcing them through approval and lifecycle gates is 1.3.0.
- **Maximum age is not triggered by roles or entitlements.** A change to an ADM role or entitlement does not re-measure an AR; only the maximum age and a policy-reference change do. Role and entitlement events are 1.3.0.
- **Fact gaps fail closed.** Facts that are absent or fail to read are UNKNOWN at resolve time, and a rule that reads one does not pass. Gap codes are returned as `fact_gaps` in the resolve result and in MCP output (see the [ADM schema setup](/user-docs/authority-resolution-adm-setup#facts-available-to-checks)); the codes about the person only to a caller with Use or that person. The fact reads of one resolve share a 10-second budget of their own; a read past it is `read_failed`.
- **Three or more dimensions are bars, not a radar chart.**
- **Translations are pending** for non-English locales. Strings without a translation show the English text.

---

## Template request parameters

The shipped ARF templates read these request fields. Pass them in `context` (MCP `resolve_authority`) or in the request body of the resolve route. Context keys are added to the request; a typed field the caller already set is not overwritten.

| Template | Request fields read | AR parameters read |
|----------|--------------------|--------------------|
| MFA required | `mfa_verified` (boolean) | none |
| No segregation-of-duties conflict | `sod_conflict` (boolean) | none |
| Amount within threshold | `value` (number) | `ctx.threshold` |
| No self-grant | `grantee`, `actor_identity` | none |
| Justification reference within its validity window | none | `policy_ref.*` (from the AR's cited reference) |

A decision that uses the co-sign duty reads `cosign_present` (boolean) on the request.
