"""Concept alignment decisions (#2189)

Revision ID: ap2_concept_alignments
Revises: ap1_merge_ao4_o6
Create Date: 2026-12-23

Upgrade
- Creates ``concept_alignment_decisions``: one row per (source, target) concept pair that a
  steward accepted (with the SKOS link type) or rejected (so the pair is not suggested again).

Downgrade
- Drops the table. The accepted links stay in ``rdf_triples`` (context ``urn:concept-alignments``).
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "ap2_concept_alignments"
down_revision: Union[str, None] = "ap1_merge_ao4_o6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "concept_alignment_decisions",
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
    op.create_index(
        "ix_concept_alignment_decisions_source_iri", "concept_alignment_decisions", ["source_iri"]
    )
    op.create_index(
        "ix_concept_alignment_decisions_target_iri", "concept_alignment_decisions", ["target_iri"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_concept_alignment_decisions_target_iri", table_name="concept_alignment_decisions"
    )
    op.drop_index(
        "ix_concept_alignment_decisions_source_iri", table_name="concept_alignment_decisions"
    )
    op.drop_table("concept_alignment_decisions")
