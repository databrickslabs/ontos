"""a document uploaded to the shared library is a shared library row

v1.1.x release-line copy of ``o4_shared_library_documents``, with the same change
(see ``_TWIN`` below).

Revision ID: v111_o4_shared_library_docs
Revises: v111_o3_cost_centers
Create Date: 2026-11-24 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'v111_o4_shared_library_docs'
down_revision: Union[str, None] = 'v111_o3_cost_centers'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Twin revision. The v1.1.x release line carries this change as its own revision
# (a ``v111_*`` copy in a chain off ``c5_merge_cv2_b8``); development carries both twins,
# joined by ``v111_merge_t2_outbox``. A database applies the change once, from whichever twin
# it reaches first, and skips the other one.
_TWIN = 'o4_shared_library_documents'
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


_SHARED_ENTITY_ID = '__shared__'


def upgrade() -> None:
    """Set ``is_shared`` on documents uploaded to the shared library.

    ``POST /api/metadata/shared/documents`` stored the record with
    ``entity_id = '__shared__'`` but without ``is_shared`` (the document create
    never copied the flag), and the shared library lists only rows that have
    both, so every uploaded library document was listed nowhere. Such a row is
    told apart by its file in the shared folder (``uploads/__shared__/``): an
    entity upload with the entity id ``__shared__`` stores its file under
    ``uploads/<entity_type>/__shared__/`` and stays the entity's. Notes and
    links are not affected: their shared creates set the flag.
    """
    if _twin_applied():
        return
    op.get_bind().execute(
        sa.text(
            "UPDATE document_metadata SET is_shared = true "
            "WHERE is_shared = false AND entity_id = :shared "
            "AND storage_path LIKE :folder"
        ),
        {'shared': _SHARED_ENTITY_ID, 'folder': '%/uploads/__shared__/%'},
    )


def downgrade() -> None:
    """Nothing to restore: the rows were library documents, and older code lists them the same way."""
