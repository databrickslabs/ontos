"""merge the ARF chain with development's o6 head

Joins the Authority Resolution chain (ao4) with development's chain (o6, Compliance
Templates) when the ARF 1.2.0 beta lands on development (#1294). No schema change.

Revision ID: ap1_merge_ao4_o6
Revises: ao4_authority_policy_change, o6_compliance_value_is_default
Create Date: 2026-12-19

"""
from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = 'ap1_merge_ao4_o6'
down_revision: Union[str, Sequence[str], None] = (
    'ao4_authority_policy_change',
    'o6_compliance_value_is_default',
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
