"""quality check runs of authored rules (#2236)

Adds to ``data_quality_check_runs`` (all nullable, shared with #1110):

* ``source``: what ran the checks: ``dqx`` for the authored rules; none for the
  built-in property checks the job ran before (and still runs);
* ``external_run_id``: the source's run, for ``dqx`` the Databricks job run id;
* ``error_code``: why the app ended a run (job failed, cancelled, lost ...);
* ``triggered_by``: who started an on-demand run;
* ``ux_dq_check_runs_external``: a unique index on (contract_id, source,
  external_run_id) for rows with a run id, so a job run that runs again (a
  repair) can't give a contract a second run.

and to ``data_quality_check_results``:

* ``check_id``: the rule (``data_contract_quality_checks``) a result is of; none
  for the built-in checks. Not a foreign key: results are history and keep the
  id when a rule is deleted, like the measurements' ``check_fingerprint``.

Existing rows keep nulls: nothing is backfilled. The downgrade drops the index
and the columns. Each step checks what is there, so a second run changes nothing.

Revision ID: dq4_quality_check_run_source
Revises: dq3_quality_item_runs
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'dq4_quality_check_run_source'
down_revision: Union[str, None] = 'dq3_quality_item_runs'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_RUNS = 'data_quality_check_runs'
_RESULTS = 'data_quality_check_results'
_INDEX = 'ux_dq_check_runs_external'
_WHERE = sa.text('external_run_id IS NOT NULL')

_RUN_COLUMNS = (
    ('source', sa.String(32)),
    ('external_run_id', sa.String(255)),
    ('error_code', sa.String(64)),
    ('triggered_by', sa.String()),
)
_RESULT_COLUMNS = (
    ('check_id', sa.String()),
)


def _columns(bind, table):
    return {c['name'] for c in sa.inspect(bind).get_columns(table)}


def _indexes(bind, table):
    return {i['name'] for i in sa.inspect(bind).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table, wanted in ((_RUNS, _RUN_COLUMNS), (_RESULTS, _RESULT_COLUMNS)):
        present = _columns(bind, table)
        for name, kind in wanted:
            if name not in present:
                op.add_column(table, sa.Column(name, kind, nullable=True))
    if _INDEX not in _indexes(bind, _RUNS):
        op.create_index(_INDEX, _RUNS, ['contract_id', 'source', 'external_run_id'],
                        unique=True, postgresql_where=_WHERE, sqlite_where=_WHERE)


def downgrade() -> None:
    bind = op.get_bind()
    if _INDEX in _indexes(bind, _RUNS):
        op.drop_index(_INDEX, table_name=_RUNS)
    for table, wanted in ((_RESULTS, _RESULT_COLUMNS), (_RUNS, _RUN_COLUMNS)):
        present = _columns(bind, table)
        drop = [name for name, _kind in wanted if name in present]
        if drop:
            with op.batch_alter_table(table) as batch:
                for name in drop:
                    batch.drop_column(name)
