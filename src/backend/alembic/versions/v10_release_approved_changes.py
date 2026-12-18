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


# The change categories delivery compares (access_policy_releases_manager._CHANGE_CATS).
CHANGE_CATS = ('add', 'remove', 'update', 'untrack')
# A policy release in one of these was approved before v10 and can still be delivered (again): without a
# record of what was approved, delivery refuses it, and a failed or delivered one can't go back to draft
# (#1904 review). What it holds is what was approved then.
DELIVERABLE_AFTER_APPROVAL = ('approved', 'delivered', 'failed')


def upgrade() -> None:
    op.add_column('access_policy_releases', sa.Column('approved_changes', sa.JSON(), nullable=True))
    releases = sa.table('access_policy_releases', sa.column('id', sa.String()), sa.column('release_kind', sa.String()),
                        sa.column('status', sa.String()), sa.column('changes', sa.JSON()),
                        sa.column('approved_changes', sa.JSON()))
    bind = op.get_bind()
    rows = bind.execute(sa.select(releases.c.id, releases.c.changes).where(
        releases.c.release_kind == 'policy', releases.c.status.in_(DELIVERABLE_AFTER_APPROVAL),
        releases.c.approved_changes.is_(None))).all()
    for rid, changes in rows:
        approved = {k: v for k, v in (changes or {}).items() if k in CHANGE_CATS}
        bind.execute(releases.update().where(releases.c.id == rid).values(approved_changes=approved))


def downgrade() -> None:
    op.drop_column('access_policy_releases', 'approved_changes')
