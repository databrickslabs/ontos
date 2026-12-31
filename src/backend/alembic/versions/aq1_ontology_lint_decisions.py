"""add ontology_lint_decisions

Revision ID: aq1_ontology_lint_decisions
Revises: ps1_odps_v110_fields
Create Date: 2026-12-23

Persists what a person decided about an ontology lint finding (accepted or
dismissed), keyed by (model, rule, IRI), so a dismissed finding stays quiet on
the next run. Reopening a finding deletes its row.

Upgrade
- Creates ``ontology_lint_decisions`` with a unique (model_iri, rule_id, iri),
  which also serves the lookups by model_iri (no separate index). Skipped
  when the table exists (a retried upgrade, or a schema ``create_all`` made).

Downgrade
- Drops the table (and the model_iri index an earlier draft of this revision
  created, if it is there).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'aq1_ontology_lint_decisions'
down_revision: Union[str, Sequence[str], None] = 'ps1_odps_v110_fields'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE = 'ontology_lint_decisions'
# An earlier draft of this revision created it; the unique key already serves it.
_OLD_INDEX = 'ix_ontology_lint_decisions_model'


def _has_table(bind) -> bool:
    return _TABLE in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    if _has_table(op.get_bind()):
        return
    op.create_table(
        _TABLE,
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


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        return
    if _OLD_INDEX in {index['name'] for index in sa.inspect(bind).get_indexes(_TABLE)}:
        op.drop_index(_OLD_INDEX, table_name=_TABLE)
    op.drop_table(_TABLE)
