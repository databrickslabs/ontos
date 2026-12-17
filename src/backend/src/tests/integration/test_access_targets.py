"""Access Targets (Phase 4): governed compile + delivery targets, adapter registry, scoped releases."""
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from src.common import policy_targets as pt
from src.controller.access_policies_manager import (
    KIND_POLICY,
    KIND_TARGET,
    AccessPoliciesManager,
    AccessPolicyError,
)
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.controller.delivery_service import DeliveryMode, DeliveryService
from src.models.access_policies import AccessPolicyCreate, TargetCreate, TargetUpdate

AUTHOR = "author@example.com"
APPROVER = "approver@example.com"
ADMIN = "admin@example.com"

SALES = {"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]}
HR = {"permission": [{"target": "uc:main.hr.people", "action": "read", "assignee": "group:hr"}]}


class FakeGrants:
    def __init__(self):
        self.calls = []

    def apply_grant(self, data, dry_run=False):
        self.calls.append(("grant", data["principal"], data["securable_name"]))
        return {"success": True}

    def apply_revoke(self, data, dry_run=False):
        self.calls.append(("revoke", data["principal"], data["securable_name"]))
        return {"success": True}

    def get_grants(self, securable_type, securable_name):
        return {"success": True, "grants": []}  # nothing pre-existing on the platform


class Delivery(DeliveryService):
    def __init__(self, modes, grants=None):
        super().__init__(settings=SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=False), grant_manager=grants)
        self.modes = modes

    def get_active_modes(self):
        return list(self.modes)


@pytest.fixture
def policies():
    return AccessPoliciesManager(attribute_sources=[])


@pytest.fixture
def rm(policies):
    return PolicyReleaseManager(policies)


def _activate(policies, db, kind, row):
    policies.change_status(db, kind, row.id, "under_review", AUTHOR)
    policies.change_status(db, kind, row.id, "approved", APPROVER)
    return policies.change_status(db, kind, row.id, "active", APPROVER)


def _policy(policies, db, rules, name):
    return _activate(policies, db, KIND_POLICY, policies.create(db, KIND_POLICY, AccessPolicyCreate(name=name, rules=rules), AUTHOR))


def _target(policies, db, key, scope=(), modes=(), activate=True, **kw):
    row = policies.create(db, KIND_TARGET, TargetCreate(name=key.upper(), key=key, scope=list(scope),
                                                         delivery_modes=list(modes), **kw), AUTHOR)
    return _activate(policies, db, KIND_TARGET, row) if activate else row


def _ship(rm, db, key, delivery):
    r = rm.create_release(db, key, AUTHOR)
    rm.change_status(db, r.id, "under_review", AUTHOR)
    rm.change_status(db, r.id, "approved", APPROVER)
    return rm.deliver(db, r.id, ADMIN, delivery)


def test_builtin_uc_target_until_a_uc_target_is_active(policies, rm, db_session: Session):
    assert [t.key for t in rm.targets(db_session)] == ["uc"]
    _target(policies, db_session, "uc-sales", scope=["main.sales"])
    assert [t.key for t in rm.targets(db_session)] == ["uc-sales"]
    with pytest.raises(AccessPolicyError):
        rm.compile(db_session, "uc")


def test_scope_limits_what_a_target_compiles(policies, rm, db_session: Session):
    _policy(policies, db_session, SALES, "Sales")
    _policy(policies, db_session, HR, "HR")
    _target(policies, db_session, "uc-sales", scope=["main.sales"])
    _target(policies, db_session, "uc-hr", scope=["main.hr"])
    sales = rm.compile(db_session, "uc-sales")
    names = {(g["securable_name"], g["privilege"]) for g in sales["plan"]["grants"]}
    # The implied USE CATALOG on the shared parent comes with the in-scope grant.
    assert names == {("main.sales.orders", "SELECT"), ("main.sales", "USE_SCHEMA"), ("main", "USE_CATALOG")}
    assert any(i["code"] == "outside_scope" for i in sales["issues"])


def test_overlapping_targets_of_one_system_cannot_both_be_active(policies, db_session: Session):
    _target(policies, db_session, "uc-main", scope=["main"])
    clash = _target(policies, db_session, "uc-sales", scope=["main.sales"], activate=False)
    policies.change_status(db_session, KIND_TARGET, clash.id, "under_review", AUTHOR)
    policies.change_status(db_session, KIND_TARGET, clash.id, "approved", APPROVER)
    with pytest.raises(AccessPolicyError) as e:
        policies.change_status(db_session, KIND_TARGET, clash.id, "active", APPROVER)
    assert "overlaps" in str(e.value)


def test_activation_validates_the_configuration(policies, db_session: Session):
    bad = policies.create(db_session, KIND_TARGET, TargetCreate(
        name="Bad", key="Bad Key!", scope=["a.b.c.d"], delivery_modes=["carrier-pigeon"],
        reconcile_schedule="every day"), AUTHOR)
    problems = policies.activation_problems(db_session, KIND_TARGET, bad)
    assert len(problems) == 4
    with pytest.raises(AccessPolicyError):
        policies.create(db_session, KIND_TARGET, TargetCreate(name="X", key="x1", system="oracle"), AUTHOR)


def test_target_restricts_delivery_modes(policies, rm, db_session: Session):
    _policy(policies, db_session, SALES, "Sales")
    _target(policies, db_session, "uc", modes=["manual"])
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    rm.change_status(db_session, r.id, "approved", APPROVER)
    with pytest.raises(AccessPolicyError):
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT, DeliveryMode.MANUAL]), modes=["direct"])
    grants = FakeGrants()
    out = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT, DeliveryMode.MANUAL], grants))
    assert out.delivery_modes == ["manual"] and grants.calls == []


def test_narrowed_scope_stops_tracking_instead_of_revoking(policies, rm, db_session: Session):
    _policy(policies, db_session, SALES, "Sales")
    _policy(policies, db_session, HR, "HR")
    target = _target(policies, db_session, "uc")
    _ship(rm, db_session, "uc", Delivery([DeliveryMode.DIRECT], FakeGrants()))
    v2 = policies.create_new_version(db_session, KIND_TARGET, target.id, "1.1.0", "sales only", AUTHOR)
    policies.update(db_session, KIND_TARGET, v2.id, TargetUpdate(scope=["main.sales"]), AUTHOR)
    _activate(policies, db_session, KIND_TARGET, v2)
    grants = FakeGrants()
    out = _ship(rm, db_session, "uc", Delivery([DeliveryMode.DIRECT], grants))
    # hr keeps USE CATALOG main: its (now untracked) main.hr.people grant needs it.
    assert out.status == "applied" and grants.calls == []
    assert {g["securable_name"] for g in out.changes["untrack"]} == {"main.hr.people", "main.hr", "main"}
    assert {x["securable_name"] for x in rm.ledger(db_session, "uc")} == {"main", "main.sales", "main.sales.orders"}


def test_first_uc_target_must_adopt_builtin_ledger(policies, rm, db_session: Session):
    _policy(policies, db_session, SALES, "Sales")
    _ship(rm, db_session, "uc", Delivery([DeliveryMode.DIRECT], FakeGrants()))
    other = _target(policies, db_session, "uc-prod", activate=False)
    assert any("orphaned" in p for p in policies.activation_problems(db_session, KIND_TARGET, other))
    adopt = _target(policies, db_session, "uc")
    assert rm.resolve(db_session, "uc").entity_id == adopt.id


def test_target_with_tracked_grants_cannot_be_retired(policies, rm, db_session: Session):
    _policy(policies, db_session, SALES, "Sales")
    target = _target(policies, db_session, "uc")
    _ship(rm, db_session, "uc", Delivery([DeliveryMode.DIRECT], FakeGrants()))
    policies.change_status(db_session, KIND_TARGET, target.id, "deprecated", ADMIN)
    # Deprecated: no new compiles, but tracked grants can still be revoked through it.
    assert rm.resolve(db_session, "uc", include_deprecated=True).entity_id == target.id
    with pytest.raises(AccessPolicyError) as e:
        policies.change_status(db_session, KIND_TARGET, target.id, "retired", ADMIN)
    assert "tracks" in str(e.value)


def test_new_version_cannot_switch_the_system_of_tracked_grants(policies, rm, db_session: Session, snowflake_on):
    _policy(policies, db_session, SALES, "Sales")
    target = _target(policies, db_session, "uc")
    _ship(rm, db_session, "uc", Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert policies.tracked_grants(db_session, "uc")
    v2 = policies.create_new_version(db_session, KIND_TARGET, target.id, "2.0.0", None, AUTHOR)
    policies.update(db_session, KIND_TARGET, v2.id, TargetUpdate(system="snowflake"), AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        _activate(policies, db_session, KIND_TARGET, v2)
    assert "tracks" in str(e.value)
    assert target.status == "active" and v2.status != "active"


def test_connection_refuses_keys_that_are_not_settings(policies, db_session: Session, snowflake_on):
    for system in ("uc", "snowflake"):
        with pytest.raises(AccessPolicyError) as e:
            policies.create(db_session, KIND_TARGET, TargetCreate(
                name=system, key=system, system=system, connection={"password": "SENSITIVE-MARKER"}), AUTHOR)
        assert "password" in str(e.value) and "SENSITIVE-MARKER" not in str(e.value)


def test_legacy_secret_connection_is_never_returned(policies, db_session: Session, snowflake_on):
    target = _target(policies, db_session, "sf-prod", system="snowflake", activate=False,
                     connection={"views": ["DB.S.V"]})
    target.connection = {"password": "SENSITIVE-MARKER", "views": ["DB.S.V"]}  # saved before the allow-list
    db_session.flush()
    out = policies.to_read_dict(db_session, KIND_TARGET, target)
    assert out["connection"] == {"views": ["DB.S.V"]}
    assert "SENSITIVE-MARKER" not in repr(out)


def test_key_is_fixed_once_versioned(policies, db_session: Session):
    target = _target(policies, db_session, "uc")
    v2 = policies.create_new_version(db_session, KIND_TARGET, target.id, "2.0.0", None, AUTHOR)
    with pytest.raises(AccessPolicyError):
        policies.update(db_session, KIND_TARGET, v2.id, TargetUpdate(key="uc-other"), AUTHOR)
    assert v2.key == "uc" and v2.system == "uc"


def test_scope_helpers():
    assert pt.normalize_scope([" Main.Sales.* ", "main.sales", ""]) == ["main.sales"]
    assert pt.scopes_overlap(["main"], ["main.sales"]) and not pt.scopes_overlap(["main.hr"], ["main.sales"])
    assert pt.scopes_overlap([], ["x"])
    assert not pt.inside("main.salesforce", "main.sales")


# ------------------------------------------------------------ /review findings (P4a)

from src.controller.access_agreements import AgreementService  # noqa: E402
from src.db_models.data_products import OutputPortDb  # noqa: E402
from src.tests.integration.test_access_agreements import _agreement, _approve, product  # noqa: E402,F401


def test_deprecating_the_only_uc_target_does_not_bring_back_the_builtin(policies, rm, db_session: Session):
    target = _target(policies, db_session, "uc-sales", scope=["main.sales"])
    policies.change_status(db_session, KIND_TARGET, target.id, "deprecated", ADMIN)
    assert rm.targets(db_session) == []
    assert [t.key for t in rm.targets(db_session, include_deprecated=True)] == ["uc-sales"]


def test_deprecated_targets_block_overlapping_activation(policies, db_session: Session):
    old = _target(policies, db_session, "uc-main", scope=["main"])
    policies.change_status(db_session, KIND_TARGET, old.id, "deprecated", ADMIN)
    new = _target(policies, db_session, "uc-sales", scope=["main.sales"], activate=False)
    assert any("overlaps" in p for p in policies.activation_problems(db_session, KIND_TARGET, new))


def test_stale_release_on_a_deprecated_target_still_delivers(policies, rm, db_session: Session):
    _policy(policies, db_session, SALES, "Sales")
    target = _target(policies, db_session, "uc")
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    rm.change_status(db_session, r.id, "approved", APPROVER)
    policies.change_status(db_session, KIND_TARGET, target.id, "deprecated", ADMIN)
    r.ledger_fingerprint = "stale"
    out = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert out.status == "applied"


def test_scope_keeps_a_parent_the_in_scope_grant_needs(policies, rm, db_session: Session):
    both = {"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"},
                           {"target": "uc:main.hr.people", "action": "read", "assignee": "group:analysts"}]}
    _policy(policies, db_session, both, "Both")
    target = _target(policies, db_session, "uc")
    _ship(rm, db_session, "uc", Delivery([DeliveryMode.DIRECT], FakeGrants()))
    v2 = policies.create_new_version(db_session, KIND_TARGET, target.id, "1.1.0", None, AUTHOR)
    policies.update(db_session, KIND_TARGET, v2.id, TargetUpdate(scope=["main.sales"]), AUTHOR)
    _activate(policies, db_session, KIND_TARGET, v2)
    ch = rm.compile(db_session, "uc")["changes"]
    untracked = {(g["securable_name"], g["privilege"]) for g in ch["untrack"]}
    assert ("main", "USE_CATALOG") not in untracked and not ch["add"]


def test_out_of_scope_time_bound_grants_stay_tracked_until_expiry(policies, rm, db_session: Session):
    timed = {"permission": [{"target": "uc:main.hr.people", "action": "read", "assignee": "group:hr", "constraint": [
        {"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]}
    _policy(policies, db_session, timed, "HR timed")
    target = _target(policies, db_session, "uc")
    _ship(rm, db_session, "uc", Delivery([DeliveryMode.DIRECT], FakeGrants()))
    v2 = policies.create_new_version(db_session, KIND_TARGET, target.id, "1.1.0", None, AUTHOR)
    policies.update(db_session, KIND_TARGET, v2.id, TargetUpdate(scope=["main.sales"]), AUTHOR)
    _activate(policies, db_session, KIND_TARGET, v2)
    out = rm.compile(db_session, "uc")
    assert not out["changes"]["untrack"] and not out["changes"]["remove"]
    assert any(i["code"] == "expiring_outside_scope" for i in out["issues"])


def test_agreement_spanning_targets_ships_one_release_per_target(policies, product, db_session: Session):  # noqa: F811
    db_session.add(OutputPortDb(product_id=product.id, name="hr", version="1.0.0", asset_type="table",
                                asset_identifier="main.hr.people", status="active"))
    db_session.flush()
    _target(policies, db_session, "uc-sales", scope=["main.sales"])
    _target(policies, db_session, "uc-hr", scope=["main.hr"])
    _, grant = _approve(db_session, product)
    rows = AgreementService(policies).prepare_releases(db_session, [_agreement(db_session, grant)], ADMIN)
    assert sorted(r.target for r in rows) == ["uc-hr", "uc-sales"]


def _uc_ledger_grant(db, target, expires_at):
    from src.db_models.access_policies import AccessGrantLedgerDb
    db.add(AccessGrantLedgerDb(target=target, principal="ana@example.com", securable_type="table",
                               securable_name="main.sales.orders", privilege="SELECT", implied=False,
                               expires_at=expires_at, sources=[{"policy_uid": "other-source"}], status="active",
                               preexisting=False))
    db.flush()


def _select_adds(release):
    return [g for g in release.changes["add"] if g["privilege"] == "SELECT" and g["securable_name"] == "main.sales.orders"]


def test_provision_diffs_the_ledger_of_the_target_it_compiles(policies, rm, product, db_session: Session):  # noqa: F811
    _target(policies, db_session, "uc-sales", scope=["main.sales"])
    _, grant = _approve(db_session, product, duration=30)
    # The built-in UC ledger holds the same grant with a longer expiry; that is not uc-sales' ledger.
    _uc_ledger_grant(db_session, "uc", "2999-01-01T00:00:00Z")
    rows = AgreementService(policies).prepare_releases(db_session, [_agreement(db_session, grant)], ADMIN)
    assert [r.target for r in rows] == ["uc-sales"]
    assert len(_select_adds(rows[0])) == 1  # the Agreement's own 30-day grant still ships for uc-sales
    ledger = rm.ledger(db_session, "uc", principal="ana@example.com")
    assert [(x["privilege"], x["expires_at"][:10], [s["policy_uid"] for s in x["sources"]]) for x in ledger] == [
        ("SELECT", "2999-01-01", ["other-source"])]  # the built-in ledger row is untouched


def test_built_in_uc_provision_still_skips_a_grant_its_ledger_holds_longer(policies, product, db_session: Session):  # noqa: F811
    _, grant = _approve(db_session, product, duration=30)
    _uc_ledger_grant(db_session, "uc", "2999-01-01T00:00:00Z")
    rows = AgreementService(policies).prepare_releases(db_session, [_agreement(db_session, grant)], ADMIN)
    assert [r.target for r in rows] == ["uc"] and _select_adds(rows[0]) == []


def test_agreement_revocation_goes_through_a_deprecated_target(policies, rm, product, db_session: Session):  # noqa: F811
    target = _target(policies, db_session, "uc")
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    svc = AgreementService(policies)
    svc.deliver(db_session, [agreement], ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    policies.change_status(db_session, KIND_TARGET, target.id, "deprecated", ADMIN)
    svc.retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    grants = FakeGrants()
    out = svc.deliver(db_session, [agreement], ADMIN, Delivery([DeliveryMode.DIRECT], grants), revoke=True)
    assert out is not None and out.status == "applied" and ("revoke", "ana@example.com", "main.sales.orders") in grants.calls


# ------------------------------------------------------------ Snowflake (P4b)

@pytest.fixture
def snowflake_on(monkeypatch):
    """Snowflake is experimental in the beta (off by default): only the Snowflake tests turn it on."""
    from src.common.config import get_settings
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", True, raising=False)


def test_snowflake_target_compiles_its_refs_and_never_ships_directly(policies, rm, db_session: Session, snowflake_on):
    _policy(policies, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "group:analysts"},
        {"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]}, "Both")
    _target(policies, db_session, "sf-prod", system="snowflake")
    assert {t.key for t in rm.targets(db_session)} == {"uc", "sf-prod"}  # no UC target: builtin stays
    compiled = rm.compile(db_session, "sf-prod")
    assert {g["securable_name"] for g in compiled["plan"]["grants"]} == {
        "analytics", "analytics.sales", "analytics.sales.orders"}
    assert 'GRANT SELECT ON TABLE "ANALYTICS"."SALES"."ORDERS" TO ROLE "ANALYSTS";' in compiled["changes"]["sql"]
    # The UC compile ignores the Snowflake refs.
    assert all(g["securable_name"].startswith("main") for g in rm.compile(db_session, "uc")["plan"]["grants"])

    r = rm.create_release(db_session, "sf-prod", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    rm.change_status(db_session, r.id, "approved", APPROVER)
    with pytest.raises(AccessPolicyError):
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT, DeliveryMode.MANUAL]), modes=["direct"])
    grants = FakeGrants()
    out = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT, DeliveryMode.MANUAL], grants))
    # Direct is dropped for a platform the SDK can't reach (Manual itself needs the notifications manager).
    assert out.delivery_modes == ["manual"] and grants.calls == []
    with pytest.raises(AccessPolicyError):
        rm.live_diff(db_session, r.id, lambda *a: {"success": True, "grants": []})


def test_snowflake_target_rejects_direct_and_untargeted_platforms_are_reported(policies, rm, db_session: Session, snowflake_on):
    bad = _target(policies, db_session, "sf", system="snowflake", modes=["direct"], activate=False)
    assert any("directly" in p for p in policies.activation_problems(db_session, KIND_TARGET, bad))
    _policy(policies, db_session, {"permission": [
        {"target": "snowflake:db.s.t", "action": "read", "assignee": "group:g"}]}, "SF only")
    issues = rm.compile(db_session, "uc")["issues"]
    assert any(i["code"] == "no_target" for i in issues)


# ------------------------------------------------------------ drift reconcile (P4c)

from datetime import datetime as _dt, timezone as _tz  # noqa: E402


class _Live:
    """GrantManager fake over {(type, name): [(principal, privilege)]}; ``fail`` = unreadable securables."""

    def __init__(self, grants, fail=()):
        self.grants, self.fail = grants, set(fail)

    def get_grants(self, stype, name):
        if (stype, name) in self.fail:
            return {"success": False, "error": "PERMISSION_DENIED"}
        rows = self.grants.get((stype, name), [])
        return {"success": True, "grants": [{"principal": p, "privileges": [v]} for p, v in rows]}


IN_SYNC = {("catalog", "main"): [("analysts", "USE_CATALOG")],
           ("schema", "main.sales"): [("analysts", "USE_SCHEMA")],
           ("table", "main.sales.orders"): [("ANALYSTS", "SELECT")]}


def _shipped(policies, rm, db, **target):
    _policy(policies, db, SALES, "Sales")
    if target:
        _target(policies, db, "uc", **target)
    _ship(rm, db, "uc", Delivery([DeliveryMode.DIRECT], FakeGrants()))


def test_reconcile_reports_missing_and_unmanaged_and_changes_nothing(policies, rm, db_session: Session):
    _shipped(policies, rm, db_session, reconcile_schedule="0 0 5 * * ?")
    before = rm.ledger(db_session, "uc")
    live = _Live({("catalog", "main"): [("analysts", "USE_CATALOG"), ("account users", "USE_CATALOG")],
                  ("schema", "main.sales"): [("analysts", "USE_SCHEMA"), ("owners", "ALL_PRIVILEGES")],
                  # SELECT revoked out of band; someone else got MODIFY on the table.
                  ("table", "main.sales.orders"): [("Mallory@x.com", "MODIFY")]})
    reports = rm.reconcile_scheduled(db_session, live, "job")
    assert [r.status for r in reports] == ["drift"]
    r = reports[0]
    # Grants of others on the shared catalog / schema (implied-only for Ontos) aren't drift.
    assert r.counts["missing"] == 1 and r.counts["unmanaged"] == 1
    assert r.report["missing"][0]["privilege"] == "SELECT" and "in_sync" not in r.report
    assert rm.ledger(db_session, "uc") == before  # report only


def test_partly_unreadable_is_never_in_sync(policies, rm, db_session: Session):
    _shipped(policies, rm, db_session)
    live = _Live(IN_SYNC, fail=[("table", "main.sales.orders")])
    assert rm.reconcile(db_session, "uc", live, ADMIN).status == "partial"
    assert rm.reconcile(db_session, "uc", _Live(IN_SYNC), ADMIN).status == "in_sync"


def test_drift_notifications_follow_the_drift_not_the_ledger(policies, rm, db_session: Session, monkeypatch):
    _shipped(policies, rm, db_session)
    sent = []
    monkeypatch.setattr(PolicyReleaseManager, "_notify_drift", staticmethod(lambda db, t, row: sent.append(row.id)))
    gone = _Live({**IN_SYNC, ("table", "main.sales.orders"): []})
    rm.reconcile(db_session, "uc", gone, ADMIN)
    rm.reconcile(db_session, "uc", gone, ADMIN)  # same drift → no repeat
    assert len(sent) == 1
    other = _Live({**IN_SYNC, ("schema", "main.sales"): []})  # a different grant is missing now
    rm.reconcile(db_session, "uc", other, ADMIN)
    assert len(sent) == 2


def test_reconcile_not_for_unreadable_platforms_and_due_by_cron(policies, rm, db_session: Session, snowflake_on):
    _shipped(policies, rm, db_session, reconcile_schedule="0 0 6 * * ?")
    _target(policies, db_session, "sf", system="snowflake", modes=["manual"])
    with pytest.raises(AccessPolicyError):
        rm.reconcile(db_session, "sf", _Live(IN_SYNC), ADMIN)
    morning = _dt(2026, 10, 24, 6, 30, tzinfo=_tz.utc)
    assert [t.key for t in rm.due_targets(db_session, now=morning)] == ["uc"]  # never checked
    rm.reconcile_scheduled(db_session, _Live(IN_SYNC), "job", now=morning)
    rm.drift_reports(db_session, "uc")[0].checked_at = morning
    assert rm.due_targets(db_session, now=morning.replace(hour=12)) == []  # 06:00 already covered
    assert [t.key for t in rm.due_targets(db_session, now=morning.replace(day=25, hour=6, minute=1))] == ["uc"]
    assert len(rm.reconcile_scheduled(db_session, _Live(IN_SYNC), "job", ["uc"])) == 1


def test_one_failing_target_does_not_lose_the_others(policies, rm, db_session: Session, monkeypatch):
    _shipped(policies, rm, db_session, reconcile_schedule="* * * * *")
    monkeypatch.setattr(PolicyReleaseManager, "reconcile", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    reports = rm.reconcile_scheduled(db_session, _Live(IN_SYNC), "job")
    assert [r.status for r in reports] == ["error"]


def test_cron_matcher():
    assert pt.cron_problem("0 0 6 * * ?") is None and pt.cron_problem("0 0 6 L * ?")
    assert pt.cron_problem("61 * * * *")
    last = _dt(2026, 10, 23, 6, 0, tzinfo=_tz.utc)  # a Friday
    assert pt.cron_due("0 0 6 * * ?", last, last.replace(day=24, hour=6))
    assert not pt.cron_due("0 0 6 * * ?", last, last.replace(hour=23))
    # Quartz day-of-week: 2 = Monday.
    assert not pt.cron_due("0 0 6 ? * 2", last, last.replace(day=25, hour=7))
    assert pt.cron_due("0 0 6 ? * 2", last, last.replace(day=26, hour=6))
    assert pt.cron_due("0 6 * * MON", last, last.replace(day=26, hour=6))


def test_snowflake_is_off_by_default_and_a_target_cannot_be_activated(policies, rm, db_session: Session, monkeypatch, snowflake_on):
    from src.common.config import get_settings
    _policy(policies, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "group:analysts"}]}, "SF off")
    draft = _target(policies, db_session, "sf-draft", system="snowflake", activate=False)  # beta on
    assert not any("experimental" in p for p in policies.activation_problems(db_session, KIND_TARGET, draft))
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    with pytest.raises(AccessPolicyError, match="experimental"):
        _target(policies, db_session, "sf-prod", system="snowflake")
    # A draft created while the beta was on can't be activated once it's off.
    assert any("experimental" in p for p in policies.activation_problems(db_session, KIND_TARGET, draft))
    # Its snowflake: refs are not compiled: only the built-in Unity Catalog target stands.
    assert [t.key for t in rm.targets(db_session)] == ["uc"]
    assert all(not g["securable_name"].startswith("analytics") for g in rm.compile(db_session, "uc")["plan"]["grants"])


def test_off_flag_keeps_an_existing_snowflake_target_delivering_and_editable(policies, rm, db_session: Session,
                                                                              snowflake_on, monkeypatch):
    from src.common.config import get_settings
    _policy(policies, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "group:analysts"}]}, "SF live")
    sf = _target(policies, db_session, "sf-prod", system="snowflake")
    r = rm.create_release(db_session, "sf-prod", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    rm.change_status(db_session, r.id, "approved", APPROVER)
    draft = _target(policies, db_session, "sf-draft", system="snowflake", activate=False)
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    # Registry and lookups stay ungated: the existing target resolves and its approved release delivers.
    assert "sf-prod" in {t.key for t in rm.targets(db_session)}
    assert rm.resolve(db_session, "sf-prod").adapter.system == "snowflake"
    out = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT, DeliveryMode.MANUAL], FakeGrants()))
    assert out.delivery_modes == ["manual"]
    # The release was compiled while on, but its stored add must not ship (or be ledgered) once switched off.
    assert rm._remaining(db_session, out)[0] == []
    # Compiling the live target while off withholds new grants but leaves what is live alone.
    compiled = rm.compile(db_session, "sf-prod")
    assert compiled["changes"]["add"] == [] and compiled["changes"]["remove"] == []
    assert any(i["code"] == "adds_withheld" for i in compiled["issues"])
    # A PUT that sends system='snowflake' to an existing target still saves (only creation is gated).
    edited = policies.update(db_session, KIND_TARGET, draft.id, {"name": "SF renamed", "system": "snowflake"}, AUTHOR)
    assert edited.name == "SF renamed" and edited.system == "snowflake"
    assert policies.to_read_dict(db_session, KIND_TARGET, sf)["system_label"] == "Snowflake"


def _live_snowflake(policies, rm, db, rules):
    """A live Snowflake target with tracked grants (shipped while the beta is on)."""
    policy = _policy(policies, db, rules, "SF live")
    _target(policies, db, "sf-prod", system="snowflake")
    shipped = _ship(rm, db, "sf-prod", Delivery([DeliveryMode.MANUAL]))
    shipped.status = "delivered"  # Manual delivery needs the notifications manager, which these tests don't wire
    rm.confirm_applied(db, shipped.id, ADMIN)  # the ledger follows the admin's confirmation
    assert rm.active_ledger(db, "sf-prod")
    return policy


def test_flag_off_deprecating_a_policy_still_revokes_live_snowflake_grants(policies, rm, db_session: Session,
                                                                          snowflake_on, monkeypatch):
    from src.common.config import get_settings
    policy = _live_snowflake(policies, rm, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "group:analysts"}]})
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    policies.change_status(db_session, KIND_POLICY, policy.id, "deprecated", ADMIN)
    changes = rm.compile(db_session, "sf-prod")["changes"]
    assert changes["add"] == [] and changes["remove"]
    assert any(sql.startswith('REVOKE SELECT ON TABLE "ANALYTICS"."SALES"."ORDERS" FROM ROLE') for sql in changes["sql"])
    assert not any(sql.startswith("GRANT") for sql in changes["sql"])


def test_flag_off_revoke_expired_revokes_expired_snowflake_grants(policies, rm, db_session: Session,
                                                                 snowflake_on, monkeypatch):
    from src.common.config import get_settings
    _live_snowflake(policies, rm, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "group:analysts"}]})
    for row in rm.active_ledger(db_session, "sf-prod"):
        row.expires_at = "2000-01-01T00:00:00Z"
    db_session.flush()
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    out = rm.revoke_expired(db_session, "sf-prod", ADMIN, Delivery([DeliveryMode.MANUAL]))
    assert out is not None and out.release_kind == "revocation"
    assert out.changes["remove"]
    assert any(sql.startswith('REVOKE SELECT ON TABLE "ANALYTICS"."SALES"."ORDERS" FROM ROLE') for sql in out.changes["sql"])


def test_flag_off_withholds_new_snowflake_adds_and_says_which_flag(policies, rm, db_session: Session,
                                                                  snowflake_on, monkeypatch):
    from src.common.config import get_settings
    _live_snowflake(policies, rm, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "group:analysts"}]})
    _policy(policies, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.returns", "action": "read", "assignee": "group:analysts"}]}, "SF new")
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    compiled = rm.compile(db_session, "sf-prod")
    changes = compiled["changes"]
    assert changes["add"] == [] and changes["remove"] == [] and changes["untrack"] == []
    assert not any(sql.startswith("GRANT") for sql in changes["sql"])
    warnings = [i for i in compiled["issues"] if i["code"] == "adds_withheld"]
    assert len(warnings) == 1 and warnings[0]["severity"] == "warning"
    assert "ACCESS_POLICIES_SNOWFLAKE_ENABLED" in warnings[0]["message"] and "returns" in warnings[0]["message"]

def test_a_mapping_change_after_approval_sends_the_release_back_for_recompile(policies, rm, db_session: Session,
                                                                                 snowflake_on):
    _policy(policies, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "user:alice@x.com"}]}, "SF user")
    sf = _target(policies, db_session, "sf-prod", system="snowflake")
    r = rm.create_release(db_session, "sf-prod", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    rm.change_status(db_session, r.id, "approved", APPROVER)
    sf.connection = {"user_names": {"alice@x.com": "Alice.X"}}  # an active target is edited only via a new version
    db_session.flush()
    with pytest.raises(AccessPolicyError, match="out of date"):
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.MANUAL]))


def test_a_switched_off_target_creates_no_provision_release(policies, rm, db_session: Session, snowflake_on, monkeypatch):
    """#1247 review: a provision for a switched-off adapter stored grants and SQL that never ship. None is created."""
    from src.common.config import get_settings
    from src.controller.access_agreements import AgreementService
    from src.db_models.access_policies import AccessPolicyReleaseDb
    from src.db_models.comments import CommentDb
    policy = _policy(policies, db_session, {"permission": [
        {"target": "snowflake:analytics.sales.orders", "action": "read", "assignee": "group:analysts"}]}, "SF grant")
    _target(policies, db_session, "sf-prod", system="snowflake")
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_SNOWFLAKE_ENABLED", False, raising=False)
    assert AgreementService(policies).prepare_releases(db_session, [policy], AUTHOR) == []
    assert db_session.query(AccessPolicyReleaseDb).filter(AccessPolicyReleaseDb.target == "sf-prod").count() == 0
    notes = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == str(policy.id)).all()]
    assert any("Provisioning not shipped" in n for n in notes)


def test_abac_rows_are_unchecked_so_an_all_abac_ledger_is_never_in_sync(policies, rm, db_session: Session):
    """#1247 review: drift skipped ABAC rows silently, so a ledger of only ABAC rows reported in_sync."""
    from src.common import uc_policy_adapter as uc
    from src.db_models.access_policies import AccessGrantLedgerDb
    db_session.add(AccessGrantLedgerDb(target="uc", principal="ana@example.com", securable_type=uc.ABAC_POLICY,
                                       securable_name="main.sales", privilege="MASK", implied=False, sources=[],
                                       status="active", preexisting=False))
    db_session.flush()
    report = rm.reconcile(db_session, "uc", _Live(IN_SYNC), ADMIN)
    assert report.status == "partial" and report.counts["unchecked"] == 1
