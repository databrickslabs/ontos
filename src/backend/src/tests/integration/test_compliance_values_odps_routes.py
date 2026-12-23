"""Compliance template values in the ODPS routes follow the values routes' rules.

- The ODPS export of a product answers the 404 of ``GET /api/data-products/{id}``
  to a caller who can't read the product, so its body and its compliance values
  (``ontosComplianceValues``) don't leak through the export.
"""
import uuid

import pytest

from src.app import app
from src.common import authorization
from src.common.authorization import get_user_details_from_sdk
from src.common.features import APP_FEATURES, FeatureAccessLevel
from src.controller.compliance_templates_manager import compliance_templates_manager
from src.db_models.data_products import DataProductDb
from src.models.compliance_templates import (
    ComplianceFieldCreate,
    ComplianceTemplateCreate,
    ComplianceValueWrite,
)
from src.models.users import UserInfo

ADMIN = "admin@example.com"
CONSUMER = "consumer@example.com"
PRODUCER = "producer@example.com"

# email, groups (the default roles map these groups to the role in the comment)
PERSONAS = {
    "admin": (ADMIN, ["admins"]),
    "consumer": (CONSUMER, ["data-consumers"]),  # Data Consumer, read-only compliance values
    "producer": (PRODUCER, ["data-producers"]),  # Data Producer, read/write compliance values
}
MISSING = {"detail": "Data product not found"}
VALUES = "ontosComplianceValues"


@pytest.fixture
def as_persona(client, monkeypatch):
    """Switch the caller of ``client``. The admin persona holds ADMIN on every feature."""
    original_permissions = authorization.resolve_effective_permissions
    original_request_permissions = authorization.effective_permissions_for_request

    async def _resolve(user_email, user_groups, request, *args, **kwargs):
        if user_email == ADMIN:
            return {feature: FeatureAccessLevel.ADMIN for feature in APP_FEATURES}
        return await original_permissions(user_email, user_groups, request, *args, **kwargs)

    def _request_permissions(request, user_email, user_groups, auth_manager, *args, **kwargs):
        if user_email == ADMIN:
            return {feature: FeatureAccessLevel.ADMIN for feature in APP_FEATURES}
        return original_request_permissions(
            request, user_email, user_groups, auth_manager, *args, **kwargs
        )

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
