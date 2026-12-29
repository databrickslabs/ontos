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


class RoleNameReservedError(CodedValueError):
    """A rename to 'Admin' in any case: the built-in Admin role is found by that name."""

    code = 'role_name_reserved'


def check_role_rename(
    request: Request,
    user: Optional[UserInfo],
    *,
    current_name: str,
    new_name: Optional[str],
    allow_rename: bool,
    fixed: bool = False,
    reserved: tuple = (),
) -> bool:
    """Whether this update renames the role; raises ``RoleNameLockedError`` if it may not.

    ``fixed`` roles (the built-in Admin app role, found by its name) can't be renamed
    at all, not even by an Ontos admin: the rename would break those lookups.
    ``reserved`` names (compared trimmed, case-insensitively) can't be renamed to: a
    second role under such a name would make those lookups ambiguous.
    """
    if new_name is None or new_name == current_name:
        return False
    if fixed:
        raise RoleNameLockedError(
            f"The name of role '{current_name}' is fixed: other features find the role by this name.",
            role_name=current_name,
        )
    if allow_rename and is_ontos_admin(request, user):
        if new_name.strip().lower() in {r.lower() for r in reserved}:
            raise RoleNameReservedError(
                f"The name '{new_name.strip()}' is reserved for the built-in role of that name.",
                role_name=current_name, new_name=new_name.strip(),
            )
        return True
    raise RoleNameLockedError(
        f"The name of role '{current_name}' is locked. Only an Ontos admin can rename it.",
        role_name=current_name,
    )
