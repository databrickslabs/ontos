"""Authority Resolution — decision correlation: case, parent decision, trace and span (ARF 1.2.0)

Revision ID: ao5_decision_correlation
Revises: ao4_authority_policy_change
Create Date: 2026-12-16

An agent's decision was not linked to its case, to the decision it follows, or to its trace.
The four optional columns on ``authority_decisions`` make that link:

* ``case_id`` (indexed): the agent's case, so a chain of decisions can be listed together.
* ``parent_decision_id`` (indexed, self-referencing, ON DELETE SET NULL): the decision that
  walked this one as a prerequisite, or the decision the caller says this one follows.
* ``trace_id`` and ``span_id``: the caller's trace context, kept as opaque strings.

Upgrade
- Adds the four columns, all nullable, and the two indexes and the foreign key. Existing
  rows keep NULL in every column; nothing is backfilled.

Downgrade
- Drops the indexes, the foreign key and the four columns.

Both directions use batch mode (a table rebuild on SQLite, plain ALTERs on Postgres) and
check the inspector first, so a schema that already has a column or index is left as it is.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'ao5_decision_correlation'
down_revision: Union[str, None] = 'ao4_authority_policy_change'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = 'authority_decisions'
_FK = 'fk_authority_decisions_parent_decision_id'
_CASE_INDEX = 'ix_authority_decisions_case_id'
_PARENT_INDEX = 'ix_authority_decisions_parent_decision_id'


def _columns(bind) -> set:
    return {c['name'] for c in sa.inspect(bind).get_columns(_TABLE)}


def _indexes(bind) -> set:
    return {i['name'] for i in sa.inspect(bind).get_indexes(_TABLE)}


def _foreign_keys(bind) -> set:
    return {fk['name'] for fk in sa.inspect(bind).get_foreign_keys(_TABLE) if fk.get('name')}


def upgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind)
    indexes = _indexes(bind)
    foreign_keys = _foreign_keys(bind)
    with op.batch_alter_table(_TABLE) as batch:
        if 'case_id' not in columns:
            batch.add_column(sa.Column('case_id', sa.String(length=128), nullable=True))
        if 'parent_decision_id' not in columns:
            batch.add_column(sa.Column('parent_decision_id', sa.String(), nullable=True))
        if 'trace_id' not in columns:
            batch.add_column(sa.Column('trace_id', sa.String(length=128), nullable=True))
        if 'span_id' not in columns:
            batch.add_column(sa.Column('span_id', sa.String(length=128), nullable=True))
        if _FK not in foreign_keys:
            batch.create_foreign_key(_FK, _TABLE, ['parent_decision_id'], ['id'], ondelete='SET NULL')
        if _CASE_INDEX not in indexes:
            batch.create_index(_CASE_INDEX, ['case_id'], unique=False)
        if _PARENT_INDEX not in indexes:
            batch.create_index(_PARENT_INDEX, ['parent_decision_id'], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind)
    indexes = _indexes(bind)
    foreign_keys = _foreign_keys(bind)
    with op.batch_alter_table(_TABLE) as batch:
        if _PARENT_INDEX in indexes:
            batch.drop_index(_PARENT_INDEX)
        if _CASE_INDEX in indexes:
            batch.drop_index(_CASE_INDEX)
        if _FK in foreign_keys:
            batch.drop_constraint(_FK, type_='foreignkey')
        for name in ('span_id', 'trace_id', 'parent_decision_id', 'case_id'):
            if name in columns:
                batch.drop_column(name)
