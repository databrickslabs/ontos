"""Access Policies: stamp the party on inform / attribute fulfilments recorded before #1777

Those duties were admin duties then, so their records carry no party. Each one is stamped with the single
user assignee of the permissions that carry its duty (inherited permissions included). A record with several
user assignees, or none (a group-only duty), stays unstamped and is logged: the reader counts it only for
non-user permissions, so the grantee has to fulfil it again. One-time: downgrade is a no-op.

Revision ID: v11_stamp_legacy_duty_parties
Revises: v10_release_approved_changes
Create Date: 2026-12-13
"""
import logging

import sqlalchemy as sa
from alembic import context, op

revision = 'v11_stamp_legacy_duty_parties'
down_revision = 'v10_release_approved_changes'
branch_labels = None
depends_on = None

LEGACY_DUTIES = frozenset({'attribute', 'inform'})
_log = logging.getLogger('alembic.runtime.migration')

_policies = sa.table(
    'access_policies',
    sa.column('id', sa.String), sa.column('uid', sa.String), sa.column('status', sa.String),
    sa.column('policy_type', sa.String), sa.column('body', sa.JSON), sa.column('inherit_from', sa.JSON),
    sa.column('fulfilled_duties', sa.JSON),
)


def _action(term):
    """``inform``, ``odrl:inform`` or an IRI / ``{"@id": ...}`` term, as the bare name."""
    if isinstance(term, dict):
        term = term.get('@id')
    if not isinstance(term, str) or not term:
        return None
    return term.rsplit('/', 1)[-1].rsplit('#', 1)[-1].rsplit(':', 1)[-1]


def _user_party(assignee):
    """``user:<email>`` for a user assignee (``user:``, ``mailto:`` or a bare email), else None."""
    if not isinstance(assignee, str):
        return None
    s = assignee.strip()
    low = s.lower()
    if low.startswith(('user:', 'mailto:')):
        return 'user:' + low.split(':', 1)[1]
    if '@' in s and not low.startswith(('group:', 'sp:', 'urn:')):
        return 'user:' + low
    return None


def _permissions(conn, body, inherit_from, seen):
    """The Agreement's own permissions plus those of its active ancestors (by uid, each visited once)."""
    perms = [r for r in (body or {}).get('permission') or [] if isinstance(r, dict)]
    for uid in inherit_from or []:
        if not isinstance(uid, str) or uid in seen:
            continue
        seen.add(uid)
        parent = conn.execute(
            sa.select(_policies.c.body, _policies.c.inherit_from)
            .where(_policies.c.uid == uid, _policies.c.status == 'active')
        ).first()
        if parent is not None:
            perms += _permissions(conn, parent.body, parent.inherit_from, seen)
    return perms


def _assignees_of(perms, name):
    """The distinct user parties of the permissions that carry the duty ``name``."""
    parties = set()
    for r in perms:
        if any(isinstance(d, dict) and _action(d.get('action')) == name for d in r.get('duty') or []):
            party = _user_party(r.get('assignee'))
            if party:
                parties.add(party)
    return sorted(parties)


def backfill_legacy_duty_parties(conn) -> None:
    rows = conn.execute(
        sa.select(_policies.c.id, _policies.c.body, _policies.c.inherit_from, _policies.c.fulfilled_duties)
        .where(_policies.c.policy_type == 'Agreement', _policies.c.fulfilled_duties.isnot(None))
    ).all()
    for row in rows:
        duties = [dict(rec) if isinstance(rec, dict) else rec for rec in row.fulfilled_duties or []]
        unstamped = [rec for rec in duties
                     if isinstance(rec, dict) and _action(rec.get('action')) in LEGACY_DUTIES
                     and not str(rec.get('party') or '').strip()]
        if not unstamped:
            continue
        perms = _permissions(conn, row.body, row.inherit_from, set())
        for rec in unstamped:
            name = _action(rec['action'])
            assignees = _assignees_of(perms, name)
            if len(assignees) == 1:
                rec['party'] = assignees[0]
            elif assignees:
                _log.warning('Access policy %s: %s fulfilment left unstamped, %d user assignees (%s)',
                             row.id, name, len(assignees), ', '.join(assignees))
            else:
                _log.info('Access policy %s: %s fulfilment left unstamped, no user assignee (group-only)',
                          row.id, name)
        conn.execute(_policies.update().where(_policies.c.id == row.id).values(fulfilled_duties=duties))


def upgrade() -> None:
    if context.is_offline_mode():
        # The backfill reads the stored fulfilments: a --sql script has no rows to read, and silently skipping
        # would leave live grants gated on the next release. Run it online.
        raise RuntimeError('v11_stamp_legacy_duty_parties backfills stored data: run it online, not with --sql')
    backfill_legacy_duty_parties(op.get_bind())


def downgrade() -> None:
    pass
