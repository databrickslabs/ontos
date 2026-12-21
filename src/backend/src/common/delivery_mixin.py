"""Delivery Mixin for Manager classes.

Provides a centralized way for managers to queue delivery operations
for their entity changes. This follows the Controller Pattern - business
logic (including delivery) belongs in managers, not routes.

Usage:
    class DataProductsManager(DeliveryMixin):
        DELIVERY_ENTITY_TYPE = "DataProduct"
        
        def update_product(self, ...):
            # ... update logic ...
            self._queue_delivery(
                entity=updated_product,
                change_type=DeliveryChangeType.PRODUCT_UPDATE,
                user=current_user,
                background_tasks=background_tasks
            )
            return updated_product
"""

from typing import Any, Callable, Dict, Optional, TYPE_CHECKING

from sqlalchemy.orm import Session

from src.common.logging import get_logger

if TYPE_CHECKING:
    from fastapi import BackgroundTasks
    from src.controller.delivery_service import DeliveryChangeType
    from src.models.import_results import ImportDeliveryResult

logger = get_logger(__name__)


class DeliveryMixin:
    """Mixin providing delivery functionality for Manager classes.
    
    Managers should set DELIVERY_ENTITY_TYPE class attribute to their entity type.
    """
    
    # Override in subclass
    DELIVERY_ENTITY_TYPE: str = ""
    
    def _queue_delivery(
        self,
        entity: Any,
        change_type: 'DeliveryChangeType',
        user: Optional[str] = None,
        background_tasks: Optional['BackgroundTasks'] = None,
        db: Optional[Session] = None,
    ) -> bool:
        """Queue a delivery operation for a changed entity.
        
        A delete (``*_DELETE``) is queued with the name of the entity's file:
        pass the ``_delivery_snapshot`` taken before the entity was removed, once
        the remove went through. With ``db`` it is delivered once ``db``'s
        transaction commits (dropped on a rollback), so nothing is removed from
        Git for a delete that doesn't happen; with ``background_tasks`` as well,
        the commit hands it to them, so an ``async`` route doesn't run the Git
        write on the event loop.

        Args:
            entity: The entity that was changed (DB model or dict)
            change_type: Type of change (CREATE, UPDATE, DELETE)
            user: User who made the change
            background_tasks: FastAPI BackgroundTasks for async execution
            db: Deliver after this session's transaction commits
            
        Returns:
            True if delivery was queued, False otherwise
        """
        try:
            from src.controller.delivery_service import (
                get_delivery_service,
                DeliveryPayload,
                is_delete_change,
            )
            
            try:
                delivery_service = get_delivery_service()
            except RuntimeError:
                # Not initialized yet: start-up seeding (default roles) runs before it
                logger.debug("Delivery service not initialized, skipping delivery for %s",
                             self.DELIVERY_ENTITY_TYPE)
                return False
            
            # Check if any delivery modes are active
            if not delivery_service or not delivery_service.get_active_modes():
                logger.debug("No active delivery modes, skipping delivery for %s", self.DELIVERY_ENTITY_TYPE)
                return False
            
            # Extract entity ID
            entity_id = self._get_entity_id(entity)

            if not is_delete_change(change_type) and self._is_personal_draft(entity):
                # For its owner only: not to Git, Unity Catalog or an admin's
                # notification. Delivered once committed (the draft owner cleared).
                logger.info("Not delivering %s %s: a personal draft", self.DELIVERY_ENTITY_TYPE, entity_id)
                return False

            if is_delete_change(change_type):
                # The entity is gone (or detached) by the time the delivery runs
                data = {
                    "filename": self._delivery_filename(entity),
                    "name": entity.get('name') if isinstance(entity, dict) else getattr(entity, 'name', None),
                }
            else:
                # Wrap entity in 'entity' key for file model processing
                data = {"entity": entity}

            payload = DeliveryPayload(
                change_type=change_type,
                entity_type=self.DELIVERY_ENTITY_TYPE,
                entity_id=entity_id,
                data=data,
                user=user,
            )
            
            if db is not None:
                from src.common.after_commit import run_after_commit

                def deliver_committed() -> None:
                    if background_tasks is not None:
                        # After the response (the route commits in the request)
                        background_tasks.add_task(delivery_service.deliver, payload)
                        return
                    result = delivery_service.deliver(payload)
                    logger.info("Delivered %s %s: %s", self.DELIVERY_ENTITY_TYPE, entity_id, result.all_success)

                run_after_commit(db, deliver_committed)
                logger.info("Queued delivery after commit for %s %s", self.DELIVERY_ENTITY_TYPE, entity_id)
            elif background_tasks:
                # Queue for async execution
                background_tasks.add_task(delivery_service.deliver, payload)
                logger.info("Queued delivery for %s %s", self.DELIVERY_ENTITY_TYPE, entity_id)
            else:
                # Execute synchronously (not ideal, but works for testing)
                result = delivery_service.deliver(payload)
                logger.info("Delivered %s %s: %s", self.DELIVERY_ENTITY_TYPE, entity_id, result.all_success)
                
            return True
            
        except Exception as e:
            logger.warning("Failed to queue delivery for %s: %s", self.DELIVERY_ENTITY_TYPE, e)
            return False

    def _queue_delivery_if_published(
        self, entity: Any, was_personal_draft: bool, change_type: 'DeliveryChangeType',
        user: Optional[str] = None,
    ) -> bool:
        """Deliver ``entity`` when it was a personal draft and no longer is (it was
        committed, or left its first stage): its creation wasn't delivered. Call
        after the commit."""
        if not was_personal_draft or self._is_personal_draft(entity):
            return False
        return self._queue_delivery(entity, change_type, user=user)

    def _is_personal_draft(self, entity: Any) -> bool:
        """Is ``entity`` a personal draft (``FileModel.is_shared``)? For its owner only."""
        from types import SimpleNamespace

        from src.file_models import FileModelRegistry

        if isinstance(entity, dict):
            record = SimpleNamespace(**{**entity, 'draft_owner_id': entity.get('draft_owner_id')
                                         or entity.get('draftOwnerId')})
        else:
            record = entity
        if not getattr(record, 'draft_owner_id', None):
            return False
        file_model = FileModelRegistry.get(self.DELIVERY_ENTITY_TYPE)
        return file_model is not None and not file_model.is_shared(record)

    def _delivery_snapshot(self, entity: Any) -> Dict[str, Any]:
        """What the delivery of ``entity``'s delete needs, read while it still can be:
        its id, name and file name."""
        return {
            "id": self._get_entity_id(entity),
            "name": getattr(entity, 'name', None),
            "filename": self._delivery_filename(entity),
        }

    def _delivery_filename(self, entity: Any) -> Optional[str]:
        """The name of ``entity``'s file in the Git repository, or None when its
        type has no file model (or the name can't be made)."""
        from src.file_models import FileModelRegistry

        file_model = FileModelRegistry.get(self.DELIVERY_ENTITY_TYPE)
        if file_model is None or isinstance(entity, dict):
            return entity.get('filename') if isinstance(entity, dict) else None
        try:
            return file_model.get_filename(entity)
        except Exception:
            logger.warning("No file name for %s %s", self.DELIVERY_ENTITY_TYPE,
                           self._get_entity_id(entity), exc_info=True)
            return None
    
    def _queue_delivery_after_commit(
        self,
        db: Session,
        entity: Any,
        change_type: 'DeliveryChangeType',
        user: Optional[str] = None,
        on_outcome: Optional[Callable[['ImportDeliveryResult'], None]] = None,
    ) -> None:
        """Queue a changed entity in the delivery outbox, in ``db``'s transaction, and
        deliver it once that transaction commits (synchronously, best effort).

        For callers that write in a transaction they don't commit themselves (an
        import): delivering before the commit would leave a Unity Catalog change
        or a Git file behind for an entity a rollback removes. A rollback of the
        transaction, or of the savepoint the entity was queued in, drops its outbox
        rows too. ``on_outcome`` gets the outcome of the attempt after the commit,
        inside the ``commit()`` call (not when no delivery mode is active); what it
        doesn't deliver, the outbox retries.
        """
        from src.controller import delivery_outbox_manager as outbox
        from src.controller.delivery_service import is_delete_change

        entity_id = self._get_entity_id(entity)
        if not is_delete_change(change_type) and self._is_personal_draft(entity):
            # For its owner only (see _queue_delivery): no outbox row, the outcome says so
            logger.info("Not delivering %s %s: a personal draft", self.DELIVERY_ENTITY_TYPE, entity_id)
            if on_outcome is not None:
                from src.common.after_commit import run_after_commit
                from src.models.import_results import ImportDeliveryResult

                run_after_commit(db, lambda: on_outcome(
                    ImportDeliveryResult(status='skipped', code='delivery_personal_draft')))
            return
        row_ids = outbox.queue(
            db, entity_type=self.DELIVERY_ENTITY_TYPE, entity_id=entity_id,
            change_type=change_type, user=user,
        )
        outbox.deliver_after_commit(
            db, row_ids, on_outcome,
            entity_label=f"{self.DELIVERY_ENTITY_TYPE} {entity_id}",
        )

    def _get_entity_id(self, entity: Any) -> str:
        """Extract ID from an entity.
        
        Handles both ORM objects and dicts.
        
        Args:
            entity: Entity object or dict
            
        Returns:
            String ID
        """
        if isinstance(entity, dict):
            return str(entity.get('id', ''))
        elif hasattr(entity, 'id'):
            return str(entity.id)
        else:
            return str(hash(entity))
    
    def _queue_delivery_if_active(
        self,
        entity: Any,
        change_type: 'DeliveryChangeType',
        user: Optional[str] = None,
        background_tasks: Optional['BackgroundTasks'] = None,
    ) -> None:
        """Convenience method that silently queues delivery without return value.
        
        Use this when you don't need to check if delivery was queued.
        """
        self._queue_delivery(
            entity=entity,
            change_type=change_type,
            user=user,
            background_tasks=background_tasks,
        )
