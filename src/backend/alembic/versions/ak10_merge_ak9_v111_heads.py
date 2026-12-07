"""merge the ARF chain with development's v111 merge head

Joins the Authority Resolution chain (ak9) with development's chain after
merging development into the ARF branch (#1294). No schema change.

Revision ID: ak10_merge_ak9_v111
Revises: ak9_default_workflow_review_flow, v111_merge_t2_outbox
Create Date: 2026-12-07

"""
from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = 'ak10_merge_ak9_v111'
down_revision: Union[str, Sequence[str], None] = (
    'ak9_default_workflow_review_flow',
    'v111_merge_t2_outbox',
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
