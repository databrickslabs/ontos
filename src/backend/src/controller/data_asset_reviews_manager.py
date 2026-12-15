import base64
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Any

from pydantic import ValidationError, parse_obj_as
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError

# Import Databricks SDK components
from databricks.sdk import WorkspaceClient
from databricks.sdk.service.catalog import TableInfo, FunctionInfo, FunctionInfoRoutineBody, SchemaInfo, CatalogInfo, TableType
from databricks.sdk.errors import NotFound, PermissionDenied, DatabricksError
from databricks.sdk.service.workspace import ExportFormat, ObjectType
import os
# from openai import OpenAI # Removed OpenAI client
# NOTE: Avoid importing MLflow at module import time to prevent optional
# dependency issues during app startup. We'll import lazily when needed.

# Import API models
from src.common.timestamps import utc_now
from src.models.data_asset_reviews import (
    DataAssetReviewRequest as DataAssetReviewRequestApi,
    DataAssetReviewRequestCreate,
    DataAssetReviewRequestUpdate,
    DataAssetReviewRequestUpdateStatus,
    ReviewedAsset as ReviewedAssetApi,
    ReviewedAssetUpdate,
    ReviewRequestStatus, ReviewedAssetStatus, AssetType, app_entity_asset_type,
    AssetAnalysisRequest, AssetAnalysisResponse # Added LLM models
)
# Import Repository
from src.repositories.data_asset_reviews_repository import data_asset_review_repo
from src.repositories.notification_repository import notification_repo

# Import Notification Manager (Assuming NotificationsManager is in this path)
from src.controller.notifications_manager import NotificationsManager
# Import correct enum from notifications model
from src.models.notifications import Notification, NotificationType

# Import Search Interfaces
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
# Import the registry decorator
from src.common.search_registry import searchable_asset

from src.common.config import Settings, get_settings # Added Settings and get_settings
from src.common.sanitization import sanitize_markdown_input # Import shared sanitization function

from src.common.logging import get_logger
logger = get_logger(__name__)


def _short_asset_label(fqn: Optional[str]) -> str:
    """Return a compact human-readable label for an asset FQN.

    - UC objects (``catalog.schema.object``) → last segment (``object``).
    - Notebook / volume paths → final path segment.
    - ``mdm://config/run/candidate`` → ``candidate``.
    - Otherwise → the FQN unchanged.
    """
    if not fqn:
        return "asset"
    if fqn.startswith("mdm://"):
        tail = fqn[len("mdm://"):].rstrip("/")
        last = tail.rsplit("/", 1)[-1] if tail else ""
        return last or "MDM match"
    if "/" in fqn:
        last = fqn.rstrip("/").rsplit("/", 1)[-1]
        return last or fqn
    return fqn.split(".")[-1] or fqn


def derive_review_title(review: Any) -> str:
    """Compute a human-readable title for a review request.

    Uses the user-set ``title`` when present (and non-empty); otherwise derives a
    label from the request contents. Accepts either a Pydantic API model or a
    SQLAlchemy DB row — anything with ``title``, ``requester_email``, and an
    ``assets`` iterable of objects exposing ``asset_fqn``.
    """
    raw_title = getattr(review, "title", None)
    if isinstance(raw_title, str) and raw_title.strip():
        return raw_title.strip()

    assets = list(getattr(review, "assets", None) or [])
    requester = getattr(review, "requester_email", None) or ""

    if len(assets) == 1:
        return f"Review of {_short_asset_label(getattr(assets[0], 'asset_fqn', None))}"
    if len(assets) > 1:
        first_label = _short_asset_label(getattr(assets[0], "asset_fqn", None))
        return f"Review of {first_label} (+{len(assets) - 1} more)"
    if requester:
        return f"Review request by {requester}"
    return "Review request"


def build_review_search_index_item(review: DataAssetReviewRequestApi) -> Optional[SearchIndexItem]:
    """Build a SearchIndexItem from a DataAssetReviewRequestApi model."""
    if not review.id:
        logger.warning(f"Skipping review due to missing id: {review}")
        return None
    title = derive_review_title(review)
    tags = [review.status.value]
    tags.append(f"reviewer:{review.reviewer_email}")
    tags.append(f"requester:{review.requester_email}")
    if review.assets:
        tags.extend([asset.status.value for asset in review.assets])
        tags.extend([asset.asset_fqn for asset in review.assets])
        tags.extend([asset.asset_type.value for asset in review.assets])
    extra_data = {
        "requester": review.requester_email or "",
        "reviewer": review.reviewer_email or "",
        "status": review.status.value if review.status else "",
    }
    return SearchIndexItem(
        id=f"review::{review.id}",
        type="data-asset-review",
        feature_id="data-asset-reviews",
        title=title,
        description=review.notes or f"Review request by {review.requester_email}",
        link=f"/data-asset-reviews/{review.id}",
        tags=list(set(tags)),
        extra_data=extra_data,
    )


def index_stored_review(review_db: Any, search_manager: Any) -> None:
    """Add a review request stored outside the manager (e.g. by a workflow step)
    to the search index. Best effort: the review is already stored, so a failure
    here is logged and never raised."""
    if search_manager is None:
        return
    try:
        review = DataAssetReviewRequestApi.from_orm(review_db)
        if not (review.title and review.title.strip()):
            review.title = derive_review_title(review)
        item = build_review_search_index_item(review)
        if item:
            search_manager.upsert_item(item)
    except Exception as e:
        logger.warning(f"Could not add review request {getattr(review_db, 'id', None)} to search: {e}")


# A notebook source export's file type, by the language its source is in
_NOTEBOOK_FILE_LANGUAGES = {'py': 'python', 'sql': 'sql', 'scala': 'scala', 'r': 'r'}


def _is_workspace_path(fqn: str) -> bool:
    """A workspace path (``/Users/…``, ``/Workspace/…``), not a Unity Catalog volume path."""
    return fqn.startswith('/') and not fqn.startswith('/Volumes/')


@searchable_asset # Register this manager with the search system
class DataAssetReviewManager(SearchableAsset): # Inherit from SearchableAsset
    def __init__(self, db: Session, ws_client: WorkspaceClient, notifications_manager: NotificationsManager):
        """
        Initializes the DataAssetReviewManager.

        Args:
            db: SQLAlchemy Session for database operations.
            ws_client: Databricks WorkspaceClient for SDK operations.
            notifications_manager: Manager for creating notifications.
        """
        self._db = db
        self._ws_client = ws_client
        self._repo = data_asset_review_repo
        self._notifications_manager = notifications_manager
        if not self._ws_client:
             logger.warning("WorkspaceClient was not provided to DataAssetReviewManager. SDK operations will fail.")

    @staticmethod
    def _app_asset_type(fqn: str) -> Optional[AssetType]:
        """The type of an FQN that names no Unity Catalog object (a protocol or an app entity)."""
        if fqn.startswith('mdm://'):
            return AssetType.MDM_MATCH
        if fqn.startswith('term-mapping://'):
            return AssetType.CONCEPT_MAPPING_SUGGESTION
        if fqn.startswith('metagen://'):
            return AssetType.METADATA_SUGGESTION
        if fqn.startswith('knowledge-concept://'):
            return AssetType.KNOWLEDGE_CONCEPT
        if fqn.startswith('concept-changeset://'):
            return AssetType.CONCEPT_CHANGESET
        return app_entity_asset_type(fqn)

    def reads_catalog(self, fqns: List[str]) -> bool:
        """Whether typing these FQNs reads Unity Catalog or the workspace (some is
        ``catalog.schema.name`` or a workspace path), so the user's client is needed."""
        return any(
            self._app_asset_type(fqn) is None
            and (len(fqn.split('.')) == 3 or _is_workspace_path(fqn))
            for fqn in fqns
        )

    def _create_fallback_notification(self, notification: Notification, db: Session) -> None:
        """Store a notification sent when no workflow handles a review, in a savepoint:
        the review in the same session is only flushed, and a failed notification
        (whose manager rolls back the whole session) must not take it with it."""
        try:
            with db.begin_nested():
                notification_repo.create(db=db, obj_in=notification)
        except Exception as e:
            logger.warning(f"Could not store notification for review: {e}")

    def _determine_asset_type(
        self, fqn: str, ws_client: Optional[WorkspaceClient] = None
    ) -> AssetType:
        """Tries to determine the asset type using the Databricks SDK.

        ``ws_client`` is the requesting user's client: an object they can't see is
        typed TABLE, like one that doesn't exist. Without it the manager's own is used.
        """
        app_type = self._app_asset_type(fqn)
        if app_type:
            return app_type

        client = self._ws_client if ws_client is None else ws_client

        # A workspace path (``/Users/…``, ``/Workspace/…``) is reviewed as a notebook,
        # unless the workspace says it is another kind of object
        if _is_workspace_path(fqn):
            if not client:
                return AssetType.NOTEBOOK
            try:
                status = client.workspace.get_status(fqn)
            except Exception as e:
                # Missing, forbidden or unreachable alike, so the type reveals nothing
                logger.warning(f"Could not look up workspace path {fqn}, taking it for a notebook: {e}")
                return AssetType.NOTEBOOK
            return AssetType.NOTEBOOK if status.object_type == ObjectType.NOTEBOOK else AssetType.OTHER

        if not client:
            logger.warning(f"Cannot determine asset type for {fqn}: WorkspaceClient not available.")
            # Default or raise error? For now, default to TABLE as a fallback.
            return AssetType.TABLE

        parts = fqn.split('.')
        if len(parts) != 3:
            logger.warning(f"Invalid FQN format for asset type determination: {fqn}. Defaulting to TABLE.")
            return AssetType.TABLE
        
        catalog_name, schema_name, object_name = parts

        try:
            # Try fetching as Table first (most common)
            try:
                table_info = client.tables.get(full_name=fqn)
                if table_info.table_type == TableType.METRIC_VIEW:
                    return AssetType.METRIC
                if table_info.table_type == TableType.VIEW or table_info.table_type == TableType.MATERIALIZED_VIEW:
                    return AssetType.VIEW
                else:
                    return AssetType.TABLE
            except DatabricksError as e:
                # If not found or permission denied as table, try function
                if "NOT_FOUND" not in str(e) and "PERMISSION_DENIED" not in str(e):
                    raise # Re-raise unexpected errors
            
            # Try fetching as Function
            try:
                client.functions.get(name=fqn)
                return AssetType.FUNCTION
            except DatabricksError as e:
                if "NOT_FOUND" not in str(e) and "PERMISSION_DENIED" not in str(e):
                     raise

            # Try fetching as Model (assuming registered models have FQN like catalog.schema.model_name)
            try:
                # Note: This might need adjustment based on how models are registered and accessed.
                # The Python SDK might have a dedicated function for models.
                # For now, assuming a hypothetical `get_model` exists or it falls under tables/functions.
                # If a dedicated model client exists, use that.
                # Example: self._ws_client.models.get(name=fqn)
                # If it doesn't exist, we might need more info or skip model detection.
                pass # Placeholder for model check
            except DatabricksError as e:
                 if "NOT_FOUND" not in str(e) and "PERMISSION_DENIED" not in str(e):
                    raise
            
            logger.warning(f"Could not determine asset type for FQN: {fqn} using SDK checks. Defaulting to TABLE.")
            return AssetType.TABLE # Default if not found as table or function

        except PermissionDenied:
             logger.warning(f"Permission denied while trying to determine asset type for {fqn}. Defaulting to TABLE.")
             return AssetType.TABLE
        except Exception as e:
            logger.error(f"Unexpected SDK error determining asset type for {fqn}: {e}. Defaulting to TABLE.", exc_info=True)
            return AssetType.TABLE

    def create_review_request(
        self,
        request_data: DataAssetReviewRequestCreate,
        db: Optional[Session] = None,
        ws_client: Optional[WorkspaceClient] = None,
        *,
        trigger_workflow: bool = True,
    ) -> DataAssetReviewRequestApi:
        """Creates a new data asset review request.
        
        Args:
            request_data: The review request data
            db: Optional database session. If not provided, uses the manager's internal session.
            ws_client: The requesting user's client, to type Unity Catalog assets as
                them (the route passes it). If not provided, the manager's own is used.
            trigger_workflow: Fire the data asset review workflow (or notify the
                reviewer directly). Callers running their own review workflow
                (Metadata Generation) pass False.
        """
        # Use provided db session or fall back to instance session
        db_session = db if db is not None else self._db
        
        try:
            request_id = str(uuid.uuid4())
            assets_to_review: List[ReviewedAssetApi] = []
            processed_fqns = set() # Track processed FQNs to avoid duplicates

            for fqn in request_data.asset_fqns:
                if fqn in processed_fqns:
                    logger.warning(f"Duplicate FQN '{fqn}' in request, skipping.")
                    continue
                
                asset_type = self._determine_asset_type(fqn, ws_client)
                assets_to_review.append(
                    ReviewedAssetApi(
                        id=str(uuid.uuid4()),
                        asset_fqn=fqn,
                        asset_type=asset_type,
                        status=ReviewedAssetStatus.PENDING, # Start as pending
                        updated_at=utc_now()
                    )
                )
                processed_fqns.add(fqn)
            
            if not assets_to_review:
                 raise ValueError("No valid or unique assets provided for review.")
                 
            # Normalize the user-supplied title: trim whitespace; treat blank as None.
            raw_title = (request_data.title or "").strip() if request_data.title else None
            normalized_title = raw_title if raw_title else None

            # Prepare the full API model for the repository
            now = utc_now()
            full_request = DataAssetReviewRequestApi(
                id=request_id,
                requester_email=request_data.requester_email,
                reviewer_email=request_data.reviewer_email,
                title=normalized_title,
                status=ReviewRequestStatus.QUEUED,
                notes=request_data.notes,
                created_at=now,
                updated_at=now,
                assets=assets_to_review
            )

            # Use the repository to create the request and its assets in DB
            created_db_obj = self._repo.create_with_assets(db=db_session, obj_in=full_request)

            # Convert DB object back to API model for response and ensure `title` is
            # always populated for downstream consumers (notifications, search, UI).
            created_api_obj = DataAssetReviewRequestApi.from_orm(created_db_obj)
            if not (created_api_obj.title and created_api_obj.title.strip()):
                created_api_obj.title = derive_review_title(created_api_obj)
            display_title = created_api_obj.title

            # --- Trigger workflow for review request --- #
            if trigger_workflow:
                try:
                    from src.common.workflow_triggers import get_trigger_registry
                    from src.models.process_workflows import EntityType
                
                    trigger_registry = get_trigger_registry(db_session)
                    entity_data = {
                        "id": created_api_obj.id,
                        "requester_email": created_api_obj.requester_email,
                        "reviewer_email": created_api_obj.reviewer_email,
                        "status": created_api_obj.status.value,
                        "notes": created_api_obj.notes,
                        "asset_count": len(created_api_obj.assets),
                        "asset_fqns": [a.asset_fqn for a in created_api_obj.assets],
                    }
                
                    executions = trigger_registry.on_request_review(
                        entity_type=EntityType.DATA_ASSET_REVIEW,
                        entity_id=created_api_obj.id,
                        entity_name=display_title,
                        entity_data=entity_data,
                        user_email=created_api_obj.requester_email,
                        blocking=False,  # Don't block on notification workflows
                    )
                
                    if executions:
                        logger.info(f"Triggered {len(executions)} workflow(s) for review request {created_api_obj.id}")
                    else:
                        # Fallback to direct notification if no workflow configured
                        notification = Notification(
                            id=str(uuid.uuid4()),
                            recipient=created_api_obj.reviewer_email,
                            title=f"New review request: {display_title}",
                            description=f"Assigned to you by {created_api_obj.requester_email}.",
                            type=NotificationType.INFO,
                            link=f"/data-asset-reviews/{created_api_obj.id}",
                            created_at=utc_now(),
                        )
                        self._create_fallback_notification(notification, db_session)
                        logger.info(f"No workflow configured; sent direct notification to {created_api_obj.reviewer_email}")
                except Exception as workflow_err:
                    # Log error but don't fail the request creation
                    logger.error(f"Failed to trigger workflow for review request {created_api_obj.id}: {workflow_err}", exc_info=True)

            self._update_search_index(created_api_obj)
            return created_api_obj

        except SQLAlchemyError as e:
            logger.error(f"Database error creating review request: {e}")
            raise
        except ValidationError as e:
            logger.error(f"Validation error creating review request: {e}")
            raise ValueError(f"Invalid data for review request: {e}")
        except ValueError as e:
            logger.error(f"Value error creating review request: {e}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error creating review request: {e}")
            raise

    def get_review_request(self, request_id: str) -> Optional[DataAssetReviewRequestApi]:
        """Gets a review request by its ID."""
        try:
            request_db = self._repo.get(db=self._db, id=request_id)
            if request_db:
                api_obj = DataAssetReviewRequestApi.from_orm(request_db)
                if not (api_obj.title and api_obj.title.strip()):
                    api_obj.title = derive_review_title(api_obj)
                self._add_display_names(api_obj.assets or [])
                return api_obj
            return None
        except SQLAlchemyError as e:
            logger.error(f"Database error getting review request {request_id}: {e}")
            raise
        except ValidationError as e:
            logger.error(f"Validation error mapping DB object for request {request_id}: {e}")
            raise ValueError(f"Internal data mapping error for request {request_id}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error getting review request {request_id}: {e}")
            raise

    def _add_display_names(self, assets: List[ReviewedAssetApi]) -> None:
        """Name Description Suggestions by their target (``table`` or ``table.column``)."""
        by_suggestion = {
            a.asset_fqn.rsplit("/", 1)[-1]: a
            for a in assets
            if a.asset_type == AssetType.METADATA_SUGGESTION and a.asset_fqn.startswith("metagen://")
        }
        if not by_suggestion:
            return
        from src.db_models.metadata_generation import DescriptionSuggestionDb

        rows = (
            self._db.query(DescriptionSuggestionDb.id, DescriptionSuggestionDb.table_fqn, DescriptionSuggestionDb.column_name)
            .filter(DescriptionSuggestionDb.id.in_(list(by_suggestion)))
            .all()
        )
        for suggestion_id, table_fqn, column_name in rows:
            by_suggestion[suggestion_id].display_name = f"{table_fqn}.{column_name}" if column_name else table_fqn

    def list_review_requests(self, skip: int = 0, limit: Optional[int] = None) -> List[DataAssetReviewRequestApi]:
        """Lists all review requests."""
        try:
            requests_db = self._repo.get_multi(db=self._db, skip=skip, limit=limit)
            # Use parse_obj_as for lists
            requests_api: List[DataAssetReviewRequestApi] = parse_obj_as(List[DataAssetReviewRequestApi], requests_db)
            for req in requests_api:
                if not (req.title and req.title.strip()):
                    req.title = derive_review_title(req)
            return requests_api
        except SQLAlchemyError as e:
            logger.error(f"Database error listing review requests: {e}")
            raise
        except ValidationError as e:
            logger.error(f"Validation error mapping list of DB objects for review requests: {e}")
            raise ValueError(f"Internal data mapping error during list: {e}")
        except Exception as e:
            logger.error(f"Unexpected error listing review requests: {e}")
            raise

    def update_review_request_status(self, request_id: str, update_data: DataAssetReviewRequestUpdateStatus) -> Optional[DataAssetReviewRequestApi]:
        """Updates the overall status of a review request."""
        try:
            db_obj = self._repo.get(db=self._db, id=request_id)
            if not db_obj:
                logger.warning(f"Attempted to update status for non-existent review request: {request_id}")
                return None
            
            from_status = db_obj.status.value if hasattr(db_obj.status, 'value') else str(db_obj.status)
            updated_db_obj = self._repo.update_request_status(db=self._db, db_obj=db_obj, status=update_data.status, notes=update_data.notes)
            to_status = updated_db_obj.status.value if hasattr(updated_db_obj.status, 'value') else str(updated_db_obj.status)

            # --- Reflect the reviewer decision onto a KNOWLEDGE_CONCEPT --- #
            # When the reviewed asset is a concept, drive the concept lifecycle
            # (the send-back ping-pong loop) via the SemanticModelsManager. This
            # is best-effort: a missing SMM or a failed reflection must never sink
            # the review-status update itself.
            self._reflect_concept_review_decision(updated_db_obj, update_data)

            # --- Trigger workflow for status change --- #
            final_statuses = [ReviewRequestStatus.APPROVED, ReviewRequestStatus.NEEDS_REVIEW, ReviewRequestStatus.DENIED]
            if updated_db_obj.status in final_statuses:
                try:
                    from src.common.workflow_triggers import get_trigger_registry
                    from src.models.process_workflows import EntityType, TriggerType
                    
                    trigger_registry = get_trigger_registry(self._db)
                    entity_data = {
                        "id": updated_db_obj.id,
                        "requester_email": updated_db_obj.requester_email,
                        "reviewer_email": updated_db_obj.reviewer_email,
                        "status": to_status,
                        "notes": update_data.notes,
                    }
                    
                    display_title = derive_review_title(updated_db_obj)

                    executions = trigger_registry.on_status_change(
                        entity_type=EntityType.DATA_ASSET_REVIEW,
                        entity_id=updated_db_obj.id,
                        from_status=from_status,
                        to_status=to_status,
                        entity_name=display_title,
                        entity_data=entity_data,
                        user_email=updated_db_obj.reviewer_email,
                        blocking=False,
                    )
                    
                    if executions:
                        logger.info(f"Triggered {len(executions)} workflow(s) for review status change {updated_db_obj.id}")
                    else:
                        # Fallback to direct notification if no workflow configured
                        notification_message = f"\"{display_title}\" status updated to {to_status} by {updated_db_obj.reviewer_email}."
                        notification_type = NotificationType.INFO if updated_db_obj.status == ReviewRequestStatus.APPROVED else NotificationType.WARNING

                        notification = Notification(
                            id=str(uuid.uuid4()),
                            recipient=updated_db_obj.requester_email,
                            title=f"Review {to_status.capitalize()}: {display_title}",
                            description=notification_message,
                            type=notification_type,
                            link=f"/data-asset-reviews/{updated_db_obj.id}",
                            created_at=utc_now(),
                        )
                        self._create_fallback_notification(notification, self._db)
                        logger.info(f"No workflow configured; sent direct notification to {updated_db_obj.requester_email}")
                except Exception as workflow_err:
                    logger.error(f"Failed to trigger workflow for review status update {updated_db_obj.id}: {workflow_err}", exc_info=True)
            
            result = DataAssetReviewRequestApi.from_orm(updated_db_obj)
            if not (result.title and result.title.strip()):
                result.title = derive_review_title(result)
            self._update_search_index(result)
            return result
        except SQLAlchemyError as e:
             logger.error(f"Database error updating status for request {request_id}: {e}")
             raise
        except ValidationError as e:
             logger.error(f"Validation error mapping updated DB object for request {request_id}: {e}")
             raise ValueError(f"Internal mapping error after update {request_id}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error updating status for request {request_id}: {e}")
            raise

    def _reflect_concept_review_decision(self, updated_db_obj, update_data) -> None:
        """Drive the concept lifecycle from a KNOWLEDGE_CONCEPT review decision.

        Resolves the concept IRI from the reviewed asset's FQN (stored as
        ``knowledge-concept://<iri>`` at review-create time) and calls the
        SemanticModelsManager send-back hook:

          APPROVED     -> apply_review_decision('approved')
          NEEDS_REVIEW -> apply_review_decision('changes_requested', comments=...)
          DENIED       -> apply_review_decision('denied')

        A CONCEPT_CHANGESET reviewed asset (FQN ``concept-changeset://<token>``,
        P3) is handled ahead of the single-concept branch: the whole held bulk
        upload is applied on APPROVED and dropped on DENIED. NEEDS_REVIEW /
        CANCELLED also drop the held upload — a changeset is re-uploaded, not
        edited in place.

        CANCELLED / non-terminal statuses do not touch the concept. Reaches the
        SMM via the global app_state registry; if it is unavailable the decision
        is logged and skipped rather than crashing the review update.
        """
        try:
            status = updated_db_obj.status
            status_val = status.value if hasattr(status, 'value') else str(status)

            from src.controller.semantic_models_manager import SemanticModelsManager
            from src.common.app_state import get_app_state_manager

            # --- P3: CONCEPT_CHANGESET (bulk RDF upload held behind approval) --- #
            changeset_token = None
            for asset in (updated_db_obj.assets or []):
                tok = SemanticModelsManager.preview_token_from_changeset_fqn(asset.asset_fqn)
                if tok:
                    changeset_token = tok
                    break
            if changeset_token is not None:
                # Only terminal decisions act on a held changeset.
                changeset_terminal = {
                    ReviewRequestStatus.APPROVED.value,
                    ReviewRequestStatus.DENIED.value,
                    ReviewRequestStatus.NEEDS_REVIEW.value,
                    ReviewRequestStatus.CANCELLED.value,
                }
                if status_val not in changeset_terminal:
                    return  # QUEUED / IN_REVIEW: leave the held changeset alone.
                smm = get_app_state_manager("semantic_models_manager")
                if smm is None:
                    logger.warning(
                        "CONCEPT_CHANGESET review %s reached %s but no "
                        "semantic_models_manager is registered; skipping "
                        "changeset reflection.", updated_db_obj.id, status_val,
                    )
                    return
                if status_val == ReviewRequestStatus.APPROVED.value:
                    smm.apply_changeset_by_token(
                        changeset_token, actor=updated_db_obj.reviewer_email
                    )
                else:
                    # DENIED, NEEDS_REVIEW and CANCELLED all discard the held
                    # upload: the uploader re-uploads a corrected file rather than
                    # editing an in-flight changeset in place.
                    logger.info(
                        "CONCEPT_CHANGESET review %s reached %s; dropping the "
                        "held upload (token %s). Re-upload a corrected file to "
                        "propose again.", updated_db_obj.id, status_val,
                        changeset_token,
                    )
                    smm.reject_changeset_by_token(
                        changeset_token, actor=updated_db_obj.reviewer_email
                    )
                return

            decision_map = {
                ReviewRequestStatus.APPROVED.value: "approved",
                ReviewRequestStatus.NEEDS_REVIEW.value: "changes_requested",
                ReviewRequestStatus.DENIED.value: "denied",
            }
            decision = decision_map.get(status_val)
            if decision is None:
                return  # QUEUED / IN_REVIEW / CANCELLED: nothing to reflect.

            # Find the concept IRI among the reviewed assets.
            concept_iri = None
            for asset in (updated_db_obj.assets or []):
                iri = SemanticModelsManager.concept_iri_from_review_fqn(asset.asset_fqn)
                if iri:
                    concept_iri = iri
                    break
            if concept_iri is None:
                return  # Not a concept review.

            smm = get_app_state_manager("semantic_models_manager")
            if smm is None:
                logger.warning(
                    "KNOWLEDGE_CONCEPT review %s reached %s but no "
                    "semantic_models_manager is registered; skipping concept "
                    "reflection.", updated_db_obj.id, status_val,
                )
                return

            # Prefer per-asset comments; fall back to the request notes.
            comments = None
            for asset in (updated_db_obj.assets or []):
                if getattr(asset, 'comments', None):
                    comments = asset.comments
                    break
            if not comments:
                comments = update_data.notes

            smm.apply_review_decision(
                concept_iri=concept_iri,
                decision=decision,
                decided_by=updated_db_obj.reviewer_email,
                comments=comments,
            )
        except Exception as e:
            logger.error(
                f"Failed to reflect review decision onto concept for review "
                f"{getattr(updated_db_obj, 'id', '?')}: {e}", exc_info=True,
            )

    def update_review_request(
        self, request_id: str, update_data: DataAssetReviewRequestUpdate
    ) -> Optional[DataAssetReviewRequestApi]:
        """Updates editable fields (title, notes) on a review request.

        Returns ``None`` if the request does not exist.
        """
        try:
            db_obj = self._repo.get(db=self._db, id=request_id)
            if not db_obj:
                logger.warning(f"Attempted to update non-existent review request: {request_id}")
                return None

            payload = update_data.dict(exclude_unset=True)
            title_set = "title" in payload
            notes_set = "notes" in payload

            normalized_title: Optional[str] = None
            if title_set:
                raw = payload.get("title")
                if isinstance(raw, str):
                    raw = raw.strip()
                normalized_title = raw if raw else None

            updated_db_obj = self._repo.update_request_fields(
                db=self._db,
                db_obj=db_obj,
                title=normalized_title,
                notes=payload.get("notes") if notes_set else None,
                title_set=title_set,
                notes_set=notes_set,
            )

            api_obj = DataAssetReviewRequestApi.from_orm(updated_db_obj)
            if not (api_obj.title and api_obj.title.strip()):
                api_obj.title = derive_review_title(api_obj)
            self._update_search_index(api_obj)
            return api_obj
        except SQLAlchemyError as e:
            logger.error(f"Database error updating review request {request_id}: {e}")
            raise
        except ValidationError as e:
            logger.error(f"Validation error mapping updated review request {request_id}: {e}")
            raise ValueError(f"Internal mapping error after update {request_id}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error updating review request {request_id}: {e}")
            raise

    def update_reviewed_asset_status(self, request_id: str, asset_id: str, update_data: ReviewedAssetUpdate) -> Optional[ReviewedAssetApi]:
        """Updates the status and comments of a specific asset within a review."""
        try:
            db_asset_obj = self._repo.get_asset(db=self._db, request_id=request_id, asset_id=asset_id)
            if not db_asset_obj:
                logger.warning(f"Attempted to update non-existent asset {asset_id} in request {request_id}")
                return None
            
            updated_db_asset_obj = self._repo.update_asset_status(db=self._db, db_asset_obj=db_asset_obj, status=update_data.status, comments=update_data.comments)
            
            # TODO: Check if all assets are reviewed and potentially update overall request status?
            
            asset = ReviewedAssetApi.from_orm(updated_db_asset_obj)
            # The page puts the answer in place of its row: name it as the reads do
            self._add_display_names([asset])
            return asset
        except SQLAlchemyError as e:
             logger.error(f"Database error updating asset {asset_id} status in request {request_id}: {e}")
             raise
        except ValidationError as e:
             logger.error(f"Validation error mapping updated DB asset {asset_id}: {e}")
             raise ValueError(f"Internal mapping error after asset update {asset_id}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error updating asset {asset_id} status: {e}")
            raise

    def update_asset_status_by_id(self, asset_id: str, status: ReviewedAssetStatus, db: Optional[Session] = None) -> bool:
        """Update the status of a reviewed asset by ID only.
        
        This is a simplified method for syncing status from external sources
        (e.g., MDM match candidate updates).
        
        Args:
            asset_id: The reviewed asset ID
            status: The new status
            db: Optional database session. If not provided, uses the manager's internal session.
            
        Returns:
            True if asset was found and updated, False otherwise
        """
        db_session = db if db is not None else self._db
        try:
            return self._repo.update_asset_status_by_id(db_session, asset_id, status)
        except SQLAlchemyError as e:
            logger.error(f"Database error updating asset {asset_id} status to {status}: {e}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error updating asset {asset_id} status to {status}: {e}")
            raise

    def delete_review_request(self, request_id: str) -> bool:
        """Deletes a review request and its associated assets."""
        try:
            deleted_obj = self._repo.remove(db=self._db, id=request_id)
            if deleted_obj is not None:
                self._notify_index_remove(f"review::{request_id}")
            return deleted_obj is not None
        except SQLAlchemyError as e:
            logger.error(f"Database error deleting review request {request_id}: {e}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error deleting review request {request_id}: {e}")
            raise
    
    def get_reviewed_asset(self, request_id: str, asset_id: str) -> Optional[ReviewedAssetApi]:
        """Gets a specific reviewed asset by its ID and its parent request ID."""
        try:
            asset_db = self._repo.get_asset(db=self._db, request_id=request_id, asset_id=asset_id)
            if asset_db:
                asset = ReviewedAssetApi.from_orm(asset_db)
                self._add_display_names([asset])
                return asset
            return None
        except SQLAlchemyError as e:
            logger.error(f"Database error getting reviewed asset {asset_id} for request {request_id}: {e}")
            raise
        except ValidationError as e:
            logger.error(f"Validation error mapping DB object for asset {asset_id}: {e}")
            raise ValueError(f"Internal data mapping error for asset {asset_id}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error getting reviewed asset {asset_id}: {e}")
            raise
    
    def analyze_asset_content(self, request_id: str, asset_id: str, asset_content: str, asset_type: AssetType, user_token: Optional[str] = None) -> Optional[AssetAnalysisResponse]:
        """
        Analyzes asset content using LLM with two-phased security verification.

        Phase 1: Security check for injection attempts
        Phase 2: Content analysis with configured prompt (only if phase 1 passes)

        Args:
            request_id: Review request ID
            asset_id: Asset ID within the request
            asset_content: Content to analyze
            asset_type: Type of asset
            user_token: Per-user access token from x-forwarded-access-token header (Databricks Apps)
        """
        try:
            # Import LLM service
            from src.common.llm_service import get_llm_service

            llm_service = get_llm_service()

            # Check if LLM is enabled
            if not llm_service.is_enabled():
                logger.warning("LLM analysis requested but LLM is disabled in settings")
                return None

            logger.info(f"Analyzing asset {asset_id} (type: {asset_type.value}) content with LLM (two-phased)")

            # Call the two-phased analysis with user token
            result = llm_service.analyze_content(asset_content, user_token=user_token)

            if not result.success and (not result.phase1_passed or result.refused):
                # Phase 1 failed or the model refused: result.content holds the
                # security warning or the capped refusal, shown as plain text.
                logger.warning(
                    f"LLM analysis blocked or refused for asset {asset_id}: "
                    f"{result.error_message}"
                )
                return AssetAnalysisResponse(
                    request_id=request_id,
                    asset_id=asset_id,
                    analysis_summary=sanitize_markdown_input(result.content),
                    llm_model_used=result.llm_model_used,
                    timestamp=result.timestamp,
                    phase1_passed=result.phase1_passed,
                    render_as_markdown=False,  # Must display as plain text
                    notice_code=result.notice_code,
                )

            if not result.success:
                # Phase 2 failed or other error
                logger.error(f"LLM analysis failed for asset {asset_id}: {result.error_message}")
                return None

            # Success: Both phases passed
            logger.info(f"LLM analysis successful for asset {asset_id} (both phases passed)")
            return AssetAnalysisResponse(
                request_id=request_id,
                asset_id=asset_id,
                analysis_summary=sanitize_markdown_input(result.content),  # Sanitize LLM output
                llm_model_used=result.llm_model_used,
                timestamp=result.timestamp,
                phase1_passed=True,
                render_as_markdown=True  # Safe to render as markdown
            )

        except Exception as e:
            logger.error(f"Error during LLM analysis for asset {asset_id} (request {request_id}): {e}", exc_info=True)
            return None

    # Add methods for getting asset content (text/data preview) using ws_client
    async def get_metric_view_definition(
        self, asset_fqn: str, ws_client: Optional[WorkspaceClient] = None
    ) -> Optional[Dict[str, Any]]:
        """A metric view's definition: its YAML (``definition``) and the parsed
        spec (``metric_view``: source, filter, joins, dimensions, measures).

        None when the definition can't be fetched; ``metric_view`` is None when
        the YAML can't be parsed, so the raw text can still be shown.
        """
        from src.common.metric_views import parse_metric_view_definition

        definition = await self.get_asset_definition(asset_fqn, AssetType.METRIC, ws_client)
        if definition is None:
            return None
        return {'definition': definition, 'metric_view': parse_metric_view_definition(definition)}

    async def get_asset_definition(
        self, asset_fqn: str, asset_type: AssetType, ws_client: Optional[WorkspaceClient] = None
    ) -> Optional[str]:
        """Fetches the definition (e.g., SQL) for a view or function.

        ``ws_client`` is the requesting user's client (routes pass it, so Unity
        Catalog decides what they may read); without it the manager's own is used.
        """
        definition, _ = await self.get_asset_definition_with_language(asset_fqn, asset_type, ws_client)
        return definition

    async def get_asset_definition_with_language(
        self, asset_fqn: str, asset_type: AssetType, ws_client: Optional[WorkspaceClient] = None
    ) -> tuple[Optional[str], Optional[str]]:
        """The definition of a view, metric view, function or notebook and the
        language it is written in (``sql``, ``python``, ``scala``, ``r``), or
        ``(None, None)`` when it can't be fetched. ``ws_client`` as for
        :meth:`get_asset_definition`."""
        client = self._ws_client if ws_client is None else ws_client
        settings: Settings = get_settings()
        is_demo_mode = settings.APP_DEMO_MODE

        def _load_sample_from_file(sample_filename: str) -> Optional[str]:
            try:
                base_dir = Path(__file__).parent.parent # api/
                file_path = base_dir / "data" / sample_filename
                if file_path.is_file():
                    return file_path.read_text()
                else:
                    logger.warning(f"Sample data file not found: {file_path}")
                    return None
            except Exception as e:
                logger.error(f"Error loading sample data file {sample_filename}: {e}", exc_info=True)
                return None

        def _try_load_sample_for_demo(current_asset_type: AssetType, current_asset_fqn: str, reason_for_fallback: str) -> tuple[Optional[str], Optional[str]]:
            """Attempts to load sample content if in demo mode, logs appropriately."""
            if is_demo_mode:
                logger.info(f"{reason_for_fallback} for asset {current_asset_fqn} (type: {current_asset_type.value}). In demo mode, attempting to load sample content.")
                sample_filename = None
                if current_asset_type == AssetType.VIEW:
                    sample_filename = "sample_view_definition.sql"
                elif current_asset_type == AssetType.FUNCTION:
                    sample_filename = "sample_function_definition.py"
                elif current_asset_type == AssetType.NOTEBOOK:
                    sample_filename = "sample_notebook_definition.py"
                
                if sample_filename:
                    sample_content = _load_sample_from_file(sample_filename)
                    if sample_content:
                        logger.info(f"Returning sample content for {current_asset_type.value} {current_asset_fqn}.")
                        return sample_content, ('sql' if sample_filename.endswith('.sql') else 'python')
                    else:
                        logger.warning(f"Failed to load sample content from {sample_filename} for {current_asset_type.value} {current_asset_fqn} after {reason_for_fallback}.")
                else:
                    logger.warning(f"No sample file defined for asset type {current_asset_type.value} during fallback for {current_asset_fqn}.")
            else:
                logger.info(f"{reason_for_fallback} for asset {current_asset_fqn} (type: {current_asset_type.value}). Not in demo mode, so no sample will be loaded.")
            return None, None

        if not client:
            logger.warning(f"Cannot fetch definition for {asset_fqn}: WorkspaceClient not available.")
            return _try_load_sample_for_demo(asset_type, asset_fqn, "WorkspaceClient not available")
            
        if asset_type not in [AssetType.VIEW, AssetType.METRIC, AssetType.FUNCTION, AssetType.NOTEBOOK]:
            logger.info(f"Definition fetch only supported for VIEW/METRIC/FUNCTION/NOTEBOOK, not {asset_type} ({asset_fqn})")
            return None, None # No sample data for unsupported types in this context
            
        try:
            definition = None
            language = None
            if asset_type in (AssetType.VIEW, AssetType.METRIC):
                 # A metric view's view_definition is its YAML spec
                 table_info = client.tables.get(full_name=asset_fqn)
                 definition = table_info.view_definition
                 language = 'yaml' if asset_type == AssetType.METRIC else 'sql'
            elif asset_type == AssetType.FUNCTION:
                 func_info = client.functions.get(name=asset_fqn)
                 definition = func_info.routine_definition
                 # SQL functions have a SQL body; external ones name their language (e.g. Python)
                 if func_info.routine_body == FunctionInfoRoutineBody.EXTERNAL and func_info.external_language:
                     language = func_info.external_language.lower()
                 else:
                     language = 'sql'
            elif asset_type == AssetType.NOTEBOOK:
                try:
                    logger.info(f"Attempting to export notebook from workspace path: {asset_fqn}")
                    exported = client.workspace.export(asset_fqn, format=ExportFormat.SOURCE)
                    if exported.content is not None:
                        definition = base64.b64decode(exported.content).decode('utf-8', errors='replace')
                        language = _NOTEBOOK_FILE_LANGUAGES.get((exported.file_type or '').lower())
                    logger.info(f"Successfully exported notebook {asset_fqn}.")
                except Exception as nb_export_error:
                    logger.error(f"SDK error exporting notebook {asset_fqn}: {nb_export_error}", exc_info=True)
                    definition = None 

            if definition is not None:
                logger.info(f"Successfully fetched live definition for {asset_type.value} {asset_fqn}.")
                return definition, language
            else:
                # SDK call returned None or notebook export failed
                logger.warning(f"Live definition for {asset_type.value} {asset_fqn} was None or an SDK export/get operation returned None.")
                return _try_load_sample_for_demo(asset_type, asset_fqn, "SDK returned None or export failure")

        except AttributeError as e:
            logger.error(f"AttributeError fetching definition for {asset_fqn} (type: {asset_type}): {e}. Likely SDK object mismatch or issue with returned data structure.")
            return _try_load_sample_for_demo(asset_type, asset_fqn, f"AttributeError: {e}")
        except NotFound:
            logger.warning(f"Asset {asset_fqn} (type: {asset_type.value}) not found by SDK when fetching definition.")
            return _try_load_sample_for_demo(asset_type, asset_fqn, "Asset NotFound by SDK")
        except PermissionDenied:
            logger.warning(f"Permission denied by SDK when fetching definition for {asset_fqn} (type: {asset_type.value}).")
            return _try_load_sample_for_demo(asset_type, asset_fqn, "PermissionDenied by SDK")
        except DatabricksError as de:
            logger.error(f"Databricks SDK error fetching definition for {asset_fqn} (type: {asset_type.value}): {de}", exc_info=True)
            return _try_load_sample_for_demo(asset_type, asset_fqn, f"DatabricksError: {de}")
        except Exception as e:
            logger.error(f"Unexpected error fetching definition for {asset_fqn} (type: {asset_type.value}): {e}", exc_info=True)
            return _try_load_sample_for_demo(asset_type, asset_fqn, f"Unexpected error: {e}")
        
    async def get_table_preview(
        self, table_fqn: str, limit: int = 25, ws_client: Optional[WorkspaceClient] = None
    ) -> Optional[Dict[str, Any]]:
        """Fetches a preview of data from a table (with ``ws_client``, the user's, if given)."""
        client = self._ws_client if ws_client is None else ws_client
        if not client:
            logger.warning(f"Cannot fetch preview for {table_fqn}: WorkspaceClient not available.")
            return None
            
        try:
             # Use ws_client.tables.read - Note: This might require specific permissions
             # and connection setup if running outside Databricks runtime.
             # The exact method might vary based on SDK version and context.
             # This is a conceptual example.
             # Example using a hypothetical direct read or via execute_statement
             # data = self._ws_client.tables.read(name=table_fqn, max_rows=limit)
             # return data.to_dict() # Or format as needed
             
             # --- Attempting preview via sql.execute --- #
            try:
                table_info = client.tables.get(full_name=table_fqn)
                schema = table_info.columns
                formatted_schema = [{"name": col.name, "type": col.type_text, "nullable": col.nullable} for col in schema]
                
                # Try executing a SELECT query
                # Note: This requires ws_client to be configured with appropriate
                # credentials and potentially a host/warehouse for SQL execution.
                # It might fail if only configured for workspace APIs.
                result = client.sql.execute(
                    statement=f"SELECT * FROM {table_fqn} LIMIT {limit}",
                    # warehouse_id="YOUR_WAREHOUSE_ID" # Usually required
                )
                
                # Assuming result.rows gives a list of rows (actual structure might vary)
                data = result.rows if result and hasattr(result, 'rows') else []
                
                # Get total rows (may not be accurate from LIMIT query)
                total_rows = table_info.properties.get("numRows", 0) if table_info.properties else 0
                
                logger.info(f"Successfully fetched preview for {table_fqn} via sql.execute.")
                return {"schema": formatted_schema, "data": data, "total_rows": total_rows}

            except DatabricksError as sql_error:
                 # Specific handling if sql.execute fails (e.g., permissions, config)
                 logger.warning(f"sql.execute failed for {table_fqn}: {sql_error}. Falling back to schema-only.")
                 # Fallback: Return schema only if data fetch fails
                 if 'table_info' in locals(): # Ensure table_info was fetched before error
                      schema = table_info.columns
                      formatted_schema = [{"name": col.name, "type": col.type_text, "nullable": col.nullable} for col in schema]
                      total_rows = table_info.properties.get("numRows", 0) if table_info.properties else 0
                      return {"schema": formatted_schema, "data": [], "total_rows": total_rows}
                 else:
                     raise sql_error # Re-raise if we couldn't even get schema
            except Exception as exec_err:
                 # Catch other potential errors during execution or data processing
                 logger.error(f"Unexpected error during sql.execute or processing for {table_fqn}: {exec_err}", exc_info=True)
                 # Fallback as above
                 if 'table_info' in locals():
                      schema = table_info.columns
                      formatted_schema = [{"name": col.name, "type": col.type_text, "nullable": col.nullable} for col in schema]
                      total_rows = table_info.properties.get("numRows", 0) if table_info.properties else 0
                      return {"schema": formatted_schema, "data": [], "total_rows": total_rows}
                 else:
                    logger.error(f"Could not get schema info for {table_fqn} before execution error.")
                    return None # Return None if schema couldn't be fetched either
            # --- End of sql.execute attempt --- #

        except NotFound:
            logger.warning(f"Table {table_fqn} not found when fetching preview.")
            return None
        except PermissionDenied:
            logger.warning(f"Permission denied when fetching preview for {table_fqn}.")
            return None
        except Exception as e:
            logger.error(f"Error fetching preview for {table_fqn}: {e}", exc_info=True)
            return None
        
    # TODO: Add methods for running automated checks (similar to Compliance)
    # This would involve defining check types, potentially creating/running Databricks jobs
    # and updating the asset status based on results. 

    # --- Implementation of SearchableAsset ---
    def _build_search_index_item(self, review: DataAssetReviewRequestApi) -> Optional[SearchIndexItem]:
        """Build a SearchIndexItem from a DataAssetReviewRequestApi model."""
        return build_review_search_index_item(review)

    def _update_search_index(self, review: DataAssetReviewRequestApi) -> None:
        """Upsert a single review request into the search index."""
        item = self._build_search_index_item(review)
        if item:
            self._notify_index_upsert(item)

    def get_search_index_items(self) -> List[SearchIndexItem]:
        """Fetches data asset review requests and maps them to SearchIndexItem format."""
        logger.info("Fetching data asset review requests for search indexing...")
        items = []
        try:
            # Fetch all review requests (adjust limit if needed)
            reviews_api = self.list_review_requests(limit=10000) # Fetch Pydantic models

            for review in reviews_api:
                item = self._build_search_index_item(review)
                if item:
                    items.append(item)
            logger.info(f"Prepared {len(items)} data asset reviews for search index.")
            return items
        except Exception as e:
            logger.error(f"Error fetching or mapping data asset reviews for search: {e}", exc_info=True)
            return [] # Return empty list on error 