"""The generic quality-items routes apply the product and contract read gates.

``GET /api/entities/{type}/{id}/quality-items`` and ``.../quality-items/summary``
(#2011) answer, for a ``data_product`` or ``data_contract``, the way the product
page and the contract routes do: 404 with the entity's not-found body when it's
missing or the caller can't read it, 200 otherwise. ``POST .../quality-items``
(#2017) applies the same gate and writes nothing when it denies.
``PUT``/``DELETE /api/quality-items/{id}`` run it on the item's stored entity and
answer 404 when the item is missing or its entity is missing or unreadable,
changing nothing. Other entity types are unchanged.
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
    The tests end each read of the test session before the next request (see
    ``_end_read``).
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


def _end_read(db_session):
    """End the test session's transaction after a read (it wrote nothing).

    Inside the ``entities`` savepoint each transaction of a session on the
    test's connection is a savepoint of its own. One the test session left open
    across a request is gone once a session that began before it (the app's
    managers' session, when it is a separate one) rolls back to its own
    savepoint, and the test's teardown then fails with "no such savepoint".
    """
    db_session.commit()


def _item_count(db_session, entity_type, entity_id):
    db_session.expire_all()
    count = db_session.query(QualityItemDb).filter_by(
        entity_type=entity_type, entity_id=entity_id).count()
    _end_read(db_session)
    return count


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


# ── PUT/DELETE /api/quality-items/{id} ──────────────────────────────────────

ITEM_ROUTE = "/api/quality-items/{id}"
ITEM_NOT_FOUND = {"detail": "Quality item not found"}


@pytest.fixture
def items(db_session, entities):
    """The id of each entity's quality item, plus an item whose product or contract
    is missing (``orphan``) and an id that matches no item (``missing``)."""
    ids = {}
    for (entity_type, state), entity_id in entities.items():
        if state == "missing":
            orphan = QualityItemDb(
                entity_type=entity_type, entity_id=entity_id, dimension="accuracy",
                source="manual", score_percent=80.0,
            )
            db_session.add(orphan)
            db_session.flush()
            ids[(entity_type, "orphan")] = orphan.id
            ids[(entity_type, "missing")] = str(uuid.uuid4())
        else:
            ids[(entity_type, state)] = db_session.query(QualityItemDb).filter_by(
                entity_type=entity_type, entity_id=entity_id).one().id
    db_session.commit()
    return ids


ITEM_CASES = [
    # (entity type, state, persona, expected status of a PUT; a DELETE's 2xx is 204)
    (entity_type, state, persona, expected)
    for entity_type in ("data_product", "data_contract")
    for state, persona, expected in [
        ("draft", "admin", 200),
        ("draft", "owner_writer", 200),
        ("draft", "steward", 404),  # may write quality items, can't open the draft
        ("draft", "consumer", 403),  # no data-domains write
        ("active", "admin", 200),
        ("active", "owner_writer", 200),
        ("active", "steward", 200),
        ("active", "consumer", 403),
        ("orphan", "admin", 404),
        ("orphan", "owner_writer", 404),
        ("orphan", "steward", 404),
        ("orphan", "consumer", 403),
        ("missing", "admin", 404),
        ("missing", "owner_writer", 404),
        ("missing", "steward", 404),
        ("missing", "consumer", 403),
    ]
]
ITEM_IDS = [f"{t}-{s}-{p}" for t, s, p, _ in ITEM_CASES]


def _item(db_session, item_id):
    db_session.expire_all()
    row = db_session.get(QualityItemDb, uuid.UUID(str(item_id)))
    found = None if row is None else (row.score_percent, row.dimension)
    _end_read(db_session)
    return found


@pytest.mark.parametrize("entity_type,state,persona,expected", ITEM_CASES, ids=ITEM_IDS)
def test_update_follows_the_entity_read_gate(
        as_persona, db_session, items, entity_type, state, persona, expected):
    item_id = items[(entity_type, state)]
    before = _item(db_session, item_id)
    response = as_persona(persona).put(ITEM_ROUTE.format(id=item_id), json={"score_percent": 12.5})
    assert response.status_code == expected, response.text
    if expected == 200:
        assert response.json()["score_percent"] == 12.5
        assert _item(db_session, item_id) == (12.5, before[1])
    else:
        assert _item(db_session, item_id) == before
    if expected == 404:
        assert response.json() == ITEM_NOT_FOUND


@pytest.mark.parametrize("entity_type,state,persona,expected", ITEM_CASES, ids=ITEM_IDS)
def test_delete_follows_the_entity_read_gate(
        as_persona, db_session, items, entity_type, state, persona, expected):
    item_id = items[(entity_type, state)]
    before = _item(db_session, item_id)
    response = as_persona(persona).delete(ITEM_ROUTE.format(id=item_id))
    assert response.status_code == (204 if expected == 200 else expected), response.text
    if expected == 200:
        assert _item(db_session, item_id) is None
    else:
        assert _item(db_session, item_id) == before
    if expected == 404:
        assert response.json() == ITEM_NOT_FOUND


@pytest.mark.parametrize("entity_type", ["data_product", "data_contract"])
def test_update_and_delete_without_the_entity_feature_answer_404(
        as_persona, db_session, items, domains_writer_role, entity_type):
    """data-domains write alone doesn't let a caller change or remove a published
    product's or contract's items, and the answer is the missing item's 404, so
    the caller can't tell an existing item from a missing one."""
    client = as_persona("domains_writer")
    item_id = items[(entity_type, "active")]
    before = _item(db_session, item_id)
    for response in (client.put(ITEM_ROUTE.format(id=item_id), json={"score_percent": 1.0}),
                     client.delete(ITEM_ROUTE.format(id=item_id))):
        assert response.status_code == 404, response.text
        assert response.json() == ITEM_NOT_FOUND
    assert _item(db_session, item_id) == before


def test_update_and_delete_accept_a_non_canonical_uuid(as_persona, db_session, items):
    """The gate and the handler look the item up by the same, canonical id."""
    item_id = items[("data_product", "active")]
    hex_id = uuid.UUID(str(item_id)).hex
    client = as_persona("admin")
    updated = client.put(ITEM_ROUTE.format(id=hex_id), json={"score_percent": 12.5})
    assert updated.status_code == 200, updated.text
    assert _item(db_session, item_id)[0] == 12.5
    assert client.delete(ITEM_ROUTE.format(id=hex_id)).status_code == 204
    assert _item(db_session, item_id) is None


def test_update_and_delete_of_a_malformed_id_answer_404(as_persona):
    client = as_persona("admin")
    for response in (client.put(ITEM_ROUTE.format(id="not-a-uuid"), json={"score_percent": 1.0}),
                     client.delete(ITEM_ROUTE.format(id="not-a-uuid"))):
        assert response.status_code == 404, response.text
        assert response.json() == ITEM_NOT_FOUND


@pytest.mark.parametrize("entity_type", ["data_domain", "asset"])
def test_update_and_delete_for_other_entity_types_are_unchanged(
        as_persona, db_session, entities, entity_type):
    """No existence or read-rule check for the other types: a writer may change and
    remove an item whose entity id matches nothing."""
    row = QualityItemDb(entity_type=entity_type, entity_id=str(uuid.uuid4()),
                        dimension="accuracy", source="manual", score_percent=80.0)
    db_session.add(row)
    db_session.commit()
    client = as_persona("steward")
    updated = client.put(ITEM_ROUTE.format(id=row.id), json={"score_percent": 10.0})
    assert updated.status_code == 200, updated.text
    assert client.delete(ITEM_ROUTE.format(id=row.id)).status_code == 204
    assert _item(db_session, row.id) is None


# ── POST /api/data-contracts/{id}/quality-results (#898) ────────────────────

RESULTS_ROUTE = "/api/data-contracts/{id}/quality-results"


def _column_rule(db_session, contract_id):
    """A column rule (nullValues on orders.order_id) of the contract: (rule id, column id)."""
    from src.db_models.data_contracts import DataQualityCheckDb, SchemaObjectDb, SchemaPropertyDb

    obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=contract_id, name="orders")
    db_session.add(obj)
    db_session.flush()
    col = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name="order_id", required=True)
    db_session.add(col)
    db_session.flush()
    check = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, property_id=col.id, name="no nulls",
                               type="library", metric="nullValues", must_be="0", dimension="completeness")
    db_session.add(check)
    db_session.commit()
    return check.id, col.id


RESULTS_CASES = [
    # the gates of creating a quality item of the contract
    ("draft", "admin", 201),
    ("draft", "owner_writer", 201),
    ("draft", "steward", 404),
    ("draft", "consumer", 403),
    ("active", "admin", 201),
    ("active", "steward", 201),
    ("active", "consumer", 403),
    ("missing", "admin", 404),
    ("missing", "consumer", 403),
]


@pytest.mark.parametrize("state,persona,expected", RESULTS_CASES,
                         ids=[f"{s}-{p}" for s, p, _ in RESULTS_CASES])
def test_run_results_follow_the_create_gates_and_link_rule_and_column(
        as_persona, db_session, entities, state, persona, expected):
    contract_id = entities[("data_contract", state)]
    check_id = property_id = None
    if state != "missing":
        check_id, property_id = _column_rule(db_session, contract_id)
    before = _item_count(db_session, "data_contract", contract_id)
    response = as_persona(persona).post(RESULTS_ROUTE.format(id=contract_id), json={
        "source": "dqx", "results": [{"check_id": check_id or "x", "checks_passed": 9, "checks_total": 10}]})
    assert response.status_code == expected, response.text
    after = _item_count(db_session, "data_contract", contract_id)
    if expected == 201:
        (item,) = response.json()
        assert (item["check_id"], item["property_id"]) == (check_id, property_id)
        assert (item["check_name"], item["property_name"], item["score_percent"]) == ("no nulls", "order_id", 90.0)
        assert after == before + 1
    else:
        assert after == before
    if expected == 404:
        assert response.json() == NOT_FOUND["data_contract"]


def test_run_results_need_data_domains_write_and_the_contract_feature(
        as_persona, db_session, entities, domains_writer_role):
    contract_id = entities[("data_contract", "active")]
    response = as_persona("domains_writer").post(RESULTS_ROUTE.format(id=contract_id), json={
        "results": [{"check_id": "x", "passed": True}]})
    assert response.status_code == 403, response.text


@pytest.mark.parametrize("body,code", [
    ({"results": [{"check_id": "no-such-rule", "passed": True}]}, "quality_item_check_not_found"),
    ({"results": [{"check_id": "RULE"}]}, "quality_result_score_missing"),
])
def test_run_results_are_refused_with_a_code_and_write_nothing(as_persona, db_session, entities, body, code):
    contract_id = entities[("data_contract", "active")]
    check_id, _ = _column_rule(db_session, contract_id)
    body = json.loads(json.dumps(body).replace("RULE", check_id))
    before = _item_count(db_session, "data_contract", contract_id)
    response = as_persona("admin").post(RESULTS_ROUTE.format(id=contract_id), json=body)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == code
    assert _item_count(db_session, "data_contract", contract_id) == before


@pytest.mark.parametrize("links,code", [
    ({"check_id": "no-such-rule"}, "quality_item_check_not_found"),
    ({"property_id": "no-such-column"}, "quality_item_property_not_found"),
])
def test_a_quality_item_with_a_bad_link_is_refused_with_a_code(as_persona, db_session, entities, links, code):
    contract_id = entities[("data_contract", "active")]
    response = as_persona("admin").post(
        CREATE_ROUTE.format(type="data_contract", id=contract_id),
        json={**_payload("data_contract", contract_id), **links})
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == code


def test_a_quality_item_names_its_rule_and_column(as_persona, db_session, entities):
    contract_id = entities[("data_contract", "active")]
    check_id, property_id = _column_rule(db_session, contract_id)
    client = as_persona("admin")
    created = client.post(CREATE_ROUTE.format(type="data_contract", id=contract_id),
                          json={**_payload("data_contract", contract_id), "check_id": check_id})
    assert created.status_code == 201, created.text
    assert created.json()["property_id"] == property_id
    listed = client.get(CREATE_ROUTE.format(type="data_contract", id=contract_id)).json()
    linked = [i for i in listed if i["check_id"] == check_id]
    assert [(i["check_name"], i["property_name"]) for i in linked] == [("no nulls", "order_id")]
    updated = client.put(f"/api/quality-items/{created.json()['id']}", json={"check_id": None})
    assert updated.status_code == 200, updated.text
    assert (updated.json()["check_id"], updated.json()["property_id"]) == (None, None)
