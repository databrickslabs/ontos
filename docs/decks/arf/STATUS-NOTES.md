# ARF deck · status notes (internal)

The deck pitches ARF as lined up. This file records where a slide runs ahead of the code, so presenters know what they can show live and what is roadmap. Code state as of 2026-12-09: the 1.2.0 beta stack is built (#859 → #1491 → #1495 → #1659 → #1765 → #1827); none is merged to development yet.

| Slide | What the deck says | State in code | Tracked in |
|---|---|---|---|
| 02 Service | Agents ask one MCP service instead of deciding from context; six decision jobs move into Ontos | Built: `resolve_authority` on the Ontos MCP server; the verdict and clause on the slide are engine output; the digest is computed by `scripts/derive.py` (#1294 slice 3c). The two context-only agents and their answers are **illustrative**. DNA is the seeded value, not recomputed per call | #1294 notes |
| 04 Gate, 05 Two agents | One deterministic gate behind MCP; same request, same verdict | Built: `resolve_authority` MCP tool, deterministic resolver. The **digest** shown is computed by `scripts/derive.py`; the backend does not return one yet | #1294 slice 3c |
| 07 Rule | ODRL rule; "clauses of a policy export in the same form" | ODRL-shaped rule built (slice 1). **ODRL Set export of policy clauses** and the shared `common/odrl.py` evaluator are not built (follow-up after the Access Policies stack merges) | #1294 ODRL tie-in |
| 08 Policy | Decisions cite a policy version and clause | Built (slice 2) | — |
| 09 Authoring | Rules drafted from the policy document, reviewed, approved | **Not built**: slice 3a (LLM extraction, review-before-apply, drafts only) | #1294 slice 3a |
| 10 Affirmation | Fewer signers allowed; L4 needs all three functions; fewer cap below L4 | Built (#1659, #1827): L4 needs a business, a technical and a governance affirmer; by default activation needs all three too (a setting relaxes this to any N required approvers). L5 is never returned | — |
| 11 Lifecycle | Withdrawal removes authority at once; citing relations go to review | Built (slice 2). Expiry happens only through the scheduled sweep | #1294 notes |
| 12 Divergence | DNA 0 = match, with direction | Built (#1659): signed position −1..+1 per dimension plus a per-decision magnitude that the ceiling gates; labelled "decision-log only" (one of the paper's instruments) | — |
| 13 Activation | Policy root, DNA under ceiling, all approvers affirmed | Built | — |
| 14 Audit | One record with scope check, prerequisites, refs, policy; written by MCP, API and workflow resolves; queried by relation, actor, verdict, policy version | Record and provenance built; the decisions API returns provenance. **Workflow-triggered resolves** and querying by policy version are pitch, not verified | #1294 notes |
| 15 Objects | A business concept finds its governing relation | Built (`find_authority_for_concept`) | — |
| 16 Triggers | Requests and approvals call the relation; policy events act on relations | Policy events (withdraw, supersede, expiry) built. **Automatic object triggers** and hard-blocking a request on denial are not | #1294 notes |
| 17 Chains | Typed links (ADM §17); evidence in one UC schema | Shared ADM schema built (#1659). **Chains not built** (slice 3b, 1.3.0); today only the prerequisite edge exists | #1294 slice 3b |
| 18 Demo 1 Trade promotion | Conditional above threshold until VP sign-off; margin floor refuses | Built and seeded. VP sign-off is a request flag, not a recorded co-signature | #1294 notes |
| 19 Demo 2 Production access | Grant relation decides; MFA, SoD, no self-grant; privileged needs co-approval | Seeded relation and SEC-ACCESS policy exist. The **privileged co-approval variant is synthetic** (derive.py only). **Issuing the grant in Ontos** from the verdict (ODRL `obtainApproval` fulfilled by an ARF resolve) is the post-merge follow-up | #1294 ODRL tie-in |
| 20 Demo 3 Vendor award | Two relations (procurement band + CFO co-approval) both permit | **Synthetic** (ADM §18 worked example; derive.py only, not seeded). Composite resolution over a co-approval link is slice 3b | #1294 slice 3b |

Verdicts on every demo slide are real engine runs (`scripts/derive.py` calls the Ontos resolver); only the relations marked synthetic are not in the seed data.
