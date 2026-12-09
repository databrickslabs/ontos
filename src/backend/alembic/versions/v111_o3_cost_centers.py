"""Normalize and constrain cost center values.

v1.1.x release-line copy of ``o3_canonical_cost_centers``, with the same change
(see ``_TWIN`` below).

Revision ID: v111_o3_cost_centers
Revises: v111_o3_unshare_metadata_rows
Create Date: 2026-11-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "v111_o3_cost_centers"
down_revision: str | None = "v111_o3_unshare_metadata_rows"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Twin revision. The v1.1.x release line carries this change as its own revision
# (a ``v111_*`` copy in a chain off ``c5_merge_cv2_b8``); development carries both twins,
# joined by ``v111_merge_t2_outbox``. A database applies the change once, from whichever twin
# it reaches first, and skips the other one.
_TWIN = 'o3_canonical_cost_centers'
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


_CONSTRAINT = "ck_cost_items_cost_center"


def upgrade() -> None:
    if _twin_applied():
        return
    bind = op.get_bind()
    if not op.get_context().as_sql and _CONSTRAINT in {
        c['name'] for c in sa.inspect(bind).get_check_constraints("cost_items")
    }:
        return  # Constrained already, so the values are canonical (a database stamped by hand)
    bind.execute(
        sa.text("""
        UPDATE cost_items
        SET cost_center = CASE
            WHEN upper(trim(cost_center)) IN (
                'INFRASTRUCTURE', 'HR', 'STORAGE', 'MAINTENANCE', 'OTHER'
            )
                THEN upper(trim(cost_center))
            ELSE 'OTHER'
        END,
        custom_center_name = CASE
            WHEN upper(trim(cost_center)) IN (
                'INFRASTRUCTURE', 'HR', 'STORAGE', 'MAINTENANCE', 'OTHER'
            )
                THEN custom_center_name
            ELSE substr(
                initcap(trim(cost_center)) || CASE
                    WHEN nullif(trim(custom_center_name), '') IS NULL THEN ''
                    ELSE ': ' || trim(custom_center_name)
                END,
                1,
                255
            )
        END
        WHERE cost_center <> upper(trim(cost_center))
           OR upper(trim(cost_center)) NOT IN (
               'INFRASTRUCTURE', 'HR', 'STORAGE', 'MAINTENANCE', 'OTHER'
           )
    """)
    )
    op.create_check_constraint(
        _CONSTRAINT,
        "cost_items",
        "cost_center IN ('INFRASTRUCTURE', 'HR', 'STORAGE', 'MAINTENANCE', 'OTHER')",
    )


def downgrade() -> None:
    if _twin_applied():
        return
    op.drop_constraint(_CONSTRAINT, "cost_items", type_="check")
