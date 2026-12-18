"""Product Offers: a Data Product's terms of use bind every Agreement concluded for it (Phase 3)."""
import uuid

import pytest
from sqlalchemy.orm import Session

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
from src.models.access_policies import AccessPolicyCreate

OWNER = "owner@example.com"
APPROVER = "approver@example.com"


@pytest.fixture
def policies():
    return AccessPoliciesManager(attribute_sources=[])


@pytest.fixture
def product(db_session: Session):
    dp = DataProductDb(id=str(uuid.uuid4()), name="Sales", version="1.0.0", status="active")
    db_session.add(dp)
    db_session.flush()
    db_session.add(OutputPortDb(product_id=dp.id, name="orders", version="1.0.0", asset_type="table",
                                asset_identifier="main.sales.orders", status="active"))
    db_session.flush()
    return dp


def _offer(policies, db, product, status="active"):
    o = policies.create(db, KIND_POLICY, AccessPolicyCreate(
        name="Sales terms", policy_type="Offer", subject_entity_type="data_product", subject_entity_id=product.id,
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}"}],
               "prohibition": [{"target": "uc:main.sales", "action": "distribute", "assigner": f"user:{OWNER}"}]}), OWNER)
    if status == "active":
        policies.change_status(db, KIND_POLICY, o.id, "under_review", OWNER)
        policies.change_status(db, KIND_POLICY, o.id, "approved", APPROVER)
        o = policies.change_status(db, KIND_POLICY, o.id, "active", APPROVER)
    return o


def _approve(db, product, email="ana@example.com"):
    req = AccessGrantRequestDb(requester_email=email, entity_type="data_product", entity_id=product.id,
                               entity_name=product.name, requested_duration_days=30, permission_level="READ",
                               status="pending")
    db.add(req)
    db.flush()
    _, grant = AccessGrantsManager().handle_request(db, APPROVER, AccessGrantHandlePayload(request_id=req.id, approved=True))
    return db.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()


def test_offer_is_scoped_to_a_product_and_listed(policies, product, db_session: Session):
    offer = _offer(policies, db_session, product)
    d = policies.to_read_dict(db_session, KIND_POLICY, offer)
    assert (d["subject_entity_type"], d["subject_name"]) == ("data_product", "Sales")
    assert [o.id for o in policies.offers_for(db_session, "data_product", product.id)] == [offer.id]


def test_subject_must_exist(policies, db_session: Session):
    with pytest.raises(AccessPolicyError):
        policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
            name="x", policy_type="Offer", subject_entity_type="data_product", subject_entity_id="nope"), OWNER)
    with pytest.raises(AccessPolicyError):
        policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
            name="x", policy_type="Offer", subject_entity_type="team", subject_entity_id="t"), OWNER)


def test_agreement_snapshots_the_offer_terms_bound_to_the_grantee(policies, product, db_session: Session):
    offer = _offer(policies, db_session, product)
    agreement = _approve(db_session, product)
    assert agreement.inherit_from == [] and "Sales terms" in agreement.description
    assert [(r["action"], r["assignee"]) for r in agreement.body["prohibition"]] == [("distribute", "user:ana@example.com")]
    assert [r["target"] for r in agreement.body["permission"]] == ["uc:main.sales.orders"]
    # Retiring the Offer later doesn't rewrite or break the concluded Agreement.
    policies.change_status(db_session, KIND_POLICY, offer.id, "deprecated", OWNER)
    compiled = PolicyReleaseManager(policies).compile(db_session, "uc")
    assert not compiled["has_errors"]
    assert {(g["principal"], g["privilege"]) for g in compiled["plan"]["grants"] if g["privilege"] == "SELECT"} == {
        ("ana@example.com", "SELECT")}


def test_the_offer_itself_entitles_nobody(policies, product, db_session: Session):
    _offer(policies, db_session, product)
    compiled = PolicyReleaseManager(policies).compile(db_session, "uc")
    assert compiled["plan"]["grants"] == []
    assert [g["gate"] for g in compiled["plan"]["gated"]] == ["workflow"]


def test_draft_offers_are_not_applied(policies, product, db_session: Session):
    _offer(policies, db_session, product, status="draft")
    assert _approve(db_session, product).body.get("prohibition") == []


# ------------------------------------------------------------ /review findings (P3b)

def test_offer_permission_duties_reach_the_agreement_and_approval_counts_as_obtained(policies, product, db_session: Session):
    o = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Terms", policy_type="Offer", subject_entity_type="data_product", subject_entity_id=product.id,
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}",
                               "duty": [{"action": "ontos:acknowledgeTerms"}, {"action": "ontos:obtainApproval"}]}]}), OWNER)
    for st, who in (("under_review", OWNER), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db_session, KIND_POLICY, o.id, st, who)
    agreement = _approve(db_session, product)
    assert [d["action"] for d in agreement.body["permission"][0]["duty"]] == ["ontos:acknowledgeTerms"]
    compiled = PolicyReleaseManager(policies).compile(db_session, "uc")
    assert compiled["plan"]["grants"] == []  # gated until the terms are acknowledged


def test_terms_the_offer_inherits_are_snapshotted_too(policies, product, db_session: Session):
    base = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Baseline", policy_type="Set",
        rules={"prohibition": [{"target": "uc:main", "action": "distribute"}]}), OWNER)
    for st, who in (("under_review", OWNER), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db_session, KIND_POLICY, base.id, st, who)
    o = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Terms", policy_type="Offer", subject_entity_type="data_product", subject_entity_id=product.id,
        inherit_from=[base.uid],
        rules={"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}"}]}), OWNER)
    for st, who in (("under_review", OWNER), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db_session, KIND_POLICY, o.id, st, who)
    assert [r["action"] for r in _approve(db_session, product).body["prohibition"]] == ["distribute"]


def test_unbound_offer_prohibitions_bind_only_agreement_holders(policies, product, db_session: Session):
    _offer(policies, db_session, product)
    s = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Team", rules={"permission": [{"target": "uc:main.sales", "action": "distribute", "assignee": "group:x"}]}), OWNER)
    for st, who in (("under_review", OWNER), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db_session, KIND_POLICY, s.id, st, who)
    from src.common import odrl_compiler  # noqa: F401
    compiled = PolicyReleaseManager(policies).compile(db_session, "uc")
    assert not compiled["has_errors"]  # the Offer's distribute prohibition doesn't deny group:x


def test_subject_only_on_offers_and_cleared_when_type_changes(policies, product, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    with pytest.raises(AccessPolicyError):
        policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
            name="x", policy_type="Set", subject_entity_type="data_product", subject_entity_id=product.id), OWNER)
    o = _offer(policies, db_session, product, status="draft")
    o = policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(policy_type="Set"), OWNER)
    assert (o.subject_entity_type, o.subject_entity_id) == (None, None)


def test_only_product_owners_can_state_its_terms(policies, product, db_session: Session):
    with pytest.raises(AccessPolicyError) as e:
        policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
            name="x", policy_type="Offer", subject_entity_type="data_product", subject_entity_id=product.id),
            OWNER, can_manage_subject=lambda p: False)
    assert e.value.status_code == 403


def test_offers_with_inactive_collapse_per_family(policies, product, db_session: Session):
    o = _offer(policies, db_session, product)
    policies.create_new_version(db_session, KIND_POLICY, o.id, "1.1.0", None, OWNER)
    assert len(policies.offers_for(db_session, "data_product", product.id, active_only=False)) == 1


def test_assignee_binding_is_independent_of_parent_order():
    from src.common import odrl
    offer = {"@type": "Offer", "uid": "o", "conflict": "prohibit",
             "prohibition": [{"target": "uc:m", "action": "distribute", "assigner": "user:o@x"}]}
    base = {"@type": "Set", "uid": "b", "conflict": "prohibit",
            "permission": [{"target": "uc:m", "action": "read", "assignee": "group:all"}]}
    child = odrl.normalize_policy({"@type": "Set", "uid": "c", "conflict": "prohibit",
                                   "permission": [{"target": "uc:m", "action": "read", "assignee": "user:a@x"}]})
    look = {"o": offer, "b": base}.get
    bound = []
    for order in (["b", "o"], ["o", "b"]):
        merged, _ = odrl.resolve_inheritance({**child, "inheritFrom": order}, look)
        bound.append(sorted(r["assignee"] for r in merged["prohibition"]))
    assert bound[0] == bound[1] == ["user:a@x"]


# ------------------------------------------------------------ #1194 review

def _activate(policies, db, row, author=OWNER, kind=KIND_POLICY):
    for st, who in (("under_review", author), ("approved", APPROVER), ("active", APPROVER)):
        policies.change_status(db, kind, row.id, st, who)
    return row


def _terms(policies, db, product, rules, subject=True):
    o = policies.create(db, KIND_POLICY, AccessPolicyCreate(
        name="Terms", policy_type="Offer", rules=rules,
        **({"subject_entity_type": "data_product", "subject_entity_id": product.id} if subject else {})), OWNER)
    return _activate(policies, db, o)


def _grants(policies, db):
    return {(g["principal"], g["securable_name"], g["privilege"])
            for g in PolicyReleaseManager(policies).compile(db, "uc")["plan"]["grants"]}


_NO_ORDERS = {"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}"}],
              "prohibition": [{"target": "uc:main.sales.orders", "action": "read", "assigner": f"user:{OWNER}"}]}


def test_an_agreement_concluded_before_the_offer_is_bound_by_it(policies, product, db_session: Session):
    from src.models.access_policies import CheckAccessRequest
    _approve(db_session, product, "early@example.com")
    assert ("early@example.com", "main.sales.orders", "SELECT") in _grants(policies, db_session)
    _terms(policies, db_session, product, _NO_ORDERS)
    late = _approve(db_session, product, "late@example.com")
    assert late.body["prohibition"]  # snapshotted
    grants = _grants(policies, db_session)
    assert not any(g[1] == "main.sales.orders" and g[2] == "SELECT" for g in grants)
    req = CheckAccessRequest(principal="early@example.com", action="read", asset="uc:main.sales.orders",
                             resolve_business_roles=False)
    assert policies.check_access(db_session, req)["verdict"] == "deny"


def test_a_direct_grant_on_a_products_table_takes_its_terms(policies, product, db_session: Session):
    _terms(policies, db_session, product, {
        "permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}",
                        "duty": [{"action": "ontos:acknowledgeTerms"}]}],
        "prohibition": [{"target": "uc:main.sales.orders", "action": "distribute", "assigner": f"user:{OWNER}"}]})
    req = AccessGrantRequestDb(requester_email="ana@example.com", entity_type="table", entity_id="main.sales.orders",
                               entity_name="orders", requested_duration_days=30, permission_level="READ", status="pending")
    db_session.add(req)
    db_session.flush()
    _, grant = AccessGrantsManager().handle_request(db_session, APPROVER, AccessGrantHandlePayload(request_id=req.id, approved=True))
    a = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()
    assert [d["action"] for d in a.body["permission"][0]["duty"]] == ["ontos:acknowledgeTerms"]
    assert [r["action"] for r in a.body["prohibition"]] == ["distribute"]
    assert not any(g[0] == "ana@example.com" for g in _grants(policies, db_session))  # gated until accepted


def test_an_offer_without_a_subject_binds_every_grant(policies, product, db_session: Session):
    _terms(policies, db_session, product, _NO_ORDERS, subject=False)
    s = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Team", rules={"permission": [{"target": "uc:main.sales.orders", "action": "read",
                                            "assignee": "group:analysts"}]}), OWNER)
    _activate(policies, db_session, s)
    assert not any(g[0] == "analysts" for g in _grants(policies, db_session))


@pytest.mark.parametrize("collection", ["named", "inline"])
def test_offer_duties_attach_through_an_asset_collection_target(policies, product, db_session: Session, collection):
    from src.controller.access_policies_manager import KIND_ASSET_COLLECTION
    from src.models.access_policies import CollectionCreate
    if collection == "named":
        col = policies.create(db_session, KIND_ASSET_COLLECTION, CollectionCreate(name="Sales", members=["uc:main.sales"]), OWNER)
        _activate(policies, db_session, col, kind=KIND_ASSET_COLLECTION)
        target = col.uid
    else:
        target = {"members": ["uc:main.sales"]}
    _terms(policies, db_session, product, {"permission": [{"target": target, "action": "read", "assigner": f"user:{OWNER}",
                                                           "duty": [{"action": "ontos:acknowledgeTerms"}]}]})
    a = _approve(db_session, product)
    assert [d["action"] for d in a.body["permission"][0]["duty"]] == ["ontos:acknowledgeTerms"]
    assert _grants(policies, db_session) == set()


def test_an_undecidable_offer_target_attaches_its_duties(policies, product, db_session: Session):
    """A collection defined by asset attributes can't be decided at snapshot time: the duty attaches (fail closed)."""
    from src.controller.access_policies_manager import KIND_ASSET_COLLECTION
    from src.models.access_policies import CollectionCreate
    col = policies.create(db_session, KIND_ASSET_COLLECTION, CollectionCreate(
        name="Sales domain", refinement=[{"leftOperand": "ontos:domain", "operator": "eq", "rightOperand": "Sales"}]), OWNER)
    _activate(policies, db_session, col, kind=KIND_ASSET_COLLECTION)
    _terms(policies, db_session, product, {"permission": [{"target": col.uid, "action": "read", "assigner": f"user:{OWNER}",
                                                           "duty": [{"action": "ontos:acknowledgeTerms"}]}]})
    a = _approve(db_session, product)
    assert all(p.get("duty") for p in a.body["permission"])


def test_offer_duties_bind_actions_the_offer_does_not_offer(policies, product, db_session: Session):
    _terms(policies, db_session, product, {"permission": [{"target": "uc:main.sales", "action": "read", "assigner": f"user:{OWNER}",
                                                           "duty": [{"action": "ontos:acknowledgeTerms"}]}]})
    req = AccessGrantRequestDb(requester_email="ana@example.com", entity_type="data_product", entity_id=product.id,
                               entity_name="Sales", requested_duration_days=30, permission_level="WRITE", status="pending")
    db_session.add(req)
    db_session.flush()
    _, grant = AccessGrantsManager().handle_request(db_session, APPROVER, AccessGrantHandlePayload(request_id=req.id, approved=True))
    a = db_session.query(AccessPolicyDb).filter(AccessPolicyDb.access_grant_id == str(grant.id)).one()
    assert {p["action"]: [d["action"] for d in p.get("duty") or []] for p in a.body["permission"]} == {
        "read": ["ontos:acknowledgeTerms"], "modify": ["ontos:acknowledgeTerms"]}
    assert _grants(policies, db_session) == set()  # no MODIFY before the terms are accepted


def test_only_product_owners_edit_or_version_its_terms(policies, product, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    offer = _terms(policies, db_session, product, _NO_ORDERS)
    with pytest.raises(AccessPolicyError) as e:
        policies.create_new_version(db_session, KIND_POLICY, offer.id, "2.0.0", None, "mallory@example.com",
                                    can_manage_subject=lambda p: False)
    assert e.value.status_code == 403 and e.value.code == "subject_forbidden"
    v2 = policies.create_new_version(db_session, KIND_POLICY, offer.id, "2.0.0", None, OWNER,
                                     can_manage_subject=lambda p: True)
    with pytest.raises(AccessPolicyError) as e:
        policies.update(db_session, KIND_POLICY, v2.id, AccessPolicyUpdate(rules={"permission": _NO_ORDERS["permission"]}),
                        "mallory@example.com", can_manage_subject=lambda p: False)
    assert e.value.status_code == 403
    policies.update(db_session, KIND_POLICY, v2.id, AccessPolicyUpdate(description="typo fix"), "mallory@example.com",
                    can_manage_subject=lambda p: False)  # metadata isn't the terms
    policies.update(db_session, KIND_POLICY, v2.id, AccessPolicyUpdate(rules={"permission": _NO_ORDERS["permission"]}),
                    OWNER, can_manage_subject=lambda p: True)


def test_an_agreement_takes_the_offers_conflict_and_the_offer_still_binds_it(policies, product, db_session: Session):
    """conflict=perm: the Agreement keeps the Offer's strategy for its own rules, but the product's unbound term
    is also in force on its own (any deny wins across policies), so the Agreement gets no SELECT on orders."""
    rules = {**_NO_ORDERS}
    o = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Terms", policy_type="Offer", conflict="perm", rules=rules,
        subject_entity_type="data_product", subject_entity_id=product.id), OWNER)
    _activate(policies, db_session, o)
    a = _approve(db_session, product)
    assert a.conflict == "perm"
    assert not any(g[1] == "main.sales.orders" for g in _grants(policies, db_session))

def test_a_non_owner_can_neither_unlink_nor_retype_an_offer_of_someone_elses_product(policies, product, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    o = _offer(policies, db_session, product, status="draft")
    with pytest.raises(AccessPolicyError) as e:
        policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(
            subject_entity_type=None, subject_entity_id=None), OWNER, can_manage_subject=lambda p: False)
    assert e.value.status_code == 403
    with pytest.raises(AccessPolicyError) as e:
        policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(policy_type="Set"), OWNER,
                        can_manage_subject=lambda p: False)
    assert e.value.status_code == 403
    db_session.refresh(o)
    assert (o.subject_entity_type, o.subject_entity_id) == ("data_product", product.id)
    # The product's owner may unlink it
    o = policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(
        subject_entity_type=None, subject_entity_id=None), OWNER, can_manage_subject=lambda p: True)
    assert (o.subject_entity_type, o.subject_entity_id) == (None, None)


def test_a_subject_supplied_for_a_non_offer_on_update_is_refused_not_dropped(policies, product, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    p = policies.create(db_session, KIND_POLICY, AccessPolicyCreate(name="Set", policy_type="Set"), OWNER)
    with pytest.raises(AccessPolicyError):
        policies.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(
            subject_entity_type="data_product", subject_entity_id=product.id), OWNER)
    # Clearing it (no subject supplied, or nulls) stays allowed
    p = policies.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(
        subject_entity_type=None, subject_entity_id=None), OWNER)
    assert (p.subject_entity_type, p.subject_entity_id) == (None, None)


def test_a_refused_update_leaves_the_offer_unchanged_in_the_session(policies, product, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    o = _offer(policies, db_session, product, status="draft")
    with pytest.raises(AccessPolicyError) as e:
        policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(
            name="Renamed", policy_type="Set", subject_entity_type=None, subject_entity_id=None), OWNER,
            can_manage_subject=lambda p: False)
    assert e.value.status_code == 403
    assert o.policy_type == "Offer" and o.name == "Sales terms"


def test_an_offer_of_a_deleted_product_can_be_edited_while_its_subject_is_unchanged(policies, product, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    o = _offer(policies, db_session, product, status="draft")
    o.subject_entity_id = "deleted-product"
    db_session.flush()
    o = policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(name="Renamed", description="New"), OWNER,
                        can_manage_subject=lambda p: False)
    assert (o.name, o.description, o.subject_entity_id) == ("Renamed", "New", "deleted-product")


def test_changing_the_subject_to_a_missing_product_still_404s(policies, product, db_session: Session):
    from src.models.access_policies import AccessPolicyUpdate
    o = _offer(policies, db_session, product, status="draft")
    with pytest.raises(AccessPolicyError) as e:
        policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(
            subject_entity_type="data_product", subject_entity_id="missing-product"), OWNER)
    assert e.value.status_code == 404


def _guard(monkeypatch, admin: bool):
    import asyncio
    from types import SimpleNamespace

    from src.routes import access_policies_routes as routes

    async def is_admin(*a, **k):
        return admin
    monkeypatch.setattr(routes, "_is_admin", is_admin)
    return asyncio.run(routes._subject_guard(SimpleNamespace(), None, SimpleNamespace(email=OWNER, username=None, groups=[])))


def test_a_non_admin_cannot_unlink_an_offer_whose_product_is_gone(policies, product, db_session: Session, monkeypatch):
    from src.models.access_policies import AccessPolicyUpdate
    o = _offer(policies, db_session, product, status="draft")
    o.subject_entity_id = "deleted-product"
    db_session.flush()
    with pytest.raises(AccessPolicyError) as e:
        policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(
            subject_entity_type=None, subject_entity_id=None), OWNER, can_manage_subject=_guard(monkeypatch, admin=False))
    assert e.value.status_code == 403
    assert o.subject_entity_id == "deleted-product"


def test_an_access_policies_admin_can_unlink_an_offer_whose_product_is_gone(policies, product, db_session: Session, monkeypatch):
    from src.models.access_policies import AccessPolicyUpdate
    o = _offer(policies, db_session, product, status="draft")
    o.subject_entity_id = "deleted-product"
    db_session.flush()
    o = policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(
        subject_entity_type=None, subject_entity_id=None), OWNER, can_manage_subject=_guard(monkeypatch, admin=True))
    assert (o.subject_entity_type, o.subject_entity_id) == (None, None)


def test_subject_membership_is_looked_up_once_per_request_and_non_owners_are_refused(
        policies, product, db_session: Session, monkeypatch):
    from src.controller.teams_manager import teams_manager
    from src.models.access_policies import AccessPolicyUpdate
    other = DataProductDb(id=str(uuid.uuid4()), name="Other", version="1.0.0", status="active")
    db_session.add(other)
    db_session.flush()
    o = _offer(policies, db_session, product, status="draft")
    lookups = []
    monkeypatch.setattr(teams_manager, "get_teams_for_user", lambda db, email, groups=None: lookups.append(email) or [])
    guard = _guard(monkeypatch, admin=False)
    # Moving the subject checks both the current and the new product: one membership lookup serves both.
    with pytest.raises(AccessPolicyError) as e:
        policies.update(db_session, KIND_POLICY, o.id, AccessPolicyUpdate(
            subject_entity_type="data_product", subject_entity_id=other.id), OWNER, can_manage_subject=guard)
    assert e.value.status_code == 403
    assert lookups == [OWNER]
