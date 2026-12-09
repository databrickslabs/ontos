"""a note, link or document stored on an entity is not a shared library row

v1.1.x release-line copy of ``o3_unshare_entity_metadata_rows``, with the same change
(see ``_TWIN`` below).

Revision ID: v111_o3_unshare_metadata_rows
Revises: v111_s3_notif_requests_handled
Create Date: 2026-11-19 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'v111_o3_unshare_metadata_rows'
down_revision: Union[str, None] = 'v111_s3_notif_requests_handled'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Twin revision. The v1.1.x release line carries this change as its own revision
# (a ``v111_*`` copy in a chain off ``c5_merge_cv2_b8``); development carries both twins,
# joined by ``v111_merge_t2_outbox``. A database applies the change once, from whichever twin
# it reaches first, and skips the other one.
_TWIN = 'o3_unshare_entity_metadata_rows'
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


_TABLES = ('rich_text_metadata', 'link_metadata', 'document_metadata')
_SHARED_ENTITY_ID = '__shared__'


def upgrade() -> None:
    """Clear ``is_shared`` on rows that belong to an entity (#1342).

    Before the per-entity create routes ignored ``is_shared``, a body with
    ``"is_shared": true`` stored the entity's row flagged as shared. The shared
    library now lists only rows with ``entity_id = '__shared__'``, and the
    entity's own lists skip flagged rows, so such a row was shown nowhere. With
    the flag cleared it is listed on its entity again, under that entity's
    access rules. Attachments that point at it are kept.
    """
    if _twin_applied():
        return
    bind = op.get_bind()
    for table in _TABLES:
        bind.execute(
            sa.text(
                f"UPDATE {table} SET is_shared = false "
                "WHERE is_shared = true AND entity_id <> :shared"
            ),
            {'shared': _SHARED_ENTITY_ID},
        )


def downgrade() -> None:
    """Nothing to restore: which rows had the flag isn't kept, and they were the entity's."""
