"""Mark the compliance values that are untouched field defaults

Every product update runs reconcile_entity, which stores each compliance field's default
as a value row (so a later default change doesn't move products already edited). Those
rows counted as stored values, so after one product edit an admin could no longer change
that field's type or delete it, although nobody entered a value. ``is_default`` marks
them: reconcile sets it, a user's write clears it, and only rows without it lock a field.

Rows stored before this revision keep false (counted as a user's value, as before): which
of them were defaults isn't recorded. Idempotent: a schema built by create_all already has
the column. Offline (--sql) it emits the ADD COLUMN unconditionally.

Revision ID: o6_compliance_value_is_default
Revises: o5_compliance_values_grant
Create Date: 2026-12-18
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "o6_compliance_value_is_default"
down_revision: str | None = "o5_compliance_values_grant"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "compliance_template_values"
_COLUMN = "is_default"


def _has_column(bind) -> bool:
    inspector = sa.inspect(bind)
    if not inspector.has_table(_TABLE):
        return False
    return any(c["name"] == _COLUMN for c in inspector.get_columns(_TABLE))


def _column() -> sa.Column:
    return sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false())


def upgrade() -> None:
    if op.get_context().as_sql:
        # Offline (`alembic upgrade --sql`) can't inspect: the script assumes o4's table
        op.add_column(_TABLE, _column())
        return
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE) or _has_column(bind):
        return
    op.add_column(_TABLE, _column())


def downgrade() -> None:
    if op.get_context().as_sql or _has_column(op.get_bind()):
        op.drop_column(_TABLE, _COLUMN)
