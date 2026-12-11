"""Add process_workflows.is_customized

v1.1.x release-line copy of ``s1_workflow_is_customized``, with the same change
(see ``_TWIN`` below).

Revision ID: v111_s1_workflow_customized
Revises: c5_merge_cv2_b8
Create Date: 2026-11-11

"Reload All Defaults" keeps default workflows a user changed. That needs a marker
that no system writer overwrites: ``updated_by`` is an audit column that startup
routines also stamp, and it's empty for users without an email.

Backfill (best effort): a default counts as customized if a user last updated it
(``updated_by`` is set and isn't the loader's ``system``). Rows only toggled by a
user are included too. That errs on keeping them, and an admin can still reset
them with the "also reset edited" option.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'v111_s1_workflow_customized'
down_revision: Union[str, None] = 'c5_merge_cv2_b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Twin revision. The v1.1.x release line carries this change as its own revision
# (a ``v111_*`` copy in a chain off ``c5_merge_cv2_b8``); development carries both twins,
# joined by ``v111_merge_t2_outbox``. A database applies the change once, from whichever twin
# it reaches first, and skips the other one.
_TWIN = 's1_workflow_is_customized'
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


def _columns(bind) -> set:
    return {c['name'] for c in sa.inspect(bind).get_columns('process_workflows')}


def upgrade() -> None:
    if _twin_applied():
        return
    if not op.get_context().as_sql and 'is_customized' in _columns(op.get_bind()):
        return  # The column exists: a schema made by create_all, or a database stamped by hand
    op.add_column(
        'process_workflows',
        sa.Column('is_customized', sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(sa.text(
        "UPDATE process_workflows SET is_customized = TRUE "
        "WHERE is_default = TRUE AND updated_by IS NOT NULL AND updated_by NOT IN ('', 'system')"
    ))


def downgrade() -> None:
    if _twin_applied():
        return
    op.drop_column('process_workflows', 'is_customized')
