"""A data-product subscriber is the caller's username or email (#2084).

``POST /subscribe`` stamps ``subscriber_email`` with the username, the agreement
wizard with the email. A caller whose two differ (a service principal: its
username is its application id) lost an email-stamped subscription: the status
said not subscribed, my subscriptions left it out, the family's latest wasn't
elevated, subscribing again added a second row and unsubscribing left the row.
Either stamp is now the caller's, trimmed and case-insensitive (as the draft
owner, #2082); another consumer's requests never touch it.
"""
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_products import DataProductDb, DataProductSubscriptionDb
from src.models.users import UserInfo

# A service principal: its username (the application id) isn't its email
SP_NAME = "8f0c2a4e-sp-application-id"
SP_EMAIL = "sp@example.com"
CONSUMER = "consumer@example.com"

PERSONAS = {
    "sp": (SP_NAME, SP_EMAIL, ["data-consumers"]),
    "consumer": (CONSUMER, CONSUMER, ["data-consumers"]),
}

# The route's username, the wizard's email, and an email with other case and padding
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


def _family(db_session, stamp=None):
    """A published product, an in-flight draft of it, and (optionally) a
    subscription to the published one stamped with ``stamp``."""
    published = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.0.0",
                              status="active", publication_scope="organization")
    published.version_family_id = published.id
    draft = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.1.0", status="draft",
                          publication_scope="none", version_family_id=published.id,
                          parent_product_id=published.id)
    db_session.add_all([published, draft])
    if stamp is not None:
        db_session.add(DataProductSubscriptionDb(id=str(uuid.uuid4()), product_id=published.id,
                                                 subscriber_email=stamp))
    db_session.flush()
    return published.id, draft.id


def _rows(db_session, product_id):
    db_session.expire_all()
    return sorted(r.subscriber_email for r in db_session.query(DataProductSubscriptionDb)
                  .filter(DataProductSubscriptionDb.product_id == product_id))


def _reads(client, published_id):
    status = client.get(f"/api/data-products/{published_id}/subscription")
    assert status.status_code == 200, status.text
    mine = client.get("/api/data-products/my-subscriptions")
    assert mine.status_code == 200, mine.text
    latest = client.get(f"/api/data-products/families/{published_id}/latest")
    assert latest.status_code == 200, latest.text
    return {
        "subscribed": status.json()["subscribed"],
        "mine": [p["id"] for p in mine.json()],
        "latest": latest.json()["version"],
    }


@pytest.mark.parametrize("stamp", STAMPS)
def test_either_stamp_is_the_subscribers_and_not_another_consumers(as_persona, db_session, stamp):
    published_id, _ = _family(db_session, stamp)
    assert _reads(as_persona("sp"), published_id) == {
        "subscribed": True, "mine": [published_id], "latest": "1.1.0"}
    assert _reads(as_persona("consumer"), published_id) == {
        "subscribed": False, "mine": [], "latest": "1.0.0"}


@pytest.mark.parametrize("stamp", STAMPS)
def test_subscribing_again_adds_no_row_and_unsubscribing_removes_it(as_persona, db_session,
                                                                    stamp):
    published_id, _ = _family(db_session, stamp)
    consumer = as_persona("consumer")
    assert consumer.delete(f"/api/data-products/{published_id}/subscribe").status_code == 200
    assert _rows(db_session, published_id) == [stamp]

    sp = as_persona("sp")
    again = sp.post(f"/api/data-products/{published_id}/subscribe", json={})
    assert again.status_code == 200, again.text
    assert _rows(db_session, published_id) == [stamp]

    gone = sp.delete(f"/api/data-products/{published_id}/subscribe")
    assert gone.status_code == 200, gone.text
    assert gone.json()["subscribed"] is False
    assert _rows(db_session, published_id) == []
    assert _reads(sp, published_id)["subscribed"] is False


def test_the_route_stamps_the_username_and_another_consumer_subscribes_apart(as_persona,
                                                                           db_session):
    """End to end: POST stamps the application id; a second consumer gets a
    row of their own, and each unsubscribe removes only its own."""
    published_id, _ = _family(db_session)
    sp = as_persona("sp")
    created = sp.post(f"/api/data-products/{published_id}/subscribe", json={})
    assert created.status_code == 200, created.text
    assert _rows(db_session, published_id) == [SP_NAME]

    consumer = as_persona("consumer")
    assert consumer.post(f"/api/data-products/{published_id}/subscribe",
                         json={}).status_code == 200
    assert _rows(db_session, published_id) == sorted([CONSUMER, SP_NAME])
    assert consumer.delete(f"/api/data-products/{published_id}/subscribe").status_code == 200
    assert _rows(db_session, published_id) == [SP_NAME]
    assert _reads(as_persona("sp"), published_id)["subscribed"] is True
