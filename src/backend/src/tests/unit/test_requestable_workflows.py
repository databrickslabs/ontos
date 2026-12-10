"""Workflows run from an entity's Request menu, and a webhook that uploads the contract file.

A manual workflow marked requestable is offered on the entity types it names
(all when it names none); the run sees the entity with its contract's ODCS YAML.
A webhook step with ``body_file`` sends its body as a file of a multipart form.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml
from sqlalchemy.orm import Session

from src.common.workflow_executor import StepContext, WebhookStepHandler
from src.controller.data_contracts_manager import DataContractsManager
from src.controller.requestable_workflows import is_requestable_for, requestable_workflows, requested_entity
from src.db_models.data_products import DataProductDb, OutputPortDb
from src.models.process_workflows import EntityType, ProcessWorkflow, TriggerType, WorkflowTrigger


def _workflow(name="Export to Collibra", requestable=True, active=True, kind=TriggerType.MANUAL, types=()):
    return ProcessWorkflow(
        id=str(uuid.uuid4()), name=name, is_active=active, steps=[],
        trigger=WorkflowTrigger(type=kind, requestable=requestable, entity_types=list(types)),
    )


def test_only_active_manual_requestable_workflows_for_the_entity_type_are_offered():
    offered = _workflow("Export to Collibra", types=[EntityType.DATA_PRODUCT])
    any_type = _workflow("Notify owners")
    workflows = [
        offered, any_type,
        _workflow("Contracts only", types=[EntityType.DATA_CONTRACT]),
        _workflow("Admin only", requestable=False),
        _workflow("Inactive", active=False),
        _workflow("On create", kind=TriggerType.ON_CREATE),
    ]

    assert [w.name for w in requestable_workflows(workflows, "data_product")] == ["Export to Collibra", "Notify owners"]
    assert is_requestable_for(any_type, "data_contract") and not is_requestable_for(offered, "data_contract")


def _contract_id(db):
    mgr = DataContractsManager(data_dir=Path("/tmp"))
    mgr._update_search_index = lambda *a, **k: None
    doc = {"apiVersion": "v3.1.0", "kind": "DataContract", "id": "urn:test:sell-out", "name": "Sell-out",
           "version": "1.2.0", "status": "draft"}
    result = mgr.create_contracts_from_files(
        db=db, files=[("c.yaml", yaml.safe_dump(doc), "application/x-yaml")], current_user="a@example.com")
    return mgr, result.items[0].entity_id


def test_a_requested_product_run_sees_its_contracts_odcs_yaml(db_session: Session):
    mgr, contract_id = _contract_id(db_session)
    product = DataProductDb(id=str(uuid.uuid4()), api_version="v1.0.0", kind="DataProduct", status="draft",
                            name="Sell-out Performance", version="1.0.0")
    db_session.add(product)
    db_session.flush()
    db_session.add(OutputPortDb(id=str(uuid.uuid4()), product_id=product.id, name="main", version="1.0.0",
                                contract_id=contract_id))
    db_session.flush()

    entity = requested_entity(db_session, mgr, "data_product", product.id)

    assert entity["name"] == "Sell-out Performance" and entity["contract_id"] == contract_id
    exported = yaml.safe_load(entity["odcs_yaml"])
    assert (exported["name"], exported["version"]) == ("Sell-out", "1.2.0")
    assert requested_entity(db_session, mgr, "data_contract", contract_id)["odcs_yaml"] == entity["odcs_yaml"]
    assert requested_entity(db_session, mgr, "data_product", str(uuid.uuid4())) is None


def test_a_requested_run_sees_the_id_the_contract_keeps_across_versions(db_session: Session):
    from src.db_models.data_contracts import DataContractDb

    mgr, contract_id = _contract_id(db_session)
    first = db_session.get(DataContractDb, contract_id)
    first.status = "active"
    newer = DataContractDb(id=str(uuid.uuid4()), name="Sell-out", version="1.3.0", status="draft",
                           kind="DataContract", api_version="v3.1.0",
                           version_family_id=first.version_family_id or first.id, parent_contract_id=first.id)
    db_session.add(newer)
    db_session.flush()

    def identity(cid):
        entity = requested_entity(db_session, mgr, "data_contract", cid)
        return entity["manifest_id"], entity["active"]

    assert identity(contract_id) == ("urn:test:sell-out", "true")
    # The newer version carries no id of its own: it gets its family's
    assert identity(newer.id) == ("urn:test:sell-out", "false")


def _ctx():
    return StepContext(entity={"name": "Sell-out", "odcs_yaml": "kind: DataContract\nname: Sell-out\n"},
                       entity_type="data_product", entity_id="dp-1", entity_name="Sell-out",
                       user_email="u@example.com", trigger_context=None, execution_id="e-1",
                       workflow_id="wf-1", workflow_name="Export to Collibra", step_results={}, on_behalf_of=None)


def test_a_body_file_webhook_uploads_the_body_as_a_form_file():
    handler = WebhookStepHandler(db=MagicMock(), config={
        "url": "https://catalog.example.com/rest/dataContracts/addFromManifest",
        "body_template": "${entity.odcs_yaml}",
        "body_file": {"field": "manifest", "filename": "${entity.name}.odcs.yaml", "content_type": "application/x-yaml"},
        "form_fields": {"source": "ontos"},
    })
    response = MagicMock(status_code=201, text="ok")
    with patch("httpx.Client") as client_cls:
        client = client_cls.return_value.__enter__.return_value
        client.request.return_value = response
        result = handler.execute(_ctx())

    assert result.passed, result.error
    kwargs = client.request.call_args.kwargs
    assert kwargs["files"] == {"manifest": ("Sell-out.odcs.yaml", b"kind: DataContract\nname: Sell-out\n",
                                            "application/x-yaml")}
    assert kwargs["data"] == {"source": "ontos"} and "json" not in kwargs


def test_a_body_file_webhook_refuses_a_uc_connection():
    handler = WebhookStepHandler(db=MagicMock(), config={
        "connection_name": "collibra", "body_template": "x", "body_file": {"field": "manifest"}})

    result = handler.execute(_ctx())

    assert not result.passed and "inline mode" in result.error
