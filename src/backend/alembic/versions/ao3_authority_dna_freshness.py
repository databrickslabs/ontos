"""Authority Resolution — DNA maximum age and policy-reference re-measurement (ARF 1.2.0 beta, #1294 author feedback A5)

Revision ID: ao3_authority_dna_freshness
Revises: ao2_authority_basis_enforcement
Create Date: 2026-12-09

A measurement older than the AR's maximum age (``dna_max_age_days``, else the app setting)
makes an approval conditional on a re-measurement. Changing a cited policy reference's validity
window, or superseding it with a new version, sets ``dna_stale`` on every active AR citing it;
a new measurement clears it.

Upgrade
- Adds ``authority_relations.dna_max_age_days`` (Integer, nullable: NULL = the app setting).
- Adds ``authority_relations.dna_stale`` (Boolean, not null, default false).
- No data is rewritten. Existing ARs follow the app setting and start not stale.

Downgrade
- Drops both columns.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'ao3_authority_dna_freshness'
down_revision: Union[str, None] = 'ao2_authority_basis_enforcement'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('authority_relations', sa.Column('dna_max_age_days', sa.Integer(), nullable=True))
    op.add_column('authority_relations', sa.Column(
        'dna_stale', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column('authority_relations', 'dna_stale')
    op.drop_column('authority_relations', 'dna_max_age_days')
