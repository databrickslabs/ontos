"""Stored parent_property_id links survive ODCS export, import and editor saves."""
from copy import deepcopy
from pathlib import Path
import uuid

import pytest

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb, SchemaObjectDb, SchemaPropertyDb
from src.file_models import DataContractFileModel


def _manager():
    return DataContractsManager(data_dir=Path('.'))


def _document():
    return {
        'id': str(uuid.uuid4()), 'apiVersion': 'v3.1.0', 'kind': 'DataContract',
        'name': f'Event Payload {uuid.uuid4().hex}', 'version': '1.0.0', 'status': 'active',
        'schema': [{'name': 'events', 'logicalType': 'object', 'properties': [
            {'name': 'payload', 'logicalType': 'object', 'properties': [
                {'name': 'kind', 'logicalType': 'string', 'required': True,
                 'quality': [{'type': 'library', 'metric': 'nullValues', 'mustBe': 0}],
                 'customProperties': [{'property': 'tier', 'value': 'gold'}]},
                {'name': 'details', 'logicalType': 'object', 'properties': [
                    {'name': 'kind', 'logicalType': 'string', 'physicalType': 'STRING'},
                ]},
            ]},
            {'name': 'event_id', 'logicalType': 'string'},
        ]}],
    }


def _stored(db, document):
    row = _manager().create_from_upload(db, document, current_user='producer@example.com')
    db.commit()
    db.expire_all()
    return db.get(DataContractDb, row.id)


def test_nested_properties_roundtrip_through_odcs_and_git(db_session):
    manager = _manager()
    row = _stored(db_session, _document())
    exported = manager.build_odcs_from_db(row, db_session, for_export=True)
    properties = exported['schema'][0]['properties']
    assert [p['name'] for p in properties] == ['payload', 'event_id']
    assert [p['name'] for p in properties[0]['properties']] == ['kind', 'details']
    assert properties[0]['properties'][1]['properties'][0]['physicalType'] == 'STRING'
    assert properties[0]['properties'][0]['quality'][0]['mustBe'] == 0
    assert properties[0]['properties'][0]['customProperties'] == [{'property': 'tier', 'value': 'gold'}]
    assert DataContractFileModel.to_yaml_dict(row) == exported
    assert len(row.schema_objects[0].properties) == 5
    imported = deepcopy(exported)
    imported['id'] = str(uuid.uuid4())
    imported['name'] += ' Copy'
    imported.pop('customProperties', None)  # omit reserved Ontos identity hints
    copy = _stored(db_session, imported)
    assert manager.build_odcs_from_db(copy, db_session, for_export=True)['schema'] == exported['schema']


@pytest.mark.parametrize('children_mode', ['omitted', 'edited', 'cleared'])
def test_editor_save_preserves_nested_columns_and_their_quality(db_session, children_mode):
    manager = _manager()
    row = _stored(db_session, _document())
    before = manager.build_odcs_from_db(row, db_session, for_export=True)['schema']
    api = manager._build_contract_api_model(db_session, row)
    schema = api.contract_schema[0].model_dump(by_alias=False)
    assert [p['name'] for p in schema['properties']] == ['payload', 'event_id']
    expected = before[0]['properties'][0]['properties']
    if children_mode == 'omitted':
        schema['properties'][0].pop('properties')
    elif children_mode == 'edited':
        schema['properties'][0]['properties'][0]['description'] = 'Updated nested kind'
        expected[0]['description'] = 'Updated nested kind'
    else:
        schema['properties'][0]['properties'] = []
        expected = []
    manager.update_contract_with_relations(db_session, row.id, {'schema': [schema]})
    db_session.expire_all()
    after = manager.build_odcs_from_db(db_session.get(DataContractDb, row.id), db_session, for_export=True)['schema']
    assert after[0]['properties'][0].get('properties', []) == expected


def test_export_handles_child_before_parent_and_preserves_sibling_order(db_session):
    row = DataContractDb(id='nested-c', name='Events', version='1.0.0', status='active')
    obj = SchemaObjectDb(id='nested-o', name='events', logical_type='object')
    obj.properties = [
        SchemaPropertyDb(id='nested-z', name='z', logical_type='string', parent_property_id='nested-p', position=0),
        SchemaPropertyDb(id='nested-a', name='a', logical_type='string', parent_property_id='nested-p', position=1),
        SchemaPropertyDb(id='nested-p', name='payload', logical_type='object', position=3),
    ]
    row.schema_objects = [obj]
    db_session.add(row)
    db_session.flush()
    props = _manager().build_odcs_from_db(row, db_session, for_export=True)['schema'][0]['properties']
    assert [p['name'] for p in props] == ['payload']
    assert [p['name'] for p in props[0]['properties']] == ['z', 'a']


@pytest.mark.parametrize('parents', [('missing', None), ('b', 'a'), ('a', None)])
def test_invalid_parent_links_refuse_export_without_silent_flattening(db_session, parents):
    row = DataContractDb(id='invalid-c', name='Events', version='1.0.0', status='active')
    obj = SchemaObjectDb(id='invalid-o', name='events', logical_type='object')
    obj.properties = [
        SchemaPropertyDb(id='a', name='a', logical_type='object', parent_property_id=parents[0]),
        SchemaPropertyDb(id='b', name='b', logical_type='object', parent_property_id=parents[1]),
    ]
    row.schema_objects = [obj]
    # Legacy/malformed data may violate the same-object invariant or contain cycles.
    with pytest.raises(ValueError, match='Invalid schema property hierarchy'):
        _manager().build_odcs_from_db(row, db_session, for_export=True)


def test_a_parent_in_another_schema_object_refuses_export(db_session):
    row = DataContractDb(id='cross-c', name='Events', version='1.0.0', status='active')
    other = SchemaObjectDb(id='cross-other', name='other', logical_type='object')
    other.properties = [SchemaPropertyDb(id='outside', name='payload', logical_type='object')]
    obj = SchemaObjectDb(id='cross-o', name='events', logical_type='object')
    obj.properties = [SchemaPropertyDb(id='cross-child', name='kind', logical_type='string',
                                        parent_property_id='outside')]
    row.schema_objects = [other, obj]
    db_session.add(row)
    db_session.flush()
    # The FK permits this link; an ODCS schema object cannot contain it.
    with pytest.raises(ValueError, match='parent outside schema object'):
        _manager().build_odcs_from_db(row, db_session, for_export=True)


def _semantic_document():
    document = _document()
    def prop(name, iri, children=None):
        value = {'name': name, 'logicalType': 'object' if children else 'string',
                 'authoritativeDefinitions': [{'url': f'urn:test:{iri}', 'type': 'http://databricks.com/ontology/uc/semanticAssignment'}]}
        if children:
            value['properties'] = children
        return value
    document['schema'][0]['properties'] = [
        prop('id', 'root'), prop('payload', 'payload', [prop('id', 'nested'), prop('details', 'details', [prop('id', 'deep')])]),
        prop('payload.id', 'literal-dot'), prop('/property/events/payload/id', 'literal-marker'),
        prop('literal#/%2F', 'literal-separators'), prop('a/b#%.', 'parent-separators', [prop('id/#%.', 'child-separators')]),
    ]
    return document


def _semantic_assignments(properties, parent=()):
    result = {}
    for prop in properties:
        path = (*parent, prop['name'])
        result[path] = [d['url'] for d in prop.get('authoritativeDefinitions', []) if d['type'] == 'http://databricks.com/ontology/uc/semanticAssignment']
        result.update(_semantic_assignments(prop.get('properties', []), path))
    return result


def test_semantic_links_persist_distinct_paths_and_export_without_contamination(db_session):
    from src.db_models.semantic_links import EntitySemanticLinkDb
    document = _semantic_document()
    row = _stored(db_session, document)
    links = db_session.query(EntitySemanticLinkDb).filter_by(entity_type='data_contract_property').all()
    ids = {link.iri: link.entity_id for link in links if link.entity_id.startswith(row.id)}
    assert ids['urn:test:root'] == f'{row.id}#events#id'
    assert ids['urn:test:nested'] == f'{row.id}/property/events/payload/id'
    assert ids['urn:test:deep'] == f'{row.id}/property/events/payload/details/id'
    assert ids['urn:test:literal-dot'] == f'{row.id}#events#payload.id'
    assert ids['urn:test:literal-marker'] == f'{row.id}#events#/property/events/payload/id'
    assert ids['urn:test:literal-separators'] == f'{row.id}#events#literal#/%2F'
    assert ids['urn:test:child-separators'] == f'{row.id}/property/events/a%2Fb%23%25./id%2F%23%25.'
    assert len(set(ids.values())) == len(ids) == 10
    exported = _manager().build_odcs_from_db(row, db_session, for_export=True)
    assert _semantic_assignments(exported['schema'][0]['properties']) == _semantic_assignments(document['schema'][0]['properties'])


def test_generic_semantic_ingestion_walks_paths_and_preserves_literal_root_keys(db_session):
    from unittest.mock import patch
    from src.controller.semantic_links_manager import SemanticLinksManager
    from src.utils.semantic_helpers import process_all_semantic_links_from_odcs
    from src.db_models.semantic_links import EntitySemanticLinkDb
    manager = SemanticLinksManager(db_session)
    document = _semantic_document()
    document['schema'][0]['name'] = 'events#/%.'
    with patch.object(manager, '_add_to_graph'):
        assert process_all_semantic_links_from_odcs(manager, document['id'], document) == 10
    rows = db_session.query(EntitySemanticLinkDb).filter(EntitySemanticLinkDb.entity_id.startswith(document['id'])).all()
    by_iri = {row.iri: row.entity_id for row in rows}
    assert by_iri['urn:test:root'] == f"{document['id']}#events#/%.#id"
    assert by_iri['urn:test:nested'] == f"{document['id']}/property/events%23%2F%25./payload/id"
    assert len(set(by_iri.values())) == 10
