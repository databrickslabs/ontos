"""search_documents: embedding attempt counter and skip reason (#1096)

Revision ID: n3_search_embedding_attempts
Revises: n2_search_field_tsv
Create Date: 2026-12-12

Adds ``embedding_attempts`` (failed tries behind the last decision) and
``embedding_error`` (class name of the error that made the worker skip a row).
Portable columns, so Alembic owns them; the pgvector columns stay runtime-added
(``ensure_embedding_columns``). A skipped row has ``embedding_error`` set and is
retried only when its content changes. No-op where the table doesn't exist yet
(fresh databases get the columns from ``create_all()``).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

TABLE = "search_documents"

revision: str = "n3_search_embedding_attempts"
down_revision: Union[str, Sequence[str], None] = "n2_search_field_tsv"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        sa.text("SELECT 1 FROM information_schema.tables WHERE table_name = :n"),
        {"n": name},
    ).scalar() is not None


def upgrade() -> None:
    conn = op.get_bind()
    if not _table_exists(conn, TABLE):
        return
    op.execute(
        f"ALTER TABLE {TABLE} "
        "ADD COLUMN IF NOT EXISTS embedding_attempts integer NOT NULL DEFAULT 0, "
        "ADD COLUMN IF NOT EXISTS embedding_error text"
    )


def downgrade() -> None:
    conn = op.get_bind()
    if not _table_exists(conn, TABLE):
        return
    op.execute(
        f"ALTER TABLE {TABLE} "
        "DROP COLUMN IF EXISTS embedding_attempts, "
        "DROP COLUMN IF EXISTS embedding_error"
    )
