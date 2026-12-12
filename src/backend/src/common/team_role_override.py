"""Team role override resolution, shared by request authorization and the teams self-lockout guard.

A team role override grants its role's FEATURE PERMISSIONS only (combined with the
user's other roles by highest level, #1245). It never makes the user an Ontos admin
(``is_admin``), and grants no approval privileges, no ``can_adopt_entity_ids`` and no
deployment policy: those come only from roles held directly, by ``assigned_groups``
or ``assigned_users``, or from an applied role override ("act as role"). Same rule as
separation of duties on release approvals (#1776).
"""
from typing import Iterable, List


def member_type_of(member) -> str:
    """``"user"`` or ``"group"`` for a team entry (DB row, request model or enum value)."""
    value = getattr(member, "member_type", None)
    value = getattr(value, "value", value)
    return "group" if str(value or "").strip().lower() == "group" else "user"


def team_role_overrides(members: Iterable, user_identifier: str, user_groups: List[str]) -> List[str]:
    """Ids of every app role override from team entries that apply to the user, once each.

    ``members`` are team member entries (``member_type``, ``member_identifier``,
    ``app_role_override_id``) of any teams. A user entry applies when its identifier
    is the user's (case-insensitive); a group entry applies when it names one of the
    user's groups. The user's own entries come first. For permissions the roles are
    combined by highest level per feature, so the order doesn't change the result.
    """
    identifier = (user_identifier or "").strip().lower()
    groups = {g.strip().lower() for g in user_groups or [] if g}
    direct: List[str] = []
    via_group: List[str] = []
    for member in members:
        role_id = (member.app_role_override_id or "").strip()
        if not role_id:
            continue
        member_identifier = (member.member_identifier or "").strip().lower()
        if member_type_of(member) == "group":
            if member_identifier in groups:
                via_group.append(role_id)
        elif identifier and member_identifier == identifier:
            direct.append(role_id)
    return list(dict.fromkeys(direct + via_group))
