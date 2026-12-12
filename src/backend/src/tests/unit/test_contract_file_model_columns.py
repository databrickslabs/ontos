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


def test_a_contract_with_a_schema_sla_and_custom_properties_serializes():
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

    spec = DataContractFileModel.to_yaml_dict(contract)

    assert spec['schema'] == [{
        'name': 'customers', 'type': 'table', 'logicalType': 'object', 'description': 'Customers',
        'physicalName': 'crm.customers',
        'columns': [
            {'name': 'id', 'type': 'string', 'physicalType': 'STRING', 'primaryKey': True, 'nullable': False},
            {'name': 'email', 'type': 'string', 'nullable': True, 'classification': 'pii'},
        ],
    }]
    assert spec['sla'] == {'latency': '4h'}
    assert spec['customProperties'] == {'tier': 'gold'}
