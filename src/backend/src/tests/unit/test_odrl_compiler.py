"""Golden tests: ODRL policies → Entitlement IR → Unity Catalog grants."""
from datetime import datetime, timezone

from src.common import odrl
from src.common import uc_policy_adapter as uc
from src.common.odrl_compiler import AbacConfig, PolicyInput, compile_policies, typed_principal

NOW = datetime(2026, 10, 17, tzinfo=timezone.utc)
AUD = "urn:ontos:audience:analysts"
COL = "urn:ontos:asset-collection:restricted"


def _policy(rules, uid="urn:ontos:policy:p1", conflict="prohibit", name="P1"):
    return PolicyInput(doc={"uid": uid, "type": "Set", "conflict": conflict, **rules}, id=uid, name=name, version="1.0.0")


def _compile(*policies, audiences=None, collections=None, directory=None):
    return compile_policies(list(policies), audiences or {}, collections or {}, directory, now=NOW)


def _keys(grants):
    return {(g.principal, g.securable_type, g.securable_name, g.privilege) for g in grants}


def test_read_on_table_adds_implied_use_privileges():
    plan = _compile(_policy({"permission": [{"target": "uc:Main.Sales.Orders", "action": "read", "assignee": "group:analysts"}]}))
    grants = uc.build_grants(plan)
    assert _keys(grants) == {
        ("analysts", "table", "main.sales.orders", "SELECT"),
        ("analysts", "catalog", "main", "USE_CATALOG"),
        ("analysts", "schema", "main.sales", "USE_SCHEMA"),
    }
    implied = {g.privilege: g.implied for g in grants}
    assert implied == {"SELECT": False, "USE_CATALOG": True, "USE_SCHEMA": True}


def test_audience_members_and_business_role_refinement_resolve_via_directory():
    audiences = {AUD: odrl.CollectionDef(AUD, "Analysts", refinement=[
        {"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}])}
    directory = lambda: [("ana@example.com", {"ontos:businessRole": ["Analyst"]}),  # noqa: E731
                         ("bob@example.com", {"ontos:businessRole": ["Steward"]})]
    plan = _compile(_policy({"permission": [{"target": "uc:main.sales", "action": "read", "assignee": AUD}]}),
                    audiences=audiences, directory=directory)
    assert {e.principal for e in plan.entitlements} == {"user:ana@example.com"}


def test_group_refinement_compiles_to_groups_without_directory():
    audiences = {AUD: odrl.CollectionDef(AUD, "Analysts", refinement=[
        {"leftOperand": "ontos:group", "operator": "isAnyOf", "rightOperand": ["g1", "g2"]}])}
    plan = _compile(_policy({"permission": [{"target": "uc:main", "action": "read", "assignee": AUD}]}), audiences=audiences)
    assert {e.principal for e in plan.entitlements} == {"group:g1", "group:g2"}


ANALYST_REFINEMENT = [{"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}]
GAP_MEMBERS = ["ana@example.com", "bob@example.com", "carl@example.com"]


def _gap_directory():
    # carl has no businessRole at all: the refinement can't be decided for him.
    return [("ana@example.com", {"ontos:businessRole": ["Analyst"]}),
            ("bob@example.com", {"ontos:businessRole": ["Steward"]}),
            ("carl@example.com", {})]


def test_refined_prohibition_denies_directory_user_missing_the_attribute():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": {"members": GAP_MEMBERS}}],
        "prohibition": [{"target": "uc:main.sales", "action": "read",
                         "assignee": {"members": GAP_MEMBERS, "refinement": ANALYST_REFINEMENT}}]}),
        directory=_gap_directory)
    assert {e.principal for e in plan.entitlements} == {"user:bob@example.com"}  # ana matches, carl is denied, bob stays out
    assert not plan.has_errors
    assert any(i.code == "prohibition_missing_operand" and "ontos:businessRole" in i.message
               and "carl@example.com" in i.message for i in plan.issues)


def test_directory_only_refined_prohibition_denies_user_missing_the_attribute():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": {"members": GAP_MEMBERS}}],
        "prohibition": [{"target": "uc:main.sales", "action": "read",
                         "assignee": {"refinement": ANALYST_REFINEMENT}}]}),
        directory=_gap_directory)
    assert {e.principal for e in plan.entitlements} == {"user:bob@example.com"}
    assert any(i.code == "prohibition_missing_operand" and "ontos:businessRole" in i.message for i in plan.issues)


def test_refined_permission_does_not_grant_directory_user_missing_the_attribute():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read",
                        "assignee": {"members": GAP_MEMBERS, "refinement": ANALYST_REFINEMENT}}]}),
        directory=_gap_directory)
    assert {e.principal for e in plan.entitlements} == {"user:ana@example.com"}  # carl (missing) is not granted


def test_refinement_only_prohibition_denies_direct_grants_outside_the_directory():
    # dan (user) and sp:svc-1 hold no business role, so the directory never lists them. The missing
    # operand counts as matching for a prohibition, as in check_access: both are denied. bob's role is present.
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read",
                        "assignee": {"members": ["bob@example.com", "dan@example.com", "sp:svc-1"]}}],
        "prohibition": [{"target": "uc:main.sales", "action": "read",
                         "assignee": {"refinement": ANALYST_REFINEMENT}}]}),
        directory=lambda: [("bob@example.com", {"ontos:businessRole": ["Steward"]})])
    assert {e.principal for e in plan.entitlements} == {"user:bob@example.com"}
    assert not plan.has_errors
    assert any(i.code == "prohibition_missing_operand" and "ontos:businessRole" in i.message
               and "user:dan@example.com" in i.message and "sp:svc-1" in i.message for i in plan.issues)


def test_refinement_only_prohibition_over_group_grant_is_inexact():
    # Group membership can't be decided per member, so the prohibition can't be enforced exactly.
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:analysts"}],
        "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": {"refinement": ANALYST_REFINEMENT}}]}),
        directory=_gap_directory)
    assert plan.has_errors
    assert any(i.code == "prohibition_inexact" and "group:analysts" in i.message for i in plan.issues)


def test_no_assignee_and_empty_audience_grant_nothing():
    audiences = {AUD: odrl.CollectionDef(AUD, "Empty")}
    plan = _compile(_policy({"permission": [
        {"target": "uc:main", "action": "ontos:browse"},
        {"target": "uc:hr", "action": "read", "assignee": AUD}]}), audiences=audiences)
    assert uc.build_grants(plan) == []
    assert [(i.severity, i.code) for i in plan.issues] == [("warning", "assignee_missing"), ("info", "no_principals")]


def test_everyone_maps_to_account_users_and_empty_audience_grants_nothing():
    audiences = {AUD: odrl.CollectionDef(AUD, "Empty")}
    plan = _compile(_policy({"permission": [
        {"target": "uc:main", "action": "ontos:browse", "assignee": "everyone"},
        {"target": "uc:hr", "action": "read", "assignee": AUD}]}), audiences=audiences)
    grants = uc.build_grants(plan)
    assert _keys(grants) == {("account users", "catalog", "main", "BROWSE")}


def test_permission_without_assignee_grants_nobody():
    plan = _compile(_policy({"permission": [{"target": "uc:main.sales.orders", "action": "read"}]}))
    assert plan.entitlements == []
    assert [(i.severity, i.code) for i in plan.issues] == [("warning", "assignee_missing")]


def test_prohibition_without_assignee_is_an_error_and_denies_nothing():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}],
        "prohibition": [{"target": "uc:main.sales.orders", "action": "read"}]}))
    assert [e.principal for e in plan.entitlements] == ["group:analysts"]
    assert [(i.severity, i.code) for i in plan.issues] == [("error", "prohibition_no_assignee")]
    assert plan.has_errors


def test_unbound_offer_prohibition_without_subject_binds_everyone_at_compile():
    # #1194 review: an Offer without a subject binds everyone, so its unbound term denies the grant it covers.
    offer = PolicyInput(doc={"uid": "urn:ontos:policy:o", "type": "Offer", "conflict": "prohibit",
                             "prohibition": [{"target": "uc:main.sales.pii", "action": "use", "assigner": "user:o@x.com"}]},
                        id="o", name="Offer", version="1.0.0")
    other = _policy({"permission": [{"target": "uc:main.sales.pii", "action": "read", "assignee": "group:g"}]})
    plan = _compile(offer, other)
    assert plan.entitlements == [] and not plan.has_errors
    assert "denied_by_prohibition" in [i.code for i in plan.issues]


def test_a_permission_with_no_assignee_grants_nothing_not_everyone():
    """#1085 review: no assignee is not 'account users'. Naming everyone is the only way to grant to everyone."""
    plan = _compile(_policy({"permission": [{"target": "uc:main", "action": "ontos:browse"}]}))
    assert uc.build_grants(plan) == []
    assert not plan.entitlements and (plan.gated or plan.issues)
    [issue] = [i for i in plan.issues if i.code == "assignee_missing"]
    assert issue.params["everyone"] == "everyone" and "nothing is granted" in issue.message


def test_a_prohibition_with_no_assignee_blocks_with_its_own_message():
    abac = AbacConfig(mask_function="gov.abac.mask")
    for rule, config in (({"target": "uc:main.sales", "action": "use"}, None),
                         ({"target": "uc:main.sales", "action": "read",  # a column mask needs its principals too
                           "constraint": [{"leftOperand": "ontos:columnTag", "operator": "eq", "rightOperand": "pii=ssn"}]},
                          abac)):
        plan = compile_policies([_policy({"prohibition": [rule]})], {}, {}, None, now=NOW, abac=config)
        codes = [i.code for i in plan.issues]
        assert plan.has_errors and codes.count("prohibition_no_assignee") == 1
        assert "prohibition_inexact_assignee" not in codes and "prohibition_inexact" not in codes
        assert not any("no assignee —" in i.message for i in plan.issues)  # the reason isn't nested in another message

def test_explicit_everyone_assignee_is_the_everyone_sentinel_not_a_group():
    plan = _compile(_policy({"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "everyone"}]}))
    assert {e.principal for e in plan.entitlements} == {"everyone"}
    assert {g.principal for g in uc.build_grants(plan)} == {"account users"}


def test_full_prohibition_removes_grant_across_policies():
    allow = _policy({"permission": [{"target": "uc:main.hr.salaries", "action": "read", "assignee": "user:ana@example.com"}]})
    deny = _policy({"prohibition": [{"target": "uc:main.hr", "action": "use", "assignee": "user:ana@example.com"}]},
                   uid="urn:ontos:policy:p2", name="P2")
    plan = _compile(allow, deny)
    assert plan.entitlements == [] and not plan.has_errors
    assert any(i.code == "denied_by_prohibition" for i in plan.issues)


def test_narrower_prohibition_is_a_blocking_error():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main", "action": "read", "assignee": "group:analysts"}],
        "prohibition": [{"target": "uc:main.hr", "action": "read", "assignee": "group:analysts"}]}))
    assert plan.has_errors and plan.entitlements == []
    issue = next(i for i in plan.issues if i.code == "prohibition_unenforceable")
    # The error names both conflicting rules and the audience, so the author knows what to change (#1774).
    assert issue.params["prohibited"] == "group:analysts"
    assert issue.params["principal"] == "group:analysts"
    assert "#1" in issue.params["grant"] and "#1" in issue.params["rule"]


def test_blank_group_operand_fails_closed_for_prohibitions():
    for right in ([""], [], None):
        party = {"members": [], "refinement": [{"leftOperand": "ontos:group", "operator": "isAnyOf", "rightOperand": right}]}
        plan = _compile(_policy({
            "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:analysts"}],
            "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": party}]}))
        assert plan.has_errors and any(i.code == "prohibition_inexact_assignee" for i in plan.issues), right


def test_user_prohibition_against_group_grant_is_unenforceable():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:analysts"}],
        "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": "user:eve@example.com"}]}))
    assert plan.has_errors


def test_conflict_perm_lets_permission_win_within_policy_only():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:a"}],
        "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": "group:a"}]}, conflict="perm"))
    assert [e.securable for e in plan.entitlements] == ["uc:main.sales"]


def test_conflict_invalid_voids_policy():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:a"},
                       {"target": "uc:other", "action": "read", "assignee": "group:a"}],
        "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": "group:a"}]}, conflict="invalid"))
    assert plan.entitlements == [] and any(i.code == "policy_conflict_invalid" for i in plan.issues)


def test_duties_purpose_and_abac_operands_are_gated_not_granted():
    plan = _compile(_policy({"permission": [
        {"target": "uc:a", "action": "read", "assignee": "group:g", "duty": [{"action": "ontos:acknowledgeTerms"}]},
        {"target": "uc:b", "action": "read", "assignee": "group:g",
         "constraint": [{"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}]},
        {"target": "uc:c", "action": "read", "assignee": "group:g",
         "constraint": [{"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"}]},
        {"target": "uc:d", "action": "read", "assignee": "group:g",
         "constraint": [{"leftOperand": "ontos:remark", "operator": "eq", "rightOperand": "be nice"}]},
    ]}))
    assert [e.securable for e in plan.entitlements] == ["uc:d"]
    assert plan.entitlements[0].advisories
    assert sorted(g.gate for g in plan.gated) == ["abac", "workflow", "workflow"]


def test_datetime_bounds_become_expiry_and_expired_rules_drop():
    plan = _compile(_policy({"permission": [
        {"target": "uc:a", "action": "read", "assignee": "group:g",
         "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2027-01-01T00:00:00Z"}]},
        {"target": "uc:b", "action": "read", "assignee": "group:g",
         "constraint": [{"leftOperand": "dateTime", "operator": "lt", "rightOperand": "2026-01-01"}]},
        {"target": "uc:c", "action": "read", "assignee": "group:g",
         "constraint": [{"leftOperand": "dateTime", "operator": "gteq", "rightOperand": "2027-06-01"}]},
    ]}))
    assert [(e.securable, e.expires_at) for e in plan.entitlements] == [("uc:a", "2027-01-01T00:00:00Z")]
    assert {i.code for i in plan.issues} >= {"expired", "not_yet_active"}


def test_refined_asset_collection_gates_permission_and_blocks_prohibition():
    cols = {COL: odrl.CollectionDef(COL, "Restricted", members=["uc:main"], refinement=[
        {"leftOperand": "ontos:classification", "operator": "eq", "rightOperand": "restricted"}])}
    plan = _compile(_policy({"permission": [{"target": COL, "action": "read", "assignee": "group:g"}]}), collections=cols)
    assert plan.entitlements == [] and plan.gated[0].gate == "abac"
    plan = _compile(_policy({"prohibition": [{"target": COL, "action": "read", "assignee": "group:g"}]}), collections=cols)
    assert plan.has_errors


def test_unresolved_audience_in_prohibition_fails_closed():
    plan = _compile(_policy({"prohibition": [{"target": "uc:main", "action": "read", "assignee": AUD}]}))
    assert plan.has_errors and any(i.code == "prohibition_inexact_assignee" for i in plan.issues)


def test_foreign_targets_skipped_and_unmapped_action_gated():
    plan = _compile(_policy({"permission": [
        {"target": "urn:x:thing", "action": "read", "assignee": "group:g"},
        {"target": "uc:main.s.t", "action": "ontos:browse", "assignee": "group:g"}]}))
    grants = uc.build_grants(plan)
    assert grants == []
    assert any(i.code == "foreign_target" for i in plan.issues)
    assert any(g.gate == "unsupported" for g in plan.gated)


def test_expiry_merge_unbounded_wins_and_volume_kind():
    plan = _compile(_policy({"permission": [
        {"target": "uc:main.s.files", "action": "read", "assignee": "group:g",
         "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2027-01-01"}]},
        {"target": "uc:main.s", "action": "read", "assignee": "group:g"}]}))
    grants = uc.build_grants(plan, resolve_object_kind=lambda n: "volume")
    by = {(g.securable_name, g.privilege): g for g in grants}
    assert ("main.s.files", "READ_VOLUME") in by
    assert by[("main.s", "USE_SCHEMA")].expires_at is None and by[("main.s", "USE_SCHEMA")].implied is False
    assert by[("main", "USE_CATALOG")].expires_at is None


def test_diff_and_sql_runbook():
    a = uc.UCGrant("analysts", "table", "main.sales.orders", "SELECT")
    b = uc.UCGrant("analysts", "catalog", "main", "USE_CATALOG", implied=True)
    c = uc.UCGrant("old", "schema", "main.x", "USE_SCHEMA")
    d_new = uc.UCGrant("analysts", "catalog", "main", "USE_CATALOG", expires_at="2027-01-01T00:00:00Z")
    diff = uc.diff_grants([a, d_new], [b, c])
    assert [g.principal for g in diff.add] == ["analysts"] and [g.principal for g in diff.remove] == ["old"]
    assert len(diff.update) == 1
    sql = uc.render_sql(diff)
    assert sql == ["REVOKE USE SCHEMA ON SCHEMA `main`.`x` FROM `old`;",
                   "GRANT SELECT ON TABLE `main`.`sales`.`orders` TO `analysts`;"]


def test_live_diff_reports_missing_unmanaged_and_stale():
    desired = [uc.UCGrant("a", "table", "m.s.t", "SELECT")]
    managed = [uc.UCGrant("old", "table", "m.s.t", "SELECT")]
    live = {("table", "m.s.t"): [{"principal": "old", "privileges": ["SELECT"]},
                                 {"principal": "manual", "privileges": ["MODIFY"]}]}
    out = uc.live_diff(managed, desired, live)
    assert [r["principal"] for r in out["missing"]] == ["a"]
    assert [r["principal"] for r in out["unmanaged"]] == ["manual"]
    assert [r["principal"] for r in out["stale"]] == ["old"] and out["in_sync"] is False


def test_typed_principal():
    assert typed_principal("mailto:A@x.com") == "user:a@x.com"
    assert typed_principal("data-eng") == "group:data-eng"
    assert typed_principal("x@y.z") == "user:x@y.z"


# ------------------------------------------------------------ review findings

def test_prohibition_matches_principals_case_insensitively():
    plan = _compile(_policy({
        "permission": [{"target": "uc:main.hr", "action": "read", "assignee": "user:Alice@corp.com"}],
        "prohibition": [{"target": "uc:main.hr", "action": "read", "assignee": "alice@corp.com"}]}))
    assert plan.entitlements == []


def test_expiry_merge_compares_instants_not_strings():
    assert uc._merge_expiry("2026-12-31T23:59:59Z", "2026-12-31T23:59:59.500000Z") == "2026-12-31T23:59:59.500000Z"


def test_preexisting_ledger_grants_are_untracked_not_revoked():
    shared = uc.UCGrant("account users", "catalog", "main", "USE_CATALOG", implied=True, preexisting=True)
    own = uc.UCGrant("account users", "table", "main.s.t", "SELECT")
    diff = uc.diff_grants([], [shared, own])
    assert [g.privilege for g in diff.remove] == ["SELECT"] and [g.privilege for g in diff.untrack] == ["USE_CATALOG"]
    assert uc.render_sql(diff) == ["REVOKE SELECT ON TABLE `main`.`s`.`t` FROM `account users`;"]


# ------------------------------------------------------------ /review findings (2nd pass)

def test_void_policy_prohibitions_still_deny_other_policies():
    void = _policy({  # no conflict strategy → spec default 'invalid'
        "permission": [{"target": "uc:main.hr", "action": "read", "assignee": "group:g"}],
        "prohibition": [{"target": "uc:main.hr", "action": "read", "assignee": "group:g"}]}, conflict=None)
    other = _policy({"permission": [{"target": "uc:main.hr", "action": "read", "assignee": "group:g"}]},
                    uid="urn:ontos:policy:p2", name="P2")
    for order in ((void, other), (other, void)):
        plan = _compile(*order)
        assert plan.entitlements == []
        assert [i.code for i in plan.issues if i.severity == "error"] == ["policy_conflict_invalid"]
        assert [i.code for i in plan.issues if i.severity == "warning"] == ["policy_void"]


def test_void_policy_keeps_prohibitions_drops_permissions_and_warns():
    void = _policy({
        "permission": [{"target": "uc:fin.x", "action": "read", "assignee": "group:a"}],
        "prohibition": [{"target": "uc:fin.x", "action": "read", "assignee": "group:a"}]},
        conflict="invalid", name="A")
    other = _policy({"permission": [{"target": "uc:fin.x", "action": "read", "assignee": "everyone"}]},
                    uid="urn:ontos:policy:p2", name="B")
    plan = _compile(void, other)
    assert not any(e.principal == "group:a" for e in plan.entitlements)
    assert plan.entitlements == []
    warnings = [i for i in plan.issues if i.code == "policy_void"]
    assert len(warnings) == 1 and warnings[0].severity == "warning"
    assert "A" in warnings[0].message and "group:a" in warnings[0].message and "uc:fin.x" in warnings[0].message


def test_scheduled_prohibition_becomes_the_grant_expiry():
    plan = _compile(
        _policy({"permission": [{"target": "uc:main.hr", "action": "read", "assignee": "group:g"}]}),
        _policy({"prohibition": [{"target": "uc:main", "action": "use", "assignee": "group:g",
                                  "constraint": [{"leftOperand": "dateTime", "operator": "gteq",
                                                  "rightOperand": "2026-11-01T00:00:00Z"}]}]},
                uid="urn:ontos:policy:p2", name="P2"))
    assert [(e.securable, e.expires_at) for e in plan.entitlements] == [("uc:main.hr", "2026-11-01T00:00:00Z")]
    assert not plan.has_errors


def test_live_diff_ignores_principal_case():
    desired = [uc.UCGrant("jane.doe@corp.com", "table", "m.s.t", "SELECT")]
    out = uc.live_diff(desired, desired, {("table", "m.s.t"): [{"principal": "Jane.Doe@corp.com", "privileges": ["SELECT"]}]})
    assert out["in_sync"] and out["missing"] == [] and out["unmanaged"] == []



def _product_offer(subject=True):
    doc = {"uid": "urn:ontos:policy:o", "type": "Offer", "conflict": "prohibit",
           "permission": [{"target": "uc:main.sales", "action": "read", "assigner": "user:o@x.com"}],
           "prohibition": [
               # Unbound product term: binds every Agreement (a subject's Offer) or everyone (no subject).
               {"target": "uc:main.sales.pii", "action": "use", "assigner": "user:o@x.com"},
               {"target": "uc:main.sales.pii", "action": "use", "assigner": "user:o@x.com",
                "assignee": "user:banned@x.com"}]}
    if subject:
        doc[odrl.SUBJECT_KEY] = "data_product:p1"
    return PolicyInput(doc=doc, id="o", name="Offer", version="1.0.0")


def test_offer_permissions_are_gated_and_a_products_unbound_terms_skip_set_grants():
    other = _policy({"permission": [{"target": "uc:main.sales.pii", "action": "read", "assignee": "user:ok@x.com"},
                                    {"target": "uc:main.sales.pii", "action": "read", "assignee": "user:banned@x.com"}]})
    plan = _compile(_product_offer(), other)
    assert [e.principal for e in plan.entitlements] == ["user:ok@x.com"]
    assert [g.gate for g in plan.gated] == ["workflow"]


def test_a_products_unbound_offer_terms_bind_every_agreement():
    """#1194 review: an Agreement that didn't snapshot the terms (concluded before the Offer version, a direct
    table grant, hand-made) is still bound; a Set grant isn't."""
    agreement = PolicyInput(doc={"uid": "urn:ontos:policy:a", "type": "Agreement", "conflict": "prohibit",
                                 "permission": [{"target": "uc:main.sales.pii", "action": "read",
                                                 "assignee": "user:early@x.com", "assigner": "user:o@x.com"}]},
                            id="a", name="Agreement", version="1.0.0")
    plan = _compile(_product_offer(), agreement)
    assert plan.entitlements == []
    assert any(i.code == "denied_by_prohibition" for i in plan.issues)


def test_an_offer_without_a_subject_binds_everyone():
    """#1194 review: unbound terms of an Offer with no subject bind every grant, as before the Offer change."""
    other = _policy({"permission": [{"target": "uc:main.sales.pii", "action": "read", "assignee": "group:analysts"}]})
    plan = _compile(_product_offer(subject=False), other)
    assert plan.entitlements == []


def test_a_set_inheriting_an_active_offer_gets_no_grant_from_the_offer():
    """#1085 review: an Offer's permissions reach no one through a child that inherits them."""
    offer = PolicyInput(doc={"uid": "urn:ontos:policy:o", "type": "Offer", "conflict": "prohibit",
                             "permission": [{"target": "uc:main.sales", "action": "read", "assigner": "user:o@x.com"}]},
                        id="o", name="Offer", version="1.0.0")
    child = _policy({"inheritFrom": ["urn:ontos:policy:o"]})
    plan = _compile(offer, child)
    assert plan.entitlements == []


def test_a_party_keyed_fulfilment_unlocks_only_that_party_at_compile_time():
    """#1195: Ana's acceptance of the terms compiles Ana's grant, not Bob's, although both carry the duty."""
    policy = _policy({"permission": [
        {"target": "uc:main.sales", "action": "read", "assignee": "user:ana@x.com",
         "duty": [{"action": "ontos:acknowledgeTerms"}]},
        {"target": "uc:main.hr", "action": "read", "assignee": "user:bob@x.com",
         "duty": [{"action": "ontos:acknowledgeTerms"}]}]})
    policy.fulfilled_parties = {("ontos:acknowledgeTerms", "user:ana@x.com")}
    plan = _compile(policy)
    assert [e.principal for e in plan.entitlements] == ["user:ana@x.com"]
    assert [g.gate for g in plan.gated] == ["workflow"]


def test_a_group_assignee_is_never_unlocked_by_a_party_record():
    policy = _policy({"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:contractors",
                                      "duty": [{"action": "ontos:acknowledgeTerms"}]}]})
    policy.fulfilled_parties = {("ontos:acknowledgeTerms", "user:ana@x.com")}
    assert _compile(policy).entitlements == []


def test_an_unconditional_read_does_not_drop_the_filter_on_a_filtered_modify():
    """Isaac review: the moot-filter check is per action. An unconditional read moots the read filter only;
    the filtered modify on the same table keeps its row filter (no unfiltered write)."""
    plan = compile_policies([_policy({"permission": [
        {"target": "uc:main.sales", "action": "read", "assignee": "user:ana@x.com"},
        {"target": "uc:main.sales.orders", "action": "read", "assignee": "user:ana@x.com",
         "constraint": [{"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"}]},
        {"target": "uc:main.sales.orders", "action": "modify", "assignee": "user:ana@x.com",
         "constraint": [{"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"}]}]})],
        {}, {}, None, now=NOW, abac=AbacConfig(row_filter_function="main.sec.eu_filter"))
    unfiltered_modify = [e for e in plan.entitlements if e.action == "modify" and e.row_filter is None]
    assert unfiltered_modify == []  # the filtered modify is never shipped without its filter



# ------------------------------------------------------------ #1085 review (minor)

def test_a_prohibition_target_that_matches_nothing_blocks_the_release():
    """uc:*, uc:main.*.* and non-UC prohibition targets passed and denied nothing."""
    grant = {"target": "uc:main.sales.orders", "action": "read", "assignee": "group:a"}
    for target in ("uc:*", "uc:main.*.*", "urn:ontos:data_product:x"):
        plan = _compile(_policy({"permission": [grant], "prohibition": [
            {"target": target, "action": "read", "assignee": "group:a"}]}))
        assert plan.has_errors and any(i.code == "prohibition_target_unenforceable" for i in plan.issues), target
    ok = _compile(_policy({"permission": [grant], "prohibition": [
        {"target": "uc:main.sales.*", "action": "read", "assignee": "group:a"}]}))
    assert not ok.has_errors and ok.entitlements == []  # a trailing .* is exact: denied


def test_check_access_applies_a_prohibition_it_cannot_match_exactly():
    pol = odrl.normalize_policy({"@type": "Set", "uid": "p", "conflict": "prohibit",
                                 "permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "user:a@x.com"}],
                                 "prohibition": [{"target": "uc:*", "action": "read", "assignee": "user:a@x.com"}]})
    req = odrl.AccessRequest(principal="a@x.com", action="read", asset="uc:main.sales.orders")
    assert odrl.evaluate([pol], req).verdict == odrl.VERDICT_DENY


def test_manage_is_flagged():
    plan = _compile(_policy({"permission": [{"target": "uc:main.sales", "action": "ontos:manage", "assignee": "group:a"}]}))
    grants = uc.build_grants(plan)
    assert ("a", "schema", "main.sales", "MANAGE") in _keys(grants)
    assert any(i.code == "manage_grant" and i.severity == "warning" for i in plan.issues)


def test_a_group_grant_keeps_a_grandfathered_admin_duty_fulfilment_at_compile_time():
    """Pre-#1777 inform fulfilments are grandfathered for group / SP grants: the release must not drop them."""
    policy = _policy({"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:analysts",
                                      "duty": [{"action": "inform"}]}]})
    policy.fulfilled_duties = {"inform"}
    plan = _compile(policy)
    assert len(plan.entitlements) == 1
    assert plan.gated == []


def test_a_user_grant_is_not_unlocked_by_a_policy_level_admin_duty_fulfilment():
    policy = _policy({"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "user:ana@x.com",
                                      "duty": [{"action": "inform"}]}]})
    policy.fulfilled_duties = {"inform"}
    assert _compile(policy).entitlements == []


def test_permission_to_everyone_is_an_everyone_grant_not_a_group_named_everyone():
    """#1085 review: the explicit 'everyone' ref is every party, shipped as the account-wide principal."""
    plan = _compile(_policy({"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "everyone"}]}))
    assert [e.principal for e in plan.entitlements] == ["everyone"]
    assert {g.principal for g in uc.build_grants(plan)} == {uc.UC_EVERYONE_GROUP}


def test_prohibition_on_everyone_denies_a_group_grant_without_an_error():
    """#1085 review: a deny on 'everyone' removes every party's grant; it is not an unenforceable partial overlap."""
    allow = _policy({"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]},
                    uid="urn:ontos:policy:allow", name="Allow")
    deny = _policy({"prohibition": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "everyone"}]},
                   uid="urn:ontos:policy:deny", name="Deny everyone")
    plan = _compile(allow, deny)
    assert not plan.has_errors and plan.entitlements == []
    assert any(i.code == "denied_by_prohibition" for i in plan.issues)


def test_prohibition_on_everyone_stays_fail_closed_when_it_only_partly_overlaps():
    allow = _policy({"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "everyone"}]},
                    uid="urn:ontos:policy:allow", name="Allow everyone")
    deny = _policy({"prohibition": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "everyone"}]},
                   uid="urn:ontos:policy:deny", name="Deny everyone")
    plan = _compile(allow, deny)
    assert plan.has_errors and any(i.code == "prohibition_unenforceable" for i in plan.issues)


def test_prohibition_matching_no_uc_securable_blocks_the_release():
    plan = _compile(_policy({"prohibition": [{"target": "urn:x:thing", "action": "read", "assignee": "group:analysts"}]}))
    assert plan.has_errors and any(i.code == "prohibition_target_unenforceable" for i in plan.issues)
    # A wildcard is a malformed target, reported as such rather than as "matches nothing".
    plan = _compile(_policy({"prohibition": [{"target": "uc:*", "action": "read", "assignee": "group:analysts"}]}))
    assert plan.has_errors and any(i.code == "prohibition_target_unenforceable" for i in plan.issues)


def test_catalog_wildcard_prohibition_is_an_enforced_catalog_deny():
    plan = _compile(_policy({"prohibition": [{"target": "uc:main.*", "action": "read", "assignee": "group:analysts"}]}))
    assert not plan.has_errors and plan.entitlements == []


def test_manage_grant_is_flagged_like_use():
    plan = _compile(_policy({"permission": [{"target": "uc:main.s.t", "action": "ontos:manage", "assignee": "group:g"}]}))
    grants = uc.build_grants(plan)
    assert {g.privilege for g in grants} >= {"MANAGE"}
    assert any(i.code == "manage_grant" and i.severity == "warning" for i in plan.issues)


def test_prohibition_mixing_uc_and_foreign_members_is_a_blocking_error():
    # A partial deny would silently skip the foreign member: prohibitions must be exact.
    cols = {COL: odrl.CollectionDef(COL, "Mixed", members=["uc:main.hr", "urn:x:thing"])}
    plan = _compile(_policy({"prohibition": [{"target": COL, "action": "read", "assignee": "group:g"}]}), collections=cols)
    assert plan.has_errors and any(i.code == "prohibition_target_unenforceable" for i in plan.issues)


def test_wildcard_uc_target_is_a_compile_error_not_a_foreign_skip():
    for target in ("uc:main.sales_*", "uc:*"):
        plan = _compile(_policy({"permission": [{"target": target, "action": "read", "assignee": "group:g"}]}))
        assert plan.has_errors and any(i.code == "wildcard_target" for i in plan.issues)
        assert not any(i.code == "foreign_target" for i in plan.issues)
        plan = _compile(_policy({"prohibition": [{"target": target, "action": "read", "assignee": "group:g"}]}))
        assert plan.has_errors and any(i.code == "wildcard_target" for i in plan.issues)


def test_prohibition_on_empty_collection_is_a_warning_not_an_error():
    cols = {COL: odrl.CollectionDef(COL, "Empty", members=[])}
    plan = _compile(_policy({"prohibition": [{"target": COL, "action": "read", "assignee": "group:g"}]}), collections=cols)
    assert not plan.has_errors
    assert any(i.code == "prohibition_empty_target" and i.severity == "warning" for i in plan.issues)


def test_prohibition_on_non_uc_target_still_matches_nothing_error():
    plan = _compile(_policy({"prohibition": [{"target": "urn:x:thing", "action": "read", "assignee": "group:g"}]}))
    assert plan.has_errors and any(i.code == "prohibition_target_unenforceable" for i in plan.issues)


def _fake_ws(catalog_error=None):
    """Workspace stub: catalogs.get raises ``catalog_error``; everything else is missing unless set."""
    from types import SimpleNamespace

    from databricks.sdk.errors import NotFound

    def getter(error=None):
        def get(*_args, **_kwargs):
            raise error or NotFound("RESOURCE_DOES_NOT_EXIST: not found")
        return get

    return SimpleNamespace(
        catalogs=SimpleNamespace(get=getter(catalog_error)),
        schemas=SimpleNamespace(get=lambda *a, **k: None),
        tables=SimpleNamespace(get=getter()), volumes=SimpleNamespace(read=getter()),
        functions=SimpleNamespace(get=getter()), registered_models=SimpleNamespace(get=getter()))


def _read_orders_plan():
    return _compile(_policy({"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]}))


def test_missing_catalog_is_a_blocking_error_naming_the_catalog():
    from databricks.sdk.errors import NotFound

    from src.controller.access_policy_releases_manager import uc_object_kind_resolver

    plan = _read_orders_plan()
    uc.build_grants(plan, uc_object_kind_resolver(_fake_ws(NotFound("RESOURCE_DOES_NOT_EXIST: catalog main"))))
    assert plan.has_errors
    assert [(i.severity, i.code, i.message) for i in plan.issues] == [
        ("error", "securable_missing", "catalog main does not exist in Unity Catalog")]


def test_permission_denied_on_catalog_is_an_unverified_warning_not_an_error():
    from databricks.sdk.errors import PermissionDenied

    from src.controller.access_policy_releases_manager import uc_object_kind_resolver

    plan = _read_orders_plan()
    uc.build_grants(plan, uc_object_kind_resolver(_fake_ws(PermissionDenied("permission denied"))))
    assert not plan.has_errors
    assert [(i.severity, i.code) for i in plan.issues] == [("warning", "securable_unverified")]


def test_existing_securables_raise_no_existence_issue():
    from types import SimpleNamespace

    from src.controller.access_policy_releases_manager import uc_object_kind_resolver

    ws = _fake_ws()
    ws.catalogs = SimpleNamespace(get=lambda *a, **k: None)
    ws.tables = SimpleNamespace(get=lambda *a, **k: None)
    plan = _read_orders_plan()
    grants = uc.build_grants(plan, uc_object_kind_resolver(ws))
    assert plan.issues == []
    assert ("analysts", "table", "main.sales.orders", "SELECT") in _keys(grants)


def test_a_blank_name_part_is_refused_never_widened_to_the_parent():
    """#1247 review (wrong allow): ``uc:main..t`` parsed as ``main.t``, a whole schema (ALL and FUTURE grants). A blank
    part is an error: nothing is granted and the release can't ship."""
    for target in ("uc:main..t", "snowflake:db..t", "uc:", "uc:.t"):
        plan = _compile(_policy({"permission": [{"target": target, "action": "read", "assignee": "group:g"}]}))
        assert plan.has_errors and any(i.code == "malformed_target" for i in plan.issues), target
        assert not uc.build_grants(plan), target
        plan = _compile(_policy({"prohibition": [{"target": target, "action": "read", "assignee": "group:g"}]}))
        assert plan.has_errors, target


def test_a_blank_principal_name_is_refused_not_rendered_as_an_empty_role():
    """#1247 review: an empty ``group:`` rendered ``TO ROLE ""``. A blank principal is an error, never a grant."""
    for assignee in ("group:", "user:  "):
        plan = _compile(_policy({"permission": [{"target": "uc:main.s.t", "action": "read", "assignee": assignee}]}))
        assert plan.has_errors and any(i.code == "malformed_assignee" for i in plan.issues), assignee
        assert not uc.build_grants(plan), assignee


def test_validation_refuses_blank_names_at_save():
    issues = odrl.validate_policy({"type": "Set", "permission": [
        {"target": "snowflake:db..t", "action": "read", "assignee": "group:"}]})
    assert [i.severity for i in issues] == ["error", "error"]
