"""Snowflake target adapter (P4b): roles for principals, ALL + FUTURE grants for containers."""
import dataclasses
import pytest

from src.common import policy_targets as pt
from src.common import snowflake_policy_adapter as sf
from src.common import uc_policy_adapter as uc
from src.common.odrl_compiler import PolicyInput, compile_policies

SF = sf.SnowflakeAdapter()


@pytest.fixture(autouse=True)
def _snowflake_enabled(monkeypatch):
    """Snowflake is experimental in the beta (off by default): these tests exercise it."""
    from src.common.config import get_settings
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", True, raising=False)


def test_off_by_default_the_registry_stays_ungated_and_only_creating_a_target_is_blocked(monkeypatch):
    from src.common.config import get_settings
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    assert pt.get_adapter("snowflake") is not None and "snowflake" in [a.system for a in pt.adapters()]
    assert pt.adapter_for_ref("snowflake:db.s.t") is not None
    assert "experimental" in pt.disabled_reason("snowflake")
    assert "experimental" in pt.system_problem("snowflake")
    assert pt.system_problem("snowflake", check_enabled=False) is None
    assert pt.system_problem("nope").startswith("Unknown system 'nope' (available: ")
    assert pt.get_adapter("uc") is not None and pt.disabled_reason("uc") is None


def test_off_by_default_the_snowflake_compile_still_builds_its_own_refs(monkeypatch):
    from src.common.config import get_settings
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "group:g"}]})
    grants = pt.get_adapter("snowflake").build(plan, [])
    assert "db.s.t" in {g.securable_name for g in grants}
    # The Unity Catalog compile drops the Snowflake refs.
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "group:g"}]})
    pt.get_adapter("uc").own_plan(plan)
    assert plan.entitlements == []


@pytest.mark.parametrize("raw,on", [("true", True), ("TRUE", True), ("1", True), ("yes", True), ("On", True),
                                    ("t", True), ("y", True), ("enabled", False), ("2", False), ("", False)])
def test_settings_not_initialised_fallback_parses_the_env_like_pydantic(monkeypatch, raw, on):
    import src.common.config as cfg

    def not_initialised():
        raise RuntimeError("settings not initialised")

    monkeypatch.setattr(cfg, "get_settings", not_initialised)
    monkeypatch.setenv("ACCESS_POLICIES_SNOWFLAKE_ENABLED", raw)
    assert pt.adapter_enabled("snowflake") is on


def test_role_and_user_identifiers_are_quoted_and_escaped():
    from src.common.snowflake_policy_adapter import _quote_user, ident_role
    assert ident_role("eu.analysts") == '"EU.ANALYSTS"'
    assert _quote_user("a@x.com") == '"a@x.com"'  # a NAME is kept as mapped, case included
    assert ident_role('we"ird') == '"WE""IRD"' and _quote_user('we"ird') == '"we""ird"'


def _plan(rules, policy_type="Set"):
    doc = {"uid": "urn:ontos:policy:p1", "@type": policy_type, "conflict": "prohibit", **rules}
    return compile_policies([PolicyInput(doc=doc, id="p1", name="P", version="1.0.0")], audiences={},
                            asset_collections={}, directory=lambda: [])


def _keys(grants):
    return {(g.principal, g.securable_type, g.securable_name, g.privilege) for g in grants}


def test_registered_and_owns_only_snowflake_refs():
    assert SF is not None and SF.label == "Snowflake" and pt.CAP_APPLY_GRANTS not in SF.capabilities
    plan = _plan({"permission": [{"target": "snowflake:DB.S.T", "action": "read", "assignee": "group:analysts"},
                                 {"target": "uc:main.s.t", "action": "read", "assignee": "group:analysts"}]})
    SF.own_plan(plan)
    assert [e.securable for e in plan.entitlements] == ["snowflake:db.s.t"]


def test_table_read_for_a_group_uses_the_group_role_and_parent_usage():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "group:analysts"}]})
    SF.own_plan(plan)
    assert _keys(SF.build(plan, None)) == {("ANALYSTS", "table", "db.s.t", "SELECT"),
                                         ("ANALYSTS", "database", "db", "USAGE"),
                                         ("ANALYSTS", "schema", "db.s", "USAGE")}


def test_user_gets_a_derived_role_and_schema_read_becomes_all_and_future():
    plan = _plan({"permission": [{"target": "snowflake:db.s", "action": "read", "assignee": "user:Jane@x.com"}]})
    SF.own_plan(plan)
    grants = SF.build(plan, None)
    role = sf.derived_role("user:Jane@x.com")
    assert role.startswith("ONTOS_U_") and role == sf.derived_role("user:jane@x.com")
    keys = _keys(grants)
    assert ("jane@x.com", "role", role, "MEMBER") in keys
    assert {(role, f"schema:{p}:{w}", "db.s", "SELECT") for p in ("tables", "views") for w in ("all", "future")} <= keys
    sql = SF.render_sql(uc.diff_grants(grants, []))
    assert sql[0].startswith("-- Quoted user names are case-sensitive") and sql[1] == '--   "jane@x.com"'
    assert sql[2] == f'CREATE ROLE IF NOT EXISTS "{role}";'
    assert f'GRANT SELECT ON FUTURE TABLES IN SCHEMA "DB"."S" TO ROLE "{role}";' in sql
    # SCIM keeps the IdP userName as the (case-sensitive) NAME: no upper-casing by default.
    assert sql[-1] == f'GRANT ROLE "{role}" TO USER "jane@x.com";'


def test_user_names_follow_the_target_connection():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:jane@x.com"},
                                 {"target": "snowflake:db.s.t", "action": "read", "assignee": "user:bob@x.com"}]})
    SF.own_plan(plan)
    target = pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection={
        "user_names": {"Jane@X.com": "Jane.Doe@X.com"}, "user_name_case": "upper"})
    diff = uc.diff_grants(SF.build(plan, None, target=target), [])
    sql = SF.render_sql(diff, target)
    assert any(s.endswith('TO USER "Jane.Doe@X.com";') for s in sql)  # explicit map wins, case-insensitive key
    assert any(s.endswith('TO USER "BOB@X.COM";') for s in sql)
    assert sf._quote_user('a"b') == '"a""b"'
    assert '--   "Jane.Doe@X.com"' in sql  # the check names what the script grants to


def test_runbook_comment_cannot_be_broken_out_of():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read",
                                  "assignee": 'user:x@y.com\nGRANT ROLE ACCOUNTADMIN TO USER "EVIL";'}]})
    SF.own_plan(plan)
    sql = SF.render_sql(uc.diff_grants(SF.build(plan, None), []))
    lines = "\n".join(sql).split("\n")
    assert not any(line.startswith("GRANT ROLE ACCOUNTADMIN") for line in lines)
    assert all(not line.startswith("--") or "\n" not in line for line in sql)


def test_connection_settings_are_validated_and_malformed_ones_ignored():
    assert SF.validate_connection({"user_names": {"a@x.com": "A@X.com"}, "user_name_case": "upper", "views": []}) == []
    problems = SF.validate_connection({"user_names": ["A@X.com"], "user_name_case": "title", "views": "v"})
    assert len(problems) == 3
    assert sf.user_name_for({"user_names": ["oops"]})("a@x.com") == "a@x.com"  # never crashes a release
    uc_problems = pt.get_adapter("uc").validate_connection({"anything": 1})  # UC takes no settings: refused by name
    assert len(uc_problems) == 1 and "anything" in uc_problems[0]


def test_revocations_drop_membership_first():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:a@x.com"}]})
    SF.own_plan(plan)
    sql = [s for s in SF.render_sql(uc.diff_grants([], SF.build(plan, None))) if not s.startswith("--")]
    assert sql[0].startswith("REVOKE ROLE") and all(s.startswith("REVOKE") for s in sql)


def test_unsupported_actions_are_gated_and_masks_block():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "ontos:manage", "assignee": "group:g"}]})
    SF.own_plan(plan)
    assert SF.build(plan, None) == [] and plan.gated
    plan2 = _plan({})
    from src.common.odrl_compiler import AbacRule
    plan2.abac = [AbacRule("column_mask", ["group:g"], ["snowflake:db.s.t"], "pii")]
    SF.build(plan2, None)
    assert plan2.has_errors


def test_identifiers_are_quoted_safely():
    assert sf.ident('db.we"ird') == '"DB"."WE""IRD"'


def test_prohibitions_do_not_cross_platforms():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "group:g"}],
                  "prohibition": [{"target": "uc:db.s.t", "action": "read", "assignee": "group:g"}]})
    SF.own_plan(plan)
    assert [e.securable for e in plan.entitlements] == ["snowflake:db.s.t"]


# ------------------------------------------------------------ /review findings (P4b)

def test_adapter_module_imports_first_in_a_fresh_interpreter():
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    out = subprocess.run([sys.executable, "-c", "import src.common.snowflake_policy_adapter as m; "
                          "from src.common import policy_targets as pt; assert pt.get_adapter('snowflake')"],
                         cwd=root, capture_output=True, text=True,
                         env={**__import__("os").environ, "ACCESS_POLICIES_SNOWFLAKE_ENABLED": "true"})
    assert out.returncode == 0, out.stderr


def test_derived_roles_are_per_target():
    assert sf.derived_role("user:a@x.com", "sf-a") != sf.derived_role("user:a@x.com", "sf-b")


def test_database_future_grants_are_repeated_on_schemas_with_their_own():
    plan = _plan({"permission": [{"target": "snowflake:db", "action": "read", "assignee": "group:a"},
                                 {"target": "snowflake:db.s", "action": "read", "assignee": "group:b"}]})
    SF.own_plan(plan)
    keys = _keys(SF.build(plan, None))
    assert ("A", "schema:tables:future", "db.s", "SELECT") in keys
    assert any(i.code == "snowflake_future_precedence" for i in plan.issues)


def test_listed_views_are_granted_on_view():
    plan = _plan({"permission": [{"target": "snowflake:db.s.v", "action": "read", "assignee": "group:a"}]})
    SF.own_plan(plan)
    target = pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection={"views": ["DB.S.V"]})
    grants = SF.build(plan, None, target=target)
    assert ("A", "view", "db.s.v", "SELECT") in _keys(grants)
    assert 'GRANT SELECT ON VIEW "DB"."S"."V" TO ROLE "A";' in SF.render_sql(uc.diff_grants(grants, []))


def test_only_plain_usage_for_shared_roles_is_assumed_preexisting():
    plan = _plan({"permission": [{"target": "snowflake:db", "action": "read", "assignee": "group:a"},
                                 {"target": "snowflake:db.s.t", "action": "read", "assignee": "user:u@x.com"}]})
    SF.own_plan(plan)
    assumed = {(g.principal, g.securable_type) for g in SF.build(plan, None) if SF.assume_preexisting(g)}
    assert assumed == {("A", "database")}


def test_platform_scoped_compile_skips_other_platforms_issues():
    doc = {"uid": "urn:ontos:policy:p1", "@type": "Set", "conflict": "prohibit",
           "permission": [{"target": "uc:main.s.t", "action": "read", "assignee": "group:g"},
                          {"target": "snowflake:db.s.t", "action": "read", "assignee": "group:g"}],
           "prohibition": [{"target": "uc:main.s", "action": "read", "assignee": "group:g"}]}
    plan = compile_policies([PolicyInput(doc=doc, id="p1", name="P", version="1.0.0")], audiences={},
                            asset_collections={}, directory=lambda: [], owns=SF.owns)
    assert not plan.has_errors and [e.securable for e in plan.entitlements] == ["snowflake:db.s.t"]
    assert plan.elsewhere == {"uc:main.s.t", "uc:main.s"}


def test_user_names_that_collide_are_refused_not_silently_merged():
    """#1247 review: keys differing only in case would drop one mapping; two principals on one NAME is a grant
    of one user's memberships to another. Both are refused."""
    assert [p.code for p in SF.validate_connection({"user_names": {"Ana@x.com": "A", "ana@x.com": "B"}})] == [
        "connection_user_names_collide"]
    assert [p.code for p in SF.validate_connection({"user_names": {"a@x.com": "SAME", "b@x.com": "SAME"}})] == [
        "connection_user_names_collide"]
    assert SF.validate_connection({"user_names": {"a@x.com": "A", "b@x.com": "B"}}) == []



def test_a_user_name_mapping_change_revokes_from_the_user_who_holds_the_role():
    """#1247 review: granted to "alice@x.com", then the target mapped the user to "Alice@X.com". The next compile was
    empty and deprecating produced REVOKE ... FROM USER "Alice@X.com", so alice@x.com kept the role."""
    rules = {"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:alice@x.com"}]}

    def build(connection):
        plan = _plan(rules)
        SF.own_plan(plan)
        target = pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection=connection)
        return SF.build(plan, None, target=target), target

    granted, before = build({})
    ledger = [g for g in granted]
    after_grants, after = build({"user_names": {"alice@x.com": "Alice@X.com"}})
    diff = uc.diff_grants(after_grants, ledger)
    sql = SF.render_sql(diff, after)
    role = next(g.securable_name for g in granted if g.securable_type == sf.KIND_ROLE)
    assert f'REVOKE ROLE {sf.ident(role)} FROM USER "alice@x.com";' in sql
    assert f'GRANT ROLE {sf.ident(role)} TO USER "Alice@X.com";' in sql
    # Deprecating the policy later revokes from whoever holds it per the ledger, whatever the mapping says then.
    ledger = [g for g in ledger if g.securable_type != sf.KIND_ROLE] + [g for g in after_grants if g.securable_type == sf.KIND_ROLE]
    gone = SF.render_sql(uc.diff_grants([], ledger), pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection={
        "user_names": {"alice@x.com": "ALICE@X.COM"}}))
    assert f'REVOKE ROLE {sf.ident(role)} FROM USER "Alice@X.com";' in gone

def test_a_changed_user_mapping_revokes_the_name_the_grant_was_made_to():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:alice@x.com"}]})
    SF.own_plan(plan)
    before = pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection={})
    after = pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection={"user_names": {"alice@x.com": "Alice@X.com"}})
    ledger = SF.build(plan, None, target=before)
    sql = SF.render_sql(uc.diff_grants(SF.build(plan, None, target=after), ledger))
    assert any(s.endswith('FROM USER "alice@x.com";') for s in sql)
    assert any(s.endswith('TO USER "Alice@X.com";') for s in sql)


def test_user_names_reject_a_principal_listed_twice_and_several_principals_to_one_name():
    assert any("twice" in p for p in SF.validate_connection({"user_names": {"Jane@X.com": "J1", "jane@x.com": "J2"}}))
    assert any("one NAME" in p for p in SF.validate_connection({"user_names": {"a@x.com": "SAME", "b@x.com": "SAME"}}))
    assert SF.validate_connection({"user_names": {"a@x.com": "A", "b@x.com": "B"}}) == []


def _target_with(connection):
    return pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection=connection)


def test_membership_keeps_the_login_as_principal_and_stores_the_name():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:alice@x.com"}]})
    SF.own_plan(plan)
    grants = SF.build(plan, None, target=_target_with({"user_names": {"alice@x.com": "Alice.X"}}))
    members = [g for g in grants if g.spec]
    assert [(g.principal, g.spec[uc.MEMBER_NAME_KEY]) for g in members] == [("alice@x.com", "Alice.X")]


def test_mapping_change_grants_the_new_name_before_revoking_the_old_one():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:alice@x.com"}]})
    SF.own_plan(plan)
    ledger = SF.build(plan, None, target=_target_with({}))
    after = _target_with({"user_names": {"alice@x.com": "Alice.X"}})
    diff = uc.diff_grants(SF.build(plan, None, target=after), ledger)
    assert [g.spec[uc.MEMBER_NAME_KEY] for g in diff.add if g.spec] == ["Alice.X"]
    assert [g.spec[uc.MEMBER_NAME_KEY] for g in diff.remove if g.spec] == ["alice@x.com"]
    sql = SF.render_sql(diff)
    new = next(i for i, line in enumerate(sql) if line.endswith('TO USER "Alice.X";'))
    old = next(i for i, line in enumerate(sql) if line.endswith('FROM USER "alice@x.com";'))
    assert new < old == len(sql) - 1  # the old NAME's revoke runs last, after the corrected grant


def test_rows_without_a_stored_name_render_through_the_current_mapping():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:alice@x.com"}]})
    SF.own_plan(plan)
    after = _target_with({"user_names": {"alice@x.com": "Alice.X"}})
    legacy = [dataclasses.replace(g, spec=None) for g in SF.build(plan, None, target=_target_with({}))]  # pre-change rows
    ledger = [SF.settle(g, after) for g in legacy]
    assert uc.diff_grants(SF.build(plan, None, target=after), ledger).to_dict()["remove"] == []  # no churn
    assert any(line.endswith('FROM USER "Alice.X";') for line in SF.render_sql(uc.diff_grants([], ledger)))


def test_case_variants_of_one_login_share_one_membership():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:Jane@X.com"},
                                 {"target": "snowflake:db.s.u", "action": "read", "assignee": "user:jane@x.com"}]})
    SF.own_plan(plan)
    members = [g for g in SF.build(plan, None, target=_target_with({})) if g.spec]
    assert [g.principal for g in members] == ["jane@x.com"]


def test_a_mapped_name_equal_to_another_principals_rendered_name_is_an_error():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:a@x.com"},
                                 {"target": "snowflake:db.s.t", "action": "read", "assignee": "user:b@x.com"}]})
    SF.own_plan(plan)
    SF.build(plan, None, target=_target_with({"user_names": {"a@x.com": "B@X.COM"}, "user_name_case": "upper"}))
    issues = [i for i in plan.to_dict()["issues"] if i["code"] == "user_name_collision"]
    assert issues and issues[0]["severity"] == "error" and "B@X.COM" in issues[0]["message"]


def test_padded_user_names_are_rejected_so_validation_and_rendering_agree():
    assert any("space" in p for p in SF.validate_connection({"user_names": {"a@x.com": " A@X.com"}}))
    assert any("space" in p for p in SF.validate_connection({"user_names": {"a@x.com": "A@X.com "}}))


def test_a_target_saved_with_duplicate_logins_reports_a_compile_error():
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:jane@x.com"}]})
    SF.own_plan(plan)
    SF.build(plan, None, target=_target_with({"user_names": {"Jane@X.com": "J1", "jane@x.com": "J2"}}))
    issues = [i for i in plan.to_dict()["issues"] if i["code"] == "connection_user_names_collide"]
    assert issues and issues[0]["severity"] == "error" and "twice" in issues[0]["message"]



def test_render_sql_takes_the_target_like_every_adapter():
    # Agreement releases call render_sql(diff, target) on whichever adapter the target resolves to.
    diff = uc.GrantDiff(remove=[uc.UCGrant("alice@x.com", sf.KIND_ROLE, "r", "USAGE", None, False, [], False, None)])
    assert SF.render_sql(diff, _target_with({})) == SF.render_sql(diff)


def test_legacy_ledger_row_settles_to_the_key_of_a_stored_release_entry():
    # _remaining compares settled ledger keys with release entries: a row stored before NAMEs must match.
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "user:alice@x.com"}]})
    SF.own_plan(plan)
    after = _target_with({"user_names": {"alice@x.com": "Alice.X"}})
    legacy = [dataclasses.replace(g, spec=None) for g in SF.build(plan, None, target=_target_with({}))
              if g.spec]
    stored = [g for g in SF.build(plan, None, target=after) if g.spec]
    assert [SF.settle(g, after).key for g in legacy] == [g.key for g in stored]


def test_a_role_with_dots_in_its_name_is_one_identifier():
    assert sf.ident_role('EU.ANALYSTS') == '"EU.ANALYSTS"' and sf.ident_role('a"b') == '"A""B"'
    plan = _plan({"permission": [{"target": "snowflake:db.s.t", "action": "read", "assignee": "group:eu.analysts"}]})
    SF.own_plan(plan)
    sql = SF.render_sql(uc.diff_grants(SF.build(plan, None), []))
    assert 'GRANT SELECT ON TABLE "DB"."S"."T" TO ROLE "EU.ANALYSTS";' in sql
    assert not any('"EU"."ANALYSTS"' in s for s in sql)


def test_a_held_membership_is_matched_by_its_name_so_a_longer_expiry_extends_it():
    """#1247 review: the provision's held map keyed a membership by the 4-tuple, but a Snowflake membership key carries
    its NAME, so a held membership was re-added instead of extended and a shortened expiry never shipped."""
    from types import SimpleNamespace

    from src.controller.access_agreements import AgreementService

    class Rm:
        def __init__(self, rows, target):
            self.rows, self.target = rows, target

        def active_ledger(self, db, key):
            return self.rows

        def resolve(self, db, key, *, include_deprecated=False):
            return self.target

    target = pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection={"user_names": {"alice@x.com": "Alice@X.com"}})
    held = SimpleNamespace(principal="alice@x.com", securable_type=sf.KIND_ROLE, securable_name="ontos_sales",
                           privilege=sf.PRIV_MEMBER, expires_at="2026-06-01T00:00:00Z", implied=False, sources=[],
                           preexisting=False, spec={uc.MEMBER_NAME_KEY: "Alice@X.com"})
    grant = uc.UCGrant("alice@x.com", sf.KIND_ROLE, "ontos_sales", sf.PRIV_MEMBER, "2027-06-01T00:00:00Z", False, [],
                       False, {uc.MEMBER_NAME_KEY: "Alice@X.com"})
    diff = AgreementService._provision_diff(None, Rm([held], target), {"target": "sf", "plan": {"grants": [grant.to_dict()]}})
    assert not diff.add
    assert [g.expires_at for g in diff.update] == ["2027-06-01T00:00:00Z"]


def test_a_revocation_shrinks_a_held_membership_matched_by_its_name():
    """#1247 review: the revocation keyed the ledger by the raw grant key, but a Snowflake membership key carries its
    NAME (a legacy row stores none, so only the settled key matches), so a membership the ended Agreement was credited
    with never moved to the shorter expiry that still wants it, and the user stayed in the role too long."""
    from types import SimpleNamespace

    from src.controller.access_agreements import AgreementService

    class Rm:
        def __init__(self, rows, target):
            self.rows, self.target = rows, target

        def active_ledger(self, db, key):
            return self.rows

        def resolve(self, db, key, *, include_deprecated=False):
            return self.target

    target = pt.ResolvedTarget(key="sf", label="SF", adapter=SF, connection={"user_names": {"alice@x.com": "Alice@X.com"}})
    held = SimpleNamespace(principal="alice@x.com", securable_type=sf.KIND_ROLE, securable_name="ontos_sales",
                           privilege=sf.PRIV_MEMBER, expires_at="2027-06-01T00:00:00Z", implied=False,
                           sources=[{"policy_uid": "urn:agreement:ended"}, {"policy_uid": "urn:policy:other"}],
                           preexisting=False, spec=None)  # a legacy row: no NAME stored
    shorter = uc.UCGrant("alice@x.com", sf.KIND_ROLE, "ontos_sales", sf.PRIV_MEMBER, "2026-06-01T00:00:00Z", False,
                         [{"policy_uid": "urn:policy:other"}], False, {uc.MEMBER_NAME_KEY: "Alice@X.com"})
    longer = dataclasses.replace(shorter, expires_at="2028-06-01T00:00:00Z")
    rm = Rm([held], target)
    moved = AgreementService._revocation_resource(None, rm, "sf", {"urn:agreement:ended"}, [shorter], [])
    assert [g.expires_at for g in moved] == ["2026-06-01T00:00:00Z"]
    # An extension never ships with a revocation (it would carry unreleased policy edits along).
    assert AgreementService._revocation_resource(None, rm, "sf", {"urn:agreement:ended"}, [longer], []) == []
