"""Refusals of the contract personal-draft routes keep their status (#1984).

``POST /api/data-contracts/{id}/commit`` raised its own 400 for a missing
``new_version`` (or ``change_summary``) inside the handler, and the handler's broad
``except`` re-wrapped it as ``500 Failed to commit draft``. ``clone-for-editing`` did
the same with its 404 for an unknown contract. Both now pass through, and the commit
refusals carry a code the dialog translates.
"""
import uuid

import pytest


def _contract(client):
    resp = client.post("/api/data-contracts", json={
        "name": f"Orders {uuid.uuid4().hex[:6]}", "version": "1.0.0", "status": "draft",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()


def _draft(client):
    resp = client.post(f"/api/data-contracts/{_contract(client)['id']}/clone-for-editing")
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.parametrize("body", [
    {"change_summary": "Added a column"},
    {"new_version": "", "change_summary": "Added a column"},
    {"new_version": "   ", "change_summary": "Added a column"},
    {"new_version": None, "change_summary": "Added a column"},
    {"new_version": 2, "change_summary": "Added a column"},
])
def test_a_commit_without_a_new_version_is_a_coded_400(client, db_session, body):
    draft = _draft(client)

    resp = client.post(f"/api/data-contracts/{draft['id']}/commit", json=body)

    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == {
        "code": "new_version_required", "message": "new_version is required",
    }


@pytest.mark.parametrize("summary", [None, "", "  "])
def test_a_commit_without_a_change_summary_is_a_coded_400(client, db_session, summary):
    draft = _draft(client)
    body = {"new_version": "1.1.0"}
    if summary is not None:
        body["change_summary"] = summary

    resp = client.post(f"/api/data-contracts/{draft['id']}/commit", json=body)

    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == {
        "code": "change_summary_required", "message": "change_summary is required",
    }


def test_a_refused_commit_leaves_the_draft_personal(client, db_session):
    from src.db_models.data_contracts import DataContractDb

    draft = _draft(client)

    resp = client.post(f"/api/data-contracts/{draft['id']}/commit", json={"change_summary": "x"})

    assert resp.status_code == 400, resp.text
    db_session.expire_all()
    row = db_session.get(DataContractDb, draft["id"])
    assert row.draft_owner_id == draft["draft_owner_id"]
    assert row.version == draft["version"]


def test_a_badly_formatted_version_is_still_a_400(client, db_session):
    draft = _draft(client)

    resp = client.post(
        f"/api/data-contracts/{draft['id']}/commit",
        json={"new_version": "one", "change_summary": "Added a column"},
    )

    assert resp.status_code == 400, resp.text
    assert "X.Y.Z" in resp.json()["detail"]


def test_a_valid_commit_still_succeeds(client, db_session):
    draft = _draft(client)

    resp = client.post(
        f"/api/data-contracts/{draft['id']}/commit",
        json={"new_version": "1.1.0", "change_summary": "Added a column"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["version"] == "1.1.0"


def test_a_commit_by_someone_else_than_the_draft_owner_is_still_a_403(client, db_session):
    from src.db_models.data_contracts import DataContractDb

    draft = _draft(client)
    row = db_session.get(DataContractDb, draft["id"])
    row.draft_owner_id = "someone-else@example.com"
    db_session.flush()

    resp = client.post(
        f"/api/data-contracts/{draft['id']}/commit",
        json={"new_version": "1.1.0", "change_summary": "Added a column"},
    )

    assert resp.status_code == 403, resp.text


def test_cloning_an_unknown_contract_for_editing_is_a_404(client, db_session):
    resp = client.post(f"/api/data-contracts/{uuid.uuid4()}/clone-for-editing")

    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "Contract not found"
