"""Clone-for-editing and diff-from-parent apply the read gate of the entity (#2003).

``POST /api/data-contracts/{id}/clone-for-editing`` read the parent with no read
gate, so a producer could clone (and so read) someone else's personal draft. It
now answers the 404 of ``GET /api/data-contracts/{id}`` when the caller can't read
the parent, and creates nothing. The product routes ``clone-for-editing`` and
``diff-from-parent`` answered 400 for an unknown id; they now use the product
page's read gate: 404 for an unknown product and for one the caller can't read.
The contract routes ``POST /clone`` and ``POST /versions`` had the same hole and get
the same gate.
"""
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.models.users import UserInfo

OWNER = "owner@example.com"
TEAMMATE = "teammate@example.com"
STRANGER = "stranger@example.com"
CONSUMER = "consumer@example.com"

PERSONAS = {
    "owner": (OWNER, ["data-producers"]),
    "teammate": (TEAMMATE, ["data-producers"]),  # owning-team member
    "stranger": (STRANGER, ["data-producers"]),  # Read/Write, not in the team
    "consumer": (CONSUMER, ["data-consumers"]),
}

CONTRACT_NOT_FOUND = {"detail": "Contract not found"}
PRODUCT_NOT_FOUND = {"detail": "Data product not found"}


@pytest.fixture
def as_persona(client):
    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1",
                            groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    yield _switch
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


@pytest.fixture
def team(db_session):
    """A team of the owner and the teammate. The SAVEPOINT keeps the test's rows when a
    request that answers 404 rolls its session back."""
    db_session.connection().begin_nested()
    return _team_of_owner_and_teammate(db_session)


@pytest.fixture
def team_no_savepoint(db_session):
    """``team`` without the SAVEPOINT, for a request that commits (no 404 rollback). With
    the connection in a SAVEPOINT each session of the request takes one of its own, and
    the manager's commit (its session began first) releases the request session's too."""
    return _team_of_owner_and_teammate(db_session)


def _team_of_owner_and_teammate(db_session):
    row = TeamDb(id=str(uuid.uuid4()), name=f"team-{uuid.uuid4().hex[:8]}",
                 created_by=OWNER, updated_by=OWNER)
    db_session.add(row)
    db_session.flush()
    for email in (OWNER, TEAMMATE):
        db_session.add(TeamMemberDb(team_id=row.id, member_type="user",
                                    member_identifier=email, added_by=OWNER))
    db_session.flush()
    return row


def _contract(db_session, team, *, status, draft_owner=None):
    row = DataContractDb(id=str(uuid.uuid4()), name="orders", version="1.0.0", status=status,
                         draft_owner_id=draft_owner, owner_team_id=team.id)
    db_session.add(row)
    db_session.commit()
    return row.id


def _clones_of_contract(db_session, cid):
    db_session.expire_all()
    return db_session.query(DataContractDb).filter_by(parent_contract_id=cid).count()


def _clone_contract(client, cid):
    return client.post(f"/api/data-contracts/{cid}/clone-for-editing", json={})


# --- contracts ------------------------------------------------------------------

@pytest.mark.parametrize("kind,persona", [
    ("personal_draft", "stranger"),  # another user's personal draft
    ("personal_draft", "teammate"),  # same team, still another user's personal draft
    ("under_review", "stranger"),  # an unpublished contract of another team
])
def test_a_contract_the_caller_cannot_read_is_not_cloned(
        as_persona, db_session, team, kind, persona):
    if kind == "personal_draft":
        cid = _contract(db_session, team, status="draft", draft_owner=OWNER)
    else:
        cid = _contract(db_session, team, status=kind)
    # The same answer as the contract's GET
    assert as_persona(persona).get(f"/api/data-contracts/{cid}").status_code == 404
    resp = _clone_contract(as_persona(persona), cid)
    assert (resp.status_code, resp.json()) == (404, CONTRACT_NOT_FOUND)
    assert _clones_of_contract(db_session, cid) == 0


@pytest.mark.parametrize("status,persona", [
    ("active", "stranger"),  # published: anyone with read
    ("under_review", "teammate"),  # the owning team reads it
])
def test_a_readable_contract_is_cloned(as_persona, db_session, team, status, persona):
    cid = _contract(db_session, team, status=status)
    resp = _clone_contract(as_persona(persona), cid)
    assert resp.status_code == 201, resp.text
    assert resp.json()["parent_contract_id"] == cid
    assert _clones_of_contract(db_session, cid) == 1


def test_an_unknown_contract_answers_404(as_persona):
    resp = _clone_contract(as_persona("stranger"), str(uuid.uuid4()))
    assert (resp.status_code, resp.json()) == (404, CONTRACT_NOT_FOUND)


# --- products ---------------------------------------------------------------------

def _product(db_session, team, *, status, draft_owner=None, parent_id=None, version="1.0.0"):
    pid = str(uuid.uuid4())
    db_session.add(DataProductDb(
        id=pid, api_version="v1.0.0", kind="DataProduct", name="Orders", version=version,
        status=status, owner_team_id=team.id, draft_owner_id=draft_owner,
        parent_product_id=parent_id,
    ))
    db_session.commit()
    return pid


def _clones_of_product(db_session, pid):
    db_session.expire_all()
    return db_session.query(DataProductDb).filter_by(parent_product_id=pid).count()


@pytest.mark.parametrize("route", ["clone-for-editing", "diff-from-parent"])
def test_an_unknown_product_answers_404(as_persona, route):
    client = as_persona("stranger")
    url = f"/api/data-products/{uuid.uuid4()}/{route}"
    resp = client.post(url, json={}) if route == "clone-for-editing" else client.get(url)
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)


def test_a_product_the_caller_cannot_read_is_not_cloned(as_persona, db_session, team):
    pid = _product(db_session, team, status="approved")
    assert as_persona("stranger").get(f"/api/data-products/{pid}").status_code == 404
    resp = as_persona("stranger").post(f"/api/data-products/{pid}/clone-for-editing", json={})
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)
    assert _clones_of_product(db_session, pid) == 0


def test_a_readable_product_is_cloned(as_persona, db_session, team):
    pid = _product(db_session, team, status="approved")
    resp = as_persona("teammate").post(f"/api/data-products/{pid}/clone-for-editing", json={})
    assert resp.status_code == 200, resp.text
    assert _clones_of_product(db_session, pid) == 1


def test_the_diff_of_a_draft_follows_its_read_gate(as_persona, db_session, team):
    parent = _product(db_session, team, status="active")
    draft = _product(db_session, team, status="draft", draft_owner=OWNER, parent_id=parent,
                     version="1.0.0-draft")
    url = f"/api/data-products/{draft}/diff-from-parent"
    for persona in ("consumer", "stranger"):
        resp = as_persona(persona).get(url)
        assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND), persona
    resp = as_persona("owner").get(url)
    assert resp.status_code == 200, resp.text
    assert resp.json()["parent_version"] == "1.0.0"


def test_a_refused_contract_clone_is_audited_as_a_failure(as_persona, db_session, team):
    from src.common.manager_dependencies import get_audit_manager

    entries = []
    audit = type("Audit", (), {"log_action": lambda self, **kw: entries.append(kw)})()
    app.dependency_overrides[get_audit_manager] = lambda: audit
    try:
        cid = _contract(db_session, team, status="draft", draft_owner=OWNER)
        assert _clone_contract(as_persona("stranger"), cid).status_code == 404
        unknown = str(uuid.uuid4())
        assert _clone_contract(as_persona("stranger"), unknown).status_code == 404
    finally:
        app.dependency_overrides.pop(get_audit_manager, None)
    assert [(e["action"], e["success"], e["username"], e["details"]["contract_id"])
            for e in entries] == [
        ("CLONE_FOR_EDITING", False, STRANGER, cid),
        ("CLONE_FOR_EDITING", False, STRANGER, unknown),
    ]


def test_another_users_personal_product_draft_is_not_cloned(as_persona, db_session, team):
    other_team = TeamDb(id=str(uuid.uuid4()), name=f"team-{uuid.uuid4().hex[:8]}",
                        created_by=OWNER, updated_by=OWNER)
    db_session.add(other_team)
    db_session.flush()
    pid = _product(db_session, other_team, status="draft", draft_owner=OWNER)
    resp = as_persona("stranger").post(f"/api/data-products/{pid}/clone-for-editing", json={})
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)
    assert _clones_of_product(db_session, pid) == 0


def test_a_pending_reviewer_reads_but_does_not_clone_a_product(
        as_persona, db_session, team, monkeypatch):
    """The reviewer rule of the read gate is for deciding the review, not for writes."""
    from src.common import review_access

    monkeypatch.setattr(review_access, "caller_is_pending_reviewer", lambda *a, **k: True)
    pid = _product(db_session, team, status="approved")
    assert as_persona("stranger").get(f"/api/data-products/{pid}").status_code == 200
    resp = as_persona("stranger").post(f"/api/data-products/{pid}/clone-for-editing", json={})
    assert resp.status_code == 403
    assert _clones_of_product(db_session, pid) == 0


def test_the_diff_needs_the_parent_to_be_readable_too(as_persona, db_session, team):
    """The diff shows the parent's content: a parent the caller can't read is a 404."""
    other_team = TeamDb(id=str(uuid.uuid4()), name=f"team-{uuid.uuid4().hex[:8]}",
                        created_by=STRANGER, updated_by=STRANGER)
    db_session.add(other_team)
    db_session.flush()
    parent = _product(db_session, other_team, status="approved")
    draft = _product(db_session, team, status="draft", draft_owner=OWNER, parent_id=parent,
                     version="1.0.0-draft")
    assert as_persona("owner").get(f"/api/data-products/{draft}").status_code == 200
    resp = as_persona("owner").get(f"/api/data-products/{draft}/diff-from-parent")
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)


# --- contract /clone and /versions ---------------------------------------------------

NEW_VERSION_ROUTES = {"clone": 201, "versions": 200}


def _new_version(client, cid, route):
    return client.post(f"/api/data-contracts/{cid}/{route}", json={"new_version": "2.0.0"})


@pytest.mark.parametrize("route", sorted(NEW_VERSION_ROUTES))
@pytest.mark.parametrize("kind,persona", [
    ("personal_draft", "stranger"),
    ("personal_draft", "teammate"),
    ("under_review", "stranger"),
])
def test_a_new_version_of_an_unreadable_contract_is_not_created(
        as_persona, db_session, team, route, kind, persona):
    if kind == "personal_draft":
        cid = _contract(db_session, team, status="draft", draft_owner=OWNER)
    else:
        cid = _contract(db_session, team, status=kind)
    assert as_persona(persona).get(f"/api/data-contracts/{cid}").status_code == 404
    resp = _new_version(as_persona(persona), cid, route)
    assert (resp.status_code, resp.json()) == (404, CONTRACT_NOT_FOUND)
    assert _clones_of_contract(db_session, cid) == 0


@pytest.mark.parametrize("route", sorted(NEW_VERSION_ROUTES))
@pytest.mark.parametrize("status,persona", [
    ("active", "stranger"),
    ("under_review", "teammate"),
])
def test_a_new_version_of_a_readable_contract_is_created(
        as_persona, db_session, team, route, status, persona):
    cid = _contract(db_session, team, status=status)
    resp = _new_version(as_persona(persona), cid, route)
    assert resp.status_code == NEW_VERSION_ROUTES[route], resp.text
    assert resp.json()["version"] == "2.0.0"
    assert _clones_of_contract(db_session, cid) == 1


@pytest.mark.parametrize("route", sorted(NEW_VERSION_ROUTES))
def test_a_new_version_of_an_unknown_contract_answers_404(as_persona, route):
    resp = _new_version(as_persona("stranger"), str(uuid.uuid4()), route)
    assert (resp.status_code, resp.json()) == (404, CONTRACT_NOT_FOUND)


@pytest.mark.parametrize("route", sorted(NEW_VERSION_ROUTES))
def test_a_consumer_cannot_create_a_new_version(as_persona, db_session, team, route):
    cid = _contract(db_session, team, status="active")
    assert _new_version(as_persona("consumer"), cid, route).status_code == 403
    assert _clones_of_contract(db_session, cid) == 0


@pytest.mark.parametrize("route,action", [("clone", "CLONE_VERSION"), ("versions", "VERSION")])
def test_a_refused_new_version_is_audited_as_a_failure(
        as_persona, db_session, team, route, action):
    from src.common.manager_dependencies import get_audit_manager

    entries = []
    audit = type("Audit", (), {"log_action": lambda self, **kw: entries.append(kw)})()
    app.dependency_overrides[get_audit_manager] = lambda: audit
    try:
        cid = _contract(db_session, team, status="draft", draft_owner=OWNER)
        assert _new_version(as_persona("stranger"), cid, route).status_code == 404
    finally:
        app.dependency_overrides.pop(get_audit_manager, None)
    assert [(e["action"], e["success"], e["username"], e["details"]["response_status_code"])
            for e in entries] == [(action, False, STRANGER, 404)]


def test_a_failing_parent_lookup_in_the_diff_is_mapped(as_persona, db_session, team, monkeypatch):
    """The parent lookup sits in the route's error handling: a database error is the
    route's 500, not an unmapped one."""
    from src.controller.data_products_manager import DataProductsManager

    parent = _product(db_session, team, status="active")
    draft = _product(db_session, team, status="draft", draft_owner=OWNER, parent_id=parent,
                     version="1.0.0-draft")
    client = as_persona("owner")
    real_get = DataProductsManager.get_product

    def failing_get(self, product_id, *a, **k):
        if product_id == parent:
            raise RuntimeError("db down")
        return real_get(self, product_id, *a, **k)

    monkeypatch.setattr(DataProductsManager, "get_product", failing_get)
    resp = client.get(f"/api/data-products/{draft}/diff-from-parent")
    assert (resp.status_code, resp.json()) == (500, {"detail": "Failed to get diff from parent"})


# --- product POST /versions, GET /versions and contract diff-from-parent --------------

def _new_product_version(client, pid):
    return client.post(f"/api/data-products/{pid}/versions", json={"new_version": "2.0.0"})


def _other_team(db_session, creator=OWNER):
    row = TeamDb(id=str(uuid.uuid4()), name=f"team-{uuid.uuid4().hex[:8]}",
                 created_by=creator, updated_by=creator)
    db_session.add(row)
    db_session.flush()
    return row


@pytest.mark.parametrize("kind", ["personal_draft", "under_review"])
def test_a_new_version_of_an_unreadable_product_is_not_created(
        as_persona, db_session, team, kind):
    """A data producer outside the team gets the GET's 404 and nothing is created."""
    if kind == "personal_draft":
        pid = _product(db_session, _other_team(db_session), status="draft", draft_owner=OWNER)
    else:
        pid = _product(db_session, team, status="under_review")
    client = as_persona("stranger")
    assert client.get(f"/api/data-products/{pid}").status_code == 404
    resp = _new_product_version(client, pid)
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)
    assert _clones_of_product(db_session, pid) == 0


def test_a_new_version_of_an_unknown_product_answers_404(as_persona):
    resp = _new_product_version(as_persona("stranger"), str(uuid.uuid4()))
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)


@pytest.mark.parametrize("status,persona", [("active", "stranger"), ("under_review", "teammate")])
def test_a_new_version_of_a_readable_product_is_created(
        as_persona, db_session, team_no_savepoint, status, persona):
    pid = _product(db_session, team_no_savepoint, status=status)
    resp = _new_product_version(as_persona(persona), pid)
    assert resp.status_code == 201, resp.text
    assert resp.json()["version"] == "2.0.0"
    assert _clones_of_product(db_session, pid) == 1


def test_a_pending_reviewer_does_not_create_a_product_version(
        as_persona, db_session, team, monkeypatch):
    """The clone route's rule: a reviewer reads an unpublished product but doesn't copy it."""
    from src.common import review_access

    monkeypatch.setattr(review_access, "caller_is_pending_reviewer", lambda *a, **k: True)
    pid = _product(db_session, team, status="under_review")
    assert as_persona("stranger").get(f"/api/data-products/{pid}").status_code == 200
    assert _new_product_version(as_persona("stranger"), pid).status_code == 403
    assert _clones_of_product(db_session, pid) == 0


def test_a_refused_product_version_is_audited_as_a_failure(as_persona, db_session, team):
    from src.common.manager_dependencies import get_audit_manager

    entries = []
    audit = type("Audit", (), {"log_action": lambda self, **kw: entries.append(kw)})()
    app.dependency_overrides[get_audit_manager] = lambda: audit
    try:
        pid = _product(db_session, team, status="under_review")
        assert _new_product_version(as_persona("stranger"), pid).status_code == 404
    finally:
        app.dependency_overrides.pop(get_audit_manager, None)
    assert [(e["action"], e["success"], e["username"]) for e in entries] == [
        ("CREATE_VERSION", False, STRANGER)]


def test_the_product_versions_list_follows_the_read_gate(as_persona, db_session, team):
    """404 for a product the caller can't read, as for a missing one (was 200 [])."""
    pid = _product(db_session, team, status="under_review")
    resp = as_persona("stranger").get(f"/api/data-products/{pid}/versions")
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)
    resp = as_persona("stranger").get(f"/api/data-products/{uuid.uuid4()}/versions")
    assert (resp.status_code, resp.json()) == (404, PRODUCT_NOT_FOUND)
    resp = as_persona("teammate").get(f"/api/data-products/{pid}/versions")
    assert resp.status_code == 200, resp.text
    assert [v["id"] for v in resp.json()] == [pid]


def test_the_contract_diff_needs_the_parent_to_be_readable_too(as_persona, db_session, team):
    """A readable contract whose parent is another user's personal draft: 404."""
    parent = DataContractDb(id=str(uuid.uuid4()), name="orders", version="1.0.0",
                            status="draft", draft_owner_id=STRANGER,
                            owner_team_id=_other_team(db_session, STRANGER).id)
    db_session.add(parent)
    db_session.flush()
    child = DataContractDb(id=str(uuid.uuid4()), name="orders", version="2.0.0",
                           status="active", owner_team_id=team.id,
                           parent_contract_id=parent.id)
    db_session.add(child)
    db_session.commit()
    url = f"/api/data-contracts/{child.id}/diff-from-parent"
    assert as_persona("owner").get(f"/api/data-contracts/{child.id}").status_code == 200
    assert as_persona("owner").get(f"/api/data-contracts/{parent.id}").status_code == 404
    resp = as_persona("owner").get(url)
    assert (resp.status_code, resp.json()) == (404, CONTRACT_NOT_FOUND)
    # The parent's owner reads both and gets the diff
    resp = as_persona("stranger").get(url)
    assert resp.status_code == 200, resp.text
    assert resp.json()["parent_version"] == "1.0.0"


@pytest.fixture
def audited():
    from src.common.manager_dependencies import get_audit_manager

    entries = []
    audit = type("Audit", (), {"log_action": lambda self, **kw: entries.append(kw)})()
    app.dependency_overrides[get_audit_manager] = lambda: audit
    yield entries
    app.dependency_overrides.pop(get_audit_manager, None)


def test_a_refused_product_clone_is_audited_as_a_failure(
        as_persona, db_session, team, monkeypatch, audited):
    from src.common import review_access

    unreadable = _product(db_session, team, status="under_review")
    assert as_persona("stranger").post(
        f"/api/data-products/{unreadable}/clone-for-editing", json={}).status_code == 404
    monkeypatch.setattr(review_access, "caller_is_pending_reviewer", lambda *a, **k: True)
    assert as_persona("stranger").post(
        f"/api/data-products/{unreadable}/clone-for-editing", json={}).status_code == 403
    assert [(e["action"], e["success"], e["username"], e["details"]["response_status_code"])
            for e in audited] == [
        ("CLONE_FOR_EDITING", False, STRANGER, 404),
        ("CLONE_FOR_EDITING", False, STRANGER, 403),
    ]


def test_a_pending_reviewers_new_version_refusal_names_the_new_version(
        as_persona, db_session, team, monkeypatch):
    from src.common import review_access

    monkeypatch.setattr(review_access, "caller_is_pending_reviewer", lambda *a, **k: True)
    pid = _product(db_session, team, status="under_review")
    resp = _new_product_version(as_persona("stranger"), pid)
    assert (resp.status_code, resp.json()) == (
        403, {"detail": "Only the product's owners can create a new version of it"})


def test_a_failing_parent_lookup_in_contract_clone_is_mapped_and_audited(
        as_persona, db_session, team, monkeypatch, audited):
    from src.controller.data_contracts_manager import DataContractsManager

    cid = _contract(db_session, team, status="active")

    def failing(self, *a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(DataContractsManager, "can_read_contract", failing)
    resp = _new_version(as_persona("stranger"), cid, "clone")
    assert (resp.status_code, resp.json()) == (500, {"detail": "Failed to clone contract"})
    assert [(e["action"], e["success"], e["details"]["response_status_code"])
            for e in audited] == [("CLONE_VERSION", False, 500)]
