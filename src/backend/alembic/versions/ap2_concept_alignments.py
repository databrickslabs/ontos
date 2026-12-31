"""Concept alignment decisions (#2189)

Revision ID: ap2_concept_alignments
Revises: aq1_ontology_lint_decisions
Create Date: 2026-12-23

Upgrade
- Creates ``concept_alignment_decisions``: one row per (source, target) concept pair that a
  steward accepted (with the SKOS link type) or rejected (so the pair is not suggested again).

Downgrade
- Drops the table. The accepted links stay in ``rdf_triples`` (context ``urn:concept-alignments``)
  and then have no decision row, so the app cannot take them back. To remove them:
  ``DELETE FROM rdf_triples WHERE context_name = 'urn:concept-alignments'``.

Safe to run again: the table and its index are created only when missing (a schema created by
``create_all``, or a retried upgrade). ``source_iri`` has no index of its own: it leads
``uq_concept_alignment_pair``, which serves those lookups.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "ap2_concept_alignments"
down_revision: Union[str, None] = "aq1_ontology_lint_decisions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE = "concept_alignment_decisions"
_TARGET_INDEX = "ix_concept_alignment_decisions_target_iri"


def _has_table(bind) -> bool:
    return _TABLE in sa.inspect(bind).get_table_names()


def _index_names(bind) -> set:
    return {index["name"] for index in sa.inspect(bind).get_indexes(_TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        op.create_table(
            _TABLE,
            sa.Column("id", sa.UUID(), nullable=False),
            sa.Column("source_iri", sa.Text(), nullable=False),
            sa.Column("target_iri", sa.Text(), nullable=False),
            sa.Column("decision", sa.String(length=16), nullable=False),
            sa.Column("link_type", sa.String(length=32), nullable=True),
            sa.Column("score", sa.Float(), nullable=True),
            sa.Column("evidence_coverage", sa.Float(), nullable=True),
            sa.Column("evidence", postgresql.JSONB(), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("decided_by", sa.String(), nullable=True),
            sa.Column(
                "decided_at",
                sa.TIMESTAMP(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("source_iri", "target_iri", name="uq_concept_alignment_pair"),
        )
    if _TARGET_INDEX not in _index_names(bind):
        op.create_index(_TARGET_INDEX, _TABLE, ["target_iri"])


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        return
    if _TARGET_INDEX in _index_names(bind):
        op.drop_index(_TARGET_INDEX, table_name=_TABLE)
    op.drop_table(_TABLE)
