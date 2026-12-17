"""Give the seeded Data Steward role compliance Read/Write (safe migrate)

#1537: stewards could not open Compliance. The seed (DEFAULT_ROLE_PERMISSIONS and
data/settings.yaml) now grants compliance Read/Write to Data Steward, but the seeder
only creates missing roles, so an existing install keeps its row.

This migration grants the same level to an existing Data Steward row only when the
row still equals a seeded definition (what the seeder wrote, with or without the concept
grants of ac1/ac2). Role rows are editable: a row an admin changed is left alone, and the
skip is logged so an admin can grant compliance by hand in Settings > Roles.

Snapshots are kept here, not read from settings.yaml, so later edits to the seed
don't move this migration. A feature a row doesn't have (the seeder writes only
known features) is not compared, and neither are the keys other 1.2 migrations and
seeds write, each at the level it gives the steward (_OWNED_ELSEWHERE): ARF's
ak4_authority_resolution_grants adds authority-resolution and ODRL seeds access-policies.
#1975's ab4_consumer_semantic_read grants the concept features at the levels the
seeded definitions already include. Alembic may apply those before or after this one, so
the outcome doesn't depend on the order. ODRL also retires entitlements and
entitlements-sync; the steward was never seeded with them, so a row that holds them was
changed by an admin.

Downgrade is a no-op: a grant made here is indistinguishable from an admin's later one.

Revision ID: ab3_steward_compliance_rw
Revises: t3_odcs_v320_context
Create Date: 2026-12-12
"""
import json
import logging
from typing import Dict, Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'ab3_steward_compliance_rw'
down_revision: Union[str, None] = 't3_odcs_v320_context'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger('alembic.runtime.migration')

ROLE_NAME = 'Data Steward'
GRANT_FEATURE = 'compliance'
GRANT_LEVEL = 'Read/Write'
# Levels at or above the grant (features.ACCESS_LEVEL_ORDER): a row already there needs nothing.
_AT_OR_ABOVE_GRANT = frozenset({'Read/Write', 'Full', 'Admin'})

# Concept grants of ac1/ac2 (semantic-models, term-mapping), applied on top of each seed.
_CONCEPT_GRANTS = {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'}

# Data Steward as DEFAULT_ROLE_PERMISSIONS seeded it before #1537 (the code default).
_SEED_CODE = {
    'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
    'data-catalog': 'Read/Write', 'teams': 'Read-only', 'projects': 'Read-only',
    'business-glossary': 'Read/Write', 'compliance': 'Read-only', 'process-workflows': 'Read-only',
    'data-asset-reviews': 'Read/Write', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
}

# Data Steward as data/settings.yaml seeded it before #1537 (used when the roles file exists).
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


# Keys that other 1.2 migrations or seeds write, so a row holding them is still a seeded
# one: feature -> the levels they give Data Steward ('None' is no access).
_OWNED_ELSEWHERE: Dict[str, frozenset] = {
    'authority-resolution': frozenset({'Read/Write', 'None'}),  # ak4 (ARF)
    'access-policies': frozenset({'Read/Write', 'None'}),       # ODRL's seed
}


def _owned_elsewhere(feature: str, level: object) -> bool:
    levels = _OWNED_ELSEWHERE.get(feature)
    return levels is not None and isinstance(level, str) and level in levels


def _with_concept_grants(seed: Dict[str, str]) -> Dict[str, str]:
    return {**seed, **_CONCEPT_GRANTS}


def _as_seeded(seed: Dict[str, str]) -> Dict[str, str]:
    """The levels the seeder stores for a definition: unnamed NONE-less features get their fallback."""
    return {**_NO_NONE_FALLBACK, **seed}


# The YAML seed alone has no concept grants: a fresh install from it never ran ac1/ac2.
SEEDED_DEFINITIONS = (
    _as_seeded(_with_concept_grants(_SEED_CODE)),
    _as_seeded(_with_concept_grants(_SEED_YAML)),
    _as_seeded(dict(_SEED_YAML)),
)


def _levels_equal(row: Dict[str, str], seed: Dict[str, str]) -> bool:
    # A feature the seed names but the row lacks isn't one this install has (the seeder
    # writes only known features), so it's ignored. Every other feature the row has must
    # match, except the keys other migrations own (_OWNED_ELSEWHERE).
    return all(
        level == seed.get(feature, 'None') or _owned_elsewhere(feature, level)
        for feature, level in row.items()
    )


def matches_seeded_definition(row: Dict[str, str]) -> bool:
    """Whether a stored Data Steward row equals one of the seeded definitions."""
    return any(_levels_equal(row, seed) for seed in SEEDED_DEFINITIONS)


def granted(row: Dict[str, str]) -> Dict[str, str]:
    """The row with compliance set to the Data Steward grant."""
    return {**row, GRANT_FEATURE: GRANT_LEVEL}


def _parse(raw: Optional[str]) -> Optional[Dict[str, str]]:
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def upgrade() -> None:
    conn = op.get_bind()
    if not sa.inspect(conn).has_table('app_roles'):
        return
    rows = conn.execute(
        sa.text("SELECT id, feature_permissions FROM app_roles WHERE name = :name"),
        {'name': ROLE_NAME},
    ).fetchall()
    for role_id, raw in rows:
        current = _parse(raw)
        if current is None:
            logger.warning(
                "Data Steward role %s: feature permissions aren't readable; compliance left unchanged.",
                role_id,
            )
            continue
        if current.get(GRANT_FEATURE) in _AT_OR_ABOVE_GRANT:
            continue
        if not matches_seeded_definition(current):
            logger.warning(
                "Data Steward role %s was changed by an admin, so compliance Read/Write was not "
                "added. To give stewards compliance access, set Compliance to Read/Write for this "
                "role in Settings > Roles.",
                role_id,
            )
            continue
        conn.execute(
            sa.text("UPDATE app_roles SET feature_permissions = :fp WHERE id = :id"),
            {'fp': json.dumps(granted(current)), 'id': role_id},
        )


def downgrade() -> None:
    # No-op: see the module docstring.
    pass
