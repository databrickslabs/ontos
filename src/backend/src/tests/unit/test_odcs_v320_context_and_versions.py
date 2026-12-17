"""ODCS v3.2.0 (#850): the wizard's contract context is kept, and a stored
apiVersion in the old spelling or empty is read as the export writes it.

The wizard sends `context` on create and on update; neither request model had
the field, so pydantic dropped it and the context was never saved. A row stored
as '3.0.2' (before the spelling fix), or with no apiVersion, read as v3.2.0, so
it was offered no upgrade and gated as a v3.2.0 contract.
"""
import uuid
from pathlib import Path

import pytest

from src.common import odcs_versions
from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb
from src.models.data_contracts_api import DataContractCreate, DataContractUpdate

CONTEXT = {
    'instructions': 'Use for churn only.',
    'verifiedStatements': [
        {'id': 'vs-1', 'question': 'Is it deduplicated?', 'answer': 'Yes', 'tags': ['dq']},
    ],
    'constraints': [{'id': 'c-1', 'constraint': 'Do not join to marketing_events.'}],
}


@pytest.fixture
def manager():
    mgr = DataContractsManager(data_dir=Path('/tmp'))
    mgr._queue_delivery = lambda *a, **k: None
    mgr._update_search_index = lambda *a, **k: None
    return mgr


def _create(manager, db_session, **fields):
    body = {'name': f'cust-{uuid.uuid4().hex[:6]}', 'version': '1.0.0', **fields}
    # As the route does: the JSON body parsed into the create model
    contract = manager.create_contract_with_relations(
        db_session, DataContractCreate.model_validate(body), current_user='alice@example.com',
    )
    db_session.expire_all()
    return db_session.get(DataContractDb, contract.id)


def test_create_keeps_the_wizards_context(manager, db_session):
    contract = _create(manager, db_session, context=CONTEXT)

    odcs = manager.build_odcs_from_db(contract, db_session)

    assert odcs['context']['instructions'] == 'Use for churn only.'
    assert odcs['context']['verifiedStatements'][0] == CONTEXT['verifiedStatements'][0]
    assert odcs['context']['constraints'][0]['id'] == 'c-1'


def test_update_replaces_the_context_and_an_update_without_it_keeps_it(manager, db_session):
    contract = _create(manager, db_session, context=CONTEXT)

    manager.update_contract_with_relations(
        db_session, contract.id,
        DataContractUpdate.model_validate({'context': {'instructions': 'Churn and LTV.'}}),
        current_user='alice@example.com',
    )
    db_session.expire_all()
    odcs = manager.build_odcs_from_db(db_session.get(DataContractDb, contract.id), db_session)
    assert odcs['context'] == {'instructions': 'Churn and LTV.'}

    manager.update_contract_with_relations(
        db_session, contract.id, DataContractUpdate.model_validate({'tenant': 'acme'}),
        current_user='alice@example.com',
    )
    db_session.expire_all()
    odcs = manager.build_odcs_from_db(db_session.get(DataContractDb, contract.id), db_session)
    assert odcs['context'] == {'instructions': 'Churn and LTV.'}


def test_the_string_shorthand_is_read_as_instructions():
    assert DataContractUpdate.model_validate(
        {'context': 'Use for churn only.'}).context == 'Use for churn only.'


@pytest.mark.parametrize('stored, expected', [
    ('3.0.2', 'v3.0.2'),
    ('V3.1.0', 'v3.1.0'),
    (' v3.2.0 ', 'v3.2.0'),
    (None, 'v3.1.0'),
    ('', 'v3.1.0'),
    ('v9.9.9', odcs_versions.DEFAULT_ODCS_VERSION),
])
def test_normalize_reads_the_stored_spelling(stored, expected):
    assert odcs_versions.normalize(stored) == expected


def test_an_unspelled_or_empty_version_is_gated_and_upgraded_as_exported():
    assert odcs_versions.upgrade_targets('3.1.0') == ['v3.2.0']
    assert odcs_versions.upgrade_targets(None) == ['v3.2.0']
    assert not odcs_versions.supports('context', '3.0.2')
    assert not odcs_versions.supports('context', None)
    assert odcs_versions.supports('context', 'v3.2.0')
    assert odcs_versions.schema_path_for('3.0.2') == odcs_versions.SCHEMA_FILE_BY_VERSION['v3.0.2']
