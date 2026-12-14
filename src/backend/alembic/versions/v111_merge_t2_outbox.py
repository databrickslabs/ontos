"""merge the v1.1.x release-line twins into development

The v1.1.x release line carries its backported migrations as ``v111_*`` copies in
a chain off ``c5_merge_cv2_b8`` (the v1.1.0 head), so a v1.1.1 database can upgrade to later
releases. Development carries both twins; each change runs once (``_TWIN`` in each
file). No schema change.

Revision ID: v111_merge_t2_outbox
Revises: t2_delivery_outbox, v111_t1_contract_tag_backfill
Create Date: 2026-11-29 00:00:00.000000

"""
from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = 'v111_merge_t2_outbox'
down_revision: Union[str, Sequence[str], None] = (
    't2_delivery_outbox',
    'v111_t1_contract_tag_backfill',
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
