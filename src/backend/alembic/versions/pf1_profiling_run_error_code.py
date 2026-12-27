"""why the app ended a DQX profiling run (#72)

Adds ``data_profiling_runs.error_code``: the code of the reason when the app,
not the profiling job, ended a run (the job couldn't be started, never got a
job run, its job run failed or was cancelled, or Databricks no longer reports
it). The UI translates it; ``error_message`` keeps the English text.

Existing runs keep their status and message and get no code. A run left in
progress by the old code is ended the next time the contract's runs are read.
The downgrade drops the column. Each step checks what is there, so a second
run changes nothing.

Revision ID: pf1_profiling_run_error_code
Revises: ap1_team_override_role_id
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'pf1_profiling_run_error_code'
down_revision: Union[str, None] = 'ap1_team_override_role_id'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = 'data_profiling_runs'


def _columns(bind):
    return {c['name'] for c in sa.inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    if 'error_code' not in _columns(op.get_bind()):
        op.add_column(_TABLE, sa.Column('error_code', sa.String(64), nullable=True))


def downgrade() -> None:
    if 'error_code' in _columns(op.get_bind()):
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_column('error_code')
