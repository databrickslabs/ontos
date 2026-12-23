# Initialize configuration and logging first
from src.common.config import get_settings, init_config
from src.common.logging import setup_logging, get_logger
init_config()
settings = get_settings()
setup_logging(level=settings.LOG_LEVEL, log_file=settings.LOG_FILE)
logger = get_logger(__name__)

import asyncio
import mimetypes
import os
import time
from pathlib import Path

# Server startup timestamp for cache invalidation
SERVER_STARTUP_TIME = int(time.time())

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from fastapi import HTTPException, status

from src.common.middleware import ErrorHandlingMiddleware, LoggingMiddleware, MaintenanceMiddleware
from src.routes import (
    access_grants_routes,
    catalog_commander_routes,
    data_catalog_routes,
    compliance_routes,
    comments_routes,
    data_asset_reviews_routes,
    data_contracts_routes,
    data_domains_routes,
    data_product_routes,
    access_policies_routes,
    manifests_routes,
    estate_manager_routes,
    industry_ontology_routes,
    jobs_routes,
    llm_search_routes,
    mcp_routes,
    mcp_tokens_routes,
    mdm_routes,
    metadata_routes,
    navigation_presets_routes,
    notifications_routes,
    notification_recipients_routes,
    search_routes,
    security_features_routes,
    self_service_routes,
    settings_routes,
    semantic_models_routes,
    semantic_links_routes,
    test_personas_routes,
    user_routes,
    audit_routes,
    change_log_routes,
    workspace_routes,
    tags_routes,
    teams_routes,
    projects_routes,
    connection_routes,
    schema_import_routes,
    domain_sync_routes,
    asset_bulk_routes,
    costs_routes,
    quality_routes,
    workflows_routes,
    assets_routes,
    business_roles_routes,
    business_owners_routes,
    delivery_methods_routes,
    ontology_schema_routes,
    ontology_generator_routes,
    entity_relationship_routes,
    entity_subscription_routes,
    business_lineage_routes,
    readiness_routes,
    suggestion_routes,
    certification_levels_routes,
    data_product_types_routes,
    lifecycle_stage_groups_routes,
    compliance_templates_routes,
    maturity_routes,
    directory_routes,
    term_mapping_routes,
    concept_alignment_routes,
    authority_resolution_routes,
    authority_policy_routes,
    metadata_generation_routes,
)

from src.common.database import (
    ManagerSessionScopeMiddleware, SQLAlchemySession, get_session_factory, init_db,
    ManagerSession, manager_session_scope,
)
from src.controller.data_products_manager import DataProductsManager
from src.controller.data_asset_reviews_manager import DataAssetReviewManager
from src.controller.data_contracts_manager import DataContractsManager
from src.controller.semantic_models_manager import SemanticModelsManager
from src.controller.search_manager import SearchManager
from src.common.workspace_client import get_workspace_client
from src.common.health_status import add_health_warning, health_issue, set_db_error
from src.controller.settings_manager import SettingsManager
from src.controller.users_manager import UsersManager
from src.controller.authorization_manager import AuthorizationManager
from src.utils.startup_tasks import (
    initialize_database,
    initialize_managers,
    startup_event_handler,
    shutdown_event_handler
)


logger.info(f"Starting application in {settings.ENV} mode.")
logger.info(f"Debug mode: {settings.DEBUG}")

# Define paths earlier for use in startup
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
STATIC_ASSETS_PATH = BASE_DIR.parent / "static"

# --- Dependency Providers (Defined globally or before app) ---

# def get_auth_manager(request: Request) -> AuthorizationManager:
# ... (rest of the function is removed)

# --- Application Lifecycle Events ---

def _seed_reference_data() -> None:
    """Seed the reference data that alembic data-migrations insert but that
    create_all()+stamp (a fresh database) cannot: certification levels, data
    product types, maturity levels and default tags. Idempotent: each no-ops when rows exist.
    A failure is logged and doesn't stop the app.
    """
    try:
        from src.common.database import get_session_factory
        from src.repositories.certification_levels_repository import certification_levels_repo
        from src.repositories.data_product_types_repository import data_product_types_repo
        from src.repositories.maturity_repository import maturity_repo
        from src.repositories.tags_repository import seed_default_tags

        with get_session_factory()() as db:
            certification_levels_repo.seed_defaults(db)
            data_product_types_repo.seed_defaults(db)
            maturity_repo.seed_defaults(db)
            seed_default_tags(db)
            db.commit()
        logger.info("Reference data seed step complete.")
    except Exception as e:
        logger.warning("Failed seeding reference data: %s", e, exc_info=True)


def _seed_default_workflows() -> None:
    """Create the default workflows that don't exist yet; existing ones are left
    untouched, except for entity types a default gained since
    (``add_default_entity_types``). Without them, publish / review / access /
    certification / status change requests start no workflow. Only request workflows are
    created active, so an upgrade doesn't turn on automatic workflows or UI
    wizards; admins enable those in the Workflows page.
    """
    try:
        from src.common.database import get_session_factory
        from src.controller.workflows_manager import WorkflowsManager
        with get_session_factory()() as db:
            manager = WorkflowsManager(db)
            counts = manager.load_from_yaml(requests_only_active=True)
            # Entity types a stored default gained since (e.g. data_contract)
            counts['entity_types_added'] = manager.add_default_entity_types()
        logger.info("Default workflows seeded: %s", counts)
    except Exception as e:
        logger.warning("Failed seeding default workflows: %s", e, exc_info=True)
    _warn_unmatched_trigger_entity_types()
    _warn_changed_workflow_branching()


def _warn_changed_workflow_branching() -> None:
    """Log stored workflows whose Pass/Fail links or gate conditionals changed meaning."""
    try:
        from src.common.database import get_session_factory
        with get_session_factory()() as db:
            warned = workflows_routes.get_workflows_manager(db).log_branching_warnings()
        if warned:
            logger.warning("%d workflow(s) have branching that changed meaning, see above", warned)
    except Exception as e:
        logger.warning("Failed checking workflow branching: %s", e, exc_info=True)


def _warn_unmatched_trigger_entity_types() -> None:
    """Log each stored workflow whose trigger lists entity types that match no event.

    The manager of the workflow routes has their trigger/entity map, so pairs no code
    fires are found next to unknown types. Nothing is changed or deactivated; the API
    returns the same findings in each workflow's ``trigger_warnings``.
    """
    try:
        from src.common.database import get_session_factory
        with get_session_factory()() as db:
            warned = workflows_routes.get_workflows_manager(db) \
                .log_unmatched_trigger_entity_types()
        if warned:
            logger.warning("%d workflow(s) list trigger entity types that match no event", warned)
    except Exception as e:
        logger.warning("Failed checking workflow trigger entity types: %s", e, exc_info=True)


def _warn_team_role_overrides_to_review() -> None:
    """Log the team entries whose role overrides admins should review after #1245.

    - Group entries with a role override: they now apply to every member of the
      group, not only to users also listed on the team by name.
    - User entries with a role override whose identifier has no ``@``: usually a
      group saved as a user entry, which now applies only to a user with that
      exact identifier, not to the group's members.

    One line each lists the entries (team, identifier, role) with a count. Nothing
    is changed.
    """
    try:
        from src.common.database import get_session_factory
        from src.controller.teams_manager import teams_manager as _teams_manager
        with get_session_factory()() as db:
            groups = _teams_manager.group_role_override_entries(db)
            users = _teams_manager.user_role_override_entries_without_email(db)
        if groups:
            logger.warning(
                "%d team group entries with a role override apply to every member of the group "
                "(team, group, role): %s. Review them in Settings > Teams.",
                len(groups), groups,
            )
        if users:
            logger.warning(
                "%d team user entries with a role override have no email-like identifier and apply only "
                "to a user with that identifier (team, identifier, role): %s. If they name a group, "
                "change their type to group in Settings > Teams.",
                len(users), users,
            )
    except Exception as e:
        logger.warning("Failed checking team role overrides: %s", e, exc_info=True)


# Application Startup Event
async def startup_event():
    """Startup, in one session scope for the manager singletons (#1152): the
    session they use while the app starts is ended (rolled back and closed) at the
    end; the managers commit their own writes, and work left uncommitted is
    logged and dropped."""
    with manager_session_scope():
        await _startup_event()


async def _startup_event():
    import os
    
    # Initialize health state (must happen before anything else)
    app.state.health = {
        "db_ok": False,
        "ws_ok": False,
        "seed_ok": True,
        "warnings": [],
        "warning_details": [],
        "db_error": None,
        "db_error_code": None,
        "seed_error": None,
        "seed_error_code": None,
    }
    
    # Skip startup tasks if running tests
    if os.getenv('SKIP_STARTUP_TASKS') == 'true':
        logger.info("SKIP_STARTUP_TASKS=true detected - skipping startup tasks (test mode)")
        app.state.health["db_ok"] = True
        app.state.health["ws_ok"] = True
        return
    
    logger.info("Running application startup event...")
    settings = get_settings()
    from src.common.workspace_client import warn_if_sp_fallback
    warn_if_sp_fallback(settings)
    
    try:
        initialize_database()
        app.state.health["db_ok"] = True
    except Exception as e:
        set_db_error(app.state.health)
        logger.critical(f"Database init failed — entering maintenance mode: {e}", exc_info=True)
        return  # Skip manager init; MaintenanceMiddleware will serve the maintenance page

    _seed_reference_data()
    _seed_default_workflows()

    initialize_managers(app)  # Soft-fails internally for ws_client; sets health["ws_ok"]
    _warn_team_role_overrides_to_review()  # after the Admin Team is seeded
    
    # Initialize Git service for indirect delivery mode
    try:
        logger.info("Initializing Git service...")
        from src.common.git import init_git_service
        git_service = init_git_service(settings)
        app.state.git_service = git_service
        logger.info(f"Git service initialized (status: {git_service.get_status().clone_status.value})")
    except Exception as e:
        logger.warning(f"Failed initializing Git service: {e}", exc_info=True)
        app.state.git_service = None

    # Initialize Grant Manager for direct delivery mode
    try:
        logger.info("Initializing Grant Manager...")
        from src.controller.grant_manager import init_grant_manager
        from src.common.workspace_client import get_workspace_client
        ws_client = get_workspace_client(settings=settings)
        # Expose the app-identity workspace client for MCP analytics tools
        # (get_table_schema / execute_analytics_query read
        # app.state.workspace_client via ToolContext; it was never set,
        # so those tools always failed with "Workspace client not available").
        app.state.workspace_client = ws_client
        grant_manager = init_grant_manager(ws_client=ws_client, settings=settings)
        app.state.grant_manager = grant_manager
        logger.info("Grant Manager initialized")
    except Exception as e:
        logger.warning(f"Failed initializing Grant Manager: {e}", exc_info=True)
        app.state.grant_manager = None

    # Initialize Delivery Service for multi-mode delivery
    try:
        logger.info("Initializing Delivery Service...")
        from src.controller.delivery_service import init_delivery_service
        delivery_service = init_delivery_service(
            settings=settings,
            git_service=getattr(app.state, 'git_service', None),
            grant_manager=getattr(app.state, 'grant_manager', None),
            notifications_manager=getattr(app.state, 'notifications_manager', None),
        )
        app.state.delivery_service = delivery_service
        logger.info(f"Delivery Service initialized (active modes: {[m.value for m in delivery_service.get_active_modes()]})")
    except Exception as e:
        logger.warning(f"Failed initializing Delivery Service: {e}", exc_info=True)
        app.state.delivery_service = None

    # A working copy of before #255 has one shared file of domains, roles and tags
    from src.file_models.legacy_migration import run_legacy_migration
    run_legacy_migration(getattr(app.state, 'git_service', None))

    # Auto-commit of the Git working copy (#259): runs while GIT_AUTO_COMMIT is on
    try:
        from src.controller.git_auto_commit import get_auto_commit_worker
        get_auto_commit_worker().attach(asyncio.get_running_loop())
    except Exception as e:
        logger.warning(f"Failed starting Git auto-commit: {e}", exc_info=True)
    
    # Demo data is loaded on-demand via POST /api/settings/demo-data/load?preset=<retail|hls|fsi|mfg|auto>
    # Each preset is a fully self-contained vertical demo (no implicit content from other packs).
    # Default preset is 'retail' (file: src/backend/src/data/demo_data_retail.sql).
    
    # Ensure SearchManager is initialized and index built
    try:
        from src.common.search_interfaces import SearchableAsset
        from src.controller.search_manager import SearchManager
        logger.info("Initializing SearchManager after data load (app.py)...")
        # The AR manager is a module-level singleton in its routes module; expose it on
        # app.state so it is indexed and receives the SearchManager like the others.
        app.state.authority_resolution_manager = authority_resolution_routes.manager
        app.state.authority_policy_manager = authority_policy_routes.manager
        searchable_managers_instances = []
        for attr_name, manager_instance in list(getattr(app.state, '_state', {}).items()):
            try:
                if isinstance(manager_instance, SearchableAsset) and hasattr(manager_instance, 'get_search_index_items'):
                    searchable_managers_instances.append(manager_instance)
            except Exception:
                continue
        previous_search_manager = getattr(app.state, "search_manager", None)
        app.state.search_manager = SearchManager(searchable_managers=searchable_managers_instances)
        if previous_search_manager is not None:
            previous_search_manager.stop()  # a replaced manager must not keep recovering
        from src.common.app_state import set_app_state_manager
        set_app_state_manager('search_manager', app.state.search_manager)
        app.state.search_manager.build_index()
        for mgr in searchable_managers_instances:
            mgr.set_search_manager(app.state.search_manager)
            # Expose the wired DataContractsManager to non-manager contexts
            # (e.g. workflow_executor) that need to reindex after direct status
            # writes without re-plumbing the SearchManager wiring.
            from src.controller.data_contracts_manager import (
                DataContractsManager, register_live_contracts_manager,
            )
            if isinstance(mgr, DataContractsManager):
                register_live_contracts_manager(mgr)
        from src.common.search_live_index import register_live_search_managers
        register_live_search_managers(searchable_managers_instances)
        logger.info("Search index initialized and built from DB-backed managers (app.py).")
    except Exception as e:
        logger.error(f"Failed initializing or building search index in app.py: {e}", exc_info=True)

    logger.info("Application startup complete.")

# Application Shutdown Event
async def shutdown_event():
    logger.info("Running application shutdown event...")
    # stop() joins the scheduler thread and drains the runs: not on the event loop.
    await asyncio.to_thread(_stop_workflow_scheduler)
    search_manager = getattr(app.state, "search_manager", None)
    if search_manager is not None:
        search_manager.stop()  # the supervisor is a daemon thread; stop() ends its loop
    # Releases the claims of the batch in flight, so its rows aren't held until the
    # lease runs out after a restart. Every worker, not only the active backend's:
    # after a fallback to memory search the Postgres worker may still be running.
    from src.controller.search_backend import PostgresBackend
    await asyncio.to_thread(PostgresBackend.stop_embedding_workers, 10)
    from src.controller.git_auto_commit import get_auto_commit_worker
    await get_auto_commit_worker().shutdown()
    logger.info("Application shutdown complete.")

# --- FastAPI App Instantiation (AFTER defining lifecycle functions) ---

# Define paths
# STATIC_ASSETS_PATH = Path(__file__).parent.parent / "static"
logger.info(f"STATIC_ASSETS_PATH: {STATIC_ASSETS_PATH}")

# mimetypes.add_type('application/javascript', '.js')
# mimetypes.add_type('image/svg+xml', '.svg')
# mimetypes.add_type('image/png', '.png')

# Import version from package
from src import __version__

# Define API tags for Swagger UI ordering
# Grouped by feature category for logical organization
openapi_tags = [
    # Data Products - Core data lifecycle
    {"name": "Data Domains", "description": "Manage data domains for organizing data products"},
    {"name": "Teams", "description": "Manage teams and team members"},
    {"name": "Projects", "description": "Manage projects within teams"},
    {"name": "Tags", "description": "Manage tags and tag namespaces"},
    {"name": "Costs", "description": "Manage cost items and budgets"},
    {"name": "Data Contracts", "description": "Manage data contracts for data products"},
    {"name": "Data Products", "description": "Manage data products and subscriptions"},
    
    # Governance - Standards and approval workflows
    {"name": "Compliance", "description": "Manage compliance policies and runs"},
    {"name": "Approvals", "description": "Manage approval workflows"},
    {"name": "Process Workflows", "description": "Manage process workflows"},
    {"name": "Data Asset Reviews", "description": "Manage data asset review workflows"},

    # Concept Browser - Semantic models and ontologies
    {"name": "Semantic Models", "description": "Manage semantic models and ontologies"},
    {"name": "Semantic Links", "description": "Manage semantic links between entities"},
    {"name": "Industry Ontologies", "description": "Industry Ontology Library for importing standard ontologies"},
    {"name": "Ontology Generator", "description": "LLM-based ontology generation from table metadata"},
    
    # Operations - Monitoring and technical management
    {"name": "Estates", "description": "Manage data estates"},
    {"name": "Master Data Management", "description": "Master data management features"},
    {"name": "Catalog Commander", "description": "Dual-pane catalog explorer"},
    
    # Security - Access control and security features
    {"name": "Security Features", "description": "Advanced security features"},
    {"name": "Access Grants", "description": "Manage time-limited access grants"},
    
    # System - Utilities, configuration, auxiliary services
    {"name": "Metadata", "description": "Manage metadata attachments"},
    {"name": "Workspace", "description": "Workspace asset operations"},
    {"name": "Comments", "description": "Manage comments and discussions"},
    {"name": "Notifications", "description": "Manage user notifications"},
    {"name": "Search", "description": "Search across all assets"},
    {"name": "LLM Search", "description": "AI-powered search"},
    {"name": "Jobs", "description": "Manage background jobs and workflows"},
    {"name": "User", "description": "User information and permissions"},
    {"name": "Audit Trail", "description": "View audit trail logs"},
    {"name": "Change Log", "description": "View change history"},
    {"name": "MCP Server", "description": "Model Context Protocol server"},
    {"name": "MCP Tokens", "description": "Manage MCP access tokens"},
    {"name": "Self Service", "description": "Self-service data product creation"},
    {"name": "Settings", "description": "Application settings and configuration"},
    {"name": "Connections", "description": "Manage external data platform connections"},
    {"name": "Schema Import", "description": "Browse remote systems and import schemas as Ontos assets"},
    {"name": "Asset Bulk", "description": "Bulk import and export of assets via CSV/XLSX"},
    {"name": "Delivery Methods", "description": "Manage delivery methods for output ports"},
]

# Create single FastAPI app with settings dependency
app = FastAPI(
    title="Ontos",
    description="A Databricks App for managing data products, contracts, and more",
    version=__version__,
    dependencies=[Depends(get_settings)],
    on_startup=[startup_event],
    on_shutdown=[shutdown_event],
    openapi_tags=openapi_tags
)

# Errors with a code (CodedValueError) are answered as {code, message, params};
# server errors that repeat an exception's text get a generic message instead
from starlette.exceptions import HTTPException as StarletteHTTPException
from src.common.api_errors import coded_http_exception_handler
app.add_exception_handler(StarletteHTTPException, coded_http_exception_handler)

# Configure CORS
origins = [
    "http://localhost:3000",
    "http://localhost:8000",
    "http://localhost:8001",
    "http://localhost:5173",
    "http://localhost:5174",
    "http://localhost:5175",
    "http://0.0.0.0:5173",
    "http://0.0.0.0:5174",
    "http://0.0.0.0:5175",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add custom middleware (outermost middleware runs first)
app.add_middleware(ErrorHandlingMiddleware)
app.add_middleware(LoggingMiddleware)
app.add_middleware(MaintenanceMiddleware)
# Outermost: the manager singletons get one DB session per request (#1152)
app.add_middleware(ManagerSessionScopeMiddleware)

def _mount_frontend_static(target: FastAPI, static_dir: Path, env: str) -> bool:
    """Mount the built frontend at ``/static`` if it exists.

    Without a frontend build (e.g. a fresh checkout or worktree used for
    backend work, where Vite serves the UI) ``StaticFiles`` would raise at
    import and the backend could not start. The mount is skipped instead; the
    SPA routes then answer 404 "Frontend not built". A deployed app needs the
    build, so outside LOCAL the warning says so.
    """
    if not static_dir.is_dir():
        if env.upper().startswith("LOCAL"):
            logger.warning(
                "Frontend build not found at %s; not serving /static "
                "(run the frontend with Vite, or build it with `npm run build` in src/)",
                static_dir,
            )
        else:
            logger.error(
                "Frontend build not found at %s (ENV=%s); the UI won't be served. "
                "Build it with `npm run build` in src/ before deploying.",
                static_dir, env,
            )
        return False
    target.mount("/static", StaticFiles(directory=static_dir, html=True), name="static")
    return True


# Mount static files for the React application (skip in test mode)
if not settings.TESTING:
    _mount_frontend_static(app, STATIC_ASSETS_PATH, settings.ENV)

# Data Products - Core data lifecycle
data_domains_routes.register_routes(app)
teams_routes.register_routes(app)
projects_routes.register_routes(app)
tags_routes.register_routes(app)
costs_routes.register_routes(app)
quality_routes.register_routes(app)
data_contracts_routes.register_routes(app)
data_product_routes.register_routes(app)
from src.routes import approvals_routes
approvals_routes.register_routes(app)

# Reference Data - Assets, Business Roles & Owners
assets_routes.register_routes(app)
from src.routes import metric_views_routes
metric_views_routes.register_routes(app)
from src.routes import semantic_overlap_routes
semantic_overlap_routes.register_routes(app)
asset_bulk_routes.register_routes(app)
business_roles_routes.register_routes(app)
business_owners_routes.register_routes(app)
delivery_methods_routes.register_routes(app)
from src.routes import delivery_routes
delivery_routes.register_routes(app)  # delivery outbox (#1688)

# Governance - Standards and approval workflows
semantic_models_routes.register_routes(app)
semantic_links_routes.register_routes(app)
industry_ontology_routes.register_routes(app)  # Industry Ontology Library
ontology_schema_routes.register_routes(app)
ontology_generator_routes.register_routes(app)
entity_relationship_routes.register_routes(app)
entity_subscription_routes.register_routes(app)
business_lineage_routes.register_routes(app)
readiness_routes.register_routes(app)
suggestion_routes.register_routes(app)
certification_levels_routes.register_routes(app)
data_product_types_routes.register_routes(app)
lifecycle_stage_groups_routes.register_routes(app)
compliance_templates_routes.register_routes(app)
maturity_routes.register_routes(app)
data_asset_reviews_routes.register_routes(app)
data_catalog_routes.register_routes(app)

# Operations - Monitoring and technical management
compliance_routes.register_routes(app)
estate_manager_routes.register_routes(app)
mdm_routes.register_routes(app)
catalog_commander_routes.register_routes(app)

# Security - Access control and security features
security_features_routes.register_routes(app)
access_policies_routes.register_routes(app)
authority_resolution_routes.register_routes(app)
authority_policy_routes.register_routes(app)
manifests_routes.register_routes(app)
access_grants_routes.register_routes(app)

# System - Utilities, configuration, auxiliary services
metadata_routes.register_routes(app)
workspace_routes.register_routes(app)
comments_routes.register_routes(app)
notifications_routes.register_routes(app)
search_routes.register_routes(app)
llm_search_routes.register_routes(app)
jobs_routes.register_routes(app)
user_routes.register_routes(app)
test_personas_routes.register_routes(app)
navigation_presets_routes.register_routes(app)
audit_routes.register_routes(app)
change_log_routes.register_routes(app)
mcp_routes.register_routes(app)
mcp_tokens_routes.register_routes(app)
self_service_routes.register_routes(app)
workflows_routes.register_routes(app)
settings_routes.register_routes(app)
notification_recipients_routes.register_routes(app)
directory_routes.register_routes(app)
connection_routes.register_routes(app)
schema_import_routes.register_routes(app)
domain_sync_routes.register_routes(app)
term_mapping_routes.register_routes(app)
concept_alignment_routes.register_routes(app)
metadata_generation_routes.register_routes(app)

# Define other specific API routes BEFORE the catch-all
@app.get("/api/time")
async def get_current_time():
    """Get the current time (for testing purposes mostly)"""
    return {'time': time.time()}

@app.get("/api/cache-version")
async def get_cache_version():
    """Get the server cache version for client-side cache invalidation"""
    return {'version': SERVER_STARTUP_TIME, 'timestamp': int(time.time())}

@app.get("/api/version")
async def get_app_version():
    """Get the application version and server start time"""
    return {
        'version': __version__,
        'startTime': SERVER_STARTUP_TIME,
        'timestamp': int(time.time())
    }

# --- Health & retry endpoints ---
@app.get("/api/health", tags=["System"])
async def health_check():
    """Return application health state, including the search backend and engine
    (requested vs active, with the reason for any fallback)."""
    health = dict(app.state.health)
    manager = getattr(app.state, "search_manager", None)
    try:
        health["search"] = manager.search_status() if manager is not None else {"status": "not_initialized"}
    except Exception:
        logger.error("Search status unavailable for /api/health", exc_info=True)
        health["search"] = {"status": "unavailable"}
    return health

# Serializes retries: a second click waits for the running one instead of
# initializing the managers a second time in parallel.
_retry_lock = asyncio.Lock()


@app.post("/api/health/retry", tags=["System"])
async def retry_startup():
    """Re-attempt what failed at startup: the database, the managers, or only the workspace.

    NOTE: intentionally NOT gated by ``PermissionChecker``:
      1. Any authenticated user hitting the UI during a DB outage gets
         served the "retrying DB" interstitial, which POSTs here. Requiring
         a role-level permission would break recovery for non-admins, who
         are the majority of users.
      2. ``PermissionChecker`` transitively requires ``auth_manager`` from
         ``app.state.managers`` — the very thing this endpoint recovers when
         broken — so gating would create a chicken-and-egg failure mode.

    Edge authentication by the Databricks Apps platform still blocks
    anonymous callers in prod.

    When the managers are already running (only the workspace was unavailable),
    a retry first checks the workspace alone and re-initializes the managers
    only once it is reachable, stopping the old job poller first. Retries are
    serialized and run off the event loop, so a click never blocks other
    requests or starts a second poller.
    """
    async with _retry_lock:
        return await run_in_threadpool(_retry_startup_blocking)


def _managers_running() -> bool:
    """True when startup got past the database and the managers without a failure."""
    health = app.state.health
    if not health.get("db_ok") or getattr(app.state, "settings_manager", None) is None:
        return False
    codes = {d.get("code") for d in health.get("warning_details", [])}
    return "manager_init_failed" not in codes and health.get("seed_ok", True)


def _stop_job_polling() -> None:
    """Stop the running managers' job poller and workflow scheduler before they are replaced."""
    jobs_manager = getattr(app.state, "jobs_manager", None)
    if jobs_manager is not None:
        try:
            jobs_manager.stop_background_polling()
        except Exception as e:
            logger.warning(f"Could not stop the job poller before re-initializing: {e}")
    _stop_workflow_scheduler()


def _stop_workflow_scheduler() -> None:
    """Stop the workflow scheduler thread (#941), if one runs."""
    scheduler = getattr(app.state, "workflow_scheduler", None)
    if scheduler is not None:
        try:
            scheduler.stop()
        except Exception as e:
            logger.warning(f"Could not stop the workflow scheduler: {e}")


def _close_replaced_manager_session(old_session) -> None:
    """Close the DB session of managers a re-initialization just replaced.

    ``initialize_managers`` opens a long-lived session for the manager
    singletons. When the retry rebuilds them, the previous session would stay
    open (``idle in transaction``, holding its locks) until the process exits.
    """
    if old_session is None or old_session is getattr(app.state, "manager_db_session", None):
        return
    if isinstance(old_session, ManagerSession):
        # Per-request sessions end with their requests (#1152); close those the old
        # managers opened outside a scope
        old_session.dispose()
        return
    try:
        old_session.rollback()
    except Exception as e:
        logger.warning(f"Could not roll back the replaced managers' DB session: {e}")
    try:
        old_session.close()
    except Exception as e:
        logger.warning(f"Could not close the replaced managers' DB session: {e}")


def _retry_startup_blocking():
    if _managers_running():
        if app.state.health.get("ws_ok"):
            return {"status": "ok", "health": app.state.health}
        try:
            if not get_workspace_client(settings=get_settings()):
                raise RuntimeError("WorkspaceClient returned None.")
        except Exception as e:
            logger.warning(f"Workspace client still unavailable on retry: {e}", exc_info=True)
            return {"status": "ok", "health": app.state.health}
        logger.info("Workspace client reachable again; re-initializing the managers with it.")
    elif not app.state.health.get("db_ok"):
        try:
            initialize_database()
            app.state.health["db_ok"] = True
            app.state.health["db_error"] = None
            app.state.health["db_error_code"] = None
        except Exception as e:
            set_db_error(app.state.health)
            logger.critical(f"Database retry failed: {e}", exc_info=True)
            return JSONResponse(
                {"status": "error", "detail": health_issue("database_unavailable")},
                status_code=503,
            )

    try:
        app.state.health["warnings"] = []  # Reset warnings before retry
        app.state.health["warning_details"] = []
        app.state.health["seed_ok"] = True  # Reset seed health; initialize_managers will flip if it fails
        app.state.health["seed_error"] = None
        app.state.health["seed_error_code"] = None
        old_manager_session = getattr(app.state, "manager_db_session", None)
        _stop_job_polling()
        initialize_managers(app)  # Sets health["ws_ok"] / health["seed_ok"] internally
        if _managers_running():
            # Only when every manager was rebuilt: after a partial failure some
            # of the old managers may still be using the old session.
            _close_replaced_manager_session(old_manager_session)
        _seed_default_workflows()
    except Exception as e:
        add_health_warning(app.state.health, "manager_init_failed")
        logger.error(f"Manager init failed on retry: {e}", exc_info=True)

    if not app.state.health.get("seed_ok", True):
        return JSONResponse(
            {"status": "error", "detail": health_issue("seeding_failed")}, status_code=503
        )

    return {"status": "ok", "health": app.state.health}

def _is_spa_fallback_path(full_path: str) -> bool:
    """True if an unmatched GET for ``full_path`` should fall through to the SPA.

    Pulled out so the exclusion logic can be unit-tested independently of the
    actual catch-all registration (which is skipped under ``TESTING=true``).
    "mcp" / "mcp/*" is excluded so unmatched MCP paths 404 instead of returning
    SPA HTML — strict equality + slash prefix so ``mcpfoo`` isn't swept into
    the exclusion.
    """
    if full_path.startswith("api/") or full_path.startswith("static/"):
        return False
    if full_path == "mcp" or full_path.startswith("mcp/"):
        return False
    if full_path in ("docs", "redoc", "openapi.json"):
        return False
    return True


def _spa_response(full_path: str, static_dir: Path):
    """Response of the SPA catch-all for ``full_path``.

    Frontend routes get ``index.html`` (404 "Frontend not built" without a
    build). Paths the SPA must not answer (``api/``, ``static/``, ``mcp``,
    docs) that no router or mount handled are a plain 404: this route matched
    them, so FastAPI's own 404 doesn't apply (returning nothing was a 200).
    """
    if not _is_spa_fallback_path(full_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    spa_index = static_dir / "index.html"
    if spa_index.is_file():
        return FileResponse(spa_index, media_type="text/html")
    logger.error(f"SPA index.html not found at {spa_index}")
    return HTMLResponse(
        content="<html><body>Frontend not built or index.html missing.</body></html>",
        status_code=404,
    )


# Define the SPA catch-all route LAST (skip in test mode)
if not settings.TESTING:
    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        return _spa_response(full_path, STATIC_ASSETS_PATH)

logger.info("All routes registered.")

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
