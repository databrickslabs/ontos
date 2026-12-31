"""The nested namespace cannot consume a literal legacy root name."""
from unittest.mock import patch
import pytest

from src.utils.semantic_property_identity import property_entity_id, property_identity_parts, parse_nested_property_id
from src.tools.read_access import owning_row
from src.controller.semantic_links_manager import SemanticLinksManager
from src.models.semantic_links import EntitySemanticLink


@pytest.mark.parametrize('name', ['id', 'payload.id', 'a/#%.', '/property/s/payload/id', '!()*\'ü'])
def test_root_keys_are_verbatim_and_nested_segments_roundtrip(name):
    root = property_entity_id('c', 's', [name])
    assert root == f'c#s#{name}'
    nested = property_entity_id('c', 's#/%', [name, 'id/#%.'])
    assert root != nested
    assert property_identity_parts(nested) == ('c', 's#/%', [name, 'id/#%.'])
    assert parse_nested_property_id(root) is None
    assert owning_row('data_contract_property', nested) == ('data-contract', 'c')


@pytest.mark.parametrize('value', ['c/property/s/id', 'c/property/s/a/%ZZ', 'c/property/s/a/%FF', 'c/property/s/a/%2f'])
def test_malformed_nested_identity_does_not_decode(value):
    assert parse_nested_property_id(value) is None


def test_empty_path_refuses_identity():
    with pytest.raises(ValueError):
        property_entity_id('c', 's', [])


def test_concept_links_nest_under_exact_parent_else_schema():
    def link(entity_id, kind='data_contract_property'):
        return EntitySemanticLink(id=entity_id, entity_id=entity_id, entity_type=kind, iri='urn:test:concept')
    schema = link('c#s', 'data_contract_schema')
    parent = link('c#s#payload')
    child = link(property_entity_id('c', 's', ['payload', 'id']))
    manager = SemanticLinksManager(None)
    manager._compute_nesting_for_links([schema, parent, child])
    assert child.parent_entity_id == parent.entity_id
    child.parent_entity_id = None
    manager._compute_nesting_for_links([schema, child])
    assert child.parent_entity_id == schema.entity_id


def test_term_mapping_resolves_nested_target_without_reusing_root(db_session):
    from src.tests.unit.test_odcs_property_hierarchy import _stored, _semantic_document
    from src.controller.term_mapping.adapters.contract_adapter import ContractAdapter
    from src.models.term_mappings import RunTargetFilter
    row = _stored(db_session, _semantic_document())
    adapter = ContractAdapter()
    root = adapter.get_target(db_session, f'{row.id}#events#id')
    nested_id = property_entity_id(row.id, 'events', ['payload', 'id'])
    nested = adapter.get_target(db_session, nested_id)
    assert root.entity_id != nested.entity_id == nested_id
    assert root.name == nested.name == 'id'
    targets = list(adapter.list_targets(db_session, RunTargetFilter(contract_ids=[row.id])))
    assert nested_id in {target.entity_id for target in targets}
