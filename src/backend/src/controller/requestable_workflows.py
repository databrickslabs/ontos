"""Workflows a user runs on a data product or contract from its Request menu.

A manual workflow is requestable when its trigger says so (``requestable``):
anyone who can read an entity of one of its entity types (all, when it names
none) can run it on that entity, e.g. "Export to Collibra". The run sees the
entity as ``${entity.*}``: id, name, type, version and status, plus the ODCS
YAML of the contract (``${entity.odcs_yaml}``; for a product, of the contract
governing its first output port that has one, also as ``${entity.contract_id}``).
"""
from typing import Any, Dict, List, Optional

import yaml
from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.models.process_workflows import ProcessWorkflow, TriggerType

logger = get_logger(__name__)

# The entity types a workflow can be requested for, and the feature a requester reads them with
REQUESTABLE_ENTITY_FEATURES = {"data_product": "data-products", "data_contract": "data-contracts"}


def is_requestable_for(workflow: ProcessWorkflow, entity_type: str) -> bool:
    trigger = workflow.trigger
    if not (workflow.is_active and trigger.type == TriggerType.MANUAL and trigger.requestable):
        return False
    types = [t.value if hasattr(t, "value") else str(t) for t in trigger.entity_types or []]
    return not types or entity_type in types


def requestable_workflows(workflows: List[ProcessWorkflow], entity_type: str) -> List[ProcessWorkflow]:
    return sorted((w for w in workflows if is_requestable_for(w, entity_type)), key=lambda w: w.name.lower())


def _contract_odcs_yaml(db: Session, contracts_manager, contract_id: str) -> Optional[str]:
    from src.repositories.data_contracts_repository import data_contract_repo

    row = data_contract_repo.get_with_all(db, id=contract_id)
    if row is None or contracts_manager is None:
        return None
    odcs = contracts_manager.build_odcs_from_db(row, db, for_export=True)
    return yaml.dump(odcs, default_flow_style=False, allow_unicode=True, sort_keys=False)


def requested_entity(db: Session, contracts_manager, entity_type: str, entity_id: str) -> Optional[Dict[str, Any]]:
    """The entity a requested run is about, as ``${entity.*}`` sees it; None when it doesn't exist."""
    if entity_type == "data_contract":
        from src.db_models.data_contracts import DataContractDb

        row = db.get(DataContractDb, entity_id)
        if row is None:
            return None
        return {"id": row.id, "name": row.name, "type": entity_type, "version": row.version,
                "status": row.status, "contract_id": row.id,
                "odcs_yaml": _contract_odcs_yaml(db, contracts_manager, row.id)}
    if entity_type == "data_product":
        from src.db_models.data_products import DataProductDb

        row = db.get(DataProductDb, entity_id)
        if row is None:
            return None
        contract_id = next((p.contract_id for p in row.output_ports or [] if p.contract_id), None)
        return {"id": row.id, "name": row.name, "type": entity_type, "version": row.version,
                "status": row.status, "contract_id": contract_id,
                "odcs_yaml": _contract_odcs_yaml(db, contracts_manager, contract_id) if contract_id else None}
    return None
