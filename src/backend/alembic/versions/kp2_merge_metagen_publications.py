"""Join independently published metadata-generation and Knowledge migrations.

Revision ID: kp2_merge_metagen_publications
Revises: kp1_knowledge_publications, b8_metadata_generation
"""

revision = "kp2_merge_metagen_publications"
down_revision = ("kp1_knowledge_publications", "b8_metadata_generation")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
