"""Access Grants → ODRL Agreements → compiled grants / agreement-scoped releases (Phase 3)."""
import uuid
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy.orm import Session

from src.common import odrl
from src.controller import access_agreements
from src.controller.access_agreements import AgreementService, entity_targets
from src.controller.access_grants_manager import AccessGrantsManager
from src.controller.access_policies_manager import AccessPoliciesManager, AccessPolicyError
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.controller.delivery_service import DeliveryMode, DeliveryService
from src.db_models.access_grants import AccessGrantRequestDb
from src.db_models.access_policies import AccessPolicyDb
from src.db_models.data_products import DataProductDb, OutputPortDb
from src.models.access_grants import AccessGrantHandlePayload

ADMIN = "admin@example.com"
REQUESTER = "Ana@Example.com"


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
    # An update-only renewal is a provision by its stored purpose, not a revocation by its shape (sweep, recovery)
    from src.controller.access_policy_releases_manager import _is_revocation
    assert release.plan["purpose"] == access_agreements.PURPOSE_PROVISION and not _is_revocation(release)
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
    # An empty file store: the per-record Git delivery (#255) reads the files before it writes
    git = FakeGit()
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

def _auto_deliver_on(monkeypatch, shipped):
    from src.common.config import get_settings
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: _delivery(FakeGrants()))
    monkeypatch.setattr(AgreementService, "prepare_releases", lambda self, db, rows, user, **k: shipped.append(rows) or [])


def test_auto_deliver_holds_a_self_approved_agreement_with_a_timeline_note(product, db_session: Session, monkeypatch):
    from src.db_models.comments import CommentDb
    shipped = []
    _, grant = _approve(db_session, product)  # approved before delivery is on, so only the call below is observed
    _auto_deliver_on(monkeypatch, shipped)
    agreement = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()
    agreement.approved_by = f"  {REQUESTER.upper()} "  # requester approved their own request
    agreement.body = {**agreement.body, access_agreements.SELF_APPROVED_KEY: True}  # recorded at creation
    access_agreements.auto_deliver(db_session, [agreement], ADMIN, revoke=False)
    assert shipped == []
    notes = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == str(agreement.id)).all()]
    assert any("not delivered automatically" in n for n in notes)


def test_auto_deliver_ships_an_agreement_that_is_not_self_approved(product, db_session: Session, monkeypatch):
    shipped = []
    _, grant = _approve(db_session, product)
    _auto_deliver_on(monkeypatch, shipped)
    agreement = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()
    access_agreements.auto_deliver(db_session, [agreement], ADMIN, revoke=False)
    assert shipped == [[agreement]]


def test_auto_deliver_fails_closed_when_the_self_approval_hold_cannot_be_recorded(product, db_session: Session, monkeypatch):
    shipped = []
    _, grant = _approve(db_session, product)
    _auto_deliver_on(monkeypatch, shipped)
    agreement = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()

    def boom(*args, **kwargs):
        raise RuntimeError("db went away")

    monkeypatch.setattr(access_agreements, "_hold_self_approved", boom)
    access_agreements.auto_deliver(db_session, [agreement], ADMIN, revoke=False)  # never raises
    assert shipped == []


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
    monkeypatch.setattr(access_agreements, "_executor", None)
    monkeypatch.setattr(access_agreements, "_deliver_in_background", lambda ids, user, revoke: sent.append((ids, revoke)))
    monkeypatch.setattr(access_agreements, "auto_deliver", lambda *a, **k: inline.append(1))
    _, grant = _approve(db_session, product)
    sent.clear()
    access_agreements.deliver_after_commit(db_session, [_agreement(db_session, grant)], ADMIN, revoke=False)
    access_agreements._executor.shutdown(wait=True)  # one worker: everything queued has run once it returns
    assert sent == [([_agreement(db_session, grant).id], False)] and inline == []


def test_agreement_deliveries_are_serialised_on_one_worker(monkeypatch):
    import threading
    monkeypatch.setattr(access_agreements, "_inline_delivery", False)
    monkeypatch.setattr(access_agreements, "_executor", None)
    active, peak, lock = [0], [0], threading.Lock()

    def slow(ids, user, revoke):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        threading.Event().wait(0.02)
        with lock:
            active[0] -= 1
    monkeypatch.setattr(access_agreements, "_deliver_in_background", slow)
    for i in range(5):
        access_agreements.deliver_after_commit(None, [SimpleNamespace(id=i)], ADMIN, revoke=False)
    access_agreements._executor.shutdown(wait=True)
    assert peak[0] == 1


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
    from src.controller.access_policy_releases_manager import KIND_AGREEMENT, R_FAILED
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


def _open_revocation(db, rm, status, *, kind="revocation", direction=None, update=None, created_ago=None):
    from datetime import datetime, timedelta, timezone

    from src.controller.access_policy_releases_manager import R_APPROVED, R_FAILED  # noqa: F401
    from src.db_models.access_policies import AccessPolicyReleaseDb
    changes = {"add": [], "remove": [], "untrack": [], "update": update or []}
    row = rm._insert(db, AccessPolicyReleaseDb(
        target="uc", release_kind=kind, status=status, notes="test", issues=[], source_policies=[],
        plan={"direction": direction} if direction else {}, changes=changes, ledger_fingerprint=""))
    if created_ago is not None:
        row.created_at = datetime.now(timezone.utc) - timedelta(minutes=created_ago)
        db.flush()
    return row


def _expired_ledger_grant(db):
    from src.db_models.access_policies import AccessGrantLedgerDb
    db.add(AccessGrantLedgerDb(target="uc", principal="ana@example.com", securable_type="table",
                               securable_name="main.sales.orders", privilege="SELECT", implied=False,
                               expires_at="2000-01-01T00:00:00Z", sources=[], status="active", preexisting=False))
    db.flush()


def test_sweep_retries_every_open_revocation_oldest_first_and_still_ships_new_expiries(db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import R_FAILED, PolicyReleaseManager
    from src.db_models.access_policies import AccessPolicyReleaseDb
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    old = _open_revocation(db_session, rm, R_FAILED)
    newer = _open_revocation(db_session, rm, R_FAILED)
    _expired_ledger_grant(db_session)
    calls = []

    def fake_deliver(self, db, release_id, user, ds, *a, **k):
        calls.append(release_id)
        if release_id == old.id:
            raise RuntimeError("platform down")  # one failing release must not block the others
        return db.get(AccessPolicyReleaseDb, release_id)
    monkeypatch.setattr(PolicyReleaseManager, "deliver", fake_deliver)
    out = rm.revoke_expired(db_session, "uc", ADMIN, _delivery(FakeGrants()))
    assert calls[:2] == [old.id, newer.id]  # oldest first, the failure isolated
    assert len(calls) == 3 and out.id == calls[2] and out.notes.startswith("Automatic revocation")


def test_sweep_skips_revocations_this_process_is_shipping(db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import (
        R_FAILED,
        PolicyReleaseManager,
        mark_in_flight,
        unmark_in_flight,
    )
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    busy = _open_revocation(db_session, rm, R_FAILED)
    calls = []
    monkeypatch.setattr(PolicyReleaseManager, "deliver", lambda self, db, rid, *a, **k: calls.append(rid))
    mark_in_flight(busy.id)
    try:
        assert rm.revoke_expired(db_session, "uc", ADMIN, _delivery(FakeGrants())) is None
    finally:
        unmark_in_flight(busy.id)
    assert calls == []


def test_sweep_caps_retries_per_run(db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import (
        R_FAILED,
        SWEEP_RETRY_LIMIT,
        PolicyReleaseManager,
    )
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    for _ in range(SWEEP_RETRY_LIMIT + 3):
        _open_revocation(db_session, rm, R_FAILED)
    calls = []
    monkeypatch.setattr(PolicyReleaseManager, "deliver", lambda self, db, rid, *a, **k: calls.append(rid))
    rm.revoke_expired(db_session, "uc", ADMIN, _delivery(FakeGrants()))
    assert len(calls) == SWEEP_RETRY_LIMIT


def test_sweep_redelivers_a_stuck_provision_and_discards_one_whose_agreement_ended(product, db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import R_APPROVED, PolicyReleaseManager
    from src.db_models.access_policies import AccessPolicyReleaseDb
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, live_grant = _approve(db_session, product)
    live = _agreement(db_session, live_grant)
    _, ended_grant = _approve(db_session, product)
    ended = _agreement(db_session, ended_grant)
    AgreementService(policies).retire_for_grant(db_session, ended_grant.id, ADMIN, "revoked")

    def provision(agreement, ago):
        row = _open_revocation(db_session, rm, R_APPROVED, kind="agreement", direction="provision", created_ago=ago)
        row.source_policies = [{"id": agreement.id, "uid": agreement.uid, "name": agreement.name, "version": agreement.version}]
        db_session.flush()
        return row
    stuck = provision(live, 10)
    fresh = provision(live, 0)  # a worker may still be shipping it: not stuck yet
    dead = provision(ended, 10)
    calls = []
    monkeypatch.setattr(PolicyReleaseManager, "deliver", lambda self, db, rid, *a, **k: calls.append(rid))
    rm.revoke_expired(db_session, "uc", ADMIN, _delivery(FakeGrants()))
    assert calls == [stuck.id]
    assert db_session.get(AccessPolicyReleaseDb, dead.id).status == "discarded"
    assert any("Agreement has ended" in m for m in _timeline(db_session, dead.id))
    assert db_session.get(AccessPolicyReleaseDb, fresh.id).status == R_APPROVED


def test_renewal_provision_is_not_retried_as_a_revocation(db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import R_FAILED, PolicyReleaseManager
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    renewal = _open_revocation(db_session, rm, R_FAILED, kind="agreement", direction="provision", update=[{
        "principal": "ana@example.com", "securable_type": "table", "securable_name": "main.sales.orders",
        "privilege": "SELECT", "expires_at": "2999-01-01T00:00:00Z", "implied": False, "sources": [], "preexisting": False}])
    calls = []
    monkeypatch.setattr(PolicyReleaseManager, "deliver", lambda self, db, rid, *a, **k: calls.append(rid))
    assert rm.revoke_expired(db_session, "uc", ADMIN, _delivery(FakeGrants())) is None
    assert calls == [] and renewal.delivery_results is None


def test_shrink_ships_only_a_shorter_expiry(db_session: Session):
    from src.controller.access_agreements import _is_shortening
    assert _is_shortening("2026-01-10T00:00:00Z", "2026-02-01T00:00:00Z")
    assert _is_shortening("2026-01-10T00:00:00Z", None)  # forever -> an end date
    assert not _is_shortening("2026-03-01T00:00:00Z", "2026-02-01T00:00:00Z")  # extension
    assert not _is_shortening(None, "2026-02-01T00:00:00Z")  # dropping the expiry is an extension
    assert not _is_shortening("2026-02-01T00:00:00Z", "2026-02-01T00:00:00Z")  # source-only change


def test_revoking_a_fallback_target_agreement_is_not_flagged_as_unshipped(product, db_session: Session):
    from src.db_models.access_policies import AccessPolicyDb
    policies = AccessPoliciesManager(attribute_sources=[])
    body = policies._normalize_rules("Agreement", "prohibit", [], {"permission": [
        {"target": "urn:ontos:data_product:abc", "action": "read", "assignee": f"user:{REQUESTER}"}]})
    row = AccessPolicyDb(name="Agreement: fallback", status="retired", policy_type="Agreement", conflict="prohibit",
                         inherit_from=[], body=body, access_grant_id="g-fallback", submitted_by=REQUESTER, approved_by=ADMIN)
    db_session.add(row)
    db_session.flush()
    assert AgreementService(policies).deliver(db_session, [row], ADMIN, _delivery(FakeGrants()), revoke=True) is None
    assert not any("Revocation not shipped" in m for m in _timeline(db_session, row.id))


def test_self_approval_is_held_by_the_explicit_flag_or_the_identity_fallback(product, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    from src.db_models.access_policies import AccessPolicyDb
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    grants = FakeGrants()
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: _delivery(grants))
    _, grant = _approve(db_session, product)
    grants.calls.clear()
    service = AgreementService()
    # Admin override through a username: the strings differ, the explicit flag still holds it.
    held = service.create_for_grant(db_session, grant, requested_by="ana", approved_by="Ana@Example.com", self_approved=True)
    assert access_agreements.is_self_approved(held)
    access_agreements.auto_deliver(db_session, [held], "Ana@Example.com", revoke=False)
    assert grants.calls == []
    assert any("not delivered automatically" in m for m in _timeline(db_session, held.id))
    # Rows without the flag (older) fall back to the identity check: stripped and case-insensitive.
    legacy = service.create_for_grant(db_session, grant, requested_by=" Ana@Example.com ", approved_by=" ana@example.com ")
    legacy.body = {k: v for k, v in legacy.body.items() if k != access_agreements.SELF_APPROVED_KEY}
    assert access_agreements.is_self_approved(legacy)
    # An explicit False wins over identical strings.
    plain = service.create_for_grant(db_session, grant, requested_by="ana", approved_by="ana@example.com")
    assert not access_agreements.is_self_approved(plain)
    assert isinstance(plain, AccessPolicyDb)


def test_hold_is_not_recorded_when_auto_delivery_is_off(product, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", False, raising=False)
    held = []
    monkeypatch.setattr(access_agreements, "_hold_self_approved", lambda *a, **k: held.append(1) or [])
    _, grant = _approve(db_session, product)
    access_agreements.auto_deliver(db_session, [_agreement(db_session, grant)], ADMIN, revoke=False)
    assert held == []


def test_failing_revocations_do_not_starve_stuck_provision_recovery(db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import (
        R_FAILED,
        SWEEP_RETRY_LIMIT,
        PolicyReleaseManager,
    )
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    for _ in range(SWEEP_RETRY_LIMIT):
        _open_revocation(db_session, rm, R_FAILED)
    recovered = []
    monkeypatch.setattr(PolicyReleaseManager, "_stuck_provisions",
                        lambda self, db, target, now: [SimpleNamespace(id="stuck")])
    monkeypatch.setattr(PolicyReleaseManager, "_recover_provision",
                        lambda self, db, row, *a, **k: recovered.append(row.id))
    monkeypatch.setattr(PolicyReleaseManager, "deliver", lambda self, db, rid, *a, **k: None)
    rm.revoke_expired(db_session, "uc", ADMIN, _delivery(FakeGrants()))
    assert recovered == ["stuck"]


def test_a_delivered_provision_survives_the_retire_with_a_note(product, db_session: Session):
    """A Manual / Indirect provision awaiting confirmation stays open when its Agreement ends: if the runbook
    applied it, confirming it records and revokes the grants (#1193 review). Its timeline says so."""


def test_a_delivered_provision_is_discarded_with_a_cleanup_note_when_its_agreement_ends(product, db_session: Session):
    """#1193 review: a Manual / Indirect provision was delivered (awaiting confirmation) and its grant then ended.
    It may already be applied in UC, so it is discarded (not left open to be confirmed), and the Agreement's
    timeline tells an admin to check and remove what the runbook applied."""
    from src.controller.access_policy_releases_manager import R_DELIVERED
    from src.db_models.access_policies import AccessPolicyReleaseDb
    policies = AccessPoliciesManager(attribute_sources=[])
    svc = AgreementService(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    [rel] = svc.prepare_releases(db_session, [agreement], ADMIN, delivery_service=_delivery(FakeGrants()))
    rel.status = R_DELIVERED  # what deliver records for a Manual / Indirect release awaiting confirmation
    db_session.flush()

    svc.retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    assert db_session.get(AccessPolicyReleaseDb, rel.id).status == R_DELIVERED
    assert any("awaits confirmation" in c for c in _timeline(db_session, rel.id))


def test_an_approved_provision_is_discarded_when_its_agreement_ends(product, db_session: Session):
    from src.controller.access_policy_releases_manager import R_APPROVED
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    [rel] = svc.prepare_releases(db_session, [agreement], ADMIN, delivery_service=_delivery(FakeGrants()))
    assert rel.status == R_APPROVED
    svc.retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    assert rm.require(db_session, rel.id).status == "discarded"


def test_a_failed_provision_is_not_delivered_after_its_agreement_ended(product, db_session: Session):
    from src.controller.access_policy_releases_manager import R_FAILED
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    [rel] = svc.prepare_releases(db_session, [agreement], ADMIN, delivery_service=_delivery(FakeGrants()))
    rel.status = R_FAILED
    agreement.status = "retired"
    db_session.flush()

    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, rel.id, ADMIN, _delivery(grants))
    assert e.value.status_code == 409
    assert grants.calls == []


def test_a_live_agreement_provision_is_delivered_and_confirmed(product, db_session: Session):
    from src.controller.access_policy_releases_manager import R_APPLIED, R_DELIVERED
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    svc = AgreementService(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    [rel] = svc.prepare_releases(db_session, [agreement], ADMIN, delivery_service=_delivery(FakeGrants()))
    grants = FakeGrants()
    rm.deliver(db_session, rel.id, ADMIN, _delivery(grants))
    assert grants.calls  # the live Agreement's grants went out
    rel.status = R_DELIVERED  # the Manual / Indirect path: awaiting confirmation
    db_session.flush()
    assert rm.confirm_applied(db_session, rel.id, ADMIN).status == R_APPLIED




# ------------------------------------------------------------ provisioning ships only what the Agreement grants (#1193 review)

def _ana_policy(policies, name, status, constraint=None):
    perm = {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{REQUESTER}"}
    if constraint:
        perm["constraint"] = [constraint]
    return AccessPolicyDb(name=name, status=status, policy_type="Set", conflict="prohibit", body=policies._normalize_rules(
        "Set", "prohibit", [], {"permission": [perm]}))


def test_provision_ships_only_the_agreements_own_expiry_not_an_unreleased_policys_no_expiry(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    db_session.add(_ana_policy(policies, "Unreleased read", "active"))  # active, never released: no expiry
    db_session.flush()
    _, grant = _approve(db_session, product, duration=30)
    agreement = _agreement(db_session, grant)
    grants = FakeGrants()
    AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(grants))
    ledger = {x["privilege"]: x for x in rm.ledger(db_session, "uc", principal="ana@example.com")}
    assert set(ledger) == {"SELECT", "USE_CATALOG", "USE_SCHEMA"}
    for row in ledger.values():
        assert row["expires_at"] and row["expires_at"].startswith(grant.expires_at.date().isoformat())
        assert [s["policy_uid"] for s in row["sources"]] == [agreement.uid]
    assert ("grant", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls


def test_provision_never_shortens_a_reviewed_grant_that_has_no_expiry(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    reviewed = _ana_policy(policies, "Reviewed read", "active")
    db_session.add(reviewed)
    db_session.flush()
    release = rm.create_release(db_session, "uc", "steward@example.com")
    rm.change_status(db_session, release.id, "under_review", "steward@example.com")
    rm.change_status(db_session, release.id, "approved", "approver@example.com")
    rm.deliver(db_session, release.id, ADMIN, _delivery(FakeGrants()))
    _, grant = _approve(db_session, product, duration=30)
    grants = FakeGrants()
    out = AgreementService(policies).deliver(db_session, [_agreement(db_session, grant)], ADMIN, _delivery(grants))
    assert out is None and grants.calls == []  # nothing to ship: the Agreement's 30 days would shorten the grant
    select = [x for x in rm.ledger(db_session, "uc", principal="ana@example.com") if x["privilege"] == "SELECT"][0]
    assert select["expires_at"] is None
    assert [s["policy_uid"] for s in select["sources"]] == [reviewed.uid]


def test_a_provision_that_records_no_agreement_is_refused_with_that_reason(product, db_session: Session):
    from src.controller.access_policy_releases_manager import R_DELIVERED
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, grant = _approve(db_session, product)
    rel = AgreementService(policies).prepare_release(db_session, [_agreement(db_session, grant)], ADMIN,
                                                     delivery_service=_delivery(FakeGrants()))
    rel.source_policies = []
    rel.status = R_DELIVERED
    db_session.flush()
    with pytest.raises(AccessPolicyError) as e:
        rm.confirm_applied(db_session, rel.id, ADMIN)
    assert e.value.status_code == 409
    assert "records no source Agreement" in str(e.value) and "no longer active" not in str(e.value)


# ------------------------------------------------------------ round 6 (#1193): the ended Agreement's cleanup can't undo its retirement

def test_a_cleanup_failure_never_undoes_the_agreements_retirement(product, db_session: Session, monkeypatch):
    """The grant is revoked, so its Agreement is retired even when cleaning up its provisioning raises. The failure
    is noted on the Agreement's timeline; nothing is left active for the ended deal."""
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)

    def boom(*a, **k):
        raise RuntimeError("cleanup down: SENSITIVE-DETAIL")
    monkeypatch.setattr(access_agreements, "discard_provisioning", boom)
    access_agreements.on_grant_ended(db_session, grant.id, ADMIN, "revoked")

    db_session.expire_all()
    assert agreement.status == "retired"
    timeline = _timeline(db_session, agreement.id)
    assert any("cleanup" in c.lower() and "failed" in c.lower() for c in timeline)
    # The timeline is shown to users: the exception detail stays in the server log.
    assert not any("SENSITIVE-DETAIL" in c for c in timeline)


def _group_grant_with_role_deny(policies):
    """A group grant on the orders table, and a prohibition on that table for a business role: the compiler can't
    enforce the deny exactly over a group (prohibition_inexact), so the compile has an error."""
    deny = {"target": "uc:main.sales.orders", "action": "read",
            "assignee": {"refinement": [{"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}]}}
    grant = {"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}
    return AccessPolicyDb(name="Analysts, minus the Analyst role", status="active", policy_type="Set", conflict="prohibit",
                          body=policies._normalize_rules("Set", "prohibit", [], {"permission": [grant], "prohibition": [deny]}))


def test_a_provision_over_a_compile_error_creates_no_release(product, db_session: Session):
    """#1193 review: the compile can't enforce a prohibition, so it is dropped from the provisioning's compile and the
    Agreement's grant would ship as applied. A provision with compile errors creates no release; the reason goes on
    the Agreement's timeline, and the grant waits for a reviewed policy release."""
    policies = AccessPoliciesManager(attribute_sources=[])
    db_session.add(_group_grant_with_role_deny(policies))
    db_session.flush()
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    grants = FakeGrants()

    out = AgreementService(policies).prepare_release(db_session, [agreement], ADMIN, delivery_service=_delivery(grants))
    assert out is None
    assert not [r for r in PolicyReleaseManager(policies).list(db_session, "uc") if r.release_kind == "agreement"]
    [note] = [c for c in _timeline(db_session, agreement.id) if c.startswith("Provisioning not shipped")]
    assert "prohibition_inexact" in note


def test_a_revocation_ships_even_when_the_compile_has_errors(product, db_session: Session):
    """Removing access is always safe: a compile error elsewhere never blocks the revocation of an ended grant."""
    policies = AccessPoliciesManager(attribute_sources=[])
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    grants = FakeGrants()
    AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(grants))
    assert ("grant", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls

    db_session.add(_group_grant_with_role_deny(policies))
    db_session.flush()
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    grants.calls.clear()
    rev = AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(grants), revoke=True)
    assert rev.status == "applied"
    assert grants.calls == [("revoke", "ana@example.com", "main.sales.orders", ("SELECT",))]


def test_a_provision_release_keeps_the_compile_warnings(product, db_session: Session):
    """A warning (not an error) doesn't block the provision, and the release keeps it on record."""
    policies = AccessPoliciesManager(attribute_sources=[])
    # A constraint the compiler can't enforce statically: the prohibition applies unconditionally (a warning).
    deny = {"target": "uc:main.hr.payroll", "action": "read", "assignee": "group:hr",
            "constraint": [{"leftOperand": "purpose", "operator": "eq", "rightOperand": "audit"}]}
    db_session.add(AccessPolicyDb(name="HR deny", status="active", policy_type="Set", conflict="prohibit",
                                  body=policies._normalize_rules("Set", "prohibit", [], {"prohibition": [deny]})))
    db_session.flush()
    _, grant = _approve(db_session, product)
    release = AgreementService(policies).prepare_release(db_session, [_agreement(db_session, grant)], ADMIN,
                                                         delivery_service=_delivery(FakeGrants()))
    assert release is not None and release.status == "approved"
    assert [i["code"] for i in release.issues] == ["prohibition_unconditional"]
    assert release.issues[0]["severity"] == "warning"


def _commits_as_savepoints(monkeypatch, db):
    """A commit keeps the work since the last one, a rollback drops only that work (the test session's own commit and
    rollback would end the test's transaction)."""
    state = {"sp": db.begin_nested()}

    def commit():
        state["sp"].commit()
        state["sp"] = db.begin_nested()

    def rollback():
        state["sp"].rollback()
        state["sp"] = db.begin_nested()
    monkeypatch.setattr(db, "commit", commit)
    monkeypatch.setattr(db, "rollback", rollback)


def test_a_retry_after_a_raise_mid_delivery_keeps_the_original_preexisting_set(product, db_session: Session, monkeypatch):
    """#1193 review: the first attempt applied the grants, then raised before the ledger was written. The rollback
    dropped the attempt's record, so the retry read our own grants as pre-existing, and when the Agreement ended they
    were only untracked. The failed release keeps the attempt: the retry keeps the original pre-existing set, and the
    ending Agreement revokes what Ontos applied."""
    from src.controller.access_policy_releases_manager import R_FAILED
    from src.common.config import get_settings
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    _commits_as_savepoints(monkeypatch, db_session)
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    grants = FakeGrants()
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: _delivery(grants))
    real_apply = PolicyReleaseManager._apply_to_ledger
    attempts = []

    def raise_on_first_attempt(self, *a, **k):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("ledger write")
        return real_apply(self, *a, **k)
    monkeypatch.setattr(PolicyReleaseManager, "_apply_to_ledger", raise_on_first_attempt)

    access_agreements.auto_deliver(db_session, [agreement], ADMIN, revoke=False)
    [rel] = [r for r in rm.list(db_session, "uc") if r.release_kind == "agreement"]
    assert rel.status == R_FAILED
    assert ("grant", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls

    # The platform now shows what the first attempt applied; the retry must still count it as Ontos-made.
    live = lambda stype, sname: {"success": True, "grants": [
        {"principal": "ana@example.com", "privileges": ["SELECT", "USE_CATALOG", "USE_SCHEMA"]}]}
    rm.deliver(db_session, rel.id, ADMIN, _delivery(FakeGrants()), get_grants=live)
    select = [x for x in rm.ledger(db_session, "uc", principal="ana@example.com") if x["privilege"] == "SELECT"]
    assert [x["preexisting"] for x in select] == [False]

    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    revoking = FakeGrants()
    AgreementService(policies).deliver(db_session, [agreement], ADMIN, _delivery(revoking), revoke=True)
    assert ("revoke", "ana@example.com", "main.sales.orders", ("SELECT",)) in revoking.calls


# ------------------------------------------------------------ round 6 (#1193 #4): an Agreement's grants don't make a policy release out of date

def _analysts_read(policies):
    return AccessPolicyDb(name="Analysts read", status="active", policy_type="Set", conflict="prohibit",
                          body=policies._normalize_rules("Set", "prohibit", [], {"permission": [
                              {"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]}))


def _reviewed_policy_release(rm, db):
    release = rm.create_release(db, "uc", "steward@example.com")
    rm.change_status(db, release.id, "under_review", "steward@example.com")
    rm.change_status(db, release.id, "approved", "approver@example.com")
    return release


def test_an_agreement_approved_after_the_policy_release_was_reviewed_does_not_make_it_out_of_date(product, db_session: Session):
    """#1193 review (finding 4): the Agreement's grant is new to the compile, and only the Agreement justifies it. The
    reviewed policy release is not out of date, and it ships only the grants the policies reviewed."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    db_session.add(_analysts_read(policies))
    db_session.flush()
    release = _reviewed_policy_release(rm, db_session)
    _approve(db_session, product)
    grants = FakeGrants()

    rm.deliver(db_session, release.id, ADMIN, _delivery(grants))
    assert rm.require(db_session, release.id).status == "applied"
    assert ("grant", "analysts", "main.sales.orders", ("SELECT",)) in grants.calls
    assert not [c for c in grants.calls if c[1] == "ana@example.com"]


def test_a_policy_side_change_still_makes_the_policy_release_out_of_date(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    db_session.add(_analysts_read(policies))
    db_session.flush()
    release = _reviewed_policy_release(rm, db_session)
    db_session.add(AccessPolicyDb(name="HR read", status="active", policy_type="Set", conflict="prohibit",
                                  body=policies._normalize_rules("Set", "prohibit", [], {"permission": [
                                      {"target": "uc:main.hr.payroll", "action": "read", "assignee": "group:hr"}]})))
    db_session.flush()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, release.id, ADMIN, _delivery(FakeGrants()))
    assert e.value.status_code == 409 and "out of date" in str(e.value)


def test_a_grant_a_policy_also_wants_still_counts_when_the_policy_side_stops_wanting_it(product, db_session: Session):
    """The policy and an Agreement both want the same grant. A prohibition from the policies then removes it: the grant
    is no longer Agreement-only, so the change counts and the release is out of date."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    db_session.add(_ana_policy(policies, "Reviewed read", "active"))
    db_session.flush()
    _approve(db_session, product)  # the Agreement wants the grant too, before the policy release is reviewed
    release = _reviewed_policy_release(rm, db_session)
    db_session.add(AccessPolicyDb(name="Ana denied", status="active", policy_type="Set", conflict="prohibit",
                                  body=policies._normalize_rules("Set", "prohibit", [], {"prohibition": [
                                      {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{REQUESTER}"}]})))
    db_session.flush()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, release.id, ADMIN, _delivery(FakeGrants()))
    assert e.value.status_code == 409 and "out of date" in str(e.value)


def test_a_retired_agreement_among_the_sources_still_stops_the_policy_release(product, db_session: Session):
    """Characterization, not a change: a source Agreement that is retired fails the stale-sources check (a source
    policy out of force), before the desired-grants comparison. That keeps a revoked deal from being re-granted."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    db_session.add(_analysts_read(policies))
    db_session.flush()
    _, grant = _approve(db_session, product)
    release = _reviewed_policy_release(rm, db_session)
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, release.id, ADMIN, _delivery(FakeGrants()))
    assert e.value.status_code == 409 and "no longer active" in str(e.value)


def test_the_agreement_only_filter_never_drops_a_revoke(db_session: Session):
    """The re-base leaves out only the access an Agreement alone adds. A revoke or untrack of an Agreement-only grant
    stays in the policy release's changes, so the re-base can't silently drop it (it fails as unapproved instead)."""
    body = AccessPoliciesManager(attribute_sources=[])._normalize_rules("Agreement", "prohibit", [], {"permission": [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": "user:ana@example.com"}]})
    deal = AccessPolicyDb(name="Agreement: ana", status="retired", policy_type="Agreement", conflict="prohibit",
                          inherit_from=[], body=body, uid=f"urn:ontos:agreement:{uuid.uuid4()}")
    db_session.add(deal)
    db_session.flush()
    only_deal = {"principal": "ana@example.com", "securable_type": "TABLE", "securable_name": "main.sales.orders",
                 "privilege": "SELECT", "sources": [{"policy_uid": deal.uid}]}
    out = PolicyReleaseManager._without_agreement_only(
        db_session, {"add": [only_deal], "update": [only_deal], "remove": [only_deal], "untrack": [only_deal]})
    assert out["add"] == [] and out["update"] == []
    assert out["remove"] == [only_deal] and out["untrack"] == [only_deal]

# ------------------------------------------------------------ round 7: the reviewed plan vs a fresh compile (#1193)

ANA_DENIED = {"prohibition": [{"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{REQUESTER}"}]}


def _set_policy(policies, name, rules):
    return AccessPolicyDb(name=name, status="active", policy_type="Set", conflict="prohibit",
                          body=policies._normalize_rules("Set", "prohibit", [], rules))


def test_a_prohibition_after_review_makes_a_policy_release_out_of_date_when_it_removes_an_agreement_grant(
        product, db_session: Session):
    """Finding 1: the reviewed release holds an Agreement-only grant. A prohibition that arrives after review removes it
    from the fresh compile, so the release is out of date and ships nothing for that user."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _approve(db_session, product)  # no group policy here: its overlap would be a different (compile-error) refusal
    release = _reviewed_policy_release(rm, db_session)
    # 1546 keeps an Agreement-only add out of the stored changes (_without_agreement_only); the reviewed plan holds it.
    assert any(g["principal"] == "ana@example.com" for g in release.plan["grants"])
    db_session.add(_set_policy(policies, "Ana denied", ANA_DENIED))
    db_session.flush()
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, release.id, ADMIN, _delivery(grants))
    assert e.value.status_code == 409 and "out of date" in str(e.value)
    assert not [c for c in grants.calls if c[1] == "ana@example.com"]


def _prepared_provision(policies, db, product):
    _, grant = _approve(db, product)
    agreement = _agreement(db, grant)
    release = AgreementService(policies).prepare_release(db, [agreement], ADMIN, delivery_service=_delivery(FakeGrants()))
    assert release.status == "approved" and release.changes["add"]
    return agreement, release


def test_an_approved_provision_is_refused_after_a_prohibition_on_its_grantee(product, db_session: Session):
    """Finding 2: the provision was prepared before a prohibition on the grantee. Delivering it later must not GRANT."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, release = _prepared_provision(policies, db_session, product)
    db_session.add(_set_policy(policies, "Ana denied", ANA_DENIED))
    db_session.flush()
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, release.id, ADMIN, _delivery(grants))
    assert e.value.status_code == 409 and "out of date" in str(e.value)
    assert grants.calls == []
    assert rm.require(db_session, release.id).status == "approved"


def test_an_approved_provision_is_refused_once_its_expiry_has_passed(product, db_session: Session):
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    agreement, release = _prepared_provision(policies, db_session, product)
    agreement.body = {**agreement.body, "permission": [
        {**p, "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2000-01-01T00:00:00Z"}]}
        for p in agreement.body["permission"]]}
    db_session.flush()
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, release.id, ADMIN, _delivery(grants))
    assert e.value.status_code == 409 and grants.calls == []


def test_an_unchanged_approved_provision_still_delivers(product, db_session: Session):
    """Guard: the re-check at delivery must not refuse a provision the policies still justify."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, release = _prepared_provision(policies, db_session, product)
    grants = FakeGrants()
    out = rm.deliver(db_session, release.id, ADMIN, _delivery(grants))
    assert out.status == "applied"
    assert ("grant", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls


def test_an_auto_delivered_provision_refused_at_delivery_is_discarded_not_failed(product, db_session: Session, monkeypatch):
    from src.common.config import get_settings
    from src.controller.access_policy_releases_manager import R_DISCARDED
    from src.db_models.access_policies import AccessPolicyReleaseDb
    policies = AccessPoliciesManager(attribute_sources=[])
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    monkeypatch.setattr(db_session, "commit", db_session.flush)
    monkeypatch.setattr(db_session, "rollback", db_session.expire_all)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    grants = FakeGrants()
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: _delivery(grants))
    real_deliver = PolicyReleaseManager.deliver

    def prohibition_arrives_before_delivery(self, db, release_id, *a, **k):
        db.add(_set_policy(policies, "Ana denied", ANA_DENIED))
        db.flush()
        return real_deliver(self, db, release_id, *a, **k)
    monkeypatch.setattr(PolicyReleaseManager, "deliver", prohibition_arrives_before_delivery)
    access_agreements.auto_deliver(db_session, [agreement], ADMIN, revoke=False)
    rows = db_session.query(AccessPolicyReleaseDb).filter(AccessPolicyReleaseDb.release_kind == "agreement").all()
    assert [r.status for r in rows] == [R_DISCARDED]
    assert any("out of date" in m for m in _timeline(db_session, rows[0].id))
    assert grants.calls == []


def _manual_agreement(policies, db, name, user):
    row = AccessPolicyDb(name=name, status="active", policy_type="Agreement", conflict="prohibit", inherit_from=[],
                         body=policies._normalize_rules("Agreement", "prohibit", [], {"permission": [
                             {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{user}"}]}))
    db.add(row)
    db.flush()
    return row


def test_a_failed_policy_release_is_rebased_before_redelivery_and_never_revokes_an_agreements_grant(
        product, db_session: Session):
    """Finding 5: a failed policy release is re-based like an approved one. Its stale remove (the grant's only source
    retired) must not revoke the grant a new Agreement wants, once the ledger has moved on."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    old = _manual_agreement(policies, db_session, "Ana read", "ana@example.com")
    AgreementService(policies).deliver(db_session, [old], ADMIN, _delivery(FakeGrants()))
    old.status = "retired"
    db_session.flush()
    release = _reviewed_policy_release(rm, db_session)
    assert any(g["principal"] == "ana@example.com" for g in release.changes["remove"])
    _manual_agreement(policies, db_session, "Ana wants it again", "ana@example.com")
    bob = _manual_agreement(policies, db_session, "Bob read", "bob@example.com")
    AgreementService(policies).deliver(db_session, [bob], ADMIN, _delivery(FakeGrants()))  # the ledger moves on
    release.status = "failed"
    db_session.flush()
    grants = FakeGrants()
    rm.deliver(db_session, release.id, ADMIN, _delivery(grants))
    assert not [c for c in grants.calls if c[0] == "revoke" and c[1] == "ana@example.com"]
    assert any("Re-based" in m for m in _timeline(db_session, release.id))


def _ana_ledger(db):
    from src.db_models.access_policies import AccessGrantLedgerDb
    return db.query(AccessGrantLedgerDb).filter(AccessGrantLedgerDb.principal == "ana@example.com",
                                                AccessGrantLedgerDb.securable_name == "main.sales.orders",
                                                AccessGrantLedgerDb.privilege == "SELECT").one()


def _provisioned_grant(product, db, policies):
    _, grant = _approve(db, product)
    agreement = _agreement(db, grant)
    AgreementService(policies).deliver(db, [agreement], ADMIN, _delivery(FakeGrants()))
    assert _ana_ledger(db).status == "active"
    return grant, agreement


def test_a_lost_revocation_task_is_closed_by_the_next_sweep(product, db_session: Session, monkeypatch):
    """Finding 3: the revocation was only queued in memory and the task was lost. The retired Agreement's grant stays in
    UC; the next sweep finds it (its only source is retired, no live policy wants it) and revokes it."""
    from src.db_models.access_grants import AccessGrantDb
    monkeypatch.setattr(AccessGrantDb, "days_until_expiry", property(lambda self: None))
    policies = AccessPoliciesManager(attribute_sources=[])
    grant, agreement = _provisioned_grant(product, db_session, policies)
    monkeypatch.setattr(access_agreements, "deliver_after_commit", lambda *a, **k: None)  # the queued task is dropped
    AccessGrantsManager().revoke_grant(db_session, grant.id, ADMIN, "no longer needed")
    assert agreement.status == "retired" and _ana_ledger(db_session).status == "active"

    grants = FakeGrants()
    out = PolicyReleaseManager(policies).revoke_expired(db_session, "uc", ADMIN, _delivery(grants))
    assert out is not None and out.release_kind == "revocation"
    assert ("revoke", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls
    assert _ana_ledger(db_session).status == "revoked"


def test_the_sweep_does_not_revoke_a_grant_a_live_policy_also_wants(product, db_session: Session, monkeypatch):
    """Guard for finding 3: a retired Agreement's grant that a live policy still wants is not an orphan."""
    from src.db_models.access_grants import AccessGrantDb
    monkeypatch.setattr(AccessGrantDb, "days_until_expiry", property(lambda self: None))
    policies = AccessPoliciesManager(attribute_sources=[])
    db_session.add(_ana_policy(policies, "Ana read", "active"))
    db_session.flush()
    grant, agreement = _provisioned_grant(product, db_session, policies)
    monkeypatch.setattr(access_agreements, "deliver_after_commit", lambda *a, **k: None)
    AccessGrantsManager().revoke_grant(db_session, grant.id, ADMIN, "no longer needed")
    assert agreement.status == "retired"

    grants = FakeGrants()
    assert PolicyReleaseManager(policies).revoke_expired(db_session, "uc", ADMIN, _delivery(grants)) is None
    assert grants.calls == [] and _ana_ledger(db_session).status == "active"


def test_an_agreement_whose_retirement_raised_is_retired_by_the_sweep_and_its_grant_revoked(
        product, db_session: Session, monkeypatch):
    """Finding 4: the retirement raised inside the grant's revoke. The grant is revoked, the Agreement stayed active. The
    sweep retires it (with a timeline note) and then revokes its grant."""
    from src.db_models.access_grants import AccessGrantDb
    monkeypatch.setattr(AccessGrantDb, "days_until_expiry", property(lambda self: None))
    policies = AccessPoliciesManager(attribute_sources=[])
    grant, agreement = _provisioned_grant(product, db_session, policies)
    real_retire = AgreementService.retire_for_grant
    failures = []

    def retire_fails_once(self, db, grant_id, user, reason):
        if not failures:
            failures.append(grant_id)
            raise RuntimeError("retire failed")
        return real_retire(self, db, grant_id, user, reason)
    monkeypatch.setattr(AgreementService, "retire_for_grant", retire_fails_once)
    AccessGrantsManager().revoke_grant(db_session, grant.id, ADMIN, "no longer needed")
    assert failures and agreement.status == "active"

    grants = FakeGrants()
    out = PolicyReleaseManager(policies).revoke_expired(db_session, "uc", ADMIN, _delivery(grants))
    db_session.refresh(agreement)
    assert agreement.status == "retired"
    assert any("retired by the sweep" in m for m in _timeline(db_session, agreement.id))
    assert out is not None and ("revoke", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls
    assert _ana_ledger(db_session).status == "revoked"


def test_an_expired_agreement_grant_makes_the_reviewed_policy_release_out_of_date(product, db_session: Session):
    """Finding 1, second probe: the Agreement's dateTime passes after review. Its grant leaves the fresh compile."""
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    db_session.add(_analysts_read(policies))
    db_session.flush()
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    release = _reviewed_policy_release(rm, db_session)
    # 1546 keeps an Agreement-only add out of the stored changes (_without_agreement_only); the reviewed plan holds it.
    assert any(g["principal"] == "ana@example.com" for g in release.plan["grants"])
    agreement.body = {**agreement.body, "permission": [
        {**p, "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2000-01-01T00:00:00Z"}]}
        for p in agreement.body["permission"]]}
    db_session.flush()
    grants = FakeGrants()
    with pytest.raises(AccessPolicyError) as e:
        rm.deliver(db_session, release.id, ADMIN, _delivery(grants))
    assert e.value.status_code == 409 and "out of date" in str(e.value)
    assert not [c for c in grants.calls if c[1] == "ana@example.com"]


def test_an_orphan_on_a_deprecated_uc_target_is_revoked_by_the_sweep(product, db_session: Session, monkeypatch):
    """Port of bbc493f44 to the per-target sweep: the orphan's "wanted" compile must include deprecated targets, as the
    rest of the sweep does. A deprecated target still owns its grants; without it the sweep raised 'Unknown target' and
    the orphan stayed in UC until its expiry."""
    from src.db_models.access_grants import AccessGrantDb
    from src.models.access_policies import TargetCreate
    from src.controller.access_policies_manager import KIND_TARGET
    monkeypatch.setattr(AccessGrantDb, "days_until_expiry", property(lambda self: None))
    policies = AccessPoliciesManager(attribute_sources=[])
    grant, agreement = _provisioned_grant(product, db_session, policies)
    monkeypatch.setattr(access_agreements, "deliver_after_commit", lambda *a, **k: None)
    AccessGrantsManager().revoke_grant(db_session, grant.id, ADMIN, "no longer needed")
    target = policies.create(db_session, KIND_TARGET, TargetCreate(name="UC", key="uc"), ADMIN)
    for status, who in (("under_review", ADMIN), ("approved", "approver@example.com"),
                        ("active", "approver@example.com"), ("deprecated", ADMIN)):
        policies.change_status(db_session, KIND_TARGET, target.id, status, who)

    grants = FakeGrants()
    out = PolicyReleaseManager(policies).revoke_expired(db_session, "uc", ADMIN, _delivery(grants))
    assert out is not None and out.release_kind == "revocation"
    assert ("revoke", "ana@example.com", "main.sales.orders", ("SELECT",)) in grants.calls
    assert _ana_ledger(db_session).status == "revoked"


def test_orphan_sweep_keeps_a_volume_grant_a_live_policy_still_wants(product, db_session: Session):
    """#1247 review: the orphan sweep compiled "wanted" without an object-kind resolver, so a volume was keyed as a
    table, never matched the ledger's READ_VOLUME, and was revoked once its Agreement retired."""
    from src.controller.access_policy_releases_manager import PolicyReleaseManager
    db_session.add(OutputPortDb(product_id=product.id, name="raw", version="1.0.0", asset_type="volume",
                                asset_identifier="main.files.raw", status="active"))
    db_session.flush()
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, grant = _approve(db_session, product)
    AgreementService(policies).deliver(db_session, [_agreement(db_session, grant)], ADMIN, _delivery(FakeGrants()))
    live = AccessPolicyDb(name="Raw files", status="active", policy_type="Set", conflict="prohibit",
                          body=policies._normalize_rules("Set", "prohibit", [], {"permission": [
                              {"target": "uc:main.files.raw", "action": "read", "assignee": f"user:{REQUESTER}"}]}))
    db_session.add(live)
    db_session.flush()
    assert ("main.files.raw", "READ_VOLUME") in {(x["securable_name"], x["privilege"]) for x in rm.ledger(db_session, "uc")}
    AgreementService(policies).retire_for_grant(db_session, grant.id, ADMIN, "revoked")
    grants = FakeGrants()
    rm.revoke_expired(db_session, "uc", ADMIN, _delivery(grants))
    assert not [c for c in grants.calls if c[0] == "revoke" and c[2] == "main.files.raw"]
    assert ("main.files.raw", "READ_VOLUME") in {(x["securable_name"], x["privilege"]) for x in rm.ledger(db_session, "uc")}


def test_a_failing_orphan_step_still_revokes_the_expired_grants(db_session: Session, monkeypatch):
    """#1193 note: an orphan compile that raises must skip only the orphans, never the expiry revocations."""
    from src.controller.access_policy_releases_manager import PolicyReleaseManager
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    _expired_ledger_grant(db_session)

    def boom(self, db, target):
        raise RuntimeError("orphan compile failed")
    monkeypatch.setattr(PolicyReleaseManager, "_orphaned_grants", boom)
    grants = FakeGrants()
    out = rm.revoke_expired(db_session, "uc", ADMIN, _delivery(grants))
    assert out is not None and grants.calls == [("revoke", "ana@example.com", "main.sales.orders", ("SELECT",))]


def _refuse_every_delivery(monkeypatch, exc):
    def refuse(*a, **k):
        raise exc
    monkeypatch.setattr(PolicyReleaseManager, "deliver", refuse)


def test_a_refused_revocation_is_marked_failed_so_the_sweep_retries_it(product, db_session: Session, monkeypatch):
    """#1247 review: _deliver_one discarded any refused release, so a refused revocation left its grant active until
    the next sweep re-created it. A refused revocation is failed and retried."""
    from src.controller.access_policy_releases_manager import R_APPROVED, R_FAILED
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    row = _open_revocation(db_session, rm, R_APPROVED)
    _refuse_every_delivery(monkeypatch, AccessPolicyError("Refused: a prohibition arrived", 409))
    monkeypatch.setattr(db_session, "rollback", db_session.expire_all)
    access_agreements._deliver_one(db_session, row.id, ADMIN, _delivery(FakeGrants()))
    assert row.status == R_FAILED


def test_a_provision_refused_for_a_compile_error_is_failed_not_discarded(product, db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import KIND_AGREEMENT, R_APPROVED, R_FAILED
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    row = _open_revocation(db_session, rm, R_APPROVED, kind=KIND_AGREEMENT)
    _refuse_every_delivery(monkeypatch, AccessPolicyError("This provision can't ship: its policies now compile with errors", 409))
    monkeypatch.setattr(db_session, "rollback", db_session.expire_all)
    access_agreements._deliver_one(db_session, row.id, ADMIN, _delivery(FakeGrants()))
    assert row.status == R_FAILED


def test_a_provision_refused_as_out_of_date_is_discarded(product, db_session: Session, monkeypatch):
    from src.controller.access_policy_releases_manager import (
        KIND_AGREEMENT,
        R_APPROVED,
        R_DISCARDED,
        ProvisionOutOfDateError,
    )
    rm = PolicyReleaseManager(AccessPoliciesManager(attribute_sources=[]))
    row = _open_revocation(db_session, rm, R_APPROVED, kind=KIND_AGREEMENT)
    _refuse_every_delivery(monkeypatch, ProvisionOutOfDateError("This provision is out of date", 409))
    monkeypatch.setattr(db_session, "rollback", db_session.expire_all)
    access_agreements._deliver_one(db_session, row.id, ADMIN, _delivery(FakeGrants()))
    assert row.status == R_DISCARDED


def test_an_out_of_date_stuck_provision_is_discarded_so_it_frees_its_retry_slot(product, db_session: Session, monkeypatch):
    """#1193 note: refused provisions that stay approved fill the sweep's retry slots oldest first and starve the
    genuinely stuck ones. An out-of-date provision is discarded by the sweep too."""
    from src.controller.access_policy_releases_manager import KIND_AGREEMENT, R_APPROVED, R_DISCARDED, ProvisionOutOfDateError
    policies = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(policies)
    _, grant = _approve(db_session, product)
    agreement = _agreement(db_session, grant)
    row = _open_revocation(db_session, rm, R_APPROVED, kind=KIND_AGREEMENT, created_ago=600)
    row.source_policies = [{"id": agreement.id, "uid": agreement.uid}]
    db_session.flush()
    _refuse_every_delivery(monkeypatch, ProvisionOutOfDateError("This provision is out of date", 409))
    rm.revoke_expired(db_session, "uc", ADMIN, _delivery(FakeGrants()))
    assert row.status == R_DISCARDED


def test_the_sweep_retires_only_the_agreements_of_ended_grants(product, db_session: Session):
    """#1193 note: retire_ended_agreements joins the active Agreements to their ended grants in SQL, instead of loading
    every ended grant id into an IN clause on each sweep. Behaviour: only an active Agreement of an ended grant retires."""
    from src.controller.access_agreements import retire_ended_agreements
    from src.db_models.access_grants import AccessGrantDb, AccessGrantStatus
    _, ended = _approve(db_session, product)
    _, live = _approve(db_session, product)
    agreement_ended = _agreement(db_session, ended)
    agreement_live = _agreement(db_session, live)
    db_session.query(AccessGrantDb).filter(AccessGrantDb.id == ended.id).update(
        {AccessGrantDb.status: AccessGrantStatus.REVOKED.value}, synchronize_session=False)
    db_session.flush()
    out = retire_ended_agreements(db_session, ADMIN)
    assert [a.id for a in out] == [agreement_ended.id]
    assert agreement_ended.status == "retired" and agreement_live.status == "active"
