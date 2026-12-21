"""Contract saves persist delivery intent and export ODCS after the save commits."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
import uuid

import pytest
from sqlalchemy.orm import Session, object_session

from src.controller.data_contracts_manager import DataContractsManager
from src.controller.delivery_service import DeliveryMode, DeliveryResult, DeliveryResults
from src.db_models.data_contracts import DataContractDb
from src.db_models.delivery_outbox import DeliveryOutboxDb
from src.file_models import DataContractFileModel


@pytest.fixture
def saving_session(db_session):
    with Session(bind=db_session.connection(), join_transaction_mode='create_savepoint') as db:
        yield db


@pytest.fixture
def delivery(saving_session, monkeypatch):
    calls = []
    service = SimpleNamespace(get_active_modes=lambda: [DeliveryMode.INDIRECT, DeliveryMode.MANUAL])

    def deliver(payload, modes=None):
        record = payload.data['entity']
        assert isinstance(record, DataContractDb)
        assert object_session(record) is not saving_session
        # The saving transaction has ended before any external effect.
        assert not saving_session.in_transaction()
        document = DataContractFileModel.to_yaml_dict(record)
        calls.append((payload.change_type.value, modes, document))
        results = DeliveryResults()
        for mode in modes:
            results.add(DeliveryResult(
                success=True, mode=mode, change_type=payload.change_type,
                entity_type=payload.entity_type, entity_id=payload.entity_id,
            ))
        return results

    service.deliver = deliver
    monkeypatch.setattr('src.controller.delivery_service.get_delivery_service', lambda: service)
    return service, calls


def _manager():
    return DataContractsManager(data_dir=Path('.'))


def _create(db):
    return _manager().create_contract_with_relations(db, {
        'name': f'Order Events {uuid.uuid4().hex}', 'version': '1.0.0', 'status': 'active',
        'schema': [{'name': 'events', 'logicalType': 'object', 'properties': [
            {'name': 'event_id', 'logicalType': 'string', 'required': True},
        ]}],
    }, current_user='producer@example.com')


def test_create_and_update_deliver_after_commit_in_a_fresh_session(saving_session, delivery):
    _, calls = delivery
    record = _create(saving_session)
    _manager().update_contract_with_relations(
        saving_session, record.id, {'description': {'purpose': 'Updated events'}},
        current_user='producer@example.com',
    )
    assert [call[0] for call in calls] == [
        'contract_create', 'contract_create', 'contract_update', 'contract_update',
    ]
    assert [call[1] for call in calls[:2]] == [[DeliveryMode.INDIRECT], [DeliveryMode.MANUAL]]
    assert calls[-1][2]['description']['purpose'] == 'Updated events'
    assert calls[-1][2]['schema'][0]['properties'][0]['name'] == 'event_id'
    assert {row.status for row in saving_session.query(DeliveryOutboxDb)} == {'delivered'}


@pytest.mark.parametrize('updating', [False, True])
def test_failed_save_rolls_back_the_contract_and_its_outbox(saving_session, delivery, monkeypatch, updating):
    _, calls = delivery
    record = _create(saving_session) if updating else None
    calls.clear()
    before = saving_session.query(DeliveryOutboxDb).count()

    def fail_commit():
        saving_session.flush()
        # Positive control: delivery intent exists in the transaction that fails.
        assert saving_session.query(DeliveryOutboxDb).count() == before + 2
        assert calls == []
        raise RuntimeError('commit refused')

    monkeypatch.setattr(saving_session, 'commit', fail_commit)
    with pytest.raises(RuntimeError, match='commit refused'):
        if updating:
            _manager().update_contract_with_relations(
                saving_session, record.id, {'description': {'purpose': 'Uncommitted'}},
            )
        else:
            _create(saving_session)
    assert calls == []
    assert saving_session.query(DeliveryOutboxDb).count() == before
    if updating:
        saving_session.refresh(record)
        assert record.description_purpose is None
    else:
        assert saving_session.query(DataContractDb).count() == 0


def test_delivery_failure_keeps_the_saved_contract_and_retryable_intent(saving_session, delivery):
    service, _ = delivery
    service.deliver = MagicMock(side_effect=OSError('write failed'))
    record = _create(saving_session)
    assert saving_session.get(DataContractDb, record.id) is not None
    rows = saving_session.query(DeliveryOutboxDb).all()
    assert len(rows) == 2
    assert all(row.status == 'pending' and row.attempts == 1 for row in rows)


@pytest.mark.parametrize('entity_type', ['DataDomain', 'DataProduct'])
def test_legacy_callers_do_not_deliver_indirectly_before_the_response(entity_type, monkeypatch):
    from fastapi import BackgroundTasks
    from src.common.delivery_mixin import DeliveryMixin
    from src.controller.delivery_service import DeliveryChangeType
    from src.db_models.data_domains import DataDomain
    from src.db_models.data_products import DataProductDb

    service = MagicMock()
    service.get_active_modes.return_value = [DeliveryMode.INDIRECT, DeliveryMode.MANUAL]
    monkeypatch.setattr('src.controller.delivery_service.get_delivery_service', lambda: service)
    mixin = DeliveryMixin()
    mixin.DELIVERY_ENTITY_TYPE = entity_type
    entity = (DataDomain(id='domain-precommit', name='Operations', created_by='producer')
              if entity_type == 'DataDomain' else
              DataProductDb(id='product-precommit', name='Order Events', version='1.0.0', status='active'))
    change = (DeliveryChangeType.DOMAIN_CREATE if entity_type == 'DataDomain' else
              DeliveryChangeType.PRODUCT_CREATE)
    background = BackgroundTasks()
    assert mixin._queue_delivery(entity, change, background_tasks=background)
    service.deliver.assert_not_called()
    assert len(background.tasks) == 1
