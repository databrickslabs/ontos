"""Grant the Authority Resolution feature to the seeded default roles (ARF 1.2.0, R7)

Revision ID: ak4_authority_resolution_grants
Revises: ak3_merge_ak2_s2
Create Date: 2026-11-22

Existing installs were seeded before ``authority-resolution`` existed, and
``ensure_default_roles_exist`` only creates missing roles, so the new defaults reach
fresh installs only. This grants the same levels to an existing role row:

  - Admin, Data Governance Officer : Admin       (activate, retire, ceiling, delete)
  - Data Steward                   : Read/Write  (author drafts, review, affirm, test)
  - Security Officer, Data Producer, Data Consumer : Read-only (view, resolve)

Same rule as ODRL's v1_access_policies, #1937's ab3_steward_compliance_rw and #1975's
ab4_consumer_semantic_read (Lars's decision, 2026-12-13): the grant goes only to a row
that still equals a seeded definition of its role (what the seeder wrote from the code
default or from data/settings.yaml before ARF). Role rows are editable: a row an admin
changed is left alone, and the skip is logged so an admin can grant Authority Resolution
by hand in Settings > Roles. A granted row's ``updated_at`` is stamped, like a role edit.

Snapshots are kept here, not read from the seed, so later seed edits don't move this
migration. They are the seed of v1.1.0.1, the same as development's before ARF. A
feature a row doesn't have (the seeder writes only known features) is not compared, and
a row seeded before 4849ee91 may hold 'None' for process-workflows and access-grants
(_HISTORIC_NONE). An empty or partial row (one missing a _CORE_FEATURES entry) is never
taken as seeded, and an authority-resolution value that isn't an access level is
reported, not granted over. The keys other 1.2 migrations and seeds write aren't
compared either, each only at the level it gives the role (_OWNED_ELSEWHERE): ab3 raises
the steward's compliance to Read/Write, ab4 grants the concept features (semantic-models,
term-mapping), and ODRL seeds access-policies. Alembic may apply those before or after
this one, so the outcome doesn't depend on the order. ODRL also retires entitlements and
entitlements-sync: a row without them isn't compared on them, and one that still holds
them must hold the seeded level. A legacy feature id the app renames on read
(security -> security-features) is compared under its current name. A row that already
has authority-resolution at the granted level or above is left alone, and not reported.

The downgrade removes only the keys whose value is still the level this migration set.
It can't tell a grant this migration wrote from the same level an admin set by hand
afterwards (for example after the warning), so it removes that one too.
"""
import json
import logging
from typing import Dict, Mapping, Optional, Sequence, Tuple, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'ak4_authority_resolution_grants'
down_revision: Union[str, None] = 'ak3_merge_ak2_s2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger('alembic.runtime.migration')

FEATURE_ID = 'authority-resolution'

# role name -> level. Strings are the FeatureAccessLevel values as stored in
# app_roles.feature_permissions ("Admin" / "Read/Write" / "Read-only" / "None").
_GRANTS: Dict[str, str] = {
    'Admin': 'Admin',
    'Data Governance Officer': 'Admin',
    'Data Steward': 'Read/Write',
    'Security Officer': 'Read-only',
    'Data Producer': 'Read-only',
    'Data Consumer': 'Read-only',
}

# FeatureAccessLevel values and their order (features.ACCESS_LEVEL_ORDER). 'Use' (the
# Authority Resolution level, above Read-only and below Read/Write) is compared only
# against Read-only and Read/Write here, so its rank just has to sit between them.
_LEVEL_RANK = {'None': 0, 'Read-only': 1, 'Use': 1.5, 'Filtered': 2, 'Read/Write': 3, 'Full': 4, 'Admin': 5}

# Each non-admin role as DEFAULT_ROLE_PERMISSIONS seeded it before ARF (the code default,
# used when the roles file is missing).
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
    'Security Officer': {
        'security-features': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
        'compliance': 'Read/Write', 'process-workflows': 'Read-only',
        'data-asset-reviews': 'Read-only', 'comments': 'Read/Write',
    },
}

# Each non-admin role as data/settings.yaml seeded it before ARF (used when the roles
# file exists).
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
    'Security Officer': {
        'security-features': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
        'compliance': 'Read/Write', 'data-asset-reviews': 'Read-only', 'comments': 'Read/Write',
        'process-workflows': 'Read-only', 'access-grants': 'Admin',
    },
}

# The rows v1.0.0 to v1.0.2 seeded from the code default (no roles file), as the seeder
# filled them: an unnamed feature at 'None', or at its lowest level where 'None' isn't
# allowed (access-grants at Read-only). Only the roles whose v1.0 row differs from the
# v1.1 snapshots: these had no access-grants default and, for the producer, no
# semantic-models yet. Computed from the v1.0.2 seeder and features (v1.0.0, v1.0.1 the same).
_SEED_CODE_V10: Dict[str, Dict[str, str]] = {
    'Data Governance Officer': {
        'access-grants': 'Read-only', 'catalog-commander': 'Full', 'comments': 'Read/Write',
        'compliance': 'Admin', 'data-asset-reviews': 'Admin', 'data-catalog': 'Admin',
        'data-contracts': 'Admin', 'data-domains': 'Admin', 'data-products': 'Admin',
        'entitlements': 'Admin', 'entitlements-sync': 'Admin', 'estate-manager': 'Admin',
        'master-data': 'Admin', 'process-workflows': 'Read-only', 'projects': 'Read-only',
        'security-features': 'Admin', 'teams': 'Read-only',
    },
    'Data Steward': {
        'access-grants': 'Read-only', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
        'compliance': 'Read-only', 'data-asset-reviews': 'Read/Write', 'data-catalog': 'Read/Write',
        'data-contracts': 'Read/Write', 'data-domains': 'Read/Write', 'data-products': 'Read/Write',
        'process-workflows': 'Read-only', 'projects': 'Read-only', 'teams': 'Read-only',
    },
    'Data Producer': {
        'access-grants': 'Read-only', 'catalog-commander': 'Read-only', 'comments': 'Read/Write',
        'data-catalog': 'Read-only', 'data-contracts': 'Read/Write', 'data-domains': 'Read-only',
        'data-products': 'Read/Write', 'process-workflows': 'Read-only', 'projects': 'Read/Write',
        'teams': 'Read/Write',
    },
}

# The Admin role: the seeder gives it every feature at Admin (settings.yaml names none).
_ADMIN_ROLE = 'Admin'
_ADMIN_LEVEL = 'Admin'

# Features whose allowed levels have no NONE (features.py IMPLICIT_FEATURE_LEVELS). The
# seeder gives a role that doesn't name one its lowest allowed level, not NONE.
_NO_NONE_FALLBACK = {'process-workflows': 'Read-only', 'access-grants': 'Read-only', 'comments': 'Read-only'}

# These two allowed NONE until 4849ee91, and neither settings.yaml nor (for access-grants)
# the code default named them before it, so a row seeded by an older release stores 'None'
# where the snapshot names a level. It's read as the older seed, not as an admin's change.
_HISTORIC_NONE = {'process-workflows', 'access-grants'}

# Feature ids the app renames when it reads a role (settings_manager FEATURE_ID_MIGRATIONS).
_LEGACY_FEATURE_IDS = {'security': 'security-features'}

# Features every seeded row holds (the seeder writes every known feature, and these have
# been features since 2025-09). A row without one isn't what the seeder wrote.
_CORE_FEATURES = ('data-domains', 'data-products', 'data-contracts', 'teams', 'projects')

# Keys that other 1.2 migrations or seeds write, so a row holding them is still a seeded
# one: role -> feature -> the levels they set ('None' is no access). ab3 (#1937) raises
# the steward's compliance, ab4 (#1975) grants the concept features, ODRL's seed (v1 on
# upgrade, for the steward) gives access-policies, ab5 (#2115) raises the Security
# Officer's projects and data-domains, and o5 (#731) grants compliance-template-values.
# On an install that already runs development, all of them ran before this one.
_OWNED_ELSEWHERE: Dict[str, Dict[str, frozenset]] = {
    'Data Governance Officer': {
        'semantic-models': frozenset({'Admin'}),
        'term-mapping': frozenset({'Admin'}),
        'access-policies': frozenset({'Admin', 'None'}),
        'compliance-template-values': frozenset({'Read/Write'}),
    },
    'Data Steward': {
        'compliance': frozenset({'Read/Write'}),
        'semantic-models': frozenset({'Read/Write'}),
        'term-mapping': frozenset({'Read/Write'}),
        'access-policies': frozenset({'Read/Write', 'None'}),
        'compliance-template-values': frozenset({'Read/Write'}),
    },
    'Data Consumer': {
        'semantic-models': frozenset({'Read-only'}),
        'access-policies': frozenset({'None'}),
        'compliance-template-values': frozenset({'Read-only'}),
    },
    'Data Producer': {
        'semantic-models': frozenset({'Read-only'}),
        'access-policies': frozenset({'None'}),
        'compliance-template-values': frozenset({'Read/Write'}),
    },
    'Security Officer': {
        'access-policies': frozenset({'Admin', 'None'}),
        'projects': frozenset({'Read-only'}),
        'data-domains': frozenset({'Read-only'}),
        'compliance-template-values': frozenset({'Read-only'}),
    },
}


def _as_seeded(seed: Dict[str, str]) -> Dict[str, str]:
    """The levels the seeder stores for a definition: unnamed NONE-less features get their fallback."""
    return {**_NO_NONE_FALLBACK, **seed}


# Per role: the v1.1 code default, settings.yaml, then (where it differs) the v1.0 code default.
SEEDED_DEFINITIONS: Dict[str, Tuple[Dict[str, str], ...]] = {
    role: (_as_seeded(_SEED_CODE[role]), _as_seeded(_SEED_YAML[role]))
    + ((_as_seeded(_SEED_CODE_V10[role]),) if role in _SEED_CODE_V10 else ())
    for role in _SEED_CODE
}


def _owned_elsewhere(role: str, feature: str, level: object) -> bool:
    levels = _OWNED_ELSEWHERE.get(role, {}).get(feature)
    return levels is not None and isinstance(level, str) and level in levels


def _level_matches(feature: str, level: object, seeded: str) -> bool:
    if level == seeded:
        return True
    return feature in _HISTORIC_NONE and level == 'None'


def _levels_equal(role: str, row: Mapping[str, object], seed: Dict[str, str]) -> bool:
    # A feature the seed names but the row lacks isn't one this install has, so it's
    # ignored. Every other feature the row has must match, except the keys other
    # migrations own. authority-resolution itself is in no snapshot: a seeded row has it
    # at 'None' at most.
    return all(
        _level_matches(feature, level, seed.get(feature, 'None')) or _owned_elsewhere(role, feature, level)
        for feature, level in row.items()
    )


def matches_seeded_definition(role: str, row: Mapping[str, object]) -> bool:
    """Whether a stored row of ``role`` equals one of its seeded definitions.

    The row must hold every core feature (an empty or partial row never matches), and
    every feature it holds must match. The Admin row matches when every feature it
    holds is at Admin (authority-resolution: absent or 'None', as for the others).
    """
    row = {_LEGACY_FEATURE_IDS.get(feature, feature): level for feature, level in row.items()}
    if not all(feature in row for feature in _CORE_FEATURES):
        return False
    if role == _ADMIN_ROLE:
        return all(
            level == _ADMIN_LEVEL or (feature == FEATURE_ID and level == 'None')
            for feature, level in row.items()
        )
    return any(_levels_equal(role, row, seed) for seed in SEEDED_DEFINITIONS.get(role, ()))


def _has(level: object, wanted: str) -> bool:
    return isinstance(level, str) and _LEVEL_RANK.get(level, -1) >= _LEVEL_RANK[wanted]


def pending(role: str, row: Optional[Mapping[str, object]]) -> Dict[str, str]:
    """``{feature: level}`` the role's row doesn't have yet (no level, or one below the grant)."""
    level = _GRANTS.get(role)
    if level is None or _has((row or {}).get(FEATURE_ID), level):
        return {}
    return {FEATURE_ID: level}


def _unrecognized(row: Mapping[str, object]) -> bool:
    """authority-resolution holds something that isn't an access level."""
    value = row.get(FEATURE_ID)
    return value is not None and not (isinstance(value, str) and value in _LEVEL_RANK)


def grants_to_add(role_name: str, feature_permissions: Optional[Mapping[str, object]]) -> Dict[str, str]:
    """The ``{feature_id: level}`` this migration adds to a role row, given its grants.

    Empty when the role has no default for the feature, already has it at the granted
    level or above, holds a value that isn't an access level there, or isn't a seeded
    row (empty, partial, or changed by an admin).
    """
    added = pending(role_name, feature_permissions)
    if not added or not feature_permissions or _unrecognized(feature_permissions):
        return {}
    return added if matches_seeded_definition(role_name, feature_permissions) else {}


def _read_permissions(raw: Optional[str]) -> Optional[Dict[str, object]]:
    """A role's feature_permissions as a dict; ``None`` when it isn't a JSON object."""
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if not inspector.has_table('app_roles'):
        return
    # Stamp the change like a role edit (the column's onupdate doesn't fire for raw SQL)
    touch = ", updated_at = CURRENT_TIMESTAMP" if any(
        c['name'] == 'updated_at' for c in inspector.get_columns('app_roles')) else ""
    for role in _GRANTS:
        rows = conn.execute(
            sa.text("SELECT id, feature_permissions FROM app_roles WHERE name = :name"),
            {'name': role},
        ).fetchall()
        for role_id, raw in rows:
            current = _read_permissions(raw)
            if not current:
                logger.warning(
                    "%s role %s: feature permissions are empty or not readable; "
                    "authority-resolution left unchanged.",
                    role, role_id,
                )
                continue
            wanted = pending(role, current)
            if not wanted:
                continue
            level = wanted[FEATURE_ID]
            if _unrecognized(current):
                logger.warning(
                    "%s role %s holds an unrecognized value for authority-resolution, so it was "
                    "not granted. To grant it, set Authority Resolution to %s for this role in "
                    "Settings > Roles.",
                    role, role_id, level,
                )
                continue
            if not matches_seeded_definition(role, current):
                logger.warning(
                    "%s role %s doesn't match a seeded definition of the role (for example, an "
                    "admin changed it), so authority-resolution %s was not added. To grant it, "
                    "set Authority Resolution to %s for this role in Settings > Roles.",
                    role, role_id, level, level,
                )
                continue
            conn.execute(
                sa.text(f"UPDATE app_roles SET feature_permissions = :fp{touch} WHERE id = :id"),
                {'fp': json.dumps({**current, **wanted}), 'id': role_id},
            )


def downgrade() -> None:
    """Remove the key only where it still holds the level this migration set."""
    conn = op.get_bind()
    if not sa.inspect(conn).has_table('app_roles'):
        return
    rows = conn.execute(sa.text("SELECT id, name, feature_permissions FROM app_roles")).fetchall()
    for role_id, name, raw in rows:
        permissions = _read_permissions(raw)
        if not permissions or name not in _GRANTS or permissions.get(FEATURE_ID) != _GRANTS[name]:
            continue
        del permissions[FEATURE_ID]
        conn.execute(
            sa.text("UPDATE app_roles SET feature_permissions = :permissions WHERE id = :id"),
            {"permissions": json.dumps(permissions), "id": role_id},
        )
