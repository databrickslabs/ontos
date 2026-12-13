"""Access Grants → ODRL Agreements → compiled grants / agreement-scoped releases (Phase 3)."""
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from src.common import odrl
from src.controller import access_agreements
from src.controller.access_agreements import AgreementService, entity_targets
from src.controller.access_grants_manager import AccessGrantsManager
from src.controller.access_policies_manager import AccessPoliciesManager
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.controller.delivery_service import DeliveryMode, DeliveryService
from src.db_models.access_grants import AccessGrantRequestDb
from src.db_models.access_policies import AccessPolicyDb
from src.db_models.data_products import DataProductDb, OutputPortDb
from src.models.access_grants import AccessGrantHandlePayload

ADMIN = "admin@example.com"
REQUESTER = "Ana@Example.com"


class FakeGrants:
    def __init__(self):
        self.calls = []

    def apply_grant(self, data, dry_run=False):
        self.calls.append(("grant", data["principal"], data["securable_name"], tuple(data["privileges"])))
        return {"success": True}

    def apply_revoke(self, data, dry_run=False):
        self.calls.append(("revoke", data["principal"], data["securable_name"], tuple(data["privileges"])))
        return {"success": True}


def _delivery(grants):
    svc = DeliveryService(settings=SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=False), grant_manager=grants)
    svc.get_active_modes = lambda: [DeliveryMode.DIRECT]
    return svc


@pytest.fixture
def product(db_session: Session):
    dp = DataProductDb(id=str(uuid.uuid4()), name="Sales", version="1.0.0", status="active",
                       )
    db_session.add(dp)
    db_session.flush()
    for name, ident, status in (("orders", "main.sales.orders", "active"), ("old", "main.sales.old", "deprecated"),
                                ("none", None, "active")):
        db_session.add(OutputPortDb(product_id=dp.id, name=name, version="1.0.0", asset_type="table",
                                    asset_identifier=ident, status=status))
    db_session.flush()
    return dp


def _approve(db, product, duration=30):
    req = AccessGrantRequestDb(requester_email=REQUESTER, entity_type="data_product", entity_id=product.id,
                               entity_name=product.name, requested_duration_days=duration, permission_level="READ",
                               status="pending")
    db.add(req)
    db.flush()
    return AccessGrantsManager().handle_request(db, ADMIN, AccessGrantHandlePayload(request_id=req.id, approved=True))


def test_entity_targets_use_active_output_ports(product, db_session: Session):
    assert entity_targets(db_session, "data_product", product.id) == ["uc:main.sales.orders"]
    assert entity_targets(db_session, "data_contract", "x") == []


def test_approved_grant_becomes_active_agreement_that_compiles_with_expiry(product, db_session: Session):
    _, grant = _approve(db_session, product)
    agreement = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()
    assert agreement.policy_type == "Agreement" and agreement.status == "active"
    assert (agreement.submitted_by, agreement.approved_by) == (REQUESTER, ADMIN)
    rule = agreement.body["permission"][0]
    assert rule["assignee"] == f"user:{REQUESTER}" and rule["assigner"] == f"user:{ADMIN}" and rule["action"] == "read"

    compiled = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[])).compile(db_session, "uc")
    select = [g for g in compiled["plan"]["grants"] if g["privilege"] == "SELECT"]
    assert [(g["principal"], g["securable_name"]) for g in select] == [("ana@example.com", "main.sales.orders")]
    assert select[0]["expires_at"].startswith(grant.expires_at.date().isoformat())


def test_revoking_the_grant_retires_the_agreement(product, db_session: Session, monkeypatch):
    from src.db_models.access_grants import AccessGrantDb
    # SQLite returns naive datetimes; the response's days_until_expiry would fail on them (Postgres is aware).
    monkeypatch.setattr(AccessGrantDb, "days_until_expiry", property(lambda self: None))
    _, grant = _approve(db_session, product)
    AccessGrantsManager().revoke_grant(db_session, grant.id, ADMIN, "no longer needed")
    agreement = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()
    assert agreement.status == "retired"


def test_agreement_scoped_release_ships_only_its_grants_and_revokes_them(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    _, grant = _approve(db_session, product)
    # An unrelated, unreleased active policy must not ride along.
    other = AccessPolicyDb(name="Other", status="active", policy_type="Set", conflict="prohibit", body=policies._normalize_rules(
        "Set", "prohibit", [], {"permission": [{"target": "uc:hr", "action": "read", "assignee": "group:hr"}]}))
    db_session.add(other)
    db_session.flush()
    agreement = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()
    grants = FakeGrants()
    release = AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(grants))
    assert release.release_kind == "agreement" and release.status == "applied"
    assert {c[2] for c in grants.calls} == {"main", "main.sales", "main.sales.orders"}

    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    grants.calls.clear()
    rev = AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(grants), revoke=True)
    assert rev.status == "applied" and grants.calls == [("revoke", "ana@example.com", "main.sales.orders", ("SELECT",))]


def test_auto_deliver_is_opt_in(product, db_session: Session, monkeypatch):
    called = []
    monkeypatch.setattr(AgreementService, "prepare_release", lambda *a, **k: called.append(1))
    access_agreements.auto_deliver(db_session, [object()], ADMIN, revoke=False)
    assert called == []
    from src.common.config import get_settings
    assert get_settings().ACCESS_AGREEMENTS_AUTO_REVOKE is True  # revocation ships by default


def test_agreement_failure_never_blocks_approval(product, db_session: Session, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(AgreementService, "create_for_grant", boom)
    request, grant = _approve(db_session, product)
    assert grant is not None and request.status.lower() == "approved"



# ------------------------------------------------------------ /review findings (P3a)

def _agreement(db, grant):
    return db.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).order_by(
        AccessPolicyDb.created_at).all()[-1]


def test_permission_levels_are_cumulative(product, db_session: Session):
    req = AccessGrantRequestDb(requester_email=REQUESTER, entity_type="data_product", entity_id=product.id,
                               entity_name=product.name, requested_duration_days=30, permission_level="WRITE",
                               status="pending")
    db_session.add(req)
    db_session.flush()
    _, grant = AccessGrantsManager().handle_request(db_session, ADMIN, AccessGrantHandlePayload(request_id=req.id, approved=True))
    assert sorted(r["action"] for r in _agreement(db_session, grant).body["permission"]) == ["modify", "read"]


def test_targets_are_strict_about_uc_names(product, db_session: Session):
    db_session.add(OutputPortDb(product_id=product.id, name="topic", version="1.0.0", asset_type="kafka_topic",
                                asset_identifier="a.b.c", status="active"))
    db_session.add(OutputPortDb(product_id=product.id, name="flat", version="1.0.0", asset_type="table",
                                asset_identifier="sales", status="active"))
    db_session.flush()
    assert entity_targets(db_session, "data_product", product.id) == ["uc:main.sales.orders"]
    assert entity_targets(db_session, "asset", str(uuid.uuid4())) == []
    assert entity_targets(db_session, "schema", "main.sales") == ["uc:main.sales"]
    assert entity_targets(db_session, "catalog", "main.sales") == []


def test_renewal_ships_the_later_expiry(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    _, first = _approve(db_session, product, duration=10)
    AgreementService(policies).deliver(db_session, [_agreement(db_session, first)], ADMIN, _delivery(FakeGrants()))
    _, second = _approve(db_session, product, duration=60)
    release = AgreementService(policies).deliver(db_session, [_agreement(db_session, second)], ADMIN, _delivery(FakeGrants()))
    assert release is not None and release.changes["update"]
    rm = PolicyReleaseManager(policies)
    select = [x for x in rm.ledger(db_session, "uc") if x["privilege"] == "SELECT"][0]
    assert select["expires_at"].startswith(second.expires_at.date().isoformat())


def test_new_agreement_version_stays_linked_to_its_grant(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    _, grant = _approve(db_session, product)
    v2 = policies.create_new_version(db_session, "policy", _agreement(db_session, grant).id, "1.1.0", None, ADMIN)
    assert v2.access_grant_id == str(grant.id)
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    assert {a.status for a in AgreementService(policies).for_grant(db_session, grant.id)} == {"retired"}


def test_agreement_release_neither_supersedes_nor_breaks_a_reviewed_policy_release(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    other = AccessPolicyDb(name="HR", status="active", policy_type="Set", conflict="prohibit", body=policies._normalize_rules(
        "Set", "prohibit", [], {"permission": [{"target": "uc:hr.people.t", "action": "read", "assignee": "group:hr"}]}))
    db_session.add(other)
    db_session.flush()
    _, grant = _approve(db_session, product)
    reviewed = rm.create_release(db_session, "uc", "steward@example.com")  # includes the Agreement's grants too
    rm.change_status(db_session, reviewed.id, "under_review", "steward@example.com")
    rm.change_status(db_session, reviewed.id, "approved", "approver@example.com")
    AgreementService(policies).deliver(db_session, [_agreement(db_session, grant)], ADMIN, _delivery(FakeGrants()))
    db_session.refresh(reviewed)
    assert reviewed.status == "approved"
    grants = FakeGrants()
    out = rm.deliver(db_session, reviewed.id, ADMIN, _delivery(grants))  # re-based: only the HR grants remain
    assert out.status == "applied" and {c[1] for c in grants.calls} == {"hr"}


def test_scoped_release_does_not_refresh_unrelated_ledger_rows(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    hr = AccessPolicyDb(name="HR", status="active", policy_type="Set", conflict="prohibit", body=policies._normalize_rules(
        "Set", "prohibit", [], {"permission": [{"target": "uc:hr.people.t", "action": "read", "assignee": "group:hr"}]}))
    db_session.add(hr)
    db_session.flush()
    r = rm.create_release(db_session, "uc", "steward@example.com")
    rm.change_status(db_session, r.id, "under_review", "steward@example.com")
    rm.change_status(db_session, r.id, "approved", "approver@example.com")
    rm.deliver(db_session, r.id, ADMIN, _delivery(FakeGrants()))
    # Unreleased edit: the HR policy now expires.
    hr.body = policies._normalize_rules("Set", "prohibit", [], {"permission": [{
        "target": "uc:hr.people.t", "action": "read", "assignee": "group:hr",
        "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01T00:00:00Z"}]}]})
    db_session.flush()
    _, grant = _approve(db_session, product)
    AgreementService(policies).deliver(db_session, [_agreement(db_session, grant)], ADMIN, _delivery(FakeGrants()))
    assert {x["expires_at"] for x in rm.ledger(db_session, "uc", principal="hr")} == {None}


def test_revoke_expired_skips_grants_pending_in_an_agreement_revocation(product, db_session: Session):
    from datetime import datetime, timezone

    from src.controller.access_policy_releases_manager import R_DELIVERED
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, grant = _approve(db_session, product, duration=1)
    agreement = _agreement(db_session, grant)
    AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(FakeGrants()))
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "expired")
    pending = AgreementService(policies).prepare_release(db_session, [agreement], ADMIN, revoke=True)
    pending.status = R_DELIVERED
    db_session.flush()
    later = datetime(2099, 1, 1, tzinfo=timezone.utc)
    assert rm.revoke_expired(db_session, "uc", "system", _delivery(FakeGrants()), now=later).id == pending.id


def test_failed_auto_delivery_keeps_the_release_as_failed(product, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    _, grant = _approve(db_session, product)
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: _delivery(FakeGrants()))
    monkeypatch.setattr(PolicyReleaseManager, "deliver", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ledger flush")))
    # The fixture's outer transaction makes commit non-durable; emulate a real commit + rollback.
    monkeypatch.setattr(db_session, "rollback", db_session.expire_all)
    access_agreements.auto_deliver(db_session, [_agreement(db_session, grant)], ADMIN, revoke=False)
    from src.db_models.access_policies import AccessPolicyReleaseDb
    rows = db_session.query(AccessPolicyReleaseDb).filter(AccessPolicyReleaseDb.release_kind == "agreement").all()
    assert [r.status for r in rows] == ["failed"]


# ------------------------------------------------------------ review fixes (C11, C7, C8, self-approval, expiry shrink, retry)

def _timeline(db, entity_id):
    from src.db_models.comments import CommentDb
    return [c.comment for c in db.query(CommentDb).filter(CommentDb.entity_id == str(entity_id)).all()]


def test_revocation_of_an_unresolvable_agreement_is_noted_not_silently_skipped(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    collection = AccessPolicyDb(name="Collection Agreement", status="retired", policy_type="Agreement", conflict="perm",
                                inherit_from=[], body=policies._normalize_rules("Agreement", "perm", [], {"permission": [{
                                    "target": odrl.ASSET_COLLECTION_IRI_PREFIX + "orders", "action": "read",
                                    "assignee": f"user:{REQUESTER}"}]}))
    db_session.add(collection)
    db_session.flush()
    assert AgreementService(policies).prepare_release(db_session, [collection], ADMIN, revoke=True) is None
    assert any("could not be resolved" in m for m in _timeline(db_session, collection.id))


def test_revocation_ships_a_grant_whose_agreement_moved_to_a_collection_target(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(FakeGrants()))
    # A later version targets an unresolvable collection; the grant it delivered must still be revoked
    agreement.body = policies._normalize_rules("Agreement", "perm", [], {"permission": [{
        "target": odrl.ASSET_COLLECTION_IRI_PREFIX + "orders", "action": "read", "assignee": f"user:{REQUESTER}"}]})
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    grants = FakeGrants()
    rev = AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(grants), revoke=True)
    assert rev is not None and ("revoke", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls


def test_naive_expiry_becomes_an_aware_utc_value(product, db_session: Session):
    import re
    from datetime import datetime
    grant = SimpleNamespace(id=uuid.uuid4(), grantee_email=REQUESTER, entity_type="data_product", entity_id=product.id,
                            entity_name=product.name, permission_level="READ", expires_at=datetime(2099, 1, 2, 3, 4, 5))
    row = AgreementService(AccessPoliciesManager(attribute_sources=[])).create_for_grant(
        db_session, grant, requested_by=REQUESTER, approved_by=ADMIN)
    right = row.body["permission"][0]["constraint"][0]["rightOperand"]
    assert right == "2099-01-02T03:04:05Z"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z", right)


def test_self_approved_grant_is_recorded_but_not_delivered_automatically(product, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    from src.db_models.access_policies import AccessPolicyReleaseDb
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    grants = FakeGrants()
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: _delivery(grants))
    req = AccessGrantRequestDb(requester_email=ADMIN, entity_type="data_product", entity_id=product.id,
                               entity_name=product.name, requested_duration_days=30, permission_level="READ", status="pending")
    db_session.add(req)
    db_session.flush()
    AccessGrantsManager().decide_request(db_session, ADMIN, AccessGrantHandlePayload(request_id=req.id, approved=True),
                                         admin=True)
    agreement = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id.isnot(None)).one()
    assert agreement.status == "active" and agreement.submitted_by == agreement.approved_by == ADMIN
    assert db_session.query(AccessPolicyReleaseDb).filter(AccessPolicyReleaseDb.release_kind == "agreement").count() == 0
    assert grants.calls == []
    assert any("ships with the next reviewed policy release" in m for m in _timeline(db_session, agreement.id))
    # The next reviewed policy release carries it
    rel = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[])).create_release(db_session, "uc", ADMIN)
    assert any(g["principal"] == "admin@example.com" for g in rel.changes["add"])


def test_agreement_delivery_runs_off_the_request_path(product, db_session: Session, monkeypatch):
    sent, inline = [], []
    monkeypatch.setattr(access_agreements, "_inline_delivery", False)
    monkeypatch.setattr(access_agreements, "_deliver_in_background", lambda ids, user, revoke: sent.append((ids, revoke)))
    monkeypatch.setattr(access_agreements, "auto_deliver", lambda *a, **k: inline.append(1))
    _, grant = _approve(db_session, product)
    sent.clear()
    access_agreements.deliver_after_commit(db_session, [_agreement(db_session, grant)], ADMIN, revoke=False)
    assert sent == [([_agreement(db_session, grant).id], False)] and inline == []


def test_background_delivery_never_raises(monkeypatch):
    from src.common import database

    def no_factory():
        raise RuntimeError("no session factory")
    monkeypatch.setattr(database, "get_session_factory", no_factory)
    assert access_agreements._deliver_in_background(["x"], ADMIN, False) is None


def test_auto_deliver_never_raises_when_no_delivery_mode_bookkeeping_fails(product, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    _, grant = _approve(db_session, product)
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: None)
    monkeypatch.setattr(db_session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit down")))
    access_agreements.auto_deliver(db_session, [_agreement(db_session, grant)], ADMIN, revoke=False)


def test_revocation_shrinks_the_expiry_another_source_still_wants(product, db_session: Session):
    from datetime import datetime, timedelta, timezone
    policies = AccessPoliciesManager(attribute_sources=[])
    soon = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    later = (datetime.now(timezone.utc) + timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _, grant = _approve(db_session, product, duration=60)  # the Agreement keeps the grant until day 60
    other = AccessPolicyDb(name="Short read", status="active", policy_type="Set", conflict="prohibit", body=policies._normalize_rules(
        "Set", "prohibit", [], {"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{REQUESTER}",
                                               "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": soon}]}]}))
    db_session.add(other)
    db_session.flush()
    rm = PolicyReleaseManager(policies)
    agreement = _agreement(db_session, grant)
    AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(FakeGrants()))
    select = [x for x in rm.ledger(db_session, "uc") if x["privilege"] == "SELECT"][0]
    assert select["expires_at"].startswith(later[:10])  # the Agreement's expiry wins while it is in force
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    rev = AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(FakeGrants()), revoke=True)
    assert rev is not None and rev.changes["update"]
    select = [x for x in rm.ledger(db_session, "uc") if x["privilege"] == "SELECT"][0]
    assert select["expires_at"] == soon


def test_failed_update_only_agreement_revocation_is_retried_by_the_sweep(product, db_session: Session):
    from src.controller.access_policy_releases_manager import R_FAILED, KIND_AGREEMENT
    from src.db_models.access_policies import AccessPolicyReleaseDb
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    failed = AccessPolicyReleaseDb(
        target="uc", release_kind=KIND_AGREEMENT, status=R_FAILED, notes="Revocation of x", plan={}, issues=[],
        changes={"add": [], "remove": [], "untrack": [], "update": [{"principal": "ana@example.com", "securable_type": "table",
                                                                       "securable_name": "main.sales.orders",
                                                                       "privilege": "SELECT", "expires_at": None,
                                                                       "implied": False, "sources": [], "preexisting": False}]},
        source_policies=[], ledger_fingerprint="")
    rm._insert(db_session, failed)
    out = rm.revoke_expired(db_session, "uc", "system", _delivery(FakeGrants()))
    assert out is not None and out.id == failed.id
    assert len(failed.delivery_results or []) == 1
