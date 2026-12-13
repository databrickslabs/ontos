"""Access Policies: who last changed a version's content (separation of duties counts them)

Revision ID: v9_access_policy_content_editor
Revises: v81_drop_retired_entitlements
Create Date: 2026-12-12
"""
import sqlalchemy as sa
from alembic import op

revision = 'v9_access_policy_content_editor'
down_revision = 'v81_drop_retired_entitlements'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable, no backfill: a version edited before this column existed has no recorded content editor, and
    # its author or submitter still counts for separation of duties.
    op.add_column('access_policies', sa.Column('content_updated_by', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('access_policies', 'content_updated_by')
