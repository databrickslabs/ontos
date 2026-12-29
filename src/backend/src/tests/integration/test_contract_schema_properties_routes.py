"""The schema editor loads root columns with nested children, then saves that tree."""
import uuid

import pytest
import yaml

from src.db_models.data_contracts import SchemaObjectDb, SchemaPropertyDb


@pytest.fixture
def nested_contract(client, db_session):
    response = client.post('/api/data-contracts', json={
        'name': f'Event Payload {uuid.uuid4().hex}', 'version': '1.0.0',
        'status': 'active', 'apiVersion': 'v3.1.0',
        'schema': [{'name': 'events', 'logicalType': 'object', 'properties': [
            {'name': 'payload', 'logicalType': 'object', 'properties': [
                {'name': 'kind', 'logicalType': 'string', 'required': True,
                 'customProperties': [{'property': 'tier', 'value': 'gold'}],
                 'quality': [{'type': 'library', 'metric': 'nullValues', 'mustBe': 0}]},
                {'name': 'details', 'logicalType': 'object', 'properties': [
                    {'name': 'kind', 'logicalType': 'string', 'physicalType': 'STRING'},
                ]},
            ]},
            {'name': 'event_id', 'logicalType': 'string'},
        ]}],
    })
    assert response.status_code == 200, response.text
    cid = response.json()['id']
    obj = db_session.query(SchemaObjectDb).filter_by(contract_id=cid).one()
    assert db_session.query(SchemaPropertyDb).filter_by(object_id=obj.id).count() == 5
    return cid, obj.id


def _properties(client, cid, **params):
    response = client.get(f'/api/data-contracts/{cid}/schemas/events/properties', params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _exported_schema(client, cid):
    response = client.get(f'/api/data-contracts/{cid}/odcs/export')
    assert response.status_code == 200, response.text
    return yaml.safe_load(response.text)['schema']


def test_editor_get_then_put_keeps_five_rows_across_repeated_saves(client, db_session, nested_contract):
    cid, object_id = nested_contract
    original = _exported_schema(client, cid)
    for _ in range(3):
        page = _properties(client, cid, limit=0)
        # Exercise the actual editor input before asserting the fixed response shape.
        response = client.put(f'/api/data-contracts/{cid}', json={
            'schema': [{'name': 'events', 'properties': page['items']}],
        })
        assert response.status_code == 200, response.text
        db_session.expire_all()
        obj = db_session.query(SchemaObjectDb).filter_by(contract_id=cid).one()
        assert db_session.query(SchemaPropertyDb).filter_by(object_id=obj.id).count() == 5
        assert _exported_schema(client, cid) == original
        assert page['total'] == 2
        assert [p['name'] for p in page['items']] == ['payload', 'event_id']
        assert page['items'][0]['properties'][0]['customProperties'] == {'tier': 'gold'}
        assert page['items'][0]['properties'][1]['properties'][0]['name'] == 'kind'


@pytest.mark.parametrize('skip,limit,names', [
    (0, 1, ['payload']), (1, 1, ['event_id']), (2, 1, []),
    (0, 50, ['payload', 'event_id']), (10, 0, ['payload', 'event_id']),
])
def test_pagination_counts_roots_and_keeps_each_subtree_together(client, nested_contract, skip, limit, names):
    cid, _ = nested_contract
    page = _properties(client, cid, skip=skip, limit=limit)
    assert page['total'] == 2
    assert (page['skip'], page['limit']) == (skip, limit)
    assert [p['name'] for p in page['items']] == names
    if names and names[0] == 'payload':
        children = page['items'][0]['properties']
        assert [p['name'] for p in children] == ['kind', 'details']
        assert children[1]['properties'][0]['name'] == 'kind'


def test_contract_and_schema_counts_match_root_pagination(client, nested_contract):
    cid, _ = nested_contract
    contract = client.get(f'/api/data-contracts/{cid}')
    assert contract.status_code == 200, contract.text
    assert contract.json()['schema'][0]['propertyCount'] == 2
    schemas = client.get(f'/api/data-contracts/{cid}/schemas')
    assert schemas.status_code == 200, schemas.text
    assert schemas.json()[0]['propertyCount'] == 2


def test_empty_schema_page_returns_no_rows(client, db_session, nested_contract):
    cid, _ = nested_contract
    db_session.add(SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name='empty'))
    db_session.commit()
    response = client.get(f'/api/data-contracts/{cid}/schemas/empty/properties')
    assert response.status_code == 200, response.text
    assert response.json() == {'items': [], 'total': 0, 'skip': 0, 'limit': 50}


def test_editor_semantic_paths_survive_repeat_save_and_clear_independently(client, db_session):
    from src.tests.unit.test_odcs_property_hierarchy import _semantic_document, _semantic_assignments
    from src.db_models.semantic_links import EntitySemanticLinkDb
    document = _semantic_document()
    response = client.post('/api/data-contracts', json=document)
    assert response.status_code == 200, response.text
    cid = response.json()['id']
    expected = _semantic_assignments(document['schema'][0]['properties'])
    for _ in range(2):
        page = _properties(client, cid, limit=0)
        assert _semantic_assignments(page['items']) == expected
        response = client.put(f'/api/data-contracts/{cid}', json={'schema': [{'name': 'events', 'properties': page['items']}]})
        assert response.status_code == 200, response.text
        assert _semantic_assignments(_exported_schema(client, cid)[0]['properties']) == expected
    page = _properties(client, cid, limit=0)
    page['items'][1]['properties'][0]['authoritativeDefinitions'] = []
    response = client.put(f'/api/data-contracts/{cid}', json={'schema': [{'name': 'events', 'properties': page['items']}]})
    assert response.status_code == 200, response.text
    expected[('payload', 'id')] = []
    assert _semantic_assignments(_exported_schema(client, cid)[0]['properties']) == expected
    assert _semantic_assignments(_properties(client, cid, limit=0)['items']) == expected
    rows = db_session.query(EntitySemanticLinkDb).filter(EntitySemanticLinkDb.entity_id.startswith(cid)).all()
    assert len(rows) == 9
    assert all(row.iri != 'urn:test:nested' for row in rows)
    response = client.put(f'/api/data-contracts/{cid}', json={'schema': [{'name': 'events', 'properties': _properties(client, cid, limit=0)['items']}]})
    assert response.status_code == 200, response.text
    assert _semantic_assignments(_exported_schema(client, cid)[0]['properties']) == expected


def test_encoded_nested_identity_survives_semantic_api_transport_and_literal_prefix(client):
    from urllib.parse import quote
    from src.utils.semantic_property_identity import property_entity_id, nested_property_prefix
    prefix = nested_property_prefix('c', 's#/%_')
    entity_id = property_entity_id('c', 's#/%_', ['a/b', 'id#%'])
    other_id = property_entity_id('c', 's#X%_', ['a/b', 'id#%'])
    for value in [entity_id, other_id]:
        response = client.post('/api/semantic-links/', json={
            'entity_id': value, 'entity_type': 'data_contract_property', 'iri': 'urn:test:Nested',
        })
        assert response.status_code == 200, response.text
    response = client.get('/api/semantic-links/entity-prefix', params={'entity_type': 'data_contract_property', 'entity_id_prefix': prefix})
    assert response.status_code == 200, response.text
    assert [row['entity_id'] for row in response.json()] == [entity_id]
    response = client.get('/api/semantic-links/entity', params={'entity_type': 'data_contract_property', 'entity_id': entity_id})
    assert response.status_code == 200, response.text
    assert [row['entity_id'] for row in response.json()] == [entity_id]


def test_schema_replacement_rolls_back_all_links_and_rows_if_nested_link_add_fails(client, db_session, monkeypatch):
    from copy import deepcopy
    from sqlalchemy.orm import Session
    from src.controller.semantic_links_manager import SemanticLinksManager
    from src.db_models.data_contracts import DataContractDb
    from src.db_models.semantic_links import EntitySemanticLinkDb

    semantic_type = 'http://databricks.com/ontology/uc/semanticAssignment'
    def definition(iri):
        return [{'url': iri, 'type': semantic_type}]
    name = f'Semantic rollback {uuid.uuid4().hex}'
    response = client.post('/api/data-contracts', json={
        'name': name, 'version': '1.0.0', 'status': 'active', 'apiVersion': 'v3.1.0',
        'schema': [{'name': 'events', 'description': 'Original schema', 'properties': [
            {'name': 'id', 'logicalType': 'string', 'description': 'Original root',
             'authoritativeDefinitions': definition('urn:test:old-root')},
            {'name': 'payload', 'logicalType': 'object', 'properties': [
                {'name': 'id', 'logicalType': 'string', 'description': 'Original child',
                 'authoritativeDefinitions': definition('urn:test:old-nested')},
            ]},
        ]}],
    })
    assert response.status_code == 200, response.text
    cid = response.json()['id']
    schema = _exported_schema(client, cid)
    # Commit the seed independently of the failing request's rollback, matching
    # an existing contract in production rather than an uncommitted fixture.
    db_session.commit()
    db_session.get_bind().commit()
    def snapshot():
        with Session(bind=db_session.get_bind()) as fresh:
            contract = fresh.get(DataContractDb, cid)
            objects = fresh.query(SchemaObjectDb).filter_by(contract_id=cid).all()
            object_ids = [obj.id for obj in objects]
            properties = fresh.query(SchemaPropertyDb).filter(SchemaPropertyDb.object_id.in_(object_ids)).all()
            links = fresh.query(EntitySemanticLinkDb).filter(EntitySemanticLinkDb.entity_id.startswith(cid)).all()
            return (contract.name,
                    sorted((obj.id, obj.name, obj.description) for obj in objects),
                    sorted((p.id, p.name, p.description, p.parent_property_id) for p in properties),
                    sorted((str(link.id), link.entity_id, link.iri) for link in links))
    before = snapshot()
    changed = deepcopy(schema)
    changed[0]['description'] = 'Changed schema'
    changed[0]['properties'][0]['description'] = 'Changed root'
    changed[0]['properties'][0]['authoritativeDefinitions'] = definition('urn:test:new-root')
    changed[0]['properties'][1]['properties'][0]['authoritativeDefinitions'] = definition('urn:test:new-nested')
    original_add = SemanticLinksManager.add
    written = []
    def add_or_fail(manager, payload, *args, **kwargs):
        if payload.iri == 'urn:test:new-nested':
            raise RuntimeError('Injected nested semantic write failure')
        result = original_add(manager, payload, *args, **kwargs)
        written.append(payload.iri)
        return result
    monkeypatch.setattr(SemanticLinksManager, 'add', add_or_fail)
    from unittest.mock import Mock
    add_graph, remove_graph = Mock(), Mock()
    monkeypatch.setattr(SemanticLinksManager, '_add_to_graph', add_graph)
    monkeypatch.setattr(SemanticLinksManager, '_remove_from_graph', remove_graph)
    response = client.put(f'/api/data-contracts/{cid}', json={'name': name + ' changed', 'schema': changed})
    assert 'urn:test:new-root' in written  # a real root write precedes the nested failure
    assert response.status_code == 500, response.text
    assert snapshot() == before  # fresh ORM session: exact original row/link IDs and values
    assert _exported_schema(client, cid) == schema
    add_graph.assert_not_called()
    remove_graph.assert_not_called()
