"""A role's name is locked after creation (#1872).

Only an Ontos admin may rename a role, and only by sending ``allow_rename: true``. A
same-name update is not a rename. The business role and app role update routes both
call ``check_role_rename``.
"""
from typing import Optional

from fastapi import Request

from src.common.api_errors import CodedValueError
from src.common.authorization import is_ontos_admin
from src.models.users import UserInfo


class RoleNameLockedError(CodedValueError):
    """A rename by anyone but an Ontos admin, or without the explicit ``allow_rename`` flag."""

    code = 'role_name_locked'


def check_role_rename(
    request: Request,
    user: Optional[UserInfo],
    *,
    current_name: str,
    new_name: Optional[str],
    allow_rename: bool,
) -> bool:
    """Whether this update renames the role; raises ``RoleNameLockedError`` if it may not."""
    if new_name is None or new_name == current_name:
        return False
    if allow_rename and is_ontos_admin(request, user):
        return True
    raise RoleNameLockedError(
        f"The name of role '{current_name}' is locked. Only an Ontos admin can rename it.",
        role_name=current_name,
    )
