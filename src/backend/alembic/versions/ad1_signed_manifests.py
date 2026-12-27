"""Add the append-only tables of the Signed Data Product Manifest (#997)

Revision ID: ad1_signed_manifests
Revises: o6_compliance_value_is_default
Create Date: 2026-12-17
"""
import sqlalchemy as sa
from alembic import op

revision = 'ad1_signed_manifests'
down_revision = 'o6_compliance_value_is_default'
branch_labels = None
depends_on = None


def _now():
    return sa.func.now()


def upgrade() -> None:
    op.create_table(
        'data_product_manifests',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('manifest_hash', sa.String(128), nullable=False),
        sa.Column('product_id', sa.String(), nullable=False),
        sa.Column('version_family_id', sa.String(), nullable=False),
        sa.Column('version', sa.String(), nullable=True),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('previous_manifest_hash', sa.String(128), nullable=True),
        sa.Column('content_hash', sa.String(128), nullable=False),
        sa.Column('definition_digest', sa.String(128), nullable=False),
        sa.Column('seal_reason', sa.String(32), nullable=False),
        sa.Column('sealed_at', sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column('sealed_by', sa.String(), nullable=True),
        sa.Column('key_id', sa.String(64), nullable=False),
        sa.Column('envelope', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.TIMESTAMP(timezone=True), server_default=_now(), nullable=False),
        sa.UniqueConstraint('manifest_hash', name='uq_manifest_hash'),
        sa.UniqueConstraint('version_family_id', 'sequence', name='uq_manifest_family_sequence'),
        sa.UniqueConstraint(
            'version_family_id', 'previous_manifest_hash', name='uq_manifest_family_previous'
        ),
    )
    op.create_index('ix_data_product_manifests_product', 'data_product_manifests', ['product_id'])

    op.create_table(
        'data_product_manifest_attestations',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('attestation_hash', sa.String(128), nullable=False),
        sa.Column('manifest_hash', sa.String(128), nullable=False),
        sa.Column('product_id', sa.String(), nullable=False),
        sa.Column('attestation_type', sa.String(32), nullable=False),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('previous_attestation_hash', sa.String(128), nullable=True),
        sa.Column('attested_at', sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column('attested_by', sa.String(), nullable=True),
        sa.Column('key_id', sa.String(64), nullable=False),
        sa.Column('envelope', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.TIMESTAMP(timezone=True), server_default=_now(), nullable=False),
        sa.UniqueConstraint('attestation_hash', name='uq_attestation_hash'),
        sa.UniqueConstraint('product_id', 'sequence', name='uq_attestation_product_sequence'),
        sa.UniqueConstraint(
            'product_id', 'previous_attestation_hash', name='uq_attestation_product_previous'
        ),
    )
    op.create_index(
        'ix_manifest_attestations_manifest', 'data_product_manifest_attestations', ['manifest_hash']
    )

    op.create_table(
        'manifest_signing_keys',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('key_id', sa.String(64), nullable=False),
        sa.Column('public_key', sa.String(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('changed_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.TIMESTAMP(timezone=True), server_default=_now(), nullable=False),
        sa.UniqueConstraint('key_id', 'status', name='uq_manifest_key_status'),
    )
    op.create_index('ix_manifest_signing_keys_key', 'manifest_signing_keys', ['key_id'])

    op.create_table(
        'data_product_seal_failures',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('product_id', sa.String(), nullable=False),
        sa.Column('version', sa.String(), nullable=True),
        sa.Column('action', sa.String(32), nullable=False),
        sa.Column('error_code', sa.String(128), nullable=False),
        sa.Column('message', sa.Text(), nullable=True),
        sa.Column('created_at', sa.TIMESTAMP(timezone=True), server_default=_now(), nullable=False),
        sa.Column('cleared_at', sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.create_index(
        'ix_seal_failures_product', 'data_product_seal_failures', ['product_id', 'created_at']
    )


def downgrade() -> None:
    """Drops the tables with their rows: every stored manifest, attestation, public key
    and seal failure is lost, with no guard. Export the evidence before downgrading."""
    op.drop_index('ix_seal_failures_product', table_name='data_product_seal_failures')
    op.drop_table('data_product_seal_failures')
    op.drop_index('ix_manifest_signing_keys_key', table_name='manifest_signing_keys')
    op.drop_table('manifest_signing_keys')
    op.drop_index(
        'ix_manifest_attestations_manifest', table_name='data_product_manifest_attestations'
    )
    op.drop_table('data_product_manifest_attestations')
    op.drop_index('ix_data_product_manifests_product', table_name='data_product_manifests')
    op.drop_table('data_product_manifests')
