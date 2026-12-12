"""Give the seeded Data Consumer role semantic-models Read-only (safe migrate)

#1957: consumers got 403 on /api/semantic-links/... and /api/semantic-models/..., so
the concepts linked to products and contracts were hidden from them. The in-code
default (DEFAULT_ROLE_PERMISSIONS) already granted semantic-models Read-only, but
data/settings.yaml, which a fresh install seeds from, didn't; ac1/ac2 granted it only
to rows that existed when they ran. The seed now grants it, but the seeder only creates
missing roles, so an existing install keeps its row.

This migration grants the same level to an existing Data Consumer row only when the
row still equals a seeded definition (what the seeder wrote from the code default or
from settings.yaml). Role rows are editable: a row an admin changed is left alone,
and the skip is logged so an admin can grant it by hand in Settings > Roles. The
pattern is ab3_steward_compliance_rw's (#1537).

Snapshots are kept here, not read from settings.yaml, so later edits to the seed
don't move this migration. A feature a row doesn't have (the seeder writes only
known features) is not compared, and a row seeded before 4849ee91 may hold 'None' for
process-workflows and access-grants (see _HISTORIC_NONE). An empty row is
never taken as seeded. A row that reads concepts already (Read-only or above) is left alone.

Downgrade is a no-op: a grant made here is indistinguishable from an admin's later one.

Revision ID: ab4_consumer_semantic_read
Revises: v111_merge_t2_outbox
Create Date: 2026-12-12
"""
import json
import logging
from typing import Dict, Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'ab4_consumer_semantic_read'
down_revision: Union[str, None] = 'v111_merge_t2_outbox'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger('alembic.runtime.migration')

ROLE_NAME = 'Data Consumer'
GRANT_FEATURE = 'semantic-models'
GRANT_LEVEL = 'Read-only'
# Levels that already include the grant (FeatureAccessLevel values at or above Read-only).
# A row with one of them reads concepts already, so it's left alone without a warning.
_READS_ALREADY = {'Read-only', 'Filtered', 'Read/Write', 'Full', 'Admin'}

# Data Consumer as DEFAULT_ROLE_PERMISSIONS seeds it (the code default, used when the
# roles file is missing). It already names semantic-models Read-only, so a row equal to
# it needs no grant; it's here so such a row isn't reported as changed by an admin.
# The code default gained semantic-models in 48e5e05b, together with ac1, and ac1/ac2
# granted it to every row that existed then, so no unchanged code-seeded row is at
# 'None'. (With today's features such a row equals the _SEED_YAML one anyway, and is
# granted as that.)
_SEED_CODE = {
    'data-domains': 'Read-only', 'data-products': 'Read-only', 'data-contracts': 'Read-only',
    'data-catalog': 'Read-only', 'teams': 'Read-only', 'projects': 'Read-only',
    'business-glossary': 'Read-only', 'semantic-models': 'Read-only',
    'process-workflows': 'Read-only', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
}

# Data Consumer as data/settings.yaml seeded it before #1957 (used when the roles file exists).
_SEED_YAML = {
    'data-domains': 'Read-only', 'data-products': 'Read-only', 'data-contracts': 'Read-only',
    'datasets': 'Read-only', 'data-catalog': 'Read-only', 'teams': 'Read-only',
    'projects': 'Read-only', 'business-glossary': 'Read-only', 'catalog-commander': 'Read-only',
    'comments': 'Read/Write', 'process-workflows': 'Read-only', 'access-grants': 'Read-only',
}

# Features whose allowed levels have no NONE (features.py IMPLICIT_FEATURE_LEVELS). The
# seeder gives a role that doesn't name one its lowest allowed level, not NONE.
_NO_NONE_FALLBACK = {'process-workflows': 'Read-only', 'access-grants': 'Read-only', 'comments': 'Read-only'}

# These two allowed NONE until 4849ee91, and settings.yaml didn't name them before it, so a
# row seeded by an older release stores 'None' where the snapshot says 'Read-only'. No
# migration rewrote those rows, and 'None' can't be saved for them any more, so it's read
# as the older seed, not as an admin's change.
_HISTORIC_NONE = {'process-workflows', 'access-grants'}


def _as_seeded(seed: Dict[str, str]) -> Dict[str, str]:
    """The levels the seeder stores for a definition: unnamed NONE-less features get their fallback."""
    return {**_NO_NONE_FALLBACK, **seed}


SEEDED_DEFINITIONS = (
    _as_seeded(_SEED_CODE),
    _as_seeded(_SEED_YAML),
)


def _level_matches(feature: str, level: str, seeded: str) -> bool:
    if level == seeded:
        return True
    return feature in _HISTORIC_NONE and level == 'None' and seeded == 'Read-only'


def _levels_equal(row: Dict[str, str], seed: Dict[str, str]) -> bool:
    # A feature the seed names but the row lacks isn't one this install has (the seeder
    # writes only known features), so it's ignored. Every feature the row has must match.
    return all(_level_matches(feature, level, seed.get(feature, 'None')) for feature, level in row.items())


def matches_seeded_definition(row: Dict[str, str]) -> bool:
    """Whether a stored Data Consumer row equals one of the seeded definitions.

    An empty row never does: the seeder writes every known feature.
    """
    return bool(row) and any(_levels_equal(row, seed) for seed in SEEDED_DEFINITIONS)


def granted(row: Dict[str, str]) -> Dict[str, str]:
    """The row with semantic-models set to the Data Consumer grant."""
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
        if not current:
            logger.warning(
                "Data Consumer role %s: feature permissions are empty or not readable; "
                "semantic-models left unchanged.",
                role_id,
            )
            continue
        level = current.get(GRANT_FEATURE)
        if isinstance(level, str) and level in _READS_ALREADY:
            continue
        if not matches_seeded_definition(current):
            logger.warning(
                "Data Consumer role %s was changed by an admin, so semantic-models Read-only was "
                "not added. To let consumers see linked concepts, set Concept Browser to "
                "Read-only for this role in Settings > Roles.",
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
