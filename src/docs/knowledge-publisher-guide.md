# Knowledge publisher

Open **Publish to Knowledge Pages** from Home, or from an Asset, Product,
Contract, or Concept. All entry points open the same wizard. Concepts are optional;
no separate publication page is necessary. Publication history belongs to the
creating user and remains subject to current source permissions.

## Review and publish

1. Select sources and choose individual Pages or a combined group. Exclude sources
   and review the exact selected scope before continuing.
2. Choose a preset or an administrator template. Map native fields, concise
   description, body sections, and links. Review provenance and unresolved choices.
3. Optionally request LLM suggestions. Review every suggestion; the model cannot
   authorize sources, destinations, or publication. Manual configuration remains
   available if the model cannot produce a valid proposal.
4. Preview the exact plan. Resolve blocking validation issues and acknowledge the
   destination audience and selected scope. Confirm the plan explicitly.
5. Queue the selected confirmed publications. A background job rechecks sources,
   destination policy, confirmation, and any configured approval evidence.
   Refresh history to inspect each item's outcome or retry the same durable ID.

A changed source, recipe, destination, or approval policy requires a fresh preview
and confirmation. Retry does not create a new publication identity. Bulk dispatch
accepts at most 100 explicit publication IDs per job; split larger selections into
reviewed batches.

## Delivery and approval

**Direct** creates a remote Page and its reviewed links through the background job.
A partial result can mean the Page exists while a link needs attention. A successful
API response alone does not establish that every intended operation finished.

**Indirect** exports a deterministic manifest. **Manual** creates a durable delivery
task and requires acknowledgment of that exact plan and task. Exported,
awaiting-acknowledgment, and acknowledged states do not prove remote publication.

Approval workflows provide optional hardening. Without an applicable policy, an
authorized user can confirm and queue. With a policy, the publication waits for the
configured workflow. Approval applies to the exact plan and current policy; source
or configuration changes invalidate it. Human review of LLM choices and publication
confirmation always apply, including when no approval workflow exists.

## Destination access and external changes

Pages use account-level identities. Workspace users can have broad MANAGE/DISCOVER
access by default. Administrators must verify effective access in the target
workspace. Ontos permissions, Page ownership, and DRAFT state do not establish
remote confidentiality or prevent external edits. Publish only content eligible
for that audience. Explicit publication-content restrictions can block source
content independently of workflow approval. Describing sensitive datasets does
not by itself classify the explanatory publication text as sensitive.

Known-Page reconciliation compares the last baseline, current local projection,
and current remote content. Keep external content, propose a restore, or adopt an
explicitly selected remote field through the source entity's normal governed
update path. Adoption never reconstructs multiple source entities from a paragraph.
Knowledge reconciliation runs separately from Unity Catalog bulk import.

## Administrator setup

In Settings > Jobs, configure Knowledge Page Sync with an account ID and an
explicit allow-list of full domain resource names. Save configuration before
installing or running the job. The application and job read the same saved policy;
ad-hoc job parameters do not override it. Install the job under a principal with
the required source, actor-directory, and Knowledge permissions. Test those
permissions without granting workspace administrator solely to make publication
work. Native target links need current actor authorization or an exact authorized
source metadata association; a job service principal lookup alone is insufficient.

Administrator defaults and named templates supply field rules and optional body
sections. Publication rules override templates, which override workspace defaults.
An omitted body-section choice inherits the template; an explicitly empty list
removes inherited sections. Role aliases require a unique selected source; ambiguous
aliases block publication. Changing a saved recipe invalidates earlier plans.

## Current validation gates

Remote update, unpublish, unlink, and delete remain separate operations. This
implementation checkpoint refuses Page overwrites because testing found no atomic
conditional-write guarantee. A fresh read alone cannot prevent an intervening
external edit. The non-atomic-update setting does not bypass this refusal.
Destructive operations and account-wide discovery remain unavailable until their
operation-specific policy and acceptance gates pass. The wizard exposes capability
reasons rather than treating unsupported operations as success.

Test-app deployment and mocked transport tests do not establish live app/job
permissions or end-to-end publication. Validate those against the exact deployed
revision before enabling production use.
