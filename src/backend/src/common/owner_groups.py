"""Workspace groups as business owners (#1795): the id a group owner is stored by.

A group owner is stored by the workspace (SCIM) id of the group, not by its display
name, which can be shared or renamed. The owner dialog sends the display name the
principal picker shows; ``find_group`` reads the workspace once, when the owner is
saved, and it accepts only a single group of that name. Anything else is refused with a
coded error, so no owner is stored under a group that can't be identified (fail
closed): not found, ambiguous, or a workspace that can't be read.
"""
from typing import Tuple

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
