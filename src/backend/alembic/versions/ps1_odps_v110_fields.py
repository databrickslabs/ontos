"""store the ODPS v1.1.0 fields and per-element metadata of data products

- ``extra_json`` (JSON text) on the product and on its description, team, input ports, output
  ports, SBOMs, management ports, support channels, team members, custom properties and
  authoritative definitions: the element's ODPS ``id``, ``tags``, ``customProperties``,
  ``authoritativeDefinitions`` and, for the product and output ports, ``deprecated``,
  ``synonyms`` and ``context``.
- ``data_product_input_ports.version`` and ``contract_id``, and
  ``data_product_output_port_sbom.url``, become nullable: ODPS v1.1.0 requires only the
  port's ``name`` and makes the SBOM ``url`` optional.

The downgrade drops the columns and so the metadata in them, and writes an empty string
where a port has no version or contract id (or an SBOM no url), to restore NOT NULL.

Idempotent: a schema built by create_all already has the columns. Offline (--sql) it emits
every change unconditionally.

Revision ID: ps1_odps_v110_fields
Revises: o6_compliance_value_is_default
Create Date: 2026-12-21
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "ps1_odps_v110_fields"
down_revision: str | None = "o6_compliance_value_is_default"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMN = "extra_json"
_TABLES = (
    "data_products",
    "data_product_descriptions",
    "data_product_teams",
    "data_product_authoritative_definitions",
    "data_product_custom_properties",
    "data_product_input_ports",
    "data_product_output_ports",
    "data_product_output_port_sbom",
    "data_product_management_ports",
    "data_product_support_channels",
    "data_product_team_members",
)
# (table, column, type) made nullable; the downgrade writes '' into the nulls first
_NULLABLE = (
    ("data_product_input_ports", "version", sa.String()),
    ("data_product_input_ports", "contract_id", sa.String()),
    ("data_product_output_port_sbom", "url", sa.String()),
)


def _has_column(inspector, table: str, column: str) -> bool:
    return inspector.has_table(table) and any(
        c["name"] == column for c in inspector.get_columns(table))


def upgrade() -> None:
    offline = op.get_context().as_sql
    inspector = None if offline else sa.inspect(op.get_bind())
    for table in _TABLES:
        if offline or (inspector.has_table(table) and not _has_column(inspector, table, _COLUMN)):
            op.add_column(table, sa.Column(_COLUMN, sa.Text(), nullable=True))
    for table, column, type_ in _NULLABLE:
        if offline or inspector.has_table(table):
            with op.batch_alter_table(table) as batch:
                batch.alter_column(column, existing_type=type_, nullable=True)


def downgrade() -> None:
    offline = op.get_context().as_sql
    inspector = None if offline else sa.inspect(op.get_bind())
    for table, column, type_ in _NULLABLE:
        if offline or inspector.has_table(table):
            op.execute(f"UPDATE {table} SET {column} = '' WHERE {column} IS NULL")
            with op.batch_alter_table(table) as batch:
                batch.alter_column(column, existing_type=type_, nullable=False)
    for table in reversed(_TABLES):
        if offline or _has_column(inspector, table, _COLUMN):
            with op.batch_alter_table(table) as batch:
                batch.drop_column(_COLUMN)
