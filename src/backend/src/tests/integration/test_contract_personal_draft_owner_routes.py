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
