from typing import List, Optional
from uuid import UUID
from datetime import datetime, timezone

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from src.repositories.business_owners_repository import business_owner_repo
from src.repositories.business_roles_repository import business_role_repo
from src.models.business_owners import (
    BusinessOwnerCreate, BusinessOwnerUpdate, BusinessOwnerRead,
    BusinessOwnerRemove, BusinessOwnerHistory, OwnerPrincipalType,
)
from src.db_models.business_owners import BusinessOwnerDb
from src.common.api_errors import CodedValueError
from src.common.errors import ConflictError, NotFoundError
from src.common.owner_groups import find_group
from src.common.logging import get_logger
from src.models.business_roles import BusinessRoleStatus
from src.repositories.entity_owners_repository import is_owner_business_role

logger = get_logger(__name__)


class BusinessRoleInactiveError(CodedValueError):
    """An owner assignment with a business role that isn't active (e.g. deprecated)."""

    code = 'business_role_inactive'


class OwnerPrincipalChangeError(CodedValueError):
    """An owner's principal (a user or a group) can't be changed: assign the other one."""

    code = 'owner_principal_change'


class OwnerEmailRequiredError(CodedValueError):
    """A user owner can't lose its email: an owner without one reaches nobody."""

    code = 'owner_email_required'


class OwnerGroupNameFixedError(CodedValueError):
    """A group owner's display name is the workspace group's (params ``group``)."""

    code = 'owner_group_name_fixed'


def _check_role_active(db_role) -> None:
    """Refuse a role that isn't active (``BusinessRoleInactiveError``, params ``role``)."""
    if db_role.status != BusinessRoleStatus.ACTIVE.value:
        raise BusinessRoleInactiveError(
            f"Business role '{db_role.name}' is {db_role.status}: only an active role "
            "can be assigned.",
            role=db_role.name,
        )


class BusinessOwnersManager:
    def __init__(self):
        self._owner_repo = business_owner_repo
        self._role_repo = business_role_repo
        logger.debug("BusinessOwnersManager initialized.")

    def _to_read(self, db_owner: BusinessOwnerDb) -> BusinessOwnerRead:
        read = BusinessOwnerRead.model_validate(db_owner)
        if db_owner.role:
            read.role_name = db_owner.role.name
            read.is_owner_role = is_owner_business_role(db_owner.role.name)
        return read

    # --- Owner CRUD ---

    def assign_owner(self, db: Session, *, owner_in: BusinessOwnerCreate, current_user_id: str) -> BusinessOwnerRead:
        """Assigns an owner to an object with a specific role.

        A group owner is stored by the workspace id of the group, looked up here from its
        display name (``find_group``, fail closed); its members are the owners.

        Raises:
            NotFoundError: The role doesn't exist
            BusinessRoleInactiveError: The role isn't active (e.g. deprecated)
            ConflictError: The user (or group) already holds the role on the object
            OwnerGroupError: The group can't be identified in the workspace (coded)
        """
        # Validate role exists and is active
        db_role = self._role_repo.get(db, owner_in.role_id)
        if not db_role:
            raise NotFoundError(f"Business role '{owner_in.role_id}' not found.")
        _check_role_active(db_role)

        if owner_in.principal_type == OwnerPrincipalType.GROUP:
            group_id, group_name = find_group(owner_in.group_name or '')
            principal = {
                "principal_type": OwnerPrincipalType.GROUP.value, "user_email": None,
                "group_id": group_id, "user_name": group_name,
            }
            existing = self._owner_repo.find_existing_active_group(
                db,
                object_type=owner_in.object_type,
                object_id=owner_in.object_id,
                group_id=group_id,
                role_id=owner_in.role_id,
            )
            who = f"Group '{group_name}'"
            assignee = f"group '{group_name}'"
        else:
            principal = {
                "principal_type": OwnerPrincipalType.USER.value,
                "user_email": owner_in.user_email, "group_id": None,
                "user_name": owner_in.user_name,
            }
            existing = self._owner_repo.find_existing_active(
                db,
                object_type=owner_in.object_type,
                object_id=owner_in.object_id,
                user_email=owner_in.user_email,
                role_id=owner_in.role_id,
            )
            who = f"User '{owner_in.user_email}'"
            assignee = f"'{owner_in.user_email}'"

        # Check for duplicate active assignment
        if existing:
            raise ConflictError(
                f"{who} is already assigned as '{db_role.name}' "
                f"for {owner_in.object_type}:{owner_in.object_id}."
            )

        data = owner_in.model_dump(
            exclude={"group_name", "principal_type", "user_email", "user_name"},
        )
        data.update(principal)
        data["created_by"] = current_user_id
        db_owner = BusinessOwnerDb(**data)

        try:
            db.add(db_owner)
            db.flush()
            db.refresh(db_owner)
            # Reload with role
            db_owner = self._owner_repo.get_with_role(db, db_owner.id)
            logger.info(
                "Assigned %s as '%s' for %s:%s",
                assignee, db_role.name, owner_in.object_type, owner_in.object_id,
            )
            return self._to_read(db_owner)
        except IntegrityError as e:
            db.rollback()
            logger.error(f"Integrity error assigning owner: {e}")
            raise

    def remove_owner(
        self, db: Session, *, owner_id: UUID, removal: BusinessOwnerRemove, current_user_id: str
    ) -> BusinessOwnerRead:
        """Deactivates an owner assignment (soft delete with history)."""
        db_owner = self._owner_repo.get_with_role(db, owner_id)
        if not db_owner:
            raise NotFoundError(f"Owner assignment '{owner_id}' not found.")

        if not db_owner.is_active:
            raise ConflictError(f"Owner assignment '{owner_id}' is already inactive.")

        db_owner.is_active = False
        db_owner.removed_at = datetime.now(timezone.utc)
        db_owner.removal_reason = removal.removal_reason

        db.flush()
        db.refresh(db_owner)
        logger.info(f"Deactivated owner assignment {owner_id}")
        return self._to_read(db_owner)

    def update_owner(
        self, db: Session, *, owner_id: UUID, owner_in: BusinessOwnerUpdate, current_user_id: str
    ) -> BusinessOwnerRead:
        """Updates an existing owner assignment.

        An update that amounts to a new assignment needs an active role, as on assign:
        a new role, another user, or bringing a removed assignment back. Other edits
        (e.g. the display name, or resending the current role) of an assignment whose
        role was deprecated meanwhile are accepted.

        Raises:
            NotFoundError: The assignment or the role doesn't exist
            BusinessRoleInactiveError: The update assigns a role that isn't active
            OwnerPrincipalChangeError: An email for a group owner
            OwnerEmailRequiredError: No email (null or blank) for a user owner
            OwnerGroupNameFixedError: Another display name for a group owner
            ConflictError: The group already holds the new role, or the role it is
                given back, on the object
        """
        db_owner = self._owner_repo.get_with_role(db, owner_id)
        if not db_owner:
            raise NotFoundError(f"Owner assignment '{owner_id}' not found.")

        # A group owner has no user email, and a user owner has no group: the owner
        # is removed and the other one assigned instead (#1795)
        is_group = db_owner.principal_type == OwnerPrincipalType.GROUP.value
        if is_group and owner_in.user_email is not None:
            raise OwnerPrincipalChangeError(
                "A group owner can't be changed to a user: remove it and assign the user.",
            )
        if (not is_group and "user_email" in owner_in.model_fields_set
                and not (owner_in.user_email or "").strip()):
            raise OwnerEmailRequiredError(
                "A user owner needs an email: remove the owner instead.",
            )
        # The name shown for a group is the workspace group's, read when it was assigned
        if is_group and owner_in.user_name is not None and owner_in.user_name != db_owner.user_name:
            raise OwnerGroupNameFixedError(
                f"The name of group owner '{db_owner.user_name}' is the workspace group's.",
                group=db_owner.user_name,
            )

        db_role = db_owner.role
        if owner_in.role_id:
            db_role = self._role_repo.get(db, owner_in.role_id)
            if not db_role:
                raise NotFoundError(f"Business role '{owner_in.role_id}' not found.")
        new_role = bool(owner_in.role_id) and str(owner_in.role_id) != str(db_owner.role_id)
        new_user = owner_in.user_email is not None and owner_in.user_email != db_owner.user_email
        reactivated = owner_in.is_active is True and not db_owner.is_active
        if db_role is not None and (new_role or new_user or reactivated):
            _check_role_active(db_role)
        # A group holds a role on an object once, as on assign
        if is_group and (new_role or reactivated) and db_role is not None:
            other = self._owner_repo.find_existing_active_group(
                db, object_type=db_owner.object_type, object_id=db_owner.object_id,
                group_id=db_owner.group_id, role_id=db_role.id,
            )
            if other is not None and other.id != db_owner.id:
                raise ConflictError(
                    f"Group '{db_owner.user_name}' is already assigned as '{db_role.name}' "
                    f"for {db_owner.object_type}:{db_owner.object_id}."
                )

        update_data = owner_in.model_dump(exclude_unset=True)

        # If setting is_active to False, handle as removal
        if update_data.get("is_active") is False and db_owner.is_active:
            db_owner.removed_at = datetime.now(timezone.utc)
            if "removal_reason" in update_data:
                db_owner.removal_reason = update_data.pop("removal_reason")
            update_data.pop("removal_reason", None)

        for field, value in update_data.items():
            if hasattr(db_owner, field):
                setattr(db_owner, field, value)

        db.flush()
        db.refresh(db_owner)
        db_owner = self._owner_repo.get_with_role(db, db_owner.id)
        logger.info(f"Updated owner assignment {owner_id}")
        return self._to_read(db_owner)

    def get_owner(self, db: Session, owner_id: UUID) -> Optional[BusinessOwnerRead]:
        db_owner = self._owner_repo.get_with_role(db, owner_id)
        if not db_owner:
            return None
        return self._to_read(db_owner)

    def get_owners_for_object(
        self, db: Session, *, object_type: str, object_id: str, active_only: bool = True
    ) -> List[BusinessOwnerRead]:
        """Gets all owners for a specific object."""
        db_owners = self._owner_repo.get_for_object(
            db, object_type=object_type, object_id=object_id, active_only=active_only
        )
        return [self._to_read(o) for o in db_owners]

    def get_owner_history(self, db: Session, *, object_type: str, object_id: str) -> BusinessOwnerHistory:
        """Gets the full ownership history (current + previous) for an object."""
        all_owners = self._owner_repo.get_for_object(
            db, object_type=object_type, object_id=object_id, active_only=False
        )
        current = [self._to_read(o) for o in all_owners if o.is_active]
        previous = [self._to_read(o) for o in all_owners if not o.is_active]
        return BusinessOwnerHistory(
            object_type=object_type,
            object_id=object_id,
            current_owners=current,
            previous_owners=previous,
        )

    def get_ownerships_for_user(
        self, db: Session, *, user_email: str, active_only: bool = True
    ) -> List[BusinessOwnerRead]:
        """Gets all ownership assignments for a specific user."""
        db_owners = self._owner_repo.get_by_user(
            db, user_email=user_email, active_only=active_only
        )
        return [self._to_read(o) for o in db_owners]

    def get_all_owners(
        self, db: Session, *, skip: int = 0, limit: Optional[int] = None,
        object_type: Optional[str] = None, role_id: Optional[UUID] = None,
        active_only: bool = True
    ) -> List[BusinessOwnerRead]:
        """Gets all owner assignments with optional filters."""
        db_owners = self._owner_repo.get_multi_filtered(
            db, skip=skip, limit=limit,
            object_type=object_type, role_id=role_id, active_only=active_only,
        )
        return [self._to_read(o) for o in db_owners]


# Singleton instance
business_owners_manager = BusinessOwnersManager()
