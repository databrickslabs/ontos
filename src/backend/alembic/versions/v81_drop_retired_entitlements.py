"""Access Policies: drop the stored entitlements and entitlements-sync role grants

The Entitlements and Entitlements Sync mockups are retired (#1206). The code already ignores
their feature keys when it reads a role; this removes them from the stored Settings > Roles
rows so the keys don't linger in the database.

Only those two keys are deleted, from each row that has them. Every other key, and every
row without them, is left as it is. A row that isn't readable JSON is logged and skipped.
Running it again changes nothing.

Downgrade is a no-op: the keys aren't restored. The retired features did nothing, and the
levels they had (Admin for some roles, None for the rest) are not recorded anywhere to
rebuild them from.

Revision ID: v81_drop_retired_entitlements
Revises: v8_access_drift_reports
Create Date: 2026-12-13
"""
import json
import logging

import sqlalchemy as sa
from alembic import op

revision = 'v81_drop_retired_entitlements'
down_revision = 'v8_access_drift_reports'
branch_labels = None
depends_on = None

logger = logging.getLogger('alembic.runtime.migration')

RETIRED_FEATURE_IDS = ('entitlements', 'entitlements-sync')


def _drop_retired_keys(conn) -> None:
    if not sa.inspect(conn).has_table('app_roles'):
        return
    rows = conn.execute(sa.text("SELECT id, feature_permissions FROM app_roles")).fetchall()
    for role_id, raw in rows:
        try:
            current = json.loads(raw or '{}')
        except (TypeError, ValueError):
            logger.warning("Role %s: feature permissions aren't readable; retired keys left unchanged.", role_id)
            continue
        if not isinstance(current, dict) or not any(key in current for key in RETIRED_FEATURE_IDS):
            continue
        kept = {k: v for k, v in current.items() if k not in RETIRED_FEATURE_IDS}
        conn.execute(
            sa.text("UPDATE app_roles SET feature_permissions = :fp WHERE id = :id"),
            {'fp': json.dumps(kept), 'id': role_id},
        )


def upgrade() -> None:
    _drop_retired_keys(op.get_bind())


def downgrade() -> None:
    # The keys are not restored (see the module docstring).
    pass
