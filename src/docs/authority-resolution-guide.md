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
6. [The DNA-Coefficient](#the-dna-coefficient)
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
| **DNA-Coefficient** | A measurement of how far lived decisions diverge from the documented authority. See [The DNA-Coefficient](#the-dna-coefficient). |

A relation can name prerequisite relations. A resolve walks them first.

## Lifecycle of an Authority Relation

An AR version moves through these statuses:

```
draft  ->  needs_review  ->  active  ->  retired
  ^            |               |
  +------------+               +-- New Version --> new draft (the active version stays as it was)
```

- **Draft.** Editable. Only a draft can change.
- **Needs review.** The version is in review. Affirmations are collected here.
- **Active.** Admin activation. The version resolves decisions. Active versions are **immutable**: an edit needs **New Version**, which copies the version into a new draft.
- **Retired.** Taken out of service. A retired version comes back only after fresh affirmations.

Rules that apply across the lifecycle:

- **Any change to a draft's definition resets the DNA measurement and all affirmations.** Each DNA run and each affirmation stores a hash of the definition. Activation compares the hash with the current definition, so a measurement or affirmation made against an older definition never counts.
- **Activating a version retires the previous active version** of the same family.
- **New Version copies the version's checks, domains, tags, owners and metadata.** Each version is a self-contained snapshot. Changing a check on version 2 never changes version 1.
- **Delete with decisions retires the relation instead.** The decision history stays intact.
- **Activation needs at least one enabled check.** With no enabled check, a resolve returns `no_authority`.

## Review and affirmations

Before an admin can activate a version, the named reviewers must affirm it.

1. The author starts a **review** from the AR detail view. Each named reviewer receives a notification.
2. A reviewer opens the review, reads the definition and the DNA result, and submits an outcome. Submitting approves the reviewer's **Asset Review** (the review runs on the `authority-relation-review-request` workflow). The request completes once every reviewer has submitted.
3. An outcome of *needs clarification* is not approval. An unknown outcome is refused and nothing is recorded.
4. Affirmations are tied to the definition hash. A later draft change resets them (see the lifecycle rules above).

The review workflow notifies the named reviewer directly. It adds no further Data Steward approval step.

## Separation of duties

These rules apply on top of the permission levels:

- **The AR's creator or last definition editor cannot affirm it.**
- **Activation is Admin only.** Admins can activate and retire, approve or withdraw policy references, set the DNA ceiling, set `app_sp` references, set the shared ADM schema and per-AR overrides, and recompute all.
- **Business roles** on affirmations are validated against the configured roles.

## Decision checks

A check is a rule the decision must satisfy. Checks are **owned by the AR version**: each check has a name, a rule, a failure message, a dimension, a weight, a direction, a clause label, an enabled flag and an order. No Compliance Checks row backs it. The same Compliance DSL engine evaluates it.

### Add check

In the AR editor, **Add check** offers three sources:

1. **New.** Write the check in the AR, with the rule builder or as a raw rule.
2. **From an ARF template.** A small set shipped with Ontos, defined in code. See [Template request parameters](#template-request-parameters).
3. **Copy from Compliance.** Copies any visible Compliance Check's rule into the AR, with a "copied from" note. There is **no live link**: a later change to the Compliance Check does not reach the AR. This needs Compliance read permission. AR authors need no Compliance permission for the other two sources.

"Save to the Compliance library" arrives in 1.3.0.

### Templates

| Template | Rule | Notes |
|----------|------|-------|
| MFA required | `obj.mfa_verified = True` | Request param `mfa_verified`. |
| No segregation-of-duties conflict | `obj.sod_conflict = False` | Request param `sod_conflict`. |
| Amount within threshold | `obj.value <= ctx.threshold` | Needs a `threshold` parameter in the AR's domain context. Without it the check fails closed. |
| No self-grant | `obj.grantee != obj.actor_identity` | A missing grantee or actor fails the check. |
| Justification reference within its validity window | `policy_ref.cited = True AND policy_ref.expired = False` | Enforced at every resolve when added as a decision check. To report instead of block, use it as a **Maturity gate** (see below). |

A **co-sign** is not a check. It is a **duty** (the decision is *conditional* until the co-signer acts), so it is written in the ODRL rule editor. Its unmet duties come back as `pending_duties`.

### Validity window as a Maturity gate

The justification-window template is the one to run on a schedule. Scheduled Compliance runs do not cover ARs, so a Maturity gate using that rule is how you see which ARs cite an expired policy reference, without blocking any decision. Maturity evaluation then lists those ARs; no decision changes.

## The DNA-Coefficient

The DNA-Coefficient measures whether the documented authority matches lived practice. It is computed from the **observed decisions** in the AR's evidence slice, read from the shared ADM schema (see [ADM schema setup](/user-docs/authority-resolution-adm-setup)).

- **Position** (signed, −1 to +1). A weighted signed mean per dimension, and a combined position. The sign says which way decisions diverge: positive or negative.
- **Magnitude** (0 to 1). The share of sampled decisions that diverge on **any** weighted check, counted per decision row. Divergences do not cancel out.
- **Ceiling.** The activation ceiling is an Admin-set limit on the **magnitude**. An AR above its ceiling cannot be activated. The default ceiling is 0.3.
- **Structural score.** Shown for information. It does not gate anything.
- **Display.** Two dimensions are one −1..+1 line with a marker per dimension and the combined marker. Three or more dimensions are shown as bars.

Checks with weight 0 are informational: they are reported but do not affect the position or the magnitude.

Sampling is deterministic. The same evidence snapshot, AR id, version and window produce the same sample. A DNA run records how many decisions were sampled and whether the read was truncated.

A DNA run does not evaluate `fact.*` names for each historical event (see [Beta limits](#beta-limits)).

## Maturity levels

Maturity is a level the AR reaches by meeting criteria. Level 4 requires **three affirmations**: a business, a technical and a governance affirmer. Without all three, an AR is capped at level 3. This affirmation rule is being implemented in the current beta build, so check the level shown on the AR against this rule when you rely on it.

Maturity gates are Compliance-style checks. They report whether an AR meets a level; they do not block decisions unless a gate is also added as a decision check.

## Policy references

A policy reference points at the source document an authority rests on: the name, an external id, a description, a version, valid-from and valid-to dates, an optional URL and an owner team.

- **References are shared.** One reference, one record per source-document version, can be cited by many ARs. The **cited-by** list shows which ARs cite it.
- **References are not enforced.** Nothing is approved, nothing is blocked. An expired or withdrawn reference does not stop a resolve on its own.
- **Clause labels are free text.** Decision reasons cite the clause as `[ref version §x]`. Ontos does not validate the label against the source document.
- **Expiry is exposed to checks.** `policy_ref.cited`, `policy_ref.valid_from`, `policy_ref.valid_to` and `policy_ref.expired` are readable by checks. Enforcing expiry is the author's choice per AR: add the window template as a decision check (enforced at resolve) or as a Maturity gate (reported).
- **The approvers verify the reference themselves** by reading the document and checking it against the AR's values.

## Resolving a decision

A resolve takes the AR (id or slug), the decision parameters and a **context**, and returns one verdict:

| Verdict | Meaning |
|---------|---------|
| `approved` | Every check and the scope passed; no duty is pending. |
| `conditional` | Permitted once the listed `pending_duties` are fulfilled (for example, a co-approval). |
| `denied` | A check failed. The response gives the reason. |
| `no_authority` | No active AR matches, or the context is outside the AR's scope. A missing context key counts as outside scope. Defer to a human. |
| `conflict` | A check needs a context parameter the AR does not have, for example `ctx.threshold` is missing. Fix the AR or the context. |

The response lists the scope checks (`scope_check`), the prerequisite relations walked (`prerequisite_chain`) and where each value came from (`resolved_refs`). A resolve is recorded only for a caller with write access (see [Permissions](#permissions)).

Context adds keys to the request but never overrides a typed field the caller set (for example `value` or `action`).

## Permissions

The feature is `authority-resolution` in Settings › Roles. Four levels:

| Level | What it can do |
|-------|----------------|
| **None** | No access. |
| **Read-only** | View ARs, policy references, decisions and DNA runs. Resolve. A resolve is not recorded. |
| **Read-write** | Everything in Read-only, plus: author drafts, run DNA, start and submit reviews and affirmations, record resolves, use the MCP write tools. |
| **Admin** | Everything in Read-write, plus: activate and retire, approve or withdraw policy references, set the DNA ceiling, set `app_sp` references, set the shared ADM schema and per-AR overrides, delete ARs, recompute all. |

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

The migration fills a level only where the role has none. It does not overwrite a level an administrator set.

## Not a security boundary

Authority Resolution gives **decisions to cooperating agents and workflows**. It does not enforce access in Unity Catalog, in the warehouse or in any downstream system. An agent that ignores the verdict can still act. Use the verdict as a gate in the process that calls it.

The `actor_identity` an agent passes is a **claim**. Ontos checks it against `source_identity_map` only when the link is **VERIFIED**. An unknown or ambiguous actor fails closed. Anything else is taken as the caller says it is.

## Beta limits

- **Single DNA instrument.** The DNA-Coefficient is measured from the decision log only. Verifiable (signed) decisions are 1.3.0.
- **No AR chains yet.** Chains of relations, document extraction and signed decision tokens are 1.3.0.
- **Policy references are not enforced.** They are metadata. Enforcing them (approval, lifecycle gates) is 1.3.0.
- **Facts are not evaluated per historical event.** Checks that read `fact.*` (entitlements, roles, delegations) skip DNA rows. At resolve time, facts that are absent or fail to read are UNKNOWN and fail closed.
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
