"""DB-backed tests for UC ABAC policies in releases: live diff reporting for ABAC rows."""
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from src.common.config import get_settings
from src.controller.access_policies_manager import KIND_POLICY, AccessPoliciesManager
from src.controller import access_policy_releases_manager as arm
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.controller.delivery_service import DeliveryMode, DeliveryService
from src.models.access_policies import AccessPolicyCreate

AUTHOR = "author@example.com"
APPROVER = "approver@example.com"
ADMIN = "admin@example.com"
EU_ROW_FILTER = {"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:eu_analysts",
                                 "constraint": [{"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"}]}]}


class AbacGrants:
    """Fake grant manager: grants and ABAC policies succeed; live grant reads come from ``live``."""

    def __init__(self, live=None):
        self.calls = []
        self.live = live or {}

    def apply_grant(self, data, dry_run=False):
        self.calls.append(("grant", data["securable_name"]))
        return {"success": True}

    def apply_revoke(self, data, dry_run=False):
        self.calls.append(("revoke", data["securable_name"]))
        return {"success": True}

    def apply_abac_policy(self, spec, dry_run=False):
        self.calls.append(("abac_create", spec["name"]))
        return {"success": True}

    def drop_abac_policy(self, ref, dry_run=False):
        self.calls.append(("abac_drop", ref["name"]))
        return {"success": True}

    def get_grants(self, securable_type, securable_name):
        return {"success": True, "grants": self.live.get((securable_type, securable_name), [])}


class Delivery(DeliveryService):
    def __init__(self, grants):
        super().__init__(settings=SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=False), grant_manager=grants)

    def get_active_modes(self):
        return [DeliveryMode.DIRECT]


@pytest.fixture
def policies():
    return AccessPoliciesManager(attribute_sources=[])


@pytest.fixture
def rm(policies):
    return PolicyReleaseManager(policies)


@pytest.fixture
def abac_on(monkeypatch):
    """Row filters enabled; the tag check says the table has the spatial column."""
    import src.controller.access_policy_releases_manager as arm
    st = get_settings()
    monkeypatch.setattr(st, "ACCESS_POLICIES_ABAC_ROW_FILTER_FUNCTION", "gov.abac.region_eq", raising=False)
    monkeypatch.setattr(arm, "column_tag_checker", lambda settings: (lambda table, tag: True))


def _active(policies, db, rules, name="EU read"):
    p = policies.create(db, KIND_POLICY, AccessPolicyCreate(name=name, rules=rules), AUTHOR)
    policies.change_status(db, KIND_POLICY, p.id, "under_review", AUTHOR)
    policies.change_status(db, KIND_POLICY, p.id, "approved", APPROVER)
    return policies.change_status(db, KIND_POLICY, p.id, "active", APPROVER)


def _approved(rm, db):
    r = rm.create_release(db, "uc", AUTHOR)
    rm.change_status(db, r.id, "under_review", AUTHOR)
    return rm.change_status(db, r.id, "approved", APPROVER)


def test_live_diff_leaves_abac_policies_out_of_the_comparison(policies, rm, db_session: Session, abac_on):
    _active(policies, db_session, EU_ROW_FILTER)
    r = rm.create_release(db_session, "uc", AUTHOR)
    assert any(g["securable_type"] == "abac_policy" for g in r.plan["grants"])  # the row filter is in the release
    seen = []

    def get_grants(stype, sname):
        seen.append((stype, sname))
        return {"success": True, "grants": []}

    report = rm.live_diff(db_session, r.id, get_grants)
    assert all(t != "abac_policy" and not n.startswith("TABLE:") for t, n in seen)  # policies are never read
    assert report["securables_checked"] == 3  # main, main.sales, main.sales.orders
    assert {m["privilege"] for m in report["missing"]} == {"USE_CATALOG", "USE_SCHEMA", "SELECT"}
    assert all(m["securable_type"] != "abac_policy" for m in report["missing"] + report["unmanaged"] + report["stale"])
    assert report["in_sync"] is False and report["errors"] == []


def test_delivered_abac_policy_is_not_reported_as_drift(policies, rm, db_session: Session, abac_on):
    _active(policies, db_session, EU_ROW_FILTER)
    grants = AbacGrants()
    r = rm.deliver(db_session, _approved(rm, db_session).id, ADMIN, Delivery(grants))
    assert r.status == "applied" and any(c[0] == "abac_create" for c in grants.calls)
    abac_rows = [x for x in rm.ledger(db_session, "uc") if x["securable_type"] == "abac_policy"]
    assert len(abac_rows) == 1  # tracked in the ledger, as a policy

    # Live grants exactly as the release wants them: the tracked policy must not show up as unmanaged or stale.
    live = {("catalog", "main"): [{"principal": "eu_analysts", "privileges": ["USE_CATALOG"]}],
            ("schema", "main.sales"): [{"principal": "eu_analysts", "privileges": ["USE_SCHEMA"]}],
            ("table", "main.sales.orders"): [{"principal": "eu_analysts", "privileges": ["SELECT"]}]}
    nxt = rm.create_release(db_session, "uc", AUTHOR)
    report = rm.live_diff(db_session, nxt.id, AbacGrants(live).get_grants)
    assert report["missing"] == [] and report["unmanaged"] == [] and report["stale"] == []
    # The grants match; the ABAC policies themselves aren't visible in live grants, so the report is partial (no drift).
    assert report["partial"] is True and report["in_sync"] is False


def test_live_diff_is_never_in_sync_when_reads_failed(policies, rm, db_session):
    """A diff that read nothing (every get_grants failed) reported in_sync: True. It's partial, not in sync."""
    from src.tests.integration.test_access_policy_releases import SALES, _active_policy
    _active_policy(policies, db_session, SALES)
    r = rm.create_release(db_session, "uc", "author@example.com")
    report = rm.live_diff(db_session, r.id, lambda t, n: {"success": False, "error": "PERMISSION_DENIED"})
    assert report["securables_checked"] == 0 and report["errors"]
    assert report["partial"] is True and report["in_sync"] is False


def test_live_diff_of_a_release_with_abac_policies_is_partial(policies, rm, db_session, monkeypatch):
    """Isaac review: ABAC policies aren't visible in live grants, so a release with them was 'in sync' unchecked."""
    from src.tests.integration.test_access_policy_releases import _active_policy
    from src.common.odrl_compiler import AbacConfig
    monkeypatch.setattr(arm, "abac_config", lambda: AbacConfig(mask_function="gov.abac.mask"))
    _active_policy(policies, db_session, {"prohibition": [{"target": "uc:main.sales", "action": "read",
        "assignee": "group:contractors", "constraint": [{"leftOperand": "ontos:columnTag", "operator": "eq",
                                                          "rightOperand": "pii=ssn"}]}]})
    r = rm.create_release(db_session, "uc", "author@example.com")
    report = rm.live_diff(db_session, r.id, lambda t, n: {"success": True, "grants": []})
    assert report["abac_unchecked"] >= 1 and report["partial"] is True and report["in_sync"] is False
