"""A product's dataset views don't carry a metric view's stored definition (#1263).

``properties['metric_view']`` holds the view's parsed spec, which only users who
can read the view in Unity Catalog may see. A product reader gets the product's
datasets and their tables, views and columns, so those leave the key out.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.controller import data_products_manager as module
from src.controller.data_products_manager import DataProductsManager

SPEC = {'metric_view': {'spec': {'measures': [{'name': 'revenue', 'expr': 'SUM(amount)'}]}},
        'owner': 'sales'}


def _asset(asset_id, name):
    return SimpleNamespace(
        id=asset_id, name=name, description=None, status='active', location=f'main.s.{name}',
        properties=dict(SPEC), tags=[], created_at=None,
    )


def _rel(rel_id, target_id, relationship_type, target_type='Asset'):
    return SimpleNamespace(
        id=rel_id, target_id=target_id, target_type=target_type,
        relationship_type=relationship_type,
    )


@pytest.fixture
def manager(monkeypatch):
    assets = {'ds': _asset('ds', 'dataset'), 'mv': _asset('mv', 'orders_mv'),
              'col': _asset('col', 'region')}
    rels = {
        ('DataProduct', 'p1'): [_rel('r1', 'ds', 'hasDataset')],
        ('Dataset', 'ds'): [_rel('r2', 'mv', 'hasView')],
        ('Asset', 'mv'): [_rel('r3', 'col', 'hasColumn')],
    }

    def query_filtered(session, source_type, source_id, relationship_type=None):
        found = rels.get((source_type, source_id), [])
        return [r for r in found if relationship_type in (None, r.relationship_type)]

    monkeypatch.setattr(module.entity_relationship_repo, 'query_filtered', query_filtered)
    monkeypatch.setattr(module.asset_repo, 'get', lambda session, asset_id: assets.get(asset_id))
    mgr = DataProductsManager.__new__(DataProductsManager)
    mgr._db = MagicMock()
    mgr.get_product = MagicMock(return_value=SimpleNamespace(id='p1', name='Orders'))
    return mgr


def test_product_datasets_leave_out_the_metric_view_spec(manager):
    datasets = manager.get_product_datasets('p1')

    assert datasets[0]['properties'] == {'owner': 'sales'}


def test_product_hierarchy_leaves_out_the_metric_view_spec(manager):
    hierarchy = manager.get_product_hierarchy('p1')

    dataset = hierarchy['datasets'][0]
    view = dataset['views'][0]
    assert dataset['properties'] == {'owner': 'sales'}
    assert view['properties'] == {'owner': 'sales'}
    assert view['columns'][0]['properties'] == {'owner': 'sales'}


def test_product_datasets_read_their_tags_in_one_query(manager, monkeypatch):
    calls = []

    def batch(session, entity_ids, entity_type):
        calls.append((list(entity_ids), entity_type))
        return {'ds': [SimpleNamespace(tag_name='pii')]}

    def one_by_one(*_a, **_k):
        raise AssertionError('tags read per dataset')

    monkeypatch.setattr(module.entity_tag_repo, 'get_assigned_tags_for_entities', batch)
    monkeypatch.setattr(module.entity_tag_repo, 'get_assigned_tags_for_entity', one_by_one)

    datasets = manager.get_product_datasets('p1')

    assert calls == [(['ds'], 'asset')]
    assert datasets[0]['tags'] == ['pii']


def test_product_dataset_tags_keep_namespace_and_value(manager, monkeypatch):
    """Same-named tags of two namespaces stay apart, and a value is kept."""
    tags = [
        SimpleNamespace(tag_name='pii', namespace_name='default', fully_qualified_name='default/pii',
                        assigned_value=None),
        SimpleNamespace(tag_name='pii', namespace_name='governance', fully_qualified_name='governance/pii',
                        assigned_value=None),
        SimpleNamespace(tag_name='tier', namespace_name='default', fully_qualified_name='default/tier',
                        assigned_value='gold'),
    ]
    monkeypatch.setattr(module.entity_tag_repo, 'get_assigned_tags_for_entities',
                        lambda session, entity_ids, entity_type: {'ds': tags})

    datasets = manager.get_product_datasets('p1')

    assert datasets[0]['tags'] == ['pii', 'governance/pii', 'tier=gold']
