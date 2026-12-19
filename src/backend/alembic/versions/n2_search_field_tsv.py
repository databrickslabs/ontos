"""search_documents: per-field tsvector columns for BM25

Revision ID: n2_search_field_tsv
Revises: s3_notification_recipients
Create Date: 2026-10-18

Adds ``title_tsv`` / ``description_tsv`` / ``aux_tsv`` as plain nullable
``tsvector`` columns with no default. They are not generated columns: a generated
column rewrites the table under ACCESS EXCLUSIVE (8 s on 100k rows, measured).
The upsert writes them with each row; rows written before this revision are NULL
until the reconcile's batched backfill (``search_repository.backfill_field_tsv``)
fills them. The ``lakebase`` search engine builds one ``lakebase_bm25`` index per
column at startup (``ensure_search_indexes``); the ``pg`` engine doesn't use them
yet. Postgres only; no-op elsewhere.

The ALTER TABLE runs with a ``lock_timeout``: it needs an ACCESS EXCLUSIVE lock,
and while it waits behind a long transaction on ``search_documents`` every new
reader would queue behind it. With the timeout the upgrade fails fast instead;
the next start retries it (the columns are ``IF NOT EXISTS``). This bounds the
wait for the lock only: once taken, the lock is held until the upgrade commits,
which in a one-transaction upgrade (``alembic upgrade`` from the CLI, as the app
runs it) is after the later revisions, so keep the revisions after this one quick.
"""
from typing import Sequence, Union

from alembic import op

TABLE = "search_documents"
# Mirrors FIELD_TSV_COLUMNS in src/db_models/search_documents.py (kept inline so
# this revision doesn't change if the model does).
FIELD_TSV_COLUMNS = {"title": "title_tsv", "description": "description_tsv", "aux_text": "aux_tsv"}
# How long the ALTER TABLE may wait for its lock before the upgrade fails.
LOCK_TIMEOUT = "5s"

revision: str = "n2_search_field_tsv"
down_revision: Union[str, Sequence[str], None] = "s3_notification_recipients"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # One ALTER TABLE, nullable and without a default: a catalog change, no rewrite.
    adds = ", ".join(
        f"ADD COLUMN IF NOT EXISTS {col} tsvector" for col in FIELD_TSV_COLUMNS.values()
    )
    # A plain SET (not SET LOCAL): the app runs migrations in AUTOCOMMIT mode, where
    # SET LOCAL would be a no-op. RESET restores the session value afterwards; on a
    # failure the migration connection is discarded, so it isn't reset in a finally
    # (that would fail in the aborted transaction and hide the lock timeout).
    op.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(f"ALTER TABLE {TABLE} {adds}")
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"ALTER TABLE {TABLE} " + ", ".join(
        f"DROP COLUMN IF EXISTS {col}" for col in FIELD_TSV_COLUMNS.values()
    ))
