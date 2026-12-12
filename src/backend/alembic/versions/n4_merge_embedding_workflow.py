"""Merge heads: search embedding attempts and workflow configuration version

Revision ID: n4_merge_embedding_workflow
Revises: n3_search_embedding_attempts, n3_workflow_config_version

No schema change. #1096 (search embedding attempts) and #1095 (workflow configuration
version) both start at n2_search_field_tsv; this revision joins them into one head.
"""
from typing import Sequence, Union

revision: str = "n4_merge_embedding_workflow"
down_revision: Union[str, Sequence[str], None] = (
    "n3_search_embedding_attempts",
    "n3_workflow_config_version",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
