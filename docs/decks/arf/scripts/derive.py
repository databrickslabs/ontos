"""Derive the deck's numbers by running the ARF engine on the demo pack.

Reads the demo ARs, policies, criteria and prerequisites from
``src/backend/src/data/demo_data_arf.sql`` (transcribed below as Python rows, one per
SQL tuple, so no SQL parser is needed), then drives the repo's real resolver
(``AuthorityResolutionManager._resolve_internal``) with the database lookups stubbed.
Nothing is written to a database; ``record=False`` keeps the resolve read-only.

Writes ``data/arf_scenarios.json`` and, with ``--write deck.html``, replaces the block
between ``/* ARF-DATA:BEGIN */`` and ``/* ARF-DATA:END */`` in the deck.

Usage (needs the repo's hatch dev env, run from the backend folder):
    cd <worktree>/src/backend
    hatch -e dev run python <deck>/scripts/derive.py --repo . --write <deck>/deck.html
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

DECK = Path(__file__).resolve().parent.parent
UTC = timezone.utc


def dt(y, m, d):
    return datetime(y, m, d, tzinfo=UTC)


# --- Policies (demo_data_arf.sql section 4c). Clauses copied verbatim. -------------
POLICIES = {
    "0a500002": dict(id="0a500002-0005-4000-8000-000000000002", policy_key="TP-POL", version="2",
                     title="Commercial Policy Handbook: Trade Promotion Delegation", policy_type="DOA",
                     status="approved", effective_from=dt(2024, 1, 1), effective_to=None,
                     parent_policy_id="0a500001-0005-4000-8000-000000000001", withdrawn_reason=None,
                     clauses=[
                         {"ref": "§4.2", "title": "Delegated promotion approval",
                          "text": "The Trade Marketing Director may approve trade promotions in modern trade DE up to USD 500,000 per proposal.",
                          "limits": {"amount": 500000, "currency": "USD"}},
                         {"ref": "§4.3", "title": "VP co-approval above the threshold",
                          "text": "A proposal above the delegation threshold also needs the sign-off of the VP Commercial.",
                          "conditions": ["budget above USD 500,000"]},
                         {"ref": "§4.4", "title": "Margin floor",
                          "text": "The expected gross margin after discount must stay at or above 15%.",
                          "conditions": ["expected margin >= 15%"]},
                     ]),
    "0a500001": dict(id="0a500001-0005-4000-8000-000000000001", policy_key="TP-POL", version="1",
                     title="Commercial Policy Handbook: Trade Promotion Delegation", policy_type="DOA",
                     status="superseded", effective_from=dt(2023, 1, 1), effective_to=dt(2024, 1, 1),
                     parent_policy_id=None, withdrawn_reason=None,
                     clauses=[{"ref": "§4.2", "title": "Delegated promotion approval",
                               "text": "The Trade Marketing Director may approve trade promotions in modern trade DE up to USD 400,000 per proposal.",
                               "limits": {"amount": 400000, "currency": "USD"}}]),
    "0a500003": dict(id="0a500003-0005-4000-8000-000000000003", policy_key="FIN-DOA", version="2024",
                     title="Regional Finance Delegation of Authority", policy_type="DOA",
                     status="approved", effective_from=dt(2024, 1, 1), effective_to=None,
                     parent_policy_id=None, withdrawn_reason=None,
                     clauses=[{"ref": "§2.1", "title": "Promotion spend ceiling",
                               "text": "Regional finance may release promotion budgets up to USD 2,000,000 per proposal; above that the CFO decides.",
                               "limits": {"amount": 2000000, "currency": "USD"}}]),
    "0a500004": dict(id="0a500004-0005-4000-8000-000000000004", policy_key="COM-MARKET", version="2024",
                     title="Market Clearance Register", policy_type="SOP",
                     status="approved", effective_from=dt(2024, 1, 1), effective_to=None,
                     parent_policy_id=None, withdrawn_reason=None,
                     clauses=[{"ref": "§1.1", "title": "Cleared markets",
                               "text": "Promotional activity may run only in markets on the clearance register (currently DE, AT, CH).",
                               "conditions": ["market in DE, AT, CH"]}]),
    "0a500007": dict(id="0a500007-0005-4000-8000-000000000007", policy_key="DP-LIFECYCLE", version="2025",
                     title="Data Lifecycle Standard", policy_type="SOP",
                     status="withdrawn", effective_from=dt(2025, 2, 1), effective_to=None,
                     parent_policy_id=None,
                     withdrawn_reason="Retention rules conflict with the 2026 records schedule; a revised standard is being drafted.",
                     clauses=[{"ref": "§6.1", "title": "No active consumers",
                               "text": "A data product is retired only once it has no active downstream consumers."}]),
}

# --- Compliance checks the ARs use (section 2 + AR criteria). --------------------
CHECK_MARGIN = dict(name="Trade Promotion Margin Floor",
                    rule="MATCH (p:PromotionProposal) ASSERT p.expected_margin_pct >= ctx.margin_floor_pct",
                    failure_message="Expected margin after promotion discount is below the configured floor.")

# --- Authority Relations (section 5). Rules and scopes copied verbatim. -----------
RELATIONS = {
    "trade-promotion-budget-approval": dict(
        id="0a000001-0005-4000-8000-000000000001", slug="trade-promotion-budget-approval",
        name="Trade Promotion Budget Approval", status="active", version="1.0.0",
        actor_role="Trade Marketing Director", actor_identity="trade.marketing.director@demo.local",
        action="approve", object_type="data_product", object_id=None,
        authority_policy="0a500002", policy_clause_refs=["§4.2", "§4.3", "§4.4"],
        domain_context={"scope": [{"leftOperand": "arf:market", "operator": "eq", "rightOperand": "DE"},
                                  {"leftOperand": "arf:channel", "operator": "eq", "rightOperand": "modern-trade"}],
                        "params": {"threshold_usd": 500000, "margin_floor_pct": 15, "currency": "USD"}},
        rule={"permission": {"constraint": [], "duty": [
            {"action": "arf:obtainCoApproval", "name": "VP sign-off above the delegation threshold",
             "message": "VP sign-off is pending for a budget above the delegation threshold.",
             "constraint": [{"or": [{"leftOperand": "arf:budget_usd", "operator": "lteq", "rightOperandReference": "ctx.threshold_usd"},
                                    {"leftOperand": "arf:has_vp_sign_off", "operator": "eq", "rightOperand": True}]}],
             "direction": "documented-exceeds-actual", "weight": 1.0, "dimension": "policy", "clause": "§4.3"}]}},
        checks=[dict(CHECK_MARGIN, clause="§4.4", dimension="people", direction="documented-exceeds-actual", weight=0.8)],
        prereqs=["market-compliance", "budget-delegation"],
        dna=dict(magnitude=0.15, direction="actual-exceeds-documented",
                 dimensions={"people": 0.08, "policy": 0.07, "structural": 0.0}, ceiling=0.3,
                 measured_hours_ago=6, schedule_cron="0 6 * * 1"),
        affirmations=3, usage=142, approved=128, denied=14,
    ),
    "market-compliance": dict(
        id="0a000005-0005-4000-8000-000000000005", slug="market-compliance", name="Market Compliance Clearance",
        status="active", version="1.0.0", actor_role="Commercial Compliance Lead",
        actor_identity="commercial.compliance@demo.local", action="approve", object_type="data_product",
        object_id=None, authority_policy="0a500004", policy_clause_refs=["§1.1"],
        domain_context={"scope": [], "params": {"cleared_markets": ["DE", "AT", "CH"]}},
        rule={"permission": {"constraint": [{"leftOperand": "arf:market", "operator": "isAnyOf",
                                             "rightOperandReference": "ctx.cleared_markets",
                                             "name": "Promotion Market Clearance",
                                             "message": "Promotion market is not cleared by commercial compliance.",
                                             "direction": "neutral", "weight": 1.0, "dimension": "policy", "clause": "§1.1"}],
                              "duty": []}},
        checks=[], prereqs=[],
        dna=dict(magnitude=0.05, direction="neutral", dimensions={"people": 0.0, "policy": 0.05, "structural": 0.0},
                 ceiling=0.3, measured_hours_ago=24, schedule_cron=None),
        affirmations=3, usage=0, approved=0, denied=0,
    ),
    "budget-delegation": dict(
        id="0a000006-0005-4000-8000-000000000006", slug="budget-delegation", name="Promotion Budget Delegation",
        status="active", version="1.0.0", actor_role="Regional Finance Controller",
        actor_identity="regional.finance@demo.local", action="approve", object_type="data_product",
        object_id=None, authority_policy="0a500003", policy_clause_refs=["§2.1"],
        domain_context={"scope": [], "params": {"ceiling_usd": 2000000, "currency": "USD"}},
        rule={"permission": {"constraint": [{"leftOperand": "arf:budget_usd", "operator": "lteq",
                                             "rightOperandReference": "ctx.ceiling_usd",
                                             "name": "Promotion Budget Delegation Ceiling",
                                             "message": "Promotion budget exceeds the regional delegation ceiling.",
                                             "direction": "neutral", "weight": 1.0, "dimension": "policy", "clause": "§2.1"}],
                              "duty": []}},
        checks=[], prereqs=[],
        dna=dict(magnitude=0.07, direction="neutral", dimensions={"people": 0.0, "policy": 0.07, "structural": 0.0},
                 ceiling=0.3, measured_hours_ago=24, schedule_cron=None),
        affirmations=3, usage=0, approved=0, denied=0,
    ),
}

# Each scenario is a request (the MCP resolve_authority arguments), run against the
# trade-promotion AR. ``policy_status`` is a what-if: withdraw TP-POL v2 for that run.
REQ_BASE = {"actor_identity": "trade.marketing.director@demo.local", "action": "approve",
            "object_id": "PROMO-0412", "market": "DE", "channel": "modern-trade",
            "budget_usd": 620000, "expected_margin_pct": 17.5, "has_vp_sign_off": False}
SCENARIOS = [
    dict(key="A", label="Above threshold, no VP sign-off", req=dict(REQ_BASE)),
    dict(key="B", label="Above threshold, VP signed off", req=dict(REQ_BASE, has_vp_sign_off=True)),
    dict(key="C", label="Margin below the floor", req=dict(REQ_BASE, expected_margin_pct=13.0)),
    dict(key="D", label="Market outside the scope", req=dict(REQ_BASE, market="AT")),
    dict(key="E", label="Budget above the regional ceiling", req=dict(REQ_BASE, budget_usd=2300000, has_vp_sign_off=True)),
    dict(key="F", label="Policy withdrawn (what-if)", req=dict(REQ_BASE), withdraw_tp_pol=True),
    dict(key="G", label="Below threshold, no VP sign-off", req=dict(REQ_BASE, budget_usd=400000)),
]


# The other seeded ARs, transcribed from demo_data_arf.sql (section 5) and not run here.
OTHER_ARS = [
    dict(slug="production-platform-access-grant", name="Production Platform Access Grant", status="active",
         policy="SEC-ACCESS v2025 (approved)", policy_ok=True, dna=0.08, measured=True, ceiling=0.3,
         affirmations=2, direction="documented-exceeds-actual"),
    dict(slug="ontos-role-request-approval", name="Ontos Role Request Approval", status="draft",
         policy="ONTOS-RBAC v2025 (draft)", policy_ok=False, dna=None, measured=False, ceiling=0.3,
         affirmations=0, direction=None),
    dict(slug="data-product-decommissioning", name="Published Data Product Decommissioning", status="needs_review",
         policy="DP-LIFECYCLE v2025 (withdrawn)", policy_ok=False, dna=0.42, measured=True, ceiling=0.3,
         affirmations=3, direction="actual-exceeds-documented"),
]


def load_engine(repo: Path):
    sys.path.insert(0, str(repo))
    from src.controller import authority_resolution_manager as m  # noqa: E402
    from src.controller import authority_policy_manager as apol  # noqa: E402
    from src.common import authority_rule as arule  # noqa: E402
    return m, apol, arule


def make_relation(slug, spec, arule, withdrawn=False):
    crit = []
    for i, c in enumerate(spec.get("checks", [])):
        crit.append(SimpleNamespace(
            id=f"crit-{slug}-{i}", enabled=True, display_order=i + 1, direction=c["direction"], weight=c["weight"],
            dimension=c["dimension"], policy_clause_ref=c["clause"],
            compliance_policy=SimpleNamespace(name=c["name"], slug=None, rule=c["rule"], failure_message=c["failure_message"]),
        ))
    return SimpleNamespace(
        id=spec["id"], slug=slug, version=spec["version"], status=spec["status"], name=spec["name"],
        domain_context=spec["domain_context"], rule=spec["rule"], criteria=crit,
        authority_policy_id=POLICIES[spec["authority_policy"]]["id"],
        policy_clause_refs=spec["policy_clause_refs"], dna_magnitude=spec["dna"]["magnitude"],
        dna_direction=spec["dna"]["direction"], dna_max_threshold=spec["dna"]["ceiling"], usage_count=0,
        approved_count=0, denied_count=0, object_type=spec["object_type"], object_id=spec["object_id"],
        actor_identity=spec["actor_identity"],
    )


def run_scenario(m, apol, arule, scenario, repo_relations, policies_by_id, prereq_edges, *, tp_withdrawn=False):
    # Build fresh objects so a what-if (policy withdrawn) never leaks into the next run.
    rels = {}
    for slug, spec in repo_relations.items():
        rels[slug] = make_relation(slug, spec, arule)
    pol_objs = {}
    for pid, p in policies_by_id.items():
        obj = SimpleNamespace(**{k: v for k, v in p.items()})
        obj.version_family_id = obj.id
        if tp_withdrawn and pid == "0a500002":
            obj.status = "withdrawn"
            obj.withdrawn_reason = "What-if: TP-POL v2 withdrawn for this run."
        pol_objs[obj.id] = obj

    mgr = m.AuthorityResolutionManager()
    mgr.resolve_relation_ref = lambda db, ref: rels.get(ref)
    mgr._family_slug_of = lambda db, rel: rel.slug
    mgr._materialise_refs = lambda db, rel, req, rctx: (
        [{"field_path": "domain_context.market", "ref_type": "literal", "value": "DE", "iri": None}]
        if rel.slug == "trade-promotion-budget-approval" else [])
    fake_repo = SimpleNamespace(list_for_family=lambda db, relation_family_slug: prereq_edges.get(relation_family_slug, []))
    fake_policy_repo = SimpleNamespace(get=lambda db, pid: pol_objs.get(pid))
    with mock.patch.object(m, "authority_prerequisite_repo", fake_repo), \
            mock.patch.object(apol, "authority_policy_repo", fake_policy_repo), \
            mock.patch.object(apol.AuthorityPolicyManager, "documents", lambda self, db, policy_id: []):
        req = dict(scenario["req"])
        out = mgr.resolve(None, "trade-promotion-budget-approval", req, record=False)
    return out


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def trim(out):
    """Keep what the deck shows: verdict, reason, chain, scope, pending duties, policy citation."""
    pol = out.get("policy") or {}
    return {
        "verdict": out["verdict"],
        "reason": out["reason"],
        "relation_slug": out.get("relation_slug"),
        "relation_version": out.get("relation_version"),
        "dna_magnitude": out.get("dna_magnitude"),
        "dna_direction": out.get("dna_direction"),
        "scope_check": [{"operand": s["operand"], "expected": s["expected"], "actual": s["actual"], "passed": s["passed"]}
                        for s in out.get("scope_check", [])],
        "prerequisite_chain": [{"slug": h["slug"], "verdict": h["verdict"], "reason": h["reason"],
                                "required": h["required"], "pending": bool(h.get("pending_duties"))}
                               for h in out.get("prerequisite_chain", [])],
        "pending_duties": [{"duty": d.get("duty"), "message": d.get("message"), "clause": d.get("clause")}
                           for d in out.get("pending_duties", [])],
        "policy": {"key": pol.get("policy_key"), "version": pol.get("version"), "status": pol.get("status"),
                   "clause_refs": pol.get("clause_refs", []), "problem": pol.get("problem")} if pol else None,
        "resolved_refs": [{"field_path": r["field_path"], "value": r.get("value")} for r in out.get("resolved_refs", [])],
    }


def dna_recombined(d):
    """The engine's combine rule: probabilistic union 1 - prod(1 - d_i) over the dimensions."""
    prod = 1.0
    for v in d["dimensions"].values():
        prod *= (1 - v)
    return round(1 - prod, 4)


# ─── Demo b: production platform access grant (demo_data_arf.sql AR 2, section 5) ─────────────
# The seeded AR has no duty. The "cosign" variant adds one co-approval duty to the same rule;
# the deck says so. Its checks (MFA, SoD) and the no-self-grant prohibition are the seeded ones.
POLICIES["0a500005"] = dict(id="0a500005-0005-4000-8000-000000000005", policy_key="SEC-ACCESS", version="2025",
    title="Production Access Standard", policy_type="SOP", status="approved",
    effective_from=dt(2025, 1, 15), effective_to=None, parent_policy_id=None, withdrawn_reason=None,
    clauses=[{"ref": "§3.1", "title": "MFA on every grant", "text": "Production access is granted only to MFA-enabled identities."},
             {"ref": "§3.2", "title": "Segregation of duties", "text": "A grant must not combine deploy and approve-deploy on the same tier."},
             {"ref": "§3.4", "title": "No self-grant", "text": "No principal may grant production access to themselves."}])
ACCESS_CHECKS = [
    dict(name="Production Access MFA Required", rule="MATCH (g:AccessGrant) ASSERT g.mfa_enabled = true",
         failure_message="Access grant was issued to a principal that does not have MFA enabled.",
         clause="§3.1", dimension="people", direction="documented-exceeds-actual", weight=1.0),
    dict(name="Production Access Segregation of Duties", rule="MATCH (g:AccessGrant) ASSERT g.has_sod_conflict = false",
         failure_message="Access grant combines duties that violate segregation-of-duties policy for this tier.",
         clause="§3.2", dimension="policy", direction="actual-exceeds-documented", weight=1.0),
]
ACCESS_PROHIBITION = {"name": "No self-grant", "message": "A principal may not grant production access to themselves.",
    "constraint": [{"leftOperand": "arf:grantee", "operator": "eq", "rightOperandReference": "req.actor_identity"}],
    "direction": "actual-exceeds-documented", "weight": 1.0, "dimension": "people", "clause": "§3.4"}
ACCESS_COSIGN_DUTY = {"action": "arf:obtainCoApproval", "name": "Platform Operations co-approval for privileged grants",
    "message": "Co-approval from Platform Operations is pending for a privileged grant.",
    "constraint": [{"or": [{"leftOperand": "arf:privileged", "operator": "eq", "rightOperand": False},
                           {"leftOperand": "arf:cosigned", "operator": "eq", "rightOperand": True}]}],
    "direction": "documented-exceeds-actual", "weight": 1.0, "dimension": "policy"}


def access_spec(variant):
    seed = variant == "seed"
    return dict(
        id="0a000002-0005-4000-8000-000000000002" if seed else "demo-b-access-cosign-variant",
        slug="production-platform-access-grant" if seed else "production-platform-access-grant-cosign",
        name="Production Platform Access Grant", status="active", version="1.0.0",
        actor_role="Chief Information Security Officer", actor_identity="ciso@demo.local", action="approve",
        object_type="asset", object_id=None, authority_policy="0a500005", policy_clause_refs=["§3.1", "§3.2", "§3.4"],
        domain_context={"scope": [{"leftOperand": "arf:env", "operator": "eq", "rightOperand": "production"},
                                  {"leftOperand": "arf:tier", "operator": "eq", "rightOperand": "platform"}],
                        "params": {"requires_mfa": True, "requires_sod_check": True}},
        rule={"permission": {"constraint": [], "duty": [] if seed else [ACCESS_COSIGN_DUTY]},
              "prohibition": [ACCESS_PROHIBITION]},
        checks=ACCESS_CHECKS, prereqs=[],
        dna=dict(magnitude=None, direction=None, dimensions={}, ceiling=0.3, measured_hours_ago=None, schedule_cron=None),
        affirmations=2, usage=8, approved=7, denied=1)


# ─── Demo c: vendor award, procurement delegation (synthetic worked example) ─────────────────
# Numbers and clause shape from the procurement delegation worked example in the ARF plan (issue #1294),
# which is a synthetic fixture; the entity name is removed. CHF amounts are the fixture's.
POLICIES["proc-doa"] = dict(id="proc-doa-2026", policy_key="PROC-DOA", version="2026",
    title="Procurement award delegation (synthetic worked example)", policy_type="DOA", status="approved",
    effective_from=dt(2026, 1, 1), effective_to=None, parent_policy_id=None, withdrawn_reason=None,
    clauses=[{"ref": "§7.1", "title": "Award band", "text": "The Head of Procurement may award supplier contracts above CHF 250,000 and up to CHF 2,000,000.",
              "limits": {"floor": 250000, "ceiling": 2000000, "currency": "CHF"}},
             {"ref": "§7.2", "title": "CFO co-approval", "text": "An award above CHF 1,000,000 also needs the CFO's co-approval.",
              "conditions": ["award above CHF 1,000,000"]},
             {"ref": "§7.3", "title": "No sponsor approval", "text": "The commercial programme sponsor may not approve an award."}])
POLICIES["cfo-doa"] = dict(id="cfo-doa-2026", policy_key="CFO-DOA", version="2026",
    title="CFO delegation (synthetic worked example)", policy_type="DOA", status="approved",
    effective_from=dt(2026, 1, 1), effective_to=None, parent_policy_id=None, withdrawn_reason=None,
    clauses=[{"ref": "§2.1", "title": "CFO co-approval limit", "text": "The CFO may co-approve awards up to CHF 5,000,000.",
              "limits": {"ceiling": 5000000, "currency": "CHF"}}])
CPO_SPEC = dict(
    id="demo-c-cpo-award", slug="cpo-award", name="Vendor Award (Head of Procurement)", status="active", version="1.0.0",
    actor_role="Head of Procurement", actor_identity="head.procurement@demo.local", action="approve",
    object_type="supplier_award", object_id=None, authority_policy="proc-doa", policy_clause_refs=["§7.1", "§7.2", "§7.3"],
    domain_context={"scope": [], "params": {"currency": "CHF", "floor_chf": 250000, "ceiling_chf": 2000000, "cfo_threshold_chf": 1000000}},
    rule={"permission": {
        "constraint": [
            {"leftOperand": "arf:payAmount", "operator": "gt", "rightOperandReference": "ctx.floor_chf",
             "name": "Award above the band floor", "message": "Award is at or below the band floor; another delegation applies.",
             "direction": "neutral", "weight": 1.0, "dimension": "policy", "clause": "§7.1"},
            {"leftOperand": "arf:payAmount", "operator": "lteq", "rightOperandReference": "ctx.ceiling_chf",
             "name": "Award within the band ceiling", "message": "Award is above the band ceiling.",
             "direction": "neutral", "weight": 1.0, "dimension": "policy", "clause": "§7.1"}],
        "duty": [{"action": "arf:obtainCoApproval", "name": "CFO co-approval above the CFO threshold",
                  "message": "CFO co-approval is pending for an award above CHF 1,000,000.",
                  "constraint": [{"or": [{"leftOperand": "arf:payAmount", "operator": "lteq", "rightOperandReference": "ctx.cfo_threshold_chf"},
                                         {"leftOperand": "arf:has_cfo_cosign", "operator": "eq", "rightOperand": True}]}],
                  "direction": "documented-exceeds-actual", "weight": 1.0, "dimension": "policy", "clause": "§7.2"}]},
        "prohibition": [{"name": "No sponsor approval", "message": "The commercial programme sponsor may not approve an award.",
                         "constraint": [{"leftOperand": "arf:actor_role", "operator": "eq", "rightOperand": "Programme sponsor"}],
                         "direction": "actual-exceeds-documented", "weight": 1.0, "dimension": "people", "clause": "§7.3"}]},
    checks=[], prereqs=[],
    dna=dict(magnitude=None, direction=None, dimensions={}, ceiling=0.3, measured_hours_ago=None, schedule_cron=None),
    affirmations=3, usage=0, approved=0, denied=0)
CFO_SPEC = dict(
    id="demo-c-cfo-cosign", slug="cfo-cosign", name="CFO co-approval", status="active", version="1.0.0",
    actor_role="Chief Financial Officer", actor_identity="cfo@demo.local", action="approve",
    object_type="supplier_award", object_id=None, authority_policy="cfo-doa", policy_clause_refs=["§2.1"],
    domain_context={"scope": [], "params": {"ceiling_chf": 5000000}},
    rule={"permission": {"constraint": [
        {"leftOperand": "arf:actor_role", "operator": "eq", "rightOperand": "Chief Financial Officer",
         "name": "CFO role", "message": "Only the Chief Financial Officer can co-approve an award.",
         "direction": "neutral", "weight": 1.0, "dimension": "people", "clause": "§2.1"},
        {"leftOperand": "arf:payAmount", "operator": "lteq", "rightOperandReference": "ctx.ceiling_chf",
         "name": "CFO co-approval limit", "message": "Award is above the CFO co-approval limit.",
         "direction": "neutral", "weight": 1.0, "dimension": "policy", "clause": "§2.1"}], "duty": []}},
    checks=[], prereqs=[],
    dna=dict(magnitude=None, direction=None, dimensions={}, ceiling=0.3, measured_hours_ago=None, schedule_cron=None),
    affirmations=1, usage=0, approved=0, denied=0)

DEMO_RELATIONS = {
    "production-platform-access-grant": access_spec("seed"),
    "production-platform-access-grant-cosign": access_spec("cosign"),
    "cpo-award": CPO_SPEC,
    "cfo-cosign": CFO_SPEC,
}


def run_ar(m, apol, arule, slug, req, relations, policies, prereq_edges, withdraw_id=None):
    """The resolver for any relation set: DB lookups stubbed, record=False."""
    rels = {s: make_relation(s, spec, arule) for s, spec in relations.items()}
    pol_objs = {}
    for p in policies.values():
        obj = SimpleNamespace(**p)
        obj.version_family_id = p["id"]
        if p["id"] == withdraw_id:
            obj.status = "withdrawn"
            obj.withdrawn_reason = "What-if: policy withdrawn for this run."
        pol_objs[p["id"]] = obj
    mgr = m.AuthorityResolutionManager()
    mgr.resolve_relation_ref = lambda db, ref: rels.get(ref)
    mgr._family_slug_of = lambda db, rel: rel.slug
    mgr._materialise_refs = lambda db, rel, req_, rctx: []
    fake_repo = SimpleNamespace(list_for_family=lambda db, relation_family_slug: prereq_edges.get(relation_family_slug, []))
    fake_policy_repo = SimpleNamespace(get=lambda db, pid: pol_objs.get(pid))
    with mock.patch.object(m, "authority_prerequisite_repo", fake_repo), \
            mock.patch.object(apol, "authority_policy_repo", fake_policy_repo), \
            mock.patch.object(apol.AuthorityPolicyManager, "documents", lambda self, db, policy_id: []):
        return trim(mgr.resolve(None, slug, dict(req), record=False))


def grid(names, options):
    import itertools
    return [dict(zip(names, combo)) for combo in itertools.product(*options)]


def demo_grids(m, apol, arule):
    out = {}
    # a. Trade Promotion budget approval: market, budget, VP sign-off, margin.
    names_a = ["market", "budget", "vp", "margin"]
    opts_a = [["DE", "AT"], [400000, 620000, 2300000], ["no", "yes"], [17.5, 13.0]]
    grid_a = {}
    for combo in grid(names_a, opts_a):
        req = dict(REQ_BASE, market=combo["market"], budget_usd=combo["budget"],
                   has_vp_sign_off=combo["vp"] == "yes", expected_margin_pct=combo["margin"])
        key = "|".join(str(combo[n]) for n in names_a)
        res = run_ar(m, apol, arule, "trade-promotion-budget-approval", req, RELATIONS, POLICIES, PREREQ_TP)
        grid_a[key] = {"request": req, "result": res, "digest": digest(res)}
    out["a"] = {"names": names_a, "options": dict(zip(names_a, opts_a)), "grid": grid_a}

    # b. Access grant: rule variant, self-grant, MFA, SoD conflict, privileged, co-signed.
    names_b = ["rule", "self", "mfa", "sod", "priv", "cosigned"]
    opts_b = [["seed", "cosign"], ["no", "yes"], ["yes", "no"], ["no", "yes"], ["no", "yes"], ["no", "yes"]]
    grid_b = {}
    for combo in grid(names_b, opts_b):
        requester = "platform.lead@demo.local"
        grantee = requester if combo["self"] == "yes" else "platform.engineer@demo.local"
        slug = "production-platform-access-grant" if combo["rule"] == "seed" else "production-platform-access-grant-cosign"
        req = {"actor_identity": requester, "action": "approve", "grantee": grantee, "env": "production", "tier": "platform",
               "mfa_enabled": combo["mfa"] == "yes", "has_sod_conflict": combo["sod"] == "yes",
               "privileged": combo["priv"] == "yes", "cosigned": combo["cosigned"] == "yes", "object_id": "PLATFORM-GRANT-0031"}
        key = "|".join(str(combo[n]) for n in names_b)
        res = run_ar(m, apol, arule, slug, req, DEMO_RELATIONS, POLICIES, {})
        grid_b[key] = {"request": req, "result": res, "digest": digest(res)}
    out["b"] = {"names": names_b, "options": dict(zip(names_b, opts_b)), "grid": grid_b}

    # c. Vendor award: amount, who is asking, CFO co-signature; the CFO relation is run separately.
    names_c = ["amount", "role", "cfo"]
    opts_c = [[200000, 600000, 1400000, 2500000], ["Head of Procurement", "Programme sponsor"], ["no", "yes"]]
    grid_c, cfo_c = {}, {}
    for combo in grid(names_c, opts_c):
        req = {"actor_identity": "head.procurement@demo.local" if combo["role"] == "Head of Procurement" else "sponsor@demo.local",
               "action": "approve", "object_id": "AWARD-0007", "payAmount": combo["amount"],
               "actor_role": combo["role"], "has_cfo_cosign": combo["cfo"] == "yes"}
        key = "|".join(str(combo[n]) for n in names_c)
        res = run_ar(m, apol, arule, "cpo-award", req, DEMO_RELATIONS, POLICIES, {})
        grid_c[key] = {"request": req, "result": res, "digest": digest(res)}
    for amt in opts_c[0]:
        req = {"actor_identity": "cfo@demo.local", "action": "approve", "object_id": "AWARD-0007",
               "payAmount": amt, "actor_role": "Chief Financial Officer"}
        res = run_ar(m, apol, arule, "cfo-cosign", req, DEMO_RELATIONS, POLICIES, {})
        cfo_c[str(amt)] = {"request": req, "result": res, "digest": digest(res)}
    out["c"] = {"names": names_c, "options": dict(zip(names_c, opts_c)), "grid": grid_c, "cfo": cfo_c}
    return out


PREREQ_TP = {"trade-promotion-budget-approval": [
    SimpleNamespace(prerequisite_family_slug="market-compliance", required=True),
    SimpleNamespace(prerequisite_family_slug="budget-delegation", required=True)]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="path to src/backend of the worktree")
    ap.add_argument("--write", help="deck.html to update between ARF-DATA markers")
    args = ap.parse_args()

    m, apol, arule = load_engine(Path(args.repo).resolve())
    policies = POLICIES
    prereq_edges = PREREQ_TP
    results = []
    for sc in SCENARIOS:
        out = run_scenario(m, apol, arule, sc, RELATIONS, policies, prereq_edges,
                           tp_withdrawn=sc.get("withdraw_tp_pol", False))
        results.append({"key": sc["key"], "label": sc["label"], "request": sc["req"],
                        "result": trim(out), "digest": digest(trim(out))})
    again = trim(run_scenario(m, apol, arule, SCENARIOS[0], RELATIONS, policies, prereq_edges))
    same = digest(again) == results[0]["digest"]
    assert same, "resolver is not deterministic for scenario A"
    agent_b = dict(SCENARIOS[0]["req"], actor_identity="trade.marketing.director@demo.local")
    agent_b_out = trim(run_scenario(m, apol, arule, {"req": agent_b}, RELATIONS, policies, prereq_edges))
    assert digest(agent_b_out) == results[0]["digest"]

    dna_rows = []
    for slug, spec in RELATIONS.items():
        d = spec["dna"]
        dna_rows.append({"slug": slug, "stored": d["magnitude"], "recombined": dna_recombined(d),
                         "ceiling": d["ceiling"], "direction": d["direction"], "dimensions": d["dimensions"]})
    dna_rows.append({"slug": "production-platform-access-grant", "stored": 0.08,
                     "recombined": dna_recombined({"dimensions": {"people": 0.04, "policy": 0.04, "structural": 0.0}}),
                     "ceiling": 0.3, "direction": "documented-exceeds-actual",
                     "dimensions": {"people": 0.04, "policy": 0.04, "structural": 0.0}})
    dna_rows.append({"slug": "data-product-decommissioning", "stored": 0.42,
                     "recombined": dna_recombined({"dimensions": {"people": 0.15, "policy": 0.22, "structural": 0.05}}),
                     "ceiling": 0.3, "direction": "actual-exceeds-documented",
                     "dimensions": {"people": 0.15, "policy": 0.22, "structural": 0.05}})

    demos = demo_grids(m, apol, arule)
    agent_b_digest = digest(agent_b_out)
    data = {
        "scenarios": results,
        "deterministic": same,
        "agent_b_digest": agent_b_digest,
        "two_agents_identical": agent_b_digest == results[0]["digest"],
        "ar": {k: {"name": v["name"], "status": v["status"], "version": v["version"], "actor_role": v["actor_role"],
                   "action": v["action"], "object_type": v["object_type"],
                   "domain_context": {"scope": v["domain_context"]["scope"], "params": {k2: x for k2, x in v["domain_context"]["params"].items() if k2 != "brand"}},
                   "rule": v["rule"], "policy_clause_refs": v["policy_clause_refs"], "prereqs": v["prereqs"],
                   "dna": v["dna"], "affirmations": v["affirmations"], "usage": v["usage"],
                   "approved": v["approved"], "denied": v["denied"]} for k, v in RELATIONS.items()},
        "policies": [{"key": p["policy_key"], "version": p["version"], "status": p["status"],
                      "title": p["title"], "effective_from": p["effective_from"].date().isoformat(),
                      "effective_to": p["effective_to"].date().isoformat() if p["effective_to"] else None,
                      "withdrawn_reason": p["withdrawn_reason"],
                      "clauses": p["clauses"], "parent": p["parent_policy_id"]} for p in policies.values()],
        "dna_rows": dna_rows,
        "other_ars": OTHER_ARS,
        "demos": demos,
        "rules": {"trade": RELATIONS["trade-promotion-budget-approval"]["rule"],
                  "access": access_spec("seed")["rule"], "access_cosign": access_spec("cosign")["rule"],
                  "cpo": CPO_SPEC["rule"], "cfo": CFO_SPEC["rule"]},
    }
    out_dir = DECK / "data"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "arf_scenarios.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.write:
        deck = Path(args.write)
        text = deck.read_text(encoding="utf-8")
        begin, end = "/* ARF-DATA:BEGIN */", "/* ARF-DATA:END */"
        i, j = text.index(begin) + len(begin), text.index(end)
        deck.write_text(text[:i] + "\n  const ARF = " + json.dumps(data, ensure_ascii=False) + ";\n  " + text[j:], encoding="utf-8")
        print(f"wrote data into {deck}")
    for r in results:
        print(r["key"], r["result"]["verdict"], "|", r["result"]["reason"])
    print("demo grids:", {k: len(v["grid"]) for k, v in demos.items()}, "cfo:", len(demos["c"]["cfo"]))
    print("deterministic:", same, "| two agents identical:", data["two_agents_identical"])


if __name__ == "__main__":
    main()
