"""Downstream Use read from Unity Catalog lineage (system.access.table_lineage)."""
import uuid

import pytest

from src.common.uc_table_enrichment import SourceUnavailable
from src.controller.downstream_use import PLATFORM_REF_PROPERTY, UNRESOLVED_PROPERTY
from src.controller.downstream_use_lineage import (
    consumers_by_name, consumers_statement, refresh_downstream_use,
)
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.entity_relationships import EntityRelationshipDb

MV = 'main.sales.orders_mv'


class _Runner:
    def __init__(self, rows=None, error=None):
        self.rows_returned = rows or []
        self.error = error
        self.calls = []

    def rows(self, statement, parameters):
        self.calls.append((statement, parameters))
        if self.error:
            raise self.error
        return self.rows_returned


@pytest.fixture
def types(db_session):
    found = {}
    for name in ('Metric View', 'Dashboard'):
        row = db_session.query(AssetTypeDb).filter_by(name=name).first()
        if row is None:
            row = AssetTypeDb(name=name, category='data')
            db_session.add(row)
            db_session.flush()
        found[name] = row
    return found


def _asset(db, asset_type, location=None, properties=None, platform='databricks'):
    row = AssetDb(name=f'a-{uuid.uuid4().hex[:6]}', asset_type_id=asset_type.id,
                  location=location, properties=properties, platform=platform)
    db.add(row)
    db.flush()
    db.refresh(row)
    return row


def test_the_statement_asks_for_the_names_as_parameters():
    statement, params = consumers_statement([MV, 'main.sales.t'])

    assert params == {'n0': MV, 'n1': 'main.sales.t'}
    assert 'IN (:n0, :n1)' in statement
    assert 'entity_metadata.genie_space_id' in statement
    assert MV not in statement  # never inlined


def test_rows_become_one_consumer_each_per_name():
    found = consumers_by_name([
        {'read_name': MV, 'dashboard_id': 'd1', 'genie_space_id': None, 'notebook_id': None},
        {'read_name': MV, 'dashboard_id': 'd1', 'genie_space_id': None, 'notebook_id': None},
        {'read_name': MV, 'dashboard_id': None, 'genie_space_id': 'g1', 'notebook_id': ''},
    ])

    assert found == {MV: [{'kind': 'dashboard', 'id': 'd1'}, {'kind': 'genie_agent', 'id': 'g1'}]}


def test_a_refresh_links_known_consumers_and_counts_the_rest(db_session, types):
    view = _asset(db_session, types['Metric View'], MV.upper())
    dashboard = _asset(db_session, types['Dashboard'],
                       properties={PLATFORM_REF_PROPERTY: {'kind': 'dashboard', 'id': 'd1'}})
    runner = _Runner([
        {'read_name': MV, 'dashboard_id': 'd1'},
        {'read_name': MV, 'genie_space_id': 'g1'},
    ])

    assert refresh_downstream_use(db_session, runner, [view], 'u') == (1, 1)
    assert db_session.query(EntityRelationshipDb).filter_by(
        source_id=str(dashboard.id), target_id=str(view.id)).count() == 1
    assert view.properties[UNRESOLVED_PROPERTY]['count'] == 1


@pytest.mark.parametrize('error', [SourceUnavailable('no_grant'), RuntimeError('boom')])
def test_unreadable_lineage_keeps_what_was_stored(db_session, types, error):
    view = _asset(db_session, types['Metric View'], MV,
                  properties={UNRESOLVED_PROPERTY: {'count': 3, 'items': []}})

    assert refresh_downstream_use(db_session, _Runner(error=error), [view], 'u') is None
    assert view.properties[UNRESOLVED_PROPERTY]['count'] == 3


def test_nothing_is_asked_without_a_runner_or_for_other_platforms(db_session, types):
    other = _asset(db_session, types['Metric View'], MV, platform='snowflake')
    runner = _Runner()

    assert refresh_downstream_use(db_session, None, [other], 'u') is None
    assert refresh_downstream_use(db_session, runner, [other], 'u') is None
    assert runner.calls == []
