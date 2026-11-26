# Access Policies (beta)

Access Policies describe **who may do what with which data** as W3C ODRL 2.2 policies. Ontos
governs them like every other entity (owner team, project, domains, versions, review), evaluates
them deterministically, and compiles the active ones into reviewed **releases** that are shipped to
Unity Catalog through the Delivery Modes. The **Grant Ledger** tracks what Ontos applied, so
time-bound access is revoked when it expires.

> **Beta.** Access Policies are a beta feature in Ontos 1.2. Beta features are shown by default;
> **Show Beta Features** in the user menu hides them. Snowflake targets and Unity Catalog ABAC
> (column masks, row filters) are experimental and off by default (see [Settings](#settings)).

## Concepts

| Ontos | ODRL | What it is |
|---|---|---|
| Access Policy | `odrl:Set` (`Offer`, `Agreement`) | Rules: permissions, prohibitions, obligations |
| Audience | `odrl:PartyCollection` | Who: users, groups, service principals, or a refinement (e.g. a Business Role) |
| Asset Collection | `odrl:AssetCollection` | What: securables, or a refinement (domain, tag, data product) |
| Target | — | Where a release ships: a platform, a scope, the allowed Delivery Modes |
| Policy Release | — | The compiled grants for one target, diffed against the Grant Ledger |

- A **permission must name its assignee**. To grant every party, choose **Everyone** (the rule
  builder writes `everyone`). A permission without an assignee is a validation error and grants
  nobody.
- **Prohibitions win** across policies (`conflict: prohibit` by default). Unity Catalog has no
  DENY, so a prohibition removes the grants it fully covers; a prohibition that only partly
  overlaps a grant blocks the release until one of them is narrowed.
- An **Offer** states a data product's terms of use; it entitles nobody. An approved Access Grant
  becomes an **Agreement**, which snapshots the product's terms. Duties on the terms (accepting
  them, an approval, a recertification) must be fulfilled before the access is granted. Accepting
  the terms is personal: each assignee accepts for themselves.

## Lifecycle and separation of duties

`draft → under review → approved → active → deprecated → retired`, as for other Ontos entities.

- Stewards (Access Policies read/write) author policies and submit them for review.
- **Approving and activating need Access Policies admin rights**, and the author or submitter
  of a version can never approve it, admins included. A single-admin setup (a demo, a sandbox)
  can turn on `ACCESS_POLICIES_ALLOW_SELF_APPROVAL`; each self-approval is recorded on the timeline.
- A policy activates only when it validates, its Audiences and Asset Collections are active, and
  the policies it inherits from are active.

## From policies to grants

1. **Compile** a release for a target (Access Policies → Releases). It lists the grants to add,
   revoke and stop tracking, the compile issues, and a SQL runbook.
2. **Review and approve** it (separation of duties applies).
3. **Deliver** it through a Delivery Mode:
   - **Direct** applies the grants through the Databricks SDK and updates the Grant Ledger per item.
   - **Indirect** writes the release to Git for your CI to apply.
   - **Manual** notifies admins with the runbook; confirm the release as applied afterwards.
4. **Expiry**: grants with an end date are revoked by the expiry sweep through revocation releases.
   A revocation that keeps failing never holds back the others.
5. **Drift**: a scheduled reconcile compares the ledger with the live grants and reports what is
   missing or was granted outside Ontos. It never changes anything back.

Ontos only revokes what it applied: grants that existed before Ontos first applied a release are
recorded as pre-existing and are never revoked.

## Settings

| Setting | Default | Effect |
|---|---|---|
| `ACCESS_POLICIES_ALLOW_SELF_APPROVAL` | `false` | Lets an Access Policies admin approve what they authored or submitted |
| `ACCESS_AGREEMENTS_AUTO_DELIVER` | `false` | Ships each new Agreement right away as an agreement-scoped release |
| `ACCESS_AGREEMENTS_AUTO_REVOKE` | `true` | Ships an Agreement's revocation when its Access Grant is revoked or expires |
| `ACCESS_POLICIES_SNOWFLAKE_ENABLED` | `false` | Experimental: Snowflake targets (roles, ALL + FUTURE grants; Indirect / Manual only) |
| `ACCESS_POLICIES_ABAC_MASK_FUNCTION` | unset | Experimental: `catalog.schema.fn` — column-tag prohibitions become UC column masks |
| `ACCESS_POLICIES_ABAC_ROW_FILTER_FUNCTION` | unset | Experimental: `catalog.schema.fn` — read permissions conditioned on a region become a grant plus a row filter |

A self-approved Access Grant (an admin approving their own request) is recorded as an Agreement but
is never delivered automatically; it ships with the next reviewed policy release.

## Beta limitations

- Snowflake targets have not been verified against a Snowflake account; Indirect delivery to Git and
  the UC ABAC round trip have not been verified live yet.
- Audience refinements read Ontos Business Roles; other directory attributes are not available yet.
- The translations of the Access Policies screens are machine-assisted and under native-speaker review.
