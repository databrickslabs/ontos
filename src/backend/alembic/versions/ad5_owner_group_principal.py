"""Allow a workspace group as a business owner (#1795)

A business owner was always a user (``user_email``). A group owner has
``principal_type = 'group'``: its workspace (SCIM) id is stored in ``group_id``, the key
that matches it and expands its members, and ``user_name`` holds the group's display
name for display only. ``user_email`` stays NULL for a group, so no user match (owner
notifications, access attributes, "my assets") reads a group as a person.

Existing rows keep ``principal_type = 'user'``; this migration reads no workspace.

Downgrade: a group owner can't be kept in a user-only table, so each one is deactivated
and gets the placeholder email ``group:<id>`` (which no user has) before the columns go.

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


def upgrade() -> None:
    op.add_column(
        "business_owners",
        sa.Column("principal_type", sa.String(), nullable=False, server_default="user"),
    )
    op.add_column("business_owners", sa.Column("group_id", sa.String(), nullable=True))
    op.alter_column(
        "business_owners", "user_email", existing_type=sa.String(), nullable=True,
    )


def downgrade() -> None:
    op.execute(
        "UPDATE business_owners SET is_active = false, "
        "user_email = 'group:' || group_id "
        "WHERE principal_type = 'group'"
    )
    op.alter_column(
        "business_owners", "user_email", existing_type=sa.String(), nullable=False,
    )
    op.drop_column("business_owners", "group_id")
    op.drop_column("business_owners", "principal_type")
