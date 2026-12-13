"""Who owns a data product or data contract, as notification recipients."""
from datetime import date

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from src.common.logging import get_logger

logger = get_logger(__name__)

_ENTITY_KINDS = {
    'data_product': 'data_product', 'dataproduct': 'data_product',
    'data_contract': 'data_contract', 'datacontract': 'data_contract',
    # Assets' Business Owners are stored as object_type='asset'.
    'dataset': 'asset', 'asset': 'asset',
    # A metric view's workflows run on its asset (#1124)
    'metric_view': 'asset', 'metricview': 'asset',
}
# ODPS / ODCS team roles that mean "owner" (compared lowercased).
_OWNER_TEAM_ROLES = (
    'owner', 'product owner', 'product_owner', 'productowner', 'data owner', 'data_owner',
)
# Business roles merged into the team as "owner" (see
# DataProductsManager.BUSINESS_ROLE_TO_TEAM_ROLE).
_OWNER_BUSINESS_ROLES = ('owner', 'data owner')


def _as_date(value):
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return value


def _still_member(date_in, date_out, replaced_by) -> bool:
    """A team member holds the role from ``date_in`` through ``date_out``."""
    date_in, date_out = _as_date(date_in), _as_date(date_out)
    if date_in and date_in > date.today():
        return False
    if date_out:
        return date_out >= date.today()
    return not replaced_by


def resolve_owner_emails(db: Session, entity_type: str, entity_id: str) -> list[str]:
    """Emails (or usernames) of the users who own an entity.

    Owners, in this order and without exact duplicates: for data
    products and contracts, the user members of the owner team
    (``owner_team_id``) and the current members of the ODPS / ODCS team whose
    role is ``owner``; for any entity type, its active Business Owners holding
    the "Data Owner" role. Group members are skipped: notifications are shown
    to a user by email, username or app role, never by group.

    Read-only: nothing is flushed, and database errors propagate to the
    caller (workflow steps and the agreement deliver step handle them).
    """
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.business_roles import BusinessRoleDb
    from src.db_models.data_contracts import DataContractDb, DataContractTeamDb
    from src.db_models.data_products import (
        DataProductDb,
        DataProductTeamDb,
        DataProductTeamMemberDb,
    )
    from src.db_models.teams import TeamMemberDb

    raw_type = (entity_type or '').strip().lower()
    kind = _ENTITY_KINDS.get(raw_type.replace(' ', ''), raw_type)

    owner_team_id, team, inline = None, [], []
    if kind in ('data_product', 'data_contract'):
        model = DataProductDb if kind == 'data_product' else DataContractDb
        owner_team_id = db.query(model.owner_team_id).filter(model.id == entity_id).scalar()
        if owner_team_id:
            team = (
                db.query(TeamMemberDb.member_type, TeamMemberDb.member_identifier)
                .filter(TeamMemberDb.team_id == owner_team_id)
                .all()
            )
        if kind == 'data_product':
            member = DataProductTeamMemberDb
            inline_query = (
                db.query(member.username, member.date_in, member.date_out,
                         member.replaced_by_username)
                .join(DataProductTeamDb, DataProductTeamDb.id == member.team_id)
                .filter(DataProductTeamDb.product_id == entity_id)
            )
        else:
            member = DataContractTeamDb
            inline_query = (
                db.query(member.username, member.date_in, member.date_out,
                         member.replaced_by_username)
                .filter(member.contract_id == entity_id)
            )
        inline = inline_query.filter(func.lower(member.role).in_(_OWNER_TEAM_ROLES)).all()

    # Business Owners count when their role is an owner role (every Business
    # Owner has a role: role_id is required and a foreign key)
    business = (
        db.query(BusinessOwnerDb.user_email)
        .join(BusinessRoleDb, BusinessRoleDb.id == BusinessOwnerDb.role_id)
        .filter(BusinessOwnerDb.object_type == kind)
        .filter(BusinessOwnerDb.object_id == entity_id)
        .filter(BusinessOwnerDb.is_active.is_(True))
        .filter(func.lower(BusinessRoleDb.name).in_(_OWNER_BUSINESS_ROLES))
        .all()
    )

    candidates = (
        [identifier for member_type, identifier in team if member_type == 'user']
        + [row.username for row in inline
           if _still_member(row.date_in, row.date_out, row.replaced_by_username)]
        + [row.user_email for row in business]
    )
    # Exact dedup only: notifications match recipients case-sensitively, so
    # dropping a differently-cased spelling could drop the one that matches.
    emails = list(dict.fromkeys(identifier for identifier in candidates if identifier))

    if not emails and kind in ('data_product', 'data_contract', 'asset'):
        groups = [identifier for member_type, identifier in team if member_type == 'group']
        logger.warning(
            "No owner users for %s %s (owner team: %s; group members not notified: %s)",
            kind, entity_id, owner_team_id or 'none', ', '.join(groups) or 'none',
        )
    return emails


def resolve_owner_group_names(db: Session, entity_type: str, entity_id: str) -> list:
    """The groups in the owner team of a data product or contract, as ``GroupRef``s.

    Only the groups listed in the team, with their stored ids when known (#1789);
    the caller resolves their members in the workspace, by id first, nested groups
    included (``GroupDirectory``). Read-only (``resolve_owner_emails`` skips group
    members, #1784); a group's ids found on its lookup are stored with
    ``store_owner_group_ids`` (#1990).
    """
    from src.common.group_principals import GroupRef
    from src.db_models.teams import TeamMemberDb

    owner_team_id = _owner_team_id(db, entity_type, entity_id)
    if not owner_team_id:
        return []
    rows = (
        db.query(
            TeamMemberDb.member_identifier,
            TeamMemberDb.member_group_id,
            TeamMemberDb.member_group_external_id,
        )
        .filter(TeamMemberDb.team_id == owner_team_id)
        .filter(TeamMemberDb.member_type == 'group')
        .all()
    )
    refs: dict = {}
    for name, group_id, external_id in rows:
        name = (name or '').strip()
        if not name:
            continue
        key = (group_id or '').strip() or name.lower()
        refs.setdefault(key, GroupRef(name, group_id or None, external_id or None))
    return list(refs.values())


def _owner_team_id(db: Session, entity_type: str, entity_id: str) -> str | None:
    """The owner team of a data product or contract; ``None`` for anything else."""
    from src.db_models.data_contracts import DataContractDb
    from src.db_models.data_products import DataProductDb

    raw_type = (entity_type or '').strip().lower()
    kind = _ENTITY_KINDS.get(raw_type.replace(' ', ''), raw_type)
    if kind not in ('data_product', 'data_contract'):
        return None
    model = DataProductDb if kind == 'data_product' else DataContractDb
    return db.query(model.owner_team_id).filter(model.id == entity_id).scalar() or None


def store_owner_group_ids(db: Session, entity_type: str, entity_id: str, refs: list) -> int:
    """Store the looked-up ids of the owner team's name-only groups (lazy backfill, #1990).

    A team group stored by its name only (the startup Admin Team, demo data, rows
    the migration couldn't resolve) gets its workspace id and IdP id on its first
    lookup (``GroupDirectory``), not at startup. Later lookups read it by id, so a
    rename keeps its members. ``refs`` are the ``GroupRef``s found by name, with
    their ids. Only rows still without an id are written; a row with one keeps it.

    Best effort: the write runs in a savepoint of ``db``, so a failure in it leaves
    the rows name-only (tried again on the next lookup) and the caller's transaction
    intact. The step's own pending changes are flushed, and the owner team read,
    before it: an error there is the caller's and is raised as it would be on the
    step's next statement, not hidden (#1990 review). Rows are matched in Python
    (``strip().lower()``, as ``resolve_owner_group_names`` named them), so the SQL
    and Python normalisations can't disagree. Returns the number of rows written.
    """
    from src.db_models.teams import TeamMemberDb

    by_name = {}
    for ref in refs or []:
        key = (getattr(ref, 'name', None) or '').strip().lower()
        if key and getattr(ref, 'group_id', None):
            by_name.setdefault(key, ref)
    if not by_name:
        return 0
    # Outside the savepoint, not caught: these are the step's own statements
    db.flush()
    owner_team_id = _owner_team_id(db, entity_type, entity_id)
    if not owner_team_id:
        return 0
    written = 0
    try:
        with db.begin_nested():
            rows = (
                db.query(TeamMemberDb)
                .filter(TeamMemberDb.team_id == owner_team_id)
                .filter(TeamMemberDb.member_type == 'group')
                .filter(or_(TeamMemberDb.member_group_id.is_(None), TeamMemberDb.member_group_id == ''))
                .all()
            )
            for row in rows:
                ref = by_name.get((row.member_identifier or '').strip().lower())
                if ref is None:
                    continue
                row.member_group_id = ref.group_id
                row.member_group_external_id = ref.external_id
                written += 1
    except Exception:
        logger.warning(
            "Could not store the ids of the owner groups of %s %s: they stay name-only",
            entity_type, entity_id, exc_info=True,
        )
        return 0
    if written:
        logger.info(
            "Stored the workspace ids of %d name-only owner group(s) of %s %s",
            written, entity_type, entity_id,
        )
    return written


def resolve_domain_owner_emails(db: Session, entity_type: str, entity_id: str) -> list[str]:
    """Emails of the owners of an entity's domain.

    The domain is the entity's primary domain, or all its domains when none
    is primary. Its owners are all the domain's active Business Owners: the
    domain page lists them under "Owners", whatever their business role.
    Read-only, like ``resolve_owner_emails``.
    """
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.domain_associations import EntityDomainAssociationDb

    raw_type = (entity_type or '').strip().lower()
    kind = _ENTITY_KINDS.get(raw_type.replace(' ', ''), raw_type)

    links = (
        db.query(EntityDomainAssociationDb.domain_id, EntityDomainAssociationDb.is_primary)
        .filter(EntityDomainAssociationDb.entity_type == kind)
        .filter(EntityDomainAssociationDb.entity_id == entity_id)
        .all()
    )
    domain_ids = [link.domain_id for link in links if link.is_primary] or [
        link.domain_id for link in links
    ]
    if not domain_ids:
        logger.warning("No domain assigned to %s %s", kind, entity_id)
        return []

    rows = (
        db.query(BusinessOwnerDb.user_email)
        .filter(BusinessOwnerDb.object_type == 'data_domain')
        .filter(BusinessOwnerDb.object_id.in_(domain_ids))
        .filter(BusinessOwnerDb.is_active.is_(True))
        .order_by(BusinessOwnerDb.assigned_at)
        .all()
    )
    emails = list(dict.fromkeys(row.user_email for row in rows if row.user_email))
    if not emails:
        logger.warning("No owners for the domain(s) of %s %s: %s",
                       kind, entity_id, ', '.join(domain_ids))
    return emails
