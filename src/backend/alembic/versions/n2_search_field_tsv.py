"""search_documents: per-field tsvector columns for BM25

Revision ID: n2_search_field_tsv
Revises: v111_merge_t2_outbox
Create Date: 2026-10-18

Adds ``title_tsv`` / ``description_tsv`` / ``aux_tsv`` as plain nullable
``tsvector`` columns with no default. They are not generated columns: a generated
column rewrites the table under ACCESS EXCLUSIVE (8 s on 100k rows, measured).
The upsert writes them with each row; rows written before this revision are NULL
until the reconcile's batched backfill (``search_repository.backfill_field_tsv``)
fills them. The ``lakebase`` search engine builds one ``lakebase_bm25`` index per
column at startup (``ensure_search_indexes``); the ``pg`` engine doesn't use them
yet. Postgres only; no-op elsewhere.
"""
from typing import Sequence, Union

from alembic import op

TABLE = "search_documents"
# Mirrors FIELD_TSV_COLUMNS in src/db_models/search_documents.py (kept inline so
# this revision doesn't change if the model does).
FIELD_TSV_COLUMNS = {"title": "title_tsv", "description": "description_tsv", "aux_text": "aux_tsv"}

revision: str = "n2_search_field_tsv"
down_revision: Union[str, Sequence[str], None] = "v111_merge_t2_outbox"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # One ALTER TABLE, nullable and without a default: a catalog change, no rewrite.
    adds = ", ".join(
        f"ADD COLUMN IF NOT EXISTS {col} tsvector" for col in FIELD_TSV_COLUMNS.values()
    )
    op.execute(f"ALTER TABLE {TABLE} {adds}")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"ALTER TABLE {TABLE} " + ", ".join(
        f"DROP COLUMN IF EXISTS {col}" for col in FIELD_TSV_COLUMNS.values()
    ))
