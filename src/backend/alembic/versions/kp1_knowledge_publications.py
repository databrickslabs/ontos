"""Knowledge publication identity, immutable revisions and events.

Revision ID: kp1_knowledge_publications
Revises: v81_drop_retired_entitlements
"""

import sqlalchemy as sa
from alembic import op

revision = "kp1_knowledge_publications"
down_revision = "v81_drop_retired_entitlements"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "knowledge_publications",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("domain", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("current_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("remote_name", sa.String()),
        sa.Column("baseline", sa.JSON()),
        sa.Column("owned_links", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("account_id", "remote_name", name="uq_knowledge_remote"),
    )
    op.create_index(
        "ix_knowledge_publications_created_by", "knowledge_publications", ["created_by"]
    )
    op.create_index("ix_knowledge_publications_status", "knowledge_publications", ["status"])
    op.create_table(
        "knowledge_publication_revisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "publication_id",
            sa.String(36),
            sa.ForeignKey("knowledge_publications.id"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("plan_hash", sa.String(64), nullable=False),
        sa.Column("confirmed_hash", sa.String(64)),
        sa.Column("confirmed_by", sa.String()),
        sa.Column("policy_fingerprint", sa.String(64)),
        sa.Column("workflow_execution_ids", sa.JSON(), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("run_id", sa.String()),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String()),
        sa.Column("checkpoint", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("publication_id", "revision", name="uq_knowledge_revision"),
    )
    op.create_index(
        "ix_knowledge_publication_revisions_publication_id",
        "knowledge_publication_revisions",
        ["publication_id"],
    )
    op.create_index(
        "ix_knowledge_publication_revisions_status", "knowledge_publication_revisions", ["status"]
    )
    op.create_table(
        "knowledge_publication_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "publication_id",
            sa.String(36),
            sa.ForeignKey("knowledge_publications.id"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_knowledge_publication_events_publication_id",
        "knowledge_publication_events",
        ["publication_id"],
    )


def downgrade():
    op.drop_table("knowledge_publication_events")
    op.drop_table("knowledge_publication_revisions")
    op.drop_table("knowledge_publications")
