"""Repair: add data_contracts' lineage columns where they are missing (#813).

``parent_contract_id``, ``base_name`` and ``change_summary`` entered ``DataContractDb``
in ce378b26 (2025-10-22) without a migration. A database whose tables predate them
and that had no ``alembic_version`` yet was brought up by ``init_db`` with
``create_all`` (which never adds columns to an existing table) and stamped at the
head, so no migration ever added them. Every ``SELECT`` over the model then fails
with ``UndefinedColumn`` (the contracts list, the Compliance Checks job).

Idempotent on every kind of install:

- a database that has the columns (anything ``create_all`` built after 2025-10-22):
  nothing changes;
- one that lacks them: the columns, their indexes and the foreign key
  (``ON DELETE SET NULL``, as in the model) are added;
- one that has the columns but not the index or the key: those are added. Links to
  contracts that no longer exist are cleared first, which is what the key's
  ``ON DELETE SET NULL`` would have done.

Postgres only, like the deployments; other dialects build their schema with
``create_all``. The downgrade is a no-op: the columns are part of the baseline model,
and an install that had them before this revision must keep them.

Chained on development's head at the time of writing (``ap1_team_override_role_id``);
re-sequenced at merge time if other revisions land first.

Revision ID: aq1_dc_lineage_cols_repair
Revises: ap1_team_override_role_id
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'aq1_dc_lineage_cols_repair'
down_revision: Union[str, None] = 'ap1_team_override_role_id'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = 'data_contracts'
# (column, type, index name) with the names create_all gives them.
_COLUMNS = (
    ('parent_contract_id', 'VARCHAR', 'ix_data_contracts_parent_contract_id'),
    ('base_name', 'VARCHAR', 'ix_data_contracts_base_name'),
    ('change_summary', 'TEXT', None),
)
_FK_NAME = 'data_contracts_parent_contract_id_fkey'


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return

    for column, sql_type, _ in _COLUMNS:
        op.execute(f'ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS {column} {sql_type}')

    insp = sa.inspect(bind)
    indexed = {tuple(ix['column_names']) for ix in insp.get_indexes(_TABLE)}
    for column, _, index_name in _COLUMNS:
        if index_name and (column,) not in indexed:
            op.execute(f'CREATE INDEX IF NOT EXISTS {index_name} ON {_TABLE} ({column})')

    has_parent_fk = any(
        fk['constrained_columns'] == ['parent_contract_id'] and fk['referred_table'] == _TABLE
        for fk in insp.get_foreign_keys(_TABLE)
    )
    if not has_parent_fk:
        # One statement, so one transaction even under AUTOCOMMIT, and the table locked
        # against writes first: no dangling link can be written between the cleanup
        # and the key.
        op.execute(
            f'DO $$ BEGIN '
            f'LOCK TABLE {_TABLE} IN SHARE ROW EXCLUSIVE MODE; '
            f'UPDATE {_TABLE} SET parent_contract_id = NULL '
            f'WHERE parent_contract_id IS NOT NULL '
            f'AND parent_contract_id NOT IN (SELECT id FROM {_TABLE}); '
            f'ALTER TABLE {_TABLE} ADD CONSTRAINT {_FK_NAME} FOREIGN KEY (parent_contract_id) '
            f'REFERENCES {_TABLE} (id) ON DELETE SET NULL; '
            f'END $$'
        )


def downgrade() -> None:
    # The columns belong to the model; removing them would break installs that had
    # them before this revision.
    pass
