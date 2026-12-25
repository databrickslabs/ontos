# Authority Resolution: ADM schema setup

Authority Resolution reads its evidence and its resolve-time facts from one **shared schema** in Unity Catalog. This page explains what that schema is, how to create it, which grants the Ontos app needs, and how to check it.

For the concepts (DNA-Coefficient (decision-log only), checks, verdicts), read the [Authority Resolution Guide](/user-docs/authority-resolution-guide). For calling the tools, read the [MCP how-to](/user-docs/authority-resolution-mcp).

> **Beta.** Ontos 1.2.0 removes the earlier per-AR table path. An AR can no longer name an arbitrary table as its evidence. Every AR reads the shared schema, or an Admin-approved override that passes the same check.

## What the schema is

The schema follows the **ADM v0.4 subset** of the Authority Decision Model: the five tables below. Ontos reads it and never writes to it.

| Table | Holds |
|-------|-------|
| `roles` | Authority roles: scope, permissions, value limits, validity and the policy basis they rest on. |
| `entitlements` | Who holds which role, with validity and revocation. Read as resolve-time facts. |
| `delegation_chains` | Delegations of a role to another entity, with validity. Read as resolve-time facts. |
| `source_identity_map` | Links from a source identity (for example an email) to a canonical entity, with a status. Only **VERIFIED** links are used. |
| `observed_decision_provenance` | The decisions that were actually taken: action, object, actor, role, times and evidence. This is the table the DNA-Coefficient (decision-log only) measures against. |

The exact column list is in the DDL (below), which is pinned to the ADM v0.4 spec by a test.

## Create the schema

Two files ship with Ontos:

- **`adm_v0_4_ddl.sql`** (`src/backend/src/data/adm/adm_v0_4_ddl.sql`). Creates the five tables in a schema you name. Idempotent (`CREATE TABLE IF NOT EXISTS`). Ontos also serves it for the schema you configure: `GET /api/authority/adm-schema/ddl`.
- **`adm_demo_seed.sql`** (`src/backend/src/data/adm/adm_demo_seed.sql`). Creates `demo.arf_adm` and fills it with fictitious data for the demo Trade Promotion Budget Approval AR. Every identity, role and figure is invented. Re-running it replaces the demo data.

To set up your own schema:

1. Run the DDL on a SQL warehouse, replacing the catalog and schema placeholders with your names.
2. Load your decision and identity data into the tables. Keep the column names and types from the DDL.
3. Grant the app service principal the access listed below.
4. In **Settings**, set the shared ADM schema to `catalog.schema` and run **Check now**.

For a demo, render the demo seed for your schema with `GET /api/authority/adm-schema/demo-seed?schema=<catalog.schema>`. It returns plain-text SQL: the pinned DDL, then the seed. Run it on the warehouse. The static file `adm_demo_seed.sql` targets `demo.arf_adm`. The seed fills all six demo ARs, so each one has measurable rows.

## Grants for the app service principal

Ontos reads the schema as its app service principal. It needs:

- `USE CATALOG` on the catalog
- `USE SCHEMA` on the schema
- `SELECT` on the schema (or on the five tables)
- `CAN_USE` on the SQL warehouse the app uses

Nothing else. Ontos does not need write access to the schema, and should not have it.

## Check the schema

**Check now** runs the conformance check against the pinned ADM v0.4 subset and stores the result with its time. It is Admin only. A schema that cannot be checked (no warehouse, no access, a failed statement) is stored as failed, with the reason.

## Warehouse use

Ontos uses the SQL warehouse in four places:

- **Check now** (on demand, Admin only).
- **DNA runs**, both manual (`compute_dna_coefficient`) and the scheduled recompute. A run reads the observed decisions, polls the statement and looks up identities.
- **Resolve-time fact reads**, only when a rule of the AR names a `fact.*` name. A resolve whose rules name no fact does not touch the warehouse.

**Availability.** If the warehouse is stopped or unreachable, a resolve that reads facts fails closed: every fact is UNKNOWN, so a rule that reads one does not pass. Resolves without fact checks are unaffected. A DNA run is recorded as failed with an error id (`adm_query_failed`).

**Sizing.** Each DNA run issues several statements per AR, and each resolve with fact checks issues one or more reads. Use a warehouse sized for the scheduled recompute window, and expect the first resolve after a cold start to be slow.

The check reports one of these codes when it fails:

| Code | Meaning |
|------|---------|
| `adm_schema_not_configured` | No shared schema is set (or no override), or no SQL warehouse is configured for the app. |
| `adm_schema_not_found` | The catalog or schema does not exist, or holds none of the ADM tables. |
| `adm_nonconformant` | The schema exists, but a table or column is missing or has the wrong type. The report lists each finding. |
| `adm_warehouse_unavailable` | The SQL warehouse is stopped, deleted or unreachable. The schema is not at fault. |
| `adm_no_warehouse` | A statement ran without a configured SQL warehouse. |

A DNA run on a schema that fails the check is recorded as failed.

## Per-AR override

An AR can read a different schema from the shared one. The rules:

- Only an **Admin** can set an override.
- The override must be another ADM-conformant schema and pass the same check.
- The override is part of the AR's definition hash. Changing it resets the DNA measurement and affirmations, like any other draft change.

## Identity

Actor identities in decisions are mapped through `source_identity_map`. An actor is used only when its link is **VERIFIED**. An unknown or ambiguous actor fails closed: identity-dependent checks do not pass.

## Facts available to checks

Resolve-time facts are readable in checks as `fact.<name>`. They are read at resolve time only, and they are recorded in the decision's provenance.

| Name | Type | Meaning |
|------|------|---------|
| `fact.identity_verified` | boolean | The caller's identity has a VERIFIED link. |
| `fact.entity_id` | string | The caller's canonical entity id (VERIFIED links only). |
| `fact.entitlement_current` | boolean | A current, verified, unrevoked entitlement for the entity and the AR's role. |
| `fact.entitlement_valid_from` | timestamp | Start of that entitlement. |
| `fact.entitlement_valid_to` | timestamp | End of that entitlement. Open-ended (no end) is seen as unknown. |
| `fact.role_codes` | string | JSON list of the AR role's permission codes (current role row). |
| `fact.delegation_active` | boolean | A current delegation to the entity for the AR role. |

Requests cannot supply `fact.*` values. A fact that is absent or that fails to read is UNKNOWN, so the verdict is `indeterminate` (not approved). DNA reads facts as of each event's time.

When a fact is a gap, it carries one of these codes:

| Code | Meaning |
|------|---------|
| `no_schema` | No ADM schema is configured for the AR. |
| `no_identity` | The request carries no `actor_identity`. |
| `identity_unverified` | The actor has no VERIFIED link in `source_identity_map`. |
| `no_entitlement` | No current, verified, unrevoked entitlement for the entity and the AR's role. |
| `no_role` | The AR's role is not in the `roles` table. |
| `read_failed` | The warehouse read failed. |

## Troubleshooting

- **"Schema not configured".** Set the shared schema in Settings.
- **Nonconformant.** Compare the tables and columns with the DDL. The check report lists what is missing.
- **Check fails with a permission error.** Confirm the grants above for the app service principal and the warehouse permission.
- **DNA run shows `adm_query_failed`.** The warehouse statement failed. The error id in the run record matches the server log.
