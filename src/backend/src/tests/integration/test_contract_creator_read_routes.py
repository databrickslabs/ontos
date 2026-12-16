"""A contract without an owning team stays readable to its creator (#1941 follow-up).

Leaving draft clears the personal-draft stamp (#1941). Without an owning team
nobody was elevated for the contract any more, so its own creator lost it. The
creator now reads it in every stage: the list, GET by id, the versions, the
family's latest version and the lineage agree. Another producer doesn't, and a
contract with an owning team keeps the team rule.
"""
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_contracts import DataContractDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.models.users import UserInfo

CREATOR = "creator@example.com"
PRODUCER = "producer@example.com"
GOVERNANCE = "governance@example.com"

# A service principal: its username (the application id) isn't its email
SP_NAME = "8f0c2a4e-sp-application-id"
SP_EMAIL = "sp@example.com"

PERSONAS = {
    "creator": (CREATOR, ["data-producers"]),
    "producer": (PRODUCER, ["data-producers"]),
    "feature_admin": (GOVERNANCE, ["data-governance-officers"]),
    "sp": (SP_EMAIL, ["data-producers"]),
}
USERNAMES = {"sp": SP_NAME}


@pytest.fixture
def savepoint(db_session):
    """A request that answers 404 rolls its session back; inside a SAVEPOINT
    that undoes only the request, not the test's data (as in
    ``test_contract_read_rule_routes``)."""
    db_session.connection().begin_nested()


@pytest.fixture
def as_persona(client):
    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            username = USERNAMES.get(persona, email)
            return UserInfo(username=username, email=email, user=username, ip="127.0.0.1",
                            groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    return _switch


def _create(client, **extra):
    response = client.post("/api/data-contracts", json={
        "name": f"orders-{uuid.uuid4().hex[:8]}", "version": "1.0.0", "status": "draft",
        "apiVersion": "v3.1.0", "kind": "DataContract", **extra,
    })
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def _move(client, cid, status):
    response = client.post(f"/api/data-contracts/{cid}/change-status", json={"new_status": status})
    assert response.status_code == 200, response.text


def _reads(client, db_session, cid):
    """What the caller gets from every read path, as booleans."""
    family = db_session.get(DataContractDb, cid).version_family_id or cid
    by_id = client.get(f"/api/data-contracts/{cid}")
    versions = client.get(f"/api/data-contracts/{cid}/versions")
    latest = client.get(f"/api/data-contracts/families/{family}/latest")
    listed = client.get("/api/data-contracts")
    history = client.get("/api/data-contracts", params={"include_history": "true"})
    for r in (listed, history):
        assert r.status_code == 200, r.text
    return {
        "get": by_id.status_code == 200,
        "versions": versions.status_code == 200 and cid in {v["id"] for v in versions.json()},
        "latest": latest.status_code == 200 and latest.json().get("id") == cid,
        "list": cid in {c["id"] for c in listed.json()},
        "list_history": cid in {c["id"] for c in history.json()},
    }


# The lineage route needs the Entity Relationships feature, which the default
# Data Producer role lacks: its contract rule is covered in
# ``unit/test_business_lineage_access.py`` (it agrees with the manager's).
ALL = {k: True for k in ("get", "versions", "latest", "list", "list_history")}
NONE = {k: False for k in ALL}


def test_creator_keeps_reading_a_contract_without_a_team(as_persona, db_session, savepoint):
    cid = _create(as_persona("creator"))
    row = db_session.get(DataContractDb, cid)
    assert row.owner_team_id is None
    seen = {}
    for status in ("draft", "proposed", "under_review"):
        if status != "draft":
            _move(as_persona("creator"), cid, status)
            db_session.expire_all()
            assert db_session.get(DataContractDb, cid).draft_owner_id is None
        seen[status] = {
            "creator": _reads(as_persona("creator"), db_session, cid),
            "producer": _reads(as_persona("producer"), db_session, cid),
            "feature_admin": _reads(as_persona("feature_admin"), db_session, cid)["get"],
        }
    assert seen == {
        s: {"creator": ALL, "producer": NONE, "feature_admin": True}
        for s in ("draft", "proposed", "under_review")
    }


@pytest.fixture
def team(db_session, savepoint):
    row = TeamDb(id=str(uuid.uuid4()), name=f"team-{uuid.uuid4().hex[:8]}",
                 created_by=PRODUCER, updated_by=PRODUCER)
    db_session.add(row)
    db_session.flush()
    db_session.add(TeamMemberDb(team_id=row.id, member_type="user",
                                member_identifier=PRODUCER, added_by=PRODUCER))
    db_session.commit()
    return row


def test_a_contract_with_a_team_keeps_the_team_rule(as_persona, db_session, team):
    """The creator isn't in the owning team: once out of draft only the team reads it."""
    row = DataContractDb(id=str(uuid.uuid4()), name="orders", version="1.0.0",
                         status="proposed", owner_team_id=team.id, created_by=CREATOR)
    row.version_family_id = row.id
    db_session.add(row)
    db_session.commit()
    assert _reads(as_persona("creator"), db_session, row.id) == NONE
    assert _reads(as_persona("producer"), db_session, row.id) == ALL


def _personal_draft(db_session, team, owner):
    """A personal draft of a team's contract (as the clone for a new version
    makes): the owning team keeps the creator rule out, so only the draft
    stamp makes it the caller's."""
    row = DataContractDb(id=str(uuid.uuid4()), name="orders", version="1.1.0",
                         status="draft", owner_team_id=team.id, draft_owner_id=owner,
                         created_by=PRODUCER)
    row.version_family_id = row.id
    db_session.add(row)
    db_session.commit()
    return row.id


@pytest.mark.parametrize("owner", [SP_NAME, SP_EMAIL])
def test_a_draft_owner_whose_username_isnt_the_email(as_persona, db_session, team, owner):
    """The routes stamp the username and the assistant tools the email: either
    one is the caller's, for reading, committing and discarding (#2066)."""
    cid = _personal_draft(db_session, team, owner)
    assert _reads(as_persona("sp"), db_session, cid) == ALL
    assert _reads(as_persona("creator"), db_session, cid) == NONE

    other = as_persona("creator").post(f"/api/data-contracts/{cid}/commit", json={
        "new_version": "1.1.0", "change_summary": "ready"})
    assert other.status_code == 403, other.text
    committed = as_persona("sp").post(f"/api/data-contracts/{cid}/commit", json={
        "new_version": "1.1.0", "change_summary": "ready"})
    assert committed.status_code == 200, committed.text
    db_session.expire_all()
    assert db_session.get(DataContractDb, cid).draft_owner_id is None

    discarded_id = _personal_draft(db_session, team, owner)
    assert as_persona("creator").delete(
        f"/api/data-contracts/{discarded_id}/discard").status_code == 403
    discarded = as_persona("sp").delete(f"/api/data-contracts/{discarded_id}/discard")
    assert discarded.status_code == 200, discarded.text
    db_session.expire_all()
    assert db_session.get(DataContractDb, discarded_id) is None
