"""Duties on Agreements: the grantee accepts the terms, then the access compiles (Phase 3)."""
import uuid

import pytest
from sqlalchemy.orm import Session

from src.controller import access_agreements
from src.controller.access_grants_manager import AccessGrantsManager
from src.controller.access_policies_manager import (
    KIND_POLICY,
    AccessPoliciesManager,
    AccessPolicyError,
)
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.db_models.access_grants import AccessGrantRequestDb
from src.db_models.access_policies import AccessPolicyDb
from src.db_models.data_products import DataProductDb, OutputPortDb
from src.models.access_grants import AccessGrantHandlePayload
from src.models.access_policies import AccessPolicyCreate, CheckAccessRequest

OWNER, APPROVER, GRANTEE = "owner@example.com", "approver@example.com", "ana@example.com"


@pytest.fixture
def policies():
    return AccessPoliciesManager(attribute_sources=[])


def _agreement_with_duties(policies, db_session: Session, duties):
    dp = DataProductDb(id=str(uuid.uuid4()), name="Sales", version="1.0.0", status="active")
    db_session.add(dp)
    db_session.flush()
    db_session.add(OutputPortDb(product_id=dp.id, name="orders", version="1.0.0", asset_type="table",
                                asset_identifier="main.sales.orders", status="active"))
    offer = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Terms", policy_type="Offer", subject_entity_type="data_product", subject_entity_id=dp.id,
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}",
                               "duty": duties}]}), OWNER)
    for st, who in (("under_review", OWNER), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db_session, KIND_POLICY, offer.id, st, who)
    req = AccessGrantRequestDb(requester_email=GRANTEE, entity_type="data_product", entity_id=dp.id, entity_name="Sales",
                               requested_duration_days=30, permission_level="READ", status="pending")
    db_session.add(req)
    db_session.flush()
    _, grant = AccessGrantsManager().handle_request(db_session, APPROVER, AccessGrantHandlePayload(request_id=req.id, approved=True))
    return db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()


@pytest.fixture
def agreement(policies, db_session: Session):
    return _agreement_with_duties(policies, db_session, [{"action": "ontos:acknowledgeTerms"}, {"action": "ontos:recertify"}])


def _select(policies, db):
    plan = PolicyReleaseManager(policies).compile(db, "uc")["plan"]
    return [g for g in plan["grants"] if g["privilege"] == "SELECT"]


def test_open_duties_gate_the_grant_and_the_grantee_is_notified(policies, agreement, db_session: Session):
    from src.db_models.notifications import NotificationDb
    assert _select(policies, db_session) == []
    status = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, GRANTEE, False, access_agreements._terms(db_session, agreement))}
    assert status["ontos:acknowledgeTerms"]["can_fulfill"] and not status["ontos:recertify"]["can_fulfill"]
    assert db_session.query(NotificationDb).filter(NotificationDb.recipient == GRANTEE).count() == 1


def test_only_the_grantee_accepts_terms_and_only_admins_fulfil_the_rest(policies, agreement, db_session: Session):
    with pytest.raises(AccessPolicyError) as e:
        access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", APPROVER, True)
    assert e.value.status_code == 403
    with pytest.raises(AccessPolicyError) as e:
        access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", GRANTEE, False)
    assert e.value.status_code == 403
    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", "Ana@Example.com", False, "I accept")
    with pytest.raises(AccessPolicyError):
        access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)


def test_fulfilled_duties_make_the_grant_compile_and_check_access_allow(policies, agreement, db_session: Session):
    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    req = CheckAccessRequest(principal=GRANTEE, action="read", asset="uc:main.sales.orders", resolve_business_roles=False)
    assert policies.check_access(db_session, req)["verdict"] == "conditional"  # recertify still open
    assert _select(policies, db_session) == []
    access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", APPROVER, True)
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]
    assert policies.check_access(db_session, req)["verdict"] == "allow"


def _legacy_record(db, agreement, action, by, party=None):
    """A fulfilment recorded against the Agreement's current terms; ``party`` omitted = pre-#1195 / pre-#1777."""
    from src.common import odrl
    rec = {"action": action, "fulfilled_by": by, "note": None, "fulfilled_at": "2026-12-01T00:00:00Z",
           "terms_hash": odrl.terms_hash(access_agreements._terms(db, agreement)), "terms_version": agreement.version}
    if party is not None:
        rec["party"] = party
    agreement.fulfilled_duties = [*(agreement.fulfilled_duties or []), rec]
    db.flush()


def _status(db, agreement, viewer):
    return {d["action"]: d for d in access_agreements.duty_status(db, agreement, viewer, False)}


def test_a_stamped_inform_unlocks_only_its_grantee_on_a_multi_permission_agreement(policies, db_session: Session):
    """Only one permission carries inform; the other user's permission has no duty. The migration stamps the
    pre-#1777 admin record with the grantee, so the grantee's inform is done and Bob's permission is untouched."""
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}",
         "duty": [{"action": "inform"}]},
        {"target": "uc:main.sales.customers", "action": "read", "assignee": f"user:{BOB}"},
    ])
    _legacy_record(db_session, agreement, "inform", APPROVER, party=f"user:{GRANTEE}")
    status = _status(db_session, agreement, GRANTEE)
    assert status["inform"]["fulfilled"] and [p["party"] for p in status["inform"]["parties"]] == [f"user:{GRANTEE}"]


def test_an_unstamped_legacy_inform_does_not_unlock_a_user_permission(policies, db_session: Session):
    """Ambiguous (several user assignees, or unmigrated): the record is unattributed, so nobody's inform is done."""
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}", "duty": [{"action": "inform"}]},
        {"target": "uc:main.sales.customers", "action": "read", "assignee": f"user:{BOB}", "duty": [{"action": "inform"}]},
    ])
    _legacy_record(db_session, agreement, "inform", APPROVER)
    status = _status(db_session, agreement, GRANTEE)
    assert not status["inform"]["fulfilled"] and status["inform"]["can_fulfill"]


def test_a_legacy_admin_inform_keeps_counting_for_a_group_permission(policies, db_session: Session):
    """#1777 refuses new group consumer duties, but one saved before it is grandfathered: its party-less legacy
    inform still counts for the group permission (not revoking a live grant), and it's never fulfilled per party."""
    from src.common import odrl
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}"}])
    agreement.body = {"permission": [{"assigner": f"user:{OWNER}", "target": "uc:main.sales.orders", "action": "read",
                                      "assignee": "group:finance", "duty": [{"action": "inform"}]}]}
    db_session.flush()
    _legacy_record(db_session, agreement, "inform", APPROVER)
    status = _status(db_session, agreement, GRANTEE)
    assert status["inform"]["fulfilled"] and status["inform"]["parties"][0]["fulfilled"]
    assert odrl._duties_done_for({"assignee": "group:finance"}, {"fulfilledDuties": ["inform"]}) == {"inform"}


def test_an_acknowledgement_from_a_non_assignee_does_not_count(policies, db_session: Session):
    """acknowledgeTerms is the assignee's own acceptance: a party-less record made by someone else is no one's."""
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}", "duty": _ACK}])
    _legacy_record(db_session, agreement, "ontos:acknowledgeTerms", BOB)
    status = _status(db_session, agreement, GRANTEE)
    assert not status["ontos:acknowledgeTerms"]["fulfilled"] and status["ontos:acknowledgeTerms"]["can_fulfill"]


def test_a_pre_1195_acceptance_without_a_party_key_is_its_fulfillers(policies, db_session: Session):
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}", "duty": _ACK}])
    _legacy_record(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE.upper())
    assert _status(db_session, agreement, GRANTEE)["ontos:acknowledgeTerms"]["fulfilled"]


def test_a_set_parents_inform_is_attributed_by_the_stamped_party(policies, db_session: Session):
    """Inherited from an active Set whose inform permission names Bob: only Bob's acceptance counts, not Ana's."""
    parent = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Set terms", policy_type="Set",
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assignee": f"user:{BOB}",
                                "duty": [{"action": "inform"}]}]}), OWNER)
    _activate(policies, db_session, parent)
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}"},
        {"target": "uc:main.sales.customers", "action": "read", "assignee": f"user:{BOB}"},
    ], inherit_from=[parent.uid])
    _legacy_record(db_session, agreement, "inform", APPROVER, party=f"user:{BOB}")
    assert [p["party"] for p in _status(db_session, agreement, GRANTEE)["inform"]["parties"]] == [f"user:{BOB}"]
    assert _status(db_session, agreement, BOB)["inform"]["fulfilled"]


def test_duties_only_on_agreements(policies, db_session: Session):
    s = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="S", rules={"permission": [{"target": "uc:x", "action": "read", "duty": [{"action": "inform"}]}]}), OWNER)
    with pytest.raises(AccessPolicyError):
        access_agreements.fulfill_duty(db_session, s, "inform", OWNER, True)


# ------------------------------------------------------------ /review findings (P3c)

def test_admin_cannot_fulfil_admin_duties_on_their_own_agreement(policies, agreement, db_session: Session):
    with pytest.raises(AccessPolicyError) as e:
        access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", GRANTEE, True)
    assert e.value.status_code == 403


def test_duty_actions_are_normalized_and_labelled(policies, agreement, db_session: Session):
    access_agreements.fulfill_duty(db_session, agreement, "acknowledgeTerms", GRANTEE, False)
    status = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, GRANTEE, False, access_agreements._terms(db_session, agreement))}
    assert status["ontos:acknowledgeTerms"]["fulfilled"] and status["ontos:acknowledgeTerms"]["label"] == "Acknowledge terms"


@pytest.mark.parametrize("duty", ["attribute", "inform", "odrl:attribute"])
def test_consumer_side_duties_fall_to_the_grantee(policies, db_session: Session, duty):
    """#1777: attribute / inform are performed by the grantee: an Offer carrying them activates, only the
    grantee can fulfil them (an admin can't), and the fulfilment is keyed to the grantee's party."""
    agreement = _agreement_with_duties(policies, db_session, [{"action": duty}])
    key = duty.split(":")[-1]
    status = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, GRANTEE, False, access_agreements._terms(db_session, agreement))}
    assert status[key]["fulfilled_by_assignee_only"] and status[key]["can_fulfill"]
    with pytest.raises(AccessPolicyError) as e:
        access_agreements.fulfill_duty(db_session, agreement, duty, APPROVER, True)
    assert e.value.status_code == 403 and e.value.code == "duty_assignee_only"
    access_agreements.fulfill_duty(db_session, agreement, duty, GRANTEE, False)
    assert agreement.fulfilled_duties[-1]["action"] == key and agreement.fulfilled_duties[-1]["party"] == f"user:{GRANTEE}"
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]


def test_notification_uses_the_stored_email_case(policies, db_session: Session):
    from src.db_models.notifications import NotificationDb
    agreement = AccessPolicyDb(name="A", status="active", policy_type="Agreement", conflict="prohibit", body={
        "permission": [{"target": "uc:x.y.z", "action": "read", "assignee": "user:Ana.Smith@Corp.com",
                        "duty": [{"action": "ontos:acknowledgeTerms"}]}]})
    db_session.add(agreement)
    db_session.flush()
    access_agreements._notify_open_duties(db_session, agreement)
    assert db_session.query(NotificationDb).filter(NotificationDb.recipient == "Ana.Smith@Corp.com").count() == 1


def test_a_failing_notification_does_not_hide_the_agreement(policies, db_session: Session, monkeypatch):
    monkeypatch.setattr(access_agreements, "duty_status", lambda *a, **k: (_ for _ in ()).throw(TypeError("bad body")))
    access_agreements._notify_open_duties(db_session, AccessPolicyDb(name="A", body={}))  # must not raise


# ------------------------------------------------------------ #1195 review: per party, inherited, edited terms

BOB, STEWARD, EDITOR = "bob@example.com", "steward@example.com", "editor@example.com"
_ACK = [{"action": "ontos:acknowledgeTerms"}]


def _activate(policies, db, row, author=OWNER, reviewer=STEWARD):
    for st, who in (("under_review", author), ("approved", reviewer), ("active", reviewer)):
        policies.change_status(db, KIND_POLICY, row.id, st, who)
    return row


def _hand_agreement(policies, db, permissions, inherit_from=None):
    permissions = [{"assigner": f"user:{OWNER}", **p} for p in permissions]
    row = policies.create(db, KIND_POLICY, AccessPolicyCreate(
        name="Hand-made", policy_type="Agreement", inherit_from=inherit_from or [],
        rules={"permission": permissions}), OWNER)
    return _activate(policies, db, row)


def _offer(policies, db, duties):
    offer = policies.create(db, KIND_POLICY, AccessPolicyCreate(
        name="Baseline terms", policy_type="Offer",
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}",
                               "duty": duties}]}), OWNER)
    return _activate(policies, db, offer)


def test_inherited_duties_are_listed_and_fulfilled_per_party(policies, db_session: Session):
    """duty_status reads the resolved terms (an inherited duty is listed and can be fulfilled) and keeps
    each party's acceptance apart: Ana's doesn't mark Bob's as done, nor unlock Bob's grant."""
    offer = _offer(policies, db_session, _ACK + [{"action": "ontos:recertify"}])
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}"},
        {"target": "uc:main.sales.customers", "action": "read", "assignee": f"user:{BOB}"},
    ], inherit_from=[offer.uid])
    status = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, GRANTEE, False, access_agreements._terms(db_session, agreement))}
    assert set(status) == {"ontos:acknowledgeTerms", "ontos:recertify"}  # inherited from the Offer
    assert [p["party"] for p in status["ontos:acknowledgeTerms"]["parties"]] == [f"user:{GRANTEE}", f"user:{BOB}"]

    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", APPROVER, True)  # inherited admin duty
    as_ana = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, GRANTEE, False, access_agreements._terms(db_session, agreement))}
    as_bob = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, BOB, False, access_agreements._terms(db_session, agreement))}
    as_admin = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, APPROVER, True, access_agreements._terms(db_session, agreement))}
    assert as_ana["ontos:acknowledgeTerms"]["fulfilled"] and not as_ana["ontos:acknowledgeTerms"]["can_fulfill"]
    assert not as_bob["ontos:acknowledgeTerms"]["fulfilled"] and as_bob["ontos:acknowledgeTerms"]["can_fulfill"]
    assert not as_admin["ontos:acknowledgeTerms"]["fulfilled"]  # not every party has accepted
    assert access_agreements.open_duties(db_session, agreement) == ["ontos:acknowledgeTerms"]
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]

    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", BOB, False)
    assert access_agreements.open_duties(db_session, agreement) == []
    assert sorted(g["principal"] for g in _select(policies, db_session)) == sorted([BOB, GRANTEE])


def test_a_group_party_can_never_accept(policies, db_session: Session):
    """A stored policy from before #1777 (a consumer-side duty on a group) still never unlocks the group."""
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}", "duty": _ACK}])
    agreement.body = policies._normalize_rules("Agreement", agreement.conflict, [], {"permission": [
        {"target": "uc:main.sales.orders", "action": "read", "assigner": f"user:{OWNER}",
         "assignee": f"user:{GRANTEE}", "duty": _ACK},
        {"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}",
         "assignee": "group:contractors", "duty": _ACK}]})  # written directly: the save path refuses it
    db_session.flush()
    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    ack = access_agreements.duty_status(db_session, agreement, APPROVER, True, access_agreements._terms(db_session, agreement))[0]
    assert not ack["fulfilled"]
    assert {p["party"]: p["can_be_fulfilled"] for p in ack["parties"]} == {f"user:{GRANTEE}": True, "group:contractors": False}
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]


@pytest.mark.parametrize("assignee", ["group:contractors", "sp:etl-bot", "contractors"])
@pytest.mark.parametrize("duty", ["ontos:acknowledgeTerms", "attribute", "inform"])
def test_a_consumer_side_duty_on_a_group_or_sp_is_refused_at_save(policies, db_session: Session, assignee, duty):
    """#1777: only a user can fulfil a consumer-side duty, so a permission for a group or service principal
    carrying one is refused when it is saved (fail closed), with a coded error."""
    with pytest.raises(AccessPolicyError) as exc:
        policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
            name="Group terms", policy_type="Set",
            rules={"permission": [{"target": "uc:main.sales", "action": "read", "assignee": assignee,
                                   "duty": [{"action": duty}]}]}), OWNER)
    assert exc.value.code == "party_duty_needs_user"
    assert exc.value.params == {"action": duty, "assignee": assignee}
    assert exc.value.status_code == 400


def test_a_consumer_side_duty_on_a_group_is_refused_on_update_and_validate(policies, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    row = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Group read", policy_type="Set",
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:contractors",
                               "duty": [{"action": "ontos:recertify"}]}]}), OWNER)  # an admin duty is fine
    bad = {"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:contractors",
                           "duty": [{"action": "ontos:recertify"}, {"action": "attribute"}]}]}
    with pytest.raises(AccessPolicyError) as exc:
        policies.update(db_session, KIND_POLICY, row.id, AccessPolicyUpdate(rules=bad), OWNER)
    assert exc.value.code == "party_duty_needs_user"
    issues = policies.validate_body(db_session, "Set", None, [], bad)
    assert [(i["code"], i["path"]) for i in issues if i["severity"] == "error"] == [
        ("party_duty_needs_user", "permission[0].duty[1]")]


def test_a_user_or_open_permission_keeps_its_consumer_side_duties(policies, db_session: Session):
    for assignee in (f"user:{GRANTEE}", GRANTEE, None):
        rule = {"target": "uc:main.sales", "action": "read", "duty": [{"action": "attribute"}, {"action": "inform"}]}
        if assignee:
            rule["assignee"] = assignee
        policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
            name=f"Terms {assignee}", policy_type="Set", rules={"permission": [rule]}), OWNER)


def test_an_inherited_consumer_side_duty_on_a_group_is_refused(policies, db_session: Session):
    """The check runs on the resolved terms: a group Agreement inheriting an Offer's acceptance duty is refused."""
    offer = _offer(policies, db_session, _ACK)
    with pytest.raises(AccessPolicyError) as exc:
        policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
            name="Group agreement", policy_type="Agreement", inherit_from=[offer.uid],
            rules={"permission": [{"target": "uc:main.sales.orders", "action": "read", "assigner": f"user:{OWNER}",
                                   "assignee": "group:contractors"}]}), OWNER)
    assert exc.value.code == "party_duty_needs_user"
    assert exc.value.params["assignee"] == "group:contractors"


def test_edited_terms_void_earlier_acceptances(policies, agreement, db_session: Session):
    """Acceptance is keyed to the terms: after the rules change (here: a second table), the grantee
    has to accept again before anything compiles — and is asked to."""
    from src.db_models.notifications import NotificationDb
    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", APPROVER, True)
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]
    notified = db_session.query(NotificationDb).filter(NotificationDb.recipient == GRANTEE).count()

    for st in ("needs_review", "under_review", "draft"):
        policies.change_status(db_session, KIND_POLICY, agreement.id, st, STEWARD)
    rules = dict(agreement.body)
    extra = {**rules["permission"][0], "target": "uc:main.hr.salaries"}
    from src.models.access_policies import AccessPolicyUpdate
    policies.update(db_session, KIND_POLICY, agreement.id,
                    AccessPolicyUpdate(rules={**rules, "permission": rules["permission"] + [extra]}), EDITOR)
    _activate(policies, db_session, agreement, author=EDITOR)

    assert _select(policies, db_session) == []  # neither the old nor the new table: the acceptance is void
    status = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, GRANTEE, False, access_agreements._terms(db_session, agreement))}
    assert not status["ontos:acknowledgeTerms"]["fulfilled"] and status["ontos:acknowledgeTerms"]["can_fulfill"]
    assert not status["ontos:recertify"]["fulfilled"]  # the admin side has to re-certify the new terms too
    assert db_session.query(NotificationDb).filter(NotificationDb.recipient == GRANTEE).count() == notified + 1
    req = CheckAccessRequest(principal=GRANTEE, action="read", asset="uc:main.hr.salaries", resolve_business_roles=False)
    assert policies.check_access(db_session, req)["verdict"] != "allow"

    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", APPROVER, True)
    assert {g["securable_name"] for g in _select(policies, db_session)} == {"main.sales.orders", "main.hr.salaries"}


def test_an_edited_inherited_offer_voids_the_acceptance(policies, db_session: Session):
    offer = _offer(policies, db_session, _ACK)
    agreement = _hand_agreement(policies, db_session, [
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}"}], inherit_from=[offer.uid])
    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]
    # A new active version of the Offer with stricter terms.
    v2 = policies.create_new_version(db_session, KIND_POLICY, offer.id, "2.0.0", "stricter", OWNER)
    from src.models.access_policies import AccessPolicyUpdate
    policies.update(db_session, KIND_POLICY, v2.id, AccessPolicyUpdate(rules={
        "permission": offer.body["permission"],
        "prohibition": [{"target": "uc:main.sales.customers", "action": "read", "assigner": f"user:{OWNER}"}]}), OWNER)
    _activate(policies, db_session, v2)
    assert _select(policies, db_session) == []
    assert access_agreements.open_duties(db_session, agreement) == ["ontos:acknowledgeTerms"]


def test_a_new_version_with_the_same_terms_keeps_the_acceptance(policies, agreement, db_session: Session):
    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", APPROVER, True)
    v2 = policies.create_new_version(db_session, KIND_POLICY, agreement.id, "1.1.0", "same terms", EDITOR)
    _activate(policies, db_session, v2, author=EDITOR)
    assert access_agreements.open_duties(db_session, v2) == []
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]


def test_extending_an_agreement_to_a_published_port_keeps_accepted_terms(policies, agreement, db_session: Session):
    """#1193 decision: a port published after the grant extends the Agreement; the grantee's acceptance and the
    admin's recertification were for the same deal, so they still count (the new table is granted too)."""
    access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    access_agreements.fulfill_duty(db_session, agreement, "ontos:recertify", APPROVER, True)
    assert [g["securable_name"] for g in _select(policies, db_session)] == ["main.sales.orders"]
    product_id = db_session.query(AccessGrantRequestDb).filter(AccessGrantRequestDb.requester_email == GRANTEE).one().entity_id
    db_session.add(OutputPortDb(product_id=product_id, name="returns", version="1.0.0", asset_type="table",
                                asset_identifier="main.sales.returns", status="active"))
    db_session.flush()
    assert access_agreements.on_product_ports_changed(db_session, product_id, OWNER) == [agreement]
    assert access_agreements.open_duties(db_session, agreement) == []
    assert sorted(g["securable_name"] for g in _select(policies, db_session)) == ["main.sales.orders", "main.sales.returns"]


# ------------------------------------------------------------ #1777: consumer-side duties

@pytest.mark.parametrize("action", ["attribute", "inform"])
def test_consumer_side_duties_are_fulfilled_by_the_grantee_not_an_admin(policies, db_session: Session, action):
    agreement = _agreement_with_duties(policies, db_session, [{"action": action}])
    status = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, GRANTEE, False, access_agreements._terms(db_session, agreement))}
    assert status[action]["can_fulfill"], "the grantee must be able to fulfil a consumer-side duty"
    admin = {d["action"]: d for d in access_agreements.duty_status(db_session, agreement, APPROVER, True, access_agreements._terms(db_session, agreement))}
    assert not admin[action]["can_fulfill"], "an admin must not fulfil a consumer-side duty for the grantee"
    access_agreements.fulfill_duty(db_session, agreement, action, GRANTEE, False, "done")


# ------------------------------------------------------------ #1778: business-readable access terms header

@pytest.mark.asyncio
async def test_agreement_for_party_carries_the_grant_facts_for_the_header(policies, db_session: Session, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from src.routes import access_policies_routes as routes

    agreement = _agreement_with_duties(policies, db_session, [{"action": "ontos:acknowledgeTerms"}])
    monkeypatch.setattr(routes, "_is_admin", AsyncMock(return_value=False))
    monkeypatch.setattr(routes, "_agreement_for_party", AsyncMock(return_value=agreement))
    out = await routes.agreement_for_party(str(agreement.id), MagicMock(), db_session,
                                           SimpleNamespace(email=GRANTEE))
    assert out["access"]["entity_name"] == "Sales"
    assert out["access"]["permission_level"] == "READ"
    assert out["access"]["expires_at"], "the expiry is needed to show 'until <date>'"


def test_attribute_duty_is_fulfilled_by_the_grantee_and_then_access_compiles(policies, db_session: Session):
    agreement = _agreement_with_duties(policies, db_session, [{"action": "attribute"}])
    assert _select(policies, db_session) == []
    access_agreements.fulfill_duty(db_session, agreement, "attribute", GRANTEE, False, "credited")
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]


def test_isaac_review_party_duty_edge_cases(policies, db_session: Session):
    """#1777 review: a metadata edit of an older policy isn't refused (only a terms edit is); an inherited duty is
    reported by validate and blocks activation even when the parent was a draft at save; a blank assignee counts
    as none; a dict action doesn't crash the check."""
    from src.common import odrl
    from src.models.access_policies import AccessPolicyUpdate

    # Older policy (written before the rule) — a name change still saves.
    legacy = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Legacy", policy_type="Set", rules={"permission": [
            {"target": "uc:main.sales", "action": "read", "assignee": "group:g", "duty": [{"action": "ontos:recertify"}]}]}), OWNER)
    legacy.body = policies._normalize_rules("Set", legacy.conflict, [], {"permission": [
        {"target": "uc:main.sales", "action": "read", "assignee": "group:g", "duty": _ACK}]})
    db_session.flush()
    assert policies.update(db_session, KIND_POLICY, legacy.id, AccessPolicyUpdate(name="Legacy renamed"), OWNER).name == "Legacy renamed"
    assert "party_duty_needs_user" in {p.code for p in policies.activation_problems(db_session, KIND_POLICY, legacy)}

    # A draft parent isn't resolved at save; once active, validate reports the inherited duty and activation refuses.
    offer = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Draft terms", policy_type="Offer",
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}", "duty": _ACK}]}), OWNER)
    child = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Group deal", policy_type="Agreement", inherit_from=[offer.uid],
        rules={"permission": [{"target": "uc:main.sales.orders", "action": "read", "assigner": f"user:{OWNER}",
                               "assignee": "group:contractors"}]}), OWNER)
    _activate(policies, db_session, offer)
    issues = policies.validate_body(db_session, "Agreement", child.conflict, [offer.uid], child.body)
    assert "party_duty_needs_user" in {i["code"] for i in issues if i["severity"] == "error"}
    assert "party_duty_needs_user" in {p.code for p in policies.activation_problems(db_session, KIND_POLICY, child)}

    assert odrl.party_duty_issues({"permission": [{"assignee": "  ", "duty": _ACK}]}) == []
    assert odrl.party_duty_issues({"permission": [{"assignee": "group:g", "duty": [{"action": {"x": 1}}]}]}) == []


# ------------------------------------------------------- the terms page header (#1778)

def test_the_access_summary_says_when_a_grant_is_revoked_or_expired(policies, db_session: Session):
    """A revoked or expired grant reads as ended: its state is carried so the page doesn't say 'until <date>'."""
    from datetime import datetime, timedelta, timezone

    from src.db_models.access_grants import AccessGrantDb
    agreement = _agreement_with_duties(policies, db_session, [{"action": "ontos:acknowledgeTerms"}])
    grant = db_session.query(AccessGrantDb).filter(AccessGrantDb.id == uuid.UUID(agreement.access_grant_id)).one()
    assert access_agreements.agreement_access_summary(db_session, agreement)["status"] == "active"
    grant.status = "revoked"
    db_session.flush()
    assert access_agreements.agreement_access_summary(db_session, agreement)["status"] == "revoked"
    grant.status = "active"
    grant.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.flush()
    assert access_agreements.agreement_access_summary(db_session, agreement)["status"] == "expired"


def test_the_access_summary_names_the_product_and_survives_a_bad_grant_reference(policies, db_session: Session):
    """No grant name: the product's name (never the requester's or a raw id). A reference that isn't a UUID: no grant (no 500)."""
    from src.db_models.access_grants import AccessGrantDb
    agreement = _agreement_with_duties(policies, db_session, [{"action": "ontos:acknowledgeTerms"}])
    grant = db_session.query(AccessGrantDb).filter(AccessGrantDb.id == uuid.UUID(agreement.access_grant_id)).one()
    grant.entity_name = None
    db_session.flush()
    summary = access_agreements.agreement_access_summary(db_session, agreement)
    assert summary["entity_name"] == "Sales" and summary["permission_level"] == "READ"
    agreement.access_grant_id = "not-a-uuid"
    assert access_agreements.agreement_access_summary(db_session, agreement) is None
    agreement.access_grant_id = None
    assert access_agreements.agreement_access_summary(db_session, agreement) is None


def _status(db, agreement, viewer):
    return {d["action"]: d for d in access_agreements.duty_status(db, agreement, viewer, False,
                                                                  access_agreements._terms(db, agreement))}


def test_the_access_summary_serialises_an_aware_expiry_for_a_naive_store(policies, db_session: Session):
    """A store that hands back a naive expires_at is read as UTC: the offset is in the serialised instant."""
    from datetime import datetime, timedelta, timezone

    from src.db_models.access_grants import AccessGrantDb
    agreement = _agreement_with_duties(policies, db_session, [{"action": "ontos:acknowledgeTerms"}])
    grant = db_session.query(AccessGrantDb).filter(AccessGrantDb.id == uuid.UUID(agreement.access_grant_id)).one()
    grant.expires_at = (datetime.now(timezone.utc) + timedelta(days=5)).replace(tzinfo=None)
    db_session.flush()
    summary = access_agreements.agreement_access_summary(db_session, agreement)
    assert summary["status"] == "active"
    assert summary["expires_at"].endswith("+00:00")
    assert datetime.fromisoformat(summary["expires_at"]) == grant.expires_at.replace(tzinfo=timezone.utc)


def test_an_ended_grant_closes_its_duties_before_the_expiry_job_runs(policies, db_session: Session):
    """The grant expired but the Agreement is still active: its duties are not fulfillable, server side."""
    from datetime import datetime, timedelta, timezone

    from src.db_models.access_grants import AccessGrantDb
    agreement = _agreement_with_duties(policies, db_session, [{"action": "ontos:acknowledgeTerms"}])
    grant = db_session.query(AccessGrantDb).filter(AccessGrantDb.id == uuid.UUID(agreement.access_grant_id)).one()
    assert _status(db_session, agreement, GRANTEE)["ontos:acknowledgeTerms"]["can_fulfill"]
    grant.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.flush()
    assert agreement.status == "active"
    status = _status(db_session, agreement, GRANTEE)["ontos:acknowledgeTerms"]
    assert not status["can_fulfill"] and not status["fulfilled"]
    with pytest.raises(AccessPolicyError) as e:
        access_agreements.fulfill_duty(db_session, agreement, "ontos:acknowledgeTerms", GRANTEE, False)
    assert e.value.status_code == 409
    assert agreement.fulfilled_duties in (None, [])


def _held_notes(db_session: Session, agreement) -> list:
    from src.db_models.comments import CommentDb
    return [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == str(agreement.id)).all()]


def test_the_fulfil_route_holds_a_self_approved_agreement_in_auto_deliver(agreement, db_session: Session, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from src.common.config import get_settings
    from src.controller.access_agreements import AgreementService
    from src.models.access_policies import DutyFulfillRequest
    from src.routes import access_policies_routes as routes
    shipped = []
    monkeypatch.setattr(get_settings(), "ACCESS_AGREEMENTS_AUTO_DELIVER", True, raising=False)
    monkeypatch.setattr(access_agreements, "_delivery_service", lambda: SimpleNamespace(get_active_modes=lambda: ["direct"]))
    monkeypatch.setattr(AgreementService, "prepare_releases", lambda self, db, rows, user, **k: shipped.append(rows) or [])
    monkeypatch.setattr(access_agreements, "fulfill_duty", lambda db, row, action, email, admin, note: row)
    monkeypatch.setattr(access_agreements, "open_duties", lambda db, row: [])  # same signature as the real one

    async def party(*a, **k):
        return agreement

    async def admin(*a, **k):
        return False
    monkeypatch.setattr(routes, "_agreement_for_party", party)
    monkeypatch.setattr(routes, "_is_admin", admin)
    payload = DutyFulfillRequest(action="ontos:acknowledgeTerms")

    def fulfil(approver):
        agreement.submitted_by, agreement.approved_by = GRANTEE, approver
        asyncio.run(routes.fulfill_agreement_duty("id", SimpleNamespace(), db_session, SimpleNamespace(email=GRANTEE, username=None), payload))

    agreement.body = {**agreement.body, access_agreements.SELF_APPROVED_KEY: True}  # recorded at creation
    fulfil(f" {GRANTEE.upper()} ")  # self-approved (stripped, case-insensitive): held, with a timeline note
    assert shipped == []
    assert any("not delivered automatically" in n for n in _held_notes(db_session, agreement))
    agreement.body = {**agreement.body, access_agreements.SELF_APPROVED_KEY: False}  # an ordinary approval
    fulfil(APPROVER)  # an ordinary approval: shipped once the duties are done
    assert len(shipped) == 1


def test_acceptances_from_before_the_terms_digest_are_stamped_once_with_the_terms_in_force(
        policies, agreement, db_session: Session):
    """#1904 review: records stored before acceptance was keyed to the terms carry no terms_hash, so after the
    upgrade they'd count for nothing: the grant would compile as gated and the next release would revoke it.
    The startup backfill stamps each with the terms in force at the upgrade, once; from then on an edit voids
    them like any other. A record already keyed to other terms stays void."""
    from src.common import odrl
    agreement.fulfilled_duties = [  # as development stored them: no terms_hash, no party
        {"action": "ontos:acknowledgeTerms", "fulfilled_by": GRANTEE, "fulfilled_at": "2026-12-01T00:00:00Z", "note": None},
        {"action": "ontos:recertify", "fulfilled_by": APPROVER, "fulfilled_at": "2026-12-01T00:00:00Z", "note": None},
        {"action": "ontos:recertify", "fulfilled_by": APPROVER, "terms_hash": "older-terms"}]
    db_session.flush()
    assert _select(policies, db_session) == []

    assert policies.stamp_legacy_fulfilments(db_session) == 1
    current = odrl.terms_hash(policies._terms_doc(db_session, agreement)[0])
    assert [r.get("terms_hash") for r in agreement.fulfilled_duties] == [current, current, "older-terms"]
    assert [g["principal"] for g in _select(policies, db_session)] == [GRANTEE]
    assert policies.stamp_legacy_fulfilments(db_session) == 0  # idempotent: every startup runs it


def test_the_stamp_locks_the_rows_it_rewrites(policies, agreement, db_session: Session, monkeypatch):
    """#1904 review: another instance may record a fulfilment while the startup stamp runs; the stamp locks
    the rows (as fulfil_duty does), so it never overwrites one."""
    from sqlalchemy.orm import Query
    locked = []
    real = Query.with_for_update
    monkeypatch.setattr(Query, "with_for_update",
                        lambda self, *a, **kw: (locked.append(self.column_descriptions[0]["entity"]), real(self, *a, **kw))[1])
    agreement.fulfilled_duties = [{"action": "ontos:acknowledgeTerms", "fulfilled_by": GRANTEE}]
    db_session.flush()
    assert policies.stamp_legacy_fulfilments(db_session) == 1
    assert AccessPolicyDb in locked
