"""ODCS fields #1267 lists as lost between upload and export.

An uploaded document, exported again, gives back the same fields, also after a
schema-editor save, a new version, or a page edit of a server that touches only
the fields the server form shows:

- column (property) ``tags``;
- the schema object's ``logicalType`` (ODCS allows only ``object`` there);
- a server's ``catalog``, ``project``, ``account``, ``region``, ``roles`` and
  ``customProperties`` (the server form edits neither; it now sends back the stored
  server with its edits, see ``server-config-form-dialog.tsx``).

Nested properties (the ``properties`` of an object/array column) are in #1674.
"""
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb
from src.models.data_contracts_api import DataContractUpdate
from src.tests.unit.test_odcs_roundtrip_leftovers import _editor_save

SERVERS = [
    {'server': 'uc-prod', 'type': 'databricks', 'environment': 'prod', 'host': 'adb-1.cloud.databricks.com',
     'catalog': 'main', 'schema': 'sales', 'description': 'Production',
     'roles': [{'role': 'reader', 'access': 'read'}],
     'customProperties': [{'property': 'tier', 'value': 'gold'}]},
    {'server': 'bq', 'type': 'bigquery', 'project': 'acme-analytics', 'dataset': 'sales'},
    {'server': 'sf', 'type': 'snowflake', 'account': 'acme-eu', 'database': 'SALES', 'schema': 'PUBLIC',
     'warehouse': 'WH_S'},
    {'server': 'lake', 'type': 's3', 'location': 's3://acme/sales', 'region': 'eu-west-1', 'format': 'parquet'},
]

OBJECT = {
    'name': 'orders',
    'logicalType': 'object',
    'physicalName': 'main.sales.orders',
    'tags': ['finance'],
    'properties': [
        {'name': 'order_id', 'logicalType': 'integer', 'tags': ['key', 'gold']},
        {'name': 'email', 'logicalType': 'string', 'tags': ['pii']},
        {'name': 'amount', 'logicalType': 'number'},
    ],
}


def _odcs():
    return {
        'apiVersion': 'v3.1.0',
        'kind': 'DataContract',
        'id': str(uuid.uuid4()),
        'name': f'orders-{uuid.uuid4().hex[:6]}',
        'version': '1.0.0',
        'status': 'draft',
        'servers': SERVERS,
        'schema': [OBJECT],
    }


@pytest.fixture
def imported(db_session: Session):
    manager = DataContractsManager(data_dir=Path('/tmp'))
    contract = manager.create_from_upload(db_session, _odcs(), current_user='alice')
    db_session.commit()
    db_session.refresh(contract)
    return manager, contract


def _export(manager, db_session, contract_id):
    db_session.expire_all()
    return manager.build_odcs_from_db(db_session.get(DataContractDb, contract_id), db_session)


def _column_tags(doc):
    return {p['name']: p.get('tags') for p in doc['schema'][0]['properties']}


EXPECTED_TAGS = {'order_id': ['key', 'gold'], 'email': ['pii'], 'amount': None}


def test_column_tags_round_trip(db_session, imported):
    manager, contract = imported
    assert _column_tags(_export(manager, db_session, contract.id)) == EXPECTED_TAGS


def test_column_tags_survive_a_schema_editor_save(db_session, imported):
    manager, contract = imported

    _editor_save(manager, db_session, contract)

    assert _column_tags(_export(manager, db_session, contract.id)) == EXPECTED_TAGS


def test_column_tags_are_copied_to_a_new_version(db_session, imported):
    manager, contract = imported

    new = manager.clone_contract_for_new_version(db_session, contract.id, '2.0.0', current_user='alice')

    assert _column_tags(_export(manager, db_session, new.id)) == EXPECTED_TAGS


def test_the_contract_api_returns_column_tags(db_session, imported):
    manager, contract = imported

    api = manager._build_contract_api_model(db_session, contract).model_dump(by_alias=True)

    assert {p['name']: p.get('tags') or None for p in api['schema'][0]['properties']} == EXPECTED_TAGS


def test_the_object_logical_type_is_read_from_the_file(db_session, imported):
    manager, contract = imported
    assert _export(manager, db_session, contract.id)['schema'][0]['logicalType'] == 'object'


def test_servers_round_trip(db_session, imported):
    manager, contract = imported

    assert _export(manager, db_session, contract.id)['servers'] == SERVERS


def _api_servers(manager, db_session, contract):
    db_session.expire_all()
    api = manager._build_contract_api_model(db_session, db_session.get(DataContractDb, contract.id))
    return api.model_dump(by_alias=True, exclude_none=True)['servers']


def test_a_page_edit_of_a_server_keeps_the_fields_the_form_doesnt_show(db_session, imported):
    """What the details page sends after the server form edits one server."""
    manager, contract = imported
    servers = _api_servers(manager, db_session, contract)
    # The form overlays its own fields on the stored server (#1267)
    for server in servers:
        server['description'] = f"edited {server['server']}"

    manager.update_contract_with_relations(
        db_session, contract.id, DataContractUpdate.model_validate({'servers': servers}), current_user='alice',
    )

    exported = _export(manager, db_session, contract.id)['servers']
    assert exported == [{**s, 'description': f"edited {s['server']}"} for s in SERVERS]
