"""one open before_publish gate run per gate, entity and version (#996)

Two publications of the same entity at the same time could both find no run of a
``before_publish`` gate and both start one: two runs, two approval requests. A
gate run now stores the entity and version it is for in ``gate_key`` (None for
every other run), and a partial unique index allows one open run (pending,
running or paused) per gate and key. The second publication's insert fails, and
it reuses the first run. Existing runs keep ``gate_key`` None (none of them is
reused: they have no gate definition digest either). Schema only.

Revision ID: t4_gate_open_run_unique
Revises: t3_before_publish_inactive
Create Date: 2026-12-13 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 't4_gate_open_run_unique'
down_revision: Union[str, Sequence[str], None] = 't3_before_publish_inactive'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# As the model's (db_models/process_workflows.py, OPEN_GATE_RUN_PREDICATE)
_OPEN = "gate_key IS NOT NULL AND status IN ('pending', 'running', 'paused')"


def upgrade() -> None:
    op.add_column('workflow_executions', sa.Column('gate_key', sa.String(512), nullable=True))
    op.create_index(
        'uq_wf_exec_open_gate_run', 'workflow_executions', ['workflow_id', 'gate_key'],
        unique=True, postgresql_where=sa.text(_OPEN), sqlite_where=sa.text(_OPEN),
    )


def downgrade() -> None:
    op.drop_index('uq_wf_exec_open_gate_run', table_name='workflow_executions')
    op.drop_column('workflow_executions', 'gate_key')
