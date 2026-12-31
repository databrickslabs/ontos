"""Workspace groups as business owners (#1795): the id a group owner is stored by.

A group owner is stored by the workspace (SCIM) id of the group, not by its display
name, which can be shared or renamed. The owner dialog sends the display name the
principal picker shows; ``find_group`` reads the workspace once, when the owner is
saved, and it accepts only a single group of that name. Anything else is refused with a
coded error, so no owner is stored under a group that can't be identified (fail
closed): not found, ambiguous, or a workspace that can't be read.
"""
from typing import Any, Callable, Iterable, List, Optional, Tuple

from src.common.api_errors import CodedValueError
from src.common.group_membership import GroupSpec
from src.common.group_principals import GroupRef
from src.common.logging import get_logger

logger = get_logger(__name__)


class OwnerGroupError(CodedValueError):
    """A group owner that can't be stored: ``http_status`` is the HTTP answer."""

    http_status: int = 400


class OwnerGroupNotFoundError(OwnerGroupError):
    code = 'owner_group_not_found'


class OwnerGroupAmbiguousError(OwnerGroupError):
    code = 'owner_group_ambiguous'


class OwnerGroupDirectoryError(OwnerGroupError):
    code = 'owner_group_directory_unavailable'
    http_status = 503


def _scim_quote(value: str) -> str:
    """``value`` as a quoted SCIM string literal (backslash and double quote escaped)."""
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def find_group(group_name: str) -> Tuple[str, str]:
    """The workspace id and display name of the group called ``group_name``.

    Raises ``OwnerGroupNotFoundError`` (no group of that name), ``OwnerGroupAmbiguousError``
    (more than one) or ``OwnerGroupDirectoryError`` (the workspace can't be read).
    """
    from src.common.workspace_client import get_directory_lookup_client

    name = (group_name or '').strip()
    try:
        ws = get_directory_lookup_client()
        groups = list(ws.groups.list(filter=f'displayName eq {_scim_quote(name)}'))
    except Exception:
        logger.warning("Owner group lookup failed for a group owner", exc_info=True)
        raise OwnerGroupDirectoryError(
            f"The workspace could not be asked for the group '{name}'.", group=name,
        )
    if not groups:
        raise OwnerGroupNotFoundError(f"No workspace group named '{name}'.", group=name)
    if len(groups) > 1:
        raise OwnerGroupAmbiguousError(
            f"More than one workspace group is named '{name}'.", group=name,
        )
    group_id = str(getattr(groups[0], 'id', None) or '').strip()
    if not group_id:
        raise OwnerGroupNotFoundError(f"No workspace group named '{name}'.", group=name)
    display = str(getattr(groups[0], 'display_name', None) or name).strip() or name
    return group_id, display


# ----- the members of owner groups (#1784, #1795) -------------------------------------
#
# One expansion for the owner notices and for the approvals, through #1990's
# ``GroupDirectory``: the owner team's groups and the business owners' groups, each read
# by its stored workspace id first, nested groups included, all or nothing.


def owner_group_user_names(
    groups: Iterable[GroupSpec], on_resolved: Optional[Callable[[GroupRef], None]] = None,
) -> List[str]:
    """User names of the members of owner groups (#1784, #1795), at any depth (#1789).

    ``groups`` are the owner team's groups (``resolve_owner_group_names``) and the
    business-owner groups (``resolve_owner_group_refs``), as ``GroupRef``s, each read by
    its stored workspace id first (``GroupDirectory``). A team group falls back to its
    name when its id can't be read (#1990); a business-owner group never does
    (``id_only``). A group the workspace no longer has (deleted) adds nobody.

    One all-or-nothing expansion (``complete_only``): when any group can't be read in
    full, it adds nobody, from either kind. A part would leave the other members without
    the approval, and it would skip the steward and admin fallback. The reads, their
    deadline, the cache and the back-off after a failed read are the directory's.
    ``on_resolved`` gets the ids of a group found by its name only (the lazy backfill of
    name-only team groups, #1990).
    """
    from src.common.group_membership import get_group_directory

    groups = list(groups or [])
    if not groups:
        return []
    return get_group_directory().member_user_names(
        groups, complete_only=True, on_resolved=on_resolved,
    )


def with_members(emails: List[str], user_names: List[str]) -> List[str]:
    """``emails`` plus the ``user_names`` not among them (case-insensitive)."""
    merged = list(emails)
    seen = {email.lower() for email in merged}
    for user_name in user_names:
        if user_name.lower() not in seen:
            seen.add(user_name.lower())
            merged.append(user_name)
    return merged


def with_group_members(
    emails: List[str], groups: Iterable[GroupSpec],
    on_resolved: Optional[Callable[[GroupRef], None]] = None,
) -> List[str]:
    """``emails`` plus the members of the groups, all or nothing (``owner_group_user_names``)."""
    groups = list(groups or [])
    if not groups:
        return list(emails)
    return with_members(emails, owner_group_user_names(groups, on_resolved))


def owner_notification_emails(db: Any, entity_type: str, entity_id: str) -> List[str]:
    """The emails to notify as the owners of an entity (#1795): its user owners, and the
    members of its group owners.

    A notice is not an approval: when a group can't be read, its members are left out (the
    failure is logged) and the user owners are still notified. Read-only: a name-only team
    group's ids are stored by the approvals' lookup, not here.
    """
    from src.repositories.entity_owners_repository import (
        resolve_owner_emails,
        resolve_owner_group_names,
        resolve_owner_group_refs,
    )

    return with_group_members(
        resolve_owner_emails(db, entity_type, entity_id),
        [*resolve_owner_group_names(db, entity_type, entity_id),
         *resolve_owner_group_refs(db, entity_type, entity_id)],
    )


def domain_owner_notification_emails(db: Any, entity_type: str, entity_id: str) -> List[str]:
    """As ``owner_notification_emails``, for the owners of the entity's domain."""
    from src.repositories.entity_owners_repository import (
        resolve_domain_owner_emails,
        resolve_domain_owner_group_refs,
    )

    return with_group_members(
        resolve_domain_owner_emails(db, entity_type, entity_id),
        resolve_domain_owner_group_refs(db, entity_type, entity_id),
    )
