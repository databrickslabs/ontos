"""Unity Catalog primary keys reach the catalog columns (#1735).

``tables.get`` returns the informational primary key in ``table_constraints``
with its columns in key order. Infer from Catalog maps each key column to
ODCS ``primaryKey: true`` and ``primaryKeyPosition``; the connector sets
``is_primary_key`` and the 1-based ``primary_key_position`` from it.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

from databricks.sdk.service.catalog import (
    ColumnTypeName, ForeignKeyConstraint, PrimaryKeyConstraint, TableConstraint,
)

from src.connectors.databricks import DatabricksConnector


def _column(name, type_name=ColumnTypeName.STRING):
    return SimpleNamespace(
        name=name, type_text=None, type_name=type_name, nullable=False,
        comment=None, partition_index=None,
    )


def _table(columns, constraints):
    return SimpleNamespace(
        table_type=None,
        columns=columns,
        table_constraints=constraints,
        owner='owner@example.com',
        comment='test table',
        properties={},
        full_name='main.sales.orders',
        name='orders',
        storage_location=None,
        catalog_name='main',
        schema_name='sales',
    )


def _primary(*child_columns):
    return TableConstraint(
        primary_key_constraint=PrimaryKeyConstraint(name='pk', child_columns=list(child_columns)),
    )


def _foreign(child, parent_columns=('id',)):
    return TableConstraint(foreign_key_constraint=ForeignKeyConstraint(
        name='fk', child_columns=[child], parent_table='main.sales.customers',
        parent_columns=list(parent_columns),
    ))


def _metadata(table):
    ws = MagicMock()
    ws.tables.get.return_value = table
    connector = DatabricksConnector(workspace_client=ws)
    return connector._get_table_metadata(ws, 'main.sales.orders')


def _keys(metadata):
    return {
        c.name: (c.is_primary_key, c.primary_key_position)
        for c in metadata.schema_info.columns
    }


def test_a_single_column_key_is_position_one():
    table = _table(
        [_column('order_id'), _column('amount', ColumnTypeName.DOUBLE)],
        [_primary('order_id')],
    )

    assert _keys(_metadata(table)) == {'order_id': (True, 1), 'amount': (False, None)}


def test_a_composite_key_keeps_the_key_column_order_not_the_table_order():
    table = _table(
        [_column('region'), _column('order_id'), _column('line_no'), _column('amount')],
        [_primary('order_id', 'line_no', 'region')],
    )

    assert _keys(_metadata(table)) == {
        'region': (True, 3),
        'order_id': (True, 1),
        'line_no': (True, 2),
        'amount': (False, None),
    }


def test_a_table_without_a_primary_key_maps_no_key():
    table = _table([_column('a'), _column('b')], [])

    assert _keys(_metadata(table)) == {'a': (False, None), 'b': (False, None)}


def test_a_foreign_key_alone_does_not_make_a_primary_key():
    table = _table([_column('customer_id'), _column('order_id')], [_foreign('customer_id')])

    assert _keys(_metadata(table)) == {
        'customer_id': (False, None),
        'order_id': (False, None),
    }


def test_the_primary_key_is_read_next_to_a_foreign_key():
    table = _table(
        [_column('customer_id'), _column('order_id')],
        [_foreign('customer_id'), _primary('order_id')],
    )

    assert _keys(_metadata(table)) == {
        'customer_id': (False, None),
        'order_id': (True, 1),
    }
