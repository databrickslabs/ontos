"""store group principals with their workspace id and IdP id

A group approver, recipient or owner-team member was stored by its display name
only, so a rename in the workspace cut it off (#1789). It now carries the group's
workspace (SCIM) id and, when the workspace has one, its IdP id (SCIM
``externalId``, the Entra object id):

- ``team_members``: new columns ``member_group_id`` and ``member_group_external_id``;
- workflow step configs: ``group:<name>`` in ``approvers`` / ``approver_role`` /
  ``recipients`` / ``reviewer_role`` becomes ``group:<name>;id=<id>[;ext=<ext id>]``
  (``src/common/group_principals.py``).

The rows stored before are resolved here, by name, with the app's workspace client
(the short-timeout directory client). A group that can't be resolved (the workspace
doesn't have it, can't be read, or there is no client: offline ``--sql`` included)
stays name-only, with a warning: matching falls back to its name, as before, and the
next save of the team or workflow tries again. Notifications and paused approvals
already created keep their recipients; they match by name.

Revision ID: t3_group_principal_ids
Revises: v111_merge_t2_outbox
Create Date: 2026-12-12 12:00:00.000000

"""
import json
import logging
import re
import time
from typing import Callable, Dict, Optional, Sequence, Tuple, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = 't3_group_principal_ids'
down_revision: Union[str, None] = 'v111_merge_t2_outbox'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_TEAM_MEMBERS = 'team_members'
_COLUMNS = ('member_group_id', 'member_group_external_id')
_PRINCIPAL_KEYS = ('approvers', 'approver_role', 'recipients', 'reviewer_role')
_PREFIX = 'group:'
# A stored id suffix, as ``group_principals`` writes and reads it
_ID_CHARS = r'[A-Za-z0-9._-]+'
_ID_SUFFIX_RE = re.compile(rf';id={_ID_CHARS}(?:;ext={_ID_CHARS})?$')
_VALID_ID_RE = re.compile(rf'^{_ID_CHARS}$')
# The designer writes a group name's ``,`` as ``%2C`` and ``%`` as ``%25``
_ESCAPE_RE = re.compile(r'%(2[cC]|25)')

Ref = Tuple[str, Optional[str]]  # (id, external id)


def _decode(name: str) -> str:
    return _ESCAPE_RE.sub(lambda m: '%' if m.group(1) == '25' else ',', name)


def _valid(value) -> Optional[str]:
    text = str(value or '').strip()
    return text if text and _VALID_ID_RE.match(text) else None


def _columns(bind) -> set:
    return {c['name'] for c in sa.inspect(bind).get_columns(_TEAM_MEMBERS)}


def _tables(bind) -> set:
    return set(sa.inspect(bind).get_table_names())


def _offline() -> bool:
    """Offline (``--sql``): no database to read, nor a workspace to ask. Outside an
    Alembic run (a test calling ``upgrade()`` directly) it is online."""
    try:
        return context.is_offline_mode()
    except (AttributeError, NameError):
        return False


def _workspace_lookup() -> Optional[Callable[[str], Optional[Ref]]]:
    """Look a group up by its display name; ``None`` when there's no workspace."""
    try:
        from src.common.group_membership import GroupDirectory
        from src.common.workspace_client import get_directory_lookup_client

        # No back-off after a failed lookup: it would last as long as the whole lookup
        # budget, so one transient error would leave every later group name-only for
        # good (the revision is recorded as applied). The budget bounds the waiting.
        directory = GroupDirectory(client_factory=get_directory_lookup_client, failure_ttl=0.0)
    except Exception as e:  # no app settings or SDK (a bare alembic run)
        logger.warning("Group ids not resolved: no workspace client (%s)", type(e).__name__)
        return None

    def lookup(name: str) -> Optional[Ref]:
        ref = directory.find(name)
        if ref is None or not _valid(ref.group_id):
            return None
        return ref.group_id, _valid(ref.external_id)

    return lookup


# The lookups give up after this long in total: the upgrade runs at startup, in
# one transaction; the groups not looked up by then stay name-only (warned)
_LOOKUP_BUDGET_SECONDS = 60.0


class _Resolver:
    """Each name looked up once; unresolved ones warned about once."""

    def __init__(
        self, lookup: Optional[Callable[[str], Optional[Ref]]],
        budget: float = _LOOKUP_BUDGET_SECONDS, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lookup = lookup
        self._found: Dict[str, Optional[Ref]] = {}
        self._clock = clock
        self._deadline = clock() + budget
        self._out_of_time = False

    def __call__(self, name: str) -> Optional[Ref]:
        key = name.strip().lower()
        if key not in self._found:
            found = None
            if self._lookup is not None and self._clock() > self._deadline:
                if not self._out_of_time:
                    logger.warning(
                        "Group id lookups stopped after %ss: the remaining groups stay "
                        "stored by name (they are resolved when saved again)",
                        _LOOKUP_BUDGET_SECONDS,
                    )
                    self._out_of_time = True
            elif self._lookup is not None:
                try:
                    found = self._lookup(name.strip())
                except Exception:
                    logger.warning("Failed to look up group %s", name, exc_info=True)
            if found is None:
                logger.warning(
                    "Group %s not resolved in the workspace: it stays stored by its name only",
                    name,
                )
            self._found[key] = found
        return self._found[key]


def _with_ids(spec, resolve: _Resolver):
    """``spec`` with ids on its ``group:`` principals that have none."""
    if not isinstance(spec, str) or _PREFIX not in spec:
        return spec
    out = []
    for raw in spec.split(','):
        segment = raw.strip()
        # ``group:`` as the resolver reads it: case-sensitive
        if segment.startswith(_PREFIX) and not _ID_SUFFIX_RE.search(segment):
            written = segment[len(_PREFIX):].strip()
            found = resolve(_decode(written)) if written else None
            if found is not None:
                group_id, external_id = found
                raw = f'{_PREFIX}{written};id={group_id}'
                if external_id:
                    raw += f';ext={external_id}'
        # Anything not resolved is kept exactly as written
        out.append(raw)
    return ','.join(out)


def _resolve_team_members(bind, resolve: _Resolver) -> int:
    rows = bind.execute(sa.text(
        "SELECT id, member_identifier FROM team_members "
        "WHERE member_type = 'group' AND member_group_id IS NULL"
    )).fetchall()
    updated = 0
    for row_id, identifier in rows:
        if not (identifier or '').strip():
            continue
        found = resolve(identifier)
        if found is None:
            continue
        bind.execute(
            sa.text(
                "UPDATE team_members SET member_group_id = :gid, member_group_external_id = :ext "
                "WHERE id = :id"
            ),
            {'gid': found[0], 'ext': found[1], 'id': row_id},
        )
        updated += 1
    return updated


def _resolve_workflow_steps(bind, resolve: _Resolver) -> int:
    rows = bind.execute(sa.text(
        "SELECT id, config FROM workflow_steps WHERE config LIKE '%group:%'"
    )).fetchall()
    updated = 0
    for row_id, raw in rows:
        try:
            config = json.loads(raw) if raw else None
        except (TypeError, ValueError):
            logger.warning("Workflow step %s: config is not JSON; its groups are not resolved", row_id)
            continue
        if not isinstance(config, dict):
            continue
        changed = dict(config)
        for key in _PRINCIPAL_KEYS:
            if key in changed:
                changed[key] = _with_ids(changed[key], resolve)
        if changed != config:
            bind.execute(
                sa.text("UPDATE workflow_steps SET config = :config WHERE id = :id"),
                {'config': json.dumps(changed), 'id': row_id},
            )
            updated += 1
    return updated


def upgrade() -> None:
    """Safe to run again: the columns are added when missing, and only principals
    without ids are looked up."""
    if _offline():
        # No database to inspect, nor a workspace to ask: the columns only
        for column in _COLUMNS:
            op.add_column(_TEAM_MEMBERS, sa.Column(column, sa.String(), nullable=True))
        logger.warning("Offline migration: group ids are not resolved (stored by name only)")
        return
    bind = op.get_bind()
    tables = _tables(bind)
    if _TEAM_MEMBERS in tables:
        existing = _columns(bind)
        for column in _COLUMNS:
            if column not in existing:
                op.add_column(_TEAM_MEMBERS, sa.Column(column, sa.String(), nullable=True))
    resolve = _Resolver(_workspace_lookup())
    teams = _resolve_team_members(bind, resolve) if _TEAM_MEMBERS in tables else 0
    steps = _resolve_workflow_steps(bind, resolve) if 'workflow_steps' in tables else 0
    if teams or steps:
        logger.info("Group ids stored: %d team member(s), %d workflow step(s)", teams, steps)


def downgrade() -> None:
    """Drop the team columns and the ids in the step configs (names are kept)."""
    if _offline():
        for column in _COLUMNS:
            op.drop_column(_TEAM_MEMBERS, column)
        return
    bind = op.get_bind()
    tables = _tables(bind)
    if 'workflow_steps' in tables:
        rows = bind.execute(sa.text(
            "SELECT id, config FROM workflow_steps WHERE config LIKE '%;id=%'"
        )).fetchall()
        for row_id, raw in rows:
            try:
                config = json.loads(raw) if raw else None
            except (TypeError, ValueError):
                continue
            if not isinstance(config, dict):
                continue
            changed = dict(config)
            for key in _PRINCIPAL_KEYS:
                spec = changed.get(key)
                if isinstance(spec, str):
                    changed[key] = ','.join(
                        _ID_SUFFIX_RE.sub('', s) if s.strip().startswith(_PREFIX) else s
                        for s in spec.split(',')
                    )
            if changed != config:
                bind.execute(
                    sa.text("UPDATE workflow_steps SET config = :config WHERE id = :id"),
                    {'config': json.dumps(changed), 'id': row_id},
                )
    if _TEAM_MEMBERS in tables:
        existing = _columns(bind)
        for column in _COLUMNS:
            if column in existing:
                op.drop_column(_TEAM_MEMBERS, column)
