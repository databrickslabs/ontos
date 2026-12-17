"""Maturity scorecard of table and view assets, from their latest snapshots.

Nothing is evaluated on read. The population is the table, view and metric view assets
that pass the filters and that the caller may read; each one is matched with its latest
maturity snapshot (newest ``evaluated_at``, ties by id, picked in SQL). Tallies are
taken in one pass over those rows.

- An asset without a snapshot, or whose latest snapshot was taken with no levels
  defined, is "never evaluated", apart from "below the first level" (evaluated,
  no level reached).
- Domain, catalog and schema groups: an asset with several domains counts once in each
  domain group and once in the totals. Catalog and schema come from the location with
  the prefix rule of the bulk evaluation (``catalog.schema.name``, case-insensitive).
- Top failing gates are those of the asset's *next* level (the first level above the one
  it reached), read from the gate results stored in its snapshot. Only required gates
  count; a gate that could not be evaluated is counted apart, never as failed or passed.
"""
import csv
import io
import json
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.controller.entity_dict_builder import MATURITY_ASSET_TYPES
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.data_domains import DataDomain
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.models.maturity_scorecard import (
    MaturityScorecard,
    ScorecardCounts,
    ScorecardFailingGate,
    ScorecardGroup,
    ScorecardLevelCount,
)
from src.repositories.maturity_repository import maturity_repo

logger = get_logger(__name__)

GROUP_BY_VALUES = ("domain", "catalog", "schema")
EXPORT_KINDS = ("breakdown", "work-list")
MAX_TOP_FAILING_GATES = 20
DEFAULT_GROUP_LIMIT = 100
MAX_GROUP_LIMIT = 1000


class ScorecardParamError(CodedValueError):
    """A scorecard filter or parameter is not valid."""
    code = "maturity_scorecard_param_invalid"


class ScorecardExportKindUnsupportedError(CodedValueError):
    """An export kind that isn't available yet."""
    code = "maturity_scorecard_export_kind_unsupported"


@dataclass(frozen=True)
class ScorecardFilter:
    domain: Optional[str] = None
    catalog: Optional[str] = None
    schema_name: Optional[str] = None
    owner: Optional[str] = None
    asset_type: Optional[str] = None


def normalize_filter(
    *, domain: Optional[str] = None, catalog: Optional[str] = None,
    schema_name: Optional[str] = None, owner: Optional[str] = None,
    asset_type: Optional[str] = None,
) -> ScorecardFilter:
    """Validate the filters; empty values mean no filter."""
    def clean(value: Optional[str]) -> Optional[str]:
        return (value or "").strip() or None

    cat, sch = clean(catalog), clean(schema_name)
    if sch and not cat:
        raise ScorecardParamError("A schema filter needs a catalog.", param="schema")
    for part in (cat, sch):
        if part and ("." in part or "`" in part):
            raise ScorecardParamError(
                "A catalog or schema name has no dots or backticks.", param="catalog",
            )
    kind = clean(asset_type)
    if kind:
        canonical = {name.lower().replace(" ", "_"): name for name in MATURITY_ASSET_TYPES}
        found = canonical.get(kind.lower().replace(" ", "_"))
        if found is None:
            raise ScorecardParamError(
                "The asset type is a table, a view or a metric view.", param="asset_type",
            )
        kind = found
    return ScorecardFilter(
        domain=clean(domain), catalog=cat, schema_name=sch, owner=clean(owner),
        asset_type=kind,
    )


def validate_group_by(group_by: Optional[str]) -> Optional[str]:
    if not group_by:
        return None
    if group_by not in GROUP_BY_VALUES:
        raise ScorecardParamError(
            "group_by is domain, catalog or schema.", param="group_by",
        )
    return group_by


def _location_parts(location: Optional[str]) -> List[str]:
    return [p for p in (location or "").lower().split(".")] if location else []


def catalog_of(location: Optional[str]) -> Optional[str]:
    parts = _location_parts(location)
    return parts[0] if len(parts) >= 2 and parts[0] else None


def schema_of(location: Optional[str]) -> Optional[str]:
    parts = _location_parts(location)
    return f"{parts[0]}.{parts[1]}" if len(parts) >= 3 and parts[0] and parts[1] else None


def _population(
    db: Session, flt: ScorecardFilter, restrict_ids: Optional[Set[str]],
) -> Dict[str, Optional[str]]:
    """``{asset_id: location}`` of the assets in the filter that the caller may read."""
    types = (flt.asset_type,) if flt.asset_type else MATURITY_ASSET_TYPES
    query = (
        db.query(AssetDb.id, AssetDb.location)
        .join(AssetTypeDb, AssetDb.asset_type_id == AssetTypeDb.id)
        .filter(AssetTypeDb.name.in_(types))
    )
    if flt.catalog:
        prefix = f"{flt.catalog}."
        if flt.schema_name:
            prefix += f"{flt.schema_name}."
        query = query.filter(
            func.lower(AssetDb.location).startswith(prefix.lower(), autoescape=True)
        )
    ids = {str(r.id): r.location for r in query.all()}
    if restrict_ids is not None:
        ids = {i: loc for i, loc in ids.items() if i in restrict_ids}
    if flt.domain:
        in_domain = {
            r.entity_id for r in db.query(EntityDomainAssociationDb.entity_id).filter(
                EntityDomainAssociationDb.entity_type == "asset",
                EntityDomainAssociationDb.domain_id == flt.domain,
            ).all()
        }
        ids = {i: loc for i, loc in ids.items() if i in in_domain}
    if flt.owner:
        owned = {
            r.object_id for r in db.query(BusinessOwnerDb.object_id).filter(
                BusinessOwnerDb.object_type == "asset",
                BusinessOwnerDb.user_email == flt.owner,
                BusinessOwnerDb.is_active.is_(True),
            ).all()
        }
        ids = {i: loc for i, loc in ids.items() if i in owned}
    return ids


class _Tally:
    """Counts of one scope, filled one asset at a time."""

    def __init__(self) -> None:
        self.total = 0
        self.never = 0
        self.below = 0
        self.by_level: Counter = Counter()

    def add(self, achieved: Optional[int], evaluated: bool) -> None:
        self.total += 1
        if not evaluated:
            self.never += 1
        elif achieved is None:
            self.below += 1
        else:
            self.by_level[achieved] += 1

    def counts(self, levels: Sequence[ScorecardLevelCount]) -> Dict[str, Any]:
        at_or_above = sum(self.by_level.values())
        return {
            "total": self.total,
            "evaluated": self.total - self.never,
            "never_evaluated": self.never,
            "below_first_level": self.below,
            "at_or_above_first_level": at_or_above,
            "pct_at_or_above_first_level": (
                round(100.0 * at_or_above / self.total, 1) if self.total else None
            ),
            "levels": [lvl.model_copy(update={"count": self.by_level.get(lvl.level_order, 0)})
                       for lvl in levels],
        }


def _level_columns(db: Session, snapshots: Dict[str, tuple]) -> List[ScorecardLevelCount]:
    """Configured asset levels, plus levels only the snapshots know (since deleted)."""
    configured = maturity_repo.get_all_ordered(db, entity_type="Asset")
    levels = [
        ScorecardLevelCount(level_order=lv.level_order, name=lv.name, color=lv.color)
        for lv in configured
    ]
    known = {lv.level_order for lv in levels}
    for order, name, _ in snapshots.values():
        if order is not None and order not in known:
            known.add(order)
            levels.append(ScorecardLevelCount(level_order=order, name=name or str(order)))
    return sorted(levels, key=lambda lv: lv.level_order)


def _group_keys(
    group_by: str, asset_id: str, location: Optional[str],
    domains_of: Dict[str, List[str]],
) -> List[Optional[str]]:
    if group_by == "domain":
        return list(domains_of.get(asset_id) or [None])
    if group_by == "catalog":
        return [catalog_of(location)]
    return [schema_of(location)]


def _domains_of(db: Session, asset_ids: Iterable[str]) -> Dict[str, List[str]]:
    wanted = set(asset_ids)
    found: Dict[str, List[str]] = {}
    rows = db.query(
        EntityDomainAssociationDb.entity_id, EntityDomainAssociationDb.domain_id,
    ).filter(EntityDomainAssociationDb.entity_type == "asset").all()
    for entity_id, domain_id in rows:
        if entity_id in wanted:
            found.setdefault(entity_id, []).append(domain_id)
    return found


def _parse_gates(raw: Optional[str]) -> List[Dict[str, Any]]:
    try:
        data = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return [g for g in data if isinstance(g, dict)] if isinstance(data, list) else []


def _top_failing_gates(
    db: Session, population: Dict[str, Optional[str]], levels: Sequence[ScorecardLevelCount],
) -> List[ScorecardFailingGate]:
    """Required gates of each asset's next level, by how many assets they fail."""
    if not levels:
        return []
    top_order = levels[-1].level_order
    latest = maturity_repo.latest_gate_results(
        db, entity_type="Asset", below_level_order=top_order,
    )
    failing: Counter = Counter()
    unknown: Counter = Counter()
    meta: Dict[Any, Dict[str, Any]] = {}
    for asset_id, (achieved, raw) in latest.items():
        if asset_id not in population:
            continue
        gates = _parse_gates(raw)
        above = [g.get("level_order") for g in gates
                 if isinstance(g.get("level_order"), int)
                 and (achieved is None or g["level_order"] > achieved)]
        if not above:
            continue
        next_order = min(above)
        for gate in gates:
            if gate.get("level_order") != next_order or not gate.get("required", True):
                continue
            if gate.get("passed"):
                continue
            key = (gate.get("policy_id") or gate.get("gate_id"), next_order)
            meta.setdefault(key, {"name": gate.get("policy_name") or "",
                                  "level_name": gate.get("level_name")})
            if gate.get("evaluated", True) is False:
                unknown[key] += 1
            else:
                failing[key] += 1
    keys = set(failing) | set(unknown)
    ranked = sorted(keys, key=lambda k: (-failing[k], -unknown[k], k[1], str(k[0])))
    return [
        ScorecardFailingGate(
            policy_id=str(key[0]) if key[0] is not None else None,
            name=meta[key]["name"], level_order=key[1], level_name=meta[key]["level_name"],
            failing_assets=failing[key], not_evaluated_assets=unknown[key],
        )
        for key in ranked[:MAX_TOP_FAILING_GATES]
    ]


def build_scorecard(
    db: Session, flt: ScorecardFilter, *, restrict_ids: Optional[Set[str]] = None,
    group_by: Optional[str] = None, skip: int = 0, limit: int = DEFAULT_GROUP_LIMIT,
    with_gates: bool = True,
) -> MaturityScorecard:
    """The scorecard of the readable assets in the filter.

    ``restrict_ids``: when not None, the ids of the assets the caller may read.
    ``limit``/``skip`` page the groups (largest first); ``group_total`` is their count.
    """
    population = _population(db, flt, restrict_ids)
    snapshots = maturity_repo.latest_snapshot_levels(db, entity_type="Asset")
    levels = _level_columns(db, snapshots)
    domains = _domains_of(db, population) if group_by == "domain" else {}

    overall = _Tally()
    groups: Dict[Optional[str], _Tally] = {}
    for asset_id, location in population.items():
        order, _name, total_levels = snapshots.get(asset_id, (None, None, 0))
        evaluated = bool(total_levels and total_levels > 0)
        overall.add(order if evaluated else None, evaluated)
        if group_by:
            for key in _group_keys(group_by, asset_id, location, domains):
                groups.setdefault(key, _Tally()).add(order if evaluated else None, evaluated)

    result = MaturityScorecard(
        has_levels=bool(levels), group_by=group_by, **overall.counts(levels),
    )
    if group_by:
        labels = _domain_labels(db, groups) if group_by == "domain" else {}
        ordered = sorted(groups.items(), key=lambda kv: (-kv[1].total, str(kv[0] or "")))
        result.group_total = len(ordered)
        page = ordered[max(skip, 0):max(skip, 0) + max(limit, 0)]
        result.groups = [
            ScorecardGroup(key=key, label=labels.get(key, key), **tally.counts(levels))
            for key, tally in page
        ]
    if with_gates:
        result.top_failing_gates = _top_failing_gates(db, population, levels)
    return result


def _domain_labels(db: Session, groups: Dict[Optional[str], Any]) -> Dict[str, str]:
    ids = [k for k in groups if k]
    if not ids:
        return {}
    return {d.id: d.name for d in db.query(DataDomain.id, DataDomain.name)
            .filter(DataDomain.id.in_(ids)).all()}


# --- CSV ----------------------------------------------------------------------------

def _csv_cell(value: Any) -> Any:
    """Keep a spreadsheet from running a text cell as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def breakdown_csv(card: MaturityScorecard) -> str:
    """The breakdown as CSV: one row per group, or one row for the whole filter."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    level_names = [lv.name for lv in card.levels]
    writer.writerow(
        ["group_by", "key", "label", "total", "never_evaluated", "below_first_level",
         *[_csv_cell(n) for n in level_names], "at_or_above_first_level",
         "pct_at_or_above_first_level"]
    )
    rows: List[ScorecardCounts] = list(card.groups) if card.group_by else [card]
    for row in rows:
        key = getattr(row, "key", None)
        label = getattr(row, "label", None)
        writer.writerow(
            [card.group_by or "", _csv_cell(key or ""), _csv_cell(label or ""),
             row.total, row.never_evaluated, row.below_first_level,
             *[lv.count for lv in row.levels], row.at_or_above_first_level,
             "" if row.pct_at_or_above_first_level is None
             else row.pct_at_or_above_first_level]
        )
    return buf.getvalue()
