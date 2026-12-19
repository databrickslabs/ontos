"""Add compliance_policies.kind (general | maturity)

Revision ID: ab2_compliance_policy_kind
Revises: ab3_steward_compliance_rw
Create Date: 2026-12-12

Maturity checks (the gates of Maturity Levels) are compliance policies too, but
they never get a run score. The Compliance page and the Overall Compliance score
now filter on ``kind``, so the kind is a real column instead of the free-text
``category`` (which users can edit).

Backfill: a policy is ``maturity`` when a maturity gate references it, or when its
slug is a seeder slug (``maturity-…``) and its category is ``Maturity``. The category
alone isn't enough: users can pick ``Maturity`` for their own general policies. Every
other policy is ``general``. The maturity seeder sets the kind for new loads.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'ab2_compliance_policy_kind'
down_revision: Union[str, None] = 'ab3_steward_compliance_rw'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'compliance_policies',
        sa.Column('kind', sa.String(), nullable=False, server_default='general'),
    )
    op.create_index('ix_compliance_policies_kind', 'compliance_policies', ['kind'])

    bind = op.get_bind()
    if 'maturity_gates' in sa.inspect(bind).get_table_names():
        op.execute(
            """
            UPDATE compliance_policies
               SET kind = 'maturity'
             WHERE id IN (
                   SELECT compliance_policy_id FROM maturity_gates
                    WHERE compliance_policy_id IS NOT NULL)
                OR (category = 'Maturity' AND slug LIKE 'maturity-%')
            """
        )
    else:
        op.execute(
            "UPDATE compliance_policies SET kind = 'maturity' "
            "WHERE category = 'Maturity' AND slug LIKE 'maturity-%'"
        )


def downgrade() -> None:
    op.drop_index('ix_compliance_policies_kind', table_name='compliance_policies')
    op.drop_column('compliance_policies', 'kind')
