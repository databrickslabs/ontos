"""A contract's GET carries its personal draft owner and version lineage (#2002).

``GET /api/data-contracts/{id}`` used to answer ``draft_owner_id: null`` for a
personal draft (and no lineage), so the details page never showed Commit Changes /
Discard Draft. The owner, the parent and the family now come through, camelCase
on the wire like the list's ``DataContractSummary``.
"""
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_contracts import DataContractDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.models.users import UserInfo

OWNER = "owner@example.com"
FIELDS = ("draftOwnerId", "parentContractId", "versionFamilyId", "baseName", "changeSummary")


@pytest.fixture
def as_producer(client):
    async def _override():
        return UserInfo(username=OWNER, email=OWNER, user=OWNER, ip="127.0.0.1",
                        groups=["data-producers"])

    app.dependency_overrides[get_user_details_from_sdk] = _override
    yield client
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


@pytest.fixture
def parent(db_session):
    row = DataContractDb(id=str(uuid.uuid4()), name="Orders", version="1.0.0",
                         status="active", owner_team_id=None, created_by=OWNER)
    db_session.add(row)
    db_session.commit()
    return row


def test_the_personal_draft_get_names_its_owner_and_parent(as_producer, parent):
    resp = as_producer.post(f"/api/data-contracts/{parent.id}/clone-for-editing", json={})
    assert resp.status_code == 201, resp.text
    draft_id = resp.json()["id"]

    body = as_producer.get(f"/api/data-contracts/{draft_id}").json()
    assert body["draftOwnerId"] == OWNER
    assert body["parentContractId"] == parent.id
    assert body["versionFamilyId"] == parent.id
    assert body["baseName"] == "Orders"
    # camelCase on the wire, as the UI types; no snake_case twin
    assert "draft_owner_id" not in body and "parent_contract_id" not in body


def test_a_contract_that_is_not_a_personal_draft_has_no_owner(as_producer, parent):
    body = as_producer.get(f"/api/data-contracts/{parent.id}").json()
    assert set(FIELDS) <= set(body)
    assert body["draftOwnerId"] is None
    assert body["parentContractId"] is None


# --- A stamp outside the first stage is no personal draft (#2002 review) -------------

CONSUMER = "consumer@example.com"


@pytest.fixture
def as_user(client):
    def _switch(email, groups):
        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1",
                            groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    yield _switch
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


def _stamped(db_session, status):
    """A contract the owner stamped, moved on to ``status`` without clearing the stamp
    (as change-status did before #1941)."""
    db_session.connection().begin_nested()
    team = _team_of_owner(db_session)
    row = DataContractDb(id=str(uuid.uuid4()), name="Stale", version="1.0.0", status=status,
                         draft_owner_id=OWNER, created_by=OWNER, owner_team_id=team.id)
    db_session.add(row)
    db_session.commit()
    return row.id


def _team_of_owner(db_session):
    team = TeamDb(id=str(uuid.uuid4()), name=f"team-{uuid.uuid4().hex[:8]}",
                  created_by=OWNER, updated_by=OWNER)
    db_session.add(team)
    db_session.flush()
    db_session.add(TeamMemberDb(team_id=team.id, member_type="user",
                                member_identifier=OWNER, added_by=OWNER))
    return team


def test_a_draft_moved_to_proposed_by_change_status_is_no_personal_draft(as_user, db_session):
    """With or without #1941 (which clears the stamp on leaving draft), the owner of a
    proposed contract sees no personal draft."""
    db_session.connection().begin_nested()
    parent = DataContractDb(id=str(uuid.uuid4()), name="Orders", version="1.0.0",
                            status="active", owner_team_id=_team_of_owner(db_session).id,
                            created_by=OWNER)
    db_session.add(parent)
    db_session.commit()
    client = as_user(OWNER, ["data-producers"])
    draft_id = client.post(f"/api/data-contracts/{parent.id}/clone-for-editing",
                           json={}).json()["id"]
    assert client.get(f"/api/data-contracts/{draft_id}").json()["draftOwnerId"] == OWNER
    resp = client.post(f"/api/data-contracts/{draft_id}/change-status",
                       json={"new_status": "proposed"})
    assert resp.status_code == 200, resp.text
    body = client.get(f"/api/data-contracts/{draft_id}").json()
    assert body["status"] == "proposed"
    assert body["draftOwnerId"] is None


@pytest.mark.parametrize("status", ["proposed", "active", "deprecated"])
def test_the_get_and_the_list_hide_a_stale_stamp(as_user, db_session, status):
    cid = _stamped(db_session, status)
    readers = [(OWNER, ["data-producers"])]
    if status == "active":  # published: the consumer reads it too
        readers.append((CONSUMER, ["data-consumers"]))
    for email, groups in readers:
        client = as_user(email, groups)
        resp = client.get(f"/api/data-contracts/{cid}")
        assert resp.status_code == 200, (email, status, resp.text)
        assert resp.json()["draftOwnerId"] is None, (email, status)
        listed = [c for c in client.get("/api/data-contracts").json() if c["id"] == cid]
        assert len(listed) == 1, (email, status)
        assert listed[0].get("draftOwnerId", listed[0].get("draft_owner_id")) is None
        history = client.get(f"/api/data-contracts/{cid}/version-history")
        assert history.status_code == 200, history.text
        assert history.json()["current"]["draftOwnerId"] is None, (email, status)


def test_a_contract_read_model_built_from_a_stale_row_has_no_owner(db_session):
    """Every route that builds DataContractRead from the row (version-history, the
    drafts list, a new version) masks the stamp, not only the GET (#2002)."""
    from src.models.data_contracts_api import DataContractRead, DataContractSummary

    for status, owner in (("active", None), ("proposed", None), ("draft", OWNER)):
        row = db_session.get(DataContractDb, _stamped(db_session, status))
        assert DataContractRead.model_validate(row, from_attributes=True).draftOwnerId == owner
        assert DataContractSummary.model_validate(
            row, from_attributes=True).draftOwnerId == owner


@pytest.mark.parametrize("status", ["proposed", "active"])
def test_discard_outside_draft_is_refused_and_keeps_the_contract(as_user, db_session, status):
    cid = _stamped(db_session, status)
    client = as_user(OWNER, ["data-producers"])
    resp = client.delete(f"/api/data-contracts/{cid}/discard")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "personal_draft_not_in_draft"
    db_session.expire_all()
    assert db_session.get(DataContractDb, cid) is not None


@pytest.mark.parametrize("status", ["proposed", "active"])
def test_commit_outside_draft_is_refused_and_changes_nothing(as_user, db_session, status):
    cid = _stamped(db_session, status)
    client = as_user(OWNER, ["data-producers"])
    resp = client.post(f"/api/data-contracts/{cid}/commit",
                       json={"new_version": "2.0.0", "change_summary": "x"})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "personal_draft_not_in_draft"
    db_session.expire_all()
    row = db_session.get(DataContractDb, cid)
    assert (row.version, row.draft_owner_id) == ("1.0.0", OWNER)


def test_the_owner_still_discards_a_draft(as_user, db_session):
    cid = _stamped(db_session, "draft")
    client = as_user(OWNER, ["data-producers"])
    assert client.get(f"/api/data-contracts/{cid}").json()["draftOwnerId"] == OWNER
    assert client.delete(f"/api/data-contracts/{cid}/discard").status_code == 200


def test_a_custom_first_stage_is_judged_by_its_own_group_on_a_cold_cache(as_user, db_session):
    """The stage check loads the contract's group through the session: a personal draft
    in a custom group's first stage ('idea') is discarded, not refused as not-draft."""
    from src.controller.lifecycle_service import lifecycle_service

    def stage(key, category, order):
        return {'key': key, 'label': key.title(), 'category': category, 'color': None,
                'order': order, 'is_initial': order == 0}

    cid = _stamped(db_session, "idea")
    group = lifecycle_service.save_group(db_session, {
        'name': f'Ideas {uuid.uuid4().hex[:6]}', 'description': None,
        'entity_type': 'data_contract', 'is_default_for_type': False,
        'stages': [stage('idea', 'draft', 0), stage('live', 'active', 1),
                   stage('gone', 'retired', 2)],
        'transitions': [{'from_key': 'idea', 'to_key': 'live'},
                        {'from_key': 'live', 'to_key': 'gone'}],
    }, 'admin')
    row = db_session.get(DataContractDb, cid)
    row.lifecycle_stage_group_id = group.id
    db_session.commit()
    lifecycle_service.invalidate()
    try:
        from src.controller.data_contracts_manager import DataContractsManager

        DataContractsManager._require_personal_draft_stage(db_session, row, 'discard')
        lifecycle_service.invalidate()
        assert DataContractsManager.personal_draft_owner(row, db=db_session) == OWNER
    finally:
        lifecycle_service.invalidate()
