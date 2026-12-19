import json
from typing import Dict, List, Optional, Sequence, Set, Union
from collections import defaultdict

from src.controller.settings_manager import SettingsManager
from src.models.settings import AppRole
from src.common.features import (
    FeatureAccessLevel, ACCESS_LEVEL_ORDER, NAV_ENTRY_FEATURES, get_feature_config,
)
from src.common.logging import get_logger

logger = get_logger(__name__)

def normalize_email(user_email: Optional[str]) -> Optional[str]:
    """Lowercased, stripped email for direct-assignment matching (None when empty)."""
    return (user_email or "").strip().lower() or None


def user_identifiers(
    user_email: Optional[str], user_username: Optional[str] = None,
) -> Set[str]:
    """The identifiers a user is matched by in ``assigned_users`` (#1842).

    Only identifiers SCIM guarantees unique per workspace: the user's primary email
    (``UserInfo.email``) and their SCIM ``userName`` (``UserInfo.username``, the
    Entra UPN on Entra-provisioned workspaces, which the principal picker stores).
    Secondary SCIM emails are never matched: two users can share one, so it fails
    closed. Normalized like :func:`normalize_email`; empty values are left out.
    """
    return {n for n in (normalize_email(user_email), normalize_email(user_username)) if n}


def role_matches(
    role, user_group_set: Set[str], user_email_norm: Optional[str],
    user_username: Optional[str] = None,
) -> bool:
    """Whether the user holds ``role`` by group OR by direct user assignment (#196/#760).

    ``user_group_set`` is the user's groups lowercased and ``user_email_norm`` the email
    from ``normalize_email``. Both sides are stripped and compared case-insensitively;
    ``(x or '')`` guards against None entries in dirty data (a None element would raise
    on .lower()). ``user_username`` is the caller's SCIM userName: a role assigned by
    the UPN matches a user whose primary email differs from it (#1842). See
    :func:`user_identifiers`.
    """
    role_groups = {(g or '').lower() for g in (role.assigned_groups or [])}
    if user_group_set.intersection(role_groups):
        return True
    identities = user_identifiers(user_email_norm, user_username)
    if not identities:
        return False
    role_users = {
        (u or '').strip().lower() for u in (getattr(role, 'assigned_users', None) or [])
    }
    return bool(identities.intersection(role_users))


class AuthorizationManager:
    def __init__(self, settings_manager: SettingsManager):
        """Requires SettingsManager to access role configurations."""
        self._settings_manager = settings_manager

    def get_user_effective_permissions(
        self,
        user_groups: Optional[List[str]],
        team_role_override: Optional[Union[str, Sequence[str]]] = None,
        user_email: Optional[str] = None,
        user_username: Optional[str] = None,
    ) -> Dict[str, FeatureAccessLevel]:
        """
        Calculates the effective permission level for each feature based on the user's groups,
        their direct user-by-email assignment, and team role overrides.
        Permissions are merged by taking the highest level granted by any matching role.
        Team role overrides are roles like any other: they add to the group and email
        roles, per feature by the highest level, and never lower a level (#1245). An
        applied role override ("act as role") is resolved by the caller and replaces
        everything; see ``common.authorization.resolve_effective_permissions``.

        Role matching (#196/#760): a role matches the user if EITHER
          - the user's groups intersect with `role.assigned_groups` (case-insensitive), OR
          - the user's email or SCIM userName is in `role.assigned_users` (case-insensitive).

        Args:
            user_groups: A list of group names the user belongs to.
            team_role_override: Optional team role name, or names, granted to the user by
                        team membership. Unknown names are ignored.
            user_email: Optional user email for direct-assignment matching against
                        `role.assigned_users`. When provided, OR-combined with group matching.
            user_username: Optional SCIM userName of the user, matched like the email (#1842).

        Returns:
            A dictionary mapping feature IDs to the highest granted FeatureAccessLevel.
        """
        if not user_groups:
            user_groups = []

        # Normalize user groups to lowercase for case-insensitive matching
        user_group_set = set(g.lower() for g in user_groups)
        # Normalize the email for case-insensitive direct-assignment matching
        user_email_norm = normalize_email(user_email)

        if not user_group_set and not user_identifiers(user_email_norm, user_username):
            logger.warning("Received empty user_groups and no user_email for permission calculation.")
        else:
            logger.debug(f"Calculating effective permissions for groups={user_groups}, email={user_email_norm}")

        effective_permissions: Dict[str, FeatureAccessLevel] = defaultdict(lambda: FeatureAccessLevel.NONE)

        # Log before fetching roles
        logger.debug("Fetching all application roles from SettingsManager...")
        all_roles = self._settings_manager.list_app_roles() # Fetches roles from DB via SettingsManager
        logger.debug(f"Fetched {len(all_roles)} roles total.")

        feature_config = get_feature_config()

        if isinstance(team_role_override, str):
            team_role_names = [team_role_override] if team_role_override.strip() else []
        else:
            team_role_names = [n for n in (team_role_override or []) if n]

        matching_roles = []
        logger.debug("Identifying matching roles based on group intersection OR email assignment...")
        for role in all_roles:
            group_match = role_matches(role, user_group_set, None)
            email_match = role_matches(role, set(), user_email_norm, user_username)

            if group_match or email_match:
                matching_roles.append(role)
                reason = "groups+email" if (group_match and email_match) else ("groups" if group_match else "email")
                logger.debug(f"  MATCH FOUND ({reason}): role '{role.name}'")

        roles_by_name = {role.name: role for role in all_roles}
        for name in team_role_names:
            team_role = roles_by_name.get(name)
            if team_role is None:
                logger.warning("Team role override '%s' not found in available roles. Ignoring it.", name)
            elif team_role not in matching_roles:
                matching_roles.append(team_role)
                logger.debug("  MATCH FOUND (team): role '%s'", name)

        if not matching_roles:
            logger.warning(f"No matching roles for groups={user_groups}, email={user_email_norm}. Returning NONE access for all features.")
            return {feat_id: FeatureAccessLevel.NONE for feat_id in feature_config}

        logger.debug(f"Merging permissions from {len(matching_roles)} matching roles...")
        # Merge permissions from matching roles
        for role in matching_roles:
            logger.debug(f"Processing permissions from role: '{role.name}'")
            for feature_id, assigned_level in role.feature_permissions.items():
                if feature_id not in feature_config:
                    logger.warning(f"Role '{role.name}' contains permission for unknown feature ID '{feature_id}'. Skipping.")
                    continue

                current_effective_level = effective_permissions[feature_id]
                # Compare levels using the defined order
                if ACCESS_LEVEL_ORDER[assigned_level] > ACCESS_LEVEL_ORDER[current_effective_level]:
                    effective_permissions[feature_id] = assigned_level
                    logger.debug(f"  Updated effective permission for '{feature_id}' to '{assigned_level.value}' (was '{current_effective_level.value}') from role '{role.name}'")
                # else:
                #    logger.debug(f"  Keeping existing permission for '{feature_id}' ('{current_effective_level.value}') - Role '{role.name}' level ('{assigned_level.value}') is not higher.")

        # Ensure all features have at least NONE permission defined
        for feature_id in feature_config:
            if feature_id not in effective_permissions:
                effective_permissions[feature_id] = FeatureAccessLevel.NONE

        # Log the final permissions
        final_perms_str = {k: v.value for k, v in effective_permissions.items()}
        logger.debug(f"Final calculated effective permissions: {final_perms_str}")
        return dict(effective_permissions)

    def has_permission(self, effective_permissions: Dict[str, FeatureAccessLevel], feature_id: str, required_level: FeatureAccessLevel) -> bool:
        """
        Checks if the user's effective permissions meet the required level for a specific feature.

        Args:
            effective_permissions: The user's calculated effective permissions.
            feature_id: The ID of the feature to check.
            required_level: The minimum FeatureAccessLevel required.

        Returns:
            True if the user has sufficient permission, False otherwise.
        """
        user_level = effective_permissions.get(feature_id, FeatureAccessLevel.NONE)
        has_perm = ACCESS_LEVEL_ORDER[user_level] >= ACCESS_LEVEL_ORDER[required_level]
        logger.debug(f"Permission check for feature '{feature_id}': Required='{required_level.value}', User has='{user_level.value}'. Granted: {has_perm}")
        return has_perm

    def is_user_ontos_admin(
        self, user_groups: Optional[List[str]], user_email: Optional[str] = None,
        user_username: Optional[str] = None,
    ) -> bool:
        """Return True iff the user holds any AppRole flagged ``is_admin=True``.

        Membership is resolved like every other role (#196/#760): the user's workspace
        groups intersect the role's ``assigned_groups``, OR the user's email is in the
        role's ``assigned_users`` (case-insensitive). This is the canonical "Ontos
        admin" check used to gate admin-only capabilities such as the role switcher
        (impersonation), the alpha-features toggle, MCP token management, the
        unrestricted view of ``/api/settings/roles`` and the admin overrides.

        It is intentionally decoupled from ``settings:ADMIN``: a user may
        administer Settings without being an Ontos admin, and vice versa.

        Args:
            user_groups: Caller's workspace groups (from SDK or identity headers).
            user_email: Caller's email, matched against ``assigned_users``. Pass it at
                every call site: without it, a role assigned by user is not seen.
            user_username: Caller's SCIM userName, matched like the email (#1842).

        Returns:
            True if any role with ``is_admin=True`` matches by group or by email;
            False otherwise (including no groups and no email, and role-load errors).
        """
        user_group_set = {(g or '').lower() for g in (user_groups or [])}
        user_email_norm = normalize_email(user_email)
        if not user_group_set and not user_identifiers(user_email_norm, user_username):
            return False

        try:
            all_roles = self._settings_manager.list_app_roles()
        except Exception:
            logger.exception("is_user_ontos_admin: failed to load app roles; denying admin")
            return False

        return any(
            getattr(role, 'is_admin', False)
            and role_matches(role, user_group_set, user_email_norm, user_username)
            for role in all_roles
        )

    def is_direct_ontos_admin(self, user_email: Optional[str], user_groups: Optional[List[str]]) -> bool:
        """True iff the user holds an ``is_admin=True`` AppRole *directly*: by group (``assigned_groups``)
        or by name (``assigned_users``). Team role overrides and applied-role overrides never count, so
        this is the check for separation-of-duties waivers (#1776, ported to Authority Resolution)."""
        email = (user_email or "").strip().lower()
        group_set = {(g or '').lower() for g in (user_groups or [])}
        if not email and not group_set:
            return False
        try:
            all_roles = self._settings_manager.list_app_roles()
        except Exception:
            logger.exception("is_direct_ontos_admin: failed to load app roles; denying admin")
            return False
        for role in all_roles:
            if not getattr(role, 'is_admin', False):
                continue
            role_groups = {(g or '').lower() for g in (role.assigned_groups or [])}
            role_users = {(u or '').strip().lower() for u in (getattr(role, 'assigned_users', None) or [])}
            if (role_groups and role_groups & group_set) or (email and email in role_users):
                return True
        return False

    def user_can_adopt_entity_ids(
        self, user_groups: Optional[List[str]], user_email: Optional[str] = None,
        user_username: Optional[str] = None,
    ) -> bool:
        """Return True iff the user holds any role flagged ``can_adopt_entity_ids=True``.

        Mirrors :meth:`is_user_ontos_admin`: a role matches by group or by the user's
        email in ``assigned_users`` (case-insensitive, #1713). Gates the "Adopt IDs
        from file" import toggle so a contract/product writer cannot silently claim
        an arbitrary UUID (#853 review).
        """
        user_group_set = {(g or '').lower() for g in (user_groups or [])}
        user_email_norm = normalize_email(user_email)
        if not user_group_set and not user_identifiers(user_email_norm, user_username):
            return False
        try:
            all_roles = self._settings_manager.list_app_roles()
        except Exception:
            logger.exception("user_can_adopt_entity_ids: failed to load app roles; denying")
            return False
        return any(
            getattr(role, 'can_adopt_entity_ids', False)
            and role_matches(role, user_group_set, user_email_norm, user_username)
            for role in all_roles
        )

    def get_role_permissions_by_name(self, role_names: Sequence[str]) -> Dict[str, Optional[Dict[str, FeatureAccessLevel]]]:
        """Feature levels each named role grants (None for a name no role has), in one role read."""
        roles = {r.name: r for r in self._settings_manager.list_app_roles()}
        feature_config = get_feature_config()
        result: Dict[str, Optional[Dict[str, FeatureAccessLevel]]] = {}
        for name in role_names:
            role = roles.get(name)
            result[name] = None if role is None else {
                f: lvl for f, lvl in (role.feature_permissions or {}).items() if f in feature_config
            }
        return result

    def get_user_effective_role_ids(
        self,
        user_groups: Optional[List[str]],
        applied_role_override_id: Optional[str] = None,
        user_email: Optional[str] = None,
        team_role_names: Optional[Sequence[str]] = None,
        user_username: Optional[str] = None,
    ) -> Set[str]:
        """Return the set of AppRole UUIDs the viewer currently holds.

        Resolution order (mirrors ``get_user_effective_permissions``):
        1. If *applied_role_override_id* is set, the viewer is pinned to exactly
           that one role (same as the impersonation override path).
        2. Otherwise, every AppRole whose ``assigned_groups`` intersects the
           viewer's *user_groups* OR whose ``assigned_users`` contains the
           viewer's *user_email* is included (case-insensitive) (#196/#760),
           plus the roles named in *team_role_names* (team overrides, #1245).

        Args:
            user_groups: Workspace/IdP groups for the viewing user.
            applied_role_override_id: Optional role-ID override (from
                ``SettingsManager.get_applied_role_override_for_user``).
            user_email: Optional email for direct-assignment matching.

        Returns:
            A (possibly empty) set of role-ID strings.
        """
        all_roles = self._settings_manager.list_app_roles()

        if applied_role_override_id:
            # Pin to the overridden role only
            if any(str(r.id) == applied_role_override_id for r in all_roles):
                return {applied_role_override_id}
            logger.warning(
                "get_user_effective_role_ids: applied override '%s' not found in roles list",
                applied_role_override_id,
            )
            return set()

        user_group_set = set(g.lower() for g in (user_groups or []))
        user_email_norm = normalize_email(user_email)
        team_names = {n for n in (team_role_names or []) if n}
        if not user_group_set and not user_identifiers(user_email_norm, user_username) and not team_names:
            return set()

        role_ids: Set[str] = {str(r.id) for r in all_roles if r.name in team_names}
        for role in all_roles:
            if role_matches(role, user_group_set, user_email_norm, user_username):
                role_ids.add(str(role.id))
        return role_ids

    def get_user_hidden_nav_features(
        self,
        user_groups: Optional[List[str]],
        applied_role_override_id: Optional[str] = None,
        user_email: Optional[str] = None,
        team_role_names: Optional[Sequence[str]] = None,
        user_username: Optional[str] = None,
    ) -> List[str]:
        """Feature and menu entry ids the viewer's menus hide (#1325).

        Roles are resolved like the permissions (``get_user_effective_role_ids``: the
        applied role override pins one role, otherwise group or email matches). A
        feature is hidden only when every resolved role that grants it at least
        Read-only hides it, so one role that shows it is enough. A resolved
        ``is_admin`` role hides nothing. Visibility only: access is unchanged. Marketplace
        and My Products have their own ids and follow the roles that grant Products.
        """
        role_ids = self.get_user_effective_role_ids(
            user_groups,
            applied_role_override_id=applied_role_override_id,
            user_email=user_email,
            team_role_names=team_role_names,
            user_username=user_username,
        )
        if not role_ids:
            return []
        roles = [r for r in self._settings_manager.list_app_roles() if str(r.id) in role_ids]
        if not roles or any(getattr(r, 'is_admin', False) for r in roles):
            return []

        read_only = ACCESS_LEVEL_ORDER[FeatureAccessLevel.READ_ONLY]
        hidden: List[str] = []
        # Features, then menu entries with their own flag (Marketplace, My Products): those
        # are shown or hidden by the roles that grant the feature they depend on.
        entries = [(fid, fid) for fid in get_feature_config()]
        entries += list(NAV_ENTRY_FEATURES.items())
        for entry_id, feature_id in entries:
            granting = [
                r for r in roles
                if ACCESS_LEVEL_ORDER.get(
                    (r.feature_permissions or {}).get(feature_id, FeatureAccessLevel.NONE), 0
                ) >= read_only
            ]
            if granting and all(
                entry_id in (r.hidden_nav_features or []) for r in granting
            ):
                hidden.append(entry_id)
        return hidden
