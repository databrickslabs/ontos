"""DB-backed tests for policy releases: compile → review → deliver (Delivery Modes) → Grant Ledger."""
import asyncio
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.controller.access_agreements import AgreementService
from src.common.uc_policy_adapter import TARGET_UC
from src.controller.access_policies_manager import (
    KIND_AUDIENCE,
    KIND_POLICY,
    AccessPoliciesManager,
    AccessPolicyError,
    PrincipalAttributeSource,
)
from src.controller.access_policy_releases_manager import (
    KIND_REVOCATION,
    R_APPLIED,
    PolicyReleaseManager,
)
from src.controller.delivery_service import DeliveryMode, DeliveryService
from src.db_models.access_policies import AccessGrantLedgerDb, AccessPolicyDb, AccessPolicyReleaseDb
from src.db_models.comments import CommentDb
from src.db_models.notifications import NotificationDb
from src.models.access_policies import AccessPolicyCreate, CheckAccessRequest, CollectionCreate
from src.tools.access_policies import ListAccessGrantsTool
from src.tools.base import ToolContext

AUTHOR = "author@example.com"
APPROVER = "approver@example.com"
ADMIN = "admin@example.com"


class FakeGrants:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on or set()

    def apply_grant(self, data, dry_run=False):
        self.calls.append(("grant", data["principal"], data["securable_name"], tuple(data["privileges"])))
        if data["securable_name"] in self.fail_on:
            return {"success": False, "error": "PERMISSION_DENIED"}
        return {"success": True}

    def apply_revoke(self, data, dry_run=False):
        self.calls.append(("revoke", data["principal"], data["securable_name"], tuple(data["privileges"])))
        return {"success": True}


class FakeGit:
    """The GitService calls of a delivery, on a dict of files (as the per-record Git delivery reads them)."""
    is_cloned = True

    def __init__(self):
        self.saved = []
        self.files = {}

    def save_yaml(self, filename, data, subdir=None, record_id=None):
        self.saved.append((subdir, filename, data))
        self.files[(subdir, filename)] = data
        return True

    def load_text(self, filename, subdir=None):
        data = self.files.get((subdir, filename))
        return None if data is None else yaml.safe_dump(data)

    def has_file(self, filename, subdir=None):
        return (subdir, filename) in self.files

    def delete_file(self, filename, subdir=None):
        return self.files.pop((subdir, filename), None) is not None

    def list_files(self, pattern="*.yaml", subdir=None):
        return [name for (directory, name) in self.files if directory == subdir]


class Delivery(DeliveryService):
    def __init__(self, modes, grants=None, git=None):
        super().__init__(settings=SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=False), git_service=git, grant_manager=grants)
        self.modes = modes

    def get_active_modes(self):
        return list(self.modes)


@pytest.fixture
def policies():
    return AccessPoliciesManager(attribute_sources=[])


@pytest.fixture
def rm(policies):
    return PolicyReleaseManager(policies)


class BrokenRoles(PrincipalAttributeSource):
    name = "role_service"

    def attributes(self, db, principal):
        raise RuntimeError("role service unavailable")

    def all_attributes(self, db):
        raise RuntimeError("role service unavailable")


def test_failing_attribute_source_blocks_the_compile(db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[BrokenRoles()])
    aud = policies.create(db_session, KIND_AUDIENCE, CollectionCreate(name="Analysts", members=[], refinement=[
        {"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}]), AUTHOR)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "under_review", AUTHOR)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "approved", APPROVER)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "active", APPROVER)
    _active_policy(policies, db_session, {
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:analysts"}],
        "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": aud.uid}]})
    plan = PolicyReleaseManager(policies).compile(db_session, TARGET_UC)
    assert plan["has_errors"]
    assert any(i["code"] == "attribute_source_failed" and i["severity"] == "error" and "role_service" in i["message"]
               for i in plan["issues"])



class LeakyRoles(BrokenRoles):
    def all_attributes(self, db):
        raise RuntimeError("could not connect to db.internal: SENSITIVE-DETAIL")


def test_failing_attribute_source_names_it_without_the_exception_detail(db_session: Session):
    """The compile result goes back to the client: name the source once, keep the exception in the log."""
    policies = AccessPoliciesManager(attribute_sources=[LeakyRoles()])
    aud = policies.create(db_session, KIND_AUDIENCE, CollectionCreate(name="Analysts", members=[], refinement=[
        {"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}]), AUTHOR)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "under_review", AUTHOR)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "approved", APPROVER)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "active", APPROVER)
    _active_policy(policies, db_session, {
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:analysts"}],
        "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": aud.uid}]})
    plan = PolicyReleaseManager(policies).compile(db_session, TARGET_UC)
    issue = next(i for i in plan["issues"] if i["code"] == "attribute_source_failed")
    assert plan["has_errors"]
    assert issue["message"].count("role_service") == 1
    assert "SENSITIVE-DETAIL" not in repr(plan) and "db.internal" not in repr(plan)

class RolesSource(PrincipalAttributeSource):
    name = "roles"
    roles = {"ana@example.com": ["Analyst"], "bob@example.com": ["Steward"]}

    def attributes(self, db, principal):
        return {"ontos:businessRole": self.roles.get(principal, [])}

    def all_attributes(self, db):
        return {p: {"ontos:businessRole": r} for p, r in self.roles.items()}


def test_direct_grant_without_role_is_denied_by_refined_prohibition_in_compile_and_check_access(db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[RolesSource()])
    aud = policies.create(db_session, KIND_AUDIENCE, CollectionCreate(name="Analysts", members=[], refinement=[
        {"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}]), AUTHOR)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "under_review", AUTHOR)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "approved", APPROVER)
    policies.change_status(db_session, KIND_AUDIENCE, aud.id, "active", APPROVER)
    _active_policy(policies, db_session, {
        "permission": [{"target": "uc:main.sales", "action": "read",
                        "assignee": {"members": ["dan@example.com", "bob@example.com"]}}],
        "prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": aud.uid}]})
    granted = {e["principal"] for e in PolicyReleaseManager(policies).compile(db_session, TARGET_UC)["plan"]["entitlements"]}
    assert granted == {"user:bob@example.com"}  # dan has no role: denied; bob's role doesn't match: granted
    dan = policies.check_access(db_session, CheckAccessRequest(principal="dan@example.com", action="read",
                                                              asset="uc:main.sales.orders"))
    assert dan["verdict"] == "deny" and "ontos:businessRole" in dan["missing_operands"]
    bob = policies.check_access(db_session, CheckAccessRequest(principal="bob@example.com", action="read",
                                                              asset="uc:main.sales.orders"))
    assert bob["verdict"] == "allow"


def _active_policy(policies, db, rules, name="Sales read"):
    p = policies.create(db, KIND_POLICY, AccessPolicyCreate(name=name, rules=rules), AUTHOR)
    policies.change_status(db, KIND_POLICY, p.id, "under_review", AUTHOR)
    policies.change_status(db, KIND_POLICY, p.id, "approved", APPROVER)
    return policies.change_status(db, KIND_POLICY, p.id, "active", APPROVER)


def _approved_release(rm, db):
    r = rm.create_release(db, "uc", AUTHOR)
    rm.change_status(db, r.id, "under_review", AUTHOR)
    return rm.change_status(db, r.id, "approved", APPROVER)


SALES = {"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]}


def test_compile_creates_draft_with_diff_and_runbook(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    d = rm.to_read_dict(r)
    assert d["status"] == "draft" and d["sequence"] == 1 and d["counts"]["add"] == 3
    assert "GRANT SELECT ON TABLE `main`.`sales`.`orders` TO `analysts`;" in r.changes["sql"]
    assert d["source_policies"][0]["name"] == "Sales read"


def test_separation_of_duties_and_error_gate(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", AUTHOR)
    assert e.value.status_code == 403
    assert rm.change_status(db_session, r.id, "approved", APPROVER).approved_by == APPROVER

    _active_policy(policies, db_session, {
        "permission": [{"target": "uc:hr", "action": "read", "assignee": "group:all"}],
        "prohibition": [{"target": "uc:hr.salaries", "action": "read", "assignee": "group:all"}]}, name="Bad")
    bad = rm.create_release(db_session, "uc", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, bad.id, "under_review", AUTHOR)
    assert "compile errors" in str(e.value)


def test_approval_without_an_identifiable_user_is_refused(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    for nobody in (None, ""):
        with pytest.raises(AccessPolicyError) as e:
            rm.change_status(db_session, r.id, "approved", nobody)
        assert e.value.status_code == 403
        with pytest.raises(AccessPolicyError) as e:
            rm.change_status(db_session, r.id, "approved", nobody, may_waive_sod=True)
        assert e.value.status_code == 403
    assert rm.require(db_session, r.id).status == "under_review"
    assert rm.require(db_session, r.id).approved_by is None


def test_direct_delivery_applies_and_tracks_in_ledger(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    grants = FakeGrants()
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert r.status == "applied" and r.applied_by == ADMIN
    assert {c[2] for c in grants.calls} == {"main", "main.sales", "main.sales.orders"}
    ledger = rm.ledger(db_session, "uc")
    assert {(x["securable_name"], x["privilege"]) for x in ledger} == {
        ("main", "USE_CATALOG"), ("main.sales", "USE_SCHEMA"), ("main.sales.orders", "SELECT")}
    # Nothing changed since: the next release is empty and can't be submitted.
    nxt = rm.create_release(db_session, "uc", AUTHOR)
    with pytest.raises(AccessPolicyError):
        rm.change_status(db_session, nxt.id, "under_review", AUTHOR)


def test_indirect_writes_ontos_yaml_and_waits_for_confirmation(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    git = FakeGit()
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=git))
    assert r.status == "delivered" and rm.ledger(db_session, "uc") == []
    subdir, filename, doc = git.saved[0]
    assert subdir == "access-policies/releases" and filename == "uc-release-00001.yaml"
    assert doc["kind"] == "AccessPolicyRelease" and len(doc["spec"]["changes"]["grant"]) == 3 and doc["spec"]["sql"]
    r = rm.confirm_applied(db_session, r.id, ADMIN, "merged PR #42")
    assert r.status == "applied" and len(rm.ledger(db_session, "uc")) == 3


def test_deprecating_policy_revokes_only_managed_grants(policies, rm, db_session: Session):
    p = _active_policy(policies, db_session, SALES)
    grants = FakeGrants()
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    grants.calls.clear()
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    # Live state unreadable (fake has no get_grants): implied USE grants are treated as pre-existing.
    assert r.status == "applied" and grants.calls == [("revoke", "analysts", "main.sales.orders", ("SELECT",))]
    assert rm.ledger(db_session, "uc") == []
    assert len(rm.ledger(db_session, "uc", status="revoked")) == 1
    assert len(rm.ledger(db_session, "uc", status="released")) == 2


def test_partial_direct_failure_then_redeliver_remaining(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                   Delivery([DeliveryMode.DIRECT], FakeGrants(fail_on={"main.sales.orders"})))
    assert r.status == "failed" and len(rm.ledger(db_session, "uc")) == 2
    retry = FakeGrants()
    r = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], retry))
    assert r.status == "applied" and [c[2] for c in retry.calls] == ["main.sales.orders"]


def test_mode_must_be_enabled_and_stale_release_superseded(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    a = _approved_release(rm, db_session)
    with pytest.raises(AccessPolicyError):
        rm.deliver(db_session, a.id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()), modes=["direct"])
    b = rm.create_release(db_session, "uc", AUTHOR)
    rm.deliver(db_session, a.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    db_session.refresh(b)
    assert b.status == "superseded"


def test_expired_grants_are_revoked_through_a_revocation_release(policies, rm, db_session: Session):
    _active_policy(policies, db_session, {"permission": [{
        "target": "uc:main.sales", "action": "read", "assignee": "user:temp@example.com",
        "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert {x["expires_at"] for x in rm.ledger(db_session, "uc")} == {"2099-01-01T00:00:00Z"}
    assert rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], FakeGrants())) is None
    later = datetime(2099, 1, 2, tzinfo=timezone.utc)
    grants = FakeGrants()
    rev = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], grants), now=later)
    assert rev.release_kind == "revocation" and rev.status == "applied"
    assert {c[0] for c in grants.calls} == {"revoke"} and rm.ledger(db_session, "uc") == []


def test_live_diff_reports_drift(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    live = {("table", "main.sales.orders"): [{"principal": "analysts", "privileges": ["SELECT"]},
                                             {"principal": "someone", "privileges": ["MODIFY"]}]}
    report = rm.live_diff(db_session, r.id, lambda t, n: {"success": True, "grants": live.get((t, n), [])})
    assert {m["privilege"] for m in report["missing"]} == {"USE_CATALOG", "USE_SCHEMA"}
    assert report["unmanaged"] == [{"principal": "someone", "securable_type": "table",
                                    "securable_name": "main.sales.orders", "privilege": "MODIFY"}]


# ------------------------------------------------------------ review findings

class LiveGrants(FakeGrants):
    """Fake with readable live state: ``live[(type, name)] = [{"principal", "privileges"}]``."""

    def __init__(self, live):
        super().__init__()
        self.live = live

    def get_grants(self, securable_type, securable_name):
        return {"success": True, "grants": self.live.get((securable_type, securable_name), [])}


def test_grants_that_existed_before_ontos_are_never_revoked(policies, rm, db_session: Session):
    p = _active_policy(policies, db_session, {"permission": [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": "everyone"}]})
    grants = LiveGrants({("catalog", "main"): [{"principal": "account users", "privileges": ["USE_CATALOG"]}],
                         ("schema", "main.sales"): [], ("table", "main.sales.orders"): []})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    flags = {x["privilege"]: x["preexisting"] for x in rm.ledger(db_session, "uc")}
    assert flags == {"USE_CATALOG": True, "USE_SCHEMA": False, "SELECT": False}
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    grants.calls.clear()
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert {c[3][0] for c in grants.calls} == {"USE_SCHEMA", "SELECT"}  # USE CATALOG left alone


def test_redelivery_does_not_mark_grants_ci_applied_as_preexisting(policies, rm, db_session: Session):
    # Indirect ships the YAML; CI applies it, so the platform already holds the grants when Direct re-delivers.
    p = _active_policy(policies, db_session, SALES)
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                   Delivery([DeliveryMode.INDIRECT], LiveGrants({}), git=FakeGit()))
    grants = LiveGrants({("catalog", "main"): [{"principal": "analysts", "privileges": ["USE_CATALOG"]}],
                         ("schema", "main.sales"): [{"principal": "analysts", "privileges": ["USE_SCHEMA"]}],
                         ("table", "main.sales.orders"): [{"principal": "analysts", "privileges": ["SELECT"]}]})
    r = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert r.status == "applied"
    assert {x["privilege"]: x["preexisting"] for x in rm.ledger(db_session, "uc")} == {
        "USE_CATALOG": False, "USE_SCHEMA": False, "SELECT": False}
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    grants.calls.clear()
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert ("revoke", "analysts", "main.sales.orders", ("SELECT",)) in grants.calls


def test_revoke_expired_writes_nothing_when_delivery_is_unavailable_and_never_stacks(policies, rm, db_session: Session):
    from src.db_models.access_policies import AccessPolicyReleaseDb
    _active_policy(policies, db_session, {"permission": [{
        "target": "uc:main.sales", "action": "read", "assignee": "group:temps",
        "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    later = datetime(2099, 1, 2, tzinfo=timezone.utc)
    before = db_session.query(AccessPolicyReleaseDb).count()
    with pytest.raises(AccessPolicyError):
        rm.revoke_expired(db_session, "uc", "system", Delivery([]), now=later)
    assert db_session.query(AccessPolicyReleaseDb).count() == before
    git = FakeGit()
    first = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.INDIRECT], git=git), now=later)
    second = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.INDIRECT], git=git), now=later)
    assert first.id == second.id and first.status == "delivered" and len(git.saved) == 1


def test_delivered_release_can_be_discarded(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    assert rm.change_status(db_session, r.id, "discarded", ADMIN).status == "discarded"


def test_indirect_redelivery_ships_only_remaining_changes(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                   Delivery([DeliveryMode.DIRECT], FakeGrants(fail_on={"main.sales.orders"})))
    git = FakeGit()
    rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=git))
    spec = git.saved[0][2]["spec"]
    assert [g["securable_name"] for g in spec["changes"]["grant"]] == ["main.sales.orders"]
    assert spec["sql"] == ["GRANT SELECT ON TABLE `main`.`sales`.`orders` TO `analysts`;"]


def test_ledger_principal_filter_is_exact(policies, rm, db_session: Session):
    _active_policy(policies, db_session, {"permission": [
        {"target": "uc:main.s.t", "action": "read", "assignee": "group:data_eng"},
        {"target": "uc:main.s.t", "action": "read", "assignee": "group:dataXeng"}]})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert {x["principal"] for x in rm.ledger(db_session, "uc", principal="DATA_ENG")} == {"data_eng"}
    assert rm.ledger(db_session, "uc", principal="%") == []


def test_timeline_logging_does_not_commit(policies, rm, db_session: Session, monkeypatch):
    _active_policy(policies, db_session, SALES)
    commits = []
    monkeypatch.setattr(db_session, "commit", lambda: commits.append(1))
    r = rm.create_release(db_session, "uc", AUTHOR)
    assert commits == []
    from src.db_models.comments import CommentDb
    assert db_session.query(CommentDb).filter(CommentDb.entity_id == r.id).count() == 1


# ------------------------------------------------------------ /review findings (2nd pass)

def test_applying_a_release_keeps_delivered_releases_confirmable(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    git = FakeGit()
    delivered = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=git))
    _active_policy(policies, db_session, {"permission": [{"target": "uc:other", "action": "read", "assignee": "group:x"}]}, name="Other")
    draft = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, draft.id, "under_review", AUTHOR)
    rm.change_status(db_session, draft.id, "approved", APPROVER)
    rm.deliver(db_session, draft.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    db_session.refresh(delivered)
    assert delivered.status == "delivered"
    # Its artifact may still be applied (CI, runbook): confirming it stays allowed, without rolling the ledger back.
    assert rm.confirm_applied(db_session, delivered.id, ADMIN).status == "applied"


def test_revoke_expired_ships_newly_expired_grants_despite_pending_delivered_revocation(policies, rm, db_session: Session):
    _active_policy(policies, db_session, {"permission": [
        {"target": "uc:main.a", "action": "read", "assignee": "group:t",
         "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2098-01-01T00:00:00Z"}]},
        {"target": "uc:other.b", "action": "read", "assignee": "group:t",
         "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    git = FakeGit()
    first = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.INDIRECT], git=git),
                              now=datetime(2098, 1, 2, tzinfo=timezone.utc))
    second = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.INDIRECT], git=git),
                               now=datetime(2099, 1, 2, tzinfo=timezone.utc))
    assert first.id != second.id and first.status == second.status == "delivered"
    first_keys = {g["securable_name"] for g in first.changes["remove"] + first.changes["untrack"]}
    second_keys = {g["securable_name"] for g in second.changes["remove"] + second.changes["untrack"]}
    assert "other.b" in second_keys and not (first_keys & second_keys)


def test_manual_delivery_does_not_commit_the_request(policies, rm, db_session: Session, monkeypatch):
    from src.controller.notifications_manager import NotificationsManager
    _active_policy(policies, db_session, SALES)
    release = _approved_release(rm, db_session)
    commits = []
    monkeypatch.setattr(db_session, "commit", lambda: commits.append(1))
    svc = Delivery([DeliveryMode.MANUAL])
    svc.set_notifications_manager(NotificationsManager(settings_manager=None))
    r = rm.deliver(db_session, release.id, ADMIN, svc)
    assert r.status == "delivered" and commits == []
    assert r.delivery_results[-1]["results"][0]["success"] is True


# ------------------------------------------------------------ UC ABAC (P3d)

class AbacGrants(FakeGrants):
    def apply_abac_policy(self, spec, dry_run=False):
        self.calls.append(("abac_create", spec["name"], spec["on_securable_fullname"], ()))
        return {"success": True}

    def drop_abac_policy(self, ref, dry_run=False):
        self.calls.append(("abac_drop", ref["name"], ref["on_securable_fullname"], ()))
        return {"success": True}


def test_abac_policies_are_delivered_tracked_and_dropped(policies, rm, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    st = get_settings()
    monkeypatch.setattr(st, "ACCESS_POLICIES_ABAC_ROW_FILTER_FUNCTION", "gov.abac.region_eq", raising=False)
    import src.controller.access_policy_releases_manager as arm
    monkeypatch.setattr(arm, "column_tag_checker", lambda settings: (lambda table, tag: True))
    p = _active_policy(policies, db_session, {"permission": [{
        "target": "uc:main.sales.orders", "action": "read", "assignee": "group:eu",
        "constraint": [{"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"}]}]})
    grants = AbacGrants()
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert r.status == "applied" and grants.calls[0][0] == "abac_create"
    abac_rows = [x for x in rm.ledger(db_session, "uc") if x["securable_type"] == "abac_policy"]
    assert abac_rows
    assert "ABAC policies to create" in rm._summary(r)
    assert any(s.startswith("CREATE POLICY") for s in r.changes["sql"])
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    grants.calls.clear()
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert grants.calls[-1][0] == "abac_drop" and rm.ledger(db_session, "uc") == []


# ------------------------------------------------------------ #1776: team-override admin can't approve own release

def _sod_request(monkeypatch, *, groups, feature_admin, direct=False):
    """``feature_admin``: a team/role override makes the caller Admin on the feature (never a waiver).
    ``direct``: the caller holds an Ontos Admin app role directly (assigned_groups / assigned_users)."""
    from unittest.mock import AsyncMock, MagicMock

    from src.routes import access_policies_routes as routes
    monkeypatch.setattr(routes, "is_user_feature_admin", AsyncMock(return_value=feature_admin))
    request = MagicMock()
    request.app.state.authorization_manager.is_user_ontos_admin = lambda groups, email=None, username=None: direct  # as #1890 calls it
    request.app.state.settings_manager.get_applied_role_override_for_user.return_value = None
    return request


@pytest.mark.asyncio
async def test_team_override_admin_cannot_approve_their_own_release(policies, rm, db_session: Session, monkeypatch):
    from fastapi import HTTPException
    from types import SimpleNamespace

    from src.models.access_policies import StatusChangeRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    # Not a workspace admin, but a team membership override makes them Admin on access-policies.
    request = _sod_request(monkeypatch, groups=["data-governance-officers"], feature_admin=True)
    with pytest.raises(HTTPException) as e:
        await routes.change_release_status(r.id, request, db_session, SimpleNamespace(email=AUTHOR, username=None, groups=["data-governance-officers"]),
                                           StatusChangeRequest(status="approved"), delivery_service=None, _=True)
    assert e.value.status_code == 403
    assert rm.to_read_dict(rm.require(db_session, r.id))["status"] == "under_review"


@pytest.mark.asyncio
async def test_workspace_admin_break_glass_is_recorded_on_the_timeline(policies, rm, db_session: Session, monkeypatch):
    from types import SimpleNamespace

    from src.models.access_policies import StatusChangeRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    request = _sod_request(monkeypatch, groups=["admins"], feature_admin=True)
    out = await routes.change_release_status(r.id, request, db_session, SimpleNamespace(email=AUTHOR, username=None, groups=["admins"]),
                                             StatusChangeRequest(status="approved"), delivery_service=None, _=True)
    assert out["status"] == "approved"
    from src.db_models.comments import CommentDb
    entries = db_session.query(CommentDb).filter(CommentDb.entity_id == r.id).all()
    assert any("break-glass" in (c.comment or "") for c in entries), [c.comment for c in entries]


# ------------------------------------------------------------ #1775: who may deliver an approved release

@pytest.mark.asyncio
async def test_direct_ontos_admin_may_waive_sod_on_the_record_but_a_team_override_may_not(policies, rm, db_session: Session, monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from src.db_models.comments import CommentDb
    from src.models.access_policies import StatusChangeRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    # Team override only: refused (the override is Admin on the feature, but not a direct Ontos Admin).
    override = _sod_request(monkeypatch, groups=["data-governance-officers"], feature_admin=True, direct=False)
    with pytest.raises(HTTPException) as e:
        await routes.change_release_status(r.id, override, db_session, SimpleNamespace(email=AUTHOR, username=None, groups=["data-governance-officers"]),
                                           StatusChangeRequest(status="approved"), delivery_service=None, _=True)
    assert e.value.status_code == 403
    # Direct Ontos Admin app role (not a workspace admin): allowed, and the waiver is on the timeline.
    direct = _sod_request(monkeypatch, groups=["ontos-admins"], feature_admin=True, direct=True)
    out = await routes.change_release_status(r.id, direct, db_session, SimpleNamespace(email=AUTHOR, username=None, groups=["data-governance-officers"]),
                                             StatusChangeRequest(status="approved"), delivery_service=None, _=True)
    assert out["status"] == "approved"
    entries = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == r.id).all()]
    assert any("break-glass" in (c or "") for c in entries), entries


def test_a_failed_release_is_rebased_before_redelivery_so_a_retired_policy_is_not_shipped(policies, rm, db_session: Session):
    """Isaac review: re-delivering a failed release pushed its stored adds again, even after their policy was
    retired. The release is re-based first, so the retired policy's grants aren't shipped."""
    p = _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    grants = FakeGrants(fail_on={"main.sales.orders"})
    rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert rm.require(db_session, r.id).status == "failed"
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    grants.fail_on.clear()
    grants.calls.clear()
    try:
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    except AccessPolicyError:
        pass  # nothing left to ship is also acceptable
    assert not [c for c in grants.calls if c[0] == "grant" and "main.sales.orders" in c[2]]



# ------------------------------------------------------------ GDPR expiry never blocked by a failing revoke

class FailingRevokes(FakeGrants):
    """REVOKE fails for the securables in ``revoke_fail_on`` (e.g. the platform refuses it)."""

    def __init__(self, revoke_fail_on=()):
        super().__init__()
        self.revoke_fail_on = set(revoke_fail_on)

    def apply_revoke(self, data, dry_run=False):
        self.calls.append(("revoke", data["principal"], data["securable_name"], tuple(data["privileges"])))
        if data["securable_name"] in self.revoke_fail_on:
            return {"success": False, "error": "PERMISSION_DENIED"}
        return {"success": True}


def _timed(policies, db):
    return _active_policy(policies, db, {"permission": [
        {"target": "uc:main.a.t", "action": "read", "assignee": "group:t",
         "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2098-01-01T00:00:00Z"}]},
        {"target": "uc:other.b.t", "action": "read", "assignee": "group:t",
         "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]})


def _active_selects(rm, db):
    return sorted(x["securable_name"] for x in rm.ledger(db, "uc") if x["privilege"] == "SELECT")


def test_a_revoke_that_keeps_failing_never_blocks_later_expiries(policies, rm, db_session: Session):
    """#1085 review: one revoke that always fails held back every later expiry on the target."""
    _timed(policies, db_session)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    broken = Delivery([DeliveryMode.DIRECT], FailingRevokes({"main.a.t"}))
    first = rm.revoke_expired(db_session, "uc", "system", broken, now=datetime(2098, 1, 2, tzinfo=timezone.utc))
    assert first.status == "failed"
    assert _active_selects(rm, db_session) == ["main.a.t", "other.b.t"]  # still tracked: it's retried
    for day in (2, 3, 4):  # three more sweeps after other.b.t expired, the revoke of main.a.t still failing
        rm.revoke_expired(db_session, "uc", "system", broken, now=datetime(2099, 1, day, tzinfo=timezone.utc))
    assert _active_selects(rm, db_session) == ["main.a.t"]  # other.b.t revoked in a release of its own
    assert db_session.get(type(first), first.id).status == "failed"
    fixed = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], FakeGrants()),
                              now=datetime(2099, 1, 5, tzinfo=timezone.utc))
    assert fixed.id == first.id and fixed.status == "applied"
    assert _active_selects(rm, db_session) == []


def test_a_revocation_that_raises_is_recorded_and_the_sweep_returns(policies, rm, db_session: Session, monkeypatch):
    _timed(policies, db_session)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    original = PolicyReleaseManager.deliver
    monkeypatch.setattr(PolicyReleaseManager, "deliver",
                        lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("platform unreachable")))
    row = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], FakeGrants()),
                            now=datetime(2099, 1, 2, tzinfo=timezone.utc))
    assert row.status == "failed"
    assert _active_selects(rm, db_session) == ["main.a.t", "other.b.t"]  # never dropped from tracking
    monkeypatch.setattr(PolicyReleaseManager, "deliver", original)
    again = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], FakeGrants()),
                              now=datetime(2099, 1, 3, tzinfo=timezone.utc))
    assert again.id == row.id and again.status == "applied" and _active_selects(rm, db_session) == []


# ------------------------------------------------------------ deliver only what was approved (#1085 / #1193 review)

class FailAll(FakeGrants):
    def apply_grant(self, data, dry_run=False):
        super().apply_grant(data, dry_run)
        return {"success": False, "error": "PERMISSION_DENIED"}


def test_redelivering_a_failed_release_of_a_deprecated_policy_ships_nothing(policies, rm, db_session: Session):
    """#1085 probe: a failed release whose policy had been deprecated was re-delivered and its grants applied."""
    p = _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], FailAll()))
    assert rm.require(db_session, r.id).status == "failed" and rm.ledger(db_session, "uc") == []
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    grants = FakeGrants()
    out = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert [c for c in grants.calls if c[0] == "grant"] == [] and rm.ledger(db_session, "uc") == []
    assert out.changes.get("add") == []  # re-based onto the current (empty) compile


def test_a_policy_edited_after_approval_is_not_delivered(policies, rm, db_session: Session):
    p = _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    v2 = policies.create_new_version(db_session, KIND_POLICY, p.id, "2.0.0", "wider", AUTHOR)
    from src.models.access_policies import AccessPolicyUpdate
    policies.update(db_session, KIND_POLICY, v2.id, AccessPolicyUpdate(rules={"permission": [
        {"target": "uc:main.sales", "action": "read", "assignee": "group:everyone-in-sales"}]}), AUTHOR)
    for st, who in (("under_review", AUTHOR), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db_session, KIND_POLICY, v2.id, st, who)
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert e.value.code == "release_stale_sources" and grants.calls == []


def test_a_rebase_never_drops_an_approved_expiry(policies, rm, db_session: Session):
    """#1193 review: the subset check ignored the expiry of add rows, so a re-base shipped a grant with none."""
    timed = {"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:hr",
                             "constraint": [{"leftOperand": "dateTime", "operator": "lteq",
                                             "rightOperand": "2099-12-01T00:00:00Z"}]}]}
    p = _active_policy(policies, db_session, timed)
    r = _approved_release(rm, db_session)
    v2 = policies.create_new_version(db_session, KIND_POLICY, p.id, "2.0.0", "no expiry", AUTHOR)
    from src.models.access_policies import AccessPolicyUpdate
    policies.update(db_session, KIND_POLICY, v2.id, AccessPolicyUpdate(rules={"permission": [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": "group:hr"}]}), AUTHOR)
    for st, who in (("under_review", AUTHOR), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db_session, KIND_POLICY, v2.id, st, who)
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert e.value.code == "release_stale_sources"
    assert rm.ledger(db_session, "uc") == []


def test_a_release_changed_after_approval_is_refused(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    extra = {**r.changes["add"][0], "principal": "mallory@example.com"}
    r.changes = {**r.changes, "add": r.changes["add"] + [extra]}
    db_session.flush()
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert e.value.code == "release_changed" and grants.calls == []


def test_approval_and_delivery_resolve_object_kinds_like_the_compile(policies, rm, db_session: Session):
    """#1193 review: the re-base compiled without the object-kind resolver, so a volume read as a table (409)."""
    _active_policy(policies, db_session, {"permission": [
        {"target": "uc:main.files.raw", "action": "read", "assignee": "group:hr"}]})
    kinds = lambda name: "volume" if name == "main.files.raw" else None  # noqa: E731
    r = rm.create_release(db_session, "uc", AUTHOR, resolve_object_kind=kinds)
    assert {g["securable_type"] for g in r.changes["add"] if g["securable_name"] == "main.files.raw"} == {"volume"}
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    rm.change_status(db_session, r.id, "approved", APPROVER, resolve_object_kind=kinds)
    out = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()), resolve_object_kind=kinds)
    assert out.status == "applied"
    assert {x["securable_type"] for x in rm.ledger(db_session, "uc") if x["securable_name"] == "main.files.raw"} == {"volume"}


def test_preexisting_grants_are_read_beyond_200_securables(policies, rm, db_session: Session):
    """#1085 review: past 200 securables a grant that already existed was recorded as Ontos-made, so a later release
    would revoke it."""
    tables = [f"uc:main.s.t{i:03d}" for i in range(230)]
    _active_policy(policies, db_session, {"permission": [{"target": t, "action": "read", "assignee": "group:analysts"}
                                                         for t in tables]})
    live = {("table", "main.s.t229"): [{"principal": "analysts", "privileges": ["SELECT"]}]}
    grants = LiveGrants(live)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    rows = {x["securable_name"]: x["preexisting"] for x in rm.ledger(db_session, "uc") if x["privilege"] == "SELECT"}
    assert rows["main.s.t229"] is True and rows["main.s.t000"] is False


# ------------------------------------------------------------ #1775: any writer delivers, never the author

@pytest.mark.asyncio
async def test_a_writer_delivers_an_approved_release_but_not_its_author(policies, rm, db_session: Session, monkeypatch):
    """#1775: Deliver is open to Read/Write users (no longer admin-only) except the author or submitter; a
    waiver (workspace admin or direct Ontos Admin) is on the release timeline; the flag tells the UI."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from src.db_models.comments import CommentDb
    from src.models.access_policies import ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    author = SimpleNamespace(email=AUTHOR, username=None, groups=["data-stewards"])
    seen = await routes.get_release(r.id, plain, db_session, author, True)
    assert seen["delivery_blocked_by_sod"] is True
    with pytest.raises(HTTPException) as e:
        await routes.deliver_release(r.id, plain, db_session, author, ReleaseDeliverRequest(),
                                     delivery_service=Delivery([DeliveryMode.DIRECT], FakeGrants()), _=True)
    assert e.value.status_code == 403 and e.value.detail["code"] == "release_deliver_separation_of_duties"

    other = SimpleNamespace(email="writer@example.com", username=None, groups=["data-stewards"])
    assert (await routes.get_release(r.id, plain, db_session, other, True))["delivery_blocked_by_sod"] is False
    grants = FakeGrants()
    out = await routes.deliver_release(r.id, plain, db_session, other, ReleaseDeliverRequest(),
                                       delivery_service=Delivery([DeliveryMode.DIRECT], grants), _=True)
    assert out["status"] == "applied" and grants.calls

    _active_policy(policies, db_session, {"permission": [{"target": "uc:main.sales.returns", "action": "read",
                                                    "assignee": "group:analysts"}]}, name="Returns read")
    r2 = _approved_release(rm, db_session)
    direct = _sod_request(monkeypatch, groups=["ontos-admins"], feature_admin=True, direct=True)
    out = await routes.deliver_release(r2.id, direct, db_session, author, ReleaseDeliverRequest(),
                                       delivery_service=Delivery([DeliveryMode.DIRECT], FakeGrants()), _=True)
    assert out["delivery_blocked_by_sod"] is False
    entries = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == r2.id).all()]
    assert any("break-glass" in (c or "") for c in entries), entries


@pytest.mark.asyncio
async def test_deliver_reports_the_status_first_and_needs_an_identity(policies, rm, db_session: Session, monkeypatch):
    """Isaac review (#1775): the author delivering a draft gets the status error, not the SoD one; a caller
    without an identity can't deliver (the SoD check must not be skipped)."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from src.models.access_policies import ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    draft = rm.create_release(db_session, "uc", AUTHOR)
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    with pytest.raises(HTTPException) as e:
        await routes.deliver_release(draft.id, plain, db_session, SimpleNamespace(email=AUTHOR, username=None, groups=[]),
                                     ReleaseDeliverRequest(), delivery_service=Delivery([DeliveryMode.DIRECT], FakeGrants()), _=True)
    assert e.value.status_code == 409 and e.value.detail["code"] == "deliver_status"

    rm.change_status(db_session, draft.id, "under_review", AUTHOR)
    rm.change_status(db_session, draft.id, "approved", APPROVER)
    grants = FakeGrants()
    with pytest.raises(HTTPException) as e:
        await routes.deliver_release(draft.id, plain, db_session, SimpleNamespace(email=None, username=None, groups=[]),
                                     ReleaseDeliverRequest(), delivery_service=Delivery([DeliveryMode.DIRECT], grants), _=True)
    assert e.value.status_code == 403 and grants.calls == []


@pytest.mark.asyncio
async def test_a_writer_confirms_an_applied_release_but_not_its_approver_or_submitter(
        policies, rm, db_session: Session, monkeypatch):
    """#1775 decision: Confirm applied is open to Read/Write users (no longer admin-only), except whoever approved
    or submitted the release (the #1776 rule); a workspace admin or direct Ontos Admin may waive it, on the
    timeline. The caller's view carries the flag for the UI."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from src.db_models.comments import CommentDb
    from src.models.access_policies import ReleaseConfirmRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    assert r.status == "delivered"
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=True)  # a team override: no waiver
    for who in (APPROVER, AUTHOR):  # AUTHOR submitted it
        caller = SimpleNamespace(email=who.upper(), username=None, groups=["data-stewards"])
        assert (await routes.get_release(r.id, plain, db_session, caller, True))["confirm_blocked_by_sod"] is True
        with pytest.raises(HTTPException) as e:
            await routes.confirm_release_applied(r.id, plain, db_session, caller, ReleaseConfirmRequest(), _=True)
        assert e.value.status_code == 403 and e.value.detail["code"] == "release_confirm_separation_of_duties"
    with pytest.raises(HTTPException) as e:  # no identity: refused, the check isn't skipped
        await routes.confirm_release_applied(r.id, plain, db_session, SimpleNamespace(email=None, username=None, groups=[]),
                                             ReleaseConfirmRequest(), _=True)
    assert e.value.status_code == 403
    assert rm.require(db_session, r.id).status == "delivered" and rm.ledger(db_session, "uc") == []

    other = SimpleNamespace(email="writer@example.com", username=None, groups=["data-stewards"])
    assert (await routes.get_release(r.id, plain, db_session, other, True))["confirm_blocked_by_sod"] is False
    out = await routes.confirm_release_applied(r.id, plain, db_session, other, ReleaseConfirmRequest(comment="PR #7"), _=True)
    assert out["status"] == "applied" and len(rm.ledger(db_session, "uc")) == 3

    # A workspace admin / direct Ontos Admin who approved it may confirm, on the record.
    _active_policy(policies, db_session, {"permission": [{"target": "uc:main.sales.returns", "action": "read",
                                                    "assignee": "group:analysts"}]}, name="Returns read")
    r2 = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    assert r2.status == "delivered"
    direct = _sod_request(monkeypatch, groups=["ontos-admins"], feature_admin=True, direct=True)
    approver = SimpleNamespace(email=APPROVER, username=None, groups=["ontos-admins"])
    assert (await routes.get_release(r2.id, direct, db_session, approver, True))["confirm_blocked_by_sod"] is False
    out = await routes.confirm_release_applied(r2.id, direct, db_session, approver, ReleaseConfirmRequest(), _=True)
    assert out["status"] == "applied"
    entries = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == r2.id).all()]
    assert any("break-glass" in (c or "") and "approver or submitter" in c for c in entries), entries


@pytest.mark.asyncio
async def test_confirm_reports_the_status_first(policies, rm, db_session: Session, monkeypatch):
    """The approver confirming a release that isn't delivered gets the status error, not the SoD one."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from src.models.access_policies import ReleaseConfirmRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    plain = _sod_request(monkeypatch, groups=[], feature_admin=False)
    with pytest.raises(HTTPException) as e:
        await routes.confirm_release_applied(r.id, plain, db_session, SimpleNamespace(email=APPROVER, username=None, groups=[]),
                                             ReleaseConfirmRequest(), _=True)
    assert e.value.status_code == 409 and e.value.detail["code"] == "confirm_status"


def test_confirm_applied_needs_write_not_admin():
    """The route's permission dependency is Read/Write on access-policies (#1775 decision)."""
    import inspect

    from src.routes import access_policies_routes as routes

    dep = inspect.signature(routes.confirm_release_applied).parameters["_"].default
    assert dep is routes._WRITE


# ------------------------------------------------------------ #1775 decision: revocation-only releases skip SoD

SWEEPER = "sweeper@example.com"


def _timeline(db, release_id):
    from src.db_models.comments import CommentDb
    return [c.comment or "" for c in db.query(CommentDb).filter(CommentDb.entity_id == release_id).all()]


@pytest.mark.asyncio
async def test_whoever_ran_the_sweep_may_redeliver_a_failed_revocation(policies, rm, db_session: Session, monkeypatch):
    """#1775 decision: a revocation-only release is exempt from separation of duties. The sweeper is recorded as
    creator / submitter / approver of the auto-approved revocation, yet re-delivers it without a waiver; the
    timeline records that SoD wasn't applied."""
    from src.models.access_policies import ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    _timed(policies, db_session)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    rev = rm.revoke_expired(db_session, "uc", SWEEPER, Delivery([DeliveryMode.DIRECT], FailingRevokes({"main.a.t"})),
                            now=datetime(2098, 1, 2, tzinfo=timezone.utc))
    assert rev.status == "failed" and rev.release_kind == "revocation"
    assert (rev.created_by, rev.submitted_by, rev.approved_by) == (SWEEPER,) * 3
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)  # no waiver
    sweeper = SimpleNamespace(email=SWEEPER, username=None, groups=["data-stewards"])
    seen = await routes.get_release(rev.id, plain, db_session, sweeper, True)
    assert seen["delivery_blocked_by_sod"] is False and seen["confirm_blocked_by_sod"] is False
    grants = FakeGrants()
    out = await routes.deliver_release(rev.id, plain, db_session, sweeper, ReleaseDeliverRequest(),
                                       delivery_service=Delivery([DeliveryMode.DIRECT], grants), _=True)
    assert out["status"] == "applied" and {c[0] for c in grants.calls} == {"revoke"}
    entries = _timeline(db_session, rev.id)
    assert "SoD not applied: revocation only" in entries, entries
    assert not any("break-glass" in c for c in entries), entries


@pytest.mark.asyncio
async def test_whoever_ran_the_sweep_may_confirm_a_manual_revocation(policies, rm, db_session: Session, monkeypatch):
    """#1775 decision: the sweeper confirms an Indirect / Manual revocation as applied, on the record; a caller
    without an identity is still refused."""
    from fastapi import HTTPException

    from src.models.access_policies import ReleaseConfirmRequest
    from src.routes import access_policies_routes as routes

    _timed(policies, db_session)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    rev = rm.revoke_expired(db_session, "uc", SWEEPER, Delivery([DeliveryMode.INDIRECT], git=FakeGit()),
                            now=datetime(2098, 1, 2, tzinfo=timezone.utc))
    assert rev.status == "delivered" and "main.a.t" in _active_selects(rm, db_session)
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    with pytest.raises(HTTPException) as e:
        await routes.confirm_release_applied(rev.id, plain, db_session,
                                             SimpleNamespace(email=None, username=None, groups=[]),
                                             ReleaseConfirmRequest(), _=True)
    assert e.value.status_code == 403 and e.value.detail["code"] == "release_confirm_separation_of_duties"
    sweeper = SimpleNamespace(email=SWEEPER.upper(), username=None, groups=["data-stewards"])
    out = await routes.confirm_release_applied(rev.id, plain, db_session, sweeper, ReleaseConfirmRequest(), _=True)
    assert out["status"] == "applied" and "main.a.t" not in _active_selects(rm, db_session)
    assert "SoD not applied: revocation only" in _timeline(db_session, rev.id)


@pytest.mark.asyncio
async def test_exemption_is_not_logged_for_others_and_never_covers_releases_that_grant(
        policies, rm, db_session: Session, monkeypatch):
    """Another writer delivering a revocation needs no note (SoD wouldn't have applied); a policy release that adds
    access keeps separation of duties."""
    from fastapi import HTTPException

    from src.models.access_policies import ReleaseConfirmRequest
    from src.routes import access_policies_routes as routes

    _timed(policies, db_session)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    rev = rm.revoke_expired(db_session, "uc", SWEEPER, Delivery([DeliveryMode.INDIRECT], git=FakeGit()),
                            now=datetime(2098, 1, 2, tzinfo=timezone.utc))
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    other = SimpleNamespace(email="writer@example.com", username=None, groups=["data-stewards"])
    await routes.confirm_release_applied(rev.id, plain, db_session, other, ReleaseConfirmRequest(), _=True)
    assert not any("SoD not applied" in c for c in _timeline(db_session, rev.id))

    _active_policy(policies, db_session, SALES, name="Sales read 2")
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    assert r.status == "delivered" and not rm.is_revocation_only(r)
    with pytest.raises(HTTPException) as e:
        await routes.confirm_release_applied(r.id, plain, db_session, SimpleNamespace(email=APPROVER, username=None, groups=[]),
                                             ReleaseConfirmRequest(), _=True)
    assert e.value.status_code == 403 and e.value.detail["code"] == "release_confirm_separation_of_duties"


@pytest.mark.asyncio
async def test_whoever_delivered_a_manual_release_may_confirm_it(policies, rm, db_session: Session, monkeypatch):
    """#1775 decision: delivering an Indirect / Manual release doesn't bar the deliverer from confirming it."""
    from src.models.access_policies import ReleaseConfirmRequest, ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    writer = SimpleNamespace(email="writer@example.com", username=None, groups=["data-stewards"])
    out = await routes.deliver_release(r.id, plain, db_session, writer, ReleaseDeliverRequest(),
                                       delivery_service=Delivery([DeliveryMode.INDIRECT], git=FakeGit()), _=True)
    assert out["status"] == "delivered" and out["confirm_blocked_by_sod"] is False
    out = await routes.confirm_release_applied(r.id, plain, db_session, writer, ReleaseConfirmRequest(), _=True)
    assert out["status"] == "applied"


@pytest.mark.parametrize("kind,changes,expected", [
    ("revocation", {"remove": [{"p": 1}]}, True),
    ("revocation", {"untrack": [{"p": 1}]}, True),
    ("agreement", {"remove": [{"p": 1}], "update": [{"p": 2}]}, True),  # ledger moves to what still wants a grant
    ("policy", {"remove": [{"p": 1}]}, False),  # policy releases are re-based on delivery: never exempt
    ("policy", {"untrack": [{"p": 1}]}, False),
    ("agreement", {"add": [{"p": 1}]}, False),
    ("revocation", {"remove": [{"p": 1}], "add": [{"p": 2}]}, False),
    ("policy", {}, False),
    ("policy", None, False),
])
def test_what_counts_as_revocation_only(kind, changes, expected):
    row = SimpleNamespace(release_kind=kind, changes=changes)
    assert PolicyReleaseManager.is_revocation_only(row) is expected


@pytest.mark.asyncio
async def test_a_remove_only_policy_release_keeps_separation_of_duties(policies, rm, db_session: Session, monkeypatch):
    """Isaac review: a policy release is re-based on delivery and refreshes the ledger from its plan, so even one
    that only removes grants keeps separation of duties; the author can't deliver it."""
    from fastapi import HTTPException

    from src.models.access_policies import ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    p = _active_policy(policies, db_session, SALES)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    r = _approved_release(rm, db_session)
    assert r.changes.get("remove") and not r.changes.get("add") and not rm.is_revocation_only(r)
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    author = SimpleNamespace(email=AUTHOR, username=None, groups=["data-stewards"])
    assert (await routes.get_release(r.id, plain, db_session, author, True))["delivery_blocked_by_sod"] is True
    with pytest.raises(HTTPException) as e:
        await routes.deliver_release(r.id, plain, db_session, author, ReleaseDeliverRequest(),
                                     delivery_service=Delivery([DeliveryMode.DIRECT], FakeGrants()), _=True)
    assert e.value.status_code == 403 and e.value.detail["code"] == "release_deliver_separation_of_duties"

def test_live_diff_reports_an_abac_policy_dropped_outside_ontos(policies, rm, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    monkeypatch.setattr(get_settings(), "ACCESS_POLICIES_ABAC_ROW_FILTER_FUNCTION", "gov.abac.region_eq", raising=False)
    import src.controller.access_policy_releases_manager as arm
    monkeypatch.setattr(arm, "column_tag_checker", lambda settings: (lambda table, tag: True))
    _active_policy(policies, db_session, {"permission": [{
        "target": "uc:main.sales.orders", "action": "read", "assignee": "group:eu",
        "constraint": [{"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"}]}]})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], AbacGrants()))
    rel = rm.create_release(db_session, "uc", AUTHOR)
    grants = {"success": True, "grants": []}
    dropped = rm.live_diff(db_session, rel.id, lambda t, n: grants, lambda t, n: {"success": True, "policies": []})
    [missing] = dropped["abac_missing"]
    assert missing["on_securable_fullname"] == "main.sales.orders" and dropped["in_sync"] is False
    kept = rm.live_diff(db_session, rel.id, lambda t, n: grants,
                        lambda t, n: {"success": True, "policies": [missing["name"]]})
    assert kept["abac_missing"] == [] and kept["errors"] == []
    unread = rm.live_diff(db_session, rel.id, lambda t, n: grants, lambda t, n: {"success": False, "error": "x"})
    assert unread["abac_missing"] == [] and unread["errors"]
    assert unread["in_sync"] is False  # an unverified ABAC row is not "in sync"

def test_failed_notification_insert_keeps_the_release_and_its_ledger_rows(policies, rm, db_session: Session, caplog):
    from src.controller.notifications_manager import NotificationsManager
    _active_policy(policies, db_session, SALES)
    release = _approved_release(rm, db_session)

    def fail_notification_insert(session, flush_context, instances):
        if any(isinstance(o, NotificationDb) for o in session.new):
            raise SQLAlchemyError("notification insert failed")  # a DB error: the repository's create rolls back

    event.listen(db_session, "before_flush", fail_notification_insert)
    try:
        svc = Delivery([DeliveryMode.DIRECT, DeliveryMode.MANUAL], FakeGrants())
        svc.set_notifications_manager(NotificationsManager(settings_manager=None))
        with caplog.at_level(logging.ERROR):
            r = rm.deliver(db_session, release.id, ADMIN, svc)
    finally:
        event.remove(db_session, "before_flush", fail_notification_insert)
    assert r.status == R_APPLIED
    assert db_session.get(AccessPolicyReleaseDb, release.id) is not None
    assert db_session.query(AccessGrantLedgerDb).filter(AccessGrantLedgerDb.target == "uc").count() > 0
    assert db_session.query(NotificationDb).filter(NotificationDb.action_type == "delivery_manual").count() == 0
    assert "Error creating delivery notification" in caplog.text


def test_failed_timeline_insert_keeps_the_delivery_and_its_ledger_rows(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    release = _approved_release(rm, db_session)

    def fail_comment_insert(session, flush_context, instances):
        if any(isinstance(o, CommentDb) for o in session.new):
            raise SQLAlchemyError("comment insert failed")  # a DB error: the comments repository's create rolls back

    event.listen(db_session, "before_flush", fail_comment_insert)
    try:
        r = rm.deliver(db_session, release.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    finally:
        event.remove(db_session, "before_flush", fail_comment_insert)
    assert r.status == R_APPLIED
    assert db_session.query(AccessGrantLedgerDb).filter(AccessGrantLedgerDb.target == "uc").count() > 0


# ------------------------------------------------------------ stale sources, SoD on the last editor, ledger order

EDITOR = "editor@example.com"
OTHER_RULE = {"permission": [{"target": "uc:other", "action": "read", "assignee": "group:x"}]}


def test_stale_source_policy_blocks_approval(policies, rm, db_session: Session):
    p = _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", APPROVER)
    assert e.value.status_code == 409 and "no longer active" in str(e.value)


def test_stale_source_policy_blocks_first_and_re_delivery(policies, rm, db_session: Session):
    p = _active_policy(policies, db_session, SALES)
    approved = _approved_release(rm, db_session)
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, approved.id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    assert e.value.status_code == 409 and approved.status == "approved"

    # Re-delivery: a release delivered while its source was still in force is refused once it isn't.
    policies.change_status(db_session, KIND_POLICY, p.id, "active", APPROVER)
    git = FakeGit()
    delivered = rm.deliver(db_session, approved.id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=git))
    assert delivered.status == "delivered"
    policies.change_status(db_session, KIND_POLICY, p.id, "deprecated", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, delivered.id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    assert e.value.status_code == 409 and len(git.saved) == 1


def test_last_recompiler_cannot_approve_but_an_admin_may(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.recompile(db_session, r.id, EDITOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", EDITOR)
    assert e.value.status_code == 403
    assert rm.change_status(db_session, r.id, "approved", EDITOR, may_waive_sod=True).approved_by == EDITOR


def test_overtaken_release_confirms_without_refreshing_its_stale_snapshot(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    old = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    _active_policy(policies, db_session, OTHER_RULE, name="Other")
    newer = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, newer.id, "under_review", AUTHOR)
    rm.change_status(db_session, newer.id, "approved", APPROVER)
    rm.deliver(db_session, newer.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    # Its artifact may really be applied in UC: confirming applies its adds to the ledger...
    assert rm.confirm_applied(db_session, old.id, ADMIN).status == "applied"
    assert {x["securable_name"] for x in rm.ledger(db_session, "uc")} >= {"other", "main.sales.orders"}
    # ...but a stale delivery is still refused, so it can't ship a rollback to UC.
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, old.id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    assert e.value.status_code == 409


def test_applied_revocation_does_not_block_confirming_an_older_policy_release(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    old = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    rm._insert(db_session, AccessPolicyReleaseDb(
        target="uc", release_kind=KIND_REVOCATION, status=R_APPLIED, plan={"grants": []}, changes={}, issues=[],
        source_policies=[], ledger_fingerprint="x"))
    assert rm.confirm_applied(db_session, old.id, ADMIN).status == "applied"


class RefusedRevokes(FakeGrants):
    def apply_revoke(self, data, dry_run=False):
        self.calls.append(("revoke", data["principal"], data["securable_name"], tuple(data["privileges"])))
        return {"success": False, "error": "PERMISSION_DENIED"}


def test_overtaken_failed_revocation_does_not_block_the_expiry_sweep(policies, rm, db_session: Session):
    _active_policy(policies, db_session, {"permission": [{
        "target": "uc:main.sales", "action": "read", "assignee": "group:temps",
        "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    later = datetime(2099, 1, 2, tzinfo=timezone.utc)
    broken = RefusedRevokes()
    failed = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], broken), now=later)
    assert failed.status == "failed"
    _active_policy(policies, db_session, OTHER_RULE, name="Other")
    newer = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, newer.id, "under_review", AUTHOR)
    rm.change_status(db_session, newer.id, "approved", APPROVER)
    rm.deliver(db_session, newer.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    db_session.refresh(failed)
    assert failed.status == "failed"
    # The overtaken failed revocation is never retried (a re-granted grant must not be revoked by it); the sweep
    # ships a fresh revocation for the still-expired grants instead.
    sweep = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], FakeGrants()), now=later)
    assert sweep.id != failed.id and sweep.status == "applied"


def test_pre_upgrade_draft_without_recorded_recompiler_still_blocks_its_editor(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.recompile(db_session, r.id, EDITOR)
    # A draft recompiled before the plan carried 'recompiled_by': only the timeline records the editor.
    r.plan = {k: v for k, v in r.plan.items() if k != "recompiled_by"}
    db_session.flush()
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", EDITOR)
    assert e.value.status_code == 403


def test_recompiler_is_recorded_in_the_plan_not_the_timeline(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.recompile(db_session, r.id, EDITOR)
    assert r.plan["recompiled_by"] == EDITOR
    # Timeline comments are editable and can be lost: the SoD record must not depend on them.
    db_session.query(CommentDb).filter(CommentDb.entity_id == r.id).delete()
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", EDITOR)
    assert e.value.status_code == 403


def test_fresh_recompile_that_differs_from_the_reviewed_plan_blocks_approval(policies, rm, db_session: Session, monkeypatch):
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    original = rm.compile

    def drifted(db, target, **kw):
        out = original(db, target, **kw)
        extra = dict(out["plan"]["grants"][0], principal="user:new@example.com")
        out["plan"] = {**out["plan"], "grants": out["plan"]["grants"] + [extra]}
        return out

    monkeypatch.setattr(rm, "compile", drifted)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", APPROVER)
    assert e.value.status_code == 409 and "out of date" in str(e.value)


# ------------------------------------------------------------ lifecycle: a deny never drops out silently

# A child needs a rule of its own to be activatable; this one touches no grant under test.
CHILD_RULES = {"prohibition": [{"target": "uc:main.hr", "action": "read", "assignee": "group:hr"}]}
DENY_ANALYSTS = {"prohibition": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]}


def _live(policies, db, data):
    p = policies.create(db, KIND_POLICY, data, AUTHOR)
    policies.change_status(db, KIND_POLICY, p.id, "under_review", AUTHOR)
    policies.change_status(db, KIND_POLICY, p.id, "approved", APPROVER)
    return policies.change_status(db, KIND_POLICY, p.id, "active", APPROVER)


def _entitlements(rm, db):
    return [(e["principal"], e["action"]) for e in rm.compile(db, "uc")["plan"]["entitlements"]]


def test_needs_review_keeps_its_prohibition_denying(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    block = _active_policy(policies, db_session, DENY_ANALYSTS, name="Block")
    assert _entitlements(rm, db_session) == []
    policies.change_status(db_session, KIND_POLICY, block.id, "needs_review", AUTHOR)
    assert _entitlements(rm, db_session) == []


def test_needs_review_policy_grants_nothing(policies, rm, db_session: Session):
    p = _active_policy(policies, db_session, SALES)
    policies.change_status(db_session, KIND_POLICY, p.id, "needs_review", AUTHOR)
    assert _entitlements(rm, db_session) == []


def test_deprecated_prohibition_stops_denying(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    block = _active_policy(policies, db_session, DENY_ANALYSTS, name="Block")
    policies.change_status(db_session, KIND_POLICY, block.id, "deprecated", AUTHOR)
    assert _entitlements(rm, db_session) == [("group:analysts", "read")]


def test_child_keeps_parent_prohibition_while_parent_needs_review_or_deprecated(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    block = _active_policy(policies, db_session, DENY_ANALYSTS, name="Block")
    _live(policies, db_session, AccessPolicyCreate(name="Child", inherit_from=[block.uid], rules=CHILD_RULES))
    policies.change_status(db_session, KIND_POLICY, block.id, "needs_review", AUTHOR)
    assert _entitlements(rm, db_session) == [] and not rm.compile(db_session, "uc")["has_errors"]
    policies.change_status(db_session, KIND_POLICY, block.id, "deprecated", AUTHOR)
    plan = rm.compile(db_session, "uc")
    assert plan["plan"]["entitlements"] == [] and not plan["has_errors"]


def test_inherited_permission_from_needs_review_parent_is_not_granted(policies, rm, db_session: Session):
    parent = _active_policy(policies, db_session, SALES)
    _live(policies, db_session, AccessPolicyCreate(name="Child", inherit_from=[parent.uid], rules=CHILD_RULES))
    policies.change_status(db_session, KIND_POLICY, parent.id, "needs_review", AUTHOR)
    plan = rm.compile(db_session, "uc")
    assert plan["plan"]["entitlements"] == [] and not plan["has_errors"]


def test_child_of_a_retired_parent_is_a_compile_error(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    block = _active_policy(policies, db_session, DENY_ANALYSTS, name="Block")
    _live(policies, db_session, AccessPolicyCreate(name="Child", inherit_from=[block.uid], rules=CHILD_RULES))
    policies.change_status(db_session, KIND_POLICY, block.id, "deprecated", AUTHOR)
    policies.change_status(db_session, KIND_POLICY, block.id, "retired", AUTHOR)
    plan = rm.compile(db_session, "uc")
    assert plan["has_errors"]
    assert any(i["severity"] == "error" and i["code"] == "inheritance" for i in plan["issues"])


def test_check_access_denies_for_a_needs_review_prohibition(policies, db_session: Session):
    _active_policy(policies, db_session, SALES)
    block = _active_policy(policies, db_session, DENY_ANALYSTS, name="Block")
    policies.change_status(db_session, KIND_POLICY, block.id, "needs_review", AUTHOR)
    d = policies.check_access(db_session, CheckAccessRequest(
        principal="ana@example.com", action="read", asset="uc:main.sales.orders", principal_groups=["analysts"]))
    assert d["verdict"] == "deny" and not d["allowed"]


def test_check_access_fails_closed_when_an_inherited_parent_is_retired(policies, db_session: Session):
    _active_policy(policies, db_session, SALES)
    block = _active_policy(policies, db_session, DENY_ANALYSTS, name="Block")
    _live(policies, db_session, AccessPolicyCreate(name="Child", inherit_from=[block.uid], rules=CHILD_RULES))
    policies.change_status(db_session, KIND_POLICY, block.id, "deprecated", AUTHOR)
    policies.change_status(db_session, KIND_POLICY, block.id, "retired", AUTHOR)
    d = policies.check_access(db_session, CheckAccessRequest(
        principal="ana@example.com", action="read", asset="uc:main.sales.orders", principal_groups=["analysts"]))
    assert d["verdict"] == "deny" and not d["allowed"]
    assert any("fails closed" in x for x in d["explanation"])


def test_release_compiled_while_a_source_needs_review_can_still_ship(policies, rm, db_session: Session):
    block = _active_policy(policies, db_session, DENY_ANALYSTS, name="Block")
    policies.change_status(db_session, KIND_POLICY, block.id, "needs_review", AUTHOR)
    _active_policy(policies, db_session, {"permission": [{"target": "uc:main.hr", "action": "read", "assignee": "group:hr"}]},
                   name="HR read")
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert r.status == "applied"


# ------------------------------------------------------------ separation of duties: the waiver, not the feature admin

def _submitted_release(rm, db):
    r = rm.create_release(db, "uc", AUTHOR)
    return rm.change_status(db, r.id, "under_review", AUTHOR)


def test_feature_admin_who_created_or_submitted_the_release_cannot_approve_it(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = _submitted_release(rm, db_session)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", AUTHOR, may_waive_sod=False)
    assert e.value.status_code == 403 and r.status == "under_review"


def test_workspace_admin_may_waive_release_sod_and_the_waiver_is_logged(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = _submitted_release(rm, db_session)
    assert rm.change_status(db_session, r.id, "approved", AUTHOR, may_waive_sod=True).approved_by == AUTHOR
    waived = db_session.query(CommentDb).filter(CommentDb.entity_id == r.id, CommentDb.comment.like(
        "Separation of duties waived: approved by " + AUTHOR + "%")).count()
    assert waived == 1


# ------------------------------------------------------------ rule 8: the last recompiler is an author for delivery

def _recompiled_approved_release(rm, db, editor):
    """Drafted by AUTHOR, recompiled by ``editor``, submitted by AUTHOR, approved by APPROVER."""
    r = rm.create_release(db, "uc", AUTHOR)
    rm.recompile(db, r.id, editor)
    rm.change_status(db, r.id, "under_review", AUTHOR)
    return rm.change_status(db, r.id, "approved", APPROVER)


@pytest.mark.asyncio
async def test_the_last_recompiler_cannot_deliver_the_release(policies, rm, db_session: Session, monkeypatch):
    """Rule 8: approve's SoD author set (author, submitter, last recompiler) applies to delivery too."""
    from fastapi import HTTPException

    from src.models.access_policies import ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = _recompiled_approved_release(rm, db_session, EDITOR)
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    editor = SimpleNamespace(email=EDITOR, username=None, groups=["data-stewards"])
    with pytest.raises(HTTPException) as e:
        await routes.deliver_release(r.id, plain, db_session, editor, ReleaseDeliverRequest(),
                                     delivery_service=Delivery([DeliveryMode.DIRECT], FakeGrants()), _=True)
    assert e.value.status_code == 403 and e.value.detail["code"] == "release_deliver_separation_of_duties"
    assert rm.require(db_session, r.id).status == "approved"


@pytest.mark.asyncio
async def test_the_recompiler_is_flagged_as_blocked_from_delivery_and_another_writer_is_not(policies, rm, db_session: Session, monkeypatch):
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = _recompiled_approved_release(rm, db_session, EDITOR)
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    editor = SimpleNamespace(email=EDITOR, username=None, groups=["data-stewards"])
    assert (await routes.get_release(r.id, plain, db_session, editor, True))["delivery_blocked_by_sod"] is True
    other = SimpleNamespace(email="writer@example.com", username=None, groups=["data-stewards"])
    assert (await routes.get_release(r.id, plain, db_session, other, True))["delivery_blocked_by_sod"] is False


@pytest.mark.asyncio
async def test_a_workspace_admin_recompiler_may_deliver_and_the_waiver_is_logged(policies, rm, db_session: Session, monkeypatch):
    from src.models.access_policies import ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    _active_policy(policies, db_session, SALES)
    r = _recompiled_approved_release(rm, db_session, EDITOR)
    admin = _sod_request(monkeypatch, groups=["admins"], feature_admin=True)
    out = await routes.deliver_release(r.id, admin, db_session, SimpleNamespace(email=EDITOR, username=None, groups=["admins"]),
                                       ReleaseDeliverRequest(), delivery_service=Delivery([DeliveryMode.DIRECT], FakeGrants()),
                                       _=True)
    assert out["status"] == "applied"
    entries = _timeline(db_session, r.id)
    assert any(c.startswith("Separation of duties waived: delivered by a workspace admin") for c in entries), entries


@pytest.mark.asyncio
async def test_revocation_only_delivery_by_the_recompiler_is_still_exempt(policies, rm, db_session: Session, monkeypatch):
    """Rule 8 keeps the #1775 exemption: a revocation-only release can't be recompiled, so the test plants a
    recompiler on its plan to show the exemption wins over the author set."""
    from src.models.access_policies import ReleaseDeliverRequest
    from src.routes import access_policies_routes as routes

    _timed(policies, db_session)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    rev = rm.revoke_expired(db_session, "uc", SWEEPER, Delivery([DeliveryMode.DIRECT], FailingRevokes({"main.a.t"})),
                            now=datetime(2098, 1, 2, tzinfo=timezone.utc))
    assert rev.status == "failed" and rev.release_kind == "revocation"
    rev.plan = {**(rev.plan or {}), "recompiled_by": EDITOR}
    db_session.flush()
    plain = _sod_request(monkeypatch, groups=["data-stewards"], feature_admin=False)
    editor = SimpleNamespace(email=EDITOR, username=None, groups=["data-stewards"])
    assert (await routes.get_release(rev.id, plain, db_session, editor, True))["delivery_blocked_by_sod"] is False
    out = await routes.deliver_release(rev.id, plain, db_session, editor, ReleaseDeliverRequest(),
                                       delivery_service=Delivery([DeliveryMode.DIRECT], FakeGrants()), _=True)
    assert out["status"] == "applied"
    assert "SoD not applied: revocation only" in _timeline(db_session, rev.id)


def test_release_approval_sod_names_whoever_last_recompiled_it(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = _submitted_release(rm, db_session)
    r.plan = {**(r.plan or {}), "recompiled_by": APPROVER}
    db_session.flush()
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", APPROVER, may_waive_sod=False)
    assert e.value.status_code == 403
    assert "whoever last recompiled it" in str(e.value) and "last editor" not in str(e.value)


def test_release_sod_waiver_note_names_whoever_last_recompiled_it(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    r = _submitted_release(rm, db_session)
    r.plan = {**(r.plan or {}), "recompiled_by": APPROVER}
    db_session.flush()
    rm.change_status(db_session, r.id, "approved", APPROVER, may_waive_sod=True)
    note = db_session.query(CommentDb).filter(CommentDb.entity_id == r.id, CommentDb.comment.like(
        "Separation of duties waived: approved by " + APPROVER + "%")).one()
    assert "whoever last recompiled it" in note.comment and "last editor" not in note.comment


# ------------------------------------------------------------ re-base vs out-of-date: expiry drift (#1193 review)

HR_UNTIL = {"permission": [{"target": "uc:hr.people.t", "action": "read", "assignee": "group:hr",
                            "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]}
HR_OPEN = {"permission": [{"target": "uc:hr.people.t", "action": "read", "assignee": "group:hr"}]}


def _active_agreement(policies, db):
    body = policies._normalize_rules("Agreement", "prohibit", [], {"permission": [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": "user:ana@example.com"}]})
    row = AccessPolicyDb(name="Agreement: ana", status="active", policy_type="Agreement", conflict="prohibit",
                         inherit_from=[], body=body)
    db.add(row)
    db.flush()
    return row


def _deliver_agreement(policies, db, agreement):
    return AgreementService(policies).deliver(db, [agreement], ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))


def _hr_ledger(rm, db):
    return [x for x in rm.ledger(db, "uc") if x["securable_name"] == "hr.people.t"]


def _new_active_version(policies, db, p, rules, version):
    v2 = policies.create_new_version(db, KIND_POLICY, p.id, version, None, AUTHOR)
    v2.body = policies._normalize_rules(p.policy_type, p.conflict, [], rules)
    db.flush()
    policies.change_status(db, KIND_POLICY, v2.id, "under_review", AUTHOR)
    policies.change_status(db, KIND_POLICY, v2.id, "approved", APPROVER)
    return policies.change_status(db, KIND_POLICY, v2.id, "active", APPROVER)


def test_new_version_dropping_the_expiry_is_refused_at_approval(policies, rm, db_session: Session):
    # Reviewer's scenario. Activating a new version deprecates its source, so the stale-source guard refuses first.
    p = _active_policy(policies, db_session, HR_UNTIL, name="HR read")
    agreement = _active_agreement(policies, db_session)
    r = _submitted_release(rm, db_session)
    hr_adds = [g for g in r.changes["add"] if g["securable_name"] == "hr.people.t"]
    assert len(hr_adds) == 1 and hr_adds[0]["expires_at"]
    _deliver_agreement(policies, db_session, agreement)  # the ledger moves while the release is under review
    assert any(x["principal"] == "ana@example.com" for x in rm.ledger(db_session, "uc"))
    _new_active_version(policies, db_session, p, HR_OPEN, "1.1.0")
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", APPROVER)
    assert e.value.status_code == 409
    assert rm.require(db_session, r.id).status == "under_review"
    assert _hr_ledger(rm, db_session) == []


def test_new_version_dropping_the_expiry_is_refused_at_delivery(policies, rm, db_session: Session):
    p = _active_policy(policies, db_session, HR_UNTIL, name="HR read")
    agreement = _active_agreement(policies, db_session)
    approved = _approved_release(rm, db_session)
    _deliver_agreement(policies, db_session, agreement)
    _new_active_version(policies, db_session, p, HR_OPEN, "1.1.0")
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, approved.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert e.value.status_code == 409
    assert rm.require(db_session, approved.id).status == "approved"
    assert _hr_ledger(rm, db_session) == []


def test_drifted_plan_is_refused_as_out_of_date_at_approval_when_the_ledger_moved(policies, rm, db_session: Session):
    # A second live source drops the expiry: no source is superseded, so only the desired-grant check can refuse.
    _active_policy(policies, db_session, HR_UNTIL, name="HR read")
    agreement = _active_agreement(policies, db_session)
    r = _submitted_release(rm, db_session)
    _deliver_agreement(policies, db_session, agreement)
    _active_policy(policies, db_session, HR_OPEN, name="HR open")
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", APPROVER)
    assert e.value.status_code == 409 and "out of date" in str(e.value) and "Recompile it" in str(e.value)
    assert rm.require(db_session, r.id).status == "under_review"
    assert _hr_ledger(rm, db_session) == []


def test_drifted_plan_is_refused_as_out_of_date_at_delivery_when_the_ledger_moved(policies, rm, db_session: Session):
    _active_policy(policies, db_session, HR_UNTIL, name="HR read")
    agreement = _active_agreement(policies, db_session)
    approved = _approved_release(rm, db_session)
    _deliver_agreement(policies, db_session, agreement)
    _active_policy(policies, db_session, HR_OPEN, name="HR open")
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, approved.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert e.value.status_code == 409 and "out of date" in str(e.value)
    assert rm.require(db_session, approved.id).status == "approved"
    assert _hr_ledger(rm, db_session) == []


def test_rebase_after_a_moved_ledger_with_an_unchanged_plan_still_succeeds(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    agreement = _active_agreement(policies, db_session)
    r = _submitted_release(rm, db_session)
    assert any(g["principal"] == "ana@example.com" for g in r.changes["add"])
    _deliver_agreement(policies, db_session, agreement)
    assert any(x["principal"] == "ana@example.com" for x in rm.ledger(db_session, "uc"))
    approved = rm.change_status(db_session, r.id, "approved", APPROVER)
    assert approved.status == "approved" and approved.approved_by == APPROVER
    assert not any(g["principal"] == "ana@example.com" for g in approved.changes["add"])
    out = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    assert out.status == "applied"


def test_a_rebase_keeps_the_recorded_recompiler(policies, rm, db_session: Session):
    """#1904 review: the re-base replaces the plan; the recompiler it records (separation of duties reads it)
    must survive, not fall back to the editable timeline."""
    _active_policy(policies, db_session, SALES)
    agreement = _active_agreement(policies, db_session)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.recompile(db_session, r.id, EDITOR)
    r = rm.change_status(db_session, r.id, "under_review", AUTHOR)
    _deliver_agreement(policies, db_session, agreement)  # the ledger moves: approval re-bases the release
    approved = rm.change_status(db_session, r.id, "approved", APPROVER)
    assert not any(g["principal"] == "ana@example.com" for g in approved.changes["add"])  # it was re-based
    assert approved.plan["recompiled_by"] == EDITOR
    # Delivery's separation of duties reads it (#1775): it doesn't depend on the editable timeline.
    db_session.query(CommentDb).filter(CommentDb.entity_id == r.id).delete()
    assert EDITOR in rm.release_authors(db_session, approved)


def test_v10_backfills_what_a_release_was_approved_with(tmp_path):
    """#1904 review: a policy release approved, failed or delivered before v10 has no approved_changes, and
    delivery refuses it (failed and delivered ones can't go back to draft). v10 records its changes as approved;
    drafts, releases under review and grant (Agreement) releases are left alone."""
    import importlib.util
    import json
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text

    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "v10_release_approved_changes.py"
    spec = importlib.util.spec_from_file_location("v10_release_approved_changes", path)
    v10 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(v10)
    changes = {"add": [{"principal": "ana@example.com", "securable": "main.sales", "privilege": "SELECT"}],
               "remove": [], "summary": "1 add"}
    rows = [("a", "policy", "approved"), ("f", "policy", "failed"), ("d", "policy", "delivered"),
            ("p", "policy", "applied"), ("r", "policy", "draft"), ("u", "policy", "under_review"),
            ("g", "agreement", "approved")]
    engine = create_engine(f"sqlite:///{tmp_path / 'v10.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE access_policy_releases (id VARCHAR PRIMARY KEY, release_kind VARCHAR, "
                          "status VARCHAR, changes JSON)"))
        for rid, kind, status in rows:
            conn.execute(text("INSERT INTO access_policy_releases VALUES (:i, :k, :s, :c)"),
                         {"i": rid, "k": kind, "s": status, "c": json.dumps(changes)})
        with Operations.context(MigrationContext.configure(conn)):
            v10.upgrade()
        got = {i: (json.loads(c) if c else None) for i, c in conn.execute(
            text("SELECT id, approved_changes FROM access_policy_releases"))}
    approved = {"add": changes["add"], "remove": []}
    # An applied release is never delivered again: it keeps no approval record.
    assert got == {"a": approved, "f": approved, "d": approved, "p": None, "r": None, "u": None, "g": None}


# ------------------------------------------------------------ a release ships only if its fresh compile is clean

def _analysts_audience(policies, db):
    aud = policies.create(db, KIND_AUDIENCE, CollectionCreate(name="Analysts", members=[], refinement=[
        {"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}]), AUTHOR)
    policies.change_status(db, KIND_AUDIENCE, aud.id, "under_review", AUTHOR)
    policies.change_status(db, KIND_AUDIENCE, aud.id, "approved", APPROVER)
    policies.change_status(db, KIND_AUDIENCE, aud.id, "active", APPROVER)
    return aud


def _deny_analysts_by_role(policies, db, aud):
    # Overlaps the analysts group grant, and the role refinement can't be decided for it: prohibition_inexact.
    return _active_policy(policies, db, {"prohibition": [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": aud.uid}]}, name="Analysts denied")


def test_approval_refuses_a_release_whose_fresh_compile_has_errors(db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[RolesSource()])
    rm = PolicyReleaseManager(policies)
    aud = _analysts_audience(policies, db_session)
    _active_policy(policies, db_session, SALES)
    r = _submitted_release(rm, db_session)
    _deny_analysts_by_role(policies, db_session, aud)
    with pytest.raises(AccessPolicyError) as e:
        rm.change_status(db_session, r.id, "approved", APPROVER)
    assert e.value.status_code == 409 and "prohibition_inexact" in str(e.value)
    assert r.status == "under_review"


def test_delivery_refuses_an_approved_release_whose_fresh_compile_has_errors(db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[RolesSource()])
    rm = PolicyReleaseManager(policies)
    aud = _analysts_audience(policies, db_session)
    _active_policy(policies, db_session, SALES)
    r = _approved_release(rm, db_session)
    _deny_analysts_by_role(policies, db_session, aud)
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert e.value.status_code == 409 and "prohibition_inexact" in str(e.value)
    assert grants.calls == [] and rm.ledger(db_session, "uc") == []


def test_revocation_only_release_still_ships_when_the_fresh_compile_has_errors(db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    sales = _active_policy(policies, db_session, SALES)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    policies.change_status(db_session, KIND_POLICY, sales.id, "deprecated", AUTHOR)
    r = rm.create_release(db_session, "uc", AUTHOR)
    rm.change_status(db_session, r.id, "under_review", AUTHOR)
    assert r.changes["add"] == [] and r.changes["remove"]
    _active_policy(policies, db_session, {
        "permission": [{"target": "uc:hr", "action": "read", "assignee": "group:all"}],
        "prohibition": [{"target": "uc:hr.salaries", "action": "read", "assignee": "group:all"}]}, name="Bad")
    assert rm.change_status(db_session, r.id, "approved", APPROVER).status == "approved"
    grants = FakeGrants()
    r = rm.deliver(db_session, r.id, ADMIN, Delivery([DeliveryMode.DIRECT], grants))
    assert r.status == "applied" and grants.calls and {c[0] for c in grants.calls} == {"revoke"}
    assert rm.ledger(db_session, "uc") == []


# ------------------------------------------------------------ a Direct dry run applies nothing

class DryRunDelivery(Delivery):
    def __init__(self, grants):
        super().__init__([DeliveryMode.DIRECT], grants)
        self._settings = SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=True)


def test_direct_dry_run_keeps_the_release_approved_and_the_ledger_untouched(policies, rm, db_session: Session):
    _active_policy(policies, db_session, SALES)
    grants = FakeGrants()
    r = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, DryRunDelivery(grants))
    assert grants.calls and r.status == "approved" and r.applied_at is None
    assert rm.ledger(db_session, "uc") == []
    assert r.delivery_results[-1]["results"][0]["details"]["dry_run"] is True
    notes = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == r.id)]
    assert any("dry run" in n.lower() for n in notes)
    with pytest.raises(AccessPolicyError) as e:
        rm.confirm_applied(db_session, r.id, ADMIN)
    assert e.value.status_code == 409 and rm.ledger(db_session, "uc") == []


def test_dry_run_revoke_expired_neither_revokes_nor_stacks_and_a_real_run_still_revokes(policies, rm, db_session: Session):
    _active_policy(policies, db_session, {"permission": [{
        "target": "uc:main.sales", "action": "read", "assignee": "user:temp@example.com",
        "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]})
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    later = datetime(2099, 1, 2, tzinfo=timezone.utc)
    before = rm.ledger(db_session, "uc")
    rev = rm.revoke_expired(db_session, "uc", "system", DryRunDelivery(FakeGrants()), now=later)
    assert rev.status == "approved" and rm.ledger(db_session, "uc") == before
    again = rm.revoke_expired(db_session, "uc", "system", DryRunDelivery(FakeGrants()), now=later)
    assert again.id == rev.id and rm.ledger(db_session, "uc") == before
    grants = FakeGrants()
    rev = rm.revoke_expired(db_session, "uc", "system", Delivery([DeliveryMode.DIRECT], grants), now=later)
    assert rev.id == again.id and rev.status == "applied" and rm.ledger(db_session, "uc") == []


# ------------------------------------------------------------ the agent tools return JSON-safe payloads

def test_list_access_grants_tool_output_survives_json_dumps(policies, rm, db_session: Session):
    sales = _active_policy(policies, db_session, SALES)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    ctx = ToolContext(db=db_session, settings=MagicMock())
    out = asyncio.run(ListAccessGrantsTool().execute(ctx, target="uc"))
    assert out.success and out.data["count"] == 3
    body = json.loads(json.dumps(out.data))
    assert all(isinstance(g["granted_at"], str) and g["revoked_at"] is None for g in body["grants"])
    policies.change_status(db_session, KIND_POLICY, sales.id, "deprecated", AUTHOR)
    rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN, Delivery([DeliveryMode.DIRECT], FakeGrants()))
    revoked = asyncio.run(ListAccessGrantsTool().execute(ctx, target="uc", status="revoked"))
    assert revoked.success and revoked.data["count"] >= 1
    body = json.loads(json.dumps(revoked.data))
    assert all(isinstance(g["revoked_at"], str) for g in body["grants"])


def test_sync_all_writes_only_the_releases_an_indirect_delivery_wrote(policies, rm, db_session: Session):
    """Git Sync All (#258) needs a fetcher for every file model. For releases it is the ones an Indirect delivery wrote:
    a release only approved, or shipped Direct only, must never reach the CI that applies the repository."""
    from src.file_models import FileModelRegistry
    from src.file_models.access_policies import AccessPolicyReleaseFileModel

    fetch = FileModelRegistry.get_fetcher(AccessPolicyReleaseFileModel.ENTITY_TYPE)
    assert fetch is not None
    _active_policy(policies, db_session, SALES)
    assert fetch(db_session) == []
    written = rm.deliver(db_session, _approved_release(rm, db_session).id, ADMIN,
                         Delivery([DeliveryMode.INDIRECT], git=FakeGit()))
    _approved_release(rm, db_session)  # approved, never delivered
    assert [r.id for r in fetch(db_session)] == [written.id]
    # A discarded or superseded release leaves Git (its file goes as an orphan): a CI that applies the repository
    # must not apply it again (#1085 review).
    for status in ("discarded", "superseded"):
        written.status = status
        db_session.flush()
        assert fetch(db_session) == []
    written.status = "applied"
    db_session.flush()
    assert [r.id for r in fetch(db_session)] == [written.id]
