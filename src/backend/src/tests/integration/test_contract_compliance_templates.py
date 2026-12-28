"""Compliance Templates on data contracts (contract-level values, #2157).

A ``data_contract`` template is defined and activated like a product one; the values of a
contract are read and written under the contract's rules; mandatory incomplete fields block
every publish path and the re-activation of a published contract (409 ``compliance_incomplete``);
the values are removed with the contract and travel in ODCS export and import.
"""
import uuid

import pytest
import yaml

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.controller.compliance_templates_manager import compliance_templates_manager
from src.db_models.compliance_templates import ComplianceTemplateValueDb
from src.db_models.data_contracts import (
    DataContractCustomPropertyDb,
    DataContractDb,
    SchemaObjectDb,
    SchemaPropertyDb,
)
from src.models.compliance_templates import ComplianceTemplateCreate, ComplianceValueWrite
from src.models.users import UserInfo

API = "/api/compliance-templates"
CONSUMER = "consumer@example.com"
PRODUCER = "producer@example.com"
PERSONAS = {
    "consumer": (CONSUMER, ["data-consumers"]),  # data-contracts and values read-only
    "producer": (PRODUCER, ["data-producers"]),  # data-contracts and values read/write
}


@pytest.fixture
def as_persona(client):
    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1", groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    return _switch


def _active_template(db_session):
    """An active contract template: a mandatory string field, a mandatory enum, an optional one."""
    created = compliance_templates_manager.create_template(
        db_session,
        payload=ComplianceTemplateCreate(
            name=f"Contract gate {uuid.uuid4().hex[:6]}", entity_type="data_contract",
            fields=[
                {"label": "Intended usage", "key": "usage", "reference_id": "usage",
                 "value_type": "string", "is_mandatory": True},
                {"label": "Sensitivity", "key": "sensitivity", "reference_id": "sensitivity",
                 "value_type": "enum", "possible_values": ["low", "high"], "is_mandatory": True},
                {"label": "Notes", "key": "notes", "reference_id": "notes", "value_type": "string"},
            ],
        ),
        user_email="admin@example.com",
    )
    compliance_templates_manager.set_active(db_session, template_id=created.id, active=True)
    return created


@pytest.fixture
def template(db_session):
    created = _active_template(db_session)
    yield created
    compliance_templates_manager.set_active(db_session, template_id=created.id, active=False)


def _fields(template):
    return {f.reference_id: f for f in template.fields}


def _contract(db, *, status="active", scope="none", draft_owner=None, name=None):
    cid = str(uuid.uuid4())
    db.add(DataContractDb(
        id=cid, name=name or f"orders-{cid[:8]}", version="1.0.0", status=status,
        version_family_id=cid, publication_scope=scope, draft_owner_id=draft_owner,
    ))
    db.flush()
    schema = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name="orders_tbl",
                            physical_name="cat.sch.orders")
    db.add(schema)
    db.flush()
    db.add(SchemaPropertyDb(id=str(uuid.uuid4()), object_id=schema.id, name="order_id",
                            logical_type="string"))
    db.commit()
    return cid


def _fill(db, template, contract_id, **values):
    fields = _fields(template)
    compliance_templates_manager.replace_values(
        db, entity_type="data_contract", entity_id=contract_id,
        writes=[
            ComplianceValueWrite(field_id=fields[ref].id, value=v) for ref, v in values.items()
        ],
        user_email="owner@example.com",
    )


def _values(db, contract_id):
    db.expire_all()
    rows = db.query(ComplianceTemplateValueDb).filter_by(
        entity_type="data_contract", entity_id=contract_id).all()
    return {r.field_id: r.value for r in rows}


# ----- Template definition: the same guards as for products --------------------------------

def test_a_contract_template_is_created_activated_edited_and_guarded(client, db_session):
    db_session.connection().begin_nested()  # a refused request rolls its session back
    created = client.post(API, json={
        "name": "Contract governance", "entity_type": "data_contract",
        "fields": [
            {"label": "Usage", "key": "usage", "reference_id": "usage", "value_type": "string"}
        ],
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["entity_type"] == "data_contract"
    field_id = body["fields"][0]["id"]

    assert client.post(f"{API}/{body['id']}/activate").status_code == 200
    listed = client.get(API, params={"entity_type": "data_contract"}).json()
    assert [t["id"] for t in listed if t["is_active"]] == [body["id"]]

    edited = client.put(f"{API}/{body['id']}/fields/{field_id}", json={"is_mandatory": True})
    assert edited.status_code == 200, edited.text
    assert edited.json()["is_mandatory"] is True
    # An enum without values is refused, as for products
    bad = client.post(f"{API}/{body['id']}/fields", json={
        "label": "Tier", "key": "tier", "reference_id": "tier", "value_type": "enum"})
    assert bad.status_code == 400, bad.text

    # Stored values lock the template and its fields (409), as for products
    cid = _contract(db_session)
    put = client.put(f"{API}/entities/data_contract/{cid}/values",
                     json={"values": [{"field_id": field_id, "value": "analytics"}]})
    assert put.status_code == 200, put.text
    assert client.delete(f"{API}/{body['id']}/fields/{field_id}").status_code == 409
    assert client.delete(f"{API}/{body['id']}").status_code == 409

    # A template of another type is independent: it is not a product template
    products = client.get(API, params={"entity_type": "data_product"}).json()
    assert body["id"] not in [t["id"] for t in products]

    # Cleanup of what the test created: values first, then the template
    db_session.query(ComplianceTemplateValueDb).filter_by(entity_id=cid).delete()
    db_session.commit()
    assert client.post(f"{API}/{body['id']}/deactivate").status_code == 200
    assert client.delete(f"{API}/{body['id']}").status_code == 204


# ----- Values: read and write follow the contract's rules -----------------------------------

def test_values_are_written_and_read_back_with_the_completeness(client, db_session, template):
    cid = _contract(db_session)
    fields = _fields(template)

    before = client.get(f"{API}/entities/data_contract/{cid}/completeness").json()
    assert before["applicable"] is True and before["passed"] is False
    assert sorted(before["missing"]) == ["Intended usage", "Sensitivity"]

    put = client.put(f"{API}/entities/data_contract/{cid}/values", json={"values": [
        {"field_id": str(fields["usage"].id), "value": "Monthly revenue reporting"},
        {"field_id": str(fields["sensitivity"].id), "value": "low"},
    ]})
    assert put.status_code == 200, put.text
    assert {v["reference_id"]: v["value"] for v in put.json()["values"]} == {
        "usage": "Monthly revenue reporting", "sensitivity": "low"}
    after = client.get(f"{API}/entities/data_contract/{cid}/completeness").json()
    assert after["passed"] is True


def test_a_missing_contract_answers_404(client, template):
    cid = str(uuid.uuid4())
    assert client.get(f"{API}/entities/data_contract/{cid}").status_code == 404
    assert client.get(f"{API}/entities/data_contract/{cid}/completeness").status_code == 404
    put = client.put(f"{API}/entities/data_contract/{cid}/values", json={"values": []})
    assert put.status_code == 404, put.text


def test_a_reader_reads_but_cannot_write_and_a_draft_stays_hidden(
    as_persona, db_session, template,
):
    db_session.connection().begin_nested()  # a refused request rolls its session back
    active = _contract(db_session, status="active")
    draft = _contract(db_session, status="draft", draft_owner="someone.else@example.com")
    field_id = str(_fields(template)["usage"].id)
    write = {"values": [{"field_id": field_id, "value": "x"}]}

    consumer = as_persona("consumer")
    assert consumer.get(f"{API}/entities/data_contract/{active}").status_code == 200
    assert consumer.get(f"{API}/entities/data_contract/{active}/completeness").status_code == 200
    denied = consumer.put(f"{API}/entities/data_contract/{active}/values", json=write)
    assert denied.status_code == 403, denied.text
    assert _values(db_session, active) == {}
    # Another user's personal draft reads like a missing contract
    for response in (
        consumer.get(f"{API}/entities/data_contract/{draft}"),
        consumer.get(f"{API}/entities/data_contract/{draft}/completeness"),
    ):
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "Contract not found"}

    producer = as_persona("producer")
    allowed = producer.put(f"{API}/entities/data_contract/{active}/values", json=write)
    assert allowed.status_code == 200, allowed.text
    # ... for a writer too: the contract read rule applies before the edit rights
    hidden = producer.put(f"{API}/entities/data_contract/{draft}/values", json=write)
    assert hidden.status_code == 404, hidden.text
    assert hidden.json() == {"detail": "Contract not found"}
    assert producer.get(f"{API}/entities/data_contract/{draft}").status_code == 404


# ----- The publish gate: every caller ----------------------------------------------------

def _assert_incomplete(res, action="publish"):
    assert res.status_code == 409, res.text
    detail = res.json()["detail"]
    assert detail["code"] == "compliance_incomplete"
    assert detail["params"]["action"] == action
    assert "Intended usage" in detail["params"]["missing"]
    return detail


def test_set_publication_scope_is_blocked_until_the_fields_are_filled(
    client, db_session, template,
):
    cid = _contract(db_session, status="active")

    blocked = client.post(f"/api/data-contracts/{cid}/set-publication-scope",
                          json={"scope": "organization"})
    detail = _assert_incomplete(blocked)
    assert detail["message"].startswith("Cannot publish:")
    db_session.expire_all()
    assert db_session.get(DataContractDb, cid).publication_scope == "none"

    # Unpublishing is never gated
    assert client.post(f"/api/data-contracts/{cid}/set-publication-scope",
                       json={"scope": "none"}).status_code == 200

    _fill(db_session, template, cid, usage="Reporting", sensitivity="low")
    ok = client.post(f"/api/data-contracts/{cid}/set-publication-scope",
                     json={"scope": "organization"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["publication_scope"] == "organization"


def test_set_publication_scope_is_not_gated_without_an_active_template(client, db_session):
    cid = _contract(db_session, status="active")
    ok = client.post(f"/api/data-contracts/{cid}/set-publication-scope",
                     json={"scope": "organization"})
    assert ok.status_code == 200, ok.text


def test_a_template_for_products_does_not_gate_contracts(client, db_session):
    product_template = compliance_templates_manager.create_template(
        db_session,
        payload=ComplianceTemplateCreate(
            name=f"P {uuid.uuid4().hex[:6]}", entity_type="data_product",
            fields=[{"label": "Req", "key": "req", "reference_id": "req",
                     "value_type": "string", "is_mandatory": True}],
        ),
        user_email="admin@example.com",
    )
    product_id = product_template.id
    compliance_templates_manager.set_active(db_session, template_id=product_id, active=True)
    try:
        cid = _contract(db_session, status="active")
        ok = client.post(f"/api/data-contracts/{cid}/set-publication-scope",
                         json={"scope": "organization"})
        assert ok.status_code == 200, ok.text
    finally:
        compliance_templates_manager.set_active(db_session, template_id=product_id, active=False)


def test_approving_a_publish_request_is_blocked(client, db_session, template):
    cid = _contract(db_session, status="active")

    blocked = client.post(f"/api/data-contracts/{cid}/handle-publish",
                          json={"decision": "approve"})
    _assert_incomplete(blocked)
    db_session.expire_all()
    assert db_session.get(DataContractDb, cid).publication_scope == "none"

    _fill(db_session, template, cid, usage="Reporting", sensitivity="high")
    ok = client.post(f"/api/data-contracts/{cid}/handle-publish", json={"decision": "approve"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["publication_scope"] == "organization"


def test_the_workflow_publication_step_is_blocked(db_session, template):
    from unittest.mock import MagicMock, patch

    from src.common.workflow_executor import EntityActionStepHandler, StepContext

    cid = _contract(db_session, status="active")
    handler = EntityActionStepHandler(
        db_session, {"action": "publish", "scope_source": "from_request"})
    context = StepContext(
        entity={"requested_scope": "organization"}, entity_type="data_contract", entity_id=cid,
        entity_name="orders", user_email="steward@example.com", trigger_context=None,
        execution_id="x-1", workflow_id="w-1", workflow_name="Publication Request Review",
        step_results={},
    )
    registry = MagicMock()
    registry.before_publish.return_value = (True, [])
    with patch("src.common.workflow_triggers.get_trigger_registry", return_value=registry):
        result = handler.execute(context)

    assert result.passed is False
    assert result.data["error_code"] == "compliance_incomplete"
    assert result.data["error_params"] == {
        "missing": "Intended usage, Sensitivity", "action": "publish"}
    db_session.expire_all()
    assert db_session.get(DataContractDb, cid).publication_scope == "none"


def _change(client, cid, status):
    return client.post(f"/api/data-contracts/{cid}/change-status", json={"new_status": status})


def test_reactivating_a_published_contract_with_missing_fields_is_refused(
    client, db_session, template,
):
    cid = _contract(db_session, status="deprecated", scope="organization")

    res = _change(client, cid, "active")

    detail = _assert_incomplete(res, action="reactivate")
    assert detail["message"].startswith("Cannot reactivate the contract:")
    db_session.expire_all()
    assert db_session.get(DataContractDb, cid).status == "deprecated"

    _fill(db_session, template, cid, usage="Reporting", sensitivity="low")
    assert _change(client, cid, "active").status_code == 200


def test_other_moves_are_not_checked(client, db_session, template):
    # Not published: becoming active publishes nothing (the publish routes check it later)
    assert _change(client, _contract(db_session, status="deprecated", scope="none"),
                   "active").status_code == 200
    # Retiring a published contract is no re-publication
    assert _change(client, _contract(db_session, status="deprecated", scope="organization"),
                   "retired").status_code == 200


def test_an_approved_reactivation_request_is_refused_with_409(client, db_session, template):
    cid = _contract(db_session, status="deprecated", scope="organization")
    res = client.post(f"/api/data-contracts/{cid}/handle-status-change", json={
        "decision": "approve", "target_status": "active", "requester_email": "r@example.com"})
    assert res.status_code == 409, res.text
    assert res.json()["detail"]["code"] == "compliance_incomplete"


# ----- Defaults, cleanup ---------------------------------------------------------------------

def test_a_contract_update_materializes_the_defaults(client, db_session):
    created = compliance_templates_manager.create_template(
        db_session,
        payload=ComplianceTemplateCreate(
            name=f"Defaults {uuid.uuid4().hex[:6]}", entity_type="data_contract",
            fields=[{"label": "Region", "key": "region", "reference_id": "region",
                     "value_type": "string", "default_value": "EU"}]),
        user_email="admin@example.com",
    )
    compliance_templates_manager.set_active(db_session, template_id=created.id, active=True)
    try:
        cid = _contract(db_session, status="draft")
        assert _values(db_session, cid) == {}

        res = client.put(f"/api/data-contracts/{cid}", json={"description": {"usage": "u"}})
        assert res.status_code == 200, res.text

        assert list(_values(db_session, cid).values()) == ["EU"]
        db_session.query(ComplianceTemplateValueDb).filter_by(entity_id=cid).delete()
        db_session.commit()
    finally:
        compliance_templates_manager.set_active(db_session, template_id=created.id, active=False)


def test_deleting_a_contract_removes_its_values_and_keeps_the_others(
    client, db_session, template,
):
    gone = _contract(db_session, status="draft")
    kept = _contract(db_session, status="draft")
    _fill(db_session, template, gone, usage="a", sensitivity="low")
    _fill(db_session, template, kept, usage="b", sensitivity="low")

    res = client.delete(f"/api/data-contracts/{gone}")

    assert res.status_code == 204, res.text
    assert _values(db_session, gone) == {}
    assert len(_values(db_session, kept)) == 2
    # With the values gone, the template can be deleted again; the others' values still lock it
    db_session.query(ComplianceTemplateValueDb).filter_by(entity_id=kept).delete()
    db_session.commit()


def test_a_new_version_does_not_copy_the_values(client, db_session, template):
    """Mirrors product versions: a new version is a new entity and starts without values."""
    cid = _contract(db_session, status="active")
    _fill(db_session, template, cid, usage="a", sensitivity="low")

    res = client.post(f"/api/data-contracts/{cid}/versions", json={"new_version": "1.1.0"})

    assert res.status_code in (200, 201), res.text
    new_id = res.json()["id"]
    assert new_id != cid
    assert _values(db_session, new_id) == {}
    assert len(_values(db_session, cid)) == 2
    db_session.query(ComplianceTemplateValueDb).filter_by(entity_id=cid).delete()
    db_session.commit()


# ----- ODCS export and import -------------------------------------------------------------

def _export(client, cid):
    res = client.get(f"/api/data-contracts/{cid}/odcs/export")
    assert res.status_code == 200, res.text
    return yaml.safe_load(res.text)


def _property(doc, name):
    props = doc.get("customProperties", [])
    return next((p["value"] for p in props if p["property"] == name), None)


def _import(client, doc):
    res = client.post("/api/data-contracts/odcs/import",
                      params={"adopt_ids": "false"}, json=doc)
    assert res.status_code == 200, res.text
    result = res.json()
    assert result["created"] == 1, result
    return next(i["entity_id"] for i in result["items"] if i["status"] == "created")


def test_export_writes_the_values_and_import_reads_them_back(client, db_session, template):
    cid = _contract(db_session, status="active")
    _fill(db_session, template, cid, usage="Monthly revenue reporting", sensitivity="high")

    doc = _export(client, cid)

    assert _property(doc, "ontosComplianceValues") == {
        "usage": "Monthly revenue reporting", "sensitivity": "high"}
    assert _property(doc, "ontosComplianceValuesUnmatched") is None

    doc["id"] = str(uuid.uuid4())
    imported = _import(client, doc)

    fields = _fields(template)
    assert _values(db_session, imported) == {
        fields["usage"].id: "Monthly revenue reporting", fields["sensitivity"].id: "high"}
    # Never stored as a plain custom property, never exported twice
    assert db_session.query(DataContractCustomPropertyDb).filter_by(
        contract_id=imported, property="ontosComplianceValues").count() == 0
    assert _property(_export(client, imported), "ontosComplianceValues") == {
        "usage": "Monthly revenue reporting", "sensitivity": "high"}


def test_values_that_cannot_be_written_stay_visible(client, db_session, template):
    cid = _contract(db_session, status="active")
    _fill(db_session, template, cid, usage="Reporting", sensitivity="low")
    doc = _export(client, cid)
    doc["id"] = str(uuid.uuid4())
    # An unknown field, a value outside the enum, a null (skipped, never kept)
    for prop in doc["customProperties"]:
        if prop["property"] == "ontosComplianceValues":
            prop["value"].update({"retired_field": "x", "sensitivity": "extreme", "notes": None})

    imported = _import(client, doc)

    fields = _fields(template)
    assert _values(db_session, imported) == {fields["usage"].id: "Reporting"}
    assert _property(_export(client, imported), "ontosComplianceValuesUnmatched") == {
        "retired_field": "x", "sensitivity": "extreme"}

    # Exported as it is, and never written as values on a later import
    again = _export(client, imported)
    again["id"] = str(uuid.uuid4())
    reimported = _import(client, again)
    assert _values(db_session, reimported) == {fields["usage"].id: "Reporting"}
    assert _property(_export(client, reimported), "ontosComplianceValuesUnmatched") == {
        "retired_field": "x", "sensitivity": "extreme"}


def test_unmatched_values_over_the_cap_together_are_not_kept(client, db_session, template):
    """Each entry fits the cap but their union doesn't: storing it would lose it on export."""
    from src.controller.contract_compliance_exchange import MAX_ENTRY_KEYS

    half = MAX_ENTRY_KEYS // 2 + 1
    doc = _export(client, _contract(db_session, status="active"))
    doc["id"] = str(uuid.uuid4())
    doc["customProperties"] = [
        {"property": "ontosComplianceValuesUnmatched",
         "value": {f"carried_{i}": "x" for i in range(half)}},
        {"property": "ontosComplianceValues",
         "value": {f"unknown_{i}": "x" for i in range(half)}},
    ]

    res = client.post("/api/data-contracts/odcs/import", params={"adopt_ids": "false"}, json=doc)

    assert res.status_code == 200, res.text
    item = next(i for i in res.json()["items"] if i["status"] == "created")
    assert db_session.query(DataContractCustomPropertyDb).filter_by(
        contract_id=item["entity_id"], property="ontosComplianceValuesUnmatched").count() == 0
    # The importer is told what was lost, with a code the UI translates
    assert item["code"] == "compliance_values_unmatched_too_large"
    assert item["params"] == {"count": 2 * half, "maxKeys": MAX_ENTRY_KEYS, "maxKb": 64}


@pytest.mark.parametrize("fails", [False, True])
def test_only_committed_values_go_into_the_import_audit(db_session, monkeypatch, fails):
    from src.controller.contract_compliance_exchange import ComplianceImport
    from src.controller.data_contracts_manager import DataContractsManager
    from src.repositories.data_contracts_repository import data_contract_repo

    # The failed import's rollback also undoes the template: no fixture to tear it down
    template = _active_template(db_session)
    if fails:  # a later step of the import fails, so the contract rolls back
        def _boom(*args, **kwargs):
            raise RuntimeError("SLA step failed")

        monkeypatch.setattr(DataContractsManager, "_create_sla_properties", _boom)
    imp = ComplianceImport(user_email="owner@example.com", can_write_values=True)
    doc = {
        "apiVersion": "v3.0.2", "kind": "DataContract", "id": str(uuid.uuid4()),
        "name": f"audited-{uuid.uuid4().hex[:6]}", "version": "1.0.0", "status": "draft",
        "slaProperties": [{"property": "latency", "value": 4, "unit": "d"}],
        "customProperties": [{"property": "ontosComplianceValues", "value": {"usage": "x"}}],
    }
    manager = DataContractsManager(data_contract_repo)

    if fails:
        with pytest.raises(RuntimeError):
            manager.create_from_upload(db_session, doc, current_user="owner",
                                       compliance_import=imp)
        assert imp.written == []
    else:
        created = manager.create_from_upload(db_session, doc, current_user="owner",
                                             compliance_import=imp)
        assert imp.written == [{"entityType": "data_contract", "entityId": str(created.id),
                                "referenceIds": ["usage"]}]
        compliance_templates_manager.set_active(db_session, template_id=template.id, active=False)


def test_without_an_active_template_the_values_are_kept_as_unmatched(client, db_session, template):
    cid = _contract(db_session, status="active")
    _fill(db_session, template, cid, usage="Reporting", sensitivity="low")
    doc = _export(client, cid)
    doc["id"] = str(uuid.uuid4())
    compliance_templates_manager.set_active(db_session, template_id=template.id, active=False)

    imported = _import(client, doc)

    assert _values(db_session, imported) == {}
    assert _property(_export(client, imported), "ontosComplianceValuesUnmatched") == {
        "usage": "Reporting", "sensitivity": "low"}
    # The export of a contract with no active template carries no live values
    assert _property(_export(client, cid), "ontosComplianceValues") is None
    compliance_templates_manager.set_active(db_session, template_id=template.id, active=True)


def test_an_importer_who_may_not_write_values_writes_and_keeps_nothing(
    as_persona, client, db_session, template, monkeypatch,
):
    cid = _contract(db_session, status="active")
    _fill(db_session, template, cid, usage="Reporting", sensitivity="low")
    doc = _export(client, cid)
    doc["id"] = str(uuid.uuid4())
    for prop in doc["customProperties"]:
        if prop["property"] == "ontosComplianceValues":
            prop["value"]["retired_field"] = "x"

    # Producers write contracts but hold values at read/write; narrow them to read-only
    from src.routes import data_contracts_routes

    async def _read_only(feature_id, level, *args, **kwargs):
        return feature_id != "compliance-template-values" or level.name == "READ_ONLY"

    monkeypatch.setattr(data_contracts_routes, "has_feature_permission", _read_only)
    imported = _import(as_persona("producer"), doc)

    assert _values(db_session, imported) == {}
    assert db_session.query(DataContractCustomPropertyDb).filter(
        DataContractCustomPropertyDb.contract_id == imported,
        DataContractCustomPropertyDb.property.like("ontosCompliance%")).count() == 0


def test_export_leaves_the_values_out_for_a_user_who_may_not_read_them(
    client, db_session, template, monkeypatch,
):
    cid = _contract(db_session, status="active")
    _fill(db_session, template, cid, usage="Reporting", sensitivity="low")
    db_session.add(DataContractCustomPropertyDb(
        contract_id=cid, property="ontosComplianceValuesUnmatched", value='{"old": 1}'))
    db_session.commit()

    from src.routes import data_contracts_routes

    async def _no_values(feature_id, level, *args, **kwargs):
        return feature_id != "compliance-template-values"

    monkeypatch.setattr(data_contracts_routes, "has_feature_permission", _no_values)
    doc = _export(client, cid)

    assert _property(doc, "ontosComplianceValues") is None
    assert _property(doc, "ontosComplianceValuesUnmatched") is None


def test_a_contract_of_a_project_is_written_by_project_members_only(
    as_persona, db_session, template, monkeypatch,
):
    from src.controller.projects_manager import projects_manager

    cid = _contract(db_session, status="active")
    row = db_session.get(DataContractDb, cid)
    row.project_id = "project-1"
    db_session.commit()
    write = {"values": [{"field_id": str(_fields(template)["usage"].id), "value": "x"}]}
    producer = as_persona("producer")

    monkeypatch.setattr(projects_manager, "is_user_project_member", lambda **kwargs: False)
    denied = producer.put(f"{API}/entities/data_contract/{cid}/values", json=write)
    assert denied.status_code == 403, denied.text
    assert _values(db_session, cid) == {}

    monkeypatch.setattr(projects_manager, "is_user_project_member", lambda **kwargs: True)
    assert producer.put(f"{API}/entities/data_contract/{cid}/values", json=write).status_code == 200


def test_a_failing_rights_lookup_denies_the_write(as_persona, db_session, template, monkeypatch):
    cid = _contract(db_session, status="active")

    async def _boom(*args, **kwargs):
        raise RuntimeError("lookup failed")

    monkeypatch.setattr("src.common.authorization.has_feature_permission", _boom)
    write = {"values": [{"field_id": str(_fields(template)["usage"].id), "value": "x"}]}
    denied = as_persona("producer").put(f"{API}/entities/data_contract/{cid}/values", json=write)
    assert denied.status_code == 403, denied.text


# ----- The unmatched-values entry follows the values read rule ------------------------------

UNMATCHED = "ontosComplianceValuesUnmatched"
VALUES = "ontosComplianceValues"


def _with_unmatched(db, cid, *, values_entry=False):
    db.add(DataContractCustomPropertyDb(
        contract_id=cid, property=UNMATCHED, value='{"old": "x"}'))
    if values_entry:  # a copy no write stores any more (data from before the fix)
        db.add(DataContractCustomPropertyDb(
            contract_id=cid, property=VALUES, value='{"usage": "secret"}'))
    db.add(DataContractCustomPropertyDb(contract_id=cid, property="tier", value="gold"))
    db.commit()


def _stored_props(db, cid):
    db.expire_all()
    rows = db.query(DataContractCustomPropertyDb).filter_by(contract_id=cid).all()
    return {r.property: r.value for r in rows}


@pytest.fixture
def values_access(monkeypatch):
    """Decide whether the caller holds the values feature (read) in the contracts routes."""
    from src.routes import data_contracts_routes

    original = data_contracts_routes.has_feature_permission

    def _set(allowed):
        async def _check(feature_id, level, *args, **kwargs):
            if feature_id == "compliance-template-values":
                return allowed
            return await original(feature_id, level, *args, **kwargs)

        monkeypatch.setattr(data_contracts_routes, "has_feature_permission", _check)

    return _set


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("entry", [UNMATCHED, VALUES])
def test_the_contract_api_shows_the_entries_only_to_a_values_reader(
    client, db_session, values_access, allowed, entry,
):
    cid = _contract(db_session, status="active")
    _with_unmatched(db_session, cid, values_entry=True)
    values_access(allowed)

    body = client.get(f"/api/data-contracts/{cid}").json()
    listed = client.get(f"/api/data-contracts/{cid}/custom-properties").json()

    assert (entry in body["customProperties"]) is allowed
    assert body["customProperties"]["tier"] == "gold"
    assert (entry in [p["property"] for p in listed]) is allowed
    assert "tier" in [p["property"] for p in listed]


def test_the_unmatched_entry_is_hidden_from_the_assistant_tools_model(db_session):
    from src.controller.data_contracts_manager import DataContractsManager
    from src.repositories.data_contracts_repository import data_contract_repo

    cid = _contract(db_session, status="active")
    _with_unmatched(db_session, cid)
    manager = DataContractsManager(data_contract_repo)
    row = data_contract_repo.get_with_all(db_session, id=cid)

    assert UNMATCHED not in manager._build_contract_api_model(db_session, row).customProperties
    shown = manager._build_contract_api_model(db_session, row, show_compliance_entries=True)
    assert UNMATCHED in shown.customProperties


def test_an_edit_by_a_user_who_never_saw_the_entry_keeps_it(client, db_session, values_access):
    cid = _contract(db_session, status="draft")
    _with_unmatched(db_session, cid)
    values_access(False)

    # What the page sends back: the properties as the API showed them (no unmatched entry)
    shown = client.get(f"/api/data-contracts/{cid}").json()["customProperties"]
    res = client.put(
        f"/api/data-contracts/{cid}", json={"customProperties": {**shown, "tier": "platinum"}})
    assert res.status_code == 200, res.text
    assert UNMATCHED not in res.json()["customProperties"]

    props = _stored_props(db_session, cid)
    assert props["tier"] == "platinum" and props[UNMATCHED] == '{"old": "x"}'


@pytest.mark.parametrize("allowed", [True, False])
def test_an_edit_never_writes_the_entries_it_sends(client, db_session, values_access, allowed):
    """Only an import writes them: a forged copy in a PUT is dropped, the stored one stays."""
    cid = _contract(db_session, status="draft")
    _with_unmatched(db_session, cid)
    values_access(allowed)

    shown = client.get(f"/api/data-contracts/{cid}").json()["customProperties"]
    res = client.put(f"/api/data-contracts/{cid}", json={"customProperties": {
        **shown, UNMATCHED: '{"forged": 1}', VALUES: '{"usage": "forged"}'}})
    assert res.status_code == 200, res.text

    props = _stored_props(db_session, cid)
    assert props[UNMATCHED] == '{"old": "x"}'
    assert VALUES not in props


def test_an_edit_never_creates_the_entries(client, db_session, values_access):
    cid = _contract(db_session, status="draft")
    values_access(False)

    res = client.put(f"/api/data-contracts/{cid}", json={"customProperties": {
        "tier": "gold", UNMATCHED: '{"forged": 1}', VALUES: '{"usage": "forged"}'}})
    assert res.status_code == 200, res.text

    assert _stored_props(db_session, cid) == {"tier": "gold"}


def test_a_values_reader_who_leaves_the_entry_out_removes_it(client, db_session, values_access):
    """The reader was shown the entry: an edit without it (deleted in the table) removes it."""
    cid = _contract(db_session, status="draft")
    _with_unmatched(db_session, cid)
    values_access(True)

    shown = client.get(f"/api/data-contracts/{cid}").json()["customProperties"]
    assert UNMATCHED in shown
    kept = {k: v for k, v in shown.items() if k != UNMATCHED}
    res = client.put(f"/api/data-contracts/{cid}", json={"customProperties": kept})
    assert res.status_code == 200, res.text

    assert _stored_props(db_session, cid) == {"tier": "gold"}


@pytest.mark.parametrize("entry", [UNMATCHED, VALUES])
def test_the_custom_property_routes_refuse_the_entries(client, db_session, entry):
    db_session.connection().begin_nested()  # a refused request rolls its session back
    cid = _contract(db_session, status="draft")
    _with_unmatched(db_session, cid)
    url = f"/api/data-contracts/{cid}/custom-properties"
    rows = {p["property"]: p["id"] for p in client.get(url).json()}

    created = client.post(url, json={"property": entry, "value": '{"forged": 1}'})
    renamed = client.put(f"{url}/{rows['tier']}", json={"property": entry})
    edited = client.put(f"{url}/{rows[UNMATCHED]}", json={"value": '{"forged": 1}'})

    for res in (created, renamed, edited):
        assert res.status_code == 400, res.text
        assert res.json()["detail"]["code"] == "reserved_custom_property"
    assert _stored_props(db_session, cid) == {UNMATCHED: '{"old": "x"}', "tier": "gold"}
    # Other properties are still written
    assert client.post(url, json={"property": "region", "value": "eu"}).status_code == 201


def test_a_new_version_copies_the_unmatched_entry(client, db_session):
    cid = _contract(db_session, status="active")
    _with_unmatched(db_session, cid)

    res = client.post(f"/api/data-contracts/{cid}/clone",
                      json={"new_version": "2.0.0", "change_summary": "x"})

    assert res.status_code in (200, 201), res.text
    assert _stored_props(db_session, res.json()["id"])[UNMATCHED] == '{"old": "x"}'


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("entry", [UNMATCHED, VALUES])
def test_only_a_values_reader_deletes_an_entry(client, db_session, values_access, allowed, entry):
    """The entries are hidden from a non-reader: for them the route finds none (404)."""
    db_session.connection().begin_nested()  # a refused request rolls its session back
    cid = _contract(db_session, status="draft")
    _with_unmatched(db_session, cid, values_entry=True)
    rows = {r.property: r.id for r in db_session.query(DataContractCustomPropertyDb)
            .filter_by(contract_id=cid)}
    values_access(allowed)
    url = f"/api/data-contracts/{cid}/custom-properties"

    res = client.delete(f"{url}/{rows[entry]}")

    assert res.status_code == (204 if allowed else 404), res.text
    assert (entry in _stored_props(db_session, cid)) is not allowed
    # Other properties are deleted as before
    assert client.delete(f"{url}/{rows['tier']}").status_code == 204
