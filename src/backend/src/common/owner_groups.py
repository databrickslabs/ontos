"""Workspace groups as business owners (#1795): the id a group owner is stored by.

A group owner is stored by the workspace (SCIM) id of the group, not by its display
name, which can be shared or renamed. The owner dialog sends the display name the
principal picker shows; ``find_group`` reads the workspace once, when the owner is
saved, and it accepts only a single group of that name. Anything else is refused with a
coded error, so no owner is stored under a group that can't be identified (fail
closed): not found, ambiguous, or a workspace that can't be read.
"""
import time
from typing import Any, List, Tuple

from src.common.api_errors import CodedValueError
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
# One expansion for the owner notices and for the approvals: the owner team's groups (read
# by name) and the business owners' groups (read by workspace id) are read all or nothing.

# After a failed owner-group lookup, the workspace isn't asked again for this long
GROUP_LOOKUP_BACKOFF_SECONDS = 60.0
# The whole expansion (every group and member) gives up after this long
GROUP_LOOKUP_DEADLINE_SECONDS = 15.0
# What an expansion is for. Each has its own back-off: a failed lookup for a notice (best
# effort) doesn't send the next minute's approvals to the stewards and admins.
APPROVALS = 'approvals'
NOTICES = 'notices'
# time.monotonic() until which owner-group lookups are skipped, per purpose
_group_lookup_down_until = {APPROVALS: 0.0, NOTICES: 0.0}


def reset_group_lookup_backoff() -> None:
    """Forget the earlier failed lookups (tests)."""
    for purpose in _group_lookup_down_until:
        _group_lookup_down_until[purpose] = 0.0


def _group_lookup_failed(reason: str, group_names: List[str], purpose: str) -> List[str]:
    """Back off after a failed lookup, for this purpose; the groups add nobody (``[]``)."""
    _group_lookup_down_until[purpose] = time.monotonic() + GROUP_LOOKUP_BACKOFF_SECONDS
    logger.warning(
        "Owner groups %s not expanded for %s: %s (not asked again for %ss)",
        group_names, purpose, reason, GROUP_LOOKUP_BACKOFF_SECONDS, exc_info=True,
    )
    return []


class _GroupLookupFailed(Exception):
    """A group of an owner expansion can't be read: the expansion adds nobody."""


def group_member_user_names(group_names: List[str]) -> List[str]:
    """User names of the direct members of the owner team's groups, read by name (#1784).

    All or nothing, as ``owner_group_user_names``.
    """
    return owner_group_user_names(group_names, [])


def group_member_user_names_by_id(group_ids: List[str]) -> List[str]:
    """User names of the direct members of the groups with these workspace ids (#1795).

    All or nothing, as ``owner_group_user_names``.
    """
    return owner_group_user_names([], group_ids)


def owner_group_user_names(
    group_names: List[str], group_ids: List[str], purpose: str = APPROVALS,
) -> List[str]:
    """User names of the direct members of owner groups (#1784, #1795).

    The owner team's groups are read by name and the entity's business-owner groups by
    their workspace id, in the workspace (``ws.groups`` then ``ws.users``: the same lookup as
    a role's reviewer). It is one all-or-nothing expansion: when any group can't be read,
    it adds nobody, from either kind. A part would leave the other members without the
    approval, and it would skip the steward and admin fallback.

    This runs while recipients resolve, holding the step's DB session, so it must not
    wait for long: the client gives up after a few seconds
    (``get_directory_lookup_client``), the whole expansion after
    ``GROUP_LOOKUP_DEADLINE_SECONDS``, and after a failure the lookup is skipped for
    ``GROUP_LOOKUP_BACKOFF_SECONDS``, for the same ``purpose`` (``APPROVALS`` or
    ``NOTICES``) only. A member the workspace doesn't have (``NotFound``)
    is only skipped, and so is a group not found by name or deleted (by id).
    """
    from src.common.workspace_client import get_directory_lookup_client

    labels = [*group_names, *group_ids]
    if not labels:
        return []
    started = time.monotonic()
    if started < _group_lookup_down_until[purpose]:
        logger.info("Owner groups %s not expanded for %s: an earlier lookup failed",
                    labels, purpose)
        return []
    try:
        ws = get_directory_lookup_client()
    except Exception:
        return _group_lookup_failed('no workspace client', labels, purpose)
    try:
        return _read_owner_group_members(
            ws, group_names, group_ids, started + GROUP_LOOKUP_DEADLINE_SECONDS,
        )
    except _GroupLookupFailed as failure:
        return _group_lookup_failed(str(failure), labels, purpose)


def _read_owner_group_members(
    ws: Any, group_names: List[str], group_ids: List[str], deadline: float,
) -> List[str]:
    """The members' user names of each group; raises ``_GroupLookupFailed`` on a failed read."""
    from databricks.sdk.errors import NotFound

    user_names: List[str] = []
    for group_name in group_names:
        try:
            groups = list(ws.groups.list(
                filter=f'displayName eq {_scim_quote(group_name)}', attributes='members',
            ))
        except Exception as exc:
            raise _GroupLookupFailed('the group lookup failed') from exc
        if not groups:
            logger.info("Owner group %s not found in the workspace: it adds nobody", group_name)
        for group in groups[:1]:
            user_names += _group_user_names(ws, group, group_name, deadline)
    for group_id in group_ids:
        try:
            group = ws.groups.get(group_id)
        except NotFound:
            logger.warning("Owner group %s was deleted in the workspace: it adds nobody", group_id)
            continue
        except Exception as exc:
            raise _GroupLookupFailed('the group lookup failed') from exc
        user_names += _group_user_names(ws, group, group_id, deadline)
    return user_names


def _group_user_names(ws: Any, group: Any, label: str, deadline: float) -> List[str]:
    """The user names of a group's direct members; raises ``_GroupLookupFailed``."""
    from databricks.sdk.errors import NotFound

    names: List[str] = []
    for member in getattr(group, 'members', None) or []:
        member_id = getattr(member, 'value', None)
        if not member_id:
            continue
        if time.monotonic() > deadline:
            raise _GroupLookupFailed('the lookup ran out of time')
        try:
            user = ws.users.get(member_id)
        except NotFound:
            logger.warning("A member of owner group %s was not found", label)
            continue
        except Exception as exc:
            raise _GroupLookupFailed('a member lookup failed') from exc
        if user and user.user_name:
            names.append(user.user_name)
    return names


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
    emails: List[str], group_names: List[str], group_ids: List[str], purpose: str = APPROVALS,
) -> List[str]:
    """``emails`` plus the members of the groups, all or nothing (``owner_group_user_names``)."""
    if not group_names and not group_ids:
        return list(emails)
    return with_members(emails, owner_group_user_names(group_names, group_ids, purpose))


def owner_notification_emails(db: Any, entity_type: str, entity_id: str) -> List[str]:
    """The emails to notify as the owners of an entity (#1795): its user owners, and the
    members of its group owners.

    A notice is not an approval: when a group can't be read, its members are left out (the
    failure is logged) and the user owners are still notified. Read-only.
    """
    from src.repositories.entity_owners_repository import (
        resolve_owner_emails,
        resolve_owner_group_ids,
        resolve_owner_group_names,
    )

    return with_group_members(
        resolve_owner_emails(db, entity_type, entity_id),
        resolve_owner_group_names(db, entity_type, entity_id),
        resolve_owner_group_ids(db, entity_type, entity_id),
        NOTICES,
    )


def domain_owner_notification_emails(db: Any, entity_type: str, entity_id: str) -> List[str]:
    """As ``owner_notification_emails``, for the owners of the entity's domain."""
    from src.repositories.entity_owners_repository import (
        resolve_domain_owner_emails,
        resolve_domain_owner_group_ids,
    )

    return with_group_members(
        resolve_domain_owner_emails(db, entity_type, entity_id),
        [],
        resolve_domain_owner_group_ids(db, entity_type, entity_id),
        NOTICES,
    )
