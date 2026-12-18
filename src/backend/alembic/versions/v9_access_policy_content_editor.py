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

# Every table GovernedEntityMixin maps the column onto: an installation upgrades through Alembic (no
# create_all), so a table left out fails every ORM read after the upgrade (#1546 review).
GOVERNED_TABLES = ('access_policies', 'access_audiences', 'access_asset_collections', 'access_targets')
COLUMN = 'content_updated_by'


def _has_column(table: str) -> bool:
    return any(c['name'] == COLUMN for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    # Nullable, no backfill: a version edited before this column existed has no recorded content editor, and
    # its author or submitter still counts for separation of duties. A database that ran the first version of
    # this migration (access_policies only, pre-release) already has it there: add only what is missing.
    for table in GOVERNED_TABLES:
        if not _has_column(table):
            op.add_column(table, sa.Column(COLUMN, sa.String(), nullable=True))


def downgrade() -> None:
    for table in GOVERNED_TABLES:
        if _has_column(table):
            with op.batch_alter_table(table) as batch:
                batch.drop_column(COLUMN)
