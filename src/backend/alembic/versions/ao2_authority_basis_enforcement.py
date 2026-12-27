"""Authority Resolution — tunable policy-basis enforcement (ARF 1.2.0 beta, #1294 author feedback A1)

Revision ID: ao2_authority_basis_enforcement
Revises: ao1_authority_adm_schema
Create Date: 2026-12-07

The app setting ``authority_basis_enforcement`` (off | conditional | strict, default
conditional) decides what an expired, not-yet-valid or superseded policy reference does to
a decision. An Admin can override it per Authority Relation, and a recorded exception lets
the ``confirm_basis_exception`` duty be fulfilled.

Upgrade
- Adds ``authority_relations.authority_basis_enforcement`` (nullable: NULL = the app setting)
  and ``authority_relations.basis_exception`` (JSON, the recorded exception, nullable).
- No data is rewritten. Existing ARs have no override and no exception, so they follow the
  app setting, which defaults to conditional.

Downgrade
- Drops both columns. Recorded exceptions are lost on downgrade.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'ao2_authority_basis_enforcement'
down_revision: Union[str, None] = 'ao1_authority_adm_schema'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('authority_relations', sa.Column('authority_basis_enforcement', sa.String(), nullable=True))
    op.add_column('authority_relations', sa.Column('basis_exception', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('authority_relations', 'basis_exception')
    op.drop_column('authority_relations', 'authority_basis_enforcement')
