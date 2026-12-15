"""An approved certification request propagates inheritance like a direct certify (#1554).

``POST /data-contracts/{id}/certify`` runs ``propagate_certification`` after it
writes the level, so entities downstream of the contract inherit it. The approved
request (``handle-certify``) wrote the same fields but skipped the propagation, so
a linked product kept no inherited level until something else recalculated it.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb
from src.db_models.entity_relationships import EntityRelationshipDb
from src.routes.data_contracts_routes import handle_contract_certification

APPROVER = SimpleNamespace(username='jane', email='jane@example.com')


def _contract(db):
    contract = DataContractDb(
        id=str(uuid.uuid4()), name='orders contract', version='1.0.0', status='active',
        version_family_id=str(uuid.uuid4()),
    )
    db.add(contract)
    db.flush()
    return contract


def _product(db):
    product = DataProductDb(
        id=str(uuid.uuid4()), api_version='v1.0.0', kind='DataProduct', name='orders',
        version='1.0.0', status='active', draft_owner_id=APPROVER.email,
    )
    db.add(product)
    db.flush()
    return product


def _approve(db, contract_id, level):
    return asyncio.run(handle_contract_certification(
        contract_id=contract_id,
        request=SimpleNamespace(client=None),
        db=db,
        audit_manager=MagicMock(),
        current_user=APPROVER,
        body={'approved': True, 'certification_level': level},
        manager=MagicMock(),
        _=True,
    ))


def test_an_approved_request_passes_the_level_on_to_a_linked_product(db_session):
    contract = _contract(db_session)
    product = _product(db_session)
    db_session.add(EntityRelationshipDb(
        source_type='DataContract', source_id=contract.id,
        target_type='DataProduct', target_id=product.id,
        relationship_type='governedBy',
    ))
    db_session.flush()

    with patch('src.common.workflow_triggers.fire_trigger_safe'):
        _approve(db_session, contract.id, 2)

    db_session.expire_all()
    assert db_session.get(DataProductDb, product.id).inherited_certification_level == 2


def test_a_product_without_the_link_keeps_no_inherited_level(db_session):
    contract = _contract(db_session)
    product = _product(db_session)
    db_session.flush()

    with patch('src.common.workflow_triggers.fire_trigger_safe'):
        _approve(db_session, contract.id, 2)

    db_session.expire_all()
    assert db_session.get(DataProductDb, product.id).inherited_certification_level is None
