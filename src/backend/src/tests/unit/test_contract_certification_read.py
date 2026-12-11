"""A contract's certification reaches the API models (#1554).

``POST /data-contracts/{id}/certify`` (and the approved certify request) wrote
``certification_level``, ``certified_at``, ``certified_by`` and the notes to the
row and answered 200, but ``DataContractRead`` and ``DataContractSummary`` had no
such fields, so ``GET /data-contracts/{id}`` and the list returned the contract
without them and the UI showed "Cert: —" after a reload. Products already carry
these fields.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from datetime import datetime, timezone
from pathlib import Path

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb
from src.repositories.data_contracts_repository import data_contract_repo

CERTIFIED_AT = datetime(2026, 12, 11, 21, 23, 21, tzinfo=timezone.utc)


def _certified_contract(db, name='certified'):
    contract = DataContractDb(
        id=str(uuid.uuid4()), name=name, version='1.0.0', status='active',
        version_family_id=str(uuid.uuid4()),
        certification_level=2, certified_at=CERTIFIED_AT, certified_by='jane@example.com',
        certification_notes='reviewed by stewards', inherited_certification_level=1,
    )
    db.add(contract)
    db.flush()
    return data_contract_repo.get_with_all(db, id=contract.id)


def _manager():
    return DataContractsManager(data_dir=Path('/tmp'))


def test_the_detail_model_carries_the_certification(db_session):
    contract = _certified_contract(db_session)

    model = _manager()._build_contract_api_model(db_session, contract)
    body = model.model_dump(mode='json')

    assert body['certification_level'] == 2
    assert body['inherited_certification_level'] == 1
    assert body['certified_by'] == 'jane@example.com'
    assert body['certification_notes'] == 'reviewed by stewards'
    assert body['certified_at'].startswith('2026-12-11T21:23:21')


def test_the_list_summary_carries_the_certification(db_session):
    contract = _certified_contract(db_session, name='listed')

    summaries = [
        s for s in _manager().list_contracts_from_db(db_session, is_admin=True)
        if s.id == contract.id
    ]

    assert len(summaries) == 1
    assert summaries[0].certification_level == 2
    assert summaries[0].inherited_certification_level == 1
    assert summaries[0].certified_by == 'jane@example.com'
    assert summaries[0].certified_at == CERTIFIED_AT


def test_an_uncertified_contract_reads_without_a_certification(db_session):
    contract = DataContractDb(
        id=str(uuid.uuid4()), name='plain', version='1.0.0', status='draft',
        version_family_id=str(uuid.uuid4()),
    )
    db_session.add(contract)
    db_session.flush()
    model = _manager()._build_contract_api_model(
        db_session, data_contract_repo.get_with_all(db_session, id=contract.id))

    assert model.certification_level is None
    assert model.certified_at is None
