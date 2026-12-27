"""Compliance template values in the ODPS routes follow the values routes' rules.

- The ODPS export of a product answers the 404 of ``GET /api/data-products/{id}``
  to a caller who can't read the product, so its body and its compliance values
  (``ontosComplianceValues``) don't leak through the export.
- The ODPS import writes the values of a created product only for an importer
  who may edit them in the UI (#731): admin, or owner of the product. The values
  of another team's product are kept apart (``ontosComplianceValuesUnmatched``),
  and the import item says so with a coded note.
- The Git file of a product (its system export) carries both entries, so
  importing it back keeps the values and the values kept apart.
- Only a caller with the values feature at read/write replaces the values kept
  apart through a product edit; a create never sets them.
"""
import json
import uuid

import pytest
import yaml

from src.app import app
from src.common import authorization
from src.common.authorization import get_user_details_from_sdk
from src.common.features import APP_FEATURES, FeatureAccessLevel
from src.controller.compliance_templates_manager import compliance_templates_manager
from src.db_models.compliance_templates import ComplianceTemplateValueDb
from src.db_models.data_products import DataProductDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.file_models.data_products import DataProductFileModel
from src.models.compliance_templates import (
    ComplianceFieldCreate,
    ComplianceTemplateCreate,
    ComplianceValueWrite,
)
from src.models.users import UserInfo

ADMIN = "admin@example.com"
CONSUMER = "consumer@example.com"
PRODUCER = "producer@example.com"
# Edits products (data-products read/write) but only reads compliance values
EDITOR = "editor@example.com"

# email, groups (the default roles map these groups to the role in the comment)
PERSONAS = {
    "admin": (ADMIN, ["admins"]),
    "consumer": (CONSUMER, ["data-consumers"]),  # Data Consumer, read-only compliance values
    "producer": (PRODUCER, ["data-producers"]),  # Data Producer, read/write compliance values
    "editor": (EDITOR, ["data-producers"]),  # as a Producer, compliance values read-only
}


def _editor_permissions(permissions):
    return {**permissions, "compliance-template-values": FeatureAccessLevel.READ_ONLY}
MISSING = {"detail": "Data product not found"}
VALUES = "ontosComplianceValues"
UNMATCHED = "ontosComplianceValuesUnmatched"


@pytest.fixture
def as_persona(client, monkeypatch):
    """Switch the caller of ``client``. The admin persona holds ADMIN on every feature."""
    original_permissions = authorization.resolve_effective_permissions
    original_request_permissions = authorization.effective_permissions_for_request

    async def _resolve(user_email, user_groups, request, *args, **kwargs):
        if user_email == ADMIN:
            return {feature: FeatureAccessLevel.ADMIN for feature in APP_FEATURES}
        permissions = await original_permissions(
            user_email, user_groups, request, *args, **kwargs
        )
        return _editor_permissions(permissions) if user_email == EDITOR else permissions

    def _request_permissions(request, user_email, user_groups, auth_manager, *args, **kwargs):
        if user_email == ADMIN:
            return {feature: FeatureAccessLevel.ADMIN for feature in APP_FEATURES}
        permissions = original_request_permissions(
            request, user_email, user_groups, auth_manager, *args, **kwargs
        )
        return _editor_permissions(permissions) if user_email == EDITOR else permissions

    monkeypatch.setattr(authorization, "resolve_effective_permissions", _resolve)
    monkeypatch.setattr(authorization, "effective_permissions_for_request", _request_permissions)

    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1", groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    yield _switch
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


@pytest.fixture
def savepoint(db_session):
    """A refused read rolls its session back: data made before it sits in a SAVEPOINT."""
    db_session.connection().begin_nested()
    return db_session


@pytest.fixture
def template(savepoint):
    """An active data product template with one field, ``tier``."""
    db_session = savepoint
    for old in compliance_templates_manager.list_templates(db_session, entity_type="data_product"):
        compliance_templates_manager.delete_template(db_session, template_id=old.id)
    created = compliance_templates_manager.create_template(
        db_session,
        payload=ComplianceTemplateCreate(
            name="Governance", entity_type="data_product",
            fields=[ComplianceFieldCreate(key="tier", label="Tier", reference_id="tier")],
        ),
        user_email=ADMIN,
    )
    return compliance_templates_manager.set_active(db_session, template_id=created.id, active=True)


def _admins_draft(db_session, template) -> str:
    """A draft product of the admin, with its ``tier`` value filled."""
    pid = str(uuid.uuid4())
    db_session.add(DataProductDb(
        id=pid, name=f"P {pid[:8]}", version="1.0.0", status="draft",
        api_version="v1.0.0", kind="DataProduct", draft_owner_id=ADMIN,
    ))
    db_session.commit()
    compliance_templates_manager.replace_values(
        db_session, entity_type="data_product", entity_id=pid,
        writes=[ComplianceValueWrite(field_id=template.fields[0].id, value="gold")],
        user_email=ADMIN,
    )
    return pid


def test_a_consumer_cannot_export_an_admins_draft(as_persona, savepoint, template):
    pid = _admins_draft(savepoint, template)

    # The admin exports it with its value: what the export would otherwise leak
    exported = as_persona("admin").get(f"/api/data-products/{pid}/odps/export")
    assert exported.status_code == 200, exported.text
    assert VALUES in exported.text

    client = as_persona("consumer")
    for route in (
        f"/api/data-products/{pid}",
        f"/api/compliance-templates/entities/data_product/{pid}",
        f"/api/data-products/{pid}/odps/export",
    ):
        response = client.get(route)
        assert (response.status_code, response.json()) == (404, MISSING), route
        assert VALUES not in response.text


def test_an_unknown_product_answers_the_same_404(as_persona, savepoint):
    response = as_persona("consumer").get(f"/api/data-products/{uuid.uuid4()}/odps/export")
    assert (response.status_code, response.json()) == (404, MISSING)


@pytest.fixture
def admin_team(savepoint):
    """The default ``Admin Team`` (seeded at startup), the admin its only member here."""
    db_session = savepoint
    team = db_session.query(TeamDb).filter_by(name="Admin Team").one_or_none()
    if team is None:
        team = TeamDb(id=str(uuid.uuid4()), name="Admin Team", created_by=ADMIN, updated_by=ADMIN)
        db_session.add(team)
        db_session.flush()
    assert not any(m.member_identifier == PRODUCER for m in team.members)
    db_session.add(TeamMemberDb(
        team_id=team.id, member_type="user", member_identifier=ADMIN, added_by=ADMIN,
    ))
    db_session.flush()
    return team


def _upload(client, document, **form):
    response = client.post(
        "/api/data-products/upload",
        files={"files": ("p.yaml", yaml.safe_dump(document).encode(), "application/x-yaml")},
        data=form,
    )
    assert response.status_code == 200, response.text
    assert response.json()["created"] == 1, response.text
    return response.json()


def _document(*extra_props):
    return {
        "apiVersion": "v1.0.0", "kind": "DataProduct", "id": str(uuid.uuid4()),
        "name": f"Orders {uuid.uuid4().hex[:6]}", "version": "1.0.0", "status": "draft",
        "customProperties": [{"property": VALUES, "value": {"tier": "gold"}}, *extra_props],
    }


def _values(db_session, product_id):
    db_session.expire_all()
    return [
        r.value for r in db_session.query(ComplianceTemplateValueDb).filter_by(
            entity_type="data_product", entity_id=product_id,
        )
    ]


def _unmatched(db_session, product_id):
    db_session.expire_all()
    props = db_session.get(DataProductDb, product_id).custom_properties
    return next((json.loads(p.value) for p in props if p.property == UNMATCHED), None)


def test_a_producer_import_of_an_admin_team_product_writes_no_values(
        as_persona, savepoint, template, admin_team):
    """The same Producer's PUT of the values of that product answers 403."""
    result = _upload(as_persona("producer"), _document(
        {"property": "ontosOwnerTeam", "value": "Admin Team"},
    ))
    product_id = result["created_ids"][0]
    assert str(savepoint.get(DataProductDb, product_id).owner_team_id) == str(admin_team.id)
    assert _values(savepoint, product_id) == []
    assert _unmatched(savepoint, product_id) == {"tier": "gold"}
    # The import dialog tells why (a coded note, translated by the UI)
    [item] = result["items"]
    assert (item["code"], item["params"]) == ("compliance_values_not_owner", {"count": 1})

    refused = as_persona("producer").put(
        f"/api/compliance-templates/entities/data_product/{product_id}/values",
        json={"values": [{"field_id": str(template.fields[0].id), "value": "gold"}]},
    )
    assert refused.status_code == 403, refused.text


def test_a_producer_import_of_its_own_product_writes_the_values(as_persona, savepoint, template):
    result = _upload(as_persona("producer"), _document())
    product_id = result["created_ids"][0]
    assert _values(savepoint, product_id) == ["gold"]
    assert _unmatched(savepoint, product_id) is None


def test_an_admin_import_of_an_admin_team_product_writes_the_values(
        as_persona, savepoint, template, admin_team):
    result = _upload(as_persona("admin"), _document(
        {"property": "ontosOwnerTeam", "value": "Admin Team"},
    ))
    assert _values(savepoint, result["created_ids"][0]) == ["gold"]


def test_the_git_file_imports_back_with_the_values_and_the_rest(as_persona, savepoint, template):
    client = as_persona("admin")
    document = _document()
    document["customProperties"][0]["value"]["unknown"] = 1
    source_id = _upload(client, document)["created_ids"][0]
    assert _unmatched(savepoint, source_id) == {"unknown": 1}

    product = savepoint.get(DataProductDb, source_id)
    file_document = DataProductFileModel.wrap_as_resource(
        product, DataProductFileModel.to_yaml_dict(product))
    copy_id = _upload(client, file_document, on_duplicate="new")["created_ids"][0]

    assert copy_id != source_id
    assert _values(savepoint, copy_id) == ["gold"]
    assert _unmatched(savepoint, copy_id) == {"unknown": 1}


def _with_unmatched(client, product_id, entry):
    """The product as GET shows it, with ``entry`` as its values kept apart."""
    body = client.get(f"/api/data-products/{product_id}").json()
    props = [p for p in body.get("customProperties") or [] if p["property"] != UNMATCHED]
    body["customProperties"] = [*props, {"property": UNMATCHED, "value": entry}]
    return body


@pytest.mark.parametrize("persona,kept", [("editor", True), ("producer", False)])
def test_only_a_values_writer_replaces_the_values_kept_apart(
        as_persona, savepoint, template, persona, kept):
    client = as_persona(persona)
    document = _document()
    document["customProperties"][0]["value"] = {"unknown": 1}
    product_id = _upload(client, document)["created_ids"][0]
    stored = _unmatched(savepoint, product_id)
    # The editor's import couldn't keep them (no values read/write): store some to protect
    if stored is None:
        savepoint.add(_custom_property(product_id, UNMATCHED, {"unknown": 1}))
        savepoint.commit()
    assert _unmatched(savepoint, product_id) == {"unknown": 1}

    response = client.put(
        f"/api/data-products/{product_id}", json=_with_unmatched(client, product_id, {"x": 1}),
    )
    assert response.status_code == 200, response.text
    assert _unmatched(savepoint, product_id) == ({"unknown": 1} if kept else {"x": 1})


def test_a_create_never_sets_the_values_kept_apart(as_persona, savepoint):
    response = as_persona("producer").post("/api/data-products", json={
        "name": f"Orders {uuid.uuid4().hex[:6]}", "version": "1.0.0", "status": "draft",
        "customProperties": [{"property": UNMATCHED, "value": json.dumps({"forged": 1})}],
    })
    assert response.status_code in (200, 201), response.text
    assert _unmatched(savepoint, response.json()["id"]) is None


def _custom_property(product_id, name, value):
    from src.db_models.data_products import CustomPropertyDb

    return CustomPropertyDb(product_id=product_id, property=name, value=json.dumps(value))
