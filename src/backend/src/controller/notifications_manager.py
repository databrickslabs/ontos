import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional
import json

from sqlalchemy.orm import Session # Import Session for type hinting
from pydantic import ValidationError # Import for error handling

from src.common.api_errors import CodedValueError
from src.common.timestamps import utc_now
from src.common.workflow_approvals import decided_for
from src.models.notifications import Notification, NotificationType # Import the enum too
# Import SettingsManager for role lookups
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from src.common.group_membership import GroupDirectory
    from src.controller.settings_manager import SettingsManager
# Import UserInfo type hint
from src.models.users import UserInfo
# Import the repository
from src.repositories.notification_repository import (
    RecipientKeys, notification_repo, NotificationRepository,
)

# Set up logging
from src.common.logging import get_logger
logger = get_logger(__name__)

# The bell's history: the newest this many notifications that are not pending actionable items
# (informational ones, and decided approvals/requests). Pending ones are never capped (#1526).
BELL_HISTORY_LIMIT = 500

# Explicit principals of the workflow resolver (``_resolve_role_to_users``):
# ``user:<x>`` / ``group:<name>`` never name an app role. A notification stores
# them with their prefix; they match only that user or that group's members.
_EXPLICIT_PREFIXES = ('user:', 'group:')


class NotificationNotFoundError(Exception):
    """Raised when a notification is not found."""


# Explicit principals of the workflow resolver (``_resolve_role_to_users``,
# #1151): a notification stores them with their prefix.
USER_PRINCIPAL_PREFIX = 'user:'
GROUP_PRINCIPAL_PREFIX = 'group:'
EXPLICIT_PRINCIPAL_PREFIXES = (USER_PRINCIPAL_PREFIX, GROUP_PRINCIPAL_PREFIX)


def principal_identity(recipient: str) -> str:
    """``recipient`` without a ``user:`` prefix, lowercased: the form compared
    with a user's email and username."""
    value = recipient.strip()
    if value.startswith(USER_PRINCIPAL_PREFIX):
        value = value[len(USER_PRINCIPAL_PREFIX):].strip()
    return value.lower()


# The app roles read in the current ``NotificationsManager.roles_read_once`` block,
# by manager (None: outside a block, the roles are read for each check)
_ROLES_READ_ONCE: ContextVar[Optional[Dict[int, tuple]]] = ContextVar(
    'notification_roles_read_once', default=None)


class _RecipientMembership:
    """Which notification recipients one user is: the user (email or
    username, ignoring case), a member of a group (ignoring case), or a member
    of an app role through its groups or its individually assigned users
    (``assigned_users``, #760). A role with neither falls back to the admins.
    Built once per user and check, so the roles are loaded once.

    The explicit forms of the workflow resolver (#1151) never name a role:
    ``user:<x>`` is only that email or username, ``group:<name>`` only the
    members of that group.

    Group membership is the user's token groups, else the workspace's members of
    the group, nested groups included (``directory``, #1789): the token names only
    direct groups, and none when its SCIM read fails. App roles still match on the
    token groups.
    """

    def __init__(
        self, user_info: UserInfo, roles: List[Any], roles_loaded: bool = True,
        directory: Optional['GroupDirectory'] = None,
    ):
        self.roles_loaded = roles_loaded
        self._groups = set(user_info.groups or [])
        self._group_names = {str(g).strip().lower() for g in self._groups}
        # Server-side membership of groups the token doesn't name (#1789)
        self._directory = directory
        # 'id:<group id>' / lowercased name -> member? (None: the id couldn't be read)
        self._directory_checked: Dict[str, Optional[bool]] = {}
        # Group recipients as stored (ids included, lowercased) the user is in by the
        # workspace: the bell's SQL prefilter selects their rows (``add_directory_groups``)
        self._matched_groups: set = set()
        # The user's primary email and SCIM userName (#1842)
        self._identities = {
            str(v).strip().lower() for v in (user_info.email, user_info.username) if v
        }
        self._email = str(user_info.email or '').strip().lower()
        # While ``add_directory_groups`` runs: one deadline for all its workspace reads
        self._deadline: Optional[float] = None
        # Role ids are UUIDs, notifications store the text form
        self.role_by_id: Dict[str, Any] = {str(role.id): role for role in roles}
        self._role_by_name: Dict[str, Any] = {}
        for role in roles:
            self._role_by_name[role.name] = role
            # Normalized variants (legacy recipients store a role name)
            self._role_by_name[role.name.lower().replace(' ', '')] = role
            self._role_by_name[''.join(word.capitalize() for word in role.name.split())] = role
        admin_role = self._role_by_name.get('Admin')
        self.is_admin = bool(admin_role is not None and self._assigned_to(admin_role))

    def _assigned_to(self, role: Any) -> bool:
        if self._groups.intersection(role.assigned_groups or []):
            return True
        users = {str(u).strip().lower() for u in (getattr(role, 'assigned_users', None) or [])}
        if self._identities.intersection(users):
            return True
        # The user's email in ``assigned_groups`` names that user (see ``role_matches``)
        from src.common.group_principals import assigned_groups_name_user

        return assigned_groups_name_user(role.assigned_groups, self._email, self._identities)

    def member_of(self, role: Any) -> bool:
        """Assigned to the role; a role nobody is assigned to: the admins."""
        if role.assigned_groups or getattr(role, 'assigned_users', None):
            return self._assigned_to(role)
        return self.is_admin

    def is_user(self, recipient: Optional[str]) -> bool:
        """Whether the recipient names the user (email or username, bare or
        as ``user:<x>``)."""
        return bool(recipient) and principal_identity(recipient) in self._identities

    def in_group(self, name: Optional[str], *, directory: bool = True) -> bool:
        """Whether the user is a member of the group ``name`` (ignoring case).

        ``name`` may carry the group's stored ids (``<name>;id=..;ext=..``, #1789):
        then the workspace's group of that id decides, whatever its name now; a
        group the workspace no longer has (deleted) reaches nobody, not a group
        created later under its name. Without an id, or when the id can't be read,
        the name decides (the fallback): the token groups, else (``directory``) the
        workspace's members of the group of that name, at any depth. A group read by
        its id only in part, without the user, leaves the token groups only: by its
        name the workspace may read another group now (a rename).
        """
        from src.common.group_principals import split_group_ids

        if not name or not name.strip():
            return False
        key = name.strip().lower()
        if key in self._matched_groups:
            return True
        ref = split_group_ids(name)
        if ref.group_id and self._directory is not None and directory:
            id_key = 'id:' + ref.group_id
            if id_key not in self._directory_checked:
                self._directory_checked[id_key] = self._directory.id_verdict(
                    self._identities, ref.group_id, deadline=self._deadline,
                )
            verdict = self._directory_checked[id_key]
            if verdict is not None:
                return verdict
        name_key = ref.key
        if name_key in self._group_names:
            return True
        if self._directory is None or not directory:
            return False
        if ref.group_id and self._directory.id_was_read(ref.group_id):
            # Read by its id, in part: the name in the workspace may be another group's
            # now, so only the token's groups count (#1990 review)
            return False
        if name_key not in self._directory_checked:
            # The name as stored: the workspace's displayName filter may match case
            self._directory_checked[name_key] = self._directory.is_member(
                self._identities, ref.name.strip(), deadline=self._deadline,
            )
        return bool(self._directory_checked[name_key])

    def add_directory_groups(self, names: Iterable[str]) -> None:
        """Count the groups of ``names`` (as the rows store them, ids included) the user
        is a member of in the workspace as the user's, so the bell's SQL prefilter
        selects their rows too.

        The workspace reads of all the groups share one deadline (the bell waits for
        them, #1865): a group not in the cache by then is left to the token's groups.
        """
        if self._directory is not None:
            self._deadline = self._directory.expansion_deadline()
        try:
            for name in names:
                key = (name or '').strip().lower()
                if key and key not in self._group_names and key not in self._matched_groups \
                        and self.in_group(name):
                    self._matched_groups.add(key)
        finally:
            self._deadline = None

    def role_of(self, recipient: Optional[str], recipient_role_id: Optional[str]) -> Optional[Any]:
        """The app role a recipient names: by id, else by name (legacy). An
        explicit ``user:`` / ``group:`` recipient names none."""
        if recipient_role_id and str(recipient_role_id) in self.role_by_id:
            return self.role_by_id[str(recipient_role_id)]
        if not recipient or recipient.startswith(EXPLICIT_PRINCIPAL_PREFIXES):
            return None
        return self._role_by_name.get(recipient)

    def recipient_keys(self) -> RecipientKeys:
        """What this user can match in the recipient fields, for the SQL prefilter."""
        names = set(self._groups)
        names.update(key for key, role in self._role_by_name.items() if self.member_of(role))
        return RecipientKeys(
            identities=frozenset(
                self._identities | {f'{USER_PRINCIPAL_PREFIX}{i}' for i in self._identities}
            ),
            names=frozenset(names),
            # Groups are matched ignoring case, bare or as ``group:<name>``; a group
            # stored with its ids (#1789) only once the user was found in it
            groups=frozenset(
                value for name in self._group_names | self._matched_groups
                for value in (name, f'{GROUP_PRINCIPAL_PREFIX}{name}')
            ),
            role_ids=frozenset(
                role_id for role_id, role in self.role_by_id.items() if self.member_of(role)
            ),
            known_role_ids=frozenset(self.role_by_id),
        )

    def is_recipient(self, recipient: Optional[str], recipient_role_id: Optional[str]) -> bool:
        """Whether the user is this recipient, without the broadcast and admin
        fallbacks of the access check."""
        if not (recipient or recipient_role_id):
            return False
        if self.is_user(recipient):
            return True
        if recipient and recipient.startswith(GROUP_PRINCIPAL_PREFIX):
            return self.in_group(recipient[len(GROUP_PRINCIPAL_PREFIX):])
        if recipient and recipient.startswith(USER_PRINCIPAL_PREFIX):
            return False
        role = self.role_of(recipient, recipient_role_id)
        if role is not None:
            return self.member_of(role)
        # A bare group name (stored before the designer sent ``group:``); an email
        # is a user's, not looked up as a group in the workspace
        return bool(not recipient_role_id and self.in_group(recipient, directory='@' not in recipient))


class NotificationNotDeletableError(CodedValueError):
    """Raised when a notification is marked ``can_delete=False``.

    Actionable notifications (approval requests, access grants, contract
    deploy requests, role access requests) are created with
    ``can_delete=False`` to mean "you must respond to this, you cannot
    dismiss it". Only an admin may override.
    """

    code = 'notification_not_deletable'


class NotificationAccessDeniedError(CodedValueError):
    """Raised when a user acts on a notification that is not addressed to them."""

    code = 'notification_access_denied'


class NotificationsManager:
    def __init__(self, settings_manager: 'SettingsManager'):
        """Initialize the notification manager.

        Args:
            settings_manager: The SettingsManager instance to look up role details.
        """
        # self.notifications: List[Notification] = [] # REMOVE In-memory list
        self._repo = notification_repo # Use the repository instance
        self._settings_manager = settings_manager # Store the manager

    def find_notification(self, db: Session, notification_id: str) -> Optional[Notification]:
        """A single notification by ID, or None when there is none.

        Unlike ``get_notification_by_id``, a database error raises: a caller that
        decides access on the result must not take a failed read for a missing row.
        """
        db_obj = self._repo.get(db=db, id=notification_id)
        return Notification.model_validate(db_obj) if db_obj else None

    def get_notification_by_id(self, db: Session, notification_id: str) -> Optional[Notification]:
        """Get a single notification by ID."""
        try:
            db_obj = self._repo.get(db=db, id=notification_id)
            if not db_obj:
                return None
            return Notification.model_validate(db_obj)
        except Exception as e:
            logger.error(f"Error getting notification {notification_id}: {e}", exc_info=True)
            return None

    def get_notifications(
        self, db: Session, user_info: Optional[UserInfo] = None, *, ontos_admin: bool = False,
    ) -> List[Notification]:
        """Get the notifications addressed to the user, newest first.

        The repository selects the user's rows in SQL: every pending actionable one, and the
        newest BELL_HISTORY_LIMIT of the rest. The row-by-row check below is the final word (#1526).

        ``ontos_admin`` (the caller holds a role flagged ``is_admin``, decided by the route with
        the check DELETE uses) makes every listed notification deletable, so the bell offers
        exactly the deletes the API accepts (#675).
        """
        membership = self._membership(user_info, "notification filtering") if user_info else None
        if membership is not None:
            # Groups addressed by a notification that the user is in by the workspace,
            # not by the token (nested groups, a failed SCIM read; #1789)
            try:
                membership.add_directory_groups(
                    self._repo.group_recipient_names(db, history_limit=BELL_HISTORY_LIMIT)
                )
            except Exception:
                # The bell still lists what the token's groups reach
                logger.warning("Group recipients not resolved for the bell", exc_info=True)
        all_notifications_db = self._repo.get_addressed_to(
            db=db,
            keys=membership.recipient_keys() if membership else None,
            history_limit=BELL_HISTORY_LIMIT,
        )
        
        # Convert DB models to Pydantic models (handling potential errors)
        all_notifications_api: List[Notification] = []
        for db_obj in all_notifications_db:
             try:
                 all_notifications_api.append(Notification.model_validate(db_obj))
             except ValidationError as e:
                 logger.error(f"Error validating Notification DB object (ID: {db_obj.id}): {e}")
                 continue # Skip this notification

        if membership is None:
            # Return only broadcast notifications if no user info
            return [n for n in all_notifications_api if not n.recipient]

        filtered_notifications = []
        for n in all_notifications_api:
            target_role = membership.role_of(n.recipient, n.recipient_role_id)
            if target_role is not None:
                # Populate role name for display
                n.recipient_role_name = target_role.name
            # Broadcast: no recipient and no known role
            broadcast = not n.recipient and membership.role_of(None, n.recipient_role_id) is None
            if not (broadcast or membership.is_recipient(n.recipient, n.recipient_role_id)):
                continue
            # A role or group approval shared with others: not this user's once they
            # decided its step through another target (one decision per person, #1552).
            # A decided approval leaves every recipient's bell (#1733, #1784, #1789)
            if n.action_type == 'workflow_approval' and decided_for(n, user_info):
                continue
            # Ontos admins can delete any notification they can see
            if ontos_admin:
                n.can_delete = True
            filtered_notifications.append(n)

        # Newest first, id breaking a tie, as the repository orders each part
        filtered_notifications.sort(key=lambda x: (x.created_at, x.id), reverse=True)

        return filtered_notifications

    def can_user_access_notification(
        self, db: Session, notification: Notification, user_info: UserInfo,
        *, strict: bool = False, admin_fallback: bool = True,
    ) -> bool:
        """Check if a user can access/modify a specific notification.
        
        Uses the same logic as get_notifications for role-based access checks
        (``_RecipientMembership``), plus admins, who access any notification.
        
        Args:
            db: Database session
            notification: The notification to check access for
            user_info: The user's info including email and groups
            strict: Fail closed, for decisions that grant access to something
                else (#1117): no broadcast, nothing when the roles can't be
                read, and when ``recipient_role_id`` names no app role (a
                business role, or a deleted role) only the user the
                notification names, not the admins. The default (the bell)
                treats an unresolvable role as a broadcast.
            admin_fallback: Members of the role named Admin access any notification
                (the default). The delete route turns it off and decides admins itself,
                by the Ontos admin check (a role flagged ``is_admin``).
            
        Returns:
            True if user can access the notification, False otherwise
        """
        if not user_info:
            return False
        membership = self._membership(user_info, "notification access check")
        return self._membership_allows(membership, notification, strict, admin_fallback)

    def accessible_notifications(
        self, db: Session, notifications: List[Notification], user_info: Optional[UserInfo],
        *, strict: bool = False, admin_fallback: bool = True,
    ) -> List[Notification]:
        """The ``notifications`` the user can access (``can_user_access_notification``),
        with the user's roles loaded once for the whole list."""
        if not user_info:
            return []
        membership = self._membership(user_info, "notification access check")
        return [
            n for n in notifications
            if self._membership_allows(membership, n, strict, admin_fallback)
        ]

    @staticmethod
    def _membership_allows(
        membership: _RecipientMembership, notification: Notification, strict: bool, admin_fallback: bool,
    ) -> bool:
        """``can_user_access_notification`` for a membership already loaded."""
        if strict and not membership.roles_loaded:
            return False
        recipient = notification.recipient
        role_id = notification.recipient_role_id
        if strict and role_id and membership.role_of(None, role_id) is None:
            # Not an app role: only the person the notification names. A
            # business role's notification names its owner; a role that no
            # longer exists names its role and so addresses nobody.
            return membership.is_user(recipient)
        # Broadcast notification - anyone can access
        if not recipient and membership.role_of(None, role_id) is None:
            return not strict
        if membership.is_recipient(recipient, role_id):
            return True
        # Admins can access any notification
        return admin_fallback and membership.is_admin

    @contextmanager
    def roles_read_once(self) -> Iterator[None]:
        """Within the block, the access and recipient checks read the app roles once.

        A request that checks many notifications (the approvals queue, one approval
        decision) reads the roles once instead of once per check (#1341). The roles
        read are kept only for the block; a failed read is not kept (the next check
        tries again, as without the block). Nested blocks share the outer one.
        """
        if _ROLES_READ_ONCE.get() is not None:
            yield
            return
        token = _ROLES_READ_ONCE.set({})
        try:
            yield
        finally:
            _ROLES_READ_ONCE.reset(token)

    def _app_roles(self) -> list:
        """The app roles; once per ``roles_read_once`` block. Raises when they can't be read."""
        scope = _ROLES_READ_ONCE.get()
        entry = scope.get(id(self)) if scope is not None else None
        # The manager is kept with its roles, so its id can't go to another one
        if entry is not None and entry[0] is self:
            return entry[1]
        roles = list(self._settings_manager.list_app_roles())
        if scope is not None:
            scope[id(self)] = (self, roles)
        return roles

    def _membership(self, user_info: UserInfo, purpose: str) -> _RecipientMembership:
        """The user's recipient membership, with the roles loaded once."""
        from src.common.group_membership import get_group_directory

        directory = get_group_directory()
        try:
            roles = self._app_roles()
        except Exception:
            logger.error("Failed to retrieve roles for %s", purpose, exc_info=True)
            return _RecipientMembership(user_info, [], roles_loaded=False, directory=directory)
        return _RecipientMembership(user_info, roles, directory=directory)

    def recipient_matcher(
        self, user_info: Optional[UserInfo],
    ) -> Callable[[Optional[str], Optional[str]], bool]:
        """``user_is_recipient`` for one user and many recipients, loading the
        roles once (e.g. the targets of a require_all approval, #1119)."""
        if not user_info:
            return lambda recipient, recipient_role_id: False
        return self._membership(user_info, "the recipient check").is_recipient

    def user_is_recipient(
        self, recipient: Optional[str], recipient_role_id: Optional[str], user_info: UserInfo,
    ) -> bool:
        """Whether the user is this recipient: the user, a member of the group,
        or a member of the role (by id, or by name for legacy recipients),
        through the role's groups or its assigned users.

        As ``can_user_access_notification`` without its admin and broadcast
        fallbacks: an admin is a recipient only of the Admin role, or of a role
        nobody is assigned to. Used to tell which approver a decision is for
        (#1119).
        """
        return self.recipient_matcher(user_info)(recipient, recipient_role_id)

    async def create_user_notification(
        self,
        db: Session,
        user_id: Optional[str] = None, # Add user_id (recipient or broadcast)
        title: str = "Notification",
        subtitle: Optional[str] = None,
        description: Optional[str] = None,
        link: Optional[str] = None,
        type: NotificationType = NotificationType.INFO,
        action_type: Optional[str] = None,
        action_payload: Optional[Dict] = None,
        can_delete: bool = True
    ) -> Notification:
        """Creates and saves a new notification using keyword arguments.

        NOTE: renamed from create_notification. The object-based
        create_notification(notification, db) defined later in this class
        shadowed this method, so every kwargs-style call raised
        TypeError (unexpected keyword argument 'user_id') and the
        notification was silently lost.
        """
        try:
            now = utc_now()
            notification_id = str(uuid.uuid4())
            
            # Construct the Notification Pydantic model internally
            notification_data = Notification(
                id=notification_id,
                recipient=user_id, # Use user_id as recipient (None for broadcast)
                title=title,
                subtitle=subtitle,
                description=description,
                link=link,
                type=type,
                action_type=action_type,
                action_payload=action_payload,
                can_delete=can_delete,
                created_at=now,
                read=False
            )

            logger.debug(f"Creating notification: {notification_data.dict()}")
            created_db_obj = self._repo.create(db=db, obj_in=notification_data)
            return Notification.from_orm(created_db_obj)
        except Exception as e:
             logger.error(f"Error creating notification in DB: {e}", exc_info=True)
             raise # Re-raise to be handled by the caller/route

    def delete_notification(
        self,
        db: Session,
        notification_id: str,
        *,
        is_admin: bool = False,
    ) -> bool:
        """Delete a notification by ID using the repository.

        Enforces ``can_delete`` server-side. The flag was previously honoured
        by the frontend alone, so a direct API call could dismiss a
        notification that exists specifically to force a response.

        Admins may override, matching ``get_notifications``, which reports
        ``can_delete=True`` on every notification an admin can see. Without the
        override an admin's UI would offer a delete button that always fails,
        and orphaned notifications from dead workflows would be undeletable.

        Args:
            db: Database session
            notification_id: ID of the notification to delete
            is_admin: Whether the caller is an Ontos admin (decided by the route)

        Returns:
            True if the notification was deleted

        Raises:
            NotificationNotFoundError: No notification with that ID
            NotificationNotDeletableError: ``can_delete`` is False and the
                caller is not an admin
        """
        try:
            db_obj = self._repo.get(db=db, id=notification_id)
            if not db_obj:
                raise NotificationNotFoundError(f"Notification {notification_id} not found")

            if not db_obj.can_delete and not is_admin:
                raise NotificationNotDeletableError(
                    "This notification requires a response and cannot be dismissed.",
                    notification_id=notification_id,
                )

            if not db_obj.can_delete:
                logger.info(
                    f"Admin override: deleting non-deletable notification {notification_id}"
                )

            deleted_obj = self._repo.remove(db=db, id=notification_id)
            return deleted_obj is not None
        except (NotificationNotFoundError, NotificationNotDeletableError):
            raise
        except Exception as e:
             logger.error(f"Error deleting notification {notification_id}: {e}", exc_info=True)
             raise

    def mark_notification_read(self, db: Session, notification_id: str) -> Optional[Notification]:
        """Mark a notification as read using the repository."""
        try:
            db_obj = self._repo.get(db=db, id=notification_id)
            if not db_obj:
                return None

            if db_obj.read: # Already read
                return Notification.from_orm(db_obj)

            # Update using the repository's update method
            updated_db_obj = self._repo.update(db=db, db_obj=db_obj, obj_in={"read": True})
            db.commit() # Commit the change to the database
            db.refresh(updated_db_obj) # Refresh to get the committed state
            return Notification.from_orm(updated_db_obj)
        except Exception as e:
            logger.error(f"Error marking notification {notification_id} as read: {e}", exc_info=True)
            db.rollback()
            raise

    def has_unhandled_actionable_notification(self, db: Session, action_type: str, action_payload: Dict) -> bool:
        """Return True if a notification not decided yet already matches this action
        type/payload.

        Used to deduplicate user-triggered requests (e.g. asking an admin to enable a
        background job) so repeated clicks don't flood the admin notification bell.
        Matching mirrors handle_actionable_notification: the provided payload must be a
        subset of the stored payload. Decided means the ``handled`` (or ``completed``)
        marker, as in the list: a request only opened in the bell (read) is still pending,
        so it still deduplicates (#1527 review).
        """
        try:
            for notification_db in self._repo.get_by_action_type(db, action_type):
                payload_db = {}
                if notification_db.action_payload:
                    try:
                        payload_db = json.loads(notification_db.action_payload)
                    except json.JSONDecodeError:
                        logger.warning("Could not parse action_payload for notification %s", notification_db.id)
                        continue
                if not isinstance(payload_db, dict):
                    continue
                if payload_db.get('handled') is True or payload_db.get('completed') is True:
                    continue

                if all(item in payload_db.items() for item in action_payload.items()):
                    return True

            return False
        except Exception as e:
            logger.error("Error checking for existing actionable notification: %s", e, exc_info=True)
            # Fail open: a duplicate notification is preferable to silently dropping a request.
            return False

    def handle_actionable_notification(
        self, db: Session, action_type: str, action_payload: Dict,
    ) -> bool:
        """Finds notifications by action type/payload and marks them handled (read, and the
        ``handled`` marker in the payload)."""
        logger.debug(f"Attempting to handle notification: type={action_type}, payload={action_payload}")
        try:
            # Every row of the type, not capped: an old pending request must be handled (#1526)
            all_notifications = self._repo.get_by_action_type(db, action_type)

            found_and_handled = False
            for notification_db in all_notifications:
                 # Convert payload string from DB back to dict for comparison
                 payload_db = {}
                 if notification_db.action_payload:
                     try:
                         payload_db = json.loads(notification_db.action_payload)
                     except json.JSONDecodeError:
                         logger.warning(f"Could not parse action_payload for notification {notification_db.id}")
                         continue

                 # Check for match
                 if (payload_db is not None and
                     # Check if provided payload is subset of DB payload
                     all(item in payload_db.items() for item in action_payload.items())):
                    
                    # Decided: read, and the handled marker the decision paths share (#1526).
                    # The marker records the decision; read alone may only mean opened.
                    if not notification_db.read or payload_db.get('handled') is not True:
                        self._repo.update(db=db, db_obj=notification_db, obj_in={
                            "read": True,
                            "action_payload": {**payload_db, "handled": True},
                        })
                        logger.info(
                            "Marked actionable notification as handled: ID=%s, Type=%s",
                            notification_db.id, action_type,
                        )
                    else:
                        logger.info(
                            "Actionable notification already handled: ID=%s, Type=%s",
                            notification_db.id, action_type,
                        )
                    found_and_handled = True
                    # Optional: break if only one notification should match
                    # break
            
            if not found_and_handled:
                logger.warning(f"Could not find actionable notification to handle: type={action_type}, payload={action_payload}")
            
            db.commit() # Commit the changes made (marking as read)
            return found_and_handled
            
        except Exception as e:
             logger.error(f"Error handling actionable notification: {e}", exc_info=True)
             db.rollback() # Rollback on error
             return False

    def update_notification(self, db: Session, notification_id: str, *,
                            title: Optional[str] = None,
                            subtitle: Optional[str] = None,
                            description: Optional[str] = None,
                            link: Optional[str] = None,
                            type: Optional[NotificationType] = None,
                            action_type: Optional[str] = None,
                            action_payload: Optional[Dict] = None,
                            read: Optional[bool] = None,
                            can_delete: Optional[bool] = None) -> Optional[Notification]:
        """Update fields on an existing notification and return the updated API model."""
        try:
            db_obj = self._repo.get(db=db, id=notification_id)
            if not db_obj:
                return None

            update_data: Dict = {}
            if title is not None:
                update_data['title'] = title
            if subtitle is not None:
                update_data['subtitle'] = subtitle
            if description is not None:
                update_data['description'] = description
            if link is not None:
                update_data['link'] = link
            if type is not None:
                update_data['type'] = type
            if action_type is not None:
                update_data['action_type'] = action_type
            if action_payload is not None:
                update_data['action_payload'] = action_payload
            if read is not None:
                update_data['read'] = read
            if can_delete is not None:
                update_data['can_delete'] = can_delete

            updated = self._repo.update(db=db, db_obj=db_obj, obj_in=update_data)
            return Notification.from_orm(updated)
        except Exception as e:
            logger.error(f"Error updating notification {notification_id}: {e}", exc_info=True)
            db.rollback()
            return None

    def create_notification(self, notification: Notification, db: Session) -> Notification:
        """Create a notification from a Notification object."""
        try:
            logger.debug(f"Creating notification: {notification.model_dump()}")
            created_db_obj = self._repo.create(db=db, obj_in=notification)
            return Notification.model_validate(created_db_obj)
        except Exception as e:
            logger.error(f"Error creating notification in DB: {e}", exc_info=True)
            db.rollback()
            raise

    def update_notification(self, notification_id: str, update: 'NotificationUpdate', db: Session) -> Optional[Notification]:
        """Update a notification using a NotificationUpdate object."""
        try:
            from src.models.notifications import NotificationUpdate
            
            db_obj = self._repo.get(db=db, id=notification_id)
            if not db_obj:
                return None

            # Convert update model to dictionary, excluding None values
            update_data = {k: v for k, v in update.model_dump(exclude_none=True).items()}
            
            if update_data:
                updated = self._repo.update(db=db, db_obj=db_obj, obj_in=update_data)
                return Notification.model_validate(updated)
            
            return Notification.model_validate(db_obj)
            
        except Exception as e:
            logger.error(f"Error updating notification {notification_id}: {e}", exc_info=True)
            db.rollback()
            return None

    def create_delivery_notification(
        self,
        db: Session,
        *,
        change_type: str,
        entity_type: str,
        entity_id: str,
        data: Dict[str, Any],
        source_user: Optional[str] = None,
        recipient_role: str = "Admin",
    ) -> Optional[Notification]:
        """Create a notification for manual delivery mode.
        
        This creates an actionable notification for admins to manually
        apply governance changes in external systems.
        
        Args:
            db: Database session
            change_type: Type of change (grant, revoke, etc.)
            entity_type: Type of entity being changed
            entity_id: ID of the entity
            data: Change details
            source_user: User who triggered the change
            recipient_role: Role that should receive the notification
            
        Returns:
            Created Notification or None on failure
        """
        try:
            # Build title based on change type
            title_map = {
                'grant': f"Grant Access: {entity_type}",
                'revoke': f"Revoke Access: {entity_type}",
                'tag_assign': f"Assign Tag: {entity_type}",
                'tag_remove': f"Remove Tag: {entity_type}",
                'contract_update': "Update Data Contract",
                'product_update': "Update Data Product",
                'dataset_update': "Update Dataset",
                'role_update': "Update Role Permissions",
                'policy_release': "Apply Access Policy Release",
            }
            title = title_map.get(change_type, f"Action Required: {change_type}")
            
            # Build description based on change type
            description_parts = [f"Manual action required for {entity_type} (ID: {entity_id})."]
            
            if change_type == 'grant':
                principal = data.get('principal', 'Unknown')
                privileges = data.get('privileges', [])
                target = data.get('target', entity_id)
                description_parts.append(f"Grant {', '.join(privileges) if privileges else 'access'} to {principal} on {target}")
            elif change_type == 'revoke':
                principal = data.get('principal', 'Unknown')
                target = data.get('target', entity_id)
                description_parts.append(f"Revoke access from {principal} on {target}")
            elif change_type == 'policy_release':
                if data.get('summary'):
                    description_parts.append(data['summary'])
                statements = data.get('sql') or []
                if statements:
                    description_parts.append("Run in a SQL warehouse, then mark the release as applied in Ontos:")
                    description_parts.extend(statements)
            else:
                description_parts.append(f"Change type: {change_type}")
            
            if source_user:
                description_parts.append(f"\nRequested by: {source_user}")
            
            description = "\n".join(description_parts)
            
            # Create the notification
            notification = Notification(
                id=str(uuid.uuid4()),
                type=NotificationType.ACTION_REQUIRED,
                title=title,
                description=description,
                recipient=recipient_role,
                action_type="delivery_manual",
                action_payload={
                    "change_type": change_type,
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "data": data,
                },
                created_at=utc_now(),
                read=False,
                can_delete=True,
            )
            
            # Savepoint + flush: the caller (DeliveryService) owns the transaction, so a
            # failure here must not commit or roll back the caller's pending work.
            with db.begin_nested():
                created = self._repo.create(db=db, obj_in=notification)
            return Notification.model_validate(created)
            
        except Exception as e:
            logger.error(f"Error creating delivery notification: {e}", exc_info=True)
            return None

    def complete_delivery_notification(
        self,
        db: Session,
        notification_id: str,
        completed_by: str,
        notes: Optional[str] = None,
    ) -> Optional[Notification]:
        """Mark a delivery notification as completed.
        
        This updates the notification to indicate the manual action
        has been performed by an admin.
        
        Args:
            db: Database session
            notification_id: ID of the notification to complete
            completed_by: User who completed the action
            notes: Optional notes about the completion
            
        Returns:
            Updated Notification or None on failure
        """
        try:
            db_obj = self._repo.get(db=db, id=notification_id)
            if not db_obj or db_obj.action_type != 'delivery_manual':
                # Only a manual delivery task is completed here: never an approval
                # request or another kind of notification (which would then count
                # as read and decided)
                raise NotificationNotFoundError(f"Notification {notification_id} not found")
            
            # Update the notification
            update_data = {
                'read': True,
                'updated_at': utc_now(),
            }
            
            # Update action_payload with completion details
            existing_payload = {}
            if db_obj.action_payload:
                try:
                    existing_payload = json.loads(db_obj.action_payload) if isinstance(db_obj.action_payload, str) else db_obj.action_payload
                except json.JSONDecodeError:
                    existing_payload = {}
            
            existing_payload['completed'] = True
            existing_payload['completed_by'] = completed_by
            existing_payload['completed_at'] = utc_now().isoformat()
            if notes:
                existing_payload['completion_notes'] = notes
            
            update_data['action_payload'] = existing_payload
            
            updated = self._repo.update(db=db, db_obj=db_obj, obj_in=update_data)
            db.commit()
            
            logger.info(f"Delivery notification {notification_id} completed by {completed_by}")
            return Notification.model_validate(updated)
            
        except NotificationNotFoundError:
            raise
        except Exception as e:
            logger.error(f"Error completing delivery notification: {e}", exc_info=True)
            db.rollback()
            return None

    def get_pending_delivery_notifications(
        self,
        db: Session,
        change_type: Optional[str] = None,
    ) -> List[Notification]:
        """Get all pending (unread) delivery notifications.
        
        Args:
            db: Database session
            change_type: Optional filter by change type
            
        Returns:
            List of pending delivery notifications
        """
        try:
            all_notifications = self._repo.get_by_action_type(
                db, "delivery_manual", unread_only=True,
            )

            pending = []
            for db_obj in all_notifications:
                # Parse action_payload to check change_type filter
                if change_type:
                    payload = {}
                    if db_obj.action_payload:
                        try:
                            payload = json.loads(db_obj.action_payload) if isinstance(db_obj.action_payload, str) else db_obj.action_payload
                        except json.JSONDecodeError:
                            continue
                    if payload.get('change_type') != change_type:
                        continue
                
                try:
                    pending.append(Notification.model_validate(db_obj))
                except Exception:
                    continue
            
            return pending
            
        except Exception as e:
            logger.error(f"Error getting pending delivery notifications: {e}", exc_info=True)
            return []

