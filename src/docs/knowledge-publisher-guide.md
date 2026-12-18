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
ad-hoc job parameters do not override it.

Publishing requires the explicit `publisher_service` authorization mode. Pin the
publisher's principal and client IDs, HTTPS workspace host, workspace ID, account
and allowed domains. Configure each sync manager with the authenticated subject
ID, canonical username and primary email, then assign the necessary direct Ontos
roles. A manager binding alone grants no source access. Workspace groups, team
role overrides and the role switcher cannot authorize service publication. Both
the app and job verify the actual service identity and fresh workspace/account
mapping; saved configuration values alone provide no proof.

The human requester approves the exact plan; the configured service principal
executes it using its own Knowledge permissions. This mode does not reproduce the
requester's native Page permissions. Platform user deactivation alone does not
cancel approved queued service work. Remove the Ontos manager binding or direct
role, or disable the service policy, to revoke that work. The job checks current
bindings, direct roles, source access and policy again before remote operations.
Concurrent revocation after the final check still has a small race window.

Enable managed Page reads and inbound adoption separately when needed. Only the
durable original create ledger establishes managed Page ownership; a Page name,
owner field, deduplication result or native link does not. Reads and adoption
require current source access, and adoption also requires source write permission.
Current remote placement must match the recorded domain, including when field
rules preserve domain. An external move requires review even if the new domain
also appears in the allow-list. Missing or changed placement blocks content
return and subsequent writes. Managed Page link targets require enabled managed
reads and current source access before publication can proceed.
Publication history remains scoped to its creator; this checkpoint does not offer
shared editing across sync managers.

Install the job under the configured service principal with existing Knowledge
permissions. No directory-read or workspace-administrator grant is necessary for
requester verification: confirmation uses the signed-in user's OBO self response,
and the job uses the bound receipt plus current Ontos authorization. Native target
links require an exact authorized source metadata association. They do not grant
permission to open or execute that native asset. Unrelated native targets remain
unavailable. User-delegated Page reads remain unavailable in this configuration;
the service mode never silently substitutes for delegated authorization.

Administrator defaults and named templates supply field rules and optional body
sections. Publication rules override templates, which override workspace defaults.
An omitted body-section choice inherits the template; an explicitly empty list
removes inherited sections. Role aliases require a unique selected source; ambiguous
aliases block publication. Changing a saved recipe invalidates earlier plans.

## Current validation gates

Remote update, unpublish, unlink, and delete remain separate operations. An
administrator can enable reviewed non-atomic updates, default off. The requester
reviews the selected field differences and explicitly acknowledges the race
window. The job reads the Page again, compares the exact reviewed owned fields,
then revalidates authorization before one PATCH attempt. Drift stops the write.
A fresh read cannot prevent an intervening external edit; this policy provides
no atomic conditional-write guarantee. An uncertain PATCH outcome requires
read-only recovery, never an automatic repeat write.
Destructive operations and account-wide discovery remain unavailable until their
operation-specific policy and acceptance gates pass. The wizard exposes capability
reasons rather than treating unsupported operations as success.

Test-app deployment and mocked transport tests do not establish live app/job
permissions or end-to-end publication. Validate those against the exact deployed
revision before enabling production use.
