# Asset detail renders from the Asset Snapshot; live platform reads are explicit

**Date**: 2026-12-11
**Status**: accepted

The Asset detail view renders only what is stored on the Asset (its Asset Snapshot, captured at import or sync), never a live read from Unity Catalog or another platform on page view. A live read happens only on an explicit "Check against Unity Catalog" action (a POST) or during scheduled sync, and that is where drift and baselines are computed; a GET never writes. We traded freshness for availability: the detail view must work without the user's OBO token, for users who can see the Asset in Ontos but hold no grant on the platform object, and without side effects on read.

## Considered Options

- **Live read on every view (previous behaviour of the metric view card):** always fresh, but rendered nothing without a forwarded user token, failed for users without a UC grant, and wrote fingerprints and drift baselines on GET.
- **Snapshot only, no live read:** simplest, but loses drift detection and change requests that need the platform's current state.

## Consequences

- Platform metadata shown to a user who lacks a grant on the object is a deliberate disclosure of *metadata* (definitions, columns), not data.
- Every Asset Detail Panel shows the snapshot's sync time, so staleness is visible.
- Live checks use the same `sp_fallback_allowed` policy as the Schema Importer: service-principal fallback only with `ENV=LOCAL` or the opt-in flag, fail closed otherwise.
