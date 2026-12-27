"""quality measurements per run of a source (#1102)

Adds to ``quality_items``:

* ``external_run_id``: the source's run. A measurement with one is upserted per
  (entity, source, dimension, rule): a re-post of the run changes nothing, a
  newer run updates it in place (``QualityManager``).
* ``ux_quality_items_run``: a unique index on (entity_type, entity_id, source,
  dimension, coalesce(check_id, ''), external_run_id), so a run can't get a
  second row for a rule even in a race. It holds the rows with a run id that
  name a rule, or that never named one (no ``check_fingerprint``). A row whose
  rule was deleted (``check_id`` cleared by ``ON DELETE SET NULL``, the rule's
  fingerprint kept) leaves the index: one run measures several rules, and their
  rows would otherwise collide once their rules are gone, failing the delete or
  the contract save that recreates the rules.

Existing rows have no run id: they are not in the index and stay as they are, so
nothing is backfilled. The downgrade drops the index and the column. Each step
checks what is there, so a second run changes nothing; an index of an earlier
draft of this revision (keyed on the cleared link) is built again.

Revision ID: dq3_quality_item_runs
Revises: dq2_quality_item_links
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'dq3_quality_item_runs'
down_revision: Union[str, None] = 'dq2_quality_item_links'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = 'quality_items'
_INDEX = 'ux_quality_items_run'
# The same predicate as the model's (db_models/quality.py)
_WHERE = sa.text('external_run_id IS NOT NULL AND (check_id IS NOT NULL OR check_fingerprint IS NULL)')


def _state(bind):
    inspector = sa.inspect(bind)
    columns = {c['name'] for c in inspector.get_columns(_TABLE)}
    indexes = {i['name'] for i in inspector.get_indexes(_TABLE)}
    return columns, indexes


def _index_definition(bind) -> str:
    if bind.dialect.name == 'postgresql':
        sql = ('SELECT indexdef FROM pg_indexes WHERE schemaname = current_schema() '
               'AND tablename = :table AND indexname = :index')
    else:
        sql = "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :table AND name = :index"
    return bind.execute(sa.text(sql), {'table': _TABLE, 'index': _INDEX}).scalar() or ''


def upgrade() -> None:
    bind = op.get_bind()
    columns, indexes = _state(bind)
    if 'external_run_id' not in columns:
        op.add_column(_TABLE, sa.Column('external_run_id', sa.String(255), nullable=True))
    if _INDEX in indexes and 'check_fingerprint' not in _index_definition(bind):
        op.drop_index(_INDEX, table_name=_TABLE)  # an earlier draft's index
        indexes.discard(_INDEX)
    if _INDEX not in indexes:
        op.create_index(
            _INDEX, _TABLE,
            ['entity_type', 'entity_id', 'source', 'dimension', sa.text("coalesce(check_id, '')"),
             'external_run_id'],
            unique=True, postgresql_where=_WHERE, sqlite_where=_WHERE,
        )


def downgrade() -> None:
    columns, indexes = _state(op.get_bind())
    if _INDEX in indexes:
        op.drop_index(_INDEX, table_name=_TABLE)
    if 'external_run_id' in columns:
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_column('external_run_id')
