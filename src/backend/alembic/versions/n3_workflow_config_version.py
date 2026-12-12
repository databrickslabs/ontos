"""workflow_configurations: version column for the optimistic save check

Revision ID: n3_workflow_config_version
Revises: n2_search_field_tsv
Create Date: 2026-12-12

Adds ``version`` (integer, starts at 1). A save must carry the version it read; a
stale version gets 409 ``jobs_config_stale`` instead of overwriting a newer save.
Existing rows get version 1.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "n3_workflow_config_version"
down_revision: Union[str, Sequence[str], None] = "n2_search_field_tsv"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "workflow_configurations",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("workflow_configurations", "version")
