"""quality rule model: metric, arguments and origin on quality checks (#1101)

Adds to ``data_contract_quality_checks``:

* ``metric``: the ODCS v3.1.0+ library metric (``nullValues`` ...). ODCS
  imports stored it in the free-text ``rule`` column.
* ``arguments``: the ODCS library ``arguments`` object, as JSON text.
* ``origin``: who produced the rule (``contract``, ``ontology``, ``suggestion``,
  ``profiling``). Existing rows get ``contract``: nothing recorded where they
  came from, and they are the contract's rules now.

Backfill: a library rule whose ``rule`` is an ODCS metric (any letter case) or a
name of the alias table (``docs/handbook/data-quality.md#rule-names``) gets that
metric. ``rule`` is kept as it is (it is the legacy name the page shows), and no
operator is changed. Rows that already have a metric are left alone, so a second
run changes nothing.

Downgrade: from this revision on, an ODCS v3.1/v3.2 import and a form rule with
only a metric store it in ``metric`` with ``rule`` NULL; the code before this
revision reads a library rule's metric from ``rule``. So the downgrade first
copies ``metric`` into ``rule`` where ``rule`` is NULL, then drops the columns.
``arguments`` (e.g. the valid values of an ``invalidValues`` rule) and ``origin``
have no column before this revision and are lost on downgrade.

The alias table is copied here as it was when this revision was written; the
app's table (``src/utils/quality_rule_model.py``) may grow later.

Revision ID: dq1_quality_rule_model
Revises: ap1_team_override_role_id
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'dq1_quality_rule_model'
down_revision: Union[str, None] = 'ap1_team_override_role_id'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = 'data_contract_quality_checks'

# Frozen copy (2026-12-27) of ODCS_METRICS and RULE_ALIASES
_METRICS = ('nullValues', 'missingValues', 'invalidValues', 'duplicateValues', 'rowCount')
_ALIASES = {
    'nullCheck': 'nullValues',
    'nullCount': 'nullValues',
    'notNull': 'nullValues',
    'not_null': 'nullValues',
    'is_not_null': 'nullValues',
    'duplicateCount': 'duplicateValues',
    'unique': 'duplicateValues',
    'is_unique': 'duplicateValues',
    'validValues': 'invalidValues',
    'rowCountCheck': 'rowCount',
}
BACKFILL = {
    **{name.lower(): metric for name, metric in _ALIASES.items()},
    **{metric.lower(): metric for metric in _METRICS},
}


def _columns(bind) -> set:
    return {c['name'] for c in sa.inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    present = _columns(bind)
    if 'metric' not in present:
        op.add_column(_TABLE, sa.Column('metric', sa.String(), nullable=True))
    if 'arguments' not in present:
        op.add_column(_TABLE, sa.Column('arguments', sa.Text(), nullable=True))
    if 'origin' not in present:
        op.add_column(_TABLE, sa.Column('origin', sa.String(), nullable=False,
                                        server_default='contract'))

    checks = sa.table(_TABLE, sa.column('rule', sa.String()), sa.column('metric', sa.String()),
                      sa.column('type', sa.String()))
    for lowered, metric in BACKFILL.items():
        bind.execute(
            checks.update()
            .where(checks.c.metric.is_(None))
            .where(checks.c.type == 'library')
            .where(sa.func.lower(sa.func.trim(checks.c.rule)) == lowered)
            .values(metric=metric)
        )


def downgrade() -> None:
    bind = op.get_bind()
    present = _columns(bind)
    if 'metric' in present:
        # keep the metric of rules written after the upgrade, where the old code reads it
        checks = sa.table(_TABLE, sa.column('rule', sa.String()), sa.column('metric', sa.String()))
        bind.execute(
            checks.update()
            .where(checks.c.rule.is_(None))
            .where(checks.c.metric.isnot(None))
            .values(rule=checks.c.metric)
        )
    for column in ('origin', 'arguments', 'metric'):
        if column in present:
            with op.batch_alter_table(_TABLE) as batch:
                batch.drop_column(column)
