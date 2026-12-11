"""Downstream Use between assets: which assets read which (GLOSSARY.md).

A Downstream Use is stored as a ``consumesFrom`` entity relationship from the
asset that reads (a dashboard, report, Genie Agent, notebook) to the asset it
reads (a table, view or metric view). It is linked from both sides, so the
order assets are imported in doesn't matter:

- **A consumer is imported** (``record_reads``): it records the platform names
  of what it reads on itself (``properties.reads``) and is linked to those of
  them already in Ontos.
- **Tables, views or metric views are imported** (``link_consumers_of``): the
  consumers already in Ontos that read them are linked to them.
- **Lineage names consumers of an asset** (``record_consumers``): the ones in
  Ontos (matched by their ``properties.platform_ref``) are linked; the others
  are stored on the asset (``properties.downstream_unresolved``), to show how
  many Downstream Uses aren't in Ontos yet. A consumer imported later is linked
  and dropped from them (``resolve_imported_consumer``).

Platform names are matched case-insensitively (Unity Catalog names are).
Linking never fails an import: callers wrap it.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.common.ontology_type_names import canonical_type_name
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.entity_relationships import EntityRelationshipDb
from src.models.assets import PHYSICAL_TABLE_ASSET_TYPES

logger = get_logger(__name__)

DOWNSTREAM_USE_RELATIONSHIP = "consumesFrom"
# On a consumer: the platform names (e.g. catalog.schema.table) of what it reads
READS_PROPERTY = "reads"
# On a consumer: what the platform calls it, {"kind": "dashboard" | "genie_agent" | ..., "id"}
PLATFORM_REF_PROPERTY = "platform_ref"
# On a read asset: the consumers lineage named that aren't in Ontos
UNRESOLVED_PROPERTY = "downstream_unresolved"
# Unresolved consumers listed at most (the count is always exact)
MAX_UNRESOLVED_ITEMS = 50

# The asset types that are read: tables with columns
READ_ASSET_TYPES = PHYSICAL_TABLE_ASSET_TYPES
# The consumers the Databricks connector imports (dashboards, Genie Agents)
CONSUMER_ASSET_TYPES = ("Dashboard", "Genie Agent")
# Asset types that never record reads or a platform ref: scanning skips them
_NOT_CONSUMERS = (*READ_ASSET_TYPES, "Column", "Catalog", "Schema")


def _norm(name: Optional[str]) -> str:
    return (name or "").replace("`", "").strip().lower()


def _type_name(asset: AssetDb) -> Optional[str]:
    return getattr(getattr(asset, "asset_type", None), "name", None)


def link(db: Session, consumer: AssetDb, source: AssetDb, current_user_id: Optional[str]) -> bool:
    """Link ``consumer`` as a Downstream Use of ``source``; False when they already are.

    Flushes, doesn't commit.
    """
    if consumer.id == source.id:
        return False
    source_type = canonical_type_name(_type_name(consumer) or "Asset")
    target_type = canonical_type_name(_type_name(source) or "Asset")
    existing = db.query(EntityRelationshipDb).filter(
        EntityRelationshipDb.source_type == source_type,
        EntityRelationshipDb.source_id == str(consumer.id),
        EntityRelationshipDb.target_type == target_type,
        EntityRelationshipDb.target_id == str(source.id),
        EntityRelationshipDb.relationship_type == DOWNSTREAM_USE_RELATIONSHIP,
    ).first()
    if existing is not None:
        return False
    db.add(EntityRelationshipDb(
        source_type=source_type,
        source_id=str(consumer.id),
        target_type=target_type,
        target_id=str(source.id),
        relationship_type=DOWNSTREAM_USE_RELATIONSHIP,
        created_by=current_user_id,
    ))
    db.flush()
    return True


def _read_assets_by_name(db: Session, names: Iterable[str]) -> Dict[str, AssetDb]:
    """The tables, views and metric views whose location is one of ``names``, by normalized name."""
    wanted = {_norm(n) for n in names if _norm(n)}
    if not wanted:
        return {}
    rows = (
        db.query(AssetDb)
        .join(AssetTypeDb, AssetDb.asset_type_id == AssetTypeDb.id)
        .filter(AssetTypeDb.name.in_(READ_ASSET_TYPES))
        .filter(func.lower(AssetDb.location).in_(wanted))
        .all()
    )
    return {_norm(r.location): r for r in rows}


def record_reads(
    db: Session, consumer: AssetDb, names: Iterable[str], current_user_id: Optional[str],
) -> int:
    """Record what ``consumer`` reads and link it to those of them in Ontos.

    ``names`` replaces the stored list (a re-import reports what it reads now);
    links to assets it no longer reads are kept (they may have been made by hand).
    Returns the number of links created. Flushes, doesn't commit.
    """
    reads = sorted({_norm(n) for n in names if _norm(n)})
    properties = dict(consumer.properties or {})
    if properties.get(READS_PROPERTY) != reads:
        properties[READS_PROPERTY] = reads
        consumer.properties = properties
        db.flush()
    created = 0
    for source in _read_assets_by_name(db, reads).values():
        created += link(db, consumer, source, current_user_id)
    return created


def _consumer_candidates(db: Session) -> List[AssetDb]:
    """The assets that may record reads or a platform ref (one query per call).

    Their properties are JSON, so they are filtered here, which keeps this
    portable (SQLite and Postgres).
    """
    return (
        db.query(AssetDb)
        .join(AssetTypeDb, AssetDb.asset_type_id == AssetTypeDb.id)
        .filter(AssetTypeDb.name.notin_(_NOT_CONSUMERS))
        .filter(AssetDb.properties.isnot(None))
        .all()
    )


def link_consumers_of(
    db: Session, assets: Iterable[AssetDb], current_user_id: Optional[str],
) -> int:
    """Link the consumers in Ontos that read any of ``assets`` (they recorded its name).

    For a batch of imported tables, views and metric views at once: the consumers
    are read once. Returns the number of links created. Flushes, doesn't commit.
    """
    by_name = {
        _norm(a.location): a for a in assets
        if _norm(a.location) and _type_name(a) in READ_ASSET_TYPES
    }
    if not by_name:
        return 0
    created = 0
    for consumer in _consumer_candidates(db):
        reads = (consumer.properties or {}).get(READS_PROPERTY)
        if not isinstance(reads, list):
            continue
        for name in reads:
            source = by_name.get(name)
            if source is not None:
                created += link(db, consumer, source, current_user_id)
    return created


def _platform_ref_key(ref: Any) -> Optional[Tuple[str, str]]:
    if not isinstance(ref, dict) or not ref.get("kind") or not ref.get("id"):
        return None
    return str(ref["kind"]).lower(), str(ref["id"])


def _consumers_by_ref(db: Session) -> Dict[Tuple[str, str], AssetDb]:
    rows = _consumer_candidates(db)
    found: Dict[Tuple[str, str], AssetDb] = {}
    for row in rows:
        key = _platform_ref_key((row.properties or {}).get(PLATFORM_REF_PROPERTY))
        if key is not None:
            found[key] = row
    return found


def record_consumers(
    db: Session, asset: AssetDb, consumers: List[Dict[str, Any]],
    current_user_id: Optional[str],
) -> Tuple[int, int]:
    """Link the consumers lineage named for ``asset``; store the ones not in Ontos.

    ``consumers`` are ``{kind, id, name?}`` (e.g. ``{"kind": "dashboard", "id": ...}``).
    The unresolved ones replace what the asset stored before. Returns
    ``(links created, unresolved count)``. Flushes, doesn't commit.
    """
    known = _consumers_by_ref(db)
    created = 0
    unresolved: List[Dict[str, Any]] = []
    seen = set()
    for consumer in consumers:
        key = _platform_ref_key(consumer)
        if key is None or key in seen:
            continue
        seen.add(key)
        match = known.get(key)
        if match is not None:
            created += link(db, match, asset, current_user_id)
        else:
            unresolved.append({
                "kind": key[0], "id": key[1],
                **({"name": consumer["name"]} if consumer.get("name") else {}),
            })
    properties = dict(asset.properties or {})
    if unresolved:
        properties[UNRESOLVED_PROPERTY] = {
            "count": len(unresolved),
            "items": unresolved[:MAX_UNRESOLVED_ITEMS],
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
    else:
        properties.pop(UNRESOLVED_PROPERTY, None)
    asset.properties = properties
    db.flush()
    return created, len(unresolved)


def resolve_imported_consumer(db: Session, consumer: AssetDb, current_user_id: Optional[str]) -> int:
    """After a consumer is imported: drop it from the unresolved Downstream Uses of the
    assets lineage named it for, linking it to them. Returns the links created.
    """
    key = _platform_ref_key((consumer.properties or {}).get(PLATFORM_REF_PROPERTY))
    if key is None:
        return 0
    created = 0
    read_assets = (
        db.query(AssetDb)
        .join(AssetTypeDb, AssetDb.asset_type_id == AssetTypeDb.id)
        .filter(AssetTypeDb.name.in_(READ_ASSET_TYPES))
        .filter(AssetDb.properties.isnot(None))
        .all()
    )
    for asset in read_assets:
        stored = (asset.properties or {}).get(UNRESOLVED_PROPERTY)
        if not isinstance(stored, dict):
            continue
        items = stored.get("items") or []
        if not any(_platform_ref_key(i) == key for i in items):
            continue
        created += link(db, consumer, asset, current_user_id)
        rest = [i for i in items if _platform_ref_key(i) != key]
        properties = dict(asset.properties)
        if rest or stored.get("count", 0) > len(items):
            properties[UNRESOLVED_PROPERTY] = {
                **stored, "items": rest, "count": max(0, int(stored.get("count", 0)) - 1),
            }
        else:
            properties.pop(UNRESOLVED_PROPERTY, None)
        asset.properties = properties
        db.flush()
    return created
