"""HTTP regressions for the compliance template routes, on the real managers and test database."""
import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.models.users import UserInfo

TEMPLATE_URL = "/api/compliance-templates"

NEW_TEMPLATE = {
    "name": "Governance",
    "entity_type": "data_product",
    "fields": [
        {"label": "Tier", "key": "tier", "reference_id": "tier", "value_type": "string"},
    ],
}


ADMIN_EMAIL = "admin@example.com"


@pytest.fixture(autouse=True)
def _as_admin(client, monkeypatch):
    """The caller is an admin: ADMIN on every feature. Other callers resolve as usual.

    The test roles don't grant ADMIN on the compliance features, so the admin persona
    is granted them here (the same as ``test_admins`` in production's Admin role).
    """
    from src.common import authorization
    from src.common.features import APP_FEATURES, FeatureAccessLevel

    original = authorization.resolve_effective_permissions

    async def _resolve(user_email, user_groups, request, *args, **kwargs):
        if user_email == ADMIN_EMAIL:
            return {feature: FeatureAccessLevel.ADMIN for feature in APP_FEATURES}
        return await original(user_email, user_groups, request, *args, **kwargs)

    monkeypatch.setattr(authorization, "resolve_effective_permissions", _resolve)

    async def _override():
        return UserInfo(username=ADMIN_EMAIL, email=ADMIN_EMAIL, user=ADMIN_EMAIL,
                        ip="127.0.0.1", groups=["admins"])

    app.dependency_overrides[get_user_details_from_sdk] = _override
    yield client


@pytest.fixture
def template(client, db_session):
    """A template with one field. A refused request rolls its session back, so the
    fixture's data sits in a SAVEPOINT that only the request's own rollback can reach."""
    db_session.connection().begin_nested()
    created = client.post(TEMPLATE_URL, json=NEW_TEMPLATE)
    assert created.status_code == 201, created.text
    return created.json()


def _stored_field(client, template_id, field_id):
    listed = client.get(TEMPLATE_URL, params={"entity_type": "data_product"})
    assert listed.status_code == 200, listed.text
    template = next(t for t in listed.json() if t["id"] == template_id)
    return next(f for f in template["fields"] if f["id"] == field_id)


@pytest.mark.parametrize("body", [
    {"possible_values": "abc"},
    {"possible_values": [1, 2]},
    {"possible_values": ["a", ""]},
    {"possible_values": ["a"]},  # a string field takes no vocabulary
    {"value_type": "bogus"},
    {"value_type": None},
    {"is_mandatory": "yes"},
    {"label": "   "},
    {"group_order": -1},
    {"bogus": 1},
])
def test_bad_field_update_answers_400_and_persists_nothing(client, template, body):
    field = template["fields"][0]
    before = _stored_field(client, template["id"], field["id"])

    response = client.put(f"{TEMPLATE_URL}/{template['id']}/fields/{field['id']}", json=body)

    assert response.status_code == 400, response.text
    after = _stored_field(client, template["id"], field["id"])
    assert after == before


def test_reads_still_work_after_a_refused_update(client, template):
    field = template["fields"][0]
    refused = client.put(f"{TEMPLATE_URL}/{template['id']}/fields/{field['id']}",
                         json={"possible_values": "abc"})
    assert refused.status_code == 400

    assert client.get(TEMPLATE_URL).status_code == 200
    assert client.get(TEMPLATE_URL, params={"entity_type": "data_product"}).status_code == 200

    # A valid edit still goes through after the refusal.
    accepted = client.put(f"{TEMPLATE_URL}/{template['id']}/fields/{field['id']}",
                          json={"label": "Business tier", "is_mandatory": True})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["label"] == "Business tier"
    assert accepted.json()["is_mandatory"] is True


@pytest.mark.parametrize("entity_type", ["data-product", "Data_Product", "product"])
def test_create_answers_400_for_an_unknown_entity_type_and_stores_nothing(client, db_session, entity_type):
    db_session.connection().begin_nested()
    body = dict(NEW_TEMPLATE, name=f"Typo {entity_type}", entity_type=entity_type)

    response = client.post(TEMPLATE_URL, json=body)

    assert response.status_code == 400, response.text
    listed = client.get(TEMPLATE_URL).json()
    assert all(t["name"] != body["name"] for t in listed)


def test_create_accepts_a_known_entity_type_other_than_products(client, db_session):
    db_session.connection().begin_nested()
    response = client.post(TEMPLATE_URL, json=dict(NEW_TEMPLATE, name="Tables", entity_type="table"))
    assert response.status_code == 201, response.text
    assert response.json()["entity_type"] == "table"


def test_activate_answers_400_for_a_stored_template_of_an_unknown_type(client, db_session):
    db_session.connection().begin_nested()
    from src.repositories.compliance_templates_repository import compliance_templates_repo
    stored = compliance_templates_repo.create_template(
        db_session, name="Legacy", entity_type="data-product", description=None, created_by=None,
    )
    db_session.commit()

    response = client.post(f"{TEMPLATE_URL}/{stored.id}/activate")

    assert response.status_code == 400, response.text


def test_a_missing_template_or_field_answers_404(client, template):
    missing = "00000000-0000-0000-0000-000000000000"
    field = {"label": "Owner", "key": "owner", "reference_id": "owner", "value_type": "string"}
    assert client.post(f"{TEMPLATE_URL}/{missing}/fields", json=field).status_code == 404
    assert client.put(f"{TEMPLATE_URL}/{template['id']}/fields/{missing}", json={"label": "x"}).status_code == 404
    assert client.delete(f"{TEMPLATE_URL}/{template['id']}/fields/{missing}").status_code == 404


def test_a_field_is_not_reached_through_another_templates_url(client, template):
    other = client.post(TEMPLATE_URL, json=dict(NEW_TEMPLATE, name="Other", fields=[]))
    assert other.status_code == 201, other.text
    field = template["fields"][0]

    updated = client.put(f"{TEMPLATE_URL}/{other.json()['id']}/fields/{field['id']}", json={"label": "Moved"})
    assert updated.status_code == 404, updated.text
    deleted = client.delete(f"{TEMPLATE_URL}/{other.json()['id']}/fields/{field['id']}")
    assert deleted.status_code == 404, deleted.text
    assert _stored_field(client, template["id"], field["id"])["label"] == "Tier"


# --- The vocabulary must fit the value type on create and add_field too -------------

def _field(**overrides):
    return {"label": "Tier", "key": "tier", "reference_id": "tier", "value_type": "string", **overrides}


@pytest.mark.parametrize("field, code", [
    (_field(value_type="enum"), "compliance_field_vocabulary_required"),
    (_field(value_type="enum", possible_values=[]), "compliance_field_vocabulary_required"),
    (_field(value_type="multi_enum", possible_values=None), "compliance_field_vocabulary_required"),
    (_field(value_type="string", possible_values=["a"]), "compliance_field_vocabulary_not_allowed"),
])
def test_create_refuses_a_vocabulary_that_does_not_fit_the_type(client, db_session, field, code):
    db_session.connection().begin_nested()
    body = dict(NEW_TEMPLATE, name="Bad vocabulary", fields=[field])

    response = client.post(TEMPLATE_URL, json=body)

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert detail["params"]["label"] == "Tier"
    assert all(t["name"] != "Bad vocabulary" for t in client.get(TEMPLATE_URL).json())


@pytest.mark.parametrize("field, code", [
    (_field(key="level", reference_id="level", value_type="enum"), "compliance_field_vocabulary_required"),
    (_field(key="level", reference_id="level", value_type="multi_enum", possible_values=[]),
     "compliance_field_vocabulary_required"),
    (_field(key="level", reference_id="level", value_type="numeric", possible_values=["1"]),
     "compliance_field_vocabulary_not_allowed"),
])
def test_add_field_refuses_a_vocabulary_that_does_not_fit_the_type(client, template, field, code):
    response = client.post(f"{TEMPLATE_URL}/{template['id']}/fields", json=field)

    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == code
    listed = client.get(TEMPLATE_URL, params={"entity_type": "data_product"}).json()
    stored = next(t for t in listed if t["id"] == template["id"])
    assert [f["key"] for f in stored["fields"]] == ["tier"]


@pytest.mark.parametrize("second, code, params", [
    (_field(key="other"), "compliance_field_duplicate_reference_id", {"referenceId": "tier"}),
    (_field(reference_id="other"), "compliance_field_duplicate_key", {"key": "tier"}),
])
def test_create_refuses_a_duplicate_id_with_a_code(client, db_session, second, code, params):
    db_session.connection().begin_nested()
    body = dict(NEW_TEMPLATE, name="Duplicate ids", fields=[_field(), second])

    response = client.post(TEMPLATE_URL, json=body)

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert (detail["code"], detail["params"]) == (code, params)
    assert all(t["name"] != "Duplicate ids" for t in client.get(TEMPLATE_URL).json())


@pytest.mark.parametrize("field, code", [
    (_field(key="other"), "compliance_field_duplicate_reference_id"),
    (_field(reference_id="other"), "compliance_field_duplicate_key"),
])
def test_add_field_refuses_a_duplicate_id_with_a_code(client, template, field, code):
    response = client.post(f"{TEMPLATE_URL}/{template['id']}/fields", json=field)

    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == code


def test_create_and_add_field_accept_an_enum_with_values(client, db_session):
    db_session.connection().begin_nested()
    body = dict(NEW_TEMPLATE, name="Good vocabulary",
                fields=[_field(value_type="enum", possible_values=["gold", "silver"])])
    created = client.post(TEMPLATE_URL, json=body)
    assert created.status_code == 201, created.text

    added = client.post(f"{TEMPLATE_URL}/{created.json()['id']}/fields",
                        json=_field(key="pii", reference_id="pii", value_type="multi_enum",
                                    possible_values=["email", "phone"]))
    assert added.status_code == 201, added.text


def test_update_field_answers_the_same_code(client, template):
    field = template["fields"][0]

    response = client.put(f"{TEMPLATE_URL}/{template['id']}/fields/{field['id']}", json={"value_type": "enum"})

    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "compliance_field_vocabulary_required"


# --- Defaults stored by reconcile are not user values ---------------------------------
# Every product update runs reconcile_entity, which stores each field's default as a row.
# Those rows must not lock the field (type change, vocabulary narrowing, delete) or the
# template (delete): nobody entered them.

PRODUCT_ID = "7d1c2a64-1f0e-4c55-9a3b-0c4d5e6f7a81"


@pytest.fixture
def defaulted(client, db_session):
    """An active template whose fields have defaults, reconciled onto a product."""
    from src.controller.compliance_templates_manager import compliance_templates_manager

    from src.db_models.data_products import DataProductDb

    db_session.connection().begin_nested()
    db_session.add(DataProductDb(id=PRODUCT_ID, name="Defaults product", version="1.0.0", status="draft", draft_owner_id=ADMIN_EMAIL,
                                 api_version="v1.0.0", kind="DataProduct"))
    db_session.flush()
    body = dict(NEW_TEMPLATE, name="Defaults", fields=[
        _field(default_value="gold"),
        _field(label="Level", key="level", reference_id="level", value_type="enum",
               possible_values=["low", "high"], default_value="low"),
    ])
    created = client.post(TEMPLATE_URL, json=body)
    assert created.status_code == 201, created.text
    template = created.json()
    assert client.post(f"{TEMPLATE_URL}/{template['id']}/activate").status_code == 200
    compliance_templates_manager.reconcile_entity(
        db_session, entity_type="data_product", entity_id=PRODUCT_ID, user_email="editor@example.com")
    stored = client.get(f"{TEMPLATE_URL}/entities/data_product/{PRODUCT_ID}").json()["values"]
    assert sorted(v["value"] for v in stored) == ["gold", "low"]  # the defaults are stored
    return template


def _fields_by_key(template):
    return {f["key"]: f for f in template["fields"]}


def _values(client):
    stored = client.get(f"{TEMPLATE_URL}/entities/data_product/{PRODUCT_ID}").json()["values"]
    return {v["reference_id"]: v["value"] for v in stored}


def test_a_stored_default_does_not_block_a_type_change(client, defaulted):
    tier = _fields_by_key(defaulted)["tier"]

    response = client.put(f"{TEMPLATE_URL}/{defaulted['id']}/fields/{tier['id']}",
                          json={"value_type": "numeric", "default_value": None})

    assert response.status_code == 200, response.text
    # The old-type default row is gone; the other field's is kept
    assert _values(client) == {"level": "low"}


def test_a_stored_default_does_not_block_narrowing_the_vocabulary(client, defaulted):
    level = _fields_by_key(defaulted)["level"]

    response = client.put(f"{TEMPLATE_URL}/{defaulted['id']}/fields/{level['id']}",
                          json={"possible_values": ["high"], "default_value": "high"})

    assert response.status_code == 200, response.text
    # A default row holding the removed value is dropped, not left invalid
    assert _values(client) == {"tier": "gold"}


def test_a_stored_default_does_not_block_deleting_the_field_or_template(client, defaulted):
    tier = _fields_by_key(defaulted)["tier"]

    assert client.delete(f"{TEMPLATE_URL}/{defaulted['id']}/fields/{tier['id']}").status_code == 204
    assert client.post(f"{TEMPLATE_URL}/{defaulted['id']}/deactivate").status_code == 200
    assert client.delete(f"{TEMPLATE_URL}/{defaulted['id']}").status_code == 204


def test_saving_the_untouched_default_keeps_it_a_default(client, defaulted):
    fields = _fields_by_key(defaulted)
    saved = client.put(f"{TEMPLATE_URL}/entities/data_product/{PRODUCT_ID}/values", json={"values": [
        {"field_id": fields["tier"]["id"], "value": "gold"},
        {"field_id": fields["level"]["id"], "value": "low"},
    ]})
    assert saved.status_code == 200, saved.text

    response = client.put(f"{TEMPLATE_URL}/{defaulted['id']}/fields/{fields['tier']['id']}",
                          json={"value_type": "numeric", "default_value": None})
    assert response.status_code == 200, response.text


def test_a_value_a_user_set_still_blocks_type_change_and_delete(client, defaulted):
    fields = _fields_by_key(defaulted)
    saved = client.put(f"{TEMPLATE_URL}/entities/data_product/{PRODUCT_ID}/values", json={"values": [
        {"field_id": fields["tier"]["id"], "value": "silver"},
        {"field_id": fields["level"]["id"], "value": "low"},
    ]})
    assert saved.status_code == 200, saved.text
    tier_url = f"{TEMPLATE_URL}/{defaulted['id']}/fields/{fields['tier']['id']}"

    assert client.put(tier_url, json={"value_type": "numeric", "default_value": None}).status_code == 409
    assert client.delete(tier_url).status_code == 409
    assert client.post(f"{TEMPLATE_URL}/{defaulted['id']}/deactivate").status_code == 200
    assert client.delete(f"{TEMPLATE_URL}/{defaulted['id']}").status_code == 409
    # The untouched default of the other field still doesn't block it
    level_url = f"{TEMPLATE_URL}/{defaulted['id']}/fields/{fields['level']['id']}"
    assert client.put(level_url, json={"possible_values": ["high"], "default_value": "high"}).status_code == 200


def test_reconcile_on_a_product_with_a_user_value_leaves_it_alone(client, db_session, defaulted):
    from src.controller.compliance_templates_manager import compliance_templates_manager

    fields = _fields_by_key(defaulted)
    client.put(f"{TEMPLATE_URL}/entities/data_product/{PRODUCT_ID}/values", json={"values": [
        {"field_id": fields["tier"]["id"], "value": "silver"},
    ]})
    compliance_templates_manager.reconcile_entity(
        db_session, entity_type="data_product", entity_id=PRODUCT_ID, user_email="editor@example.com")

    # level's default is stored again (the save removed it); tier keeps the user's value
    assert _values(client) == {"tier": "silver", "level": "low"}
    level_url = f"{TEMPLATE_URL}/{defaulted['id']}/fields/{fields['level']['id']}"
    assert client.delete(level_url).status_code == 204


# --- A deleted entity's values go with it --------------------------------------------
# compliance_template_values has no foreign key to the entity: the shared delete cleanup
# removes them. Left behind, a deleted product's values would lock the field and the
# template (409) for good.

def test_a_deleted_products_values_no_longer_lock_the_field_or_template(client, db_session, defaulted):
    from src.db_models.compliance_templates import ComplianceTemplateValueDb

    fields = _fields_by_key(defaulted)
    saved = client.put(f"{TEMPLATE_URL}/entities/data_product/{PRODUCT_ID}/values", json={"values": [
        {"field_id": fields["tier"]["id"], "value": "silver"},
        {"field_id": fields["level"]["id"], "value": "high"},
    ]})
    assert saved.status_code == 200, saved.text
    tier_url = f"{TEMPLATE_URL}/{defaulted['id']}/fields/{fields['tier']['id']}"
    assert client.delete(tier_url).status_code == 409  # a user's value locks it

    deleted = client.delete(f"/api/data-products/{PRODUCT_ID}")
    assert deleted.status_code == 204, deleted.text

    assert db_session.query(ComplianceTemplateValueDb).filter(
        ComplianceTemplateValueDb.entity_type == "data_product",
        ComplianceTemplateValueDb.entity_id == PRODUCT_ID).count() == 0
    level_url = f"{TEMPLATE_URL}/{defaulted['id']}/fields/{fields['level']['id']}"
    assert client.put(level_url, json={"possible_values": ["low"], "default_value": "low"}).status_code == 200
    assert client.delete(tier_url).status_code == 204
    assert client.post(f"{TEMPLATE_URL}/{defaulted['id']}/deactivate").status_code == 200
    assert client.delete(f"{TEMPLATE_URL}/{defaulted['id']}").status_code == 204
