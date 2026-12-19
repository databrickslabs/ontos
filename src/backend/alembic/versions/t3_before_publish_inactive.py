"""switch off the stored before_publish workflows (#996)

Before #996, ``before_publish`` was not a trigger type: a workflow stored with it
loaded as ``manual`` and never ran, whatever its ``is_active``. Now it is a
blocking pre-publish gate. So that an upgrade changes no publication, every
stored ``before_publish`` workflow that is active is switched off (an admin
switches it on again to use it as a gate). Data only.

Revision ID: t3_before_publish_inactive
Revises: s5_legacy_business_term
Create Date: 2026-12-12 00:00:00.000000

"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 't3_before_publish_inactive'
down_revision: Union[str, Sequence[str], None] = 's5_legacy_business_term'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_before_publish(trigger_config) -> bool:
    try:
        trigger = json.loads(trigger_config) if trigger_config else {}
    except (TypeError, ValueError):
        return False
    return isinstance(trigger, dict) and trigger.get('type') == 'before_publish'


def upgrade() -> None:
    """Switch off the active workflows whose trigger is before_publish."""
    from alembic import context

    try:
        offline = context.is_offline_mode()
    except (NameError, AttributeError):
        # Run outside an Alembic environment (tests): online. NameError before any
        # environment was set up; AttributeError (a None proxy) after one has ended,
        # e.g. another migration test earlier on the same worker.
        offline = False
    if offline:
        # No rows to read: match the trigger as the app stores it (json.dumps) and in
        # its compact form, as the online path does
        op.execute(
            "UPDATE process_workflows SET is_active = false WHERE is_active = true "
            "AND (trigger_config LIKE '%\"type\": \"before_publish\"%' "
            "OR trigger_config LIKE '%\"type\":\"before_publish\"%')"
        )
        return
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT id, trigger_config FROM process_workflows "
        "WHERE is_active = :on AND trigger_config LIKE :pattern"
    ), {'on': True, 'pattern': '%before_publish%'}).fetchall()
    ids = [row[0] for row in rows if _is_before_publish(row[1])]
    for workflow_id in ids:
        bind.execute(
            sa.text("UPDATE process_workflows SET is_active = :off WHERE id = :id"),
            {'off': False, 'id': workflow_id},
        )


def downgrade() -> None:
    """Nothing to undo: below this revision a before_publish workflow never runs."""
