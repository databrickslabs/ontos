"""add ontology_lint_decisions

Revision ID: aq1_ontology_lint_decisions
Revises: ap1_merge_ao4_o6
Create Date: 2026-12-23

Persists what a person decided about an ontology lint finding (accepted or
dismissed), keyed by (model, rule, IRI), so a dismissed finding stays quiet on
the next run. Reopening a finding deletes its row.

Upgrade
- Creates ``ontology_lint_decisions`` with a unique (model_iri, rule_id, iri).

Downgrade
- Drops the table.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'aq1_ontology_lint_decisions'
down_revision: Union[str, Sequence[str], None] = 'ap1_merge_ao4_o6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'ontology_lint_decisions',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('model_iri', sa.String(), nullable=False),
        sa.Column('rule_id', sa.String(), nullable=False),
        sa.Column('iri', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('decided_by', sa.String(), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('model_iri', 'rule_id', 'iri', name='uq_ontology_lint_decision'),
    )
    op.create_index('ix_ontology_lint_decisions_model', 'ontology_lint_decisions', ['model_iri'])


def downgrade() -> None:
    op.drop_index('ix_ontology_lint_decisions_model', table_name='ontology_lint_decisions')
    op.drop_table('ontology_lint_decisions')
