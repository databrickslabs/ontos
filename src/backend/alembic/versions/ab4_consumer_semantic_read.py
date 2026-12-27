"""Give the seeded default roles their concept permissions (safe migrate)

#1957: consumers got 403 on /api/semantic-links/... and /api/semantic-models/..., so
the concepts linked to products and contracts were hidden from them. The in-code
default (DEFAULT_ROLE_PERMISSIONS) already granted the concept features, but
data/settings.yaml, which a fresh install seeds from, didn't name them for any
non-admin role; ac1/ac2 granted them only to rows that existed when they ran. The
seed now names them, mirroring business-glossary:

  - Data Governance Officer: semantic-models Admin, term-mapping Admin
  - Data Steward:            semantic-models Read/Write, term-mapping Read/Write
  - Data Consumer:           semantic-models Read-only
  - Data Producer:           semantic-models Read-only (term-mapping stays None)

The seeder only creates missing roles, so an existing install keeps its rows. This
migration grants the same levels to an existing row only when the row still equals a
seeded definition of its role (what the seeder wrote from the code default or from
settings.yaml). Role rows are editable: a row an admin changed is left alone, and the
skip is logged so an admin can grant it by hand in Settings > Roles. The pattern is
ab3_steward_compliance_rw's (#1537).

Snapshots are kept here, not read from settings.yaml, so later edits to the seed
don't move this migration. A feature a row doesn't have (the seeder writes only
known features) is not compared, and a row seeded before 4849ee91 may hold 'None' for
process-workflows and access-grants (see _HISTORIC_NONE). An empty or partial row (one
missing a _CORE_FEATURES entry) is never taken as seeded, and a concept value that isn't
an access level is reported as unrecognized, not granted over. The keys other 1.2
migrations and seeds own (_OWNED_ELSEWHERE) aren't compared either: ARF's
ak4_authority_resolution_grants adds authority-resolution, #1937's
ab3_steward_compliance_rw raises the steward's compliance to Read/Write, and ODRL seeds
access-policies; each only at the level it gives the role. Alembic may apply those before
or after this one, so the outcome doesn't depend on the order. ODRL also retires
entitlements and entitlements-sync: a row without them isn't compared on them, and one that
still holds them must hold the seeded level. A legacy feature id the app renames on read
(security -> security-features) is compared under its current name. A feature a row already has at the granted level or above is left alone,
and a row with nothing left to grant is not reported.

Downgrade is a no-op: a grant made here is indistinguishable from an admin's later one.

Revision ID: ab4_consumer_semantic_read
Revises: v2_access_policy_releases
Create Date: 2026-12-12
"""
import json
import logging
from typing import Dict, Optional, Sequence, Tuple, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'ab4_consumer_semantic_read'
down_revision: Union[str, None] = 'v2_access_policy_releases'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger('alembic.runtime.migration')

# FeatureAccessLevel values and their order (features.ACCESS_LEVEL_ORDER). A feature at or
# above its grant already has it.
_LEVEL_RANK = {'None': 0, 'Read-only': 1, 'Use': 1.5, 'Filtered': 2, 'Read/Write': 3, 'Full': 4, 'Admin': 5}

# Names the Settings > Roles page shows, for the skip warning.
_FEATURE_NAMES = {'semantic-models': 'Concept Browser', 'term-mapping': 'Term Mapping'}

# role name -> {feature: level} this migration grants (the new seed).
GRANTS: Dict[str, Dict[str, str]] = {
    'Data Governance Officer': {'semantic-models': 'Admin', 'term-mapping': 'Admin'},
    'Data Steward': {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},
    'Data Consumer': {'semantic-models': 'Read-only'},
    'Data Producer': {'semantic-models': 'Read-only'},
}

# Each role as DEFAULT_ROLE_PERMISSIONS seeds it (the code default, used when the roles
# file is missing). They already name the concept features at the granted levels, so a row
# equal to one needs no grant; they're here so such a row isn't reported as changed by an
# admin. The code defaults gained the concept features in 48e5e05b, together with ac1, and
# ac1/ac2 granted them to every row that existed then, so no unchanged code-seeded row is
# at 'None' for them.
_SEED_CODE: Dict[str, Dict[str, str]] = {
    'Data Governance Officer': {
        'data-domains': 'Admin', 'data-products': 'Admin', 'data-contracts': 'Admin',
        'data-catalog': 'Admin', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Admin', 'semantic-models': 'Admin', 'term-mapping': 'Admin',
        'compliance': 'Admin', 'process-workflows': 'Read-only', 'estate-manager': 'Admin',
        'master-data': 'Admin', 'security-features': 'Admin', 'entitlements': 'Admin',
        'entitlements-sync': 'Admin', 'data-asset-reviews': 'Admin', 'catalog-commander': 'Full',
        'comments': 'Read/Write',
    },
    'Data Steward': {
        'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
        'data-catalog': 'Read/Write', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Read/Write', 'semantic-models': 'Read/Write',
        'term-mapping': 'Read/Write', 'compliance': 'Read-only', 'process-workflows': 'Read-only',
        'data-asset-reviews': 'Read/Write', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
    },
    'Data Consumer': {
        'data-domains': 'Read-only', 'data-products': 'Read-only', 'data-contracts': 'Read-only',
        'data-catalog': 'Read-only', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Read-only', 'semantic-models': 'Read-only',
        'process-workflows': 'Read-only', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
    },
    'Data Producer': {
        'data-domains': 'Read-only', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
        'data-catalog': 'Read-only', 'teams': 'Read/Write', 'projects': 'Read/Write',
        'business-glossary': 'Read-only', 'semantic-models': 'Read-only',
        'process-workflows': 'Read-only', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
    },
}

# Each role as data/settings.yaml seeded it before #1957 (used when the roles file exists).
_SEED_YAML: Dict[str, Dict[str, str]] = {
    'Data Governance Officer': {
        'data-domains': 'Admin', 'data-products': 'Admin', 'data-contracts': 'Admin',
        'datasets': 'Admin', 'data-catalog': 'Admin', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Admin', 'compliance': 'Admin', 'estate-manager': 'Admin',
        'master-data': 'Admin', 'security-features': 'Admin', 'entitlements': 'Admin',
        'entitlements-sync': 'Admin', 'data-asset-reviews': 'Admin', 'catalog-commander': 'Full',
        'comments': 'Read/Write', 'process-workflows': 'Read-only', 'access-grants': 'Admin',
    },
    'Data Steward': {
        'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
        'datasets': 'Read/Write', 'data-catalog': 'Read/Write', 'teams': 'Read-only',
        'projects': 'Read-only', 'business-glossary': 'Read/Write', 'compliance': 'Read-only',
        'data-asset-reviews': 'Read/Write', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
        'process-workflows': 'Read-only', 'access-grants': 'Read/Write',
    },
    'Data Consumer': {
        'data-domains': 'Read-only', 'data-products': 'Read-only', 'data-contracts': 'Read-only',
        'datasets': 'Read-only', 'data-catalog': 'Read-only', 'teams': 'Read-only',
        'projects': 'Read-only', 'business-glossary': 'Read-only', 'catalog-commander': 'Read-only',
        'comments': 'Read/Write', 'process-workflows': 'Read-only', 'access-grants': 'Read-only',
    },
    'Data Producer': {
        'data-domains': 'Read-only', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
        'datasets': 'Read/Write', 'data-catalog': 'Read-only', 'teams': 'Read/Write',
        'projects': 'Read/Write', 'business-glossary': 'Read-only', 'catalog-commander': 'Read-only',
        'comments': 'Read/Write', 'process-workflows': 'Read-only', 'access-grants': 'Read/Write',
    },
}

# Features whose allowed levels have no NONE (features.py IMPLICIT_FEATURE_LEVELS). The
# seeder gives a role that doesn't name one its lowest allowed level, not NONE.
_NO_NONE_FALLBACK = {'process-workflows': 'Read-only', 'access-grants': 'Read-only', 'comments': 'Read-only'}

# These two allowed NONE until 4849ee91, and neither settings.yaml nor (for access-grants)
# the code default named them before it, so a row seeded by an older release stores 'None'
# where the snapshot names a level. No migration rewrote those rows, and 'None' can't be
# saved for them any more, so it's read as the older seed, not as an admin's change.
_HISTORIC_NONE = {'process-workflows', 'access-grants'}


def _as_seeded(seed: Dict[str, str]) -> Dict[str, str]:
    """The levels the seeder stores for a definition: unnamed NONE-less features get their fallback."""
    return {**_NO_NONE_FALLBACK, **seed}


SEEDED_DEFINITIONS: Dict[str, Tuple[Dict[str, str], ...]] = {
    role: (_as_seeded(_SEED_CODE[role]), _as_seeded(_SEED_YAML[role])) for role in GRANTS
}


# Keys that other 1.2 migrations or seeds write, so a row holding them is still a seeded
# one: role -> feature -> the levels they set ('None' is no access). authority-resolution at
# the level ak4_authority_resolution_grants gives the role, access-policies at ODRL's seed
# level, and the steward's compliance at ab3_steward_compliance_rw's Read/Write.
_OWNED_ELSEWHERE: Dict[str, Dict[str, frozenset]] = {
    'Data Governance Officer': {
        'authority-resolution': frozenset({'Admin', 'None'}),
        'access-policies': frozenset({'Admin', 'None'}),
    },
    'Data Steward': {
        'authority-resolution': frozenset({'Read/Write', 'None'}),
        'access-policies': frozenset({'Read/Write', 'None'}),
        'compliance': frozenset({'Read/Write'}),
    },
    'Data Consumer': {'authority-resolution': frozenset({'Read-only', 'None'})},
    'Data Producer': {'authority-resolution': frozenset({'Read-only', 'None'})},
}

# Feature ids the app renames when it reads a role (settings_manager FEATURE_ID_MIGRATIONS).
# No migration rewrote the stored rows, so an older row may still hold the old id.
_LEGACY_FEATURE_IDS = {'security': 'security-features'}


def _owned_elsewhere(role: str, feature: str, level: object) -> bool:
    levels = _OWNED_ELSEWHERE.get(role, {}).get(feature)
    return levels is not None and isinstance(level, str) and level in levels


def _level_matches(feature: str, level: object, seeded: str) -> bool:
    if level == seeded:
        return True
    return feature in _HISTORIC_NONE and level == 'None'


def _levels_equal(role: str, row: Dict[str, object], seed: Dict[str, str]) -> bool:
    # A feature the seed names but the row lacks isn't one this install has (the seeder
    # writes only known features), so it's ignored. Every other feature the row has must
    # match, except the keys other migrations own (_OWNED_ELSEWHERE).
    return all(
        _level_matches(feature, level, seed.get(feature, 'None')) or _owned_elsewhere(role, feature, level)
        for feature, level in row.items()
    )


# Features every seeded row holds: they're in every seed of these roles and have been
# features since 2025-09 (data-domains/-products/-contracts since ba10c7ab, teams and
# projects since 2ba27b43), well before ac1. A row without one of them isn't what the
# seeder wrote, even if the features it does hold agree with a seed.
_CORE_FEATURES = ('data-domains', 'data-products', 'data-contracts', 'teams', 'projects')


def matches_seeded_definition(role: str, row: Dict[str, object]) -> bool:
    """Whether a stored row of ``role`` equals one of its seeded definitions.

    The row must hold every core feature (so an empty or partial row never matches:
    the seeder writes every known feature), and every feature it holds must match.
    """
    row = {_LEGACY_FEATURE_IDS.get(feature, feature): level for feature, level in row.items()}
    return (all(feature in row for feature in _CORE_FEATURES)
            and any(_levels_equal(role, row, seed) for seed in SEEDED_DEFINITIONS[role]))


def unrecognized(role: str, row: Dict[str, object]) -> Dict[str, object]:
    """The role's granted features whose stored value isn't an access level at all."""
    return {
        feature: row[feature] for feature in GRANTS[role]
        if feature in row and not (isinstance(row[feature], str) and row[feature] in _LEVEL_RANK)
    }


def _has(level: object, wanted: str) -> bool:
    return isinstance(level, str) and _LEVEL_RANK.get(level, -1) >= _LEVEL_RANK[wanted]


def pending(role: str, row: Dict[str, object]) -> Dict[str, str]:
    """The grants of ``role`` the row doesn't have yet (a level below the grant, or none)."""
    return {feature: level for feature, level in GRANTS[role].items() if not _has(row.get(feature), level)}


def granted(role: str, row: Dict[str, object]) -> Dict[str, object]:
    """The row with the role's pending grants applied; levels at or above a grant are kept."""
    return {**row, **pending(role, row)}


def _parse(raw: Optional[str]) -> Optional[Dict[str, object]]:
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _describe(grants: Dict[str, str]) -> str:
    return ' and '.join(f"{_FEATURE_NAMES.get(f, f)} to {level}" for f, level in grants.items())


def upgrade() -> None:
    conn = op.get_bind()
    if not sa.inspect(conn).has_table('app_roles'):
        return
    for role in GRANTS:
        rows = conn.execute(
            sa.text("SELECT id, feature_permissions FROM app_roles WHERE name = :name"),
            {'name': role},
        ).fetchall()
        for role_id, raw in rows:
            current = _parse(raw)
            if not current:
                logger.warning(
                    "%s role %s: feature permissions are empty or not readable; "
                    "concept permissions left unchanged.",
                    role, role_id,
                )
                continue
            if not pending(role, current):
                continue
            bad = unrecognized(role, current)
            if bad:
                logger.warning(
                    "%s role %s holds an unrecognized value for %s, so its concept permissions "
                    "were not added. To grant them, set %s for this role in Settings > Roles.",
                    role, role_id, ', '.join(sorted(bad)), _describe(pending(role, current)),
                )
                continue
            if not matches_seeded_definition(role, current):
                logger.warning(
                    "%s role %s differs from its seeded definition (it was changed, e.g. by an "
                    "admin), so its concept permissions were not added. To grant them, set %s "
                    "for this role in Settings > Roles.",
                    role, role_id, _describe(pending(role, current)),
                )
                continue
            conn.execute(
                sa.text("UPDATE app_roles SET feature_permissions = :fp WHERE id = :id"),
                {'fp': json.dumps(granted(role, current)), 'id': role_id},
            )


def downgrade() -> None:
    # No-op: see the module docstring.
    pass
