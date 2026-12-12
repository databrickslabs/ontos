"""The draft owner stamp is a personal draft's and goes when the draft leaves draft (#1372).

A contract that moves out of ``draft`` (through ``transition_status``, which change-status
and the approved status-change request use) clears ``draft_owner_id`` in the same write,
so no row outside ``draft`` is still read as someone's personal draft.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from pathlib import Path

import pytest

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb


@pytest.fixture
def contract_manager() -> DataContractsManager:
    mgr = DataContractsManager(data_dir=Path('/tmp'))
    mgr._update_search_index = lambda *a, **k: None
    mgr._queue_delivery = lambda *a, **k: None
    return mgr


def _stamped_contract(db_session, status='draft', owner='owner@example.com') -> str:
    cid = str(uuid.uuid4())
    db_session.add(DataContractDb(
        id=cid, name=f'Contract {cid[:8]}', version='1.0.0', status=status,
        draft_owner_id=owner,
    ))
    db_session.commit()
    return cid


def test_leaving_draft_clears_the_draft_owner_stamp(contract_manager, db_session):
    cid = _stamped_contract(db_session)
    updated = contract_manager.transition_status(
        db=db_session, contract_id=cid, new_status='proposed', current_user='owner@example.com',
    )
    assert updated.status == 'proposed'
    assert updated.draft_owner_id is None
    db_session.expire_all()
    assert db_session.get(DataContractDb, cid).draft_owner_id is None


def test_a_non_draft_status_change_leaves_the_stamp_alone(contract_manager, db_session):
    cid = _stamped_contract(db_session, status='proposed')
    updated = contract_manager.transition_status(
        db=db_session, contract_id=cid, new_status='approved', current_user='steward@example.com',
    )
    assert updated.status == 'approved'
    assert updated.draft_owner_id == 'owner@example.com'
