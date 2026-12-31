from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple
import json
import threading
import re
import uuid
import yaml

from databricks.sdk import WorkspaceClient
from pydantic import ValidationError
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy import func

from src.common.timestamps import utc_now
from src.common.instance_identity import (
    INSTANCE_ID_SETTING_KEY,
    INSTANCE_NAME_SETTING_KEY,
    validate_instance_id,
    validate_instance_name,
)
from types import SimpleNamespace

from src.common.config import (
    Settings, canonical_volume_value, is_local_volume_path, resolve_volume,
)
from src.common.sanitization import (
    APP_SHORT_NAME_MAX_LEN,
    APP_TAGLINE_MAX_LEN,
    sanitize_app_display_name,
    validate_branding_url,
    validate_hex_color,
)
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from src.controller.notifications_manager import NotificationsManager
from src.models.notifications import NotificationType, Notification
from src.models.settings import JobCluster, AppRole, AppRoleCreate, AppRoleUpdate, HomeSection, ApprovalEntity
from src.models.workflow_installations import WorkflowInstallation
from src.common.features import (
    get_feature_config, FeatureAccessLevel, get_all_access_levels, APP_FEATURES,
    ACCESS_LEVEL_ORDER, is_known_nav_id, RETIRED_FEATURE_IDS,
)
from src.common.logging import get_logger
from src.common.llm_client import is_model_service_name, log_legacy_target, resolve_llm_target
from src.common.thread_session import ThreadBoundDb, thread_session
from src.common.delivery_mixin import DeliveryMixin
from src.common.api_errors import CodedValueError
from src.repositories.settings_repository import app_role_repo, role_hierarchy_repo
from src.repositories.workflow_installations_repository import workflow_installation_repo
from src.repositories.app_settings_repository import app_settings_repo
from src.db_models.settings import AppRoleDb, NO_ROLE_SENTINEL
from src.repositories.teams_repository import team_repo
from src.repositories.projects_repository import project_repo
from src.db_models.teams import TeamDb, TeamMemberDb
from src.db_models.projects import ProjectDb

logger = get_logger(__name__)


class RoleNavFeatureUnknownError(CodedValueError):
    """A role hides feature ids that don't exist in the feature configuration."""

    code = 'role_nav_feature_unknown'

# Define the path for storing roles configuration
# ROLES_YAML_PATH = Path("api/data/app_roles.yaml")
ROLES_YAML_PATH = Path(__file__).parent.parent / 'data' / 'settings.yaml'

# --- Default Role Definitions --- 

# Define default roles structure.
# Non-Admin roles ship with `assigned_groups` that match the personas in
# src/backend/src/data/test_personas.yaml, so the runtime impersonation flow
# (TEST_USER_TOKEN) lands users in the matching role out of the box. Admin's
# groups still come from APP_ADMIN_DEFAULT_GROUPS so production deployments
# keep full control of who gets admin without depending on this default list.
DEFAULT_ROLES = [
    {"name": "Admin", "description": "Default role: Admin"},
    {
        "name": "Data Governance Officer",
        "description": "Default role: Data Governance Officer",
        "assigned_groups": ["data-governance-officers"],
    },
    {
        "name": "Data Steward",
        "description": "Default role: Data Steward",
        "assigned_groups": ["data-stewards"],
    },
    {
        "name": "Data Consumer",
        "description": "Default role: Data Consumer",
        "assigned_groups": ["data-consumers"],
    },
    {
        "name": "Data Producer",
        "description": "Default role: Data Producer",
        "assigned_groups": ["data-producers"],
    },
    {
        "name": "Security Officer",
        "description": "Default role: Security Officer",
        "assigned_groups": ["security-officers"],
    },
]

# Define desired default permissions for non-Admin roles
# These should be validated against allowed_levels in ensure_default_roles_exist
DEFAULT_ROLE_PERMISSIONS = {
    "Data Governance Officer": {
        'authority-resolution': FeatureAccessLevel.ADMIN,
        'data-domains': FeatureAccessLevel.ADMIN,
        'data-products': FeatureAccessLevel.ADMIN,
        'data-contracts': FeatureAccessLevel.ADMIN,
        'data-catalog': FeatureAccessLevel.ADMIN,
        'teams': FeatureAccessLevel.READ_ONLY,
        'projects': FeatureAccessLevel.READ_ONLY,
        'business-glossary': FeatureAccessLevel.ADMIN,
        # Concepts (Concept Browser) + Enrich (Term Mapping). The DGO is the
        # concept APPROVER/certifier, so ADMIN on both.
        'semantic-models': FeatureAccessLevel.ADMIN,
        'term-mapping': FeatureAccessLevel.ADMIN,
        'compliance': FeatureAccessLevel.ADMIN,
        'access-policies': FeatureAccessLevel.ADMIN,
        'process-workflows': FeatureAccessLevel.READ_ONLY,  # View workflows, Admin manages
        'estate-manager': FeatureAccessLevel.ADMIN,
        'master-data': FeatureAccessLevel.ADMIN,
        'security-features': FeatureAccessLevel.ADMIN,
        'data-asset-reviews': FeatureAccessLevel.ADMIN,
        'catalog-commander': FeatureAccessLevel.FULL,
        'comments': FeatureAccessLevel.READ_WRITE,  # All users can comment
        'compliance-template-values': FeatureAccessLevel.READ_WRITE,  # Fill product compliance fields
    },
    "Data Steward": {
        'authority-resolution': FeatureAccessLevel.READ_WRITE,
        'data-domains': FeatureAccessLevel.READ_WRITE,
        'data-products': FeatureAccessLevel.READ_WRITE,
        'data-contracts': FeatureAccessLevel.READ_WRITE,
        'data-catalog': FeatureAccessLevel.READ_WRITE,
        'teams': FeatureAccessLevel.READ_ONLY,
        'projects': FeatureAccessLevel.READ_ONLY,
        'business-glossary': FeatureAccessLevel.READ_WRITE,
        # Concepts (Concept Browser) + Enrich (Term Mapping). The Data Steward is
        # the concept CURATOR/AUTHOR: create, edit, submit for review, map to
        # assets. READ_WRITE (not ADMIN) so they can't certify or bypass the
        # review gate — that's the DGO/Admin's job.
        'semantic-models': FeatureAccessLevel.READ_WRITE,
        'term-mapping': FeatureAccessLevel.READ_WRITE,
        # #1537: Read/Write also lets stewards run and delete policies, and test LLM checks
        'compliance': FeatureAccessLevel.READ_WRITE,
        'access-policies': FeatureAccessLevel.READ_WRITE,
        'process-workflows': FeatureAccessLevel.READ_ONLY,  # View workflows, Admin manages
        'data-asset-reviews': FeatureAccessLevel.READ_WRITE,
        'catalog-commander': FeatureAccessLevel.READ_ONLY,
        'comments': FeatureAccessLevel.READ_WRITE,  # All users can comment
        'compliance-template-values': FeatureAccessLevel.READ_WRITE,  # Fill product compliance fields
    },
    "Data Consumer": {
        'authority-resolution': FeatureAccessLevel.READ_ONLY,
        'data-domains': FeatureAccessLevel.READ_ONLY,
        'data-products': FeatureAccessLevel.READ_ONLY,
        'data-contracts': FeatureAccessLevel.READ_ONLY,
        'data-catalog': FeatureAccessLevel.READ_ONLY,
        'teams': FeatureAccessLevel.READ_ONLY,
        'projects': FeatureAccessLevel.READ_ONLY,
        'business-glossary': FeatureAccessLevel.READ_ONLY,
        # Consumers browse concepts read-only, incl. those linked to products and
        # contracts (#1957; data/settings.yaml seeds the same).
        'semantic-models': FeatureAccessLevel.READ_ONLY,
        'process-workflows': FeatureAccessLevel.READ_ONLY,  # View workflows, Admin manages
        'catalog-commander': FeatureAccessLevel.READ_ONLY,
        'comments': FeatureAccessLevel.READ_WRITE,  # All users can comment
        'compliance-template-values': FeatureAccessLevel.READ_ONLY,  # View product compliance (read-only)
    },
    "Data Producer": {
        'authority-resolution': FeatureAccessLevel.READ_ONLY,
        'data-domains': FeatureAccessLevel.READ_ONLY,
        'data-products': FeatureAccessLevel.READ_WRITE,
        'data-contracts': FeatureAccessLevel.READ_WRITE,
        'data-catalog': FeatureAccessLevel.READ_ONLY,
        'teams': FeatureAccessLevel.READ_WRITE,
        'projects': FeatureAccessLevel.READ_WRITE,
        'business-glossary': FeatureAccessLevel.READ_ONLY,
        # Producers reference concepts when building products — browse read-only.
        'semantic-models': FeatureAccessLevel.READ_ONLY,
        'process-workflows': FeatureAccessLevel.READ_ONLY,  # View workflows, Admin manages
        'catalog-commander': FeatureAccessLevel.READ_ONLY,
        'comments': FeatureAccessLevel.READ_WRITE,  # All users can comment
        'compliance-template-values': FeatureAccessLevel.READ_WRITE,  # Fill product compliance fields
    },
    "Security Officer": {
        'authority-resolution': FeatureAccessLevel.READ_ONLY,
        'security-features': FeatureAccessLevel.ADMIN,
        'compliance': FeatureAccessLevel.READ_WRITE,
        'access-policies': FeatureAccessLevel.ADMIN,
        # Read the projects and domains the access-policy form scopes a policy to
        'projects': FeatureAccessLevel.READ_ONLY,
        'data-domains': FeatureAccessLevel.READ_ONLY,
        'process-workflows': FeatureAccessLevel.READ_ONLY,  # View workflows, Admin manages
        'data-asset-reviews': FeatureAccessLevel.READ_ONLY,
        'comments': FeatureAccessLevel.READ_WRITE,  # All users can comment
        'compliance-template-values': FeatureAccessLevel.READ_ONLY,  # View product compliance (read-only)
    },
}

class SettingsManager(DeliveryMixin, ThreadBoundDb):
    # DeliveryMixin configuration: app roles are delivered as AppRole files
    DELIVERY_ENTITY_TYPE = "AppRole"

    def __init__(self, db: Session, settings: Settings, workspace_client: Optional[WorkspaceClient] = None):
        """Inject database session, settings, and optional workspace client."""
        self._db = db
        self._settings = settings # Store settings
        self._client = workspace_client
        # Environment default of "Powered by", before any stored override is applied
        self._env_show_powered_by = getattr(settings, 'UI_SHOW_POWERED_BY', True)
        # DATABRICKS_VOLUME as loaded at startup (environment or .env), before any stored
        # override is applied: what clearing the override returns to
        # (in its canonical form, so an old '//Volumes/c/s/v' resolves as a volume)
        self._startup_volume: Optional[str] = canonical_volume_value(
            getattr(settings, 'DATABRICKS_VOLUME', None))
        if self._startup_volume and self._startup_volume != getattr(
                settings, 'DATABRICKS_VOLUME', None):
            self._settings.DATABRICKS_VOLUME = self._startup_volume
        # LLM_ENDPOINT as loaded at startup (the app resource or .env), before any stored
        # override is applied: what clearing the override returns to
        startup_llm = getattr(settings, 'LLM_ENDPOINT', None)
        self._startup_llm_endpoint: Optional[str] = (
            startup_llm.strip() or None if isinstance(startup_llm, str) else None)
        # Available jobs derive from workflows on disk
        self._available_jobs: List[str] = []
        self._installations: Dict[str, WorkflowInstallation] = {}
        self.app_role_repo = app_role_repo
        self._notifications_manager: Optional['NotificationsManager'] = None
        # In-memory role overrides: user_email -> role_id
        self._applied_role_overrides: Dict[str, str] = {}
        # Initialize available jobs from workflow directory
        try:
            from src.controller.jobs_manager import JobsManager
            from src.utils.workspace_deployer import WorkspaceDeployer

            # Initialize WorkspaceDeployer if deployment path is configured
            workspace_deployer = None
            if self._client and self._settings.WORKSPACE_DEPLOYMENT_PATH:
                try:
                    workspace_deployer = WorkspaceDeployer(
                        ws_client=self._client,
                        deployment_path=self._settings.WORKSPACE_DEPLOYMENT_PATH
                    )
                    logger.info(f"WorkspaceDeployer initialized with deployment path: {self._settings.WORKSPACE_DEPLOYMENT_PATH}")
                except Exception as e:
                    logger.warning(f"Failed to initialize WorkspaceDeployer: {e}")

            self._jobs = JobsManager(
                db=self._db,
                ws_client=self._client,
                notifications_manager=self._notifications_manager,
                settings=self._settings,
                workspace_deployer=workspace_deployer
            )
            self._available_jobs = [w["id"] for w in self._jobs.list_available_workflows()]

            # Load installations from database
            self._load_installations_from_db()
        except Exception as e:
            logger.error(f"Error initializing JobsManager: {e}")
            self._jobs = None
            self._available_jobs = []
        
        # Load persisted settings from database (overrides env vars)
        self._load_persisted_settings()
        # Reinitialize deployer in case WORKSPACE_DEPLOYMENT_PATH was loaded from DB
        # after the initial JobsManager creation above
        self._reinitialize_workspace_deployer()

    def _update_instance_identity(self, settings: dict) -> None:
        """Validate and persist ontos_instance_id / ontos_instance_name from a settings payload."""
        # Instance identity: a blank value clears the override and reverts to the
        # env/derived default; otherwise the value is validated and persisted.
        if 'ontos_instance_id' in settings:
            value = validate_instance_id(settings.get('ontos_instance_id'))
            if value:
                app_settings_repo.set(self._db, INSTANCE_ID_SETTING_KEY, value)
                self._settings.ONTOS_INSTANCE_ID = value
            else:
                app_settings_repo.delete(self._db, INSTANCE_ID_SETTING_KEY)
                self._settings.ONTOS_INSTANCE_ID = self._settings.instance_id_default
            logger.info(f"Updated {INSTANCE_ID_SETTING_KEY} to: {self._settings.ONTOS_INSTANCE_ID}")

        if 'ontos_instance_name' in settings:
            value = validate_instance_name(settings.get('ontos_instance_name'))
            if value:
                app_settings_repo.set(self._db, INSTANCE_NAME_SETTING_KEY, value)
                self._settings.ONTOS_INSTANCE_NAME = value
            else:
                app_settings_repo.delete(self._db, INSTANCE_NAME_SETTING_KEY)
                self._settings.ONTOS_INSTANCE_NAME = self._settings.instance_name_default
            logger.info(
                f"Updated {INSTANCE_NAME_SETTING_KEY} to: {self._settings.ONTOS_INSTANCE_NAME}"
            )

    def _load_persisted_settings(self) -> None:
        """Load persisted settings from database and apply to in-memory Settings."""
        try:
            # Load all persisted settings from database
            all_settings = app_settings_repo.get_all(self._db)
            
            # WORKSPACE_DEPLOYMENT_PATH
            if 'WORKSPACE_DEPLOYMENT_PATH' in all_settings and all_settings['WORKSPACE_DEPLOYMENT_PATH'] is not None:
                self._settings.WORKSPACE_DEPLOYMENT_PATH = all_settings['WORKSPACE_DEPLOYMENT_PATH']
                logger.debug(f"Loaded WORKSPACE_DEPLOYMENT_PATH from database: {all_settings['WORKSPACE_DEPLOYMENT_PATH']}")

            # SCHEMA_IMPORT_ASYNC_THRESHOLD (item count at/above which the importer offers a background run)
            if all_settings.get('SCHEMA_IMPORT_ASYNC_THRESHOLD') is not None:
                try:
                    self._settings.SCHEMA_IMPORT_ASYNC_THRESHOLD = int(all_settings['SCHEMA_IMPORT_ASYNC_THRESHOLD'])
                    logger.debug(f"Loaded SCHEMA_IMPORT_ASYNC_THRESHOLD from database: {all_settings['SCHEMA_IMPORT_ASYNC_THRESHOLD']}")
                except (ValueError, TypeError):
                    logger.warning(f"Invalid SCHEMA_IMPORT_ASYNC_THRESHOLD in database: {all_settings['SCHEMA_IMPORT_ASYNC_THRESHOLD']}")

            # SCHEMA_IMPORT_CHILD_LIMIT (Schema Importer per-path fetch cap)
            if all_settings.get('SCHEMA_IMPORT_CHILD_LIMIT') is not None:
                try:
                    self._settings.SCHEMA_IMPORT_CHILD_LIMIT = int(all_settings['SCHEMA_IMPORT_CHILD_LIMIT'])
                    logger.debug(f"Loaded SCHEMA_IMPORT_CHILD_LIMIT from database: {all_settings['SCHEMA_IMPORT_CHILD_LIMIT']}")
                except (ValueError, TypeError):
                    logger.warning(f"Invalid SCHEMA_IMPORT_CHILD_LIMIT in database: {all_settings['SCHEMA_IMPORT_CHILD_LIMIT']}")
            
            # Instance identity overrides (win over env and derived defaults)
            # An invalid stored value (edited by hand in the database) is skipped, as with
            # the other persisted settings, and the env/derived default stays in effect.
            if all_settings.get(INSTANCE_ID_SETTING_KEY):
                try:
                    self._settings.ONTOS_INSTANCE_ID = (
                        validate_instance_id(all_settings[INSTANCE_ID_SETTING_KEY], 'stored')
                        or self._settings.ONTOS_INSTANCE_ID
                    )
                    logger.debug(f"Loaded {INSTANCE_ID_SETTING_KEY} from database")
                except ValueError as e:
                    logger.error(f"Ignoring the stored {INSTANCE_ID_SETTING_KEY}: {e}")
            if all_settings.get(INSTANCE_NAME_SETTING_KEY):
                try:
                    self._settings.ONTOS_INSTANCE_NAME = (
                        validate_instance_name(all_settings[INSTANCE_NAME_SETTING_KEY], 'stored')
                        or self._settings.ONTOS_INSTANCE_NAME
                    )
                    logger.debug(f"Loaded {INSTANCE_NAME_SETTING_KEY} from database")
                except ValueError as e:
                    logger.error(f"Ignoring the stored {INSTANCE_NAME_SETTING_KEY}: {e}")

            # Databricks Unity Catalog settings
            if 'DATABRICKS_CATALOG' in all_settings and all_settings['DATABRICKS_CATALOG']:
                self._settings.DATABRICKS_CATALOG = all_settings['DATABRICKS_CATALOG']
                logger.debug(f"Loaded DATABRICKS_CATALOG from database: {all_settings['DATABRICKS_CATALOG']}")
            
            if 'DATABRICKS_SCHEMA' in all_settings and all_settings['DATABRICKS_SCHEMA']:
                self._settings.DATABRICKS_SCHEMA = all_settings['DATABRICKS_SCHEMA']
                logger.debug(f"Loaded DATABRICKS_SCHEMA from database: {all_settings['DATABRICKS_SCHEMA']}")
            
            if 'DATABRICKS_VOLUME' in all_settings and all_settings['DATABRICKS_VOLUME']:
                # Stored values from before the canonical form (e.g. '//Volumes/c/s/v') are
                # normalised on load, as `_validate_volume_settings` skips unchanged values
                self._settings.DATABRICKS_VOLUME = (
                    canonical_volume_value(all_settings['DATABRICKS_VOLUME'])
                    or all_settings['DATABRICKS_VOLUME'])
                logger.debug(
                    f"Loaded DATABRICKS_VOLUME from database: {self._settings.DATABRICKS_VOLUME}")
            
            # Audit log directory
            if 'APP_AUDIT_LOG_DIR' in all_settings and all_settings['APP_AUDIT_LOG_DIR']:
                self._settings.APP_AUDIT_LOG_DIR = all_settings['APP_AUDIT_LOG_DIR']
                logger.debug(f"Loaded APP_AUDIT_LOG_DIR from database: {all_settings['APP_AUDIT_LOG_DIR']}")
            
            # LLM settings
            if 'LLM_ENABLED' in all_settings and all_settings['LLM_ENABLED'] is not None:
                self._settings.LLM_ENABLED = all_settings['LLM_ENABLED'].lower() == 'true'
                logger.debug(f"Loaded LLM_ENABLED from database: {self._settings.LLM_ENABLED}")
            
            if 'LLM_ENDPOINT' in all_settings and all_settings['LLM_ENDPOINT'] is not None:
                env_endpoint = self._settings.LLM_ENDPOINT
                self._settings.LLM_ENDPOINT = all_settings['LLM_ENDPOINT']
                logger.debug(f"Loaded LLM_ENDPOINT from database: {all_settings['LLM_ENDPOINT']}")
                self._warn_saved_legacy_llm_endpoint(env_endpoint)
            
            if 'LLM_SYSTEM_PROMPT' in all_settings and all_settings['LLM_SYSTEM_PROMPT'] is not None:
                self._settings.LLM_SYSTEM_PROMPT = all_settings['LLM_SYSTEM_PROMPT']
                logger.debug("Loaded LLM_SYSTEM_PROMPT from database")
            
            if 'LLM_DISCLAIMER_TEXT' in all_settings and all_settings['LLM_DISCLAIMER_TEXT'] is not None:
                self._settings.LLM_DISCLAIMER_TEXT = all_settings['LLM_DISCLAIMER_TEXT']
                logger.debug("Loaded LLM_DISCLAIMER_TEXT from database")
            
            # Tag display format setting (stored in DB only, not in Settings model)
            # Valid values: 'short' (default), 'long'
            if 'TAG_DISPLAY_FORMAT' in all_settings and all_settings['TAG_DISPLAY_FORMAT'] is not None:
                logger.debug(f"Loaded TAG_DISPLAY_FORMAT from database: {all_settings['TAG_DISPLAY_FORMAT']}")
            
            # Background job enablement requests
            if 'ALLOW_JOB_ENABLEMENT_REQUESTS' in all_settings and all_settings['ALLOW_JOB_ENABLEMENT_REQUESTS'] is not None:
                self._settings.ALLOW_JOB_ENABLEMENT_REQUESTS = all_settings['ALLOW_JOB_ENABLEMENT_REQUESTS'].lower() == 'true'
                logger.debug(f"Loaded ALLOW_JOB_ENABLEMENT_REQUESTS from database: {self._settings.ALLOW_JOB_ENABLEMENT_REQUESTS}")

            # Write asset descriptions to Unity Catalog
            stored = all_settings.get('UC_DESCRIPTION_WRITEBACK_ENABLED')
            if stored is not None:
                self._settings.UC_DESCRIPTION_WRITEBACK_ENABLED = stored.lower() == 'true'
            stored = all_settings.get('UC_DESCRIPTION_IMPORT_WRITE_LIMIT')
            if stored is not None:
                try:
                    self._settings.UC_DESCRIPTION_IMPORT_WRITE_LIMIT = int(stored)
                except (ValueError, TypeError):
                    logger.warning("Invalid UC_DESCRIPTION_IMPORT_WRITE_LIMIT in database: %s",
                                   stored)

            # Delivery mode settings
            if 'DELIVERY_MODE_DIRECT' in all_settings and all_settings['DELIVERY_MODE_DIRECT'] is not None:
                self._settings.DELIVERY_MODE_DIRECT = all_settings['DELIVERY_MODE_DIRECT'].lower() == 'true'
                logger.debug(f"Loaded DELIVERY_MODE_DIRECT from database: {self._settings.DELIVERY_MODE_DIRECT}")
            
            if 'DELIVERY_MODE_INDIRECT' in all_settings and all_settings['DELIVERY_MODE_INDIRECT'] is not None:
                self._settings.DELIVERY_MODE_INDIRECT = all_settings['DELIVERY_MODE_INDIRECT'].lower() == 'true'
                logger.debug(f"Loaded DELIVERY_MODE_INDIRECT from database: {self._settings.DELIVERY_MODE_INDIRECT}")
            
            if 'DELIVERY_MODE_MANUAL' in all_settings and all_settings['DELIVERY_MODE_MANUAL'] is not None:
                self._settings.DELIVERY_MODE_MANUAL = all_settings['DELIVERY_MODE_MANUAL'].lower() == 'true'
                logger.debug(f"Loaded DELIVERY_MODE_MANUAL from database: {self._settings.DELIVERY_MODE_MANUAL}")
            
            if all_settings.get('GIT_AUTO_COMMIT') is not None:
                self._settings.GIT_AUTO_COMMIT = all_settings['GIT_AUTO_COMMIT'].lower() == 'true'
            if all_settings.get('GIT_AUTO_COMMIT_INTERVAL') is not None:
                try:
                    from src.controller.git_auto_commit import MAX_INTERVAL, MIN_INTERVAL
                    self._settings.GIT_AUTO_COMMIT_INTERVAL = min(
                        max(int(all_settings['GIT_AUTO_COMMIT_INTERVAL']), MIN_INTERVAL), MAX_INTERVAL)
                except (ValueError, TypeError):
                    logger.warning("Invalid GIT_AUTO_COMMIT_INTERVAL in database: %s",
                                   all_settings['GIT_AUTO_COMMIT_INTERVAL'])

            if 'DELIVERY_DIRECT_DRY_RUN' in all_settings and all_settings['DELIVERY_DIRECT_DRY_RUN'] is not None:
                self._settings.DELIVERY_DIRECT_DRY_RUN = all_settings['DELIVERY_DIRECT_DRY_RUN'].lower() == 'true'
                logger.debug(f"Loaded DELIVERY_DIRECT_DRY_RUN from database: {self._settings.DELIVERY_DIRECT_DRY_RUN}")
            
            # Git settings for indirect mode
            if 'GIT_REPO_URL' in all_settings and all_settings['GIT_REPO_URL'] is not None:
                self._settings.GIT_REPO_URL = all_settings['GIT_REPO_URL']
                logger.debug("Loaded GIT_REPO_URL from database")
            
            if 'GIT_BRANCH' in all_settings and all_settings['GIT_BRANCH'] is not None:
                self._settings.GIT_BRANCH = all_settings['GIT_BRANCH']
                logger.debug(f"Loaded GIT_BRANCH from database: {all_settings['GIT_BRANCH']}")
            
            if 'GIT_USERNAME' in all_settings and all_settings['GIT_USERNAME'] is not None:
                self._settings.GIT_USERNAME = all_settings['GIT_USERNAME']
                logger.debug("Loaded GIT_USERNAME from database")
            
            if 'GIT_PASSWORD' in all_settings and all_settings['GIT_PASSWORD'] is not None:
                self._settings.GIT_PASSWORD = all_settings['GIT_PASSWORD']
                logger.debug("Loaded GIT_PASSWORD from database (masked)")
            
            # UI Customization settings
            if 'UI_I18N_ENABLED' in all_settings and all_settings['UI_I18N_ENABLED'] is not None:
                self._settings.UI_I18N_ENABLED = all_settings['UI_I18N_ENABLED'].lower() == 'true'
                logger.debug(f"Loaded UI_I18N_ENABLED from database: {self._settings.UI_I18N_ENABLED}")
            
            if 'UI_CUSTOM_LOGO_URL' in all_settings and all_settings['UI_CUSTOM_LOGO_URL'] is not None:
                if self._usable_stored_image(
                    'UI_CUSTOM_LOGO_URL', all_settings['UI_CUSTOM_LOGO_URL']
                ):
                    self._settings.UI_CUSTOM_LOGO_URL = all_settings['UI_CUSTOM_LOGO_URL']
                    logger.debug("Loaded UI_CUSTOM_LOGO_URL from database")
            
            if 'UI_ABOUT_CONTENT' in all_settings and all_settings['UI_ABOUT_CONTENT'] is not None:
                self._settings.UI_ABOUT_CONTENT = all_settings['UI_ABOUT_CONTENT']
                logger.debug("Loaded UI_ABOUT_CONTENT from database")
            
            if 'UI_CUSTOM_CSS' in all_settings and all_settings['UI_CUSTOM_CSS'] is not None:
                self._settings.UI_CUSTOM_CSS = all_settings['UI_CUSTOM_CSS']
                logger.debug("Loaded UI_CUSTOM_CSS from database")

            # Branding settings (issue #240)
            if 'UI_APP_DISPLAY_NAME' in all_settings and all_settings['UI_APP_DISPLAY_NAME'] is not None:
                self._settings.UI_APP_DISPLAY_NAME = all_settings['UI_APP_DISPLAY_NAME']
                logger.debug("Loaded UI_APP_DISPLAY_NAME from database")

            if 'UI_APP_SHORT_NAME' in all_settings and all_settings['UI_APP_SHORT_NAME'] is not None:
                self._settings.UI_APP_SHORT_NAME = all_settings['UI_APP_SHORT_NAME']
                logger.debug("Loaded UI_APP_SHORT_NAME from database")

            if 'UI_FAVICON_URL' in all_settings and all_settings['UI_FAVICON_URL'] is not None:
                if self._usable_stored_image('UI_FAVICON_URL', all_settings['UI_FAVICON_URL']):
                    self._settings.UI_FAVICON_URL = all_settings['UI_FAVICON_URL']
                    logger.debug("Loaded UI_FAVICON_URL from database")

            for key in self._BRANDING_EXTRA_KEYS:
                if all_settings.get(key) is None:
                    continue
                if key == 'UI_CUSTOM_LOGO_DARK_URL' and not self._usable_stored_image(
                    key, all_settings[key]
                ):
                    continue
                setattr(self._settings, key, all_settings[key])
                logger.debug("Loaded %s from database", key)

            if all_settings.get('UI_SHOW_POWERED_BY') is not None:
                self._settings.UI_SHOW_POWERED_BY = (
                    all_settings['UI_SHOW_POWERED_BY'].lower() == 'true'
                )
                logger.debug("Loaded UI_SHOW_POWERED_BY from database")

            # Connector configurations are now managed via the `connections`
            # table and loaded by ConnectionsManager at startup.

        except Exception as e:
            logger.warning(f"Failed to load persisted settings from database: {e}")

    # --- Role override helpers (in-memory persistence) ---
    def set_applied_role_override_for_user(
        self,
        user_email: Optional[str],
        role_id: Optional[str],
        caller_groups: Optional[List[str]] = None,
        caller_is_admin: bool = False,
        user_username: Optional[str] = None,
    ) -> None:
        """Sets or clears the applied role override for a user.

        When role_id is None, the override is cleared and the user's actual group-based
        permissions are used. This stores state in-memory for the backend process lifetime.

        Defense-in-depth: when caller_is_admin is False, the user must hold the target role:
        a group of caller_groups assigned to it, or the user's email in its assigned_users (#1713).
        Admins retain the impersonation power and may set any role_id. Clearing the override
        (role_id=None) is always allowed.

        Args:
            user_email: target user's email.
            role_id: role identifier to set, or None to clear.
            caller_groups: groups for membership validation (non-admin path). If omitted on
                a non-admin call, validation cannot pass and a PermissionError is raised.
            caller_is_admin: when True, skip membership validation.
            user_username: the user's SCIM userName, matched like the email (#1842).
        """
        if not user_email:
            raise ValueError("User email is required to set role override")
        if role_id is None:
            self._applied_role_overrides.pop(user_email, None)
            return
        role = self.get_app_role(role_id)
        if not role:
            raise ValueError(f"Role with id '{role_id}' not found")

        # Membership validation for non-admin callers
        if not caller_is_admin:
            from src.controller.authorization_manager import normalize_email, role_matches

            group_set = {(g or '').lower() for g in (caller_groups or [])}
            if not role_matches(role, group_set, normalize_email(user_email), user_username):
                raise PermissionError(
                    f"User is not assigned to role '{role.name}' by group or by user"
                )

        self._applied_role_overrides[user_email] = role_id

    def get_applied_role_override_for_user(self, user_email: Optional[str]) -> Optional[str]:
        if not user_email:
            return None
        return self._applied_role_overrides.get(user_email)

    def get_role_override_name_for_user(self, user_email: Optional[str]) -> Optional[str]:
        """Get the role name for a user's applied role override (impersonation).
        
        This combines getting the applied override ID and resolving it to a role name,
        which is needed for authorization checks that expect role names.
        
        Args:
            user_email: User's email address
            
        Returns:
            Role name if user has an active override, None otherwise
        """
        try:
            applied_override_id = self.get_applied_role_override_for_user(user_email)
            if not applied_override_id:
                return None
                
            role = self.get_app_role(applied_override_id)
            return role.name if role else None
        except Exception as e:
            logger.warning(f"Error resolving role override for user {user_email}: {e}")
            return None

    def get_feature_permissions_for_role_id(self, role_id: str) -> Dict[str, FeatureAccessLevel]:
        role = self.get_app_role(role_id)
        if not role:
            raise ValueError(f"Role with id '{role_id}' not found")
        return role.feature_permissions or {}

    def get_canonical_role_for_groups(
        self, user_groups: Optional[List[str]], user_email: Optional[str] = None,
        user_username: Optional[str] = None,
    ) -> Optional[AppRole]:
        """Map a user's groups to the closest configured AppRole.

        Algorithm:
        1) Try direct match via assigned_groups intersection, or the user's email in
           assigned_users (pick highest-weight role).
        2) If no matches, compute effective permissions from groups and choose the role
           whose permissions are closest (minimum sum of absolute level differences per feature).
        3) Heuristic: if any group contains 'admin' (case-insensitive), prefer Admin role by name.
        """
        from src.controller.authorization_manager import (
            normalize_email, role_matches, user_identifiers,
        )

        user_email_norm = normalize_email(user_email)
        if not user_groups and not user_identifiers(user_email_norm, user_username):
            return None

        roles = self.list_app_roles()
        user_group_set = set(user_groups or [])
        user_group_lower = {(g or '').lower() for g in user_group_set}

        # 3) Admin heuristic first for better UX in local dev
        try:
            if any('admin' in g.lower() for g in user_group_set):
                admin = next((r for r in roles if (r.name or '').strip().lower() == 'admin'), None)
                if admin:
                    return admin
        except Exception:
            pass

        # 1) Direct group match
        best_role: Optional[AppRole] = None
        best_weight = -1
        for role in roles:
            try:
                if not role_matches(role, user_group_lower, user_email_norm, user_username):
                    continue
                weight = sum(ACCESS_LEVEL_ORDER.get(level, 0) for level in (role.feature_permissions or {}).values())
                if weight > best_weight:
                    best_weight = weight
                    best_role = role
            except Exception:
                continue
        if best_role:
            return best_role
        # Without groups there is nothing to compare; an email only counts by direct match
        if not user_group_set:
            return None

        # 2) Distance-based fallback using effective permissions
        try:
            from src.controller.authorization_manager import AuthorizationManager
            auth = AuthorizationManager(self)
            effective = auth.get_user_effective_permissions(
                list(user_group_set), user_email=user_email, user_username=user_username,
            )
            # Normalize feature set
            feature_ids = set(get_feature_config().keys())
            def level_of(perms: Dict[str, FeatureAccessLevel], fid: str) -> int:
                return ACCESS_LEVEL_ORDER.get(perms.get(fid, FeatureAccessLevel.NONE), 0)

            best_role = None
            best_distance = 10**9
            for role in roles:
                role_perms = role.feature_permissions or {}
                # Compute Manhattan distance across features
                distance = 0
                for fid in feature_ids:
                    distance += abs(level_of(role_perms, fid) - level_of(effective, fid))
                if distance < best_distance:
                    best_distance = distance
                    best_role = role
            return best_role
        except Exception:
            return None

    def set_notifications_manager(self, notifications_manager: 'NotificationsManager') -> None:
        self._notifications_manager = notifications_manager

    def _load_installations_from_db(self):
        """Load workflow installations from database into memory."""
        try:
            db_installations = workflow_installation_repo.get_all(self._db)
            for db_inst in db_installations:
                # Deserialize last_job_state from JSON if present
                last_job_state = None
                if db_inst.last_job_state:
                    try:
                        last_job_state = json.loads(db_inst.last_job_state)
                    except json.JSONDecodeError:
                        logger.warning(f"Invalid JSON in last_job_state for workflow {db_inst.workflow_id}")

                installation = WorkflowInstallation(
                    id=db_inst.id,
                    workflow_id=db_inst.workflow_id,
                    name=db_inst.name,
                    job_id=db_inst.job_id,
                    workspace_id=db_inst.workspace_id,
                    status=db_inst.status,
                    installed_at=db_inst.installed_at,
                    updated_at=db_inst.updated_at
                )
                self._installations[db_inst.workflow_id] = installation

            logger.debug(f"Loaded {len(self._installations)} workflow installations from database")
        except Exception as e:
            logger.error(f"Error loading installations from database: {e}")

    def ensure_default_roles_exist(self):
        """Checks if default roles exist and creates them if necessary."""
        try:
            existing_roles_count = self.get_app_roles_count()
            if existing_roles_count > 0:
                logger.info(f"Found {existing_roles_count} existing roles. Skipping default role creation.")
                return

            logger.info("No existing roles found. Creating default roles...")
            
            # Try to load role defaults from YAML; generate file from in-code defaults if missing
            roles_from_yaml: List[Dict[str, Any]] = []
            try:
                if ROLES_YAML_PATH.exists():
                    with open(ROLES_YAML_PATH, 'r') as f:
                        raw = yaml.safe_load(f) or {}
                        if isinstance(raw, dict) and 'roles' in raw and isinstance(raw['roles'], list):
                            roles_from_yaml = raw['roles']
                        elif isinstance(raw, list):
                            roles_from_yaml = raw
                        else:
                            logger.warning(f"Unsupported YAML structure in {ROLES_YAML_PATH}. Expected list or {'roles': [...]}.")
                else:
                    # Build YAML from current in-code defaults on first run
                    logger.info(f"Roles YAML not found at {ROLES_YAML_PATH}. Creating with default roles...")
                    try:
                        ROLES_YAML_PATH.parent.mkdir(parents=True, exist_ok=True)
                        # Start with names/descriptions
                        generated_roles: List[Dict[str, Any]] = []
                        for role_def in DEFAULT_ROLES:
                            name = role_def.get('name')
                            base: Dict[str, Any] = {
                                'name': name,
                                'description': role_def.get('description'),
                            }
                            # Propagate group bindings declared on the in-code defaults
                            # (e.g. data-producers -> Data Producer) so the generated
                            # YAML matches the canned test personas out of the box.
                            default_groups = role_def.get('assigned_groups')
                            if default_groups:
                                base['assigned_groups'] = list(default_groups)
                            # Only include non-admin explicit permissions; admin will be expanded at runtime
                            if name != 'Admin':
                                base['feature_permissions'] = {
                                    feat_id: DEFAULT_ROLE_PERMISSIONS.get(name, {}).get(feat_id, FeatureAccessLevel.NONE).value
                                    for feat_id in DEFAULT_ROLE_PERMISSIONS.get(name, {})
                                }
                                # Default home sections per role (mirrors in-code defaults)
                                if name == 'Data Consumer':
                                    base['home_sections'] = [HomeSection.DISCOVERY.value]
                                elif name == 'Data Producer':
                                    base['home_sections'] = [HomeSection.DATA_CURATION.value, HomeSection.DISCOVERY.value]
                                elif name in ("Data Steward", "Security Officer", "Data Governance Officer"):
                                    base['home_sections'] = [HomeSection.REQUIRED_ACTIONS.value, HomeSection.DISCOVERY.value]
                                else:
                                    base['home_sections'] = [HomeSection.DISCOVERY.value]
                                # Default approval privileges per role
                                if name == 'Data Governance Officer':
                                    base['approval_privileges'] = {
                                        'DOMAINS': True,
                                        'CONTRACTS': True,
                                        'PRODUCTS': True,
                                        'BUSINESS_TERMS': True,
                                        'ASSET_REVIEWS': True,
                                    }
                                elif name == 'Data Steward':
                                    base['approval_privileges'] = {
                                        'CONTRACTS': True,
                                        'PRODUCTS': True,
                                        'ASSET_REVIEWS': True,
                                    }
                            generated_roles.append(base)

                        with open(ROLES_YAML_PATH, 'w') as f:
                            yaml.safe_dump({'roles': generated_roles}, f, sort_keys=False)
                        roles_from_yaml = generated_roles
                        logger.info(f"Created default roles YAML at {ROLES_YAML_PATH}")
                    except Exception as gen_e:
                        logger.error(f"Failed creating roles YAML at {ROLES_YAML_PATH}: {gen_e}")
            except Exception as yaml_e:
                logger.error(f"Failed reading roles YAML at {ROLES_YAML_PATH}: {yaml_e}")

            # Parse Admin Groups
            admin_groups = []
            try:
                groups_json = self._settings.APP_ADMIN_DEFAULT_GROUPS # Use self._settings
                if groups_json:
                    admin_groups = json.loads(groups_json)
                    if not isinstance(admin_groups, list):
                        logger.warning(f"APP_ADMIN_DEFAULT_GROUPS ({groups_json}) is not a valid JSON list. Defaulting Admin role to no groups.")
                        admin_groups = []
                else:
                    logger.info("APP_ADMIN_DEFAULT_GROUPS is not set. Defaulting Admin role to no groups.")
            except json.JSONDecodeError:
                logger.warning(f"Could not parse APP_ADMIN_DEFAULT_GROUPS JSON: '{self._settings.APP_ADMIN_DEFAULT_GROUPS}'. Defaulting Admin role to no groups.")
                admin_groups = []
            
            logger.info(f"Using default admin groups for 'Admin' role: {admin_groups}")
            all_features_config = get_feature_config() # Get the full config
            logger.info(f"Found features: {list(all_features_config.keys())}")

            roles_to_apply: List[Dict[str, Any]] = roles_from_yaml if roles_from_yaml else DEFAULT_ROLES

            for role_def in roles_to_apply:
                role_data = role_def.copy()
                role_name = role_data["name"]
                
                if role_name == "Admin":
                    role_data["is_admin"] = True
                    role_data["assigned_groups"] = role_data.get("assigned_groups") or admin_groups
                    # If YAML provided explicit permissions, honor them; otherwise grant Admin to all features
                    provided_perms = role_data.get("feature_permissions") or {}
                    if provided_perms:
                        final_permissions: Dict[str, FeatureAccessLevel] = {}
                        for feat_id, lvl in provided_perms.items():
                            if feat_id not in all_features_config:
                                logger.warning(f"Unknown feature id '{feat_id}' in Admin permissions from YAML; skipping")
                                continue
                            try:
                                lvl_enum = FeatureAccessLevel(lvl)
                            except Exception:
                                logger.warning(f"Invalid access level '{lvl}' for feature '{feat_id}' in Admin YAML; using NONE")
                                lvl_enum = FeatureAccessLevel.NONE
                            allowed_levels = all_features_config[feat_id].get('allowed_levels', [])
                            final_permissions[feat_id] = lvl_enum if lvl_enum in allowed_levels else FeatureAccessLevel.NONE
                        role_data["feature_permissions"] = final_permissions
                    else:
                        role_data["feature_permissions"] = {
                            feat_id: FeatureAccessLevel.ADMIN
                            for feat_id in all_features_config
                        }
                    logger.info(f"Assigning default ADMIN permissions to Admin role for features: {list(all_features_config.keys())}")
                    # Default home sections for Admin
                    role_data["home_sections"] = [
                        HomeSection.REQUIRED_ACTIONS,
                        HomeSection.DATA_CURATION,
                        HomeSection.DISCOVERY,
                    ] if not role_data.get("home_sections") else [HomeSection(s) if not isinstance(s, HomeSection) else s for s in role_data.get("home_sections", [])]
                    # Default approval privileges: all true
                    role_data["approval_privileges"] = role_data.get("approval_privileges") or {
                        "DOMAINS": True,
                        "CONTRACTS": True,
                        "PRODUCTS": True,
                        "BUSINESS_TERMS": True,
                        "ASSET_REVIEWS": True,
                    }
                else:
                    role_data["assigned_groups"] = role_data.get("assigned_groups") or []
                    # Prefer permissions from YAML when provided; otherwise fall back to in-code defaults
                    provided_perms = role_data.get("feature_permissions") or {}
                    if provided_perms:
                        # Normalize provided perms to enums
                        desired_permissions = {}
                        for feat_id, lvl in provided_perms.items():
                            try:
                                desired_permissions[feat_id] = FeatureAccessLevel(lvl) if not isinstance(lvl, FeatureAccessLevel) else lvl
                            except Exception:
                                logger.warning(f"Invalid access level '{lvl}' for feature '{feat_id}' in role '{role_name}' from YAML; using NONE")
                                desired_permissions[feat_id] = FeatureAccessLevel.NONE
                    else:
                        desired_permissions = DEFAULT_ROLE_PERMISSIONS.get(role_name, {})
                    final_permissions = {}
                    for feat_id, feature_config in all_features_config.items():
                        desired_level = desired_permissions.get(feat_id, FeatureAccessLevel.NONE)
                        allowed_levels = feature_config.get('allowed_levels', [])

                        if desired_level in allowed_levels:
                            final_permissions[feat_id] = desired_level
                            continue

                        # Fallback path: the desired level (often the implicit
                        # NONE for features the YAML doesn't mention) is not in
                        # this feature's allowed_levels. Prefer NONE when it's
                        # accepted, otherwise pick the lowest allowed level so
                        # the seeder never produces a payload its own validator
                        # would reject. Features like `process-workflows` and
                        # `access-grants` are part of the baseline UX and have
                        # NONE removed from their allowed_levels; defaulting
                        # them to READ_ONLY matches the intended baseline.
                        if FeatureAccessLevel.NONE in allowed_levels:
                            fallback_level = FeatureAccessLevel.NONE
                        else:
                            fallback_level = min(
                                allowed_levels,
                                key=lambda lvl: ACCESS_LEVEL_ORDER.get(lvl, 0),
                            )
                        final_permissions[feat_id] = fallback_level
                        if desired_level != FeatureAccessLevel.NONE or fallback_level != FeatureAccessLevel.NONE:
                            allowed_str = [lvl.value for lvl in allowed_levels]
                            logger.warning(
                                f"Desired default permission '{desired_level.value}' for role '{role_name}' "
                                f"on feature '{feat_id}' is not allowed (Allowed: {allowed_str}). "
                                f"Falling back to '{fallback_level.value}'."
                            )

                    role_data["feature_permissions"] = final_permissions
                    logger.info(f"Assigning default permissions for role '{role_name}': { {k: v.value for k,v in final_permissions.items()} }")

                    # Default home sections per role
                    if role_data.get("home_sections"):
                        role_data["home_sections"] = [HomeSection(s) if not isinstance(s, HomeSection) else s for s in role_data.get("home_sections", [])]
                    else:
                        if role_name == "Data Consumer":
                            role_data["home_sections"] = [HomeSection.DISCOVERY]
                        elif role_name == "Data Producer":
                            role_data["home_sections"] = [HomeSection.DATA_CURATION, HomeSection.DISCOVERY]
                        elif role_name in ("Data Steward", "Security Officer", "Data Governance Officer"):
                            role_data["home_sections"] = [HomeSection.REQUIRED_ACTIONS, HomeSection.DISCOVERY]
                        else:
                            role_data["home_sections"] = [HomeSection.DISCOVERY]

                    # Default approval privileges per role
                    if role_data.get("approval_privileges") is not None:
                        # Keep as provided (Pydantic can coerce keys to enums)
                        role_data["approval_privileges"] = role_data.get("approval_privileges")
                    else:
                        if role_name == "Data Governance Officer":
                            role_data["approval_privileges"] = {
                                "DOMAINS": True,
                                "CONTRACTS": True,
                                "PRODUCTS": True,
                                "BUSINESS_TERMS": True,
                                "ASSET_REVIEWS": True,
                            }
                        elif role_name == "Data Steward":
                            role_data["approval_privileges"] = {
                                "CONTRACTS": True,
                                "PRODUCTS": True,
                                "ASSET_REVIEWS": True,
                            }
                        else:
                            role_data["approval_privileges"] = {}

                logger.debug(f"Final permissions data for role '{role_name}': {role_data['feature_permissions']}")

                try:
                    role_create_model = AppRoleCreate(**role_data)
                    self.create_app_role(role=role_create_model) # Use self.create_app_role
                    logger.info(f"Successfully created default role: {role_name}")
                except Exception as e:
                    # Log the specific role data that failed validation/creation
                    logger.error(f"Failed to create default role {role_name} with data {role_data}: {e}", exc_info=True)
                    # Should we raise here to prevent startup? Probably yes.
                    raise RuntimeError(f"Failed to create default role {role_name}. Halting startup.") from e
            
            # Set up default role hierarchy after all roles are created
            self._setup_default_role_hierarchy()
            logger.info("Default role hierarchy configured.")

        except SQLAlchemyError as e:
            logger.error(f"Database error during default role check/creation: {e}", exc_info=True)
            self._db.rollback() # Rollback on DB error
            raise RuntimeError("Failed during default role creation due to database error.")
        except Exception as e:
            logger.error(f"Unexpected error during default role check/creation: {e}", exc_info=True)
            raise # Re-raise other unexpected errors

    def upgrade_admin_role_for_new_features(self):
        """Idempotent migration: ensure the built-in Admin role has ADMIN on every feature.

        Runs on startup. When new feature IDs are added to ``APP_FEATURES`` (e.g.,
        the ``settings-*`` sub-page permissions introduced by the Settings
        permissions refactor), the existing Admin role in the database will be
        missing entries for them. This method backfills those entries with
        ``FeatureAccessLevel.ADMIN`` so administrators don't need to manually
        re-grant access after every release.

        Only the built-in Admin role (``is_admin=True``) is touched. Non-admin
        roles are left untouched so their explicit grants are preserved — admins
        must explicitly delegate the new sub-permissions.
        """
        try:
            all_features_config = get_feature_config()
            roles_db = self.app_role_repo.get_all_roles(db=self._db)
            updated_count = 0

            for role_db in roles_db:
                if not getattr(role_db, 'is_admin', False):
                    continue
                try:
                    existing_perms_raw = json.loads(getattr(role_db, 'feature_permissions', '{}') or '{}')
                except Exception:
                    logger.warning(
                        "Admin role '%s' has unparseable feature_permissions; resetting to ADMIN on all features.",
                        role_db.name,
                    )
                    existing_perms_raw = {}

                existing_perms: Dict[str, str] = {
                    k: v for k, v in existing_perms_raw.items() if isinstance(k, str) and isinstance(v, str)
                }
                missing_ids = [
                    feat_id for feat_id in all_features_config.keys()
                    if feat_id not in existing_perms
                ]
                if not missing_ids:
                    continue

                for feat_id in missing_ids:
                    allowed_levels = all_features_config[feat_id].get('allowed_levels', [])
                    target = FeatureAccessLevel.ADMIN if FeatureAccessLevel.ADMIN in allowed_levels else (
                        allowed_levels[-1] if allowed_levels else FeatureAccessLevel.NONE
                    )
                    existing_perms[feat_id] = target.value

                role_db.feature_permissions = json.dumps(existing_perms)
                self._db.add(role_db)
                updated_count += 1
                logger.info(
                    "Backfilled Admin role '%s' with ADMIN on %d new feature ids: %s",
                    role_db.name, len(missing_ids), missing_ids,
                )

            if updated_count > 0:
                self._db.flush()
                logger.info("Upgraded %d Admin role(s) with new feature permissions.", updated_count)
            else:
                logger.info("No Admin roles needed upgrade for new feature permissions.")

        except SQLAlchemyError as e:
            logger.error(f"Database error during Admin role upgrade: {e}", exc_info=True)
            self._db.rollback()
        except Exception as e:
            logger.error(f"Unexpected error during Admin role upgrade: {e}", exc_info=True)

    def _setup_default_role_hierarchy(self):
        """Sets up the default role request/approval hierarchy.
        
        Default hierarchy:
        - Data Consumer: Requestable by users with no role (__NO_ROLE__), approved by Admin, Data Steward
        - Data Producer: Requestable by Data Consumer, approved by Admin, Data Governance Officer
        - Data Steward: Requestable by Data Producer, approved by Admin, Data Governance Officer
        - Data Governance Officer: Requestable by Data Steward, approved by Admin
        - Security Officer: Requestable by Data Steward, approved by Admin
        - Admin: Requestable by Data Governance Officer, approved by Admin (self-approval for existing admins)
        """
        try:
            # Get all roles by name
            roles_by_name = {}
            for role in self.list_app_roles():
                roles_by_name[role.name] = str(role.id)
            
            if not roles_by_name:
                logger.warning("No roles found to set up hierarchy")
                return
            
            admin_id = roles_by_name.get("Admin")
            consumer_id = roles_by_name.get("Data Consumer")
            producer_id = roles_by_name.get("Data Producer")
            steward_id = roles_by_name.get("Data Steward")
            dgo_id = roles_by_name.get("Data Governance Officer")
            security_id = roles_by_name.get("Security Officer")
            
            # Define hierarchy: role_id -> (requestable_by_role_ids, approver_role_ids)
            # Use NO_ROLE_SENTINEL for "no role required"
            hierarchy = {}
            
            # Data Consumer: Requestable by users with no role, approved by Admin and Data Steward
            if consumer_id:
                requestable_by = [NO_ROLE_SENTINEL]
                approvers = [admin_id] if admin_id else []
                if steward_id:
                    approvers.append(steward_id)
                hierarchy[consumer_id] = (requestable_by, approvers)
            
            # Data Producer: Requestable by Data Consumer, approved by Admin and DGO
            if producer_id:
                requestable_by = [consumer_id] if consumer_id else []
                approvers = [admin_id] if admin_id else []
                if dgo_id:
                    approvers.append(dgo_id)
                hierarchy[producer_id] = (requestable_by, approvers)
            
            # Data Steward: Requestable by Data Producer, approved by Admin and DGO
            if steward_id:
                requestable_by = [producer_id] if producer_id else []
                approvers = [admin_id] if admin_id else []
                if dgo_id:
                    approvers.append(dgo_id)
                hierarchy[steward_id] = (requestable_by, approvers)
            
            # Data Governance Officer: Requestable by Data Steward, approved by Admin
            if dgo_id:
                requestable_by = [steward_id] if steward_id else []
                approvers = [admin_id] if admin_id else []
                hierarchy[dgo_id] = (requestable_by, approvers)
            
            # Security Officer: Requestable by Data Steward, approved by Admin
            if security_id:
                requestable_by = [steward_id] if steward_id else []
                approvers = [admin_id] if admin_id else []
                hierarchy[security_id] = (requestable_by, approvers)
            
            # Admin: Requestable by DGO, approved by Admin (existing admins can approve)
            if admin_id:
                requestable_by = [dgo_id] if dgo_id else []
                approvers = [admin_id]
                hierarchy[admin_id] = (requestable_by, approvers)
            
            # Apply hierarchy
            for role_id, (requestable_by, approvers) in hierarchy.items():
                # Filter out None values
                requestable_by = [r for r in requestable_by if r]
                approvers = [a for a in approvers if a]
                
                if requestable_by:
                    role_hierarchy_repo.set_requestable_by_roles(self._db, role_id, requestable_by)
                    logger.debug(f"Set requestable_by for role {role_id}: {requestable_by}")
                
                if approvers:
                    role_hierarchy_repo.set_approver_roles(self._db, role_id, approvers)
                    logger.debug(f"Set approvers for role {role_id}: {approvers}")
            
            logger.info(f"Default role hierarchy set up for {len(hierarchy)} roles")
            
        except Exception as e:
            logger.error(f"Error setting up default role hierarchy: {e}", exc_info=True)
            # Don't fail startup, just log the error

    def ensure_default_team_and_project(self):
        """Ensures default 'Admin Team' and 'Admin Project' exist for admin users."""
        try:
            # Check if Admin Team already exists
            admin_team = team_repo.get_by_name(self._db, name="Admin Team")
            
            if not admin_team:
                # The admin groups' entries get the Admin role override, stored by role id
                # (#1453). Without the role there is nothing to store yet: the team (and its
                # project) is created at a later startup, once the role exists, instead of
                # being saved without the override for good.
                admin_role = self.app_role_repo.get_by_name(db=self._db, name='Admin')
                if admin_role is None:
                    logger.warning(
                        "No 'Admin' app role yet; the Admin Team and Admin Project are created "
                        "at a later startup, once it exists."
                    )
                    return
                logger.info("No 'Admin Team' found. Creating default admin team...")
                
                # Parse admin groups from environment
                admin_groups = []
                try:
                    groups_json = self._settings.APP_ADMIN_DEFAULT_GROUPS
                    if groups_json:
                        admin_groups = json.loads(groups_json)
                        if not isinstance(admin_groups, list):
                            logger.warning(f"APP_ADMIN_DEFAULT_GROUPS is not a valid JSON list. Creating team without members.")
                            admin_groups = []
                except (json.JSONDecodeError, AttributeError):
                    logger.info("Could not parse APP_ADMIN_DEFAULT_GROUPS. Creating team without initial members.")
                    admin_groups = []
                
                # Create Admin Team directly as DB object (tags managed separately)
                admin_team = TeamDb(
                    name='Admin Team',
                    title='Default Administrator Team',
                    description='Auto-created team for system administrators',
                    extra_metadata='{}',
                    created_by='system@startup.ucapp',
                    updated_by='system@startup.ucapp'
                )
                self._db.add(admin_team)
                self._db.flush()
                logger.info(f"Created Admin Team with id: {admin_team.id}")
                
                # Add admin groups as team members
                # Trimmed: the role lookup matches lower(trim()), which drops spaces only
                for group_name in [str(g).strip() for g in admin_groups if g and str(g).strip()]:
                    try:
                        member = TeamMemberDb(
                            team_id=admin_team.id,
                            member_type='group',
                            member_identifier=group_name,
                            app_role_override_id=admin_role.id,
                            added_by='system@startup.ucapp'
                        )
                        self._db.add(member)
                        logger.info(f"Added admin group '{group_name}' to Admin Team")
                    except Exception as e:
                        logger.warning(f"Failed to add group '{group_name}' to Admin Team: {e}")
                
                self._db.flush()
            else:
                logger.info(f"Admin Team already exists with id: {admin_team.id}")
            
            # Check if Admin Project already exists
            admin_project = project_repo.get_by_name(self._db, name="Admin Project")
            
            if not admin_project:
                logger.info("No 'Admin Project' found. Creating default admin project...")
                
                # Create Admin Project directly as DB object (tags managed separately)
                admin_project = ProjectDb(
                    name='Admin Project',
                    title='Default Administrator Project',
                    description='Auto-created project for system administrators',
                    owner_team_id=admin_team.id,
                    project_type='TEAM',
                    extra_metadata='{}',
                    created_by='system@startup.ucapp',
                    updated_by='system@startup.ucapp'
                )
                self._db.add(admin_project)
                self._db.flush()
                logger.info(f"Created Admin Project with id: {admin_project.id}")
                
                # Assign Admin Team to Admin Project
                try:
                    project_repo.assign_team(
                        db=self._db,
                        project_id=admin_project.id,
                        team_id=admin_team.id,
                        assigned_by='system@startup.ucapp'
                    )
                    logger.info(f"Assigned Admin Team to Admin Project")
                except Exception as e:
                    logger.warning(f"Failed to assign Admin Team to Admin Project: {e}")
                
                self._db.flush()
            else:
                logger.info(f"Admin Project already exists with id: {admin_project.id}")
            
            logger.info("Default team and project setup completed successfully")
            
        except SQLAlchemyError as e:
            logger.error(f"Database error during default team/project setup: {e}", exc_info=True)
            self._db.rollback()
            raise RuntimeError("Failed during default team/project creation due to database error.")
        except Exception as e:
            logger.error(f"Unexpected error during default team/project setup: {e}", exc_info=True)
            raise

    def get_job_clusters(self) -> List[JobCluster]:
        """Deprecated: listing clusters is slow; return empty list."""
        return []
        # TODO: This call is too slow and blocks the entire call to get_settings, need to fix this
        # clusters = self._client.clusters.list()
        # return [
        #     JobCluster(
        #         id=cluster.cluster_id,
        #         name=cluster.cluster_name,
        #         node_type_id=cluster.node_type_id,
        #         autoscale=bool(cluster.autoscale),
        #         min_workers=cluster.autoscale.min_workers if cluster.autoscale else cluster.num_workers,
        #         max_workers=cluster.autoscale.max_workers if cluster.autoscale else cluster.num_workers
        #     )
        #     for cluster in clusters
        # ]

    # --- Documentation Methods ---

    def _get_docs_directory(self) -> 'Path':
        """Get the path to the documentation directory."""
        from pathlib import Path
        # Navigate from settings_manager.py to docs/
        # __file__ = src/backend/src/controller/settings_manager.py
        # .parent.parent.parent.parent = src/
        return Path(__file__).parent.parent.parent.parent / "docs"

    def _load_docs_registry(self) -> Dict[str, Any]:
        """Load the documentation registry from docs.yaml."""
        import yaml

        docs_dir = self._get_docs_directory()
        registry_path = docs_dir / "docs.yaml"

        if not registry_path.exists():
            logger.error(f"Documentation registry not found at: {registry_path}")
            return {}

        try:
            with open(registry_path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)
                return data.get('documents', {})
        except Exception as e:
            logger.error(f"Error loading documentation registry: {e}")
            return {}

    def get_available_docs(self) -> Dict[str, Dict[str, Any]]:
        """Get all available markdown documentation files from registry.

        Returns:
            Dict mapping doc keys to metadata (title, description, file, path)
        """
        docs_dir = self._get_docs_directory()

        # Load document definitions from YAML
        available_docs = self._load_docs_registry()

        # Validate that all files exist and add resolved paths
        result = {}
        for doc_key, doc_info in available_docs.items():
            doc_path = docs_dir / doc_info["file"]
            if doc_path.exists():
                result[doc_key] = {
                    **doc_info,
                    "path": str(doc_path.resolve())
                }
            else:
                logger.warning(f"Documentation file '{doc_info['file']}' not found at: {doc_path}")

        return result

    def get_documentation_content(self, doc_name: str) -> Dict[str, Any]:
        """Get specific documentation file content by name.

        Args:
            doc_name: Documentation key from registry

        Returns:
            Dict with name, title, description, content, and optional category

        Raises:
            ValueError: If doc_name not found in registry
            FileNotFoundError: If doc file doesn't exist
        """
        from pathlib import Path

        available_docs = self.get_available_docs()

        if doc_name not in available_docs:
            raise ValueError(
                f"Documentation '{doc_name}' not found. Available: {', '.join(available_docs.keys())}"
            )

        doc_info = available_docs[doc_name]
        doc_path = Path(doc_info["path"])

        logger.debug(f"Loading documentation '{doc_name}' from: {doc_path}")

        try:
            content = doc_path.read_text(encoding="utf-8")
            logger.info(f"Successfully loaded '{doc_name}' ({len(content)} chars)")

            result = {
                "name": doc_name,
                "title": doc_info["title"],
                "description": doc_info["description"],
                "content": content
            }
            # Include optional category field if present
            if "category" in doc_info:
                result["category"] = doc_info["category"]
            return result
        except Exception as e:
            logger.error(f"Error reading documentation '{doc_name}': {e}")
            raise

    def extract_database_schema(self) -> Dict[str, Any]:
        """Extract database schema from SQLAlchemy models for ERD visualization.

        Returns:
            Dict with 'tables' and 'relationships' keys for schema visualization.
            Each table may include a 'description' from the model's docstring or __erd_doc__.
        """
        from src.common.database import Base

        tables = []
        relationships = []

        # Build table name -> mapped class for docstrings (ORM models only; association tables have no mapper)
        table_name_to_class: Dict[str, type] = {}
        for mapper in Base.registry.mappers:
            for t in mapper.tables:
                if t.name not in table_name_to_class:
                    table_name_to_class[t.name] = mapper.class_

        def _table_description(table_name: str) -> Optional[str]:
            cls = table_name_to_class.get(table_name)
            if not cls:
                return None
            doc = getattr(cls, "__erd_doc__", None)
            if doc is not None and isinstance(doc, str):
                return doc.strip() or None
            if cls.__doc__:
                return cls.__doc__.strip() or None
            return None

        logger.info(f"Introspecting database schema. Found {len(Base.metadata.tables)} tables.")

        # Iterate through all tables in metadata
        for table_name, table in Base.metadata.tables.items():
            columns = []

            # Extract column information
            for column in table.columns:
                # Check if column has foreign keys
                fk_info = None
                if column.foreign_keys:
                    fk = list(column.foreign_keys)[0]  # Get first FK if multiple
                    fk_info = {
                        'target_table': fk.column.table.name,
                        'target_column': fk.column.name
                    }

                columns.append({
                    'name': column.name,
                    'type': str(column.type),
                    'primary_key': column.primary_key,
                    'nullable': column.nullable,
                    'foreign_key': fk_info
                })

            table_entry: Dict[str, Any] = {
                'id': table_name,
                'name': table_name,
                'columns': columns
            }
            description = _table_description(table_name)
            if description:
                table_entry['description'] = description
            tables.append(table_entry)

            # Extract foreign key relationships for edges
            for fk_constraint in table.foreign_key_constraints:
                # Get the referred table
                referred_table = fk_constraint.referred_table.name

                relationships.append({
                    'id': f"{table_name}_{referred_table}_{len(relationships)}",
                    'source': table_name,
                    'target': referred_table,
                    'columns': list(fk_constraint.column_keys)
                })

        logger.info(f"Schema introspection complete. Tables: {len(tables)}, Relationships: {len(relationships)}")

        return {
            'tables': tables,
            'relationships': relationships
        }

    def list_available_workflows(self) -> list:
        """Delegate to JobsManager to list available workflows."""
        if getattr(self, '_jobs', None):
            return self._jobs.list_available_workflows()
        return []

    @property
    def uc_description_writeback_enabled(self) -> bool:
        """Whether saves write asset descriptions to Unity Catalog (the admin setting)."""
        return bool(self._settings.UC_DESCRIPTION_WRITEBACK_ENABLED)

    def get_settings(self) -> dict:
        """Get current settings"""
        # Refresh available jobs from filesystem to reflect changes
        available = self._jobs.list_available_workflows() if getattr(self, '_jobs', None) else []
        self._available_jobs = [w["id"] if isinstance(w, dict) else w for w in available]

        # Get enabled jobs from WorkflowInstallationDb (source of truth)
        from src.repositories.workflow_installations_repository import workflow_installation_repo
        enabled_installations = workflow_installation_repo.get_all_installed(self._db)
        enabled_job_ids = [inst.workflow_id for inst in enabled_installations]
        
        # Get tag display format from database (default: 'short')
        tag_display_format = app_settings_repo.get_by_key(self._db, 'TAG_DISPLAY_FORMAT') or 'short'

        return {
            'job_cluster_id': self._settings.job_cluster_id,
            'enabled_jobs': enabled_job_ids,  # From database, not Settings model
            'available_workflows': available,
            'current_settings': self._settings.to_dict(),
            'workspace_deployment_path': self._settings.WORKSPACE_DEPLOYMENT_PATH,
            # Schema Importer: threshold at/above which a background import is offered
            'schema_import_async_threshold': self._settings.SCHEMA_IMPORT_ASYNC_THRESHOLD,
            # Schema Importer per-path child fetch limit
            'schema_import_child_limit': self._settings.SCHEMA_IMPORT_CHILD_LIMIT,
            # Instance identity (effective values + the defaults used when no override is set)
            'ontos_instance_id': self._settings.ONTOS_INSTANCE_ID,
            'ontos_instance_name': self._settings.ONTOS_INSTANCE_NAME,
            'ontos_instance_id_default': self._settings.instance_id_default,
            'ontos_instance_name_default': self._settings.instance_name_default,
            # Databricks Unity Catalog settings
            'databricks_catalog': self._settings.DATABRICKS_CATALOG,
            'databricks_schema': self._settings.DATABRICKS_SCHEMA,
            'databricks_volume': self._settings.DATABRICKS_VOLUME,
            # Audit log settings
            'app_audit_log_dir': self._settings.APP_AUDIT_LOG_DIR,
            # LLM settings
            'llm_enabled': self._settings.LLM_ENABLED,
            'llm_endpoint': self._settings.LLM_ENDPOINT,
            'llm_target': resolve_llm_target(self._settings).as_public_dict(),
            'llm_system_prompt': self._settings.LLM_SYSTEM_PROMPT,
            'llm_disclaimer_text': self._settings.LLM_DISCLAIMER_TEXT,
            # Tag display settings
            'tag_display_format': tag_display_format,
            # Background job enablement requests
            'allow_job_enablement_requests': self._settings.ALLOW_JOB_ENABLEMENT_REQUESTS,
            # Write asset descriptions to Unity Catalog (as the user)
            'uc_description_writeback_enabled': self._settings.UC_DESCRIPTION_WRITEBACK_ENABLED,
            'uc_description_import_write_limit': self._settings.UC_DESCRIPTION_IMPORT_WRITE_LIMIT,
            # Delivery mode settings
            'delivery_mode_direct': self._settings.DELIVERY_MODE_DIRECT,
            'delivery_mode_indirect': self._settings.DELIVERY_MODE_INDIRECT,
            'delivery_mode_manual': self._settings.DELIVERY_MODE_MANUAL,
            'delivery_direct_dry_run': self._settings.DELIVERY_DIRECT_DRY_RUN,
            'git_auto_commit': self._settings.GIT_AUTO_COMMIT,
            'git_auto_commit_interval': self._settings.GIT_AUTO_COMMIT_INTERVAL,
            # Git settings for indirect mode
            'git_repo_url': self._settings.GIT_REPO_URL,
            'git_branch': self._settings.GIT_BRANCH,
            'git_username': self._settings.GIT_USERNAME,
            'git_password_set': bool(self._settings.GIT_PASSWORD),
            # UI Customization settings
            'ui_i18n_enabled': self._settings.UI_I18N_ENABLED,
            'ui_custom_logo_url': self._settings.UI_CUSTOM_LOGO_URL,
            'ui_about_content': self._settings.UI_ABOUT_CONTENT,
            'ui_custom_css': self._settings.UI_CUSTOM_CSS,
            'ui_app_display_name': self._settings.UI_APP_DISPLAY_NAME,
            'ui_app_short_name': self._settings.UI_APP_SHORT_NAME,
            'ui_favicon_url': self._settings.UI_FAVICON_URL,
            **{key.lower(): getattr(self._settings, key) for key in self._BRANDING_EXTRA_KEYS},
            'ui_show_powered_by': self._settings.UI_SHOW_POWERED_BY,
        }

    @staticmethod
    def _usable_stored_image(key: str, value: str) -> bool:
        """False (with a warning) for a stored branding image the checks now refuse.

        A value saved before the checks was loaded as it was, and the Settings form sends
        it back on every save, so one the checks refuse would block every UI save.
        """
        try:
            validate_branding_url(value, field=key.lower())
        except ValueError:
            logger.warning(
                "Ignoring the stored %s: it is not an http(s) URL or a /branding/ or "
                "/static/ path; set it again in Settings > UI", key,
            )
            return False
        return True

    # Branding keys stored like the other UI_* settings (env default, DB override).
    _BRANDING_EXTRA_KEYS = (
        'UI_APP_TAGLINE', 'UI_CUSTOM_LOGO_DARK_URL',
        'UI_THEME_PRIMARY', 'UI_THEME_PRIMARY_DARK',
        'UI_THEME_ACCENT', 'UI_THEME_ACCENT_DARK',
    )

    @staticmethod
    def _clean_branding_value(key: str, value: Any) -> Optional[str]:
        """Validate one of ``_BRANDING_EXTRA_KEYS``; raises ``ValueError`` (-> 400)."""
        field = key.lower()
        if key == 'UI_APP_TAGLINE':
            return sanitize_app_display_name(value, max_len=APP_TAGLINE_MAX_LEN, field=field)
        if key == 'UI_CUSTOM_LOGO_DARK_URL':
            return validate_branding_url(value or None, field=field)
        return validate_hex_color(value or None, field=field)

    def _validate_ui_settings(self, settings: dict) -> dict:
        """Clean every UI customization value present in ``settings`` (nothing is written).

        Raises ``ValueError`` (-> 400) on the first invalid one.
        """
        cleaned: dict = {}
        if 'ui_custom_logo_url' in settings:
            cleaned['ui_custom_logo_url'] = validate_branding_url(
                settings.get('ui_custom_logo_url') or None, field='custom logo URL'
            )
        if 'ui_app_display_name' in settings:
            cleaned['ui_app_display_name'] = sanitize_app_display_name(
                settings.get('ui_app_display_name'), field='application display name'
            )
        if 'ui_app_short_name' in settings:
            cleaned['ui_app_short_name'] = sanitize_app_display_name(
                settings.get('ui_app_short_name'),
                max_len=APP_SHORT_NAME_MAX_LEN,
                field='application short name',
            )
        if 'ui_favicon_url' in settings:
            cleaned['ui_favicon_url'] = validate_branding_url(
                settings.get('ui_favicon_url') or None, field='favicon URL'
            )
        for key in self._BRANDING_EXTRA_KEYS:
            if key.lower() in settings:
                cleaned[key.lower()] = self._clean_branding_value(key, settings.get(key.lower()))
        if 'ui_show_powered_by' in settings:
            value = settings.get('ui_show_powered_by')
            if value is not None and not isinstance(value, bool):
                raise ValueError("ui_show_powered_by must be true, false or null")
            cleaned['ui_show_powered_by'] = value
        return cleaned

    # Settings the Git service reads: its remote and its export location.
    _GIT_SETTING_ATTRS = (
        'GIT_REPO_URL', 'GIT_BRANCH', 'GIT_USERNAME', 'GIT_PASSWORD',
        'DATABRICKS_CATALOG', 'DATABRICKS_SCHEMA', 'DATABRICKS_VOLUME',
    )

    def _git_setting_values(self) -> tuple:
        return tuple(getattr(self._settings, attr, None) for attr in self._GIT_SETTING_ATTRS)

    WORKFLOWS_NOT_REDEPLOYED = 'workflows_not_redeployed'

    @staticmethod
    def _normalized_deployment_path(value: Any) -> Optional[str]:
        """A saved Workspace Deployment Path: trimmed, without a trailing slash, None if empty."""
        path = (value or '').strip().rstrip('/') if isinstance(value, str) else None
        return path or None

    def _validate_job_code_reachable(self, settings: dict) -> None:
        """Refuse a Jobs save that would install a workflow whose job can't read its code
        (a deployed app without a Workspace Deployment Path), before anything is saved (#238)."""
        jobs = getattr(self, '_jobs', None)
        if 'enabled_jobs' not in settings or not jobs:
            return
        path = (self._normalized_deployment_path(settings.get('workspace_deployment_path'))
                if 'workspace_deployment_path' in settings
                else getattr(self._settings, 'WORKSPACE_DEPLOYMENT_PATH', None))
        if not jobs.deployment_path_required(path):
            return
        available = {w['id'] for w in jobs.list_available_workflows()}
        installed = {i.workflow_id for i in workflow_installation_repo.get_all_installed(self._db)}
        to_install = sorted(set(settings.get('enabled_jobs') or []) & available - installed)
        if to_install:
            from src.controller.jobs_manager import WorkspaceDeploymentPathRequiredError
            raise WorkspaceDeploymentPathRequiredError(to_install[0])

    def _redeploy_installed_workflows(self, deployment_path: str) -> Optional[Dict[str, Any]]:
        """Upload the code of installed workflows whose jobs run code from outside the
        deployment path and point them at it; a warning naming those that failed."""
        if not getattr(self, '_jobs', None):
            return None
        failed: List[str] = []
        for installation in workflow_installation_repo.get_all_installed(self._db):
            workflow_id = installation.workflow_id
            if not self._jobs.job_code_outside(int(installation.job_id), deployment_path):
                continue
            try:
                self._jobs.redeploy_workflow(workflow_id, int(installation.job_id))
                logger.info("Redeployed workflow '%s' to the new deployment path", workflow_id)
            except Exception as e:
                logger.warning("Could not redeploy workflow '%s' to the new deployment path: %s",
                               workflow_id, e, exc_info=True)
                failed.append(workflow_id)
        if not failed:
            return None
        names = ', '.join(failed)
        return {
            'code': self.WORKFLOWS_NOT_REDEPLOYED, 'params': {'workflows': names},
            'message': "The new Workspace Deployment Path was saved, but these installed workflows "
                       f"could not be redeployed to it: {names}. Disable and re-enable "
                       "them, or check that the app's service principal can write to the path.",
        }

    def _apply_job_changes(self, desired_enabled: List[str], desired_cluster_id: Optional[str]) -> None:
        """Install and remove Databricks jobs so the installed set matches ``desired_enabled``."""
        from src.controller.jobs_manager import WorkspaceDeploymentPathRequiredError
        # Compute job enable/disable delta against current state from DB (source of truth)
        try:
            enabled_installations = workflow_installation_repo.get_all_installed(self._db)
            current_enabled: List[str] = [inst.workflow_id for inst in enabled_installations]
        except Exception:
            current_enabled = self._settings.enabled_jobs or []
        self._available_jobs = [w["id"] for w in (self._jobs.list_available_workflows() if self._jobs else [])]

        to_install = sorted(list(set(desired_enabled) - set(current_enabled)))
        to_remove = sorted(list(set(current_enabled) - set(desired_enabled)))

        logger.info(f"Current enabled: {current_enabled}, Desired enabled: {desired_enabled}")
        logger.info(f"To install: {to_install}, To remove: {to_remove}")

        # Prevent disabling running workflows
        try:
            running_blockers: List[str] = []
            if getattr(self, '_jobs', None) and to_remove:
                statuses = self._jobs.get_workflow_statuses(to_remove)
                for wid, st in (statuses or {}).items():
                    try:
                        if st and st.get('is_running'):
                            running_blockers.append(wid)
                    except Exception:
                        continue
            if running_blockers:
                raise RuntimeError(f"Cannot disable running workflow(s): {', '.join(sorted(running_blockers))}")
        except Exception as e:
            # Surface the error to caller
            raise

        # Apply changes on Databricks and collect errors
        errors = []

        # Reconcile drift: desired job enabled but Databricks job missing; remove stale DB record and reinstall
        try:
            if self._client and self._jobs:
                for job_id in list(desired_enabled):
                    try:
                        installation = workflow_installation_repo.get_by_workflow_id(self._db, workflow_id=job_id)
                    except Exception:
                        installation = None
                    if not installation:
                        continue
                    try:
                        # Validate remote job existence; add to install if missing
                        self._client.jobs.get(job_id=installation.job_id)
                    except Exception:
                        try:
                            workflow_installation_repo.remove(self._db, id=installation.id)
                            self._db.commit()
                            logger.info(f"Removed stale installation for workflow '{job_id}' (missing in Databricks)")
                        except Exception as e:
                            logger.error(f"Failed to remove stale installation for '{job_id}': {e}")
                            self._db.rollback()
                        if job_id not in to_install:
                            to_install.append(job_id)
                to_install = sorted(list(set(to_install)))
        except Exception as e:
            logger.error(f"Error during drift reconciliation: {e}")

        # Log final plan after reconciliation
        logger.info(f"Final to_install after reconciliation: {to_install}; to_remove: {to_remove}")
        
        for job_id in to_install:
            # Only process jobs that exist in workflows
            if job_id in self._available_jobs:
                try:
                    if self._jobs:
                        # Use the new desired cluster ID value, or fall back to current setting
                        # If None or empty, workflow will use Databricks serverless compute
                        cluster_id_to_use = desired_cluster_id if desired_cluster_id is not None else self._settings.job_cluster_id
                        # Filter out placeholder values that indicate "not set"
                        if cluster_id_to_use in ['cluster-id', '']:
                            cluster_id_to_use = None

                        self._jobs.install_workflow(job_id, job_cluster_id=cluster_id_to_use)
                        logger.info(f"Successfully installed workflow '{job_id}' with cluster_id={cluster_id_to_use or 'serverless'}")
                except WorkspaceDeploymentPathRequiredError:
                    raise  # coded (e.g. a reinstall of a job deleted in Databricks)
                except Exception as e:
                    error_msg = f"Failed to install workflow '{job_id}': {str(e)}"
                    errors.append(error_msg)
                    logger.error(error_msg, exc_info=True)
            else:
                error_msg = f"Workflow '{job_id}' not found in available workflows"
                errors.append(error_msg)
                logger.warning(error_msg)

        for job_id in to_remove:
            logger.info(f"Processing removal of workflow '{job_id}'")

            if job_id in self._available_jobs:
                try:
                    if self._jobs:
                        # Look up from database instead of Databricks (much faster)
                        logger.info(f"Looking up installation record for workflow: '{job_id}'")
                        installation = workflow_installation_repo.get_by_workflow_id(self._db, workflow_id=job_id)

                        if installation:
                            # If remote job already missing, just remove DB record to avoid errors
                            remote_exists = True
                            try:
                                self._client.jobs.get(job_id=installation.job_id)
                            except Exception:
                                remote_exists = False

                            if remote_exists:
                                logger.info(f"Found installation record, calling remove_workflow with job_id: {installation.job_id}")
                                self._jobs.remove_workflow(installation.job_id)
                                logger.info(f"Successfully removed workflow '{job_id}'")
                            else:
                                try:
                                    workflow_installation_repo.remove(self._db, id=installation.id)
                                    self._db.commit()
                                    logger.info(f"Removed stale installation record for '{job_id}' (remote job already absent)")
                                except Exception as e:
                                    logger.error(f"Failed to remove stale installation for '{job_id}': {e}")
                                    self._db.rollback()
                        else:
                            logger.warning(f"Installation record for '{job_id}' not found in database, attempting Databricks lookup")
                            # Fallback to Databricks lookup if not in database
                            job = self._jobs.find_job_by_name(job_id)
                            if job:
                                self._jobs.remove_workflow(job.job_id)
                                logger.info(f"Successfully removed workflow '{job_id}' (via Databricks lookup)")
                            else:
                                logger.warning(f"Job '{job_id}' not found in Databricks either, may have been already deleted")
                except Exception as e:
                    error_msg = f"Failed to remove workflow '{job_id}': {str(e)}"
                    errors.append(error_msg)
                    logger.error(error_msg, exc_info=True)
            else:
                error_msg = f"Workflow '{job_id}' not found in available workflows"
                errors.append(error_msg)
                logger.warning(error_msg)
        
        # If there were errors, raise an exception with all error details
        if errors:
            error_summary = f"Failed to update {len(errors)} workflow(s): " + "; ".join(errors)
            raise RuntimeError(error_summary)

    def _env_llm_endpoint(self) -> Optional[str]:
        """The LLM_ENDPOINT the app started with: what applies once the override is cleared."""
        return self._startup_llm_endpoint

    def _env_volume(self) -> Optional[str]:
        """The volume the app started with (environment or .env): what applies once the
        override is cleared."""
        return self._startup_volume

    def _validate_volume_settings(self, settings: dict) -> None:
        """Refuse a volume, catalog or schema that can't name a Unity Catalog volume.

        Runs ``resolve_volume`` (a local directory passes as is) on the values the save
        would leave in effect and raises its ``VolumeInvalidError`` (a coded
        ``ValueError``, answered as a 400 with the code and params). Nothing is written
        yet when it raises.

        Only the form of the value is checked, with no workspace call, so a save also
        works when the workspace can't be reached. A volume that doesn't exist is only
        found when it is used. The check runs only when the volume, catalog or schema
        changes: the General form sends all three on every save, and a value stored
        before this check must not block saving other settings, a catalog or a schema
        included (a stored volume name does use them, so it is checked again).
        """
        keys = ('databricks_catalog', 'databricks_schema', 'databricks_volume')
        if not any(key in settings for key in keys):
            return
        # An empty catalog or schema keeps the one in effect, as the save below does;
        # an empty volume clears the override and the environment value applies.
        current = {key: getattr(self._settings, key.upper()) for key in keys}
        candidate = {key: (settings.get(key) or None) if key in settings else None for key in keys}
        candidate['databricks_volume'] = canonical_volume_value(candidate['databricks_volume'])
        effective = {key: candidate[key] or current[key] for key in keys}
        if 'databricks_volume' in settings and not candidate['databricks_volume']:
            effective['databricks_volume'] = self._env_volume()
        if effective == current:
            return
        volume = effective['databricks_volume']
        # A volume this save leaves as it is and that doesn't use the catalog and schema
        # (a path or a three-part name) can't be what makes the save fail
        if volume == current['databricks_volume'] and re.search(r'[\s./]', volume or ''):
            return
        # A local directory (development) is exported to as it is, as resolve_git_paths
        # does; a "/Volumes" path in any casing is not one and is checked below.
        if is_local_volume_path(volume):
            return
        resolve_volume(SimpleNamespace(**{key.upper(): value for key, value in effective.items()}))

    # Warnings of the installed compliance job sync, sent with the saved settings
    COMPLIANCE_JOB_NOT_UPDATED = 'compliance_job_not_updated'
    COMPLIANCE_JOB_SHAPE_UNEXPECTED = 'compliance_job_shape_unexpected'

    def _refresh_llm_job_parameters(self) -> Optional[Dict[str, Any]]:
        """Give the installed compliance job the new LLM settings; a warning if it couldn't.

        Scheduled runs read them from the job's defaults, where they are written
        when the job is installed or updated (LLM_CHECK rules). A job installed
        before the job took LLM settings also gets their code and task arguments.
        The settings are saved either way; the warning says what to do.
        """
        if not getattr(self, '_jobs', None):
            return None
        from src.controller.jobs_manager import JOB_SHAPE_UNEXPECTED, LLM_TASK_ARGUMENTS

        try:
            outcome = self._jobs.sync_installed_workflow(
                'compliance_checks', required_arguments=LLM_TASK_ARGUMENTS,
            )
        except Exception as e:
            logger.warning(
                "Could not update the LLM settings of the installed compliance job: %s", e,
            )
            return {
                'code': self.COMPLIANCE_JOB_NOT_UPDATED, 'params': {},
                'message': "The Compliance Checks job could not be updated with the LLM "
                           "settings (the app may lack permission on the job). Scheduled "
                           "LLM_CHECK rules use the old settings until the job is reinstalled.",
            }
        if outcome == JOB_SHAPE_UNEXPECTED:
            return {
                'code': self.COMPLIANCE_JOB_SHAPE_UNEXPECTED, 'params': {},
                'message': "The Compliance Checks job was changed in Databricks, so only its "
                           "parameters were updated. If scheduled LLM_CHECK rules fail with "
                           "llm_check_disabled, reinstall the job.",
            }
        return None

    def _warn_saved_legacy_llm_endpoint(self, env_endpoint: Any) -> None:
        """Log when the saved LLM_ENDPOINT override keeps the app on a legacy endpoint.

        The value saved in Settings wins over the app's ``LLM_ENDPOINT``
        environment value, so an app redeployed with a Unity Gateway model
        service would still call the legacy endpoint saved before. The override
        is kept (it is the admin's choice); this says what to change.
        """
        target = resolve_llm_target(self._settings)
        if not target.deprecated:
            return
        env_target = (
            env_endpoint.strip() if isinstance(env_endpoint, str) and env_endpoint.strip() else None
        )
        if env_target and is_model_service_name(env_target):
            logger.warning(
                "The LLM endpoint saved in Settings (%r) overrides the app's model service "
                "%r and is a legacy serving endpoint. Clear it in Settings > General > AI "
                "to use the model service, or save a model service there.",
                target.model, env_target,
            )
        else:
            log_legacy_target(target)

    def _llm_job_values(self) -> Tuple[Any, Any]:
        """The LLM settings the installed compliance job gets as parameters."""
        return (
            getattr(self._settings, 'LLM_ENABLED', None),
            getattr(self._settings, 'LLM_ENDPOINT', None),
        )

    def update_settings(self, settings: dict) -> Settings:
        """Update settings"""
        return self.update_settings_with_warnings(settings)[0]

    def update_settings_with_warnings(
        self, settings: dict,
    ) -> Tuple[Settings, List[Dict[str, Any]]]:
        """Update settings; also what didn't apply, as ``{code, params, message}`` warnings.

        The warnings are returned, not kept on this shared instance, so
        concurrent saves don't see each other's.
        """
        warnings: List[Dict[str, Any]] = []
        return self._update_settings(settings, warnings), warnings

    # One settings save at a time: a save changes this instance and the installed jobs
    _save_lock = threading.Lock()

    def update_settings_off_loop(
        self, settings: dict,
    ) -> Tuple[Settings, List[Dict[str, Any]]]:
        """``update_settings_with_warnings`` for a worker thread.

        The save gets its own DB session (this manager's and the jobs manager's
        ``_db`` on this thread), so it never shares the managers' Session with
        handlers on the event loop; saves run one at a time.
        """
        from src.common.database import get_session_factory

        with self._save_lock, thread_session(get_session_factory()):
            return self.update_settings_with_warnings(settings)

    @staticmethod
    def _validate_auto_commit_settings(settings: dict) -> Tuple[Optional[int], Optional[bool]]:
        """The auto-commit interval and switch of a save, checked (#259): an interval
        must be a whole number of seconds in range, the switch a boolean (or
        ``"true"``/``"false"``). ``None`` for what the save doesn't set."""
        from src.controller.git_auto_commit import MAX_INTERVAL, MIN_INTERVAL

        interval = settings.get('git_auto_commit_interval')
        if interval is not None:
            if isinstance(interval, bool) or not (
                isinstance(interval, int) or (isinstance(interval, str) and interval.strip().isascii() and interval.strip().isdigit())
            ) or not (MIN_INTERVAL <= int(interval) <= MAX_INTERVAL):
                raise ValueError(
                    f"git_auto_commit_interval must be a whole number of seconds from "
                    f"{MIN_INTERVAL} to {MAX_INTERVAL}")
            interval = int(interval)
        value = settings.get('git_auto_commit')
        if isinstance(value, str):
            if value.strip().lower() not in ('true', 'false'):
                raise ValueError("git_auto_commit must be true or false")
            value = value.strip().lower() == 'true'
        elif value is not None and not isinstance(value, bool):
            raise ValueError("git_auto_commit must be true or false")
        return interval, value

    def _update_settings(self, settings: dict, warnings: List[Dict[str, Any]]) -> Settings:
        # Validate every UI customization value first, so a 400 leaves nothing changed.
        ui = self._validate_ui_settings(settings)
        self._validate_volume_settings(settings)
        auto_commit = self._validate_auto_commit_settings(settings)
        self._validate_job_code_reachable(settings)
        git_values_before = self._git_setting_values()
        # Persist configured cluster ID string; do not scan clusters
        cluster_in_payload = 'job_cluster_id' in settings
        desired_cluster_id: Optional[str] = (
            settings.get('job_cluster_id') if cluster_in_payload else self._settings.job_cluster_id
        )
        desired_enabled: List[str] = settings.get('enabled_jobs', []) or []
        
        logger.info(f"SettingsManager.update_settings received cluster_id: {desired_cluster_id}")
        logger.info(f"SettingsManager.update_settings current stored cluster_id: {self._settings.job_cluster_id}")

        # Handle workspace_deployment_path BEFORE workflow changes so the deployer
        # is initialized when install_workflow runs
        path_in_payload = 'workspace_deployment_path' in settings
        if path_in_payload:
            new_path = self._normalized_deployment_path(settings.get('workspace_deployment_path'))
            app_settings_repo.set(self._db, 'WORKSPACE_DEPLOYMENT_PATH', new_path)
            self._settings.WORKSPACE_DEPLOYMENT_PATH = new_path
            logger.info(f"Updated WORKSPACE_DEPLOYMENT_PATH to: {new_path}")
            self._reinitialize_workspace_deployer()

        # Schema Importer async threshold (positive integer)
        if 'schema_import_async_threshold' in settings:
            value = settings.get('schema_import_async_threshold')
            try:
                int_val = int(value)
            except (ValueError, TypeError):
                raise ValueError("schema_import_async_threshold must be a positive integer")
            if int_val < 1:
                raise ValueError("schema_import_async_threshold must be a positive integer")
            app_settings_repo.set(self._db, 'SCHEMA_IMPORT_ASYNC_THRESHOLD', str(int_val))
            self._settings.SCHEMA_IMPORT_ASYNC_THRESHOLD = int_val
            logger.info(f"Updated SCHEMA_IMPORT_ASYNC_THRESHOLD to: {int_val}")

        # Schema Importer per-path child fetch limit (bounded 1..10000 per the
        # connector contract, ListAssetsOptions)
        if 'schema_import_child_limit' in settings:
            value = settings.get('schema_import_child_limit')
            try:
                int_val = int(value)
            except (ValueError, TypeError):
                raise ValueError("schema_import_child_limit must be an integer between 1 and 10000")
            if not (1 <= int_val <= 10000):
                raise ValueError("schema_import_child_limit must be between 1 and 10000")
            app_settings_repo.set(self._db, 'SCHEMA_IMPORT_CHILD_LIMIT', str(int_val))
            self._settings.SCHEMA_IMPORT_CHILD_LIMIT = int_val
            logger.info(f"Updated SCHEMA_IMPORT_CHILD_LIMIT to: {int_val}")

        self._update_instance_identity(settings)

        # Jobs are reconciled only when the payload carries them: every other
        # settings form (Git, General, UI customization, Delivery) saves only
        # its own keys, and treating a missing `enabled_jobs` as an empty list
        # used to uninstall every Databricks job. An explicit empty list (the
        # Jobs screen with everything switched off) still removes them.
        jobs_in_payload = 'enabled_jobs' in settings
        if jobs_in_payload:
            self._apply_job_changes(desired_enabled, desired_cluster_id)
        if path_in_payload and self._settings.WORKSPACE_DEPLOYMENT_PATH:
            # Installed jobs whose code isn't under the path (the app container, an
            # earlier path) get it uploaded there and point at it (#238). Checked on
            # every Jobs save, so saving the same path again repairs what failed.
            warning = self._redeploy_installed_workflows(self._settings.WORKSPACE_DEPLOYMENT_PATH)
            if warning:
                warnings.append(warning)

        # Update stored settings after applying infra changes
        if cluster_in_payload:
            self._settings.job_cluster_id = desired_cluster_id
        if jobs_in_payload:
            self._settings.enabled_jobs = sorted(list(set(desired_enabled)))
        if 'sync_enabled' in settings:
            self._settings.sync_enabled = settings.get('sync_enabled', False)
        if 'sync_repository' in settings:
            self._settings.sync_repository = settings.get('sync_repository')
        self._settings.updated_at = datetime.utcnow()
        
        # Handle Databricks Unity Catalog settings
        if 'databricks_catalog' in settings:
            value = settings.get('databricks_catalog') or None
            app_settings_repo.set(self._db, 'DATABRICKS_CATALOG', value)
            self._settings.DATABRICKS_CATALOG = value or self._settings.DATABRICKS_CATALOG
            logger.info(f"Updated DATABRICKS_CATALOG to: {value}")
        
        if 'databricks_schema' in settings:
            value = settings.get('databricks_schema') or None
            app_settings_repo.set(self._db, 'DATABRICKS_SCHEMA', value)
            self._settings.DATABRICKS_SCHEMA = value or self._settings.DATABRICKS_SCHEMA
            logger.info(f"Updated DATABRICKS_SCHEMA to: {value}")
        
        if 'databricks_volume' in settings:
            value = canonical_volume_value(settings.get('databricks_volume'))
            app_settings_repo.set(self._db, 'DATABRICKS_VOLUME', value)
            # Clearing the override leaves what a restart would load: the environment value.
            self._settings.DATABRICKS_VOLUME = value or self._env_volume()
            logger.info(f"Updated DATABRICKS_VOLUME to: {value}")
        
        # Handle audit log directory
        if 'app_audit_log_dir' in settings:
            value = settings.get('app_audit_log_dir') or None
            app_settings_repo.set(self._db, 'APP_AUDIT_LOG_DIR', value)
            self._settings.APP_AUDIT_LOG_DIR = value or self._settings.APP_AUDIT_LOG_DIR
            logger.info(f"Updated APP_AUDIT_LOG_DIR to: {value}")
        
        # Handle LLM settings
        # The General form always sends both: the installed job is synced only on a change
        llm_values_before = self._llm_job_values()
        if 'llm_enabled' in settings:
            value = settings.get('llm_enabled')
            # Convert to string for storage, then back to bool
            app_settings_repo.set(self._db, 'LLM_ENABLED', str(value).lower() if value is not None else None)
            self._settings.LLM_ENABLED = bool(value) if value is not None else self._settings.LLM_ENABLED
            logger.info(f"Updated LLM_ENABLED to: {value}")
        
        if 'llm_endpoint' in settings:
            value = (settings.get('llm_endpoint') or '').strip() or None
            app_settings_repo.set(self._db, 'LLM_ENDPOINT', value)
            # Clearing the override leaves what a restart would load: the environment value.
            self._settings.LLM_ENDPOINT = value or self._env_llm_endpoint()
            logger.info(f"Updated LLM_ENDPOINT to: {value}")
            log_legacy_target(resolve_llm_target(self._settings))

        if self._llm_job_values() != llm_values_before:
            warning = self._refresh_llm_job_parameters()
            if warning:
                warnings.append(warning)
        
        if 'llm_system_prompt' in settings:
            value = settings.get('llm_system_prompt') or None
            app_settings_repo.set(self._db, 'LLM_SYSTEM_PROMPT', value)
            self._settings.LLM_SYSTEM_PROMPT = value
            logger.info(f"Updated LLM_SYSTEM_PROMPT")
        
        if 'llm_disclaimer_text' in settings:
            value = settings.get('llm_disclaimer_text') or None
            app_settings_repo.set(self._db, 'LLM_DISCLAIMER_TEXT', value)
            self._settings.LLM_DISCLAIMER_TEXT = value
            logger.info(f"Updated LLM_DISCLAIMER_TEXT")
        
        # Handle tag display format setting
        if 'tag_display_format' in settings:
            value = settings.get('tag_display_format')
            # Validate value - only 'short' or 'long' are valid
            if value in ('short', 'long'):
                app_settings_repo.set(self._db, 'TAG_DISPLAY_FORMAT', value)
                logger.info(f"Updated TAG_DISPLAY_FORMAT to: {value}")
            else:
                logger.warning(f"Invalid tag_display_format value: {value}. Must be 'short' or 'long'.")
        
        # Handle background job enablement requests
        if 'allow_job_enablement_requests' in settings:
            value = settings.get('allow_job_enablement_requests')
            app_settings_repo.set(self._db, 'ALLOW_JOB_ENABLEMENT_REQUESTS', str(value).lower() if value is not None else None)
            self._settings.ALLOW_JOB_ENABLEMENT_REQUESTS = bool(value) if value is not None else self._settings.ALLOW_JOB_ENABLEMENT_REQUESTS
            logger.info(f"Updated ALLOW_JOB_ENABLEMENT_REQUESTS to: {value}")

        if 'uc_description_writeback_enabled' in settings:
            raw = settings.get('uc_description_writeback_enabled')
            if not isinstance(raw, bool):
                raise ValueError("uc_description_writeback_enabled must be true or false")
            value = raw
            app_settings_repo.set(self._db, 'UC_DESCRIPTION_WRITEBACK_ENABLED', str(value).lower())
            self._settings.UC_DESCRIPTION_WRITEBACK_ENABLED = value
            logger.info("Updated UC_DESCRIPTION_WRITEBACK_ENABLED to: %s", value)

        # Bulk import: most rows tried in Unity Catalog per import (1..10000), written or not
        if 'uc_description_import_write_limit' in settings:
            try:
                int_val = int(settings.get('uc_description_import_write_limit'))
            except (ValueError, TypeError):
                raise ValueError(
                    "uc_description_import_write_limit must be an integer between 1 and 10000")
            if not (1 <= int_val <= 10000):
                raise ValueError("uc_description_import_write_limit must be between 1 and 10000")
            app_settings_repo.set(self._db, 'UC_DESCRIPTION_IMPORT_WRITE_LIMIT', str(int_val))
            self._settings.UC_DESCRIPTION_IMPORT_WRITE_LIMIT = int_val
            logger.info("Updated UC_DESCRIPTION_IMPORT_WRITE_LIMIT to: %s", int_val)

        # Handle delivery mode settings
        if 'delivery_mode_direct' in settings:
            value = settings.get('delivery_mode_direct')
            app_settings_repo.set(self._db, 'DELIVERY_MODE_DIRECT', str(value).lower() if value is not None else None)
            self._settings.DELIVERY_MODE_DIRECT = bool(value) if value is not None else self._settings.DELIVERY_MODE_DIRECT
            logger.info(f"Updated DELIVERY_MODE_DIRECT to: {value}")
        
        if 'delivery_mode_indirect' in settings:
            value = settings.get('delivery_mode_indirect')
            app_settings_repo.set(self._db, 'DELIVERY_MODE_INDIRECT', str(value).lower() if value is not None else None)
            self._settings.DELIVERY_MODE_INDIRECT = bool(value) if value is not None else self._settings.DELIVERY_MODE_INDIRECT
            logger.info(f"Updated DELIVERY_MODE_INDIRECT to: {value}")
        
        if 'delivery_mode_manual' in settings:
            value = settings.get('delivery_mode_manual')
            app_settings_repo.set(self._db, 'DELIVERY_MODE_MANUAL', str(value).lower() if value is not None else None)
            self._settings.DELIVERY_MODE_MANUAL = bool(value) if value is not None else self._settings.DELIVERY_MODE_MANUAL
            logger.info(f"Updated DELIVERY_MODE_MANUAL to: {value}")
        
        if 'delivery_direct_dry_run' in settings:
            value = settings.get('delivery_direct_dry_run')
            app_settings_repo.set(self._db, 'DELIVERY_DIRECT_DRY_RUN', str(value).lower() if value is not None else None)
            self._settings.DELIVERY_DIRECT_DRY_RUN = bool(value) if value is not None else self._settings.DELIVERY_DIRECT_DRY_RUN
            logger.info(f"Updated DELIVERY_DIRECT_DRY_RUN to: {value}")
        
        # Auto-commit of the Git working copy (#259), validated before anything changed
        auto_commit_changed = False
        interval, value = auto_commit
        if interval is not None:
            app_settings_repo.set(self._db, 'GIT_AUTO_COMMIT_INTERVAL', str(interval))
            auto_commit_changed |= interval != self._settings.GIT_AUTO_COMMIT_INTERVAL
            self._settings.GIT_AUTO_COMMIT_INTERVAL = interval
        if value is not None:
            app_settings_repo.set(self._db, 'GIT_AUTO_COMMIT', str(value).lower())
            auto_commit_changed |= value != self._settings.GIT_AUTO_COMMIT
            self._settings.GIT_AUTO_COMMIT = value
            logger.info("Updated GIT_AUTO_COMMIT to: %s", value)
        if auto_commit_changed:
            from src.controller.git_auto_commit import get_auto_commit_worker
            get_auto_commit_worker().apply_settings()

        # Handle Git settings for indirect mode
        if 'git_repo_url' in settings:
            value = settings.get('git_repo_url') or None
            app_settings_repo.set(self._db, 'GIT_REPO_URL', value)
            self._settings.GIT_REPO_URL = value
            logger.info(f"Updated GIT_REPO_URL")
        
        if 'git_branch' in settings:
            value = settings.get('git_branch') or 'main'
            app_settings_repo.set(self._db, 'GIT_BRANCH', value)
            self._settings.GIT_BRANCH = value
            logger.info(f"Updated GIT_BRANCH to: {value}")
        
        if 'git_username' in settings:
            value = settings.get('git_username') or None
            app_settings_repo.set(self._db, 'GIT_USERNAME', value)
            self._settings.GIT_USERNAME = value
            logger.info(f"Updated GIT_USERNAME")
        
        # The token is write-only: the settings page never gets it back, so it
        # sends an empty field when the user didn't retype it. An empty or
        # missing value keeps the saved token; `git_password_clear` removes it.
        # A new token in the same payload wins over a clear.
        if settings.get('git_password'):
            value = settings['git_password']
            app_settings_repo.set(self._db, 'GIT_PASSWORD', value)
            self._settings.GIT_PASSWORD = value
            logger.info("Updated GIT_PASSWORD")
        elif settings.get('git_password_clear'):
            app_settings_repo.set(self._db, 'GIT_PASSWORD', None)
            self._settings.GIT_PASSWORD = None
            logger.info("Cleared GIT_PASSWORD")
        
        # UI Customization settings
        if 'ui_i18n_enabled' in settings:
            value = settings.get('ui_i18n_enabled')
            app_settings_repo.set(self._db, 'UI_I18N_ENABLED', str(value).lower() if value is not None else None)
            self._settings.UI_I18N_ENABLED = bool(value) if value is not None else self._settings.UI_I18N_ENABLED
            logger.info(f"Updated UI_I18N_ENABLED to: {value}")
        
        if 'ui_custom_logo_url' in settings:
            value = ui['ui_custom_logo_url']
            app_settings_repo.set(self._db, 'UI_CUSTOM_LOGO_URL', value)
            self._settings.UI_CUSTOM_LOGO_URL = value
            logger.info(f"Updated UI_CUSTOM_LOGO_URL")
        
        if 'ui_about_content' in settings:
            value = settings.get('ui_about_content') or None
            app_settings_repo.set(self._db, 'UI_ABOUT_CONTENT', value)
            self._settings.UI_ABOUT_CONTENT = value
            logger.info(f"Updated UI_ABOUT_CONTENT")
        
        if 'ui_custom_css' in settings:
            value = settings.get('ui_custom_css') or None
            app_settings_repo.set(self._db, 'UI_CUSTOM_CSS', value)
            self._settings.UI_CUSTOM_CSS = value
            logger.info(f"Updated UI_CUSTOM_CSS")

        # Branding (issue #240)
        if 'ui_app_display_name' in settings:
            value = ui['ui_app_display_name']
            app_settings_repo.set(self._db, 'UI_APP_DISPLAY_NAME', value)
            self._settings.UI_APP_DISPLAY_NAME = value
            logger.info(f"Updated UI_APP_DISPLAY_NAME")

        if 'ui_app_short_name' in settings:
            value = ui['ui_app_short_name']
            app_settings_repo.set(self._db, 'UI_APP_SHORT_NAME', value)
            self._settings.UI_APP_SHORT_NAME = value
            logger.info(f"Updated UI_APP_SHORT_NAME")

        if 'ui_favicon_url' in settings:
            value = ui['ui_favicon_url']
            app_settings_repo.set(self._db, 'UI_FAVICON_URL', value)
            self._settings.UI_FAVICON_URL = value
            logger.info(f"Updated UI_FAVICON_URL")

        for key in self._BRANDING_EXTRA_KEYS:
            if key.lower() in settings:
                value = ui[key.lower()]
                app_settings_repo.set(self._db, key, value)
                setattr(self._settings, key, value)
                logger.info("Updated %s", key)

        if 'ui_show_powered_by' in settings:
            value = ui['ui_show_powered_by']
            # null clears the override: the environment default applies again at once
            app_settings_repo.set(
                self._db, 'UI_SHOW_POWERED_BY', str(value).lower() if value is not None else None
            )
            self._settings.UI_SHOW_POWERED_BY = (
                value if value is not None else self._env_show_powered_by
            )
            logger.info("Updated UI_SHOW_POWERED_BY to: %s", value)

        # Reinitialize the Git service only when a value it reads changed. The
        # export location comes from the volume settings, so they count too; the
        # General settings form always sends them, so presence alone isn't a change.
        git_settings_changed = self._git_setting_values() != git_values_before
        if git_settings_changed:
            try:
                from src.common.git import reinitialize_git_service
                reinitialize_git_service(self._settings)
                logger.info("Git service reinitialized after settings update")
            except RuntimeError as e:
                logger.warning(f"Could not reinitialize Git service: {e}")
            except Exception as e:
                logger.error(f"Error reinitializing Git service: {e}", exc_info=True)
        
        return self._settings

    # --- RBAC Methods --- 

    def get_app_roles_count(self) -> int:
        """Returns the total number of application roles."""
        try:
            count = self.app_role_repo.get_roles_count(db=self._db)
            logger.debug(f"Found {count} application roles in the database.")
            return count
        except SQLAlchemyError as e:
            logger.error(f"Database error while counting roles: {e}", exc_info=True)
            self._db.rollback()
            raise RuntimeError("Failed to count application roles due to database error.")

    def set_notifications_manager(self, notifications_manager: 'NotificationsManager'):
        """Set the notifications manager and reinitialize jobs manager if needed."""
        self._notifications_manager = notifications_manager
        
        # Reinitialize jobs manager with notifications support
        if self._client:
            try:
                from src.controller.jobs_manager import JobsManager
                from src.utils.workspace_deployer import WorkspaceDeployer

                # Initialize WorkspaceDeployer if deployment path is configured
                workspace_deployer = None
                if self._settings.WORKSPACE_DEPLOYMENT_PATH:
                    try:
                        workspace_deployer = WorkspaceDeployer(
                            ws_client=self._client,
                            deployment_path=self._settings.WORKSPACE_DEPLOYMENT_PATH
                        )
                    except Exception as e:
                        logger.warning(f"Failed to initialize WorkspaceDeployer: {e}")

                self._jobs = JobsManager(
                    db=self._db,
                    ws_client=self._client,
                    notifications_manager=self._notifications_manager,
                    settings=self._settings,
                    workspace_deployer=workspace_deployer
                )
                self._available_jobs = [w["id"] for w in self._jobs.list_available_workflows()]
            except Exception as e:
                logger.error(f"Failed to reinitialize jobs manager with notifications: {e}")

    def _reinitialize_workspace_deployer(self) -> None:
        """Recreate the WorkspaceDeployer on the existing JobsManager after
        WORKSPACE_DEPLOYMENT_PATH has been updated."""
        if not self._jobs or not self._client:
            return
        try:
            from src.utils.workspace_deployer import WorkspaceDeployer

            if self._settings.WORKSPACE_DEPLOYMENT_PATH:
                deployer = WorkspaceDeployer(
                    ws_client=self._client,
                    deployment_path=self._settings.WORKSPACE_DEPLOYMENT_PATH
                )
                self._jobs._workspace_deployer = deployer
                logger.info(f"Reinitialized WorkspaceDeployer with path: {self._settings.WORKSPACE_DEPLOYMENT_PATH}")
            else:
                self._jobs._workspace_deployer = None
                logger.info("Cleared WorkspaceDeployer (WORKSPACE_DEPLOYMENT_PATH is empty)")
        except Exception as e:
            logger.warning(f"Failed to reinitialize WorkspaceDeployer: {e}")

    def _map_db_to_api(self, role_db: AppRoleDb) -> AppRole:
        """Converts an AppRoleDb model to an AppRole API model."""
        # Deserialize JSON fields safely
        try:
            assigned_groups = json.loads(role_db.assigned_groups or '[]') # Handle None
        except (json.JSONDecodeError, TypeError):
            logger.warning(f"Could not parse assigned_groups JSON for role ID {role_db.id}: {role_db.assigned_groups}")
            assigned_groups = []

        # Individual user assignment (by email), parallel to assigned_groups (#196/#760)
        try:
            assigned_users = json.loads(getattr(role_db, 'assigned_users', '[]') or '[]')
        except (json.JSONDecodeError, TypeError):
            logger.warning(f"Could not parse assigned_users JSON for role ID {role_db.id}: {getattr(role_db, 'assigned_users', None)}")
            assigned_users = []

        # Feature ID migrations (renamed features)
        FEATURE_ID_MIGRATIONS = {
            'security': 'security-features',
        }
        try:
            feature_permissions_raw = json.loads(role_db.feature_permissions or '{}') # Handle None
            # Apply feature ID migrations for renamed features
            feature_permissions_raw = {
                FEATURE_ID_MIGRATIONS.get(k, k): v 
                for k, v in feature_permissions_raw.items()
                if k not in RETIRED_FEATURE_IDS
            }
            feature_permissions = {
                k: FeatureAccessLevel(v) 
                for k, v in feature_permissions_raw.items() 
                if isinstance(v, str) # Ensure value is string before enum conversion
            }
            
            # For Admin role: ensure ADMIN permission for any NEW features not yet in DB
            # This handles the case when new features are added after the Admin role was created
            if role_db.name == "Admin":
                all_features = get_feature_config()
                for feat_id in all_features:
                    if feat_id not in feature_permissions:
                        feature_permissions[feat_id] = FeatureAccessLevel.ADMIN
                        logger.debug(f"Auto-granting ADMIN permission for new feature '{feat_id}' to Admin role")
                        
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            logger.warning(f"Could not parse or convert feature_permissions JSON for role ID {role_db.id}: {role_db.feature_permissions}. Error: {e}")
            feature_permissions = {}

        try:
            home_sections_raw = json.loads(getattr(role_db, 'home_sections', '[]') or '[]')
            home_sections = [HomeSection(s) for s in home_sections_raw if isinstance(s, str)]
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            logger.warning(f"Could not parse or convert home_sections JSON for role ID {role_db.id}: {getattr(role_db, 'home_sections', None)}. Error: {e}")
            home_sections = []

        # Feature ids hidden from this role's navigation (#1325). Ids dropped from the
        # feature config later are filtered out so they never reach the API.
        try:
            hidden_raw = json.loads(getattr(role_db, 'hidden_nav_features', '[]') or '[]')
            hidden_nav_features = [
                f for f in hidden_raw if isinstance(f, str) and is_known_nav_id(f)
            ] if isinstance(hidden_raw, list) else []
        except (json.JSONDecodeError, TypeError) as e:
            logger.warning(
                "Could not parse hidden_nav_features JSON for role ID %s: %s",
                role_db.id, e,
            )
            hidden_nav_features = []

        # Parse approval privileges
        try:
            approval_privs_raw = json.loads(getattr(role_db, 'approval_privileges', '{}') or '{}')
            approval_privileges = { ApprovalEntity(k): bool(v) for k, v in approval_privs_raw.items() if isinstance(k, str) }
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            logger.warning(f"Could not parse or convert approval_privileges JSON for role ID {role_db.id}: {getattr(role_db, 'approval_privileges', None)}. Error: {e}")
            approval_privileges = {}

        # Parse deployment policy
        deployment_policy = None
        try:
            deployment_policy_raw = getattr(role_db, 'deployment_policy', None)
            if deployment_policy_raw:
                deployment_policy_dict = json.loads(deployment_policy_raw) if isinstance(deployment_policy_raw, str) else deployment_policy_raw
                from src.models.settings import DeploymentPolicy
                deployment_policy = DeploymentPolicy(**deployment_policy_dict)
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            logger.warning(f"Could not parse or convert deployment_policy JSON for role ID {role_db.id}: {getattr(role_db, 'deployment_policy', None)}. Error: {e}")
            deployment_policy = None

        # Get role hierarchy data from the hierarchy tables
        try:
            requestable_by_roles = role_hierarchy_repo.get_requestable_by_roles(self._db, str(role_db.id))
        except Exception as e:
            logger.warning(f"Could not get requestable_by_roles for role ID {role_db.id}: {e}")
            requestable_by_roles = []

        try:
            approver_roles = role_hierarchy_repo.get_approver_roles(self._db, str(role_db.id))
        except Exception as e:
            logger.warning(f"Could not get approver_roles for role ID {role_db.id}: {e}")
            approver_roles = []

        return AppRole(
            id=role_db.id,
            name=role_db.name,
            description=role_db.description,
            assigned_groups=assigned_groups,
            assigned_users=assigned_users,
            feature_permissions=feature_permissions,
            home_sections=home_sections,
            hidden_nav_features=hidden_nav_features,
            approval_privileges=approval_privileges,
            deployment_policy=deployment_policy,
            is_admin=getattr(role_db, 'is_admin', False),
            can_adopt_entity_ids=getattr(role_db, 'can_adopt_entity_ids', False),
            requestable_by_roles=requestable_by_roles,
            approver_roles=approver_roles,
            # created_at=role_db.created_at, # Uncomment if needed
            # updated_at=role_db.updated_at  # Uncomment if needed
        )

    def get_features_with_access_levels(self) -> Dict[str, Dict[str, str | List[str] | bool]]:
        """Returns a dictionary of features and their allowed access levels.

        Each entry contains:
        - name: human-readable label
        - allowed_levels: list of allowed FeatureAccessLevel values (as strings)
        - group: one of Discover/Build/Govern/Deploy/Settings/Other for UI grouping
        - hidden_from_role_dialog: optional bool flagging backend-only perms
          that the role editor should not expose to admins
        - cross_cutting: optional bool flagging features that have no
          dedicated sidebar entry and should render in a "Background"
          sub-section of their group in the role editor
        """
        features_config = get_feature_config()
        all_levels = get_all_access_levels()
        # Convert enum members to their string values for API response
        return {
            feature_id: {
                'name': config['name'],
                'allowed_levels': [level.value for level in config['allowed_levels']],
                'group': config.get('group', 'Other'),
                'hidden_from_role_dialog': bool(config.get('hidden_from_role_dialog', False)),
                'cross_cutting': bool(config.get('cross_cutting', False)),
            }
            for feature_id, config in features_config.items()
        }

    def list_app_roles(self, _retry: bool = True) -> List[AppRole]:
        """Lists all configured application roles from the database.

        The manager's session lives as long as the app. When the database has
        closed its connection (e.g. Lakebase dropping idle connections), the
        first query fails: roll back, which releases the dead connection, and
        retry once. Other database errors propagate, because an empty role list
        would make every permission check answer 403.
        """
        try:
            roles_db = self.app_role_repo.get_all_roles(db=self._db)

            # Backfill default home_sections for roles missing configuration
            updated_any = False
            for role_db in roles_db:
                try:
                    hs_raw = json.loads(getattr(role_db, 'home_sections', '[]') or '[]')
                except Exception:
                    hs_raw = []
                if not hs_raw:
                    default_sections: List[HomeSection]
                    name = (role_db.name or '').strip()
                    if name == 'Admin':
                        default_sections = [HomeSection.REQUIRED_ACTIONS, HomeSection.DATA_CURATION, HomeSection.DISCOVERY]
                    elif name in ('Data Steward', 'Security Officer', 'Data Governance Officer'):
                        default_sections = [HomeSection.REQUIRED_ACTIONS, HomeSection.DISCOVERY]
                    elif name == 'Data Producer':
                        default_sections = [HomeSection.DATA_CURATION, HomeSection.DISCOVERY]
                    else:  # Data Consumer or others
                        default_sections = [HomeSection.DISCOVERY]
                    # Persist backfill
                    self.app_role_repo.update(db=self._db, db_obj=role_db, obj_in={'home_sections': default_sections})
                    updated_any = True

                # Backfill approval_privileges defaults if missing
                try:
                    ap_raw = json.loads(getattr(role_db, 'approval_privileges', '{}') or '{}')
                except Exception:
                    ap_raw = {}
                if not ap_raw:
                    name = (role_db.name or '').strip()
                    defaults: dict[str, bool] = {}
                    if name in ("Admin", "Data Governance Officer"):
                        defaults = { e.value: True for e in ApprovalEntity }
                    elif name == "Data Steward":
                        defaults = {
                            ApprovalEntity.CONTRACTS.value: True,
                            ApprovalEntity.PRODUCTS.value: True,
                            ApprovalEntity.ASSET_REVIEWS.value: True,
                        }
                    else:
                        defaults = {}
                    if defaults:
                        self.app_role_repo.update(db=self._db, db_obj=role_db, obj_in={'approval_privileges': defaults})
                        updated_any = True

            if updated_any:
                try:
                    self._db.commit()
                except Exception:
                    self._db.rollback()

            return [self._map_db_to_api(role_db) for role_db in roles_db]
        except SQLAlchemyError as e:
            self._db.rollback()
            if _retry and isinstance(e, DBAPIError) and e.connection_invalidated:
                logger.warning("Database connection was closed; retrying role lookup: %s", e)
                return self.list_app_roles(_retry=False)
            logger.error("Database error listing roles: %s", e, exc_info=True)
            raise

    def list_app_roles_for_approval(self, approval_entity: Optional[str] = None) -> List[AppRole]:
        """Lists app roles filtered by approval privilege for a given entity type.

        When *approval_entity* is provided (e.g. ``"CONTRACTS"``), only roles
        where ``approval_privileges[approval_entity]`` is ``True`` are returned.
        When omitted, all roles are returned (backward-compatible behaviour).
        """
        all_roles = self.list_app_roles()
        if approval_entity is None:
            return all_roles
        entity_key = approval_entity.upper()
        return [
            role for role in all_roles
            if role.approval_privileges.get(ApprovalEntity(entity_key)) is True  # type: ignore[arg-type]
        ]

    def get_app_role(self, role_id: str) -> Optional[AppRole]:
        """Retrieves a specific application role by ID."""
        try:
            role_db = self.app_role_repo.get(db=self._db, id=role_id)
            if role_db:
                return self._map_db_to_api(role_db)
            return None
        except SQLAlchemyError as e:
            logger.error(f"Database error getting role {role_id}: {e}", exc_info=True)
            self._db.rollback()
            return None

    def get_app_role_for_update(self, role_id: str) -> Optional[AppRole]:
        """The role, its row locked (SELECT ... FOR NO KEY UPDATE) until ``update_app_role`` commits.

        The update route checks the rename lock against this name: read unlocked, a
        concurrent rename could commit in between, and the check would compare
        against a stale name and let the update write the old one back. NO KEY UPDATE
        serializes role updates but not team member writes, whose foreign key check on
        the role takes FOR KEY SHARE.
        """
        from src.db_models.settings import AppRoleDb

        try:
            role_db = (
                self._db.query(AppRoleDb)
                .filter(AppRoleDb.id == role_id)
                .with_for_update(key_share=True)
                .populate_existing()
                .first()
            )
        except SQLAlchemyError:
            self._db.rollback()
            raise
        return self._map_db_to_api(role_db) if role_db else None

    def release_app_role_lock(self) -> None:
        """End the transaction ``get_app_role_for_update`` opened, when no update commits it.

        The lock is taken on this manager's long-lived session: a refused or failed update
        would otherwise keep the row locked, and the transaction open, for later callers.
        """
        try:
            self._db.rollback()
        except SQLAlchemyError:
            logger.warning("Rolling back after a refused role update failed", exc_info=True)

    def get_app_role_by_name(self, role_name: str) -> Optional[AppRole]:
        """Retrieves a specific application role by name."""
        try:
            role_db = self.app_role_repo.get_by_name(db=self._db, name=role_name)
            if role_db:
                return self._map_db_to_api(role_db)
            return None
        except SQLAlchemyError as e:
            logger.error(f"Database error getting role by name '{role_name}': {e}", exc_info=True)
            self._db.rollback()
            return None

    def create_app_role(
        self,
        role: AppRoleCreate,
        user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
    ) -> AppRole:
        """Creates a new application role.
        
        Args:
            role: Role creation data
            user: Username of creator (for delivery tracking)
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
        """
        # Validate name uniqueness
        existing_role = self.get_app_role_by_name(role_name=role.name)
        if existing_role:
            logger.warning(f"Attempted to create role with duplicate name: {role.name}")
            raise ValueError(f"Role with name '{role.name}' already exists.")

        # Validate permissions against allowed levels
        self._validate_permissions(role.feature_permissions)
        self._validate_hidden_nav_features(role.hidden_nav_features)

        try:
            # Pass the Pydantic model directly to the repository
            role_db = self.app_role_repo.create(db=self._db, obj_in=role)
            
            # Handle role hierarchy (requestable_by_roles and approver_roles)
            if hasattr(role, 'requestable_by_roles') and role.requestable_by_roles:
                role_hierarchy_repo.set_requestable_by_roles(
                    self._db, str(role_db.id), role.requestable_by_roles
                )
            if hasattr(role, 'approver_roles') and role.approver_roles:
                role_hierarchy_repo.set_approver_roles(
                    self._db, str(role_db.id), role.approver_roles
                )
            
            self._db.commit()
            logger.info(f"Successfully created role '{role.name}' with ID {role_db.id}")
            result = self._map_db_to_api(role_db)
            
            # Queue delivery for active modes
            from src.controller.delivery_service import DeliveryChangeType
            self._queue_delivery(
                entity=role_db,
                change_type=DeliveryChangeType.ROLE_CREATE,
                user=user,
                background_tasks=background_tasks,
            )
            
            return result
        except SQLAlchemyError as e:
            logger.error(f"Database error creating role '{role.name}': {e}", exc_info=True)
            self._db.rollback()
            raise RuntimeError("Failed to create application role due to database error.")
        except Exception as e:
            logger.error(f"Unexpected error creating role '{role.name}': {e}", exc_info=True)
            self._db.rollback()
            raise

    def _validate_permissions(self, permissions: Dict[str, FeatureAccessLevel]):
        """Validate (and clean) the permissions dict assigned to a role.

        Behavior:
          * Unknown feature IDs (e.g. features that have been renamed or
            removed since this role was last saved) are dropped from
            ``permissions`` in place and logged as a warning. The role can
            still be saved — the next persisted state will no longer carry
            the stale key. This is the path that historically 400'd with
            "Invalid role data" on any role that predated a feature rename
            (e.g. the legacy ``datasets`` feature ID lingering on roles
            installed before the rename to ``data-products``).
          * Unknown access levels for a known feature remain a hard error
            (this indicates a client bug or schema mismatch, not drift
            between releases, so it should not be silently swallowed).

        Mutates ``permissions`` in place so the caller's subsequent
        ``repository.update`` writes the cleaned dict and the stale key
        does not survive the round-trip.
        """
        feature_config = get_feature_config()
        # Iterate over a snapshot — we delete keys during the loop.
        stale_feature_ids = [fid for fid in permissions if fid not in feature_config]
        for fid in stale_feature_ids:
            logger.warning(
                "Dropping unknown feature_id '%s' from role permissions "
                "(feature was likely renamed or removed in a prior release).",
                fid,
            )
            permissions.pop(fid)
        for feature_id, level in permissions.items():
            allowed_levels = feature_config[feature_id].get('allowed_levels', [])
            if level not in allowed_levels:
                allowed_str = [lvl.value for lvl in allowed_levels]
                raise ValueError(
                    f"Invalid access level '{level.value}' for feature '{feature_id}'. "
                    f"Allowed levels are: {allowed_str}"
                )

    @staticmethod
    def _validate_hidden_nav_features(feature_ids: Optional[List[str]]) -> None:
        """Refuse ids that are neither features nor menu entries with their own flag (#1325).

        Unlike stale permission keys, these come straight from the role editor, so an
        unknown id is a client error and is answered with a coded 400 instead of
        being dropped silently. Search and My Requests have no feature id and can't
        be hidden per role.
        """
        unknown = [fid for fid in (feature_ids or []) if not is_known_nav_id(fid)]
        if unknown:
            raise RoleNavFeatureUnknownError(
                f"Unknown feature ids in hidden_nav_features: {', '.join(map(str, unknown))}",
                feature_ids=unknown,
            )

    def count_team_role_overrides(self, role_id: str) -> int:
        """How many team member overrides use the role. They store its id (#1453), so a
        rename rewrites none of them: they keep the role and show its new name."""
        return self._db.query(TeamMemberDb).filter(
            TeamMemberDb.app_role_override_id == str(role_id),
        ).count()

    def update_app_role(
        self,
        role_id: str,
        role_update: AppRoleUpdate,
        user: Optional[str] = None,
        background_tasks: Optional[Any] = None,
    ) -> Optional[AppRole]:
        """Updates an existing application role.
        
        Args:
            role_id: Role ID to update
            role_update: Update data
            user: Username of updater (for delivery tracking)
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
        """
        # No DB access needed: refuse before the try so nothing is rolled back.
        self._validate_hidden_nav_features(role_update.hidden_nav_features)
        try:
            role_db = self.app_role_repo.get(db=self._db, id=role_id)
            if not role_db:
                return None

            # Validate name uniqueness if name is being changed
            if role_update.name is not None and role_update.name != role_db.name:
                # The repository directly: get_app_role_by_name swallows a database error with
                # a rollback, which would end the transaction holding the route's row lock
                existing_role = self.app_role_repo.get_by_name(db=self._db, name=role_update.name)
                if existing_role and str(existing_role.id) != role_id:
                    logger.warning(f"Attempted to update role {role_id} with duplicate name: {role_update.name}")
                    raise ValueError(f"Role with name '{role_update.name}' already exists.")

            # Validate permissions if provided
            if role_update.feature_permissions is not None:
                self._validate_permissions(role_update.feature_permissions)

            # Pass the Pydantic model (AppRoleUpdate) directly to the repository update method
            updated_role_db = self.app_role_repo.update(db=self._db, db_obj=role_db, obj_in=role_update)
            
            # Handle role hierarchy updates (requestable_by_roles and approver_roles)
            if hasattr(role_update, 'requestable_by_roles') and role_update.requestable_by_roles is not None:
                role_hierarchy_repo.set_requestable_by_roles(
                    self._db, role_id, role_update.requestable_by_roles
                )
            if hasattr(role_update, 'approver_roles') and role_update.approver_roles is not None:
                role_hierarchy_repo.set_approver_roles(
                    self._db, role_id, role_update.approver_roles
                )
            
            # A rename needs nothing more: team overrides store the role id (#1453)
            self._db.commit()
            logger.info(f"Successfully updated role (ID: {role_id})")
            result = self._map_db_to_api(updated_role_db)
            
            # Queue delivery for active modes
            from src.controller.delivery_service import DeliveryChangeType
            self._queue_delivery(
                entity=updated_role_db,
                change_type=DeliveryChangeType.ROLE_UPDATE,
                user=user,
                background_tasks=background_tasks,
            )
            
            return result
        except SQLAlchemyError as e:
            logger.error(f"Database error updating role {role_id}: {e}", exc_info=True)
            self._db.rollback()
            raise RuntimeError(f"Failed to update role {role_id} due to database error.")
        except ValueError as e: # Catch validation errors
             logger.warning(f"Validation error updating role {role_id}: {e}")
             self._db.rollback()
             raise # Re-raise validation errors
        except Exception as e:
            logger.error(f"Unexpected error updating role {role_id}: {e}", exc_info=True)
            self._db.rollback()
            raise

    def delete_app_role(
        self, role_id: str, user: Optional[str] = None, background_tasks: Optional[Any] = None,
    ) -> bool:
        """Deletes an application role by ID; its Git file goes once the delete is
        committed (``user``: who deletes it, for the delivery), in ``background_tasks``
        when given."""
        try:
            role_db = self.app_role_repo.get(db=self._db, id=role_id)
            if not role_db:
                logger.warning(f"Attempted to delete non-existent role with ID: {role_id}")
                return False
            
            # Prevent deletion of the default Admin role? (Consider adding logic if needed)
            # if role_db.name == "Admin":
            #    logger.warning("Attempted to delete the default Admin role.")
            #    raise ValueError("Cannot delete the default Admin role.")

            # Its Git file name, read while the role is there
            delivery_snapshot = self._delivery_snapshot(role_db)
            # Remove request/approval rules involving this role first. Rows where the
            # role is the requester have no FK, and SQLite does not enforce the
            # CASCADE; expire so the role's rule collections reload empty (#1787).
            role_hierarchy_repo.delete_role_hierarchy_for_role(self._db, role_id)
            self._db.expire(role_db)

            self.app_role_repo.remove(db=self._db, id=role_id)
            # The file goes once the delete is committed
            from src.controller.delivery_service import DeliveryChangeType
            self._queue_delivery(
                entity=delivery_snapshot, change_type=DeliveryChangeType.ROLE_DELETE,
                user=user, db=self._db, background_tasks=background_tasks,
            )
            self._db.commit()
            logger.info(f"Successfully deleted role with ID: {role_id}")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Database error deleting role {role_id}: {e}", exc_info=True)
            self._db.rollback()
            raise RuntimeError(f"Failed to delete role {role_id} due to database error.")
        except Exception as e:
            logger.error(f"Unexpected error deleting role {role_id}: {e}", exc_info=True)
            self._db.rollback()
            raise

    def get_requestable_roles_for_user(
        self,
        user_groups: Optional[List[str]] = None,
        user_email: Optional[str] = None,
        user_username: Optional[str] = None,
    ) -> List[AppRole]:
        """Get list of roles that the user can request based on their current role(s).

        Args:
            user_groups: List of groups the user belongs to. If None or empty (and no
                        email match), returns roles requestable by users with no role.
            user_email: Optional email; roles whose ``assigned_users`` contains it count
                        as roles the user already holds (#196/#760), so they are excluded
                        from the requestable list.

        Returns:
            List of AppRole objects that the user can request.
        """
        try:
            # First, determine what role(s) the user currently has (by group OR email).
            # `(x or '')` coalesces None entries in group/user lists rather than
            # failing: this is an authorization read path, and raising on a single
            # malformed row would lock the user out of the whole app. Empty strings
            # never match a real group/email, so dirty data is simply ignored here.
            from src.controller.authorization_manager import (
                normalize_email, role_matches, user_identifiers,
            )
            user_group_set = set((g or '').lower() for g in (user_groups or []))
            user_email_norm = normalize_email(user_email)
            user_role_ids: List[str] = []
            if user_group_set or user_identifiers(user_email_norm, user_username):
                all_roles = self.list_app_roles()
                for role in all_roles:
                    if role_matches(role, user_group_set, user_email_norm, user_username):
                        user_role_ids.append(str(role.id))

            # Get roles requestable based on user's current roles
            requestable_role_ids: set = set()
            
            if not user_role_ids:
                # User has no roles - get roles requestable by __NO_ROLE__
                no_role_requestable = role_hierarchy_repo.get_roles_requestable_by_no_role(self._db)
                requestable_role_ids.update(no_role_requestable)
            else:
                # User has roles - get roles requestable by each of their roles
                for role_id in user_role_ids:
                    roles = role_hierarchy_repo.get_roles_requestable_by_role(self._db, role_id)
                    requestable_role_ids.update(roles)
            
            # Filter out roles the user already has
            requestable_role_ids = requestable_role_ids - set(user_role_ids)
            
            # Get full role objects
            result = []
            for role_id in requestable_role_ids:
                role = self.get_app_role(role_id)
                if role:
                    result.append(role)
            
            logger.debug(f"User with groups {user_groups} / email {user_email} can request {len(result)} roles")
            return result

        except Exception as e:
            logger.error(f"Error getting requestable roles for user: {e}", exc_info=True)
            return []

    def get_approver_role_names(self, role_id: str) -> List[str]:
        """Get list of role names that can approve access to the given role.
        
        Args:
            role_id: ID of the role being requested
            
        Returns:
            List of role names that can approve access requests for this role.
        """
        try:
            approver_role_ids = role_hierarchy_repo.get_approver_roles(self._db, role_id)
            approver_names = []
            for approver_id in approver_role_ids:
                role = self.get_app_role(approver_id)
                if role:
                    approver_names.append(role.name)
            return approver_names
        except Exception as e:
            logger.error(f"Error getting approver role names for role {role_id}: {e}", exc_info=True)
            return []

    def can_user_request_role(
        self,
        role_id: str,
        user_groups: Optional[List[str]] = None,
        user_email: Optional[str] = None,
        user_username: Optional[str] = None,
    ) -> bool:
        """Check if a user can request a specific role.

        Args:
            role_id: ID of the role the user wants to request
            user_groups: List of groups the user belongs to
            user_email: Optional email for direct-assignment awareness (#196/#760)

        Returns:
            True if the user can request the role, False otherwise.
        """
        try:
            requestable_roles = self.get_requestable_roles_for_user(
                user_groups, user_email=user_email, user_username=user_username,
            )
            return any(str(role.id) == role_id for role in requestable_roles)
        except Exception as e:
            logger.error(f"Error checking if user can request role {role_id}: {e}", exc_info=True)
            return False

    def handle_role_request_decision(
        self,
        db: Session,
        request_data: 'HandleRoleRequest',
        notifications_manager: 'NotificationsManager',
        change_log_manager: 'ChangeLogManager'
    ) -> Dict[str, str]:
        """Handle admin decision (approve/deny) for a role access request.

        Manages the complete workflow:
        - Validates role exists
        - Logs approval/denial to change log
        - Creates notification for requester
        - Marks original admin notification as handled

        Args:
            db: Database session
            request_data: Request data with requester email, role_id, approved flag, optional message
            notifications_manager: NotificationsManager instance for creating notifications
            change_log_manager: ChangeLogManager instance for logging decisions

        Returns:
            Dict with success message

        Raises:
            ValueError: If role not found
            Exception: For notification/database errors
        """
        from uuid import uuid4
        from ..models.notifications import Notification, NotificationType

        # 1. Get Role Name (for notification)
        role = self.get_app_role(request_data.role_id)
        if not role:
            raise ValueError(f"Role with ID '{request_data.role_id}' not found")

        role_name = role.name
        logger.info(
            f"Handling role request decision for user '{request_data.requester_email}' "
            f"and role '{role_name}'. Approved: {request_data.approved}"
        )

        # 2. Log decision to change log
        try:
            decision_action = "approved" if request_data.approved else "denied"
            change_log_details = {
                "requester_email": request_data.requester_email,
                "role_name": role_name,
                "role_id": request_data.role_id,
                "decision": decision_action,
                "admin_message": request_data.message
            }

            change_log_manager.log_change_with_details(
                db=db,
                entity_type="role_access_request",
                entity_id=f"{request_data.requester_email}:{request_data.role_id}",
                action=f"request_{decision_action}",
                username="admin",  # Could be enhanced to get actual admin username
                details=change_log_details
            )
            logger.info(f"Logged role request decision to change log: {decision_action}")
        except Exception as e:
            logger.error(f"Failed to log role request decision to change log: {e}", exc_info=True)
            # Don't fail the request if logging fails

        # 3. On approval, actually grant the role by adding the requester to the
        #    role's assigned_users (#760/#311). This is the individual-user
        #    assignment mechanism (#196) — the app cannot modify Databricks groups,
        #    so email-based direct assignment is how an approved requester gains
        #    access. Denial changes nothing.
        if request_data.approved:
            # Normalize consistently with the other assigned_users sites (strip →
            # lower → empty becomes None).
            email_norm = (request_data.requester_email or "").strip().lower() or None
            try:
                # Lock the role row for the read-modify-write so concurrent approvals
                # to the SAME role serialize instead of clobbering each other's
                # assigned_users (row lock on Postgres; a no-op but harmless on SQLite).
                role_db = (
                    db.query(AppRoleDb)
                    .filter(AppRoleDb.id == str(request_data.role_id))
                    .with_for_update()
                    .first()
                )
                if not role_db:
                    raise ValueError(f"Role with ID '{request_data.role_id}' not found for grant")
                existing = json.loads(getattr(role_db, "assigned_users", "[]") or "[]")
                emails = [e for e in existing if isinstance(e, str)]
                already = bool(email_norm) and email_norm in {e.strip().lower() for e in emails}
                if email_norm and not already:
                    emails.append(email_norm)
                    self.app_role_repo.update(db=db, db_obj=role_db, obj_in={"assigned_users": emails})
                    db.commit()
                    logger.info(f"Granted role '{role_name}' to '{email_norm}' via assigned_users (#760).")
                    # Record the grant in the change log (who was granted what).
                    try:
                        change_log_manager.log_change_with_details(
                            db=db,
                            entity_type="app_role",
                            entity_id=request_data.role_id,
                            action="user_assigned",
                            username="admin",
                            details={"granted_email": email_norm, "role_name": role_name, "via": "role_request_approval"},
                        )
                    except Exception as cle:
                        logger.error(f"Failed to change-log role grant: {cle}", exc_info=True)
                else:
                    logger.info(f"User '{email_norm}' already assigned to role '{role_name}'; no assignment change.")
            except Exception as ge:
                logger.error(f"Failed to grant role '{role_name}' to '{email_norm}': {ge}", exc_info=True)
                # The grant is the whole point of approval — surface the failure.
                raise
        else:
            logger.info(f"Role request DENIED for {request_data.requester_email} (Role: {role_name}).")

        try:
            # 4. Create notification for the requester
            decision_title = f"Role Request {'Approved' if request_data.approved else 'Denied'}"
            decision_subtitle = f"Role: {role_name}"
            decision_description = (
                f"Your request for the role '{role_name}' has been "
                f"{'approved' if request_data.approved else 'denied'}."
                + (f"\n\nAdmin Message: {request_data.message}" if request_data.message else "")
            )
            notification_type = NotificationType.SUCCESS if request_data.approved else NotificationType.WARNING

            # Provide placeholder ID and created_at for Pydantic validation
            placeholder_id = str(uuid4())
            now = utc_now()

            requester_notification = Notification(
                id=placeholder_id,
                created_at=now,
                type=notification_type,
                title=decision_title,
                subtitle=decision_subtitle,
                description=decision_description,
                recipient=request_data.requester_email,
                can_delete=True
            )

            notifications_manager.create_notification(db=db, notification=requester_notification)
            logger.info(f"Sent decision notification to requester '{request_data.requester_email}'")

            # 5. Mark the original admin notification as handled (read)
            handled_payload = {
                "requester_email": request_data.requester_email,
                "role_id": request_data.role_id
            }

            handled = notifications_manager.handle_actionable_notification(
                db=db,
                action_type="handle_role_request",
                action_payload=handled_payload
            )

            if handled:
                logger.info("Marked original admin notification for role request as handled.")
            else:
                logger.warning("Could not find the original admin notification to mark as handled.")

            return {"message": f"Role request decision processed successfully for {request_data.requester_email}."}

        except Exception as e:
            logger.error(
                f"Error during notification handling for role request "
                f"(Role: {request_data.role_id}, User: {request_data.requester_email}): {e}",
                exc_info=True
            )
            db.rollback()
            raise

    # --- Methods related to workflows and jobs remain unchanged --- 
    # list_installed_workflows, install_workflow, update_workflow, remove_workflow
    # install_job, update_job, remove_job
    # _get_workflow_definition, _find_job_by_name
