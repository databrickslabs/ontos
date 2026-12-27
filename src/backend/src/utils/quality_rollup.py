"""The quality rollup: how measurements combine into scores (#1102).

Pure functions over measurement rows (anything with ``entity_type``,
``entity_id``, ``dimension``, ``source``, ``score_percent``, ``measured_at`` and
``check_id``). The rule, documented in ``docs/handbook/data-quality.md#rollup``:

1. **Latest.** Per entity, source, dimension and rule (``check_id``, #898; none
   for a measurement of no rule), only the latest measurement counts. Rows of
   the same moment are averaged.
2. **A source's score** for a dimension of an entity is the average of its
   latest values (one per rule).
3. **A dimension's score** is the average of those source scores, over the
   entities and sources: each source counts once per entity, however many rules
   it reports. One engine reporting a dimension doesn't hide another's value.
4. **By source**: a source's average over its (entity, dimension) scores.
5. **Overall**: the average of the dimension scores.

``combine_sources`` is step 3's combination; it is the one place to change it
(e.g. to the worst value).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from statistics import fmean
from typing import Any, Dict, Iterable, List, Optional, Tuple


@dataclass
class Rollup:
    overall: float = 0.0
    by_dimension: Dict[str, float] = field(default_factory=dict)
    by_source: Dict[str, float] = field(default_factory=dict)
    latest: Optional[Any] = None
    latest_source: Optional[str] = None  # the source of the latest measurement


def combine_sources(scores: Dict[Any, float]) -> float:
    """A dimension's score from its source scores: their average, each source
    (per entity) counting once."""
    return round(fmean(scores.values()), 2) if scores else 0.0


def comparable(moment):
    """A moment as naive UTC: SQLite drops the time zone, Postgres keeps it."""
    if moment is not None and getattr(moment, 'tzinfo', None) is not None:
        return moment.replace(tzinfo=None) - moment.utcoffset()
    return moment


def _key(row) -> Tuple:
    # no rule: None or '' alike. A row whose rule was deleted counts here too
    # (its check_id is cleared, so it no longer has a rule key)
    return (row.entity_type, row.entity_id, row.source, row.dimension, getattr(row, 'check_id', None) or None)


def latest_rows(rows: Iterable[Any]) -> List[Any]:
    """Step 1: the latest rows per (entity, source, dimension, rule), ties kept."""
    latest: Dict[Tuple, List[Any]] = {}
    for row in rows:
        kept = latest.get(_key(row))
        moment = comparable(row.measured_at)
        if kept is None or moment > comparable(kept[0].measured_at):
            latest[_key(row)] = [row]
        elif moment == comparable(kept[0].measured_at):
            kept.append(row)
    return [row for kept in latest.values() for row in kept]


def rollup(rows: Iterable[Any]) -> Rollup:
    """The scores of measurement rows, by the rule above."""
    rows = latest_rows(rows)
    if not rows:
        return Rollup()

    # per (entity, source, dimension, rule): the average of its tied latest rows
    per_rule: Dict[Tuple, List[float]] = {}
    for row in rows:
        per_rule.setdefault(_key(row), []).append(row.score_percent)
    # step 2: per (entity, source, dimension), the average over its rules
    per_source: Dict[Tuple, List[float]] = {}
    for (entity_type, entity_id, source, dimension, _rule), scores in per_rule.items():
        per_source.setdefault((entity_type, entity_id, source, dimension), []).append(fmean(scores))

    # step 3: per dimension, the sources (per entity) combined; step 4: by source
    by_dimension_sources: Dict[str, Dict[Tuple, float]] = {}
    by_source_scores: Dict[str, List[float]] = {}
    for (entity_type, entity_id, source, dimension), scores in per_source.items():
        score = fmean(scores)
        by_dimension_sources.setdefault(dimension, {})[(entity_type, entity_id, source)] = score
        by_source_scores.setdefault(source, []).append(score)

    by_dimension = {dim: combine_sources(scores) for dim, scores in by_dimension_sources.items()}
    by_source = {src: round(fmean(scores), 2) for src, scores in by_source_scores.items()}
    overall = round(fmean(by_dimension.values()), 2)
    # On equal times the later written row, as the asset's last run (entity_dict_builder)
    newest = max(rows, key=lambda row: (comparable(row.measured_at) or datetime.min,
                                        comparable(getattr(row, 'updated_at', None)) or datetime.min))
    return Rollup(overall=overall, by_dimension=by_dimension, by_source=by_source,
                  latest=newest.measured_at, latest_source=newest.source)
