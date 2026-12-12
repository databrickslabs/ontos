"""Column tags of UC tables in compliance rules (#1696).

``system.information_schema.column_tags`` is read in one statement per catalog,
like the table tags; each entry of ``columns`` gets its ``tags``, and rules
count them with ``COLUMNS_WITHOUT_TAG_COUNT('<key>')`` and
``TAGGED_COLUMN_COUNT('<key>')``.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from databricks.sdk.service.catalog import ColumnInfo, TableInfo, TableType

from src.common import uc_table_enrichment as enr
from src.common.compliance_dsl import Evaluator, parse_rule
from src.common.compliance_entities import TableEnrichment, UnityCatalogLoader
from src.common.uc_table_enrichment import (
    COLUMN_TAGS, LINEAGE, TAGS, SourceUnavailable, enrich_catalog_tables, fields_read,
    groups_for_fields,
)
from src.controller.compliance_manager import ComplianceManager
from src.db_models.compliance import CompliancePolicyDb, ComplianceResultDb


def _table(name, columns=('id', 'email'), schema='sales', catalog='main'):
    return TableInfo(
        name=name, full_name=f'{catalog}.{schema}.{name}', catalog_name=catalog,
        schema_name=schema, table_type=TableType.MANAGED,
        columns=[ColumnInfo(name=c, comment='documented') for c in columns],
    )


def _ws(tables_by_schema, catalogs=('main',)):
    ws = MagicMock()
    ws.catalogs.list.return_value = [SimpleNamespace(name=c) for c in catalogs]
    ws.schemas.list.side_effect = lambda catalog_name: [
        SimpleNamespace(name=s) for (c, s) in tables_by_schema if c == catalog_name
    ]
    ws.tables.list.side_effect = lambda catalog_name, schema_name: list(
        tables_by_schema.get((catalog_name, schema_name), [])
    )
    return ws


class FakeRunner:
    """SqlRunner with canned rows per source; records each statement."""

    def __init__(self, column_tag_rows=(), tag_rows=(), fail=None):
        self.rows_by_source = {COLUMN_TAGS: list(column_tag_rows), TAGS: list(tag_rows)}
        self.fail = fail or {}
        self.calls = []

    def rows(self, statement, parameters):
        if enr.COLUMN_TAGS_SOURCE in statement:
            source = COLUMN_TAGS
        elif enr.LINEAGE_SOURCE in statement:
            source = LINEAGE
        else:
            source = TAGS
        self.calls.append((source, statement, dict(parameters)))
        if source in self.fail:
            raise SourceUnavailable(self.fail[source])
        return self.rows_by_source.get(source, [])


def _column_tag(table, column, tag, value='', schema='sales'):
    return {'schema_name': schema, 'table_name': table, 'column_name': column,
            'tag_name': tag, 'tag_value': value}


def _assert(rule, entity):
    return Evaluator(entity).evaluate(parse_rule(rule)['assert_clause'])


# --- the rule's fields ---------------------------------------------------------

@pytest.mark.parametrize('rule, groups', [
    ("MATCH (t:table) ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0",
     {COLUMN_TAGS}),
    ("MATCH (t:table) ASSERT TAGGED_COLUMN_COUNT('pii') > 0", {COLUMN_TAGS}),
    ("MATCH (t:table) WHERE TAGGED_COLUMN_COUNT('pii') > 0 ASSERT HAS_TAG('owner')",
     {COLUMN_TAGS, TAGS}),
    ("MATCH (t:table) ASSERT HAS_TAG('data_classification')", {TAGS}),
    ("MATCH (t:table) ASSERT t.column_count > 0", set()),
])
def test_column_tags_are_loaded_only_for_rules_that_count_them(rule, groups):
    parsed = parse_rule(rule)

    assert groups_for_fields(fields_read(parsed['where_clause'], parsed['assert_clause'])) == groups


def test_the_functions_take_one_tag_key_as_a_string():
    loaded = {'columns': [], 'column_tags': {}}
    with pytest.raises(ValueError, match='expects 1 argument'):
        _assert("MATCH (t:table) ASSERT TAGGED_COLUMN_COUNT() = 0", loaded)
    with pytest.raises(ValueError, match='as a string'):
        _assert("MATCH (t:table) ASSERT TAGGED_COLUMN_COUNT(['pii']) = 0", loaded)


# --- statement and rows ---------------------------------------------------------

def test_column_tags_statement_is_scoped_by_catalog_and_schemas():
    statement, params = enr.column_tags_statement('Main', {'sales', 'Ops'})

    assert f'FROM {enr.COLUMN_TAGS_SOURCE} ' in statement
    assert 'column_name' in statement
    assert 'lower(catalog_name) = :catalog AND lower(schema_name) IN (:s0, :s1)' in statement
    assert params == {'catalog': 'main', 's0': 'ops', 's1': 'sales'}


def test_rows_give_each_column_its_tags_matched_without_case():
    entities = [enr.table_entity(_table('Orders', columns=('id', 'Email', 'phone'))),
                enr.table_entity(_table('untagged', columns=('id',)))]

    enr.apply_column_tag_rows(entities, [
        _column_tag('ORDERS', 'email', 'pii'),  # key-only tag: '' in UC
        _column_tag('orders', 'EMAIL', 'data_classification', 'confidential'),
        _column_tag('orders', 'id', 'data_classification', 'internal'),
        _column_tag('orders', 'dropped_column', 'pii'),
        _column_tag('other_table', 'id', 'pii'),
    ])

    orders, untagged = entities
    assert [c['tags'] for c in orders['columns']] == [
        {'data_classification': 'internal'},
        {'pii': True, 'data_classification': 'confidential'},
        {},
    ]
    assert untagged['columns'][0]['tags'] == {}
    assert orders['column_tags'] == {
        'id': {'data_classification': 'internal'},
        'Email': {'pii': True, 'data_classification': 'confidential'},
        'phone': {},
    }
    assert _assert("MATCH (t:table) ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification')",
                   orders) == 1
    assert _assert("MATCH (t:table) ASSERT TAGGED_COLUMN_COUNT('pii')", orders) == 1
    assert _assert("MATCH (t:table) ASSERT TAGGED_COLUMN_COUNT('pii')", untagged) == 0


def test_a_table_without_columns_counts_zero():
    [entity] = [enr.table_entity(_table('empty', columns=()))]
    enr.apply_column_tag_rows([entity], [])

    assert _assert("MATCH (t:table) ASSERT COLUMNS_WITHOUT_TAG_COUNT('x') = 0", entity) is True


@pytest.mark.parametrize('rule', [
    "MATCH (t:table) ASSERT COLUMNS_WITHOUT_TAG_COUNT('pii') = 0",
    "MATCH (t:table) ASSERT TAGGED_COLUMN_COUNT('pii') != 0",
    "MATCH (t:table) ASSERT NOT (TAGGED_COLUMN_COUNT('pii') > 0)",
])
@pytest.mark.parametrize('entity', [
    enr.table_entity(_table('orders')),  # listed without the column tags, as in a maturity gate
    enr.table_entity(_table('empty', columns=())),
    {'type': 'data_product', 'name': 'p'},
], ids=['table', 'table without columns', 'other entity'])
def test_column_tags_that_were_not_read_are_an_error_whatever_the_operator(rule, entity):
    with pytest.raises(ValueError, match="column tags of a Unity Catalog table"):
        _assert(rule, entity)


# --- loading ---------------------------------------------------------------------------

def test_loader_reads_the_column_tags_once_per_catalog():
    ws = _ws({
        ('main', 'sales'): [_table('orders'), _table('customers')],
        ('main', 'ops'): [_table('jobs', schema='ops')],
        ('lake', 'bronze'): [_table('events', schema='bronze', catalog='lake')],
    }, catalogs=('main', 'lake'))
    runner = FakeRunner(column_tag_rows=[_column_tag('orders', 'email', 'pii')])
    loader = UnityCatalogLoader(ws, TableEnrichment(groups={COLUMN_TAGS}, runner=runner))

    entities = {e['name']: e for e in loader.load_entities(['table'])}

    assert [(source, params['catalog']) for source, _, params in runner.calls] == [
        (COLUMN_TAGS, 'main'), (COLUMN_TAGS, 'lake'),
    ]
    assert runner.calls[0][2] == {'catalog': 'main', 's0': 'ops', 's1': 'sales'}
    assert entities['orders']['columns'][1]['tags'] == {'pii': True}
    assert 'tags' not in entities['orders']  # table tags aren't read for this rule


def test_no_warehouse_marks_the_column_tags_unavailable():
    entities = [enr.table_entity(_table('orders'))]

    enrich_catalog_tables('main', entities, {COLUMN_TAGS}, runner=None)

    assert entities[0][enr.UNAVAILABLE_KEY] == {
        'column_tags': {'source': enr.COLUMN_TAGS_SOURCE, 'reason': 'no_warehouse'},
    }
    assert 'tags' not in entities[0]['columns'][0]


def test_a_failed_column_tags_statement_leaves_the_table_tags():
    entities = [enr.table_entity(_table('orders'))]
    runner = FakeRunner(
        tag_rows=[{'schema_name': 'sales', 'table_name': 'orders', 'tag_name': 'gold',
                   'tag_value': ''}],
        fail={COLUMN_TAGS: 'no_access'},
    )

    enrich_catalog_tables('main', entities, {TAGS, COLUMN_TAGS}, runner)

    [entity] = entities
    assert entity['tags'] == {'gold': True}
    assert entity[enr.UNAVAILABLE_KEY] == {
        'column_tags': {'source': enr.COLUMN_TAGS_SOURCE, 'reason': 'no_access'},
    }


def test_other_uc_objects_report_column_tags_as_not_loaded():
    ws = _ws({('main', 'sales'): []})

    [catalog] = UnityCatalogLoader(ws).load_entities(['catalog'])

    assert catalog[enr.UNAVAILABLE_KEY]['column_tags'] == {
        'source': enr.NOT_LOADED_SOURCE, 'reason': enr.REASON_NOT_LOADED,
    }


# --- policy runs ------------------------------------------------------------------------

def _run(db_session, rule, ws, runner=None, warehouse_id='wh-1'):
    policy = CompliancePolicyDb(id=str(uuid.uuid4()), name='p', is_active=True, rule=rule)
    db_session.add(policy)
    db_session.flush()
    settings = SimpleNamespace(DATABRICKS_WAREHOUSE_ID=warehouse_id)
    with patch('src.common.workspace_client.get_workspace_client', return_value=ws), \
            patch('src.common.config.get_settings', return_value=settings), \
            patch('src.controller.compliance_manager.WarehouseSqlRunner', return_value=runner):
        run = ComplianceManager().run_policy_inline(db_session, policy=policy)
    results = db_session.query(ComplianceResultDb).filter_by(run_id=run.id).all()
    return run, {r.object_name: r for r in results}


CLASSIFIED = "MATCH (t:table) ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0"


def test_policy_run_fails_a_table_with_an_unclassified_column(db_session):
    ws = _ws({('main', 'sales'): [_table('orders'), _table('customers')]})
    runner = FakeRunner(column_tag_rows=[
        _column_tag('orders', 'id', 'data_classification', 'internal'),
        _column_tag('orders', 'email', 'data_classification', 'confidential'),
        _column_tag('customers', 'id', 'data_classification', 'internal'),
    ])

    run, results = _run(db_session, CLASSIFIED, ws, runner)

    assert run.status == 'succeeded' and run.warning_code is None
    assert {n: r.passed for n, r in results.items()} == {'orders': True, 'customers': False}
    assert [source for source, _, _ in runner.calls] == [COLUMN_TAGS]


def test_policy_run_without_warehouse_does_not_evaluate_the_tables(db_session):
    ws = _ws({('main', 'sales'): [_table('orders')]})

    run, results = _run(db_session, CLASSIFIED, ws, warehouse_id='')

    assert (run.success_count, run.failure_count, run.score) == (0, 0, None)
    assert run.warning_code == 'rule_fields_unavailable'
    assert json.loads(results['orders'].details_json) == {
        'code': 'rule_field_unavailable',
        'params': {'fields': 'column_tags', 'sources': enr.COLUMN_TAGS_SOURCE,
                   'reason': 'no_warehouse'},
    }


def test_policy_run_with_column_tags_denied_does_not_evaluate_the_tables(db_session):
    ws = _ws({('main', 'sales'): [_table('orders')]})
    runner = FakeRunner(fail={COLUMN_TAGS: 'no_access'})

    run, results = _run(
        db_session, "MATCH (t:table) ASSERT TAGGED_COLUMN_COUNT('pii') = 0", ws, runner,
    )

    assert run.failure_count == 0
    assert json.loads(results['orders'].details_json)['params']['reason'] == 'no_access'
