"""Give the seeded default roles compliance-template-values (safe migrate)

#731 adds the compliance-template-values feature: Read-only lets a role see a product's
compliance fields, Read/Write lets it fill them (and so publish a product a mandatory
template applies to). The seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) gives
it to the default roles on a fresh install:

  - Data Governance Officer, Data Steward, Data Producer: Read/Write
  - Data Consumer, Security Officer:                      Read-only

The seeder only creates missing roles and the startup backfill only updates Admin, so on
an upgraded install these rows hold no key and the roles have no access. This migration
grants the seeded levels to an existing row only when the row still equals a seeded
definition of its role. Role rows are editable: a row an admin changed is left alone,
and the skip is logged so an admin can grant it by hand in Settings > Roles. The pattern
is ab3_steward_compliance_rw's (#1537) and ab4_consumer_semantic_read's (#1957).

The snapshots are development's seed before #731, from the code default and from
settings.yaml. They are also what the earlier grants leave an older seeded row at: ab3
raised the Steward's compliance, ab4 added the concept features, v1_access_policies added
access-policies, v81 dropped entitlements and entitlements-sync and ab5_officer_projects_read
gave the Security Officer projects and data-domains Read-only (#2115). All of them run before
this one. They're kept here, not read from the seed, so later seed edits don't move this
migration. As in ab4: a feature a row doesn't have is not compared (the seeder writes only
known features), a row seeded before 4849ee91 may hold 'None' for process-workflows and
access-grants (_HISTORIC_NONE), a legacy feature id is compared under its current name,
and a row missing a _CORE_FEATURES entry is never taken as seeded. ARF's
ak4_authority_resolution_grants isn't merged yet and may run before or after this one, so
authority-resolution is accepted at the level it gives the role or at 'None'
(_OWNED_ELSEWHERE). A row that already has compliance-template-values at the granted level
or above is left alone; one that holds it at anything lower (even 'None' or a value that
isn't a level) had it written by an admin and is skipped.

Downgrade is a no-op: a grant made here is indistinguishable from an admin's later one.

Revision ID: o5_compliance_values_grant
Revises: o4_compliance_templates
Create Date: 2026-12-18
"""
import json
import logging
from typing import Dict, Optional, Sequence, Tuple, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'o5_compliance_values_grant'
down_revision: Union[str, None] = 'o4_compliance_templates'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger('alembic.runtime.migration')

GRANT_FEATURE = 'compliance-template-values'

# FeatureAccessLevel values and their order (features.ACCESS_LEVEL_ORDER). A row at or
# above its grant already has it.
_LEVEL_RANK = {'None': 0, 'Read-only': 1, 'Use': 1.5, 'Filtered': 2, 'Read/Write': 3, 'Full': 4, 'Admin': 5}

# role name -> the level this migration grants (the #731 seed).
GRANTS: Dict[str, str] = {
    'Data Governance Officer': 'Read/Write',
    'Data Steward': 'Read/Write',
    'Data Producer': 'Read/Write',
    'Data Consumer': 'Read-only',
    'Security Officer': 'Read-only',
}

# Each role as development's DEFAULT_ROLE_PERMISSIONS seeded it before #731 (the code
# default, used when the roles file is missing).
_SEED_CODE: Dict[str, Dict[str, str]] = {
    'Data Governance Officer': {
        'data-domains': 'Admin', 'data-products': 'Admin', 'data-contracts': 'Admin',
        'data-catalog': 'Admin', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Admin', 'semantic-models': 'Admin', 'term-mapping': 'Admin',
        'compliance': 'Admin', 'access-policies': 'Admin', 'process-workflows': 'Read-only',
        'estate-manager': 'Admin', 'master-data': 'Admin', 'security-features': 'Admin',
        'data-asset-reviews': 'Admin', 'catalog-commander': 'Full', 'comments': 'Read/Write',
    },
    'Data Steward': {
        'data-domains': 'Read/Write', 'data-products': 'Read/Write', 'data-contracts': 'Read/Write',
        'data-catalog': 'Read/Write', 'teams': 'Read-only', 'projects': 'Read-only',
        'business-glossary': 'Read/Write', 'semantic-models': 'Read/Write',
        'term-mapping': 'Read/Write', 'compliance': 'Read/Write', 'access-policies': 'Read/Write',
        'process-workflows': 'Read-only', 'data-asset-reviews': 'Read/Write',
        'catalog-commander': 'Read-only', 'comments': 'Read/Write',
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
    'Security Officer': {
        'security-features': 'Admin', 'compliance': 'Read/Write', 'access-policies': 'Admin',
        'process-workflows': 'Read-only', 'data-asset-reviews': 'Read-only', 'comments': 'Read/Write',
        'projects': 'Read-only', 'data-domains': 'Read-only',  # ab5 (#2115)
    },
}

# Each role as development's data/settings.yaml seeded it before #731 (used when the roles
# file exists): the code default plus datasets and access-grants.
_SEED_YAML: Dict[str, Dict[str, str]] = {
    'Data Governance Officer': {**_SEED_CODE['Data Governance Officer'],
                                'datasets': 'Admin', 'access-grants': 'Admin'},
    'Data Steward': {**_SEED_CODE['Data Steward'], 'datasets': 'Read/Write', 'access-grants': 'Read/Write'},
    'Data Consumer': {**_SEED_CODE['Data Consumer'], 'datasets': 'Read-only', 'access-grants': 'Read-only'},
    'Data Producer': {**_SEED_CODE['Data Producer'], 'datasets': 'Read/Write', 'access-grants': 'Read/Write'},
    'Security Officer': {**_SEED_CODE['Security Officer'], 'access-grants': 'Admin'},
}

# Features whose allowed levels have no NONE (features.py IMPLICIT_FEATURE_LEVELS), apart
# from compliance-template-values itself. The seeder gives a role that doesn't name one its
# lowest allowed level, not NONE.
_NO_NONE_FALLBACK = {'process-workflows': 'Read-only', 'access-grants': 'Read-only', 'comments': 'Read-only'}

# These two allowed NONE until 4849ee91 and an older seed didn't name them, so a row seeded
# by an older release may store 'None' where the snapshot names a level (see ab4).
_HISTORIC_NONE = {'process-workflows', 'access-grants'}


def _as_seeded(seed: Dict[str, str]) -> Dict[str, str]:
    """The levels the seeder stores for a definition: unnamed NONE-less features get their fallback."""
    return {**_NO_NONE_FALLBACK, **seed}


SEEDED_DEFINITIONS: Dict[str, Tuple[Dict[str, str], ...]] = {
    role: (_as_seeded(_SEED_CODE[role]), _as_seeded(_SEED_YAML[role])) for role in GRANTS
}

# Keys another 1.2 migration writes to a seeded row: role -> feature -> the levels ('None'
# is no access). ARF's ak4 (not merged yet) adds authority-resolution at these levels.
# ab5_officer_projects_read (#2115, an ancestor) grants the Security Officer projects and
# data-domains only where its own matcher takes the row as seeded; a row it skipped may
# still equal this snapshot elsewhere, so 'None' is accepted there too, as before ab5.
_OWNED_ELSEWHERE: Dict[str, Dict[str, frozenset]] = {
    'Data Governance Officer': {'authority-resolution': frozenset({'Admin', 'None'})},
    'Data Steward': {'authority-resolution': frozenset({'Read/Write', 'None'})},
    'Data Consumer': {'authority-resolution': frozenset({'Read-only', 'None'})},
    'Data Producer': {'authority-resolution': frozenset({'Read-only', 'None'})},
    'Security Officer': {'authority-resolution': frozenset({'Read-only', 'None'}),
                         'projects': frozenset({'Read-only', 'None'}),
                         'data-domains': frozenset({'Read-only', 'None'})},
}

# Feature ids the app renames when it reads a role (settings_manager FEATURE_ID_MIGRATIONS).
_LEGACY_FEATURE_IDS = {'security': 'security-features'}

# Features every seeded row holds (the seeder writes every known feature, so the Security
# Officer's row holds them too, at 'None' or at its seeded level). A row without one isn't
# what the seeder wrote.
_CORE_FEATURES = ('data-domains', 'data-products', 'data-contracts', 'teams', 'projects')


def _owned_elsewhere(role: str, feature: str, level: object) -> bool:
    levels = _OWNED_ELSEWHERE.get(role, {}).get(feature)
    return levels is not None and isinstance(level, str) and level in levels


def _level_matches(feature: str, level: object, seeded: str) -> bool:
    if level == seeded:
        return True
    return feature in _HISTORIC_NONE and level == 'None'


def _levels_equal(role: str, row: Dict[str, object], seed: Dict[str, str]) -> bool:
    # Every feature the row holds must match (a feature the seed doesn't name is 'None'),
    # except the keys other migrations own. compliance-template-values isn't in the seed:
    # a row holding it at all, even at 'None', had it written by someone (an admin), so
    # it never matches.
    return GRANT_FEATURE not in row and all(
        _level_matches(feature, level, seed.get(feature, 'None')) or _owned_elsewhere(role, feature, level)
        for feature, level in row.items()
    )


def matches_seeded_definition(role: str, row: Dict[str, object]) -> bool:
    """Whether a stored row of ``role`` equals one of its seeded definitions."""
    row = {_LEGACY_FEATURE_IDS.get(feature, feature): level for feature, level in row.items()}
    return (all(feature in row for feature in _CORE_FEATURES)
            and any(_levels_equal(role, row, seed) for seed in SEEDED_DEFINITIONS[role]))


def has_grant(role: str, row: Dict[str, object]) -> bool:
    """Whether the row already holds the role's grant level or above."""
    level = row.get(GRANT_FEATURE)
    return isinstance(level, str) and _LEVEL_RANK.get(level, -1) >= _LEVEL_RANK[GRANTS[role]]


def granted(role: str, row: Dict[str, object]) -> Dict[str, object]:
    """The row with compliance-template-values at the role's grant level."""
    return {**row, GRANT_FEATURE: GRANTS[role]}


def _parse(raw: Optional[str]) -> Optional[Dict[str, object]]:
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def upgrade() -> None:
    # The grant reads the roles, so it needs a live connection: `alembic upgrade --sql`
    # emits nothing for it (the SQL script can't branch on the stored rows).
    if op.get_context().as_sql:
        return
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if not inspector.has_table('app_roles'):
        return
    # Stamp the change like a role edit (the column's onupdate doesn't fire for raw SQL)
    touch = ", updated_at = CURRENT_TIMESTAMP" if any(
        c['name'] == 'updated_at' for c in inspector.get_columns('app_roles')) else ""
    for role, level in GRANTS.items():
        rows = conn.execute(
            sa.text("SELECT id, feature_permissions FROM app_roles WHERE name = :name"),
            {'name': role},
        ).fetchall()
        for role_id, raw in rows:
            current = _parse(raw)
            if not current:
                logger.warning(
                    "%s role %s: feature permissions are empty or not readable; "
                    "Compliance Template Values left unchanged.",
                    role, role_id,
                )
                continue
            if has_grant(role, current):
                continue
            if not matches_seeded_definition(role, current):
                logger.warning(
                    "%s role %s differs from its seeded definition (it was changed, e.g. by an "
                    "admin), so Compliance Template Values %s was not added. To let this role see "
                    "or fill compliance fields, set Compliance Template Values to %s for it in "
                    "Settings > Roles.",
                    role, role_id, level, level,
                )
                continue
            conn.execute(
                sa.text(f"UPDATE app_roles SET feature_permissions = :fp{touch} WHERE id = :id"),
                {'fp': json.dumps(granted(role, current)), 'id': role_id},
            )


def downgrade() -> None:
    # No-op: see the module docstring.
    pass
