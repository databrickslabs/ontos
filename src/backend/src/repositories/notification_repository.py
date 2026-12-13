from dataclasses import dataclass
from sqlalchemy.orm import Session
from typing import Any, Dict, FrozenSet, Union, Optional, List
import json # For handling JSON strings
from sqlalchemy import and_, func, not_, or_, true

from src.common.repository import CRUDBase
from src.db_models.notifications import NotificationDb # SQLAlchemy model
from src.models.notifications import Notification as NotificationApi, NotificationType # API model and NotificationType enum
from src.common.logging import get_logger

logger = get_logger(__name__)

# Use NotificationApi for create/update types for simplicity
NotificationCreate = NotificationApi
NotificationUpdate = Union[NotificationApi, Dict[str, Any]]


@dataclass(frozen=True)
class RecipientKeys:
    """What one user can match in a notification's recipient fields, for the SQL prefilter.

    The prefilter selects a superset of the rows the user can see; NotificationsManager
    still decides each row, so an extra row is harmless and a missing one is the bug (#1526).
    """
    identities: FrozenSet[str] = frozenset()      # the user's email and username, lower-cased
    names: FrozenSet[str] = frozenset()           # groups and legacy role names the user is in
    groups: FrozenSet[str] = frozenset()          # group names (bare and ``group:``), lower-cased
    role_ids: FrozenSet[str] = frozenset()        # app role ids the user is a member of
    known_role_ids: FrozenSet[str] = frozenset()  # every app role id that exists


def _no_recipient():
    return or_(NotificationDb.recipient.is_(None), NotificationDb.recipient == '')


def _is_actionable():
    """An approval, request or delivery: ``action_required`` with an action type. An action
    type alone is not enough: informational rows carry one too (``agreement_completed``)."""
    return and_(
        NotificationDb.type == NotificationType.ACTION_REQUIRED.value,
        NotificationDb.action_type.isnot(None), NotificationDb.action_type != '',
    )


# The JSON whitespace characters, also what the recipient match strips (Python's strip() in
# NotificationsManager strips them too; it also strips \v, \f and Unicode spaces, which no
# recipient written by the app carries)
WHITESPACE = (' ', '\t', '\n', '\r')


def _without_json_whitespace(column):
    """``column`` without the four JSON whitespace characters. Outside strings they are only
    formatting, and a quote inside a string is escaped, so ``"handled":true`` in the result is
    that key with that value, whatever the spacing. ``replace`` works on SQLite and Postgres
    alike and, unlike a JSON cast, does not fail the query on a payload that is not JSON."""
    for char in WHITESPACE:
        column = func.replace(column, char, '')
    return column


def without_whitespace(value: str) -> str:
    """The Python side of ``_without_json_whitespace``, for the values a column is compared to."""
    for char in WHITESPACE:
        value = value.replace(char, '')
    return value


def _is_decided():
    """Decided: the ``handled`` marker that approval and request decisions write into
    ``action_payload``, or a delivery's ``completed`` marker, with any JSON spacing.

    ``read`` alone does not decide: the bell sets it on click, so a request that was only
    opened stays pending. Older builds recorded a decided request only as read; migration
    ``s3_notif_read_requests_handled`` gave those rows the ``handled`` marker at the
    upgrade (#1527 review).
    """
    payload = _without_json_whitespace(func.coalesce(NotificationDb.action_payload, ''))
    return or_(payload.contains('"handled":true'), payload.contains('"completed":true'))


def _is_pending_actionable():
    """Actionable and not decided yet: never capped, so it stays in My actions and the bell."""
    return and_(_is_actionable(), not_(_is_decided()))


def _is_decided_approval():
    """A workflow approval whose decision is recorded (``handled``)."""
    return and_(NotificationDb.action_type == 'workflow_approval', _is_decided())


def _like_escaped(value: str) -> str:
    """``value`` as a literal in a LIKE pattern (escape character ``\\``)."""
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def _addressed_to(keys: Optional[RecipientKeys]):
    """Rows that may be addressed to the user: the user, a group or role they are in, or a
    broadcast. ``keys=None`` selects the rows with no recipient (no user to match)."""
    if keys is None:
        return _no_recipient()
    clauses = []
    if keys.identities:
        # Every space, tab and line break removed on both sides: a superset of the manager's
        # strip(), which removes them at the ends only
        identities = sorted({without_whitespace(identity) for identity in keys.identities})
        clauses.append(
            func.lower(_without_json_whitespace(NotificationDb.recipient)).in_(identities)
        )
    if keys.names:
        clauses.append(NotificationDb.recipient.in_(sorted(keys.names)))
    if keys.groups:
        # Group recipients are matched ignoring case and surrounding spaces
        groups = sorted({without_whitespace(group) for group in keys.groups})
        recipient = func.lower(_without_json_whitespace(NotificationDb.recipient))
        clauses.append(recipient.in_(groups))
        # A row stored with the group's ids (``group:<name>;id=..``, #1789) for a group
        # named by its name: the row check decides (the id first), the prefilter only
        # must not drop it, whatever its age
        for group in groups:
            if group.startswith('group:') and ';id=' not in group:
                clauses.append(recipient.like(f'{_like_escaped(group)};id=%', escape='\\'))
    if keys.role_ids:
        clauses.append(NotificationDb.recipient_role_id.in_(sorted(keys.role_ids)))
    # Broadcast: no recipient and no app role it names (a role that no longer exists included)
    if keys.known_role_ids:
        unknown_role = or_(
            NotificationDb.recipient_role_id.is_(None),
            NotificationDb.recipient_role_id == '',
            NotificationDb.recipient_role_id.notin_(sorted(keys.known_role_ids)),
        )
    else:
        unknown_role = true()
    clauses.append(and_(_no_recipient(), unknown_role))
    return or_(*clauses)

class NotificationRepository(CRUDBase[NotificationDb, NotificationCreate, NotificationUpdate]):
    """Repository for Notification CRUD operations.

    Note: JSON field deserialization (action_payload, data, target_roles) is handled
    by Pydantic field_validator decorators in the Notification model when converting
    DB objects to API models via model_validate(). The repository keeps JSON fields
    as strings in the database to avoid mutating tracked ORM objects.
    """

    def get(self, db: Session, id: Any) -> Optional[NotificationDb]:
        """Get notification by ID. Pydantic validators handle JSON deserialization."""
        return super().get(db, id)

    def get_multi(self, db: Session, *, skip: int = 0, limit: int = 100) -> List[NotificationDb]:
        """Get multiple notifications. Pydantic validators handle JSON deserialization."""
        return super().get_multi(db, skip=skip, limit=limit)

    def get_addressed_to(
        self, db: Session, *, keys: Optional[RecipientKeys], history_limit: int,
    ) -> List[NotificationDb]:
        """Rows that may be addressed to one user: the pending ones, then the history.

        Every pending actionable row (``action_required``, not decided yet) is returned, so an
        approval or request never drops out of My actions or the bell. The other rows are
        capped at the newest ``history_limit``; decided approvals are not in that history at
        all (the bell drops them, #1733), so they can't use up its cap. Each part is newest
        first (``id`` breaks a tie); the split only serves the cap: the manager orders the
        whole list newest first, and no client relies on pending rows coming first (My
        actions selects them by type, the bell lists by date). ``keys=None``: the rows with
        no recipient.
        """
        visible = _addressed_to(keys)
        newest_first = (NotificationDb.created_at.desc(), NotificationDb.id.desc())
        pending = db.query(NotificationDb).filter(
            visible, _is_pending_actionable(),
        ).order_by(*newest_first).all()
        history = db.query(NotificationDb).filter(
            visible, not_(_is_pending_actionable()), not_(_is_decided_approval()),
        ).order_by(*newest_first).limit(history_limit).all()
        return pending + history

    def group_recipient_names(self, db: Session, *, history_limit: int) -> List[str]:
        """The groups the bell's rows may be addressed to (``group:<name>``), each once.

        The bell asks the workspace whether the user is in them (#1789): the token's
        groups name only the user's direct groups. Only the groups of rows the bell can
        list: every pending actionable row, and the newest ``history_limit`` of the
        group-addressed rest, so the history doesn't grow the lookups (or the scan).
        """
        is_group = func.lower(NotificationDb.recipient).like('group:%')
        pending = db.query(NotificationDb.recipient).filter(
            is_group, _is_pending_actionable(),
        ).distinct().all()
        recent = db.query(NotificationDb.recipient).filter(
            is_group, not_(_is_pending_actionable()), not_(_is_decided_approval()),
        ).order_by(NotificationDb.created_at.desc()).limit(history_limit).all()
        names = {
            row[0][len('group:'):].strip() for row in [*pending, *recent]
            if row[0] and row[0][len('group:'):].strip()
        }
        return sorted(names, key=str.lower)

    def pending_approvals_not_marked(self, db: Session, marker: str) -> List[NotificationDb]:
        """The pending ``workflow_approval`` rows whose payload has no ``marker`` key yet.

        One query, whatever the number of executions (the overdue reminders, #1119).
        """
        payload = _without_json_whitespace(func.coalesce(NotificationDb.action_payload, ''))
        return db.query(NotificationDb).filter(
            NotificationDb.action_type == 'workflow_approval',
            _is_pending_actionable(),
            not_(payload.contains(f'"{marker}":')),
        ).all()

    def get_by_action_type(
        self, db: Session, action_type: str, *, unread_only: bool = False,
    ) -> List[NotificationDb]:
        """Every row of one action type, newest first, optionally only the unread ones.

        Not capped: a pending request or delivery must be found whatever its age.
        """
        query = db.query(NotificationDb).filter(NotificationDb.action_type == action_type)
        if unread_only:
            query = query.filter(NotificationDb.read == False)  # noqa: E712
        return query.order_by(NotificationDb.created_at.desc(), NotificationDb.id.desc()).all()

    # Override create and update to handle potential JSON string conversion for payload
    # and explicit Enum -> String conversion for the 'type' field.
    def create(self, db: Session, *, obj_in: NotificationCreate) -> NotificationDb:
        logger.debug(f"Creating Notification (DB layer)")
        obj_in_data = obj_in.model_dump(exclude_unset=True) 

        # Convert dict/list fields to JSON strings if present
        if 'action_payload' in obj_in_data and isinstance(obj_in_data['action_payload'], dict):
            obj_in_data['action_payload'] = json.dumps(obj_in_data['action_payload'])

        if 'data' in obj_in_data and isinstance(obj_in_data['data'], dict):
            obj_in_data['data'] = json.dumps(obj_in_data['data'])

        if 'target_roles' in obj_in_data and isinstance(obj_in_data['target_roles'], list):
            obj_in_data['target_roles'] = json.dumps(obj_in_data['target_roles'])

        # Explicitly convert Enum to its string value
        if 'type' in obj_in_data and isinstance(obj_in_data['type'], NotificationType):
            obj_in_data['type'] = obj_in_data['type'].value
            
        # Ensure 'read' field has a boolean value
        if 'read' not in obj_in_data:
            obj_in_data['read'] = False 
        elif obj_in_data['read'] is None: 
            obj_in_data['read'] = False
            
        db_obj = self.model(**obj_in_data)
        db.add(db_obj)
        # --- Flush and Refresh ---
        db.flush()  # Send pending changes to DB (assigns defaults like 'read')
        db.refresh(db_obj) # Update the db_obj instance with DB state
        # Return db_obj without deserializing to avoid mutating tracked ORM object
        # Pydantic validators will handle JSON deserialization when model_validate() is called
        return db_obj

    def update(self, db: Session, *, db_obj: NotificationDb, obj_in: NotificationUpdate) -> NotificationDb:
        logger.debug(f"Updating Notification (DB layer) with id: {db_obj.id}")
        if isinstance(obj_in, dict):
            update_data = obj_in
        else:
            update_data = obj_in.model_dump(exclude_unset=True) 

        # Convert dict/list fields to JSON strings if present in update data
        if 'action_payload' in update_data and isinstance(update_data['action_payload'], dict):
            update_data['action_payload'] = json.dumps(update_data['action_payload'])

        if 'data' in update_data and isinstance(update_data['data'], dict):
            update_data['data'] = json.dumps(update_data['data'])

        if 'target_roles' in update_data and isinstance(update_data['target_roles'], list):
            update_data['target_roles'] = json.dumps(update_data['target_roles'])

        # Explicitly convert Enum to its string value
        if 'type' in update_data and isinstance(update_data['type'], NotificationType):
            update_data['type'] = update_data['type'].value
            
        # --- Ensure 'read' field is boolean if provided in update --- 
        if 'read' in update_data and update_data['read'] is None:
             # If an update explicitly tries to set read to None, either raise error or force False
             logger.warning(f"Attempted to set 'read' to None during update for Notification {db_obj.id}. Setting to False instead.")
             update_data['read'] = False 
             # Alternatively: raise ValueError("'read' field cannot be set to None")

        return super().update(db, db_obj=db_obj, obj_in=update_data)
    
    def is_empty(self, db: Session) -> bool:
        """Checks if the notifications table is empty."""
        return db.query(self.model).first() is None

# Create a singleton instance for the manager to use
notification_repo = NotificationRepository(NotificationDb) 