from typing import Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from src.repositories.business_roles_repository import business_role_repo
from src.models.business_roles import BusinessRoleCreate, BusinessRoleUpdate, BusinessRoleRead
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.business_owners import BusinessOwnerDb
from src.common.api_errors import CodedValueError
from src.common.errors import ConflictError, NotFoundError
from src.common.logging import get_logger

logger = get_logger(__name__)


class BusinessRoleInUseError(CodedValueError):
    """A business role still referenced by owner assignments or workflow steps."""

    code = 'business_role_in_use'

    def __init__(self, message: str, owner_assignments: int, workflows: List[dict]):
        super().__init__(message, owner_assignments=owner_assignments, workflows=workflows)


class BusinessRolesManager:
    def __init__(self):
        self._repo = business_role_repo
        logger.debug("BusinessRolesManager initialized.")

    def _to_read(self, db_role: BusinessRoleDb) -> BusinessRoleRead:
        return BusinessRoleRead.model_validate(db_role)

    def create_role(self, db: Session, *, role_in: BusinessRoleCreate, current_user_id: str) -> BusinessRoleRead:
        """Creates a new business role."""
        existing = self._repo.get_by_name(db, name=role_in.name)
        if existing:
            raise ConflictError(f"Business role '{role_in.name}' already exists.")

        data = role_in.model_dump()
        data["created_by"] = current_user_id
        db_role = BusinessRoleDb(**data)

        try:
            db.add(db_role)
            db.flush()
            db.refresh(db_role)
            logger.info(f"Created business role '{db_role.name}' (id: {db_role.id})")
            return self._to_read(db_role)
        except IntegrityError as e:
            db.rollback()
            if "unique constraint" in str(e).lower():
                raise ConflictError(f"Business role '{role_in.name}' already exists.")
            raise

    def get_role(self, db: Session, role_id: UUID) -> Optional[BusinessRoleRead]:
        db_role = self._repo.get(db, role_id)
        if not db_role:
            return None
        return self._to_read(db_role)

    def get_all_roles(
        self, db: Session, *, skip: int = 0, limit: Optional[int] = None,
        category: Optional[str] = None, status: Optional[str] = None
    ) -> List[BusinessRoleRead]:
        db_roles = self._repo.get_multi_filtered(db, skip=skip, limit=limit, category=category, status=status)
        return [self._to_read(r) for r in db_roles]

    def update_role(self, db: Session, *, role_id: UUID, role_in: BusinessRoleUpdate, current_user_id: str) -> BusinessRoleRead:
        db_role = self._repo.get(db, role_id)
        if not db_role:
            raise NotFoundError(f"Business role '{role_id}' not found.")

        if role_in.name and role_in.name != db_role.name:
            existing = self._repo.get_by_name(db, name=role_in.name)
            if existing:
                raise ConflictError(f"Business role '{role_in.name}' already exists.")

        update_data = role_in.model_dump(exclude_unset=True)
        try:
            updated = self._repo.update(db=db, db_obj=db_role, obj_in=update_data)
            db.flush()
            db.refresh(updated)
            logger.info(f"Updated business role '{updated.name}' (id: {role_id})")
            return self._to_read(updated)
        except IntegrityError as e:
            db.rollback()
            if "unique constraint" in str(e).lower():
                raise ConflictError("Business role name conflict.")
            raise

    def count_owner_assignments(self, db: Session, *, role_id: UUID) -> dict:
        """Owner assignments that are current (active) and past (inactive or removed), for the rename
        confirmation: a rename changes how history reads too."""
        query = db.query(BusinessOwnerDb).filter(BusinessOwnerDb.role_id == role_id)
        current = query.filter(BusinessOwnerDb.is_active.is_(True)).count()
        return {"current": current, "past": query.filter(BusinessOwnerDb.is_active.is_(False)).count()}

    def get_workflow_usage(self, db: Session, *, role_id: UUID) -> List[dict]:
        """Workflows with a step that references this business role (``business:<id>``).

        Every form a save accepts and the resolvers read counts: any case, blanks
        after the colon (``business_role_refs``). Postgres LIKE is case-sensitive, so
        the query finds the steps that hold the id in any case, and the token is
        checked on those.
        """
        from sqlalchemy import func
        from src.db_models.process_workflows import WorkflowStepDb, ProcessWorkflowDb
        from src.repositories.process_workflows_repository import business_role_refs

        # The references parse to UUIDs: a caller's string id must compare as one too
        role_uuid = role_id if isinstance(role_id, UUID) else UUID(str(role_id))
        rows = (
            db.query(ProcessWorkflowDb.id, ProcessWorkflowDb.name, WorkflowStepDb.config)
            .join(WorkflowStepDb, WorkflowStepDb.workflow_id == ProcessWorkflowDb.id)
            .filter(func.lower(WorkflowStepDb.config).contains(str(role_uuid), autoescape=True))
            .order_by(ProcessWorkflowDb.name, ProcessWorkflowDb.id)
            .all()
        )
        usage: Dict[str, str] = {}
        for row in rows:
            if role_uuid in business_role_refs([row.config]):
                usage.setdefault(str(row.id), row.name)
        return [{"id": wf_id, "name": name} for wf_id, name in usage.items()]

    def get_role_for_update(self, db: Session, *, role_id: UUID) -> Optional[BusinessRoleRead]:
        """The role, its row locked until ``db``'s transaction ends (the update's).

        The update route checks the rename lock against this name; read unlocked, a
        concurrent rename could commit in between and the update write the old name back.
        """
        # FOR NO KEY UPDATE, not _lock_role's FOR UPDATE: it serializes against other
        # updates and the delete, but not against owner assignments, whose foreign key
        # check takes FOR KEY SHARE
        db_role = (
            db.query(BusinessRoleDb)
            .filter(BusinessRoleDb.id == role_id)
            .with_for_update(key_share=True)
            .populate_existing()
            .first()
        )
        return self._to_read(db_role) if db_role else None

    def _lock_role(self, db: Session, role_id: UUID) -> Optional[BusinessRoleDb]:
        """The role row, locked (SELECT ... FOR UPDATE) until the transaction ends.

        A workflow save that references the role takes FOR KEY SHARE on the same row,
        so the in-use check below and the delete see each other: the save waits, or it
        sees the delete and is refused.
        """
        return (
            db.query(BusinessRoleDb)
            .filter(BusinessRoleDb.id == role_id)
            .with_for_update()
            .populate_existing()
            .first()
        )

    def _in_use_error(self, db: Session, *, role_id: UUID, role_name: str) -> Optional[BusinessRoleInUseError]:
        """The error to raise if the role is still referenced, or None. Inactive and removed assignments count."""
        owner_assignments = db.query(BusinessOwnerDb).filter(BusinessOwnerDb.role_id == role_id).count()
        workflows = self.get_workflow_usage(db, role_id=role_id)
        if not owner_assignments and not workflows:
            return None
        parts = []
        if owner_assignments:
            parts.append(f"{owner_assignments} owner assignment(s)")
        if workflows:
            parts.append(f"{len(workflows)} workflow(s)")
        return BusinessRoleInUseError(
            f"Business role '{role_name}' is still used by {' and '.join(parts)} and cannot be deleted. "
            "Set it to Deprecated instead: deprecated roles are hidden from new assignments and approver lists, "
            "and history keeps working.",
            owner_assignments=owner_assignments,
            workflows=workflows,
        )

    def delete_role(self, db: Session, *, role_id: UUID) -> BusinessRoleRead:
        db_role = self._lock_role(db, role_id)
        if not db_role:
            raise NotFoundError(f"Business role '{role_id}' not found.")
        role_name = db_role.name

        in_use = self._in_use_error(db, role_id=role_id, role_name=role_name)
        if in_use:
            raise in_use

        read = self._to_read(db_role)
        try:
            self._repo.remove(db=db, id=role_id)
        except IntegrityError:
            # A reference was added between the check and the delete
            db.rollback()
            in_use = self._in_use_error(db, role_id=role_id, role_name=role_name)
            if in_use:
                raise in_use
            raise
        logger.info(f"Deleted business role '{read.name}' (id: {role_id})")
        return read


# Singleton instance
business_roles_manager = BusinessRolesManager()
