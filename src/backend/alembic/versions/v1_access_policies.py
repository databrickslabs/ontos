"""Add Access Policies (W3C ODRL): policies, policy index, audiences, asset collections

On an upgraded install, the seeded roles get access-policies at the level the seed
(DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) gives them on a fresh install: Data
Steward Read/Write, Data Governance Officer and Security Officer Admin. The seeder only
creates missing roles, so without this an existing row would never get the feature. Same
rule as ab3/ab4: the grant goes only to a row that still equals a seeded definition of its
role (what development's seeder wrote from the code default or settings.yaml, with or
without the concept grants of ac1/ac2). Role rows are editable: a row an admin changed is
left alone, and the skip is logged so the admin can grant it in Settings > Roles.

Snapshots are kept here, not read from the seed, so later seed edits don't move this
migration. A feature a row doesn't have is not compared (the seeder writes only known
features), and neither are the keys other 1.2 migrations write, each at the level they
give that role (_OWNED_ELSEWHERE): ab3 (#1537) raises the Steward's compliance to
Read/Write, ab4 (#1957) grants the concept features at the seeded levels, ARF's ak4 adds
authority-resolution. Alembic may apply those before or after this one, so the outcome
doesn't depend on the order.

The backfill lives in this revision, not a new one, because v1 hasn't shipped: every
upgrade to 1.2 runs it, and the 1.2 revision chain stays as planned. Downgrade leaves
the grant: it is indistinguishable from an admin's later one.

Revision ID: v1_access_policies
Revises: n4_merge_embedding_workflow
Create Date: 2026-10-17
"""
import json
import logging
from typing import Dict, Optional, Tuple

import sqlalchemy as sa
from alembic import op

revision = 'v1_access_policies'
down_revision = 'n4_merge_embedding_workflow'
branch_labels = None
depends_on = None


def _governed_columns(table: str):
    return [
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('uid', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('status', sa.String(), nullable=False, server_default='draft'),
        sa.Column('version', sa.String(), nullable=False, server_default='1.0.0'),
        sa.Column('version_family_id', sa.String(), nullable=False),
        sa.Column('change_summary', sa.Text(), nullable=True),
        sa.Column('draft_owner_id', sa.String(), nullable=True),
        sa.Column('maturity_level_order', sa.Integer(), nullable=True),
        sa.Column('maturity_evaluated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.String(), nullable=True),
        sa.Column('updated_by', sa.String(), nullable=True),
        sa.Column('submitted_by', sa.String(), nullable=True),
        sa.Column('approved_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('owner_team_id', sa.String(), sa.ForeignKey('teams.id', ondelete='SET NULL'), nullable=True),
        sa.Column('project_id', sa.String(), sa.ForeignKey('projects.id', ondelete='SET NULL'), nullable=True),
        sa.Column('parent_id', sa.String(), sa.ForeignKey(f'{table}.id', ondelete='SET NULL'), nullable=True),
    ]


def _governed_indexes(table: str):
    for col in ('uid', 'name', 'status', 'version_family_id', 'draft_owner_id', 'owner_team_id', 'project_id', 'parent_id'):
        op.create_index(f'ix_{table}_{col}', table, [col])


_TABLES = ('access_policies', 'access_audiences', 'access_asset_collections')


def upgrade() -> None:
    op.create_table(
        'access_policies',
        *_governed_columns('access_policies'),
        sa.Column('policy_type', sa.String(), nullable=False, server_default='Set'),
        sa.Column('conflict', sa.String(), nullable=False, server_default='prohibit'),
        sa.Column('inherit_from', sa.JSON(), nullable=True),
        sa.Column('body', sa.JSON(), nullable=False),
    )
    for table in ('access_audiences', 'access_asset_collections'):
        op.create_table(
            table,
            *_governed_columns(table),
            sa.Column('members', sa.JSON(), nullable=False),
            sa.Column('refinement', sa.JSON(), nullable=False),
        )
    for table in _TABLES:
        _governed_indexes(table)

    op.create_table(
        'access_policy_index',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('policy_id', sa.String(), sa.ForeignKey('access_policies.id', ondelete='CASCADE'), nullable=False),
        sa.Column('rule_kind', sa.String(), nullable=False),
        sa.Column('role', sa.String(), nullable=False),
        sa.Column('value', sa.String(), nullable=False),
        sa.UniqueConstraint('policy_id', 'rule_kind', 'role', 'value', name='uq_access_policy_index'),
    )
    op.create_index('ix_access_policy_index_policy_id', 'access_policy_index', ['policy_id'])
    op.create_index('ix_access_policy_index_value', 'access_policy_index', ['value'])

    grant_access_policies(op.get_bind())


# --- Seeded access-policies backfill (see the module docstring) ------------------------

logger = logging.getLogger('alembic.runtime.migration')

GRANT_FEATURE = 'access-policies'
# The level each seeded role gets on a fresh install, and the levels at or above it
# (features.ACCESS_LEVEL_ORDER): a row already there needs nothing.
_GRANT_LEVELS = {
    'Data Steward': 'Read/Write',
    'Data Governance Officer': 'Admin',
    'Security Officer': 'Admin',
}
_AT_OR_ABOVE_GRANT = {
    'Read/Write': frozenset({'Read/Write', 'Full', 'Admin'}),
    'Admin': frozenset({'Admin'}),
}

# Features whose allowed levels have no NONE (features.py IMPLICIT_FEATURE_LEVELS). The
# seeder gives a role that doesn't name one its lowest allowed level, not NONE.
_NO_NONE_FALLBACK = {'process-workflows': 'Read-only', 'access-grants': 'Read-only', 'comments': 'Read-only'}

# Each seeded role as development's DEFAULT_ROLE_PERMISSIONS (code) and data/settings.yaml
# (YAML) seeded it, without access-policies (development never seeded it) and without the
# concept grants (added in _with_concepts below).
_SEED_CODE = {
    'Data Steward': {
        'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
        'data-catalog': 'Read/Write', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Read/Write', 'compliance': 'Read-only', 'process-workflows': 'Read-only',
        'data-asset-reviews': 'Read/Write', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
    },
    'Data Governance Officer': {
        'data-domains': 'Admin', 'data-products': 'Admin', 'data-contracts': 'Admin',
        'data-catalog': 'Admin', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Admin', 'compliance': 'Admin', 'process-workflows': 'Read-only',
        'estate-manager': 'Admin', 'master-data': 'Admin', 'security-features': 'Admin',
        'entitlements': 'Admin', 'entitlements-sync': 'Admin', 'data-asset-reviews': 'Admin',
        'catalog-commander': 'Full', 'comments': 'Read/Write',
    },
    'Security Officer': {
        'security-features': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
        'compliance': 'Read/Write', 'process-workflows': 'Read-only', 'data-asset-reviews': 'Read-only',
        'comments': 'Read/Write',
    },
}
_SEED_YAML = {
    'Data Steward': {
        'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
        'datasets': 'Read/Write', 'data-catalog': 'Read/Write', 'teams': 'Read-only',
        'projects': 'Read-only', 'business-glossary': 'Read/Write', 'compliance': 'Read-only',
        'data-asset-reviews': 'Read/Write', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
        'process-workflows': 'Read-only', 'access-grants': 'Read/Write',
    },
    'Data Governance Officer': {
        'data-domains': 'Admin', 'data-products': 'Admin', 'data-contracts': 'Admin',
        'datasets': 'Admin', 'data-catalog': 'Admin', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Admin', 'compliance': 'Admin', 'estate-manager': 'Admin',
        'master-data': 'Admin', 'security-features': 'Admin', 'entitlements': 'Admin',
        'entitlements-sync': 'Admin', 'data-asset-reviews': 'Admin', 'catalog-commander': 'Full',
        'comments': 'Read/Write', 'process-workflows': 'Read-only', 'access-grants': 'Admin',
    },
    'Security Officer': {
        'security-features': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
        'compliance': 'Read/Write', 'data-asset-reviews': 'Read-only', 'comments': 'Read/Write',
        'process-workflows': 'Read-only', 'access-grants': 'Admin',
    },
}
# The concept grants of ac1/ac2 (semantic-models, term-mapping), per role.
_CONCEPT_GRANTS = {
    'Data Steward': {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},
    'Data Governance Officer': {'semantic-models': 'Admin', 'term-mapping': 'Admin'},
}

# Keys other 1.2 migrations write to a seeded role, each at the level they give it ('None'
# is no access). A row holding them still matches its seed: ab3 (#1537) gives the Steward
# compliance Read/Write, ab4 (#1957) the concept features, ARF's ak4 adds authority-resolution
# to the three roles at the levels it gives them.
_OWNED_ELSEWHERE: Dict[str, Dict[str, frozenset]] = {
    'Data Steward': {
        'compliance': frozenset({'Read/Write'}),
        'semantic-models': frozenset({'Read/Write'}),
        'term-mapping': frozenset({'Read/Write'}),
        'authority-resolution': frozenset({'Read/Write', 'None'}),
    },
    'Data Governance Officer': {
        'semantic-models': frozenset({'Admin'}),
        'term-mapping': frozenset({'Admin'}),
        'authority-resolution': frozenset({'Admin', 'None'}),
    },
    'Security Officer': {
        'authority-resolution': frozenset({'Read-only', 'None'}),
    },
}


def _as_seeded(seed: Dict[str, str]) -> Dict[str, str]:
    """The levels the seeder stores for a definition: unnamed NONE-less features get their fallback."""
    return {**_NO_NONE_FALLBACK, **seed}


def _seeded_definitions(role: str) -> Tuple[Dict[str, str], ...]:
    """Each seed with and without the concept grants: a row without them was seeded where
    ac1/ac2 never ran (a fresh install from the YAML, or from code older than the grants)."""
    concepts = _CONCEPT_GRANTS.get(role, {})
    return (
        _as_seeded({**_SEED_CODE[role], **concepts}),
        _as_seeded({**_SEED_YAML[role], **concepts}),
        _as_seeded(dict(_SEED_YAML[role])),
        _as_seeded(dict(_SEED_CODE[role])),
    )


def _owned_elsewhere(role: str, feature: str, level: object) -> bool:
    levels = _OWNED_ELSEWHERE.get(role, {}).get(feature)
    return levels is not None and isinstance(level, str) and level in levels


def _levels_equal(role: str, row: Dict[str, str], seed: Dict[str, str]) -> bool:
    # A feature the seed names but the row lacks isn't one this install has, so it's
    # ignored. Every other feature the row has must match, except the keys other
    # migrations own. access-policies itself: development never seeded it, so the row
    # has it only at 'None' (no access) unless someone granted it.
    return all(
        level == seed.get(feature, 'None') or _owned_elsewhere(role, feature, level)
        for feature, level in row.items()
    )


def matches_seeded_definition(role: str, row: Dict[str, str]) -> bool:
    """Whether a stored row of a seeded role equals one of its seeded definitions."""
    return any(_levels_equal(role, row, seed) for seed in _seeded_definitions(role))


def granted(role: str, row: Dict[str, str]) -> Dict[str, str]:
    """The row with access-policies at the role's grant level."""
    return {**row, GRANT_FEATURE: _GRANT_LEVELS[role]}


def _parse(raw: Optional[str]) -> Optional[Dict[str, str]]:
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def grant_access_policies(conn) -> None:
    """Give a seeded role's row access-policies at its grant level; leave a changed row alone."""
    inspector = sa.inspect(conn)
    if not inspector.has_table('app_roles'):
        return
    # Stamp the change like a role edit (the column's onupdate doesn't fire for raw SQL)
    touch = ", updated_at = CURRENT_TIMESTAMP" if any(
        c['name'] == 'updated_at' for c in inspector.get_columns('app_roles')) else ""
    for role, level in _GRANT_LEVELS.items():
        rows = conn.execute(
            sa.text("SELECT id, feature_permissions FROM app_roles WHERE name = :name"),
            {'name': role},
        ).fetchall()
        for role_id, raw in rows:
            current = _parse(raw)
            if current is None:
                logger.warning(
                    "%s role %s: feature permissions aren't readable; access-policies left unchanged.",
                    role, role_id,
                )
                continue
            if current.get(GRANT_FEATURE) in _AT_OR_ABOVE_GRANT[level]:
                continue
            if not matches_seeded_definition(role, current):
                logger.warning(
                    "%s role %s was changed by an admin, so access-policies %s was not added. To let "
                    "this role use access policies, set Access Policies to %s for it in Settings > Roles.",
                    role, role_id, level, level,
                )
                continue
            conn.execute(
                sa.text(f"UPDATE app_roles SET feature_permissions = :fp{touch} WHERE id = :id"),
                {'fp': json.dumps(granted(role, current)), 'id': role_id},
            )



def downgrade() -> None:
    op.drop_index('ix_access_policy_index_value', table_name='access_policy_index')
    op.drop_index('ix_access_policy_index_policy_id', table_name='access_policy_index')
    op.drop_table('access_policy_index')
    for table in reversed(_TABLES):
        for col in ('uid', 'name', 'status', 'version_family_id', 'draft_owner_id', 'owner_team_id', 'project_id', 'parent_id'):
            op.drop_index(f'ix_{table}_{col}', table_name=table)
        op.drop_table(table)
    # The Data Steward grant stays (see the module docstring).
