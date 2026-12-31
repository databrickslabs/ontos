"""Who owns a data product or data contract, as notification recipients."""
from datetime import date
from typing import Optional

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


def is_owner_business_role(role_name: Optional[str]) -> bool:
    """Whether a Business Owner with this role counts as an owner of the entity.

    The rule ``resolve_owner_emails`` applies in SQL (the role name lowercased is
    one of ``_OWNER_BUSINESS_ROLES``): only such owners get owner-routed approvals
    and owner notifications.
    """
    return (role_name or '').lower() in _OWNER_BUSINESS_ROLES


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
    # Owner has a role: role_id is required and a foreign key). A group owner
    # has no email: its members are expanded by the workflow (#1795).
    business = (
        db.query(BusinessOwnerDb.user_email)
        .join(BusinessRoleDb, BusinessRoleDb.id == BusinessOwnerDb.role_id)
        .filter(BusinessOwnerDb.object_type == kind)
        .filter(BusinessOwnerDb.object_id == entity_id)
        .filter(BusinessOwnerDb.is_active.is_(True))
        .filter(BusinessOwnerDb.principal_type == 'user')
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


def _domain_ids(db: Session, kind: str, entity_id: str) -> list[str]:
    """The entity's primary domain, or all its domains when none is primary."""
    from src.db_models.domain_associations import EntityDomainAssociationDb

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
    return domain_ids


def _domain_owner_rows(db: Session, domain_ids: list[str]):
    """The active Business Owners of the domains (any role), in assignment order."""
    from src.db_models.business_owners import BusinessOwnerDb

    return (
        db.query(BusinessOwnerDb.user_email, BusinessOwnerDb.group_id,
                 BusinessOwnerDb.principal_type, BusinessOwnerDb.user_name)
        .filter(BusinessOwnerDb.object_type == 'data_domain')
        .filter(BusinessOwnerDb.object_id.in_(domain_ids))
        .filter(BusinessOwnerDb.is_active.is_(True))
        .order_by(BusinessOwnerDb.assigned_at)
        .all()
    )


def resolve_domain_owner_emails(db: Session, entity_type: str, entity_id: str) -> list[str]:
    """Emails of the owners of an entity's domain.

    The domain is the entity's primary domain, or all its domains when none
    is primary. Its owners are all the domain's active Business Owners: the
    domain page lists them under "Owners", whatever their business role.
    Group owners are not emails: ``resolve_domain_owner_group_refs`` gives them.
    Read-only, like ``resolve_owner_emails``.
    """
    kind = _kind(entity_type)
    if kind == 'metadata_generation_run':
        return _metadata_generation_run_domain_owner_emails(db, entity_id)
    domain_ids = _domain_ids(db, kind, entity_id)
    if not domain_ids:
        return []

    rows = _domain_owner_rows(db, domain_ids)
    emails = list(dict.fromkeys(
        row.user_email for row in rows
        if row.principal_type == 'user' and row.user_email
    ))
    if not emails:
        logger.warning("No owners for the domain(s) of %s %s: %s",
                       kind, entity_id, ', '.join(domain_ids))
    return emails


def suggest_user_principals(db: Session, query: str, limit: int) -> list[dict]:
    """Users a reviewer can be picked from: team members, then active business owners (#1783).

    Matches ``query`` case-insensitively on the e-mail or the display name,
    de-duplicated by e-mail, at most ``limit``. Returns ``{email, display_name}``.

    Team rows carry only the e-mail, so a team member's display name comes
    from their active business-owner rows: a member keeps it however many
    members come first, and is found by it. The database filters and
    de-duplicates, so each query reads at most ``limit`` users per source
    rather than every ownership row.
    """
    from sqlalchemy import or_
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.teams import TeamMemberDb

    if limit <= 0:
        return []
    needle = (query or '').strip().lower()
    pattern = '%' + needle.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'

    owner_key = func.lower(func.trim(BusinessOwnerDb.user_email))
    owner_name = func.nullif(func.trim(BusinessOwnerDb.user_name), '')
    active_owner = BusinessOwnerDb.is_active.is_(True)

    member_key = func.lower(func.trim(TeamMemberDb.member_identifier))
    members_q = (
        db.query(func.min(func.trim(TeamMemberDb.member_identifier)))
        .filter(TeamMemberDb.member_type == 'user', func.trim(TeamMemberDb.member_identifier) != '')
    )
    owners_q = (
        db.query(func.min(func.trim(BusinessOwnerDb.user_email)), func.max(owner_name))
        .filter(active_owner, func.trim(BusinessOwnerDb.user_email) != '')
    )
    if needle:
        named_like = (
            db.query(owner_key)
            .filter(active_owner, func.lower(owner_name).like(pattern, escape='\\'))
        )
        members_q = members_q.filter(or_(
            member_key.like(pattern, escape='\\'), member_key.in_(named_like),
        ))
        owners_q = owners_q.filter(or_(
            owner_key.like(pattern, escape='\\'), func.lower(owner_name).like(pattern, escape='\\'),
        ))
    members = [e for (e,) in members_q.group_by(member_key).order_by(member_key).limit(limit).all()]
    owners = owners_q.group_by(owner_key).order_by(owner_key).limit(limit + len(members)).all()

    names = {email.lower(): name for email, name in owners if name}
    member_keys = [e.lower() for e in members]
    missing = [k for k in member_keys if k not in names]
    if missing:
        # Names of members whose own rows didn't match the query (or the cap)
        for key, name in (
            db.query(owner_key, func.max(owner_name))
            .filter(active_owner, owner_key.in_(missing))
            .group_by(owner_key)
            .all()
        ):
            if name:
                names[key] = name

    found: list[dict] = []
    seen: set[str] = set()
    for email in [*members, *(email for email, _ in owners)]:
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        found.append({'email': email, 'display_name': names.get(key) or email})
        if len(found) >= limit:
            break
    return found


def metadata_generation_run_domain_ids(db: Session, run_id: str) -> list[str]:
    """The domains of a Generation Run: the distinct domains of its selected assets.

    A selected object is the asset whose ``location`` is its fully qualified name; a
    selected catalog or schema also brings the assets under it. Their domains are all
    their domain associations (primary or not). Ordered by domain name,
    then id, so the owners' order doesn't depend on how the rows come back. Read-only.
    """
    from src.db_models.assets import AssetDb
    from src.db_models.data_domains import DataDomain
    from src.db_models.domain_associations import EntityDomainAssociationDb
    from src.db_models.metadata_generation import MetadataGenerationRunDb

    run = db.get(MetadataGenerationRunDb, run_id)
    if run is None:
        return []
    fqns = sorted({
        str(item.get('fqn')).strip()
        for item in (run.selection or [])
        if isinstance(item, dict) and item.get('fqn') and str(item.get('fqn')).strip()
    })
    if not fqns:
        return []
    from sqlalchemy import or_

    def _like_prefix(fqn: str) -> str:
        escaped = fqn.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        return f"{escaped}.%"

    # The selected object itself, and for a catalog or schema the objects under it
    matches = [AssetDb.location.in_(fqns)] + [
        AssetDb.location.like(_like_prefix(fqn), escape='\\') for fqn in fqns
    ]
    asset_ids = [str(row.id) for row in db.query(AssetDb.id).filter(or_(*matches)).all()]
    if not asset_ids:
        return []
    rows = (
        db.query(DataDomain.id, DataDomain.name)
        .join(EntityDomainAssociationDb, EntityDomainAssociationDb.domain_id == DataDomain.id)
        .filter(EntityDomainAssociationDb.entity_type == 'asset')
        .filter(EntityDomainAssociationDb.entity_id.in_(asset_ids))
        .distinct()
        .all()
    )
    return [row.id for row in sorted(rows, key=lambda r: ((r.name or '').lower(), str(r.id)))]


def _metadata_generation_run_domain_owner_rows(db: Session, run_id: str) -> list:
    """The active owners (users and groups) of a Generation Run's domains
    (``metadata_generation_run_domain_ids``): domain by domain in that order, each
    domain's owners by assignment time, then e-mail or group id."""
    from src.db_models.business_owners import BusinessOwnerDb

    domain_ids = metadata_generation_run_domain_ids(db, run_id)
    if not domain_ids:
        logger.warning("No domain among the selected assets of metadata_generation_run %s", run_id)
        return []
    rank = {domain_id: index for index, domain_id in enumerate(domain_ids)}
    rows = (
        db.query(BusinessOwnerDb.object_id, BusinessOwnerDb.user_email, BusinessOwnerDb.group_id,
                 BusinessOwnerDb.principal_type, BusinessOwnerDb.user_name,
                 BusinessOwnerDb.assigned_at)
        .filter(BusinessOwnerDb.object_type == 'data_domain')
        .filter(BusinessOwnerDb.object_id.in_(domain_ids))
        .filter(BusinessOwnerDb.is_active.is_(True))
        .all()
    )
    return sorted(
        rows,
        key=lambda r: (rank[r.object_id], r.assigned_at is None, r.assigned_at or 0,
                       (r.user_email or r.group_id or '').lower()),
    )


def _metadata_generation_run_domain_owner_emails(db: Session, run_id: str) -> list[str]:
    """The user owners' e-mails of a Generation Run's domains; groups: see
    ``resolve_domain_owner_group_refs``."""
    rows = _metadata_generation_run_domain_owner_rows(db, run_id)
    emails = list(dict.fromkeys(
        row.user_email for row in rows if row.principal_type == 'user' and row.user_email
    ))
    if not emails:
        logger.warning("No owners for the domain(s) of metadata_generation_run %s", run_id)
    return emails


def business_owner_group_ref(group_id: Optional[str], group_name: Optional[str]):
    """A business-owner group (#1795) as the ``GroupRef`` #1990's ``GroupDirectory`` reads.

    It is read by its stored workspace id only (``id_only``), never by the display name
    saved with it (``user_name``, the workspace's name when it was assigned): that name
    may belong to another group by now. A failed id read stays a failure, so the
    all-or-nothing expansion adds nobody and the steward and admin fallback applies.
    The name is only shown in logs (the id stands in when there is none). ``None``
    without an id.
    """
    from src.common.group_principals import GroupRef

    gid = (group_id or '').strip()
    if not gid:
        return None
    return GroupRef((group_name or '').strip() or gid, gid, id_only=True)


def _group_refs(rows) -> list:
    """The ``GroupRef``s of the group rows (``principal_type``, ``group_id``,
    ``user_name``), each group id once, in the rows' order."""
    refs: dict = {}
    for row in rows:
        if row.principal_type != 'group':
            continue
        ref = business_owner_group_ref(row.group_id, row.user_name)
        if ref is not None:
            refs.setdefault(ref.group_id, ref)
    return list(refs.values())


def resolve_domain_owner_group_refs(db: Session, entity_type: str, entity_id: str) -> list:
    """The group owners of an entity's domain (#1795), as ``GroupRef``s.

    The same owners as ``resolve_domain_owner_emails``; the owner notices and the workflow
    expand their members (``common/owner_groups``, through ``GroupDirectory``).
    """
    kind = _kind(entity_type)
    if kind == 'metadata_generation_run':
        rows = _metadata_generation_run_domain_owner_rows(db, entity_id)
    else:
        domain_ids = _domain_ids(db, kind, entity_id)
        if not domain_ids:
            return []
        rows = _domain_owner_rows(db, domain_ids)
    return _group_refs(rows)


def resolve_owner_group_refs(db: Session, entity_type: str, entity_id: str) -> list:
    """The groups that are active Business Owners of the entity with an owner role
    (``resolve_owner_emails`` rule, #1795), as ``GroupRef``s. Read-only; the owner notices
    and the workflow expand them (``common/owner_groups``, through ``GroupDirectory``)."""
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.business_roles import BusinessRoleDb

    rows = (
        db.query(BusinessOwnerDb.principal_type, BusinessOwnerDb.group_id,
                 BusinessOwnerDb.user_name)
        .join(BusinessRoleDb, BusinessRoleDb.id == BusinessOwnerDb.role_id)
        .filter(BusinessOwnerDb.object_type == _kind(entity_type))
        .filter(BusinessOwnerDb.object_id == entity_id)
        .filter(BusinessOwnerDb.is_active.is_(True))
        .filter(BusinessOwnerDb.principal_type == 'group')
        .filter(func.lower(BusinessRoleDb.name).in_(_OWNER_BUSINESS_ROLES))
        .all()
    )
    return _group_refs(rows)


def _kind(entity_type: str) -> str:
    raw_type = (entity_type or '').strip().lower()
    return _ENTITY_KINDS.get(raw_type.replace(' ', ''), raw_type)
