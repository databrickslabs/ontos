"""Add Access Policies (W3C ODRL): policies, policy index, audiences, asset collections

On an upgraded install, the seeded Data Steward role also gets ``access-policies:
Read/Write``, the level the seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) gives
it on a fresh install. The seeder only creates missing roles, so without this an
existing Steward row would never get the feature. Same rule as ab3/ab4: the grant goes
only to a row that still equals a seeded definition (what development's seeder wrote from
the code default or settings.yaml, with or without the concept grants of ac1/ac2). Role rows are editable: a row an admin changed
is left alone, and the skip is logged so the admin can grant it in Settings > Roles.

Snapshots are kept here, not read from the seed, so later seed edits don't move this
migration. A feature a row doesn't have is not compared (the seeder writes only known
features), and neither are the keys other 1.2 migrations write, each at the level it
gives the steward (_OWNED_ELSEWHERE): ab3 (#1537) raises compliance to Read/Write, ab4
(#1957) grants the concept features at the seeded levels, ARF's ak4 adds
authority-resolution. Alembic may apply those before or after this one, so the outcome
doesn't depend on the order.

The backfill lives in this revision, not a new one, because v1 hasn't shipped: every
upgrade to 1.2 runs it, and the 1.2 revision chain stays as planned. Downgrade leaves
the grant: it is indistinguishable from an admin's later one.

Revision ID: v1_access_policies
Revises: v111_merge_t2_outbox
Create Date: 2026-10-17
"""
import json
import logging
from typing import Dict, Optional

import sqlalchemy as sa
from alembic import op

revision = 'v1_access_policies'
down_revision = 'v111_merge_t2_outbox'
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

    grant_steward_access_policies(op.get_bind())


# --- Data Steward access-policies backfill (see the module docstring) ------------------

logger = logging.getLogger('alembic.runtime.migration')

STEWARD_ROLE = 'Data Steward'
GRANT_FEATURE = 'access-policies'
GRANT_LEVEL = 'Read/Write'
# Levels at or above the grant (features.ACCESS_LEVEL_ORDER): a row already there needs nothing.
_AT_OR_ABOVE_GRANT = frozenset({'Read/Write', 'Full', 'Admin'})

# Concept grants of ac1/ac2 (semantic-models, term-mapping), applied on top of each seed.
_CONCEPT_GRANTS = {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'}

# Data Steward as development's DEFAULT_ROLE_PERMISSIONS seeds it (the code default),
# without the concept grants (added below).
_SEED_CODE = {
    'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
    'data-catalog': 'Read/Write', 'teams': 'Read-only', 'projects': 'Read-only',
    'business-glossary': 'Read/Write', 'compliance': 'Read-only', 'process-workflows': 'Read-only',
    'data-asset-reviews': 'Read/Write', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
}

# Data Steward as development's data/settings.yaml seeds it (used when the roles file exists).
_SEED_YAML = {
    'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
    'datasets': 'Read/Write', 'data-catalog': 'Read/Write', 'teams': 'Read-only',
    'projects': 'Read-only', 'business-glossary': 'Read/Write', 'compliance': 'Read-only',
    'data-asset-reviews': 'Read/Write', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
    'process-workflows': 'Read-only', 'access-grants': 'Read/Write',
}

# Features whose allowed levels have no NONE (features.py IMPLICIT_FEATURE_LEVELS). The
# seeder gives a role that doesn't name one its lowest allowed level, not NONE.
_NO_NONE_FALLBACK = {'process-workflows': 'Read-only', 'access-grants': 'Read-only', 'comments': 'Read-only'}

# Keys other 1.2 migrations write to the Data Steward row, so a row holding them is still
# a seeded one: feature -> the levels they give it ('None' is no access).
_OWNED_ELSEWHERE: Dict[str, frozenset] = {
    'compliance': frozenset({'Read/Write'}),                    # ab3 (#1537)
    'semantic-models': frozenset({'Read/Write'}),               # ab4 (#1957)
    'term-mapping': frozenset({'Read/Write'}),                  # ab4 (#1957)
    'authority-resolution': frozenset({'Read/Write', 'None'}),  # ak4 (ARF)
}


def _as_seeded(seed: Dict[str, str]) -> Dict[str, str]:
    """The levels the seeder stores for a definition: unnamed NONE-less features get their fallback."""
    return {**_NO_NONE_FALLBACK, **seed}


# Each seed with and without the concept grants: a row without them was seeded where
# ac1/ac2 never ran (a fresh install from the YAML, or from code older than the grants).
STEWARD_SEEDED_DEFINITIONS = (
    _as_seeded({**_SEED_CODE, **_CONCEPT_GRANTS}),
    _as_seeded({**_SEED_YAML, **_CONCEPT_GRANTS}),
    _as_seeded(dict(_SEED_YAML)),
    _as_seeded(dict(_SEED_CODE)),
)


def _owned_elsewhere(feature: str, level: object) -> bool:
    levels = _OWNED_ELSEWHERE.get(feature)
    return levels is not None and isinstance(level, str) and level in levels


def _levels_equal(row: Dict[str, str], seed: Dict[str, str]) -> bool:
    # A feature the seed names but the row lacks isn't one this install has, so it's
    # ignored. Every other feature the row has must match, except the keys other
    # migrations own. access-policies itself: development never seeded it, so the row
    # has it only at 'None' (no access) unless someone granted it.
    return all(
        level == seed.get(feature, 'None') or _owned_elsewhere(feature, level)
        for feature, level in row.items()
    )


def steward_matches_seeded_definition(row: Dict[str, str]) -> bool:
    """Whether a stored Data Steward row equals one of the seeded definitions."""
    return any(_levels_equal(row, seed) for seed in STEWARD_SEEDED_DEFINITIONS)


def steward_granted(row: Dict[str, str]) -> Dict[str, str]:
    """The row with access-policies at the Data Steward grant."""
    return {**row, GRANT_FEATURE: GRANT_LEVEL}


def _parse(raw: Optional[str]) -> Optional[Dict[str, str]]:
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def grant_steward_access_policies(conn) -> None:
    """Give a seeded Data Steward row access-policies Read/Write; leave a changed row alone."""
    inspector = sa.inspect(conn)
    if not inspector.has_table('app_roles'):
        return
    # Stamp the change like a role edit (the column's onupdate doesn't fire for raw SQL)
    touch = ", updated_at = CURRENT_TIMESTAMP" if any(
        c['name'] == 'updated_at' for c in inspector.get_columns('app_roles')) else ""
    rows = conn.execute(
        sa.text("SELECT id, feature_permissions FROM app_roles WHERE name = :name"),
        {'name': STEWARD_ROLE},
    ).fetchall()
    for role_id, raw in rows:
        current = _parse(raw)
        if current is None:
            logger.warning(
                "Data Steward role %s: feature permissions aren't readable; access-policies left unchanged.",
                role_id,
            )
            continue
        if current.get(GRANT_FEATURE) in _AT_OR_ABOVE_GRANT:
            continue
        if not steward_matches_seeded_definition(current):
            logger.warning(
                "Data Steward role %s was changed by an admin, so access-policies Read/Write was not "
                "added. To let stewards author access policies, set Access Policies to Read/Write for "
                "this role in Settings > Roles.",
                role_id,
            )
            continue
        conn.execute(
            sa.text(f"UPDATE app_roles SET feature_permissions = :fp{touch} WHERE id = :id"),
            {'fp': json.dumps(steward_granted(current)), 'id': role_id},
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
