"""Move asset tags onto the shared tag store and drop assets.tags

Revision ID: s4_asset_tags_shared_store
Revises: ap1_team_override_role_id
Create Date: 2026-11-12

#1422: assets kept their tags in ``assets.tags``, a JSON list of plain strings
that the tag picker and the tags panel don't read. Each entry moves onto
``entity_tag_associations`` (entity type ``asset``), and the column is dropped
in the same migration; there is no read-only release.

An entry is a tag name in the default namespace, or ``namespace/name`` in that
namespace, matched the way ``TagRepository.find_or_create_tag`` does: an existing
tag is reused, a missing one is created. An entry whose namespace doesn't exist
is kept as a name in the default namespace; no namespace is created for it. A name must match the tag model's
pattern (letters, digits, ``_`` and ``-``): each run of other characters becomes
``_``, so ``nosuch/x`` is stored as ``nosuch_x`` and ``pii/`` as ``pii``; an entry
with nothing left is skipped and logged. An existing tag is matched by its stored
name first, so one whose name doesn't fit the pattern is reused, not duplicated. The
namespace part is trimmed. Duplicate entries are assigned once; the entries carry
no values. A ``tags`` value that isn't JSON or isn't a list (a single string counts
as one entry) is not moved and is logged with its value, since the column is dropped.

Tags a workflow tag step stored under a ``table``, ``view`` or ``metric_view``
entity whose id is an asset's id move onto the asset (entity type ``asset``), where
the asset page reads them; a tag the asset already has keeps the asset's row and
value. Rows under a UC name aren't an asset id and stay.

Asset assignments stored under an asset's id in another case (upper case) move to the
id as the app reads it (``str(asset.id)``, lower case) first, keeping their row and
value, so the backfill's duplicate check doesn't skip a JSON entry the app wouldn't
show otherwise. Two rows of the same asset and tag are consolidated into one: the row
already under the read id (with its value), else the first; a value only the dropped
row has is kept.

Downgrade re-adds ``assets.tags`` from the associations (best effort): the name
for default-namespace tags, ``namespace/name`` for the others. The associations
stay, including the moved table, view and metric view tags (they are not moved
back).
"""
import json
import logging
import re
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

logger = logging.getLogger('alembic.runtime.migration')


revision: str = 's4_asset_tags_shared_store'
down_revision: Union[str, None] = 'ap1_team_override_role_id'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_DEFAULT_NAMESPACE = 'default'
_SEPARATOR = '/'
_ENTITY_TYPE = 'asset'
# A tag name the tag model accepts (TagBase.name); anything else is rewritten
_INVALID_NAME_CHARS = re.compile(r'[^A-Za-z0-9_-]+')


def _valid_tag_name(name: str):
    """The name as the tag model accepts it, or None when nothing is left of it."""
    cleaned = _INVALID_NAME_CHARS.sub('_', name).strip('_')[:255]
    return cleaned or None


def _asset_key(value):
    """An id as compared with an asset id: its canonical UUID form, else the text as is."""
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return str(value)


def _asset_ids(bind) -> dict:
    """Each asset's id as the app reads it (``str(asset.id)``, the canonical UUID text), by
    its canonical key. Not the raw value: a dialect without a UUID type may store 32 hex
    digits without dashes (SQLAlchemy's Uuid on SQLite)."""
    keys = [_asset_key(aid) for (aid,) in bind.execute(sa.text("SELECT id FROM assets")).all()]
    return {key: key for key in keys}


def _normalise_asset_assignment_ids(bind, asset_ids: dict) -> None:
    """Store every assignment of an asset under the asset's id as the app reads it.

    The app compares ``entity_id`` with ``str(asset.id)`` (lower case), so a row stored in
    another case is never read. It is moved to the read id, keeping its row and value. When
    the asset already has the tag under that id (or a third case), the rows are
    consolidated into one: the one under the read id is kept, else the first; it takes the
    value of a dropped row only when it has none. Rows of an id that is no asset's stay.
    """
    if not asset_ids:
        return
    id_param = 'CAST(:id AS UUID)' if bind.dialect.name == 'postgresql' else ':id'
    groups: dict = {}
    for row_id, tag_id, entity_id, value in bind.execute(sa.text(
        "SELECT id, tag_id, entity_id, assigned_value FROM entity_tag_associations "
        "WHERE entity_type = :entity_type ORDER BY id"
    ), {'entity_type': _ENTITY_TYPE}).all():
        asset_id = asset_ids.get(_asset_key(entity_id))
        if asset_id is not None:
            groups.setdefault((asset_id, str(tag_id)), []).append((str(row_id), str(entity_id), value))
    moved = merged = 0
    for (asset_id, _tag_id), rows in groups.items():
        if len(rows) == 1 and rows[0][1] == asset_id:
            continue
        keep = next((r for r in rows if r[1] == asset_id), rows[0])
        value = keep[2] if keep[2] is not None else next((r[2] for r in rows if r[2] is not None), None)
        for row in rows:
            if row is not keep:
                # First, so the kept row's new id doesn't hit the unique constraint
                bind.execute(sa.text(f"DELETE FROM entity_tag_associations WHERE id = {id_param}"),
                             {'id': row[0]})
                merged += 1
        if keep[1] != asset_id or value != keep[2]:
            bind.execute(sa.text(
                f"UPDATE entity_tag_associations SET entity_id = :entity, assigned_value = :value "
                f"WHERE id = {id_param}"
            ), {'entity': asset_id, 'value': value, 'id': keep[0]})
            moved += keep[1] != asset_id
    if moved or merged:
        logger.info("s4 asset tags: stored %d asset tag(s) under the asset's lower-case id "
                    "(%d duplicate row(s) consolidated)", moved, merged)


def _move_asset_event_tags(bind, asset_ids: dict) -> None:
    """Re-file onto the asset the tags stored under a table, view or metric view entity,
    or a legacy asset alias ('dataset', 'Dataset', 'Asset'), whose id is an asset's id.

    Workflow tag steps of those events (a metric view change request fires with the asset
    id) stored the tag under the event's entity type, where the asset page doesn't read
    it; they now store it under ``asset``. A tag the asset already has keeps the asset's
    row (and its value), and the moved duplicate is deleted. Rows under a UC name (a
    maturity event's id, a self-service table) aren't an asset id and stay.
    """
    if not asset_ids:
        return
    candidates = bind.execute(sa.text(
        "SELECT id, tag_id, entity_id, entity_type FROM entity_tag_associations "
        "WHERE entity_type IN ('table', 'view', 'metric_view', 'dataset', 'Dataset', 'Asset') "
        "ORDER BY entity_type, id"
    )).all()
    if not candidates:
        return
    assigned = {(_asset_key(eid), str(tid)) for eid, tid in bind.execute(sa.text(
        "SELECT entity_id, tag_id FROM entity_tag_associations WHERE entity_type = :entity_type"
    ), {'entity_type': _ENTITY_TYPE}).all()}
    id_param = 'CAST(:id AS UUID)' if bind.dialect.name == 'postgresql' else ':id'
    moved = dropped = 0
    for row_id, tag_id, entity_id, _entity_type in candidates:
        asset_id = asset_ids.get(_asset_key(entity_id))
        if asset_id is None:
            continue
        key = (_asset_key(asset_id), str(tag_id))
        if key in assigned:
            bind.execute(sa.text(f"DELETE FROM entity_tag_associations WHERE id = {id_param}"),
                         {'id': str(row_id)})
            dropped += 1
            continue
        bind.execute(sa.text(
            f"UPDATE entity_tag_associations SET entity_type = :entity_type, entity_id = :entity "
            f"WHERE id = {id_param}"
        ), {'entity_type': _ENTITY_TYPE, 'entity': asset_id, 'id': str(row_id)})
        assigned.add(key)
        moved += 1
    if moved or dropped:
        logger.info("s4 asset tags: moved %d table/view/metric view tags onto their assets "
                    "(%d the asset already had)", moved, dropped)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if not {'assets', 'tag_namespaces', 'tags', 'entity_tag_associations'} <= tables:
        return
    asset_ids = _asset_ids(bind)
    _normalise_asset_assignment_ids(bind, asset_ids)
    _move_asset_event_tags(bind, asset_ids)
    if 'tags' not in {c['name'] for c in inspector.get_columns('assets')}:
        return
    uuid_param = 'CAST(:{} AS UUID)' if bind.dialect.name == 'postgresql' else ':{}'

    rows = bind.execute(sa.text("SELECT id, tags FROM assets WHERE tags IS NOT NULL")).all()

    namespaces = {name: str(ns_id) for ns_id, name in bind.execute(sa.text(
        "SELECT id, name FROM tag_namespaces"
    )).all()}
    tags = {(str(ns_id), name): str(tag_id) for tag_id, name, ns_id in bind.execute(sa.text(
        "SELECT id, name, namespace_id FROM tags"
    )).all()}
    # By the canonical id (as the move compares it). Asset rows are stored under the
    # read id by now (_normalise_asset_assignment_ids), so an assigned tag is one the app shows
    assigned = {(_asset_key(eid), str(tid)) for eid, tid in bind.execute(sa.text(
        "SELECT entity_id, tag_id FROM entity_tag_associations WHERE entity_type = :entity_type"
    ), {'entity_type': _ENTITY_TYPE}).all()}

    def namespace_id(name: str):
        if name not in namespaces and name == _DEFAULT_NAMESPACE:
            ns_id = str(uuid.uuid4())
            bind.execute(sa.text(
                f"INSERT INTO tag_namespaces (id, name, description, created_by) "
                f"VALUES ({uuid_param.format('id')}, :name, 'Default system namespace', 'system')"
            ), {'id': ns_id, 'name': name})
            namespaces[name] = ns_id
        return namespaces.get(name)

    def tag_id_for(entry: str):
        ns_name, tag_name = _DEFAULT_NAMESPACE, entry
        if _SEPARATOR in entry:
            head, tail = entry.split(_SEPARATOR, 1)
            head = head.strip()
            if tail.strip() and (head == _DEFAULT_NAMESPACE or head in namespaces):
                ns_name, tag_name = head, tail.strip()
        ns_id = namespace_id(ns_name)
        if ns_id is None:
            return None
        # An existing tag is reused under its own name, even one the tag model would refuse
        if (ns_id, tag_name) in tags:
            return tags[(ns_id, tag_name)]
        cleaned = _valid_tag_name(tag_name)
        if cleaned is None:
            logger.warning("s4 asset tags: skipped entry %r, no valid tag name is left of it", entry)
            return None
        tag_name = cleaned
        if (ns_id, tag_name) not in tags:
            tag_id = str(uuid.uuid4())
            bind.execute(sa.text(
                f"INSERT INTO tags (id, name, status, namespace_id, created_by) "
                f"VALUES ({uuid_param.format('id')}, :name, 'active', {uuid_param.format('ns')}, 'system')"
            ), {'id': tag_id, 'name': tag_name, 'ns': ns_id})
            tags[(ns_id, tag_name)] = tag_id
        return tags[(ns_id, tag_name)]

    # PostgreSQL drivers decode json columns already (a str is a decoded JSON string);
    # SQLite returns the stored text
    decoded_by_driver = bind.dialect.name == 'postgresql'
    for asset_id, raw in rows:
        if isinstance(raw, str) and not decoded_by_driver:
            try:
                raw = json.loads(raw)
            except ValueError:
                logger.warning("s4 asset tags: asset %s has tags that aren't JSON, not moved: %r", asset_id, raw)
                continue
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            logger.warning("s4 asset tags: asset %s has tags that aren't a list, not moved: %r", asset_id, raw)
            continue
        for entry in raw:
            if not isinstance(entry, str) or not entry.strip():
                continue
            tag_id = tag_id_for(entry.strip())
            if tag_id is None or (_asset_key(asset_id), tag_id) in assigned:
                continue
            bind.execute(sa.text(
                f"INSERT INTO entity_tag_associations (id, tag_id, entity_id, entity_type, assigned_by) "
                f"VALUES ({uuid_param.format('id')}, {uuid_param.format('tag')}, :entity, :entity_type, 'system')"
            ), {'id': str(uuid.uuid4()), 'tag': tag_id, 'entity': _asset_key(asset_id), 'entity_type': _ENTITY_TYPE})
            assigned.add((_asset_key(asset_id), tag_id))

    with op.batch_alter_table('assets') as batch:
        batch.drop_column('tags')


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if 'assets' not in tables:
        return
    if 'tags' in {c['name'] for c in inspector.get_columns('assets')}:
        # Not dropped (the upgrade had nothing to do): its contents stay as they are
        return
    with op.batch_alter_table('assets') as batch:
        batch.add_column(sa.Column('tags', sa.JSON(), nullable=True))
    if not {'tag_namespaces', 'tags', 'entity_tag_associations'} <= tables:
        return

    entries: dict = {}
    for entity_id, ns_name, tag_name in bind.execute(sa.text(
        "SELECT eta.entity_id, ns.name, t.name FROM entity_tag_associations eta "
        "JOIN tags t ON t.id = eta.tag_id "
        "JOIN tag_namespaces ns ON ns.id = t.namespace_id "
        "WHERE eta.entity_type = :entity_type "
        "ORDER BY ns.name, t.name"
    ), {'entity_type': _ENTITY_TYPE}).all():
        entry = tag_name if ns_name == _DEFAULT_NAMESPACE else f"{ns_name}{_SEPARATOR}{tag_name}"
        entries.setdefault(_asset_key(entity_id), []).append(entry)

    for (asset_id,) in bind.execute(sa.text("SELECT id FROM assets")).all():
        bind.execute(sa.text("UPDATE assets SET tags = :tags WHERE id = :id"),
                     {'tags': json.dumps(entries.get(_asset_key(asset_id), [])), 'id': asset_id})
