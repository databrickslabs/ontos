"""Store team member role overrides by role id

Revision ID: ap1_team_override_role_id
Revises: t3_group_principal_ids
Create Date: 2026-11-12

Team entries stored the role name, so renaming or deleting a role dropped its
overrides silently, and a role created later under an old name brought them back.
This stores the role id in ``app_role_override_id`` (a foreign key, cleared when the
role is deleted) and drops the name column.

Names are matched to roles exactly, after trimming, as the resolver read them. A name
that matches no role leaves the override empty and is logged; the resolver already
ignored such names. Member identifiers are trimmed too. One whose trimmed form is
already another entry of the same team stays padded (tabs and newlines in the padding
become spaces) and is logged; of padded twins with no unpadded entry, the first by id
is trimmed and the others stay padded. The resolver finds
override entries through ``lower(trim(member_identifier))`` (indexed), so such an entry
still grants its role, as when the resolver read whole teams and trimmed them.
Downgrade writes the current role names back; it doesn't restore the padding.
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'ap1_team_override_role_id'
down_revision: Union[str, None] = 't3_group_principal_ids'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_FK = 'fk_team_members_app_role_override_id'
_INDEX = 'ix_team_members_lower_identifier'


def upgrade() -> None:
    conn = op.get_bind()
    role_ids: dict = {}
    for role_id, name in conn.execute(sa.text("SELECT id, name FROM app_roles ORDER BY id")).all():
        role_ids.setdefault(name, role_id)

    with op.batch_alter_table('team_members') as batch:
        batch.add_column(sa.Column('app_role_override_id', sa.String(), nullable=True))
        batch.create_foreign_key(_FK, 'app_roles', ['app_role_override_id'], ['id'], ondelete='SET NULL')

    rows = conn.execute(sa.text(
        "SELECT id, team_id, member_identifier, app_role_override FROM team_members "
        "WHERE app_role_override IS NOT NULL"
    )).all()
    for member_id, team_id, identifier, name in rows:
        key = (name or '').strip()
        if not key:
            continue
        role_id = role_ids.get(key)
        if role_id is None:
            logger.warning(
                "Team %s member %s has role override '%s' that matches no app role; the override is cleared",
                team_id, identifier, key,
            )
        conn.execute(
            sa.text("UPDATE team_members SET app_role_override_id = :role_id WHERE id = :id"),
            {'role_id': role_id, 'id': member_id},
        )

    with op.batch_alter_table('team_members') as batch:
        batch.drop_column('app_role_override')

    _trim_member_identifiers(conn)

    # The same expression as ``member_identifier_key`` in db_models/teams.py
    op.create_index(_INDEX, 'team_members', [sa.text('lower(trim(member_identifier))')])


def _trim_member_identifiers(conn) -> None:
    """Trim padded identifiers, unless the trimmed one is already another entry of the
    same team (case-insensitive): that would make two entries for one user or group.
    Those stay padded and are logged for review; the lookup ignores the padding, so
    they keep granting their roles. Among padded twins with no unpadded entry, the
    first (by id) is trimmed, since that duplicates nothing."""
    rows = conn.execute(sa.text("SELECT id, team_id, member_identifier FROM team_members ORDER BY id")).all()
    # The (team, trimmed identifier) keys that already have an unpadded entry
    taken = {
        (team_id, identifier.lower())
        for _, team_id, identifier in rows
        if identifier and identifier == identifier.strip()
    }
    trimmed = 0
    for member_id, team_id, identifier in rows:
        clean = (identifier or '').strip()
        if clean == identifier or not clean:
            continue
        key = (team_id, clean.lower())
        if key in taken:
            logger.warning(
                "Team %s member %s: identifier '%s' kept as is; trimmed, it would duplicate another "
                "entry of the team. Review the team's entries.", team_id, member_id, identifier,
            )
            spaced = _spaces_for_padding(identifier, clean)
            if spaced != identifier:
                # The lookup trims spaces only (SQL trim()), the caller's name any
                # whitespace (str.strip()): padding of tabs or newlines becomes spaces
                conn.execute(
                    sa.text("UPDATE team_members SET member_identifier = :identifier WHERE id = :id"),
                    {'identifier': spaced, 'id': member_id},
                )
            continue
        taken.add(key)
        conn.execute(
            sa.text("UPDATE team_members SET member_identifier = :identifier WHERE id = :id"),
            {'identifier': clean, 'id': member_id},
        )
        trimmed += 1
    if trimmed:
        logger.info("Trimmed surrounding whitespace from %s team member identifier(s)", trimmed)


def _spaces_for_padding(identifier: str, clean: str) -> str:
    """``identifier`` with its leading and trailing whitespace turned into as many spaces."""
    lead = len(identifier) - len(identifier.lstrip())
    trail = len(identifier) - len(identifier.rstrip())
    return " " * lead + clean + " " * trail


def downgrade() -> None:
    conn = op.get_bind()
    op.drop_index(_INDEX, table_name='team_members')

    with op.batch_alter_table('team_members') as batch:
        batch.add_column(sa.Column('app_role_override', sa.String(), nullable=True))

    names = dict(conn.execute(sa.text("SELECT id, name FROM app_roles")).all())
    rows = conn.execute(sa.text(
        "SELECT id, app_role_override_id FROM team_members WHERE app_role_override_id IS NOT NULL"
    )).all()
    for member_id, role_id in rows:
        conn.execute(
            sa.text("UPDATE team_members SET app_role_override = :name WHERE id = :id"),
            {'name': names.get(role_id), 'id': member_id},
        )

    # Drop the foreign key by its column, not by _FK: a fresh install creates the
    # table from the models, so its constraint carries the database's default name
    # (same as b11, #1844).
    fk_names = [
        fk['name'] for fk in sa.inspect(conn).get_foreign_keys('team_members')
        if fk.get('constrained_columns') == ['app_role_override_id'] and fk.get('name')
    ]
    with op.batch_alter_table('team_members') as batch:
        for fk_name in fk_names:
            batch.drop_constraint(fk_name, type_='foreignkey')
        batch.drop_column('app_role_override_id')
