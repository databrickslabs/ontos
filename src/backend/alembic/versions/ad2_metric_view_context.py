"""store usage metadata and AI context of metric views and their fields

Optional per-field usage metadata (desired direction, default aggregation, default
time granularity, hidden) and AI context (instructions, examples) of a metric view
asset and of its dimensions and measures, kept in Ontos (#2107).

Revision ID: ad2_metric_view_context
Revises: o6_compliance_value_is_default
Create Date: 2026-12-17 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'ad2_metric_view_context'
down_revision: Union[str, None] = 'o6_compliance_value_is_default'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'metric_view_context',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('asset_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('field_name', sa.String(), nullable=False),
        sa.Column('desired_direction', sa.String(length=16), nullable=True),
        sa.Column('default_aggregation', sa.String(length=16), nullable=True),
        sa.Column('default_time_granularity', sa.String(length=16), nullable=True),
        sa.Column('hidden', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('instructions', sa.Text(), nullable=True),
        sa.Column('examples', sa.JSON(), nullable=True),
        sa.Column('updated_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.TIMESTAMP(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column('updated_at', sa.TIMESTAMP(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(['asset_id'], ['assets.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('asset_id', 'field_name', name='uq_metric_view_context_field'),
    )
    op.create_index('ix_metric_view_context_asset_id', 'metric_view_context', ['asset_id'])


def downgrade() -> None:
    op.drop_index('ix_metric_view_context_asset_id', table_name='metric_view_context')
    op.drop_table('metric_view_context')
