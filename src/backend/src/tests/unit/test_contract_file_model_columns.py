"""The contract file reads the contract's real columns (#258).

``DataContractFileModel`` read ``SchemaObjectDb.type``, ``SchemaPropertyDb.type`` /
``is_nullable`` and ``property_name`` / ``property_value`` of the SLA and custom
properties, none of which exist: every contract with a schema failed to
serialize, so Sync All (and a contract's delivery) wrote nothing for it.
"""
from src.db_models.data_contracts import (
    DataContractCustomPropertyDb,
    DataContractDb,
    DataContractSlaPropertyDb,
    SchemaObjectDb,
    SchemaPropertyDb,
)
from src.file_models import DataContractFileModel


def test_a_contract_with_a_schema_sla_and_custom_properties_serializes(db_session):
    contract = DataContractDb(id='c1', name='Customers', version='1.0.0', status='active')
    table = SchemaObjectDb(name='customers', physical_type='table', logical_type='object',
                           physical_name='crm.customers', description='Customers')
    table.properties = [
        SchemaPropertyDb(name='id', logical_type='string', physical_type='STRING',
                         primary_key=True, required=True),
        SchemaPropertyDb(name='email', logical_type='string', required=False, classification='pii'),
    ]
    contract.schema_objects = [table]
    contract.sla_properties = [DataContractSlaPropertyDb(property='latency', value='4h')]
    contract.custom_properties = [DataContractCustomPropertyDb(property='tier', value='gold')]

    db_session.add(contract)
    db_session.flush()
    spec = DataContractFileModel.to_yaml_dict(contract)

    assert spec['kind'] == 'DataContract'
    table = spec['schema'][0]
    assert table['physicalType'] == 'table'
    assert table['logicalType'] == 'object'
    assert table['physicalName'] == 'crm.customers'
    columns = {column['name']: column for column in table['properties']}
    assert columns['id']['logicalType'] == 'string'
    assert columns['id']['physicalType'] == 'STRING'
    assert columns['id']['required'] is True
    assert columns['email']['required'] is False
    assert columns['email']['classification'] == 'pii'
    assert spec['slaProperties'] == [{'property': 'latency', 'value': '4h'}]
    assert {'property': 'tier', 'value': 'gold'} in spec['customProperties']


def test_git_contract_document_matches_the_full_odcs_export(db_session):
    import json
    from pathlib import Path

    import jsonschema
    import yaml

    from src.controller.data_contracts_manager import DataContractsManager

    tests = Path(__file__).parents[1]
    source = yaml.safe_load((tests / 'data/odcs/maximal.odcs_v3_1_0.yaml').read_text())
    manager = DataContractsManager(data_dir=Path('.'))
    contract = manager.create_from_upload(db_session, source, current_user='producer@example.com')
    db_session.flush()
    document = DataContractFileModel.wrap_as_resource(
        contract, DataContractFileModel.to_yaml_dict(contract),
    )
    assert document == manager.build_odcs_from_db(contract, db_session, for_export=True)
    # These values vanished from the former hand-written file serializer.
    for field in ['team', 'support', 'price', 'slaProperties', 'schema', 'description']:
        assert document[field]
    assert any(obj.get('quality') for obj in document['schema'])
    assert any(prop.get('quality') for obj in document['schema'] for prop in obj['properties'])
    schema = json.loads((tests.parent / 'schemas/odcs-json-schema-v3.1.0.json').read_text())
    jsonschema.validate(document, schema)
    assert 'spec' not in document
