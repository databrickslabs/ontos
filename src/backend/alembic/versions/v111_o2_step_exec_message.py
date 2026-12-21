"""keep the message of each workflow step result

v1.1.x release-line copy of ``o2_step_execution_message``, with the same change
(see ``_TWIN`` below).

Revision ID: v111_o2_step_exec_message
Revises: v111_r2_relationship_types
Create Date: 2026-11-11 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'v111_o2_step_exec_message'
down_revision: Union[str, None] = 'v111_r2_relationship_types'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Twin revision. The v1.1.x release line carries this change as its own revision
# (a ``v111_*`` copy in a chain off ``c5_merge_cv2_b8``); development carries both twins,
# joined by ``v111_merge_t2_outbox``. A database applies the change once, from whichever twin
# it reaches first, and skips the other one.
_TWIN = 'o2_step_execution_message'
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


_TABLE = 'workflow_step_executions'


def _columns(bind) -> set:
    return {c['name'] for c in sa.inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    """A step result stores its message, so a resumed run restores it for later steps (#1437).

    Results recorded before this revision have no message. Safe to run when the
    column already exists (a fresh schema created by create_all).
    """
    if _twin_applied():
        return
    bind = op.get_bind()
    if 'message' not in _columns(bind):
        op.add_column(_TABLE, sa.Column('message', sa.Text(), nullable=True))


def downgrade() -> None:
    if _twin_applied():
        return
    bind = op.get_bind()
    if 'message' in _columns(bind):
        op.drop_column(_TABLE, 'message')
