"""store group principals with their workspace id and IdP id

A group approver, recipient or owner-team member was stored by its display name
only, so a rename in the workspace cut it off (#1789). It now carries the group's
workspace (SCIM) id and, when the workspace has one, its IdP id (SCIM
``externalId``, the Entra object id):

- ``team_members``: new columns ``member_group_id`` and ``member_group_external_id``;
- workflow step configs: ``group:<name>`` in ``approvers`` / ``approver_role`` /
  ``recipients`` / ``reviewer_role`` becomes ``group:<name>;id=<id>[;ext=<ext id>]``
  (``src/common/group_principals.py``).

This revision only adds the columns: it doesn't read the workspace (Lars's decision
on #1990), so the upgrade needs no workspace client and doesn't wait on one. The
rows stored before stay name-only, and matching falls back to the name, as before.
They get their ids later, in the app:

- a team's name-only group, on its first lookup through ``GroupDirectory`` (the
  lazy backfill, ``entity_owners_repository.store_owner_group_ids``);
- a team member or a workflow step, when it is saved again.

Notifications and paused approvals already created keep their recipients; they
match by name.

Revision ID: t3_group_principal_ids
Revises: o6_compliance_value_is_default
Create Date: 2026-12-12 12:00:00.000000

"""
import json
import re
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = 't3_group_principal_ids'
down_revision: Union[str, None] = 'o6_compliance_value_is_default'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TEAM_MEMBERS = 'team_members'
_COLUMNS = ('member_group_id', 'member_group_external_id')
_PRINCIPAL_KEYS = ('approvers', 'approver_role', 'recipients', 'reviewer_role')
_PREFIX = 'group:'
# A stored id suffix, as ``group_principals`` writes and reads it (the downgrade
# strips it)
_ID_CHARS = r'[A-Za-z0-9._-]+'
_ID_SUFFIX_RE = re.compile(rf';id={_ID_CHARS}(?:;ext={_ID_CHARS})?$')
# The same suffix on a ``group:`` principal inside a stored value: a notification's
# recipient, its action payload, a paused step's resolved targets (JSON)
_ID_IN_TEXT_RE = re.compile(rf'(group:[^",;\]]*?);id={_ID_CHARS}(?:;ext={_ID_CHARS})?(?=$|[",\]])')
# Where the app copies a step's principals to, with their ids
_COPIES = (
    ('notifications', 'recipient'),
    ('notifications', 'action_payload'),
    ('workflow_step_executions', 'result_data'),
)


def _columns(bind) -> set:
    return {c['name'] for c in sa.inspect(bind).get_columns(_TEAM_MEMBERS)}


def _tables(bind) -> set:
    return set(sa.inspect(bind).get_table_names())


def _offline() -> bool:
    """Offline (``--sql``): no database to inspect. Outside an Alembic run (a test
    calling ``upgrade()`` directly) it is online."""
    try:
        return context.is_offline_mode()
    except (AttributeError, NameError):
        return False


def upgrade() -> None:
    """The columns only. Safe to run again: a column is added when missing."""
    if _offline():
        for column in _COLUMNS:
            op.add_column(_TEAM_MEMBERS, sa.Column(column, sa.String(), nullable=True))
        return
    bind = op.get_bind()
    if _TEAM_MEMBERS not in _tables(bind):
        return
    existing = _columns(bind)
    for column in _COLUMNS:
        if column not in existing:
            op.add_column(_TEAM_MEMBERS, sa.Column(column, sa.String(), nullable=True))


def downgrade() -> None:
    """Drop the team columns and the ids stored since the upgrade (names are kept):
    in step configs and where the app copied a step's principals to (notification
    recipients and payloads, paused steps' targets), so the code before it reads
    them as plain names and pending group approvals still reach their group."""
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
    for table, column in _COPIES:
        if table not in tables:
            continue
        rows = bind.execute(sa.text(
            f"SELECT id, {column} FROM {table} WHERE {column} LIKE '%group:%;id=%'"
        )).fetchall()
        for row_id, value in rows:
            stripped = _ID_IN_TEXT_RE.sub(r'\1', value or '')
            if stripped != value:
                bind.execute(
                    sa.text(f"UPDATE {table} SET {column} = :value WHERE id = :id"),
                    {'value': stripped, 'id': row_id},
                )
    if _TEAM_MEMBERS in tables:
        existing = _columns(bind)
        for column in _COLUMNS:
            if column in existing:
                op.drop_column(_TEAM_MEMBERS, column)
