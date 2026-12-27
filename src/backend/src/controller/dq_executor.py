"""Executors of authored quality rules (#2236).

An ``Executor`` runs the translated rules (``odcs_dqx_translator``) of one table
and says, per rule, how many rows failed. ``DqxExecutor`` is the only one: it
runs the checks with DQX's ``apply_checks_by_metadata``. Another engine (native
Spark SQL, Great Expectations, Soda) is another ``Executor``.

DQX and Spark are imported when a ``DqxExecutor`` runs, in the job; the backend
never imports them. The counting of results (``outcomes``) is pure.

A rule fails on the rows that any of its checks flags (``_errors`` and
``_warnings``, each row once). A dataset-level check (``sql_query``,
``is_aggr_*``) flags every row when it fails, so such a rule fails on all rows.
DQX marks a check it could not evaluate (a missing column, an unsafe filter) as
``skipped``: the rule then has an error, not a result.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence, Tuple

from src.common.logging import get_logger
from src.utils.odcs_dqx_translator import TranslatedRule

logger = get_logger(__name__)

# why a rule has no result
OUTCOME_TABLE_UNREADABLE = 'dq_table_unreadable'
OUTCOME_CHECK_FAILED = 'dq_check_failed_to_run'
OUTCOME_CHECK_SKIPPED = 'dq_check_skipped'
OUTCOME_CODES = (OUTCOME_TABLE_UNREADABLE, OUTCOME_CHECK_FAILED, OUTCOME_CHECK_SKIPPED)

# DQX's result columns (``databricks.labs.dqx.reporting_columns``)
ERRORS_COLUMN = '_errors'
WARNINGS_COLUMN = '_warnings'
ROW_ID_COLUMN = '_ontos_row'
_MESSAGE_LIMIT = 500


@dataclass
class RuleOutcome:
    """One rule's result on its table."""

    check_id: Optional[str]
    fingerprint: str
    table: str
    kind: str                    # the metric, 'sql' or the custom check's function
    total_rows: int = 0
    failed_rows: int = 0
    error_code: Optional[str] = None
    message: Optional[str] = None

    @property
    def passed(self) -> bool:
        return self.error_code is None and self.failed_rows == 0

    @property
    def score_percent(self) -> Optional[float]:
        """Share of the table's rows the rule passes; none when it has no result.
        An empty table passes a rule that flags no row."""
        if self.error_code is not None:
            return None
        if self.total_rows <= 0:
            return 100.0 if self.failed_rows == 0 else 0.0
        failed = min(self.failed_rows, self.total_rows)
        return round(100.0 * (self.total_rows - failed) / self.total_rows, 2)


class Executor(Protocol):
    """Runs the translated rules of one table."""

    source: str  # the measurements' source, e.g. 'dqx'

    def run_table(self, table: str, rules: Sequence[TranslatedRule]) -> List[RuleOutcome]:
        ...


def rule_kind(rule: TranslatedRule) -> str:
    meta = rule.checks[0].get('user_metadata', {}) if rule.checks else {}
    return meta.get('metric') or meta.get('function') or meta.get('rule_type') or 'rule'


def outcomes(table: str, rules: Sequence[TranslatedRule], total_rows: int,
             flagged: Dict[str, Tuple[int, bool, Optional[str]]]) -> List[RuleOutcome]:
    """Each rule's outcome from what the checks flagged: ``{check_id: (failed rows,
    skipped, message)}`` (a rule flagged nowhere passed)."""
    out = []
    for rule in rules:
        failed, skipped, message = flagged.get(rule.check_id or '', (0, False, None))
        outcome = RuleOutcome(check_id=rule.check_id, fingerprint=rule.fingerprint, table=table,
                              kind=rule_kind(rule), total_rows=total_rows, failed_rows=int(failed or 0))
        if skipped:
            outcome.error_code = OUTCOME_CHECK_SKIPPED
            outcome.message = (message or 'DQX could not evaluate the check.')[:_MESSAGE_LIMIT]
            outcome.failed_rows = 0
        elif outcome.failed_rows:
            outcome.message = (message or '')[:_MESSAGE_LIMIT] or None
        out.append(outcome)
    return out


def failed_outcomes(table: str, rules: Iterable[TranslatedRule], code: str, message: str) -> List[RuleOutcome]:
    return [RuleOutcome(check_id=r.check_id, fingerprint=r.fingerprint, table=table, kind=rule_kind(r),
                        error_code=code, message=message[:_MESSAGE_LIMIT]) for r in rules]


class DqxExecutor:
    """Runs checks with DQX (``DQEngine.apply_checks_by_metadata``) on Spark."""

    source = 'dqx'

    def __init__(self, spark: Any, workspace_client: Any, engine: Any = None):
        self._spark = spark
        self._ws = workspace_client
        self._engine = engine

    def _dq_engine(self):
        if self._engine is None:
            from databricks.labs.dqx.engine import DQEngine  # the job's environment only
            self._engine = DQEngine(self._ws, spark=self._spark)
        return self._engine

    def _flagged(self, df: Any, checks: List[Dict[str, Any]]) -> Dict[str, Tuple[int, bool, Optional[str]]]:
        """``{check_id: (failed rows, skipped, a message)}`` of one application."""
        from pyspark.sql import functions as F

        checked = self._dq_engine().apply_checks_by_metadata(
            df.withColumn(ROW_ID_COLUMN, F.monotonically_increasing_id()), checks)
        # one explode of both columns: the row id is computed once per row
        kind = checked.schema[ERRORS_COLUMN].dataType
        both = F.concat(F.coalesce(F.col(ERRORS_COLUMN), F.array().cast(kind)),
                        F.coalesce(F.col(WARNINGS_COLUMN), F.array().cast(kind)))
        issues = checked.select(ROW_ID_COLUMN, F.explode(both).alias('issue'))
        fields = set(kind.elementType.fieldNames())
        skipped = F.coalesce(F.col('issue.skipped'), F.lit(False)) if 'skipped' in fields else F.lit(False)
        rows = (issues
                .select(ROW_ID_COLUMN, F.col('issue.user_metadata').getItem('check_id').alias('check_id'),
                        skipped.alias('skipped'), F.col('issue.message').alias('message'))
                .groupBy('check_id')
                .agg(F.countDistinct(F.when(~F.col('skipped'), F.col(ROW_ID_COLUMN))).alias('failed'),
                     F.max(F.col('skipped').cast('int')).alias('skipped'),
                     F.first('message', ignorenulls=True).alias('message'))
                .collect())
        return {r['check_id']: (int(r['failed'] or 0), bool(r['skipped']), r['message']) for r in rows}

    def run_table(self, table: str, rules: Sequence[TranslatedRule]) -> List[RuleOutcome]:
        rules = [r for r in rules if r.checks]
        if not rules:
            return []
        try:
            df = self._spark.table(table)
            total = df.count()
        except Exception as e:
            logger.warning('Could not read %s: %s', table, type(e).__name__)
            return failed_outcomes(table, rules, OUTCOME_TABLE_UNREADABLE, f'Could not read the table: {e}')
        try:
            return outcomes(table, rules, total, self._flagged(df, [c for r in rules for c in r.checks]))
        except Exception:
            logger.warning('The checks of %s failed together; running them one rule at a time', table,
                           exc_info=True)
        out: List[RuleOutcome] = []
        for rule in rules:
            try:
                out.extend(outcomes(table, [rule], total, self._flagged(df, list(rule.checks))))
            except Exception as e:
                logger.warning('Rule %s on %s failed to run: %s', rule.check_id, table, type(e).__name__)
                out.extend(failed_outcomes(table, [rule], OUTCOME_CHECK_FAILED, f'The check failed to run: {e}'))
        return out
