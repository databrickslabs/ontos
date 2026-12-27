"""Allow a workspace group as a business owner (#1795)

A business owner was always a user (``user_email``). A group owner has
``principal_type = 'group'``: its workspace (SCIM) id is stored in ``group_id``, the key
that matches it and expands its members, and ``user_name`` holds the group's display
name for display only. ``user_email`` stays NULL for a group, so no user match (owner
notifications, access attributes, "my assets") reads a group as a person.

Existing rows keep ``principal_type = 'user'``; this migration reads no workspace. The
CHECK ``ck_business_owners_principal`` ties the columns to the principal: a user row has an
email and no group id, a group row a group id and no email. A user row without an email
(stored before the CHECK existed) is deactivated and gets the placeholder email
``unknown-owner:<row id>`` first. Each step is skipped when its column or constraint is
already there (a schema made by ``create_all``, or a database stamped by hand).

Downgrade: a group owner can't be kept in a user-only table, so each one is deactivated
and gets the placeholder email ``group:<group id>`` (``group:<row id>`` without a group id),
which no user has, before the columns go. A user row without an email is handled as on
upgrade, so ``user_email`` can be NOT NULL again.

Revision ID: ad5_owner_group_principal
Revises: o6_compliance_value_is_default
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "ad5_owner_group_principal"
down_revision: Union[str, Sequence[str], None] = "o6_compliance_value_is_default"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE = "business_owners"
_CHECK = "ck_business_owners_principal"
# Kept equal to the CheckConstraint on BusinessOwnerDb
_PRINCIPAL_RULE = (
    "(principal_type = 'user' AND user_email IS NOT NULL AND group_id IS NULL) "
    "OR (principal_type = 'group' AND group_id IS NOT NULL AND user_email IS NULL)"
)
# A user row without an email reaches nobody: it is deactivated, under an email no user has
_DEACTIVATE_EMAILLESS_USERS = (
    f"UPDATE {_TABLE} SET is_active = false, "
    "user_email = 'unknown-owner:' || CAST(id AS VARCHAR) "
    "WHERE principal_type = 'user' AND user_email IS NULL"
)


def _columns(bind) -> set:
    return {c["name"] for c in sa.inspect(bind).get_columns(_TABLE)}


def _checks(bind) -> set:
    return {c["name"] for c in sa.inspect(bind).get_check_constraints(_TABLE)}


def upgrade() -> None:
    offline = op.get_context().as_sql
    columns = set() if offline else _columns(op.get_bind())
    # batch: plain ALTERs on Postgres; a table copy on SQLite (no ALTER COLUMN there)
    with op.batch_alter_table(_TABLE) as batch:
        if "principal_type" not in columns:
            batch.add_column(
                sa.Column("principal_type", sa.String(), nullable=False, server_default="user"),
            )
        if "group_id" not in columns:
            batch.add_column(sa.Column("group_id", sa.String(), nullable=True))
        batch.alter_column("user_email", existing_type=sa.String(), nullable=True)
    if not offline and _CHECK in _checks(op.get_bind()):
        return
    op.execute(_DEACTIVATE_EMAILLESS_USERS)
    with op.batch_alter_table(_TABLE) as batch:
        batch.create_check_constraint(_CHECK, _PRINCIPAL_RULE)


def downgrade() -> None:
    if op.get_context().as_sql or _CHECK in _checks(op.get_bind()):
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_constraint(_CHECK, type_="check")
    op.execute(
        f"UPDATE {_TABLE} SET is_active = false, "
        "user_email = 'group:' || COALESCE(group_id, CAST(id AS VARCHAR)) "
        "WHERE principal_type = 'group'"
    )
    op.execute(_DEACTIVATE_EMAILLESS_USERS)
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column("user_email", existing_type=sa.String(), nullable=False)
        batch.drop_column("group_id")
        batch.drop_column("principal_type")
