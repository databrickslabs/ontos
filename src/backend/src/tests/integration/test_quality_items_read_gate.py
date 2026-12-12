"""The generic quality-items routes apply the product and contract read gates.

``GET /api/entities/{type}/{id}/quality-items`` and ``.../quality-items/summary``
(#2011) answer, for a ``data_product`` or ``data_contract``, the way the product
page and the contract routes do: 404 with the entity's not-found body when it's
missing or the caller can't read it, 200 otherwise. ``POST .../quality-items``
(#2017) applies the same gate and writes nothing when it denies. Other entity
types are unchanged.
"""
import json
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb
from src.db_models.quality import QualityItemDb
from src.db_models.settings import AppRoleDb
from src.models.users import UserInfo

ADMIN = "admin@example.com"
PRODUCER = "producer@example.com"
CONSUMER = "consumer@example.com"
STEWARD = "steward@example.com"
DOMAINS_ONLY = "domains-only@example.com"
DOMAINS_ONLY_GROUP = "quality-domains-only"
DOMAINS_WRITER = "domains-writer@example.com"
DOMAINS_WRITER_GROUP = "quality-domains-writer"

# email, groups (the default roles map these groups to the role in the comment)
PERSONAS = {
    "admin": (ADMIN, ["test_admins"]),  # app admin
    "producer": (PRODUCER, ["data-producers"]),  # Data Producer, owner of the drafts
    "consumer": (CONSUMER, ["data-consumers"]),  # Data Consumer
    # Data Steward: data-domains write, reads no draft it doesn't own
    "steward": (STEWARD, ["data-stewards"]),
    # the drafts' owner, with data-domains write through the steward role
    "owner_writer": (PRODUCER, ["data-producers", "data-stewards"]),
    # data-domains read only: may call the routes, may read no product or contract
    "domains_only": (DOMAINS_ONLY, [DOMAINS_ONLY_GROUP]),
    # data-domains write only: may call the create route, may read no product or contract
    "domains_writer": (DOMAINS_WRITER, [DOMAINS_WRITER_GROUP]),
}

ROUTES = [
    "/api/entities/{type}/{id}/quality-items",
    "/api/entities/{type}/{id}/quality-items/summary",
]

NOT_FOUND = {
    "data_product": {"detail": "Data product not found"},
    "data_contract": {"detail": "Contract not found"},
}


@pytest.fixture
def as_persona(client):
    """Switch the caller of ``client`` to one of ``PERSONAS``."""
    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1", groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    return _switch


@pytest.fixture
def entities(db_session):
    """A draft (owned by the producer) and an active product and contract, each with
    one quality item, and an id that matches nothing.

    Opens a SAVEPOINT first: a request that answers 404 rolls its session back,
    and inside a savepoint that undoes only the request, not the test's data.
    """
    db_session.connection().begin_nested()
    ids = {}
    for status in ("draft", "active"):
        product = DataProductDb(
            id=str(uuid.uuid4()), name=f"quality-{status}", version="1.0.0", status=status,
            draft_owner_id=PRODUCER if status == "draft" else None,
        )
        family = str(uuid.uuid4())
        contract = DataContractDb(
            id=family, name=f"quality_{status}", version="1.0.0", status=status,
            version_family_id=family,
            draft_owner_id=PRODUCER if status == "draft" else None,
        )
        db_session.add_all([product, contract])
        db_session.flush()
        for entity_type, row in (("data_product", product), ("data_contract", contract)):
            db_session.add(QualityItemDb(
                entity_type=entity_type, entity_id=row.id, dimension="accuracy",
                source="manual", score_percent=80.0,
            ))
            ids[(entity_type, status)] = row.id
    for entity_type in ("data_product", "data_contract"):
        ids[(entity_type, "missing")] = str(uuid.uuid4())
    db_session.commit()
    return ids


def _add_domains_role(db_session, level, group):
    db_session.add(AppRoleDb(
        id=str(uuid.uuid4()),
        name=f"Quality domains {level} {uuid.uuid4().hex[:8]}",
        description=f"data-domains {level} only",
        feature_permissions=json.dumps({"data-domains": level}),
        assigned_groups=json.dumps([group]),
        home_sections="[]",
        approval_privileges="{}",
        is_admin=False,
    ))
    db_session.commit()


@pytest.fixture
def domains_only_role(db_session):
    """A role with data-domains read and no data-products or data-contracts access."""
    _add_domains_role(db_session, "Read-only", DOMAINS_ONLY_GROUP)


@pytest.fixture
def domains_writer_role(db_session):
    """A role with data-domains write and no data-products or data-contracts access."""
    _add_domains_role(db_session, "Read/Write", DOMAINS_WRITER_GROUP)


CASES = [
    # (entity type, state, persona, expected status)
    (entity_type, state, persona, expected)
    for entity_type in ("data_product", "data_contract")
    for state, persona, expected in [
        ("draft", "admin", 200),
        ("draft", "producer", 200),
        ("draft", "consumer", 404),
        ("active", "admin", 200),
        ("active", "producer", 200),
        ("active", "consumer", 200),
        ("missing", "admin", 404),
        ("missing", "producer", 404),
        ("missing", "consumer", 404),
    ]
]


def _responses(client, entity_type, entity_id):
    return {r: client.get(r.format(type=entity_type, id=entity_id)) for r in ROUTES}


@pytest.mark.parametrize("entity_type,state,persona,expected", CASES,
                         ids=[f"{t}-{s}-{p}" for t, s, p, _ in CASES])
def test_quality_routes_follow_the_entity_read_gate(
        as_persona, entities, entity_type, state, persona, expected):
    entity_id = entities[(entity_type, state)]
    responses = _responses(as_persona(persona), entity_type, entity_id)
    assert {r: x.status_code for r, x in responses.items() if x.status_code != expected} == {}
    items, summary = (responses[r].json() for r in ROUTES)
    if expected == 404:
        assert items == summary == NOT_FOUND[entity_type]
    else:
        assert [i["entity_id"] for i in items] == [entity_id]
        assert summary["items_count"] == 1


@pytest.mark.parametrize("entity_type", ["data_product", "data_contract"])
def test_the_entity_feature_is_required(as_persona, entities, domains_only_role, entity_type):
    """data-domains read alone doesn't open a published product's or contract's items."""
    client = as_persona("domains_only")
    # The persona passes the routes' own data-domains check ...
    domain = _responses(client, "data_domain", str(uuid.uuid4()))
    assert {r: x.status_code for r, x in domain.items()} == {r: 200 for r in ROUTES}
    # ... so the 403 comes from the entity's feature check.
    feature = {"data_product": "data-products", "data_contract": "data-contracts"}[entity_type]
    responses = _responses(client, entity_type, entities[(entity_type, "active")])
    assert {r: x.status_code for r, x in responses.items()} == {r: 403 for r in ROUTES}
    assert all(f"'{feature}'" in x.json()["detail"] for x in responses.values())


@pytest.mark.parametrize("entity_type", ["data_domain", "asset"])
def test_other_entity_types_are_unchanged(as_persona, entities, entity_type):
    """No existence or read-rule check for the other types: an unknown id lists nothing."""
    responses = _responses(as_persona("consumer"), entity_type, str(uuid.uuid4()))
    assert {r: x.status_code for r, x in responses.items()} == {r: 200 for r in ROUTES}
    assert responses[ROUTES[0]].json() == []


# ── POST .../quality-items (#2017) ──────────────────────────────────────────

CREATE_ROUTE = ROUTES[0]

CREATE_CASES = [
    # (entity type, state, persona, expected status)
    (entity_type, state, persona, expected)
    for entity_type in ("data_product", "data_contract")
    for state, persona, expected in [
        ("draft", "admin", 201),
        ("draft", "owner_writer", 201),
        ("draft", "steward", 404),  # may write quality items, can't open the draft
        ("draft", "consumer", 403),  # no data-domains write
        ("active", "admin", 201),
        ("active", "owner_writer", 201),
        ("active", "steward", 201),
        ("active", "consumer", 403),
        ("missing", "admin", 404),
        ("missing", "owner_writer", 404),
        ("missing", "steward", 404),
        ("missing", "consumer", 403),
    ]
]


def _payload(entity_type, entity_id):
    return {
        "entity_type": entity_type, "entity_id": entity_id,
        "dimension": "completeness", "source": "manual", "score_percent": 50.0,
    }


def _item_count(db_session, entity_type, entity_id):
    db_session.expire_all()
    return db_session.query(QualityItemDb).filter_by(
        entity_type=entity_type, entity_id=entity_id).count()


@pytest.mark.parametrize("entity_type,state,persona,expected", CREATE_CASES,
                         ids=[f"{t}-{s}-{p}" for t, s, p, _ in CREATE_CASES])
def test_create_follows_the_entity_read_gate(
        as_persona, db_session, entities, entity_type, state, persona, expected):
    entity_id = entities[(entity_type, state)]
    before = _item_count(db_session, entity_type, entity_id)
    response = as_persona(persona).post(
        CREATE_ROUTE.format(type=entity_type, id=entity_id), json=_payload(entity_type, entity_id))
    assert response.status_code == expected, response.text
    after = _item_count(db_session, entity_type, entity_id)
    if expected == 201:
        assert response.json()["entity_id"] == entity_id
        assert after == before + 1
    else:
        assert after == before
    if expected == 404:
        assert response.json() == NOT_FOUND[entity_type]


@pytest.mark.parametrize("entity_type", ["data_product", "data_contract"])
def test_create_requires_the_entity_feature(
        as_persona, db_session, entities, domains_writer_role, entity_type):
    """data-domains write alone doesn't let a caller add items to a published product
    or contract."""
    client = as_persona("domains_writer")
    # The persona passes the route's own data-domains write check ...
    domain_id = str(uuid.uuid4())
    domain = client.post(CREATE_ROUTE.format(type="data_domain", id=domain_id),
                         json=_payload("data_domain", domain_id))
    assert domain.status_code == 201, domain.text
    # ... so the 403 comes from the entity's feature check, and nothing is written.
    entity_id = entities[(entity_type, "active")]
    before = _item_count(db_session, entity_type, entity_id)
    response = client.post(CREATE_ROUTE.format(type=entity_type, id=entity_id),
                           json=_payload(entity_type, entity_id))
    assert response.status_code == 403
    feature = {"data_product": "data-products", "data_contract": "data-contracts"}[entity_type]
    assert f"'{feature}'" in response.json()["detail"]
    assert _item_count(db_session, entity_type, entity_id) == before


@pytest.mark.parametrize("entity_type", ["data_domain", "asset"])
def test_create_for_other_entity_types_is_unchanged(as_persona, entities, entity_type):
    """No existence or read-rule check for the other types: a writer may add items."""
    entity_id = str(uuid.uuid4())
    response = as_persona("steward").post(CREATE_ROUTE.format(type=entity_type, id=entity_id),
                                          json=_payload(entity_type, entity_id))
    assert response.status_code == 201, response.text
