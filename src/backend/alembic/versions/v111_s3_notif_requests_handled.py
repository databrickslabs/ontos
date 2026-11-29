"""Mark the read request notifications handled

v1.1.x release-line copy of ``s3_notif_read_requests_handled``, with the same change
(see ``_TWIN`` below).

Revision ID: v111_s3_notif_requests_handled
Revises: v111_o2_step_exec_message
Create Date: 2026-11-21

My actions lists an actionable notification until its decision writes the
``handled`` marker into ``action_payload`` (a delivery: ``completed``), because
the bell sets ``read`` when a notification is opened (#1526). Older builds
recorded a decided request (every action type but ``workflow_approval``, whose
decisions have always written the marker) only as ``read``. At the upgrade,
this migration adds ``"handled": true`` to the payload of every read
``action_required`` row with an action type other than ``workflow_approval``
that has neither marker yet, so the requests an older build decided stay
decided, whenever the installation upgrades. Approvals and unread rows are
untouched. A payload that is not a JSON object (not written by the app) is
kept under ``legacy_action_payload`` next to the marker.

Downgrade is a no-op: the added marker cannot be told apart from one a
decision wrote, and the older builds decide these rows by ``read`` anyway.
"""
import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'v111_s3_notif_requests_handled'
down_revision: Union[str, None] = 'v111_o2_step_exec_message'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Twin revision. The v1.1.x release line carries this change as its own revision
# (a ``v111_*`` copy in a chain off ``c5_merge_cv2_b8``); development carries both twins,
# joined by ``v111_merge_t2_outbox``. A database applies the change once, from whichever twin
# it reaches first, and skips the other one.
_TWIN = 's3_notif_read_requests_handled'
_IS_COPY = True


def _twin_applied() -> bool:
    """Whether ``_TWIN`` is applied: a current version or an ancestor of one.

    Offline (``--sql``) there is no database to ask, so the original runs, and a copy
    runs only where its twin doesn't exist (the release line). Outside an Alembic run
    (a test calling ``upgrade()`` directly) the twin isn't applied.
    """
    from alembic import context

    try:
        script = context.script
    except (AttributeError, NameError):
        return False
    if context.is_offline_mode():
        return _IS_COPY and any(rev.revision == _TWIN for rev in script.walk_revisions())
    return any(
        rev.revision == _TWIN
        for head in context.get_context().get_current_heads()
        for rev in script.iterate_revisions(head, 'base')
    )


APPROVAL_ACTION_TYPE = 'workflow_approval'
_MARKERS = ('"handled":true', '"completed":true')
_BATCH = 500


def _marked(payload: str) -> bool:
    """What the classifier matches: either marker, whatever the JSON spacing."""
    compact = payload
    for char in (' ', '\t', '\n', '\r'):
        compact = compact.replace(char, '')
    return any(marker in compact for marker in _MARKERS)


def _handled(payload):
    """The payload with the ``handled`` marker, or None when it already has a marker."""
    if payload and _marked(payload):
        return None
    if not payload:
        return json.dumps({'handled': True})
    try:
        value = json.loads(payload)
    except ValueError:
        value = None
    if isinstance(value, dict):
        return json.dumps({**value, 'handled': True})
    return json.dumps({'legacy_action_payload': payload, 'handled': True})


def upgrade() -> None:
    """Keyset batches by id: at most ``_BATCH`` rows are held at a time."""
    if _twin_applied():
        return
    conn = op.get_bind()
    select = sa.text(
        "SELECT id, action_payload FROM notifications "
        "WHERE read = :read AND type = 'action_required' "
        "AND action_type IS NOT NULL AND action_type <> '' "
        "AND action_type <> :approval AND id > :after "
        "ORDER BY id LIMIT :batch"
    )
    update = sa.text("UPDATE notifications SET action_payload = :payload WHERE id = :id")
    after = ''
    while True:
        rows = conn.execute(select, {
            'read': True, 'approval': APPROVAL_ACTION_TYPE, 'after': after, 'batch': _BATCH,
        }).all()
        if not rows:
            break
        updates = []
        for row_id, payload in rows:
            new_payload = _handled(payload)
            if new_payload is not None:
                updates.append({'id': row_id, 'payload': new_payload})
        if updates:
            conn.execute(update, updates)
        after = rows[-1][0]


def downgrade() -> None:
    # No-op: see the module docstring
    pass
