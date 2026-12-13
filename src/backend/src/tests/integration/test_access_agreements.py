"""Access Grants → ODRL Agreements → compiled grants / agreement-scoped releases (Phase 3)."""
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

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


@pytest.mark.parametrize("status", ["draft", "proposed", None, ""])
def test_ports_that_are_not_live_are_not_grant_targets(product, db_session: Session, status):
    """#1193 decision (fail closed): only active / published ports get grants."""
    db_session.add(OutputPortDb(product_id=product.id, name="next", version="1.0.0", asset_type="table",
                                asset_identifier="main.sales.next", status=status))
    db_session.add(OutputPortDb(product_id=product.id, name="pub", version="1.0.0", asset_type="table",
                                asset_identifier="main.sales.pub", status="Published"))
    db_session.flush()
    assert entity_targets(db_session, "data_product", product.id) == ["uc:main.sales.orders", "uc:main.sales.pub"]


def test_a_draft_port_is_picked_up_when_it_is_published(db_session: Session):
    """A product with only a draft port: the grant's Agreement has no UC target and grants nothing. Once the
    port is published, re-sourcing extends the Agreement (same actions, assignee and expiry) and it compiles."""
    dp = DataProductDb(id=str(uuid.uuid4()), name="Launch", version="1.0.0", status="active")
    db_session.add(dp)
    db_session.flush()
    port = OutputPortDb(product_id=dp.id, name="orders", version="1.0.0", asset_type="table",
                        asset_identifier="main.launch.orders", status="draft")
    db_session.add(port)
    db_session.flush()
    _, grant = _approve(db_session, dp)
    agreement = _agreement(db_session, grant)
    assert [p["target"] for p in agreement.body["permission"]] == [f"urn:ontos:data_product:{dp.id}"]
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)

    def selects():
        return [g for g in rm.compile(db_session, "uc")["plan"]["grants"]
                if g["privilege"] == "SELECT" and g["securable_name"] == "main.launch.orders"]
    assert selects() == []
    assert access_agreements.on_product_ports_changed(db_session, dp.id, ADMIN) == []  # still a draft

    port.status = "active"
    db_session.flush()
    [extended] = access_agreements.on_product_ports_changed(db_session, dp.id, ADMIN)
    assert extended.id == agreement.id
    [perm] = agreement.body["permission"]
    assert perm["target"] == "uc:main.launch.orders" and perm["assignee"] == f"user:{grant.grantee_email}"
    assert perm["constraint"][0]["leftOperand"] == "dateTime"
    [g] = selects()
    assert g["principal"].lower() == REQUESTER.lower() and g["expires_at"][:10] == grant.expires_at.date().isoformat()
    assert access_agreements.on_product_ports_changed(db_session, dp.id, ADMIN) == []  # idempotent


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
    monkeypatch.setattr(AgreementService, "prepare_releases", lambda *a, **k: called.append(1))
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


def test_a_failed_agreement_revocation_is_retried_by_the_sweep(product, db_session: Session):
    """#1193 review: a failed agreement revocation was never retried, and the sweep skipped its grants.
    It's retried even when nothing has expired (the grant was revoked early)."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(FakeGrants()))
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")

    class Refuses(FakeGrants):
        def apply_revoke(self, data, dry_run=False):
            super().apply_revoke(data, dry_run)
            return {"success": False, "error": "PERMISSION_DENIED"}

    failed = AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(Refuses()), revoke=True)
    assert failed.status == "failed"
    assert any(x["securable_name"] == "main.sales.orders" for x in rm.ledger(db_session, "uc"))
    retried = rm.revoke_expired(db_session, "uc", "system", _delivery(FakeGrants()))
    assert retried.id == failed.id and retried.status == "applied"
    assert not any(x["securable_name"] == "main.sales.orders" for x in rm.ledger(db_session, "uc"))


def test_a_requester_never_approves_their_own_grant_without_a_waiver_on_record(product, db_session: Session):
    """#1193 review (#1776 rule): ana requests MANAGE and approves it herself. Refused unless she is an Ontos Admin;
    the admin waiver is recorded on the Agreement's timeline."""
    from src.controller.access_grants_manager import OwnAccessRequestError
    from src.db_models.comments import CommentDb
    req = AccessGrantRequestDb(requester_email=REQUESTER, entity_type="catalog", entity_id="main",
                               entity_name="main", requested_duration_days=30, permission_level="MANAGE", status="pending")
    db_session.add(req)
    db_session.flush()
    payload = AccessGrantHandlePayload(request_id=req.id, approved=True)
    with pytest.raises(OwnAccessRequestError):
        AccessGrantsManager().handle_request(db_session, REQUESTER.lower(), payload)
    assert db_session.query(AccessPolicyDb).filter(AccessPolicyDb.policy_type == "Agreement").count() == 0
    _, grant = AccessGrantsManager().handle_request(db_session, REQUESTER.lower(), payload, admin=True)
    agreement = _agreement(db_session, grant)
    notes = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == agreement.id).all()]
    assert any("Separation of duties waived" in n for n in notes)


def test_revoking_one_of_two_overlapping_grants_hands_the_grant_to_the_other(product, db_session: Session):
    """#1193 review: grant A (product, 300 days) and B (table, 1 day) for ana. Revoking A shipped nothing and the
    ledger kept A's expiry and provenance, so B's expiry never revoked SELECT. Now the ledger moves to B."""
    from datetime import datetime, timedelta, timezone
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)
    _, a = _approve(db_session, product, duration=300)
    req = AccessGrantRequestDb(requester_email=REQUESTER, entity_type="table", entity_id="main.sales.orders",
                               entity_name="orders", requested_duration_days=1, permission_level="READ", status="pending")
    db_session.add(req)
    db_session.flush()
    _, b = AccessGrantsManager().handle_request(db_session, ADMIN, AccessGrantHandlePayload(request_id=req.id, approved=True))
    svc.deliver(db_session, [_agreement(db_session, a), _agreement(db_session, b)], ADMIN, _delivery(FakeGrants()))

    def select():
        return [x for x in rm.ledger(db_session, "uc") if x["securable_name"] == "main.sales.orders" and x["privilege"] == "SELECT"]
    assert select()[0]["expires_at"][:10] == a.expires_at.date().isoformat()

    agreement_a = _agreement(db_session, a)
    svc.retire_for_grant(db_session, a.id, ADMIN, "revoked")
    rel = svc.deliver(db_session, [agreement_a], ADMIN, _delivery(FakeGrants()), revoke=True)
    assert rel is not None and rel.status == "applied"
    row = select()[0]
    assert row["expires_at"][:10] == b.expires_at.date().isoformat()  # B's expiry now
    assert {x["policy_uid"] for x in row["sources"]} == {_agreement(db_session, b).uid}
    grants = FakeGrants()
    rm.revoke_expired(db_session, "uc", "system", _delivery(grants), now=datetime.now(timezone.utc) + timedelta(days=2))
    assert ("revoke", "Ana@Example.com".lower(), "main.sales.orders", ("SELECT",)) in [
        (c[0], c[1].lower(), c[2], c[3]) for c in grants.calls]
    assert select() == []


def test_a_failed_provisioning_is_discarded_when_the_grant_ends(product, db_session: Session):
    """#1193 review (Direct): provisioning failed on SELECT, the grant was revoked, and re-delivering the failed
    release granted USE + SELECT for a retired Agreement."""
    from src.controller.access_policies_manager import AccessPolicyError
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)

    class FailsSelect(FakeGrants):
        def apply_grant(self, data, dry_run=False):
            super().apply_grant(data, dry_run)
            return {"success": "SELECT" not in data["privileges"]}

    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    failed = svc.deliver(db_session, [agreement], ADMIN, _delivery(FailsSelect()))
    assert failed.status == "failed"
    svc.retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    assert rm.require(db_session, failed.id).status == "discarded"
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError):
        rm.deliver(db_session, failed.id, ADMIN, _delivery(grants))
    failed.status = "failed"  # even if it were still open: an ended Agreement is never provisioned
    db_session.flush()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, failed.id, ADMIN, _delivery(grants))
    assert e.value.code == "agreement_not_active" and grants.calls == []


def _timeline(db, entity_id):
    from src.db_models.comments import CommentDb
    return [c.comment for c in db.query(CommentDb).filter(CommentDb.entity_id == entity_id).all()]


def _admin_notes(db):
    from src.db_models.notifications import NotificationDb
    return db.query(NotificationDb).filter(NotificationDb.recipient == "Admin").all()


def test_a_delivery_that_failed_partway_leaves_a_cleanup_note_and_no_revoke(product, db_session: Session):
    """#1193 decision: provisioning raised part-way (nothing recorded, some GRANTs may be live), then the grant
    ended. The release is discarded, nothing is revoked automatically, and the Agreement's timeline lists the
    exact grants to check; the admins are notified."""
    from src.controller.access_policy_releases_manager import R_FAILED
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    [rel] = svc.prepare_releases(db_session, [agreement], ADMIN, delivery_service=_delivery(FakeGrants()))
    rel.status = R_FAILED  # what _deliver_one records when deliver raised
    db_session.flush()
    before = len(_admin_notes(db_session))

    svc.retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    assert rm.require(db_session, rel.id).status == "discarded"
    [note] = [c for c in _timeline(db_session, agreement.id) if c.startswith("Cleanup needed")]
    assert f"release #{rel.sequence}" in note
    assert "SELECT on table main.sales.orders to ana@example.com" in note
    assert "USE_CATALOG on catalog main to ana@example.com" in note
    notes = _admin_notes(db_session)
    assert len(notes) == before + 1 and notes[-1].link == f"/access-policies/policies/{agreement.id}"
    grants = FakeGrants()  # nothing tracked: the revocation has nothing to ship, so nothing is revoked
    assert svc.deliver(db_session, [agreement], ADMIN, _delivery(grants), revoke=True) is None
    assert grants.calls == []


def test_a_partial_direct_failure_flags_only_what_ontos_does_not_track(product, db_session: Session):
    """The grants that went through are in the ledger (revoked by the normal revocation); only the rest is
    listed for cleanup. A release that never went out (approved) needs no cleanup."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)

    class FailsSelect(FakeGrants):
        def apply_grant(self, data, dry_run=False):
            super().apply_grant(data, dry_run)
            return {"success": "SELECT" not in data["privileges"]}

    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    failed = svc.deliver(db_session, [agreement], ADMIN, _delivery(FailsSelect()))
    assert failed.status == "failed"
    svc.retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    [note] = [c for c in _timeline(db_session, agreement.id) if c.startswith("Cleanup needed")]
    assert "SELECT on table main.sales.orders" in note and "catalog main" not in note  # USE is tracked

    _, other = _approve(db_session, product)
    approved_only = _agreement(db_session, other)
    [rel] = svc.prepare_releases(db_session, [approved_only], ADMIN, delivery_service=_delivery(FakeGrants()))
    svc.retire_for_grant(db_session, other.id, ADMIN, "revoked")
    assert rm.require(db_session, rel.id).status == "discarded"
    assert not [c for c in _timeline(db_session, approved_only.id) if c.startswith("Cleanup needed")]


def test_a_runbook_confirmed_after_the_grant_ended_is_revoked(product, db_session: Session):
    """#1193 review (Manual / Indirect): confirming a provisioning runbook after the grant was revoked recorded
    active grants for a retired Agreement, and no revocation followed."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)
    # An empty repository, as FakeGit in test_access_policy_releases: the per-record Git
    # delivery (#255) lists and reads the files before it writes
    git = SimpleNamespace(is_cloned=True, save_yaml=lambda *a, **k: True,
                          list_files=lambda *a, **k: [], load_text=lambda *a, **k: None)
    indirect = DeliveryService(settings=SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=False), git_service=git)
    indirect.get_active_modes = lambda: [DeliveryMode.INDIRECT]
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    delivered = svc.deliver(db_session, [agreement], ADMIN, indirect)
    assert delivered.status == "delivered"
    svc.retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    assert svc.deliver(db_session, [agreement], ADMIN, indirect, revoke=True) is None  # nothing tracked yet
    rm.confirm_applied(db_session, delivered.id, ADMIN, "CI ran it")
    assert any(x["securable_name"] == "main.sales.orders" for x in rm.ledger(db_session, "uc"))
    grants = FakeGrants()
    out = rm.revoke_expired(db_session, "uc", "system", _delivery(grants))  # the queued revocation ships
    assert out is not None and out.status == "applied"
    assert not any(x["securable_name"] == "main.sales.orders" for x in rm.ledger(db_session, "uc"))


def test_an_agreement_release_ships_pending_masks_on_what_it_grants(product, db_session: Session, monkeypatch):
    """#1196 review: a Set policy masks pii for contractors on main.sales, not delivered yet. An Agreement for
    contractors on main.sales.orders shipped its grant auto-approved, and the mask waited for a policy release."""
    from src.common.odrl_compiler import AbacConfig
    from src.common import uc_policy_adapter as uc
    from src.controller import access_policy_releases_manager as arm
    from src.controller.access_policies_manager import KIND_POLICY
    from src.models.access_policies import AccessPolicyCreate
    monkeypatch.setattr(arm, "abac_config", lambda: AbacConfig(mask_function="gov.abac.mask"))
    policies = AccessPoliciesManager(attribute_sources=[])

    def active(name, policy_type, rules):
        row = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(name=name, policy_type=policy_type, rules=rules), ADMIN)
        for st, who in (("under_review", ADMIN), ("approved", "steward@example.com"), ("active", "steward@example.com")):
            policies.change_status(db_session, KIND_POLICY, row.id, st, who)
        return row
    active("Mask pii", "Set", {"prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": "group:contractors",
                                                "constraint": [{"leftOperand": "ontos:columnTag", "operator": "eq",
                                                                "rightOperand": "pii=ssn"}]}]})
    deal = active("Contractors deal", "Agreement", {"permission": [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": "group:contractors", "assigner": f"user:{ADMIN}"}]})
    rel = AgreementService(policies).prepare_release(db_session, [deal], ADMIN)
    kinds = {(g["securable_type"], g["privilege"]) for g in rel.changes["add"]}
    assert ("table", "SELECT") in kinds and (uc.ABAC_POLICY, "COLUMN_MASK") in kinds
    assert rel.changes["sql"][0].startswith("CREATE POLICY")  # the restriction goes first


def test_an_agreement_release_grants_a_volume_port_as_a_volume(db_session: Session):
    """#1193 review: the agreement compile had no object-kind resolver, so a volume port shipped GRANT SELECT ON TABLE."""
    dp = DataProductDb(id=str(uuid.uuid4()), name="Files", version="1.0.0", status="active")
    db_session.add(dp)
    db_session.flush()
    db_session.add(OutputPortDb(product_id=dp.id, name="raw", version="1.0.0", asset_type="volume",
                                asset_identifier="main.files.raw", status="active"))
    db_session.flush()
    _, grant = _approve(db_session, dp)
    rel = AgreementService(AccessPoliciesManager(attribute_sources=[])).prepare_release(db_session, [_agreement(db_session, grant)], ADMIN)
    raw = {(g["securable_type"], g["privilege"]) for g in rel.changes["add"] if g["securable_name"] == "main.files.raw"}
    assert raw == {("volume", "READ_VOLUME")}
    assert any("ON VOLUME" in line for line in rel.changes["sql"])


def test_the_expiry_batch_retires_agreements_and_ships_their_revocation(product, db_session: Session, monkeypatch):
    from datetime import datetime, timedelta, timezone
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    from src.db_models.access_grants import AccessGrantDb
    row = db_session.get(AccessGrantDb, grant.id)
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.flush()
    shipped = []
    monkeypatch.setattr(access_agreements, "auto_deliver",
                        lambda db, rows, user, revoke: shipped.append(([r.id for r in rows], user, revoke)))
    monkeypatch.setattr(db_session, "commit", db_session.flush)
    AccessGrantsManager().check_and_process_expirations(db_session)
    db_session.refresh(agreement)
    assert agreement.status == "retired"
    assert shipped == [([agreement.id], "system", True)]


def test_auto_delivery_ships_or_notes_that_no_delivery_mode_is_enabled(product, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    from src.db_models.comments import CommentDb
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    monkeypatch.setattr(db_session, "commit", db_session.flush)
    monkeypatch.setattr(db_session, "rollback", db_session.expire_all)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    none = _delivery(FakeGrants())
    none.get_active_modes = lambda: []
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: none)
    access_agreements.auto_deliver(db_session, [agreement], ADMIN, revoke=False)
    notes = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == agreement.id).all()]
    assert any("No Delivery Mode is enabled" in n for n in notes)
    grants = FakeGrants()
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: _delivery(grants))
    access_agreements.auto_deliver(db_session, [agreement], ADMIN, revoke=False)
    from src.db_models.access_policies import AccessPolicyReleaseDb
    rows = db_session.query(AccessPolicyReleaseDb).filter(AccessPolicyReleaseDb.release_kind == "agreement").all()
    assert [r.status for r in rows] == ["applied"] and any(c[0] == "grant" for c in grants.calls)


def test_publishing_a_port_through_a_product_update_extends_the_agreement(db_session: Session):
    """The update path (PUT /data-products/{id}, the tools) runs the re-source when ports are sent."""
    from unittest.mock import MagicMock, patch

    from src.controller.data_products_manager import DataProductsManager

    dp = DataProductDb(id=str(uuid.uuid4()), api_version="v1.0.0", kind="DataProduct", name="Launch",
                       version="1.0.0", status="draft", draft_owner_id=ADMIN)
    db_session.add(dp)
    db_session.flush()
    port = OutputPortDb(product_id=dp.id, name="orders", version="1.0.0", asset_type="table",
                        asset_identifier="main.launch.orders", status="draft")
    db_session.add(port)
    db_session.flush()
    _, grant = _approve(db_session, dp)
    agreement = _agreement(db_session, grant)
    products = DataProductsManager(db=db_session, ws_client=MagicMock(), notifications_manager=MagicMock(),
                                   tags_manager=MagicMock())
    products._update_search_index = lambda *a, **k: None
    with patch("src.common.workflow_triggers.get_trigger_registry", return_value=MagicMock()):
        products.update_product(dp.id, {"output_ports": [{
            "id": str(port.id), "name": "orders", "version": "1.0.0", "asset_type": "table",
            "asset_identifier": "main.launch.orders", "status": "active"}]}, db=db_session, user=ADMIN)
    db_session.refresh(agreement)
    assert [p["target"] for p in agreement.body["permission"]] == ["uc:main.launch.orders"]
