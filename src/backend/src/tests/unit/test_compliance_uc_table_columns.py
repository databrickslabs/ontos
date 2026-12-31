"""Column fields on Unity Catalog table/view entities for compliance rules (#1315)."""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from databricks.sdk.service.catalog import (
    ColumnInfo, ColumnTypeName, ForeignKeyConstraint, PrimaryKeyConstraint, TableConstraint,
    TableInfo, TableType,
)

from src.common.compliance_dsl import Evaluator, parse_rule
from src.common.compliance_entities import UnityCatalogLoader
from src.common.uc_table_columns import KEY_FIELDS, table_column_fields
from src.common.uc_table_enrichment import (
    SourceUnavailable, enrich_tables, key_columns_statement, unavailable_fields_read,
)
from src.controller.compliance_manager import ComplianceManager
from src.db_models.compliance import CompliancePolicyDb, ComplianceResultDb


def _col(name, comment=None, partition_index=None, type_text='string'):
    return ColumnInfo(
        name=name, comment=comment, partition_index=partition_index, type_text=type_text,
    )


def _table(name, columns, table_type=TableType.MANAGED):
    return TableInfo(
        name=name, full_name=f'main.sales.{name}', catalog_name='main', schema_name='sales',
        table_type=table_type, columns=columns,
    )


def _ws(tables):
    ws = MagicMock()
    ws.catalogs.list.return_value = [SimpleNamespace(name='main')]
    ws.schemas.list.return_value = [SimpleNamespace(name='sales')]
    ws.tables.list.return_value = tables
    return ws


def _assert(rule, entity):
    return bool(Evaluator(entity).evaluate(parse_rule(rule)['assert_clause']))


# --- helper ------------------------------------------------------------------

@pytest.mark.parametrize('columns', [None, []])
def test_no_columns_gives_zero_counts_and_no_ratio(columns):
    fields = table_column_fields(_table('empty', columns))

    assert fields == {
        'columns': [],
        'column_count': 0,
        'columns_without_comment_count': 0,
        'column_comment_ratio': None,
        'partition_column_count': 0,
        'partition_columns_without_comment_count': 0,
        'primary_key_columns': [],
        'foreign_key_columns': [],
        'primary_key_columns_without_comment_count': 0,
        'foreign_key_columns_without_comment_count': 0,
    }


def test_partial_comments_and_whitespace_comment_counts_as_missing():
    fields = table_column_fields(_table('orders', [
        _col('id', 'Order id'),
        _col('amount', '   '),
        _col('note'),
        _col('status', 'Order status'),
    ]))

    assert fields['column_count'] == 4
    assert fields['columns_without_comment_count'] == 2
    assert fields['column_comment_ratio'] == 0.5


def test_columns_list_shape_without_tags_key():
    fields = table_column_fields(_table('orders', [
        _col('id', 'Order id', type_text='bigint'),
        ColumnInfo(name='raw', type_name=ColumnTypeName.BINARY),
    ]))

    assert fields['columns'] == [
        {'name': 'id', 'type': 'bigint', 'comment': 'Order id', 'is_partition_key': False},
        {'name': 'raw', 'type': 'BINARY', 'comment': None, 'is_partition_key': False},
    ]


def test_partition_columns():
    fields = table_column_fields(_table('events', [
        _col('event_date', 'Event day', partition_index=0),
        _col('region', ' ', partition_index=1),
        _col('payload'),
    ]))

    assert [c['is_partition_key'] for c in fields['columns']] == [True, True, False]
    assert fields['partition_column_count'] == 2
    assert fields['partition_columns_without_comment_count'] == 1
    assert fields['columns_without_comment_count'] == 2


def _constraints(primary=(), foreign=()):
    found = []
    if primary:
        found.append(TableConstraint(
            primary_key_constraint=PrimaryKeyConstraint(name='pk', child_columns=list(primary))))
    for i, cols in enumerate(foreign):
        found.append(TableConstraint(foreign_key_constraint=ForeignKeyConstraint(
            name=f'fk{i}', child_columns=list(cols), parent_table='main.sales.parent',
            parent_columns=list(cols))))
    return found


def test_key_columns_and_their_missing_comments():
    table = _table('orders', [
        _col('id', 'Order id'), _col('customer_id'), _col('region_id', ' '), _col('note'),
    ])
    table.table_constraints = _constraints(
        primary=['id'], foreign=[['customer_id'], ['customer_id', 'region_id']])

    fields = table_column_fields(table)

    assert fields['primary_key_columns'] == ['id']
    assert fields['foreign_key_columns'] == ['customer_id', 'region_id']
    assert fields['primary_key_columns_without_comment_count'] == 0
    assert fields['foreign_key_columns_without_comment_count'] == 2


def test_no_constraints_gives_empty_key_fields():
    fields = table_column_fields(_table('orders', [_col('id')]))

    assert fields['primary_key_columns'] == []
    assert fields['foreign_key_columns'] == []
    assert fields['primary_key_columns_without_comment_count'] == 0
    assert fields['foreign_key_columns_without_comment_count'] == 0


def test_rule_on_key_columns():
    table = _table('orders', [_col('id'), _col('amount', 'x')])
    table.table_constraints = _constraints(primary=['id'])
    rule = "MATCH (t:table) ASSERT t.primary_key_columns_without_comment_count = 0"

    entity = {'type': 'table', **table_column_fields(table)}

    assert _assert(rule, entity) is False


def test_accepts_any_table_like_object():
    table = SimpleNamespace(columns=[SimpleNamespace(name='a', comment='x', partition_index=0)])

    fields = table_column_fields(table)

    assert fields['columns'] == [
        {'name': 'a', 'type': None, 'comment': 'x', 'is_partition_key': True},
    ]
    assert fields['column_comment_ratio'] == 1.0


# --- loader ------------------------------------------------------------------

def test_loader_adds_column_fields_to_tables_and_views():
    ws = _ws([
        _table('orders', [_col('id', 'Order id'), _col('note')]),
        _table('v_orders', [_col('id', 'Order id')], table_type=TableType.VIEW),
        _table('mv_orders', [_col('id')], table_type=TableType.MATERIALIZED_VIEW),
    ])

    entities = list(UnityCatalogLoader(ws).load_entities(['table', 'view']))

    by_name = {e['name']: e for e in entities}
    assert by_name['orders']['type'] == 'table'
    assert by_name['orders']['column_count'] == 2
    assert by_name['orders']['column_comment_ratio'] == 0.5
    assert by_name['v_orders']['type'] == 'view'
    assert by_name['v_orders']['columns_without_comment_count'] == 0
    assert by_name['mv_orders']['type'] == 'view'
    assert by_name['mv_orders']['columns_without_comment_count'] == 1
    # tables.list has no constraints: key fields come from the information schema, never as []
    assert not set(KEY_FIELDS) & set(by_name['orders'])
    assert all('tags' not in c for e in entities for c in e['columns'])


# --- rules through the DSL evaluator ------------------------------------------

def test_rules_on_column_fields():
    [documented, partial, empty] = UnityCatalogLoader(_ws([
        _table('documented', [_col('id', 'Id'), _col('day', 'Day', partition_index=0)]),
        _table('partial', [_col('id', 'Id'), _col('day', '', partition_index=0)]),
        _table('empty', None),
    ])).load_entities(['table'])

    no_gaps = "MATCH (t:table) ASSERT t.columns_without_comment_count = 0"
    ratio = "MATCH (t:table) ASSERT t.column_comment_ratio >= 0.8"
    partitions = "MATCH (t:table) ASSERT t.partition_columns_without_comment_count = 0"
    guarded = "MATCH (t:table) ASSERT t.column_count = 0 OR t.column_comment_ratio >= 0.8"

    assert [_assert(no_gaps, e) for e in (documented, partial)] == [True, False]
    assert [_assert(ratio, e) for e in (documented, partial, empty)] == [True, False, False]
    assert [_assert(partitions, e) for e in (documented, partial)] == [True, False]
    assert _assert(guarded, empty) is True


def test_guide_example_rule_parses_and_evaluates():
    rule = (
        "MATCH (t:table)\n"
        "WHERE t.catalog = 'production'\n"
        "ASSERT\n"
        "  t.column_comment_ratio >= 0.8 AND\n"
        "  t.partition_columns_without_comment_count = 0\n"
        "ON_FAIL FAIL 'Comment at least 80% of the columns and every partition column'"
    )
    parsed = parse_rule(rule)
    [good, bad] = UnityCatalogLoader(_ws([
        # 5 of 6 columns commented (0.83), the partition column included
        _table('good', [_col('day', 'Day', partition_index=0)]
               + [_col(f'c{i}', 'x') for i in range(4)] + [_col('c4')]),
        _table('bad', [_col('day', partition_index=0), _col('id', 'Id')]),
    ])).load_entities(['table'])

    assert parsed['on_fail_actions']
    assert [Evaluator(e).evaluate(parsed['assert_clause']) for e in (good, bad)] == [True, False]


def test_policy_run_scores_tables_by_column_comments(db_session):
    policy = CompliancePolicyDb(
        id=str(uuid.uuid4()), name='Columns documented', is_active=True,
        rule="MATCH (t:table)\nASSERT t.column_comment_ratio >= 0.8",
    )
    db_session.add(policy)
    db_session.flush()
    ws = _ws([
        _table('documented', [_col('id', 'Id'), _col('amount', 'Amount')]),
        _table('undocumented', [_col('id'), _col('amount', '  ')]),
    ])

    with patch('src.common.workspace_client.get_workspace_client', return_value=ws):
        run = ComplianceManager().run_policy_inline(db_session, policy=policy)

    results = db_session.query(ComplianceResultDb).filter_by(run_id=run.id).all()
    assert {r.object_name: r.passed for r in results} == {
        'documented': True, 'undocumented': False,
    }


# --- key columns: tables.list has no table_constraints, the information schema does ----

PK_RULE = "MATCH (t:table) ASSERT t.primary_key_columns_without_comment_count = 0"


def _listed(table):
    """The table as ``tables.list`` returns it: columns, no constraints."""
    return TableInfo(
        name=table.name, full_name=table.full_name, catalog_name='main', schema_name='sales',
        table_type=table.table_type, columns=table.columns,
    )


def _entities(*tables):
    return list(UnityCatalogLoader(_ws([_listed(t) for t in tables])).load_entities(['table']))


def _ws_with_get(by_name):
    ws = MagicMock()
    ws.tables.get.side_effect = lambda full_name: by_name[full_name.split('.')[-1]]
    return ws


def test_a_listed_table_has_no_key_fields_instead_of_empty_ones():
    [entity] = _entities(_table('orders', [_col('id')]))

    assert not set(KEY_FIELDS) & set(entity)


class KeyRunner:
    """SqlRunner answering the key columns statement with canned rows; records it."""

    def __init__(self, rows=(), fail=None):
        self._rows, self.fail, self.calls = list(rows), fail, []

    def rows(self, statement, parameters):
        self.calls.append((statement, dict(parameters)))
        if self.fail:
            raise SourceUnavailable(self.fail)
        return self._rows


def _key(table, column, kind='PRIMARY KEY', constraint='c1', position=1, schema='sales'):
    return {
        'schema_name': schema, 'table_name': table, 'constraint_type': kind,
        'constraint_name': constraint, 'column_name': column, 'ordinal_position': position,
    }


def _listed_no_keys(table, schema='sales'):
    """The row the statement gives a table the information schema lists with no key."""
    return {
        'schema_name': schema, 'table_name': table, 'constraint_type': None,
        'constraint_name': None, 'column_name': None, 'ordinal_position': None,
    }


def test_key_fields_come_from_the_information_schema():
    entities = _entities(
        _table('undocumented', [_col('id')]), _table('documented', [_col('id', 'Id')]),
        _table('keyless', [_col('id')]),
    )
    runner = KeyRunner([
        _key('undocumented', 'id'), _key('documented', 'ID'), _listed_no_keys('keyless'),
    ])

    enrich_tables(entities, {'keys'}, runner)

    by_name = {e['name']: e for e in entities}
    assert [_assert(PK_RULE, by_name[n]) for n in ('undocumented', 'documented', 'keyless')] == [
        False, True, True,
    ]
    assert by_name['undocumented']['primary_key_columns'] == ['id']
    assert not unavailable_fields_read(by_name['undocumented'], KEY_FIELDS)
    assert len(runner.calls) == 1  # one statement for the catalog, not one per table
    statement, params = runner.calls[0]
    assert 'key_column_usage' in statement and 'table_constraints' in statement
    assert 'ORDER BY' in statement and params['catalog'] == 'main'


def test_a_listed_table_with_no_keys_has_empty_lists_and_zero():
    """The statement left-joins the keys to the tables the information schema lists,
    so a listed table with no key has a row with null key columns: no keys, not unavailable."""
    [entity] = _entities(_table('keyless', [_col('id')]))

    enrich_tables([entity], {'keys'}, KeyRunner([_listed_no_keys('keyless')]))

    assert entity['primary_key_columns'] == [] and entity['foreign_key_columns'] == []
    assert entity['primary_key_columns_without_comment_count'] == 0
    assert entity['foreign_key_columns_without_comment_count'] == 0
    assert not unavailable_fields_read(entity, KEY_FIELDS)
    assert _assert(PK_RULE, entity) is True


def test_a_table_in_scope_missing_from_the_information_schema_is_not_evaluated():
    """No row at all means the caller can't see the table there (no privilege, or a
    foreign or shared table tables.list returns): it is not a table with no keys."""
    entities = _entities(
        _table('listed', [_col('id')]), _table('hidden', [_col('id')]),
    )

    enrich_tables(entities, {'keys'}, KeyRunner([_listed_no_keys('listed')]))

    by_name = {e['name']: e for e in entities}
    assert by_name['listed']['primary_key_columns'] == []
    assert not unavailable_fields_read(by_name['listed'], KEY_FIELDS)
    hidden = by_name['hidden']
    assert not set(KEY_FIELDS) & set(hidden)
    missing = unavailable_fields_read(hidden, KEY_FIELDS)
    assert set(missing) == set(KEY_FIELDS)
    assert {m['reason'] for m in missing.values()} == {'table_not_in_information_schema'}


def test_a_catalog_with_no_listed_tables_marks_every_table_not_evaluated():
    """An empty statement result is the same as a table not listed, not a catalog of
    tables with no keys."""
    entities = _entities(_table('orders', [_col('id')]), _table('items', [_col('id')]))

    enrich_tables(entities, {'keys'}, KeyRunner([]))

    for entity in entities:
        missing = unavailable_fields_read(entity, ['primary_key_columns_without_comment_count'])
        assert missing['primary_key_columns_without_comment_count']['reason'] == (
            'table_not_in_information_schema')


def test_the_key_statement_reads_the_listed_tables_with_a_left_join():
    statement, params = key_columns_statement('main', ['sales'])

    assert 'FROM system.information_schema.tables t LEFT JOIN (' in statement
    # the key filter is in the subquery, so it can't drop the listed tables with no key
    outer_where = statement.split(') k ON', 1)[1]
    assert 'constraint_type' not in outer_where
    assert "'PRIMARY KEY', 'FOREIGN KEY'" in statement.split(') k ON', 1)[0]
    assert params == {'catalog': 'main', 's0': 'sales'}


def test_primary_and_foreign_keys_are_told_apart_and_ordered():
    [entity] = _entities(_table('items', [
        _col('order_id', 'Order'), _col('line', 'Line'), _col('sku'), _col('region'),
    ]))
    rows = [
        _key('items', 'order_id', 'PRIMARY KEY', 'pk', 1),
        _key('items', 'line', 'PRIMARY KEY', 'pk', 2),
        _key('items', 'sku', 'FOREIGN KEY', 'fk_sku', 1),
        _key('items', 'region', 'FOREIGN KEY', 'fk_sku', 2),
        _key('items', 'order_id', 'FOREIGN KEY', 'fk_order', 1),
        _key('items', 'sku', 'FOREIGN KEY', 'fk_other', 1),  # repeated column listed once
        _key('items', 'line', 'UNIQUE', 'uq', 1),  # not a primary or foreign key
        _key('other', 'id', 'PRIMARY KEY', 'pk', 1),  # a table that isn't loaded
    ]

    enrich_tables([entity], {'keys'}, KeyRunner(rows))

    assert entity['primary_key_columns'] == ['order_id', 'line']
    assert entity['foreign_key_columns'] == ['sku', 'region', 'order_id']
    assert entity['primary_key_columns_without_comment_count'] == 0
    assert entity['foreign_key_columns_without_comment_count'] == 2  # sku and region


def test_key_statement_failure_marks_every_table_of_the_catalog_unavailable():
    entities = _entities(_table('orders', [_col('id')]), _table('items', [_col('id')]))

    enrich_tables(entities, {'keys'}, KeyRunner(fail='no_access'))

    for entity in entities:
        assert not set(KEY_FIELDS) & set(entity)
        missing = unavailable_fields_read(entity, ['primary_key_columns_without_comment_count'])
        assert missing['primary_key_columns_without_comment_count'] == {
            'source': 'system.information_schema.key_column_usage', 'reason': 'no_access',
        }


def test_no_warehouse_marks_the_key_fields_unavailable():
    """As for tags: without a SQL warehouse the fields are not evaluated, not read per table."""
    [entity] = _entities(_table('orders', [_col('id')]))

    enrich_tables([entity], {'keys'}, None)

    missing = unavailable_fields_read(entity, KEY_FIELDS)
    assert set(missing) == set(KEY_FIELDS)
    assert {m['reason'] for m in missing.values()} == {'no_warehouse'}


def _run_policy(db_session, ws, runner, warehouse_id='wh-1'):
    policy = CompliancePolicyDb(
        id=str(uuid.uuid4()), name='Key columns documented', is_active=True, rule=PK_RULE,
    )
    db_session.add(policy)
    db_session.flush()
    settings = SimpleNamespace(DATABRICKS_WAREHOUSE_ID=warehouse_id)
    with patch('src.common.workspace_client.get_workspace_client', return_value=ws), \
            patch('src.common.config.get_settings', return_value=settings), \
            patch('src.controller.compliance_manager.WarehouseSqlRunner', return_value=runner):
        run = ComplianceManager().run_policy_inline(db_session, policy=policy)
    return db_session.query(ComplianceResultDb).filter_by(run_id=run.id).all()


def test_policy_run_checks_key_columns_without_a_call_per_table(db_session):
    ws = _ws([_listed(_table('bad', [_col('id')])), _listed(_table('good', [_col('id', 'Id')]))])
    runner = KeyRunner([_key('bad', 'id'), _key('good', 'id')])

    results = _run_policy(db_session, ws, runner)

    assert {r.object_name: r.passed for r in results} == {'bad': False, 'good': True}
    ws.tables.get.assert_not_called()
    assert len(runner.calls) == 1


def test_policy_run_does_not_pass_tables_whose_keys_could_not_be_read(db_session):
    ws = _ws([_listed(_table('orders', [_col('id')]))])

    results = _run_policy(db_session, ws, KeyRunner(fail='no_access'))

    assert [r.passed for r in results] == [False]
    assert 'Not evaluated' in (results[0].message or '')
    assert 'no_access' in (results[0].message or '')


def test_policy_run_does_not_pass_a_table_the_information_schema_does_not_list(db_session):
    """A table in scope that the information schema doesn't list (tables.list returns it,
    the caller only has BROWSE on it) is not evaluated, even though no key row exists."""
    ws = _ws([
        _listed(_table('keyless', [_col('id')])), _listed(_table('hidden', [_col('id')])),
    ])
    runner = KeyRunner([_listed_no_keys('keyless')])

    results = _run_policy(db_session, ws, runner)

    by_name = {r.object_name: r for r in results}
    assert by_name['keyless'].passed is True
    assert by_name['hidden'].passed is False
    assert 'Not evaluated' in (by_name['hidden'].message or '')
    assert 'table_not_in_information_schema' in (by_name['hidden'].message or '')


def test_policy_run_without_a_warehouse_does_not_evaluate_key_rules(db_session):
    ws = _ws([_listed(_table('orders', [_col('id')]))])
    runner = KeyRunner([])

    results = _run_policy(db_session, ws, runner, warehouse_id='')

    assert [r.passed for r in results] == [False]
    assert 'no_warehouse' in (results[0].message or '')
    assert runner.calls == []
    ws.tables.get.assert_not_called()
