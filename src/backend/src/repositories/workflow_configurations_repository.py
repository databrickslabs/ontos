"""
Repository for workflow configurations.

Provides CRUD operations for workflow configuration storage.
"""

import json
from typing import Any, Dict, Optional, Union, List

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from src.common.repository import CRUDBase
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.models.workflow_configurations import WorkflowConfiguration, WorkflowConfigurationUpdate
from src.common.logging import get_logger

logger = get_logger(__name__)


class WorkflowConfigurationRepository(CRUDBase[WorkflowConfigurationDb, WorkflowConfiguration, WorkflowConfigurationUpdate]):
    """Repository for WorkflowConfiguration CRUD operations"""

    def create(self, db: Session, *, obj_in: WorkflowConfiguration) -> WorkflowConfigurationDb:
        """Create a WorkflowConfiguration record"""
        db_obj_data = obj_in.model_dump()
        
        # Serialize configuration dict to JSON string
        if 'configuration' in db_obj_data and isinstance(db_obj_data['configuration'], dict):
            db_obj_data['configuration'] = json.dumps(db_obj_data['configuration'])
        
        db_obj = self.model(**db_obj_data)
        db.add(db_obj)
        db.flush()
        db.refresh(db_obj)
        logger.info(f"Created WorkflowConfigurationDb: workflow_id={db_obj.workflow_id}")
        return db_obj

    def update(
        self, 
        db: Session, 
        *, 
        db_obj: WorkflowConfigurationDb, 
        obj_in: Union[WorkflowConfigurationUpdate, Dict[str, Any]]
    ) -> WorkflowConfigurationDb:
        """Update a WorkflowConfiguration record"""
        if isinstance(obj_in, dict):
            update_data = obj_in
        else:
            update_data = obj_in.model_dump(exclude_unset=True)

        # Serialize configuration if present
        if 'configuration' in update_data and isinstance(update_data['configuration'], dict):
            update_data['configuration'] = json.dumps(update_data['configuration'])

        updated_db_obj = super().update(db, db_obj=db_obj, obj_in=update_data)
        logger.info(f"Updated WorkflowConfigurationDb: workflow_id={updated_db_obj.workflow_id}")
        return updated_db_obj

    def get_by_workflow_id(self, db: Session, *, workflow_id: str) -> Optional[WorkflowConfigurationDb]:
        """Retrieve a WorkflowConfiguration by workflow_id"""
        return db.query(self.model).filter(self.model.workflow_id == workflow_id).first()

    def get_configuration_dict(self, db: Session, *, workflow_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve configuration as dictionary for a workflow"""
        db_obj = self.get_by_workflow_id(db, workflow_id=workflow_id)
        if not db_obj:
            return None
        
        try:
            return json.loads(db_obj.configuration)
        except (json.JSONDecodeError, TypeError) as e:
            logger.error(f"Failed to parse configuration for workflow {workflow_id}: {e}")
            return None

    def upsert(
        self, 
        db: Session, 
        *, 
        workflow_id: str, 
        configuration: Dict[str, Any]
    ) -> WorkflowConfigurationDb:
        """Create or update a workflow configuration"""
        db_obj = self.get_by_workflow_id(db, workflow_id=workflow_id)
        
        if db_obj:
            # Update existing
            return self.update(
                db, 
                db_obj=db_obj, 
                obj_in=WorkflowConfigurationUpdate(configuration=configuration)
            )
        else:
            # Create new
            return self.create(
                db,
                obj_in=WorkflowConfiguration(
                    workflow_id=workflow_id,
                    configuration=configuration
                )
            )

    def compare_and_set(
        self, db: Session, *, workflow_id: str, expected_version: Optional[int], configuration: Dict[str, Any]
    ) -> Optional[int]:
        """Store ``configuration`` only if the stored version is ``expected_version``
        (0: no row yet). Returns the new version, or None when it differs (a stale save).
        One conditional UPDATE, so two saves at the same version can't both win.
        ``expected_version=None`` (a client that sent no version) skips the check: the
        save always goes through (last write wins) and bumps the stored version. The
        Settings dialog always sends the version; see ``WorkflowConfigurationSave``."""
        if expected_version is None:
            if self.get_by_workflow_id(db, workflow_id=workflow_id) is None:
                db.add(self.model(
                    workflow_id=workflow_id, configuration=json.dumps(configuration), version=1,
                ))
                db.flush()
                return 1
            # RETURNING the bumped version: a row already loaded in this session still
            # holds the old one (the UPDATE doesn't synchronize the session), and a
            # failed push restores from exactly this version.
            new_version = db.execute(
                update(self.model)
                .where(self.model.workflow_id == workflow_id)
                .values(configuration=json.dumps(configuration), version=self.model.version + 1)
                .returning(self.model.version)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
            self._expire_loaded(db, workflow_id)
            return int(new_version) if new_version is not None else None
        if expected_version == 0:
            if self.get_by_workflow_id(db, workflow_id=workflow_id) is not None:
                return None
            db.add(self.model(
                workflow_id=workflow_id, configuration=json.dumps(configuration), version=1,
            ))
            db.flush()
            return 1
        result = db.execute(
            update(self.model)
            .where(self.model.workflow_id == workflow_id, self.model.version == expected_version)
            .values(configuration=json.dumps(configuration), version=expected_version + 1)
            .execution_options(synchronize_session=False)
        )
        self._expire_loaded(db, workflow_id)
        return expected_version + 1 if result.rowcount == 1 else None

    def _expire_loaded(self, db: Session, workflow_id: str) -> None:
        """Expire this workflow's row if the session holds it, so the next read sees
        what a bulk UPDATE (``synchronize_session=False``) wrote."""
        for obj in list(db.identity_map.values()):
            if isinstance(obj, self.model) and obj.workflow_id == workflow_id:
                db.expire(obj)

    def restore(
        self, db: Session, *, workflow_id: str, from_version: int,
        previous_configuration: Optional[str], previous_version: int,
    ) -> bool:
        """Undo a save: put back the stored configuration (raw JSON) and version it
        replaced. Only while the row is still at ``from_version``, so a newer save is
        never overwritten. A first save (``previous_version`` 0) is undone by deleting
        the row. Returns whether the row was restored."""
        if previous_version == 0:
            result = db.execute(
                delete(self.model)
                .where(self.model.workflow_id == workflow_id, self.model.version == from_version)
                .execution_options(synchronize_session=False)
            )
        else:
            result = db.execute(
                update(self.model)
                .where(self.model.workflow_id == workflow_id, self.model.version == from_version)
                .values(configuration=previous_configuration, version=previous_version)
                .execution_options(synchronize_session=False)
            )
        self._expire_loaded(db, workflow_id)
        return result.rowcount == 1

    def get_version(self, db: Session, *, workflow_id: str) -> int:
        """Stored version of a workflow's configuration; 0 if nothing is saved yet."""
        db_obj = self.get_by_workflow_id(db, workflow_id=workflow_id)
        return int(db_obj.version) if db_obj is not None else 0

    def delete_by_workflow_id(self, db: Session, *, workflow_id: str) -> bool:
        """Delete a workflow configuration by workflow_id"""
        db_obj = self.get_by_workflow_id(db, workflow_id=workflow_id)
        if db_obj:
            db.delete(db_obj)
            db.flush()
            logger.info(f"Deleted WorkflowConfigurationDb: workflow_id={workflow_id}")
            return True
        return False

    def get_all(self, db: Session) -> List[WorkflowConfigurationDb]:
        """Retrieve all workflow configurations"""
        return self.get_multi(db=db)


# Create singleton instance of the repository
workflow_configuration_repo = WorkflowConfigurationRepository(WorkflowConfigurationDb)

