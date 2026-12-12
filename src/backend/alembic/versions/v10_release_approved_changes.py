"""Access Policies: the changes a policy release was approved with

Delivery ships only what was approved: the fresh compile at delivery time must be a subset of it.

Revision ID: v10_release_approved_changes
Revises: v9_access_policy_content_editor
Create Date: 2026-12-12
"""
import sqlalchemy as sa
from alembic import op

revision = 'v10_release_approved_changes'
down_revision = 'v9_access_policy_content_editor'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('access_policy_releases', sa.Column('approved_changes', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('access_policy_releases', 'approved_changes')
