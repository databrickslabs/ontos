"""Give the seeded Security Officer Read-only on projects and data domains (safe migrate)

The seeded Security Officer has access-policies Admin, so it authors access policies, but
it had projects and data-domains at None. Its own Access Policies page got 403 on
/api/projects/summary and /api/data-domains, so the policy form couldn't list the projects
and domains a policy is scoped to. The seed (DEFAULT_ROLE_PERMISSIONS and
data/settings.yaml) now grants it:

  - Security Officer: projects Read-only, data-domains Read-only

The seeder only creates missing roles, so an existing install keeps its rows. This
migration grants the same levels to an existing row only when the row still equals a
seeded definition of the role (what the seeder wrote from the code default or from
settings.yaml). Role rows are editable: a row an admin changed is left alone, and the skip
is logged so an admin can grant it by hand in Settings > Roles. The pattern is
ab4_consumer_semantic_read's (#1957).

Snapshots are kept here, not read from settings.yaml, so later edits to the seed don't move
this migration. A feature a row doesn't have (the seeder writes only known features) is not
compared, and a row seeded before 4849ee91 may hold 'None' for process-workflows and
access-grants (see _HISTORIC_NONE). An empty or partial row (one missing a _CORE_FEATURES
entry) is never taken as seeded, and a granted feature whose value isn't an access level is
reported as unrecognized, not granted over. The keys other 1.2 migrations and seeds own
(_OWNED_ELSEWHERE) aren't compared either, each only at the level it gives the role:
v1_access_policies grants access-policies (v1 is an ancestor of this revision, so it always
runs first; a row it skipped as changed keeps access-policies at 'None' and still differs
from the seed elsewhere), and ARF's ak4_authority_resolution_grants adds authority-resolution
(not merged yet, so Alembic may apply it before or after this one). ODRL retires
entitlements and entitlements-sync: a row without them isn't compared on them, and one that
still holds them must hold the seeded level. A legacy feature id the app renames on read
(security -> security-features) is compared under its current name; a row holding both ids
at different levels isn't taken as seeded. A feature a row already has at the granted level
or above is left alone, and a row with nothing left to grant is not reported. A granted row
gets updated_at stamped, like a role edit.

Downgrade is a no-op: a grant made here is indistinguishable from an admin's later one.

This revision is re-parented onto development's head before it merges (see the PR).

Revision ID: ab5_officer_projects_read
Revises: v11_stamp_legacy_duty_parties
Create Date: 2026-12-17
"""
import json
import logging
from typing import Dict, Optional, Sequence, Tuple, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'ab5_officer_projects_read'
down_revision: Union[str, None] = 'v11_stamp_legacy_duty_parties'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger('alembic.runtime.migration')

ROLE = 'Security Officer'

# FeatureAccessLevel values and their order (features.ACCESS_LEVEL_ORDER). A feature at or
# above its grant already has it.
_LEVEL_RANK = {'None': 0, 'Read-only': 1, 'Use': 1.5, 'Filtered': 2, 'Read/Write': 3, 'Full': 4, 'Admin': 5}

# Names the Settings > Roles page shows, for the skip warning.
_FEATURE_NAMES = {'projects': 'Projects', 'data-domains': 'Data Domains'}

# feature -> level this migration grants (the new seed).
GRANTS: Dict[str, str] = {'projects': 'Read-only', 'data-domains': 'Read-only'}

# The role as DEFAULT_ROLE_PERMISSIONS seeded it before this change (the code default, used
# when the roles file is missing). access-policies is v1's (see _OWNED_ELSEWHERE).
_SEED_CODE: Dict[str, str] = {
    'security-features': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
    'compliance': 'Read/Write', 'process-workflows': 'Read-only', 'data-asset-reviews': 'Read-only',
    'comments': 'Read/Write',
}

# The role as data/settings.yaml seeded it before this change (used when the roles file
# exists).
_SEED_YAML: Dict[str, str] = {
    'security-features': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
    'compliance': 'Read/Write', 'data-asset-reviews': 'Read-only', 'comments': 'Read/Write',
    'process-workflows': 'Read-only', 'access-grants': 'Admin',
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


SEEDED_DEFINITIONS: Tuple[Dict[str, str], ...] = (_as_seeded(_SEED_CODE), _as_seeded(_SEED_YAML))

# Keys that other 1.2 migrations or seeds write, so a row holding them is still a seeded
# one: feature -> the levels they set ('None' is no access). access-policies at
# v1_access_policies' Admin, authority-resolution at the level ARF's ak4 gives the role.
# ak4 (ARF, unmerged) compares the Security Officer row too: if it lands after this
# revision, its own list must allow projects and data-domains at Read-only.
_OWNED_ELSEWHERE: Dict[str, frozenset] = {
    'access-policies': frozenset({'Admin', 'None'}),
    'authority-resolution': frozenset({'Read-only', 'None'}),
}

# Feature ids the app renames when it reads a role (settings_manager FEATURE_ID_MIGRATIONS).
# No migration rewrote the stored rows, so an older row may still hold the old id.
_LEGACY_FEATURE_IDS = {'security': 'security-features'}

# Features every seeded row holds: the seeder writes every known feature (at 'None' when
# the role doesn't name it), and these have been features since 2025-09
# (data-domains/-products/-contracts since ba10c7ab, teams and projects since 2ba27b43).
# A row without one of them isn't what the seeder wrote, even if the features it does hold
# agree with a seed.
_CORE_FEATURES = ('data-domains', 'data-products', 'data-contracts', 'teams', 'projects')


def _owned_elsewhere(feature: str, level: object) -> bool:
    levels = _OWNED_ELSEWHERE.get(feature)
    return levels is not None and isinstance(level, str) and level in levels


def _level_matches(feature: str, level: object, seeded: str) -> bool:
    if level == seeded:
        return True
    return feature in _HISTORIC_NONE and level == 'None'


def _levels_equal(row: Dict[str, object], seed: Dict[str, str]) -> bool:
    # A feature the seed names but the row lacks isn't one this install has (the seeder
    # writes only known features), so it's ignored. Every other feature the row has must
    # match, except the keys other migrations own (_OWNED_ELSEWHERE).
    return all(
        _level_matches(feature, level, seed.get(feature, 'None')) or _owned_elsewhere(feature, level)
        for feature, level in row.items()
    )


def matches_seeded_definition(row: Dict[str, object]) -> bool:
    """Whether a stored Security Officer row equals one of its seeded definitions.

    The row must hold every core feature (so an empty or partial row never matches:
    the seeder writes every known feature), and every feature it holds must match.
    """
    for legacy, current in _LEGACY_FEATURE_IDS.items():
        if legacy in row and current in row and row[legacy] != row[current]:
            return False
    row = {_LEGACY_FEATURE_IDS.get(feature, feature): level for feature, level in row.items()}
    return (all(feature in row for feature in _CORE_FEATURES)
            and any(_levels_equal(row, seed) for seed in SEEDED_DEFINITIONS))


def unrecognized(row: Dict[str, object]) -> Dict[str, object]:
    """The granted features whose stored value isn't an access level at all."""
    return {
        feature: row[feature] for feature in GRANTS
        if feature in row and not (isinstance(row[feature], str) and row[feature] in _LEVEL_RANK)
    }


def _has(level: object, wanted: str) -> bool:
    return isinstance(level, str) and _LEVEL_RANK.get(level, -1) >= _LEVEL_RANK[wanted]


def pending(row: Dict[str, object]) -> Dict[str, str]:
    """The grants the row doesn't have yet (a level below the grant, or none)."""
    return {feature: level for feature, level in GRANTS.items() if not _has(row.get(feature), level)}


def granted(row: Dict[str, object]) -> Dict[str, object]:
    """The row with the pending grants applied; levels at or above a grant are kept."""
    return {**row, **pending(row)}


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
    inspector = sa.inspect(conn)
    if not inspector.has_table('app_roles'):
        return
    # Stamp the change like a role edit (the column's onupdate doesn't fire for raw SQL)
    touch = ", updated_at = CURRENT_TIMESTAMP" if any(
        c['name'] == 'updated_at' for c in inspector.get_columns('app_roles')) else ""
    rows = conn.execute(
        sa.text("SELECT id, feature_permissions FROM app_roles WHERE name = :name"),
        {'name': ROLE},
    ).fetchall()
    for role_id, raw in rows:
        current = _parse(raw)
        if not current:
            logger.warning(
                "%s role %s: feature permissions are empty or not readable; "
                "project and domain permissions left unchanged.",
                ROLE, role_id,
            )
            continue
        if not pending(current):
            continue
        bad = unrecognized(current)
        if bad:
            logger.warning(
                "%s role %s holds an unrecognized value for %s, so its project and domain "
                "permissions were not added. To grant them, set %s for this role in Settings > Roles.",
                ROLE, role_id, ', '.join(sorted(bad)), _describe(pending(current)),
            )
            continue
        if not matches_seeded_definition(current):
            logger.warning(
                "%s role %s differs from its seeded definition (it was changed, e.g. by an "
                "admin), so its project and domain permissions were not added. To grant them, "
                "set %s for this role in Settings > Roles.",
                ROLE, role_id, _describe(pending(current)),
            )
            continue
        conn.execute(
            sa.text(f"UPDATE app_roles SET feature_permissions = :fp{touch} WHERE id = :id"),
            {'fp': json.dumps(granted(current)), 'id': role_id},
        )


def downgrade() -> None:
    # No-op: see the module docstring.
    pass
