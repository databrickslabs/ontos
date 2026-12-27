"""Who a compliance policy's NOTIFY action may notify (#1450).

Admins may notify anyone. "Admin" is the feature level only: a user is an admin when the
app's own resolution gives them ``compliance`` ADMIN (the roles matching their groups or
email, a team role override, an applied role). A role's ``is_admin`` flag, and the workspace
admin groups, don't make anyone a NOTIFY admin: a workspace admin is covered when their
roles grant compliance ADMIN. Other policy authors may notify:

- ``self``: the policy's author (also by their own email);
- ``entity_owner`` / ``owner``: the entity's owners;
- ``recipient:<name>``: a Notification Recipient whose allow-list contains one of the
  author's app roles.

Anything else is refused with a code the UI translates. Roles match as in
AuthorizationManager: a role matches when one of the user's groups is in its
``assigned_groups``, or the user's email is in its ``assigned_users`` (case-insensitive).

The same check runs when a rule is saved (against the editor) and when it runs (against
the policy's recorded author and that author's groups at their last rule change), so a
scheduled run with no user is checked too.
"""
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from src.common.features import FeatureAccessLevel
from src.common.group_principals import assigned_groups_name_user
from src.common.logging import get_logger
from src.db_models.settings import AppRoleDb
from src.repositories.notification_recipient_repository import json_list, notification_recipient_repo

logger = get_logger(__name__)

RECIPIENT_PREFIX = 'recipient:'
SELF_TOKEN = 'self'
# The feature whose ADMIN level makes an author a NOTIFY admin
NOTIFY_FEATURE = 'compliance'


def normalized(token: str) -> str:
    """A token compared without case, spaces and underscores (``Entity Owner`` -> ``entityowner``).

    The notifier resolves tokens with the same function, so every spelling means the same.
    """
    return token.strip().lower().replace(' ', '').replace('_', '')


# The entity's owners (normalized): what a non-admin author may notify without a recipient
OWNER_TOKENS = {'entityowner', 'owner'}
# Tokens whose users depend on the entity or the run. A Notification Recipient may name only the
# OWNER_TOKENS among them (resolved per entity); the others name a workflow's people
ENTITY_DEPENDENT_TOKENS = OWNER_TOKENS | {
    'self', 'requester', 'triggeruser', 'reviewer', 'domainowner', 'domainowners', 'contractapprover',
    'assetowner', 'assetowners',
}


@dataclass(frozen=True)
class NotifyAudience:
    """What a policy author may notify: their email, whether they're an admin, and their app roles."""
    email: Optional[str]
    is_admin: bool
    role_ids: FrozenSet[str]


Violation = Tuple[str, Dict[str, str]]


def _team_override_rows(manager, db: Session, user: str, groups: List[str]):
    """The team entries ``team_role_overrides`` reads, as this tree's TeamsManager provides them.

    With team overrides stored by role id (#1453) that is the member entries with an override
    (``get_role_override_members_for_user``); before, the team rows with their members
    (``get_team_rows_for_user``). ``team_role_overrides`` takes the same shape as its tree's
    lookup, so this module works with either.
    """
    lookup = getattr(manager, 'get_role_override_members_for_user', None)
    if lookup is None:
        lookup = manager.get_team_rows_for_user
    return lookup(db, user, groups)


def _team_role_ids(db: Session, email: Optional[str], groups: List[str]) -> List[str]:
    """The app roles the user's team entries override to (``team_role_overrides``), read
    from the database. In a savepoint: on Postgres a failed query would otherwise abort
    the run's transaction. A failed lookup grants no team role, as on the request path.

    The values are what ``effective_permissions_for`` takes for team roles: role ids once
    overrides are stored by id (#1453), role names before."""
    from src.common.team_role_override import team_role_overrides
    from src.controller.teams_manager import TeamsManager

    user = email or ''
    if not (user or groups):
        return []
    try:
        with db.begin_nested():
            return team_role_overrides(_team_override_rows(TeamsManager(), db, user, groups), user, groups)
    except Exception:
        logger.warning("Team role lookup failed for the NOTIFY audience of %s", user, exc_info=True)
        return []


def feature_admin_offline(
    db: Session, email: Optional[str], groups: Optional[Iterable[str]],
    team_roles: Optional[List[str]] = None,
) -> bool:
    """Whether a user holds compliance ADMIN, resolved without a request (the run path).

    The same steps as ``authorization.effective_permissions_for_request``: an applied role
    override replaces everything; otherwise the group and email roles and every team role
    override that applies (``team_role_overrides``) combine by highest level. The team rows
    are read from the database directly, since there is no request to cache them on.
    """
    from src.common.authorization import effective_permissions_for
    from src.common.config import get_settings
    from src.controller.authorization_manager import AuthorizationManager
    from src.controller.settings_manager import SettingsManager

    group_list = list(groups or [])
    settings_manager = SettingsManager(db, get_settings())
    if team_roles is None:
        team_roles = _team_role_ids(db, email, group_list)
    permissions = effective_permissions_for(
        AuthorizationManager(settings_manager), settings_manager, email, group_list, team_roles,
    )
    return permissions.get(NOTIFY_FEATURE) == FeatureAccessLevel.ADMIN


async def audience_for_request(
    db: Session, request, auth_manager, email: Optional[str], groups: Optional[Iterable[str]],
) -> NotifyAudience:
    """The audience of the caller of a request: admin is the app's own resolution for the request
    (``resolve_effective_permissions``, which also reads the team role override)."""
    from src.common import authorization

    groups = list(groups or [])
    levels = await authorization.resolve_effective_permissions(email, groups, request, auth_manager)
    return audience_for(db, email, groups, admin=levels.get(NOTIFY_FEATURE) == FeatureAccessLevel.ADMIN)


def audience_for(
    db: Session, email: Optional[str], groups: Optional[Iterable[str]], *, admin: Optional[bool] = None,
) -> NotifyAudience:
    """The audience of a user: their roles as they are now, and admin (the compliance feature level).

    ``admin`` is the caller's resolved feature level when the caller has a request; without it
    (the run path, for a recorded author) admin is resolved from the database.
    """
    group_list = [g for g in (groups or []) if g]
    group_set = {g.lower() for g in group_list}
    email_norm = (email or '').strip().lower() or None
    role_ids = set()
    id_by_name: Dict[str, str] = {}
    for role in db.query(AppRoleDb).all():
        id_by_name[str(role.name).strip().lower()] = str(role.id)
        role_groups = {g.lower() for g in json_list(role.assigned_groups)}
        role_users = {u.lower() for u in json_list(role.assigned_users)}
        # The user's email in ``assigned_groups`` names the user (#1789, as ``role_matches``)
        if (
            group_set & role_groups
            or (email_norm and email_norm in role_users)
            or assigned_groups_name_user(role_groups, email_norm, ())
        ):
            role_ids.add(str(role.id))
    # The roles a team entry gives the user count too, as for their permissions. Recipients
    # allow role ids; a team override stored by name (before #1453) is mapped to its id,
    # the name matched without case.
    team_roles = _team_role_ids(db, email, group_list)
    role_ids.update(id_by_name.get(str(r).strip().lower(), str(r)) for r in team_roles)
    if admin is None:
        admin = feature_admin_offline(db, email, group_list, team_roles)
    return NotifyAudience(email=email, is_admin=bool(admin), role_ids=frozenset(role_ids))


def target_violation(db: Session, token: str, audience: NotifyAudience) -> Optional[Violation]:
    """Why the audience may not notify this NOTIFY target, or None if it may.

    A recipient reference that doesn't exist is refused for everyone. A disabled recipient
    is allowed here and fails at run time, so a policy can be saved before it's enabled.
    """
    if token.lower().startswith(RECIPIENT_PREFIX):
        name = token[len(RECIPIENT_PREFIX):].strip()
        recipient = notification_recipient_repo.get_by_name(db, name)
        if recipient is None:
            return 'notify_recipient_not_found', {'recipient': name}
        if audience.is_admin or audience.role_ids.intersection(json_list(recipient.allowed_role_ids)):
            return None
        return 'notify_recipient_not_allowed', {'recipient': recipient.name}
    if audience.is_admin:
        return None
    bare = token.strip()
    if bare.lower().startswith('user:'):
        bare = bare[len('user:'):].strip()  # the notifier strips it too
    if normalized(token) == SELF_TOKEN or (audience.email and bare.lower() == audience.email.strip().lower()):
        return None
    if normalized(token) in OWNER_TOKENS:
        return None
    return 'notify_target_not_allowed', {'target': token.strip()}


def violation_text(code: str, params: Dict[str, str]) -> str:
    """The English text of a violation (the UI shows its code and parameters)."""
    if code == 'notify_recipient_not_found':
        return f"Notification recipient '{params['recipient']}' does not exist"
    if code == 'notify_recipient_not_allowed':
        return f"The policy's author may not notify recipient '{params['recipient']}'"
    return f"The policy's author may not notify '{params['target']}'"


def violations(db: Session, recipients: str, audience: NotifyAudience) -> List[Tuple[str, str, Dict[str, str]]]:
    """(code, target, params) for every target of a NOTIFY action the audience may not use."""
    found = []
    for token in (t.strip() for t in recipients.split(',')):
        if not token:
            continue
        violation = target_violation(db, token, audience)
        if violation:
            code, params = violation
            found.append((code, token, params))
    return found
