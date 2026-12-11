"""Downstream Use is linked from either side, whichever asset is imported second."""
import uuid

import pytest

from src.controller.downstream_use import (
    DOWNSTREAM_USE_RELATIONSHIP, PLATFORM_REF_PROPERTY, READS_PROPERTY, UNRESOLVED_PROPERTY,
    link_consumers_of, record_consumers, record_reads, resolve_imported_consumer,
)
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.entity_relationships import EntityRelationshipDb

MV = 'Main.Sales.Orders_MV'


@pytest.fixture
def types(db_session):
    found = {}
    for name in ('Metric View', 'Table', 'Dashboard', 'Column'):
        row = db_session.query(AssetTypeDb).filter_by(name=name).first()
        if row is None:
            row = AssetTypeDb(name=name, category='data')
            db_session.add(row)
            db_session.flush()
        found[name] = row
    return found


def _asset(db, asset_type, name, location=None, properties=None):
    row = AssetDb(name=f'{name}-{uuid.uuid4().hex[:6]}', asset_type_id=asset_type.id,
                  location=location, properties=properties, platform='databricks')
    db.add(row)
    db.flush()
    db.refresh(row)
    return row


def _links(db, consumer, source):
    return db.query(EntityRelationshipDb).filter_by(
        source_id=str(consumer.id), target_id=str(source.id),
        relationship_type=DOWNSTREAM_USE_RELATIONSHIP,
    ).all()


def test_a_consumer_imported_after_the_view_is_linked_to_it(db_session, types):
    view = _asset(db_session, types['Metric View'], 'mv', MV)
    dashboard = _asset(db_session, types['Dashboard'], 'dash')

    created = record_reads(db_session, dashboard, ['main.sales.orders_mv', 'main.other.t'], 'u')

    assert created == 1
    [rel] = _links(db_session, dashboard, view)
    assert (rel.source_type, rel.target_type) == ('Dashboard', 'MetricView')
    assert dashboard.properties[READS_PROPERTY] == ['main.other.t', 'main.sales.orders_mv']


def test_a_view_imported_after_the_consumer_is_linked_to_it(db_session, types):
    dashboard = _asset(db_session, types['Dashboard'], 'dash')
    record_reads(db_session, dashboard, [MV], 'u')
    view = _asset(db_session, types['Metric View'], 'mv', MV.lower())

    assert link_consumers_of(db_session, [view], 'u') == 1
    assert len(_links(db_session, dashboard, view)) == 1


def test_linking_again_creates_nothing(db_session, types):
    view = _asset(db_session, types['Metric View'], 'mv', MV)
    dashboard = _asset(db_session, types['Dashboard'], 'dash')
    record_reads(db_session, dashboard, [MV], 'u')

    assert record_reads(db_session, dashboard, [MV], 'u') == 0
    assert link_consumers_of(db_session, [view], 'u') == 0
    assert len(_links(db_session, dashboard, view)) == 1


def test_lineage_consumers_link_known_ones_and_count_the_rest(db_session, types):
    view = _asset(db_session, types['Metric View'], 'mv', MV)
    known = _asset(db_session, types['Dashboard'], 'dash',
                   properties={PLATFORM_REF_PROPERTY: {'kind': 'dashboard', 'id': 'd1'}})

    created, unresolved = record_consumers(db_session, view, [
        {'kind': 'dashboard', 'id': 'd1'},
        {'kind': 'dashboard', 'id': 'd2', 'name': 'Sell-out'},
        {'kind': 'genie_agent', 'id': 'g1'},
        {'kind': 'genie_agent', 'id': 'g1'},  # lineage repeats consumers
    ], 'u')

    assert (created, unresolved) == (1, 2)
    assert len(_links(db_session, known, view)) == 1
    stored = view.properties[UNRESOLVED_PROPERTY]
    assert stored['count'] == 2
    assert {(i['kind'], i['id']) for i in stored['items']} == {('dashboard', 'd2'), ('genie_agent', 'g1')}


def test_a_consumer_imported_later_leaves_the_unresolved_ones(db_session, types):
    view = _asset(db_session, types['Metric View'], 'mv', MV)
    record_consumers(db_session, view, [{'kind': 'dashboard', 'id': 'd2'}], 'u')
    dashboard = _asset(db_session, types['Dashboard'], 'dash',
                       properties={PLATFORM_REF_PROPERTY: {'kind': 'dashboard', 'id': 'd2'}})

    assert resolve_imported_consumer(db_session, dashboard, 'u') == 1
    assert len(_links(db_session, dashboard, view)) == 1
    assert UNRESOLVED_PROPERTY not in view.properties


def test_no_lineage_consumers_clear_the_unresolved_ones(db_session, types):
    view = _asset(db_session, types['Metric View'], 'mv', MV)
    record_consumers(db_session, view, [{'kind': 'dashboard', 'id': 'd2'}], 'u')

    assert record_consumers(db_session, view, [], 'u') == (0, 0)
    assert UNRESOLVED_PROPERTY not in view.properties


def test_only_tables_views_and_metric_views_are_read(db_session, types):
    column = _asset(db_session, types['Column'], 'col', MV)
    dashboard = _asset(db_session, types['Dashboard'], 'dash')

    assert record_reads(db_session, dashboard, [MV], 'u') == 0
    assert link_consumers_of(db_session, [column], 'u') == 0
