"""quality measurements linked to their rule and column (#898)

Adds to ``quality_items``:

* ``check_id``: the rule measured (``data_contract_quality_checks.id``).
* ``property_id``: the column measured (``data_contract_schema_properties.id``).
  A rule's measurement gets the rule's column.
* ``check_fingerprint``: the rule's fingerprint when measured (#1101).

Both links are nullable foreign keys with ``ON DELETE SET NULL``: deleting a rule
or a column keeps its measurements (they are history) without the link. Existing
measurements name no rule, so nothing is backfilled and the downgrade only drops
the new columns. Each step checks what is there, so a second run changes nothing.

Revision ID: dq2_quality_item_links
Revises: dq1_quality_rule_model
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'dq2_quality_item_links'
down_revision: Union[str, None] = 'dq1_quality_rule_model'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = 'quality_items'
_LINKS = (
    # column, referenced table, foreign key name, index name
    ('check_id', 'data_contract_quality_checks', 'fk_quality_items_check_id', 'ix_quality_items_check_id'),
    ('property_id', 'data_contract_schema_properties', 'fk_quality_items_property_id',
     'ix_quality_items_property_id'),
)


def _state(bind):
    inspector = sa.inspect(bind)
    columns = {c['name'] for c in inspector.get_columns(_TABLE)}
    indexes = {i['name'] for i in inspector.get_indexes(_TABLE)}
    foreign_keys = {fk['name'] for fk in inspector.get_foreign_keys(_TABLE) if fk.get('name')}
    return columns, indexes, foreign_keys


def upgrade() -> None:
    bind = op.get_bind()
    columns, indexes, foreign_keys = _state(bind)
    with op.batch_alter_table(_TABLE) as batch:
        for column, _target, _fk, _ix in _LINKS:
            if column not in columns:
                batch.add_column(sa.Column(column, sa.String(), nullable=True))
        if 'check_fingerprint' not in columns:
            batch.add_column(sa.Column('check_fingerprint', sa.String(64), nullable=True))
        for column, target, fk, _ix in _LINKS:
            if fk not in foreign_keys:
                batch.create_foreign_key(fk, target, [column], ['id'], ondelete='SET NULL')
    for column, _target, _fk, ix in _LINKS:
        if ix not in indexes:
            op.create_index(ix, _TABLE, [column])


def downgrade() -> None:
    bind = op.get_bind()
    columns, indexes, foreign_keys = _state(bind)
    for column, _target, _fk, ix in _LINKS:
        if ix in indexes:
            op.drop_index(ix, table_name=_TABLE)
    with op.batch_alter_table(_TABLE) as batch:
        for column, _target, fk, _ix in _LINKS:
            if fk in foreign_keys:
                batch.drop_constraint(fk, type_='foreignkey')
        for column in ('check_fingerprint', 'property_id', 'check_id'):
            if column in columns:
                batch.drop_column(column)
