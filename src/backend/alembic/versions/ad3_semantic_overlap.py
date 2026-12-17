"""Candidates and decisions of the KPI consistency worklist (#1263, phase 2)

Revision ID: ad3_semantic_overlap
Revises: o6_compliance_value_is_default
Create Date: 2026-12-17

Adds ``semantic_overlap_runs`` (one row per detection run) and
``semantic_overlap_candidates`` (one row per pair of measures, with the verdict,
the signals and the steward's decision). Both are new tables: nothing existing changes.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'ad3_semantic_overlap'
down_revision: Union[str, None] = 'o6_compliance_value_is_default'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return name in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if not _has_table('semantic_overlap_runs'):
        op.create_table(
            'semantic_overlap_runs',
            sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
            sa.Column('kind', sa.String(), nullable=False),
            sa.Column('scope', sa.JSON(), nullable=False),
            sa.Column('status', sa.String(), nullable=False),
            sa.Column('stats', sa.JSON(), nullable=False),
            sa.Column('error_code', sa.String(), nullable=True),
            sa.Column('triggered_by', sa.String(), nullable=True),
            sa.Column('created_at', sa.TIMESTAMP(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('finished_at', sa.TIMESTAMP(timezone=True), nullable=True),
        )
        op.create_index('ix_semantic_overlap_runs_status', 'semantic_overlap_runs', ['status'])
    if not _has_table('semantic_overlap_candidates'):
        op.create_table(
            'semantic_overlap_candidates',
            sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
            sa.Column('run_id', postgresql.UUID(as_uuid=True),
                      sa.ForeignKey('semantic_overlap_runs.id', ondelete='SET NULL'),
                      nullable=True),
            sa.Column('kind', sa.String(), nullable=False),
            sa.Column('subject_a_type', sa.String(), nullable=False),
            sa.Column('subject_a_id', sa.String(), nullable=False),
            sa.Column('subject_b_type', sa.String(), nullable=False),
            sa.Column('subject_b_id', sa.String(), nullable=False),
            sa.Column('fingerprint_a', sa.String(), nullable=True),
            sa.Column('fingerprint_b', sa.String(), nullable=True),
            sa.Column('verdict', sa.String(), nullable=False),
            sa.Column('score', sa.Float(), nullable=True),
            sa.Column('signals', sa.JSON(), nullable=False),
            sa.Column('status', sa.String(), nullable=False),
            sa.Column('decision_action', sa.String(), nullable=True),
            sa.Column('decision_reason_code', sa.String(), nullable=True),
            sa.Column('decision_reason', sa.Text(), nullable=True),
            sa.Column('canonical_iri', sa.Text(), nullable=True),
            sa.Column('decided_by', sa.String(), nullable=True),
            sa.Column('decided_at', sa.TIMESTAMP(timezone=True), nullable=True),
            sa.Column('review_request_id', sa.String(),
                      sa.ForeignKey('data_asset_review_requests.id', ondelete='SET NULL'),
                      nullable=True),
            sa.Column('reviewed_asset_id', sa.String(),
                      sa.ForeignKey('reviewed_assets.id', ondelete='SET NULL'),
                      nullable=True),
            sa.Column('created_at', sa.TIMESTAMP(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.TIMESTAMP(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint('kind', 'subject_a_id', 'subject_b_id',
                                name='uq_semantic_overlap_pair'),
        )
        for column in ('run_id', 'kind', 'status', 'verdict', 'review_request_id',
                       'reviewed_asset_id'):
            op.create_index(f'ix_semantic_overlap_candidates_{column}',
                            'semantic_overlap_candidates', [column])
        op.create_index('ix_semantic_overlap_candidates_status_verdict',
                        'semantic_overlap_candidates', ['status', 'verdict'])


def downgrade() -> None:
    if _has_table('semantic_overlap_candidates'):
        op.drop_table('semantic_overlap_candidates')
    if _has_table('semantic_overlap_runs'):
        op.drop_table('semantic_overlap_runs')
