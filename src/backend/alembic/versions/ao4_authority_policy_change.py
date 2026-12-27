"""Authority Resolution — when a policy reference's definition last changed (ARF 1.2.0 beta, #1294 review)

Revision ID: ao4_authority_policy_change
Revises: ao3_authority_dna_freshness
Create Date: 2026-12-09

A measurement of an Authority Relation that cites a reference is stale once the reference's
definition-relevant part changed after it (its validity window, or a newer version coming into
effect). ``authority_policies.definition_changed_at`` records that time.

Upgrade
- Adds ``authority_policies.definition_changed_at`` (nullable) and backfills it from ``created_at``
  (not ``updated_at``, which also moves on title, summary or url edits).

Downgrade
- Drops the column.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'ao4_authority_policy_change'
down_revision: Union[str, None] = 'ao3_authority_dna_freshness'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('authority_policies', sa.Column('definition_changed_at', sa.DateTime(timezone=True), nullable=True))
    # created_at, not updated_at: a title, summary or url edit also moves updated_at, and backfilling
    # from it would stale every reference edited before the upgrade (#1827 review).
    op.execute("UPDATE authority_policies SET definition_changed_at = created_at")


def downgrade() -> None:
    op.drop_column('authority_policies', 'definition_changed_at')
