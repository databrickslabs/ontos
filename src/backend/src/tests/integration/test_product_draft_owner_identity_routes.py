"""A data product's draft owner is the caller's username or email (#2082).

The routes stamp ``draft_owner_id`` with the username, the assistant tools
with the email. A caller whose two differ (a service principal: its username
is its application id) lost their own product: GET by id and ``/versions``
answered 404, the list left it out, PUT answered 403, and commit and discard
of an email-stamped draft answered 403. Either stamp is now the caller's,
trimmed and case-insensitive (as contracts, #2066); another producer is
still refused.
"""
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_products import DataProductDb
from src.models.users import UserInfo

# A service principal: its username (the application id) isn't its email
SP_NAME = "8f0c2a4e-sp-application-id"
SP_EMAIL = "sp@example.com"
PRODUCER = "producer@example.com"

PERSONAS = {
    "sp": (SP_NAME, SP_EMAIL, ["data-producers"]),
    "producer": (PRODUCER, PRODUCER, ["data-producers"]),
}

# The stamp forms: the routes' username, the tools' email, and an email as a
# hand-edited or imported row may hold it (case and padding)
STAMPS = [SP_NAME, SP_EMAIL, "  SP@Example.COM "]


@pytest.fixture
def as_persona(client):
    def _switch(persona):
        username, email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=username, email=email, user=username, ip="127.0.0.1",
                            groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    yield _switch
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


@pytest.fixture
def savepoint(db_session):
    """A request that answers 404 rolls its session back; inside a SAVEPOINT
    that undoes only the request, not the test's data."""
    db_session.connection().begin_nested()


def _family(db_session, owner):
    """A published product and a personal draft of it stamped with ``owner``."""
    published = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.0.0",
                              status="active", publication_scope="organization")
    published.version_family_id = published.id
    draft = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.1.0", status="draft",
                          publication_scope="none", draft_owner_id=owner,
                          version_family_id=published.id, parent_product_id=published.id)
    db_session.add_all([published, draft])
    db_session.flush()
    return published.id, draft.id


def _reads(client, published_id, draft_id):
    """What the caller gets of the draft: GET, list, /versions (of the draft and
    of its published version), the family's latest, and the edit rule."""
    listed = client.get("/api/data-products")
    assert listed.status_code == 200, listed.text
    versions = client.get(f"/api/data-products/{published_id}/versions")
    assert versions.status_code == 200, versions.text
    latest = client.get(f"/api/data-products/families/{published_id}/latest")
    assert latest.status_code == 200, latest.text
    access = client.get(f"/api/data-products/{draft_id}/my-access")
    return {
        "get": client.get(f"/api/data-products/{draft_id}").status_code,
        "listed": any(p["id"] == draft_id for p in listed.json()),
        "own_versions": client.get(f"/api/data-products/{draft_id}/versions").status_code,
        "in_versions": any(v["id"] == draft_id for v in versions.json()),
        "latest_is_draft": latest.json()["id"] == draft_id,
        "can_write": access.status_code == 200 and access.json()["can_write"],
    }


OWNER_READS = {"get": 200, "listed": True, "own_versions": 200, "in_versions": True,
               "latest_is_draft": True, "can_write": True}
OTHER_READS = {"get": 404, "listed": False, "own_versions": 404, "in_versions": False,
               "latest_is_draft": False, "can_write": False}


@pytest.mark.parametrize("stamp", STAMPS)
def test_either_stamp_is_the_owners_and_not_another_producers(as_persona, db_session, savepoint,
                                                              stamp):
    published_id, draft_id = _family(db_session, stamp)
    assert _reads(as_persona("sp"), published_id, draft_id) == OWNER_READS
    assert _reads(as_persona("producer"), published_id, draft_id) == OTHER_READS


@pytest.mark.parametrize("stamp", STAMPS)
def test_either_stamp_commits_and_discards_for_its_owner_only(as_persona, db_session, savepoint,
                                                              stamp):
    _, draft_id = _family(db_session, stamp)
    body = {"new_version": "1.1.0", "change_summary": "ready"}
    refused = as_persona("producer").post(f"/api/data-products/{draft_id}/commit", json=body)
    assert refused.status_code == 403, refused.text
    committed = as_persona("sp").post(f"/api/data-products/{draft_id}/commit", json=body)
    assert committed.status_code == 200, committed.text
    db_session.expire_all()
    assert db_session.get(DataProductDb, draft_id).draft_owner_id is None

    _, discard_id = _family(db_session, stamp)
    refused = as_persona("producer").delete(f"/api/data-products/{discard_id}/discard")
    assert refused.status_code == 403, refused.text
    discarded = as_persona("sp").delete(f"/api/data-products/{discard_id}/discard")
    assert discarded.status_code == 200, discarded.text
    db_session.expire_all()
    assert db_session.get(DataProductDb, discard_id) is None


def test_the_routes_username_stamp_keeps_a_created_product_its_creators(as_persona, db_session,
                                                                       savepoint):
    """End to end: POST stamps the application id; its creator reads and edits it."""
    payload = {"apiVersion": "v1.0.0", "kind": "DataProduct", "id": str(uuid.uuid4()),
               "name": "sp-made", "version": "1.0.0", "status": "draft"}
    sp = as_persona("sp")
    created = sp.post("/api/data-products", json=payload)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    db_session.expire_all()
    assert db_session.get(DataProductDb, pid).draft_owner_id == SP_NAME

    assert sp.get(f"/api/data-products/{pid}").status_code == 200
    assert any(p["id"] == pid for p in sp.get("/api/data-products").json())
    assert sp.get(f"/api/data-products/{pid}/versions").status_code == 200
    edited = sp.put(f"/api/data-products/{pid}", json={**payload, "id": pid, "name": "sp-made-2"})
    assert edited.status_code == 200, edited.text

    producer = as_persona("producer")
    assert producer.get(f"/api/data-products/{pid}").status_code == 404
    assert producer.put(f"/api/data-products/{pid}",
                        json={**payload, "id": pid}).status_code == 403
