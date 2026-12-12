"""The Agreement routes a party uses (#1195 review): who may read an Agreement, and fulfilling duties.

- An assignee reads their Agreement without the Access Policies feature once it's active (or was),
  never a draft or one under review — unless they authored it or have Access Policies Read/Write.
- One party's acceptance unlocks that party's permissions, so it triggers the agreement delivery
  even while another party's acceptance is still open.
"""
import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.controller import access_agreements
from src.controller.access_policies_manager import KIND_POLICY, AccessPoliciesManager
from src.models.access_policies import AccessPolicyCreate
from src.models.users import UserInfo

OWNER, STEWARD, GRANTEE, BOB = "owner@example.com", "steward@example.com", "ana@example.com", "bob@example.com"
_ACK = [{"action": "ontos:acknowledgeTerms"}]
PERSONAS = {
    "ana": (GRANTEE, ["data-consumers"]),       # assignee, no Access Policies permission
    "bob": (BOB, ["data-consumers"]),
    "ana_steward": (GRANTEE, ["data-stewards"]),  # assignee with Access Policies Read/Write
    "stranger": ("eve@example.com", ["data-consumers"]),
    "steward": (STEWARD, ["data-stewards"]),                         # Access Policies Read/Write, not an owner
    "officer": ("officer@example.com", ["data-governance-officers"]),  # Access Policies Admin
}


@pytest.fixture
def as_persona(client):
    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1", groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    yield _switch
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


@pytest.fixture
def policies(db_session):
    # Savepoint: a 404 rolls the request's session back, not the test's data.
    db_session.connection().begin_nested()
    return AccessPoliciesManager(attribute_sources=[])


def _agreement(policies, db, *, author=OWNER, activate=True, permissions=None):
    perms = permissions or [{"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}",
                             "duty": _ACK}]
    row = policies.create(db, KIND_POLICY, AccessPolicyCreate(
        name="Deal", policy_type="Agreement",
        rules={"permission": [{"assigner": f"user:{OWNER}", **p} for p in perms]}), author)
    if activate:
        for st, who in (("under_review", author), ("approved", STEWARD), ("active", STEWARD)):
            policies.change_status(db, KIND_POLICY, row.id, st, who)
    db.flush()
    return row


def test_an_assignee_reads_their_active_agreement_without_the_feature(as_persona, policies, db_session):
    row = _agreement(policies, db_session)
    res = as_persona("ana").get(f"/api/access-policies/agreements/{row.id}")
    assert res.status_code == 200, res.text
    assert res.json()["duties"][0]["can_fulfill"] is True
    assert as_persona("ana").get(f"/api/access-policies/policies/{row.id}/duties").status_code == 200
    assert as_persona("stranger").get(f"/api/access-policies/agreements/{row.id}").status_code == 404


@pytest.mark.parametrize("status", ["draft", "under_review"])
def test_an_assignee_does_not_see_an_agreement_before_it_is_active(as_persona, policies, db_session, status):
    row = _agreement(policies, db_session, activate=False)
    if status == "under_review":
        policies.change_status(db_session, KIND_POLICY, row.id, "under_review", OWNER)
        db_session.flush()
    for path in (f"/api/access-policies/agreements/{row.id}", f"/api/access-policies/policies/{row.id}/duties"):
        assert as_persona("ana").get(path).status_code == 404
    res = as_persona("ana").post(f"/api/access-policies/policies/{row.id}/duties/fulfill",
                                 json={"action": "ontos:acknowledgeTerms"})
    assert res.status_code == 404
    # With Access Policies Read/Write the assignee reads it like any steward.
    assert as_persona("ana_steward").get(f"/api/access-policies/agreements/{row.id}").status_code == 200


def test_an_assignee_who_authored_the_draft_sees_it(as_persona, policies, db_session):
    row = _agreement(policies, db_session, author=GRANTEE, activate=False)
    assert as_persona("ana").get(f"/api/access-policies/agreements/{row.id}").status_code == 200


def test_one_partys_acceptance_delivers_its_own_grant(as_persona, policies, db_session, monkeypatch):
    row = _agreement(policies, db_session, permissions=[
        {"target": "uc:main.sales.orders", "action": "read", "assignee": f"user:{GRANTEE}", "duty": _ACK},
        {"target": "uc:main.sales.customers", "action": "read", "assignee": f"user:{BOB}", "duty": _ACK}])
    db_session.commit()
    calls = []
    monkeypatch.setattr(access_agreements, "auto_deliver", lambda db, rows, user, revoke: calls.append((user, revoke)))
    res = as_persona("ana").post(f"/api/access-policies/policies/{row.id}/duties/fulfill",
                                 json={"action": "ontos:acknowledgeTerms"})
    assert res.status_code == 200, res.text
    ack = res.json()[0]
    assert ack["fulfilled"] is True  # Ana's own acceptance
    assert {p["party"]: p["fulfilled"] for p in ack["parties"]} == {f"user:{GRANTEE}": True, f"user:{BOB}": False}
    assert calls == [(GRANTEE, False)]
    # Bob's view: still open for him, and he may accept.
    bob = as_persona("bob").get(f"/api/access-policies/policies/{row.id}/duties").json()[0]
    assert bob["fulfilled"] is False and bob["can_fulfill"] is True


def test_fulfil_route_refusals(as_persona, policies, db_session):
    row = _agreement(policies, db_session)
    other = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Set", rules={"permission": [{"target": "uc:main.sales.orders", "action": "read",
                                           "assignee": f"user:{GRANTEE}"}]}), OWNER)
    db_session.flush()
    ana = as_persona("ana")
    # A non-Agreement id is not a party route, and the consumer has no Access Policies access.
    assert ana.get(f"/api/access-policies/policies/{other.id}/duties").status_code == 404
    res = ana.post(f"/api/access-policies/policies/{row.id}/duties/fulfill", json={"action": "ontos:recertify"})
    assert res.status_code == 404 and res.json()["detail"]["code"] == "not_a_duty"
    # Only an active Agreement takes fulfilments.
    for st in ("deprecated", "retired"):
        policies.change_status(db_session, KIND_POLICY, row.id, st, STEWARD)
    db_session.flush()
    res = ana.post(f"/api/access-policies/policies/{row.id}/duties/fulfill", json={"action": "ontos:acknowledgeTerms"})
    assert res.status_code == 403 and res.json()["detail"]["code"] == "duty_assignee_only"
    assert ana.get(f"/api/access-policies/agreements/{row.id}").status_code == 200  # a past deal stays readable


# ------------------------------------------------------------ #1194 review: the product-terms guard on the routes

@pytest.fixture
def product(db_session):
    import uuid
    from src.db_models.data_products import DataProductDb
    dp = DataProductDb(id=str(uuid.uuid4()), name="Sales", version="1.0.0", status="active")
    db_session.add(dp)
    db_session.flush()
    return dp


def test_only_owners_or_admins_version_a_products_terms(as_persona, policies, product, db_session):
    offer = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Sales terms", policy_type="Offer", subject_entity_type="data_product", subject_entity_id=product.id,
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}"}]}), OWNER)
    for st, who in (("under_review", OWNER), ("approved", "approver@example.com"), ("active", "approver@example.com")):
        policies.change_status(db_session, KIND_POLICY, offer.id, st, who)
    db_session.flush()
    path = f"/api/access-policies/policies/{offer.id}/versions"
    res = as_persona("steward").post(path, json={"new_version": "2.0.0"})
    assert res.status_code == 403 and res.json()["detail"]["code"] == "subject_forbidden"
    res = as_persona("officer").post(path, json={"new_version": "2.0.0"})
    assert res.status_code == 201, res.text
    v2 = res.json()["id"]
    res = as_persona("steward").put(f"/api/access-policies/policies/{v2}", json={"rules": {"permission": []}})
    assert res.status_code == 403
    listed = as_persona("steward").get(f"/api/access-policies/offers?entity_type=data_product&entity_id={product.id}")
    assert listed.status_code == 200 and [o["id"] for o in listed.json()] == [offer.id]


def test_a_member_of_the_owner_team_versions_the_products_terms(as_persona, policies, product, db_session):
    from src.db_models.teams import TeamDb, TeamMemberDb
    team = TeamDb(name="sales-owners", created_by=OWNER, updated_by=OWNER)
    db_session.add(team)
    db_session.flush()
    db_session.add(TeamMemberDb(team_id=team.id, member_type="user", member_identifier=STEWARD, added_by=OWNER))
    product.owner_team_id = team.id
    offer = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Sales terms", policy_type="Offer", subject_entity_type="data_product", subject_entity_id=product.id,
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}"}]}), OWNER)
    db_session.flush()
    res = as_persona("steward").post(f"/api/access-policies/policies/{offer.id}/versions", json={"new_version": "2.0.0"})
    assert res.status_code == 201, res.text
