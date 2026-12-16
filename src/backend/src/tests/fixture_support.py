"""Builders shared by the root and the integration ``conftest.py``.

Under ``--import-mode=importlib`` one conftest can't import another, so what
both need lives here.
"""
from unittest.mock import MagicMock

from databricks.sdk import WorkspaceClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from src.common.config import Settings

SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"


# pysqlite starts its transaction lazily, at the first write: a savepoint
# (``begin_nested``) taken before it is then the outermost transaction, and its
# release commits past the test's rollback, leaking rows into later tests.
# SQLAlchemy's recipe: let SQLAlchemy emit BEGIN itself. The one connection is
# shared (StaticPool): a second session opened during a test joins the
# transaction already open on it.
def _sqlite_no_implicit_begin(dbapi_connection, _record):
    dbapi_connection.isolation_level = None


def _sqlite_begin(connection):
    if not connection.connection.dbapi_connection.in_transaction:
        connection.exec_driver_sql("BEGIN")


def make_sqlite_test_engine() -> Engine:
    """An in-memory SQLite database on one shared connection."""
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        connect_args={"check_same_thread": False},  # check_same_thread is needed for SQLite
        poolclass=StaticPool,  # one connection, so the in-memory schema persists
    )
    event.listen(engine, "connect", _sqlite_no_implicit_begin)
    event.listen(engine, "begin", _sqlite_begin)
    return engine


def new_mock_workspace_client() -> MagicMock:
    """A mocked WorkspaceClient whose listings are empty."""
    mock_client = MagicMock(spec=WorkspaceClient)
    # Configure default return values for methods that might be called during setup or basic tests
    # For example, if settings_manager.get_job_clusters() is called via settings_manager.get_settings()
    mock_client.clusters.list.return_value = []  # No clusters by default

    # Mock catalog operations
    mock_client.catalogs.list.return_value = []
    mock_client.schemas.list.return_value = []
    mock_client.tables.list.return_value = []

    # Mock job operations
    mock_client.jobs.list.return_value = []
    mock_client.jobs.get.return_value = MagicMock()

    # Mock workspace operations
    mock_client.workspace.list.return_value = []

    return mock_client


def build_test_settings(audit_log_dir: str) -> Settings:
    """The Settings the tests run with."""
    return Settings(
        DATABRICKS_HOST="https://test-databricks.com",
        DATABRICKS_WAREHOUSE_ID="test_warehouse_id",
        DATABRICKS_CATALOG="test_catalog",
        DATABRICKS_SCHEMA="test_schema",
        DATABRICKS_VOLUME="test_volume",
        DATABRICKS_TOKEN="test_token_val",  # Even if optional, good to have a mock value
        APP_AUDIT_LOG_DIR=audit_log_dir,  # Use temp dir for tests
        APP_ADMIN_DEFAULT_GROUPS='["test_admins"]',  # JSON string
        ENV="TEST",
        DEBUG=True,
        # Provide other required fields from your Settings model or ones with impactful defaults
        # For example, if PGHOST is used conditionally, provide it or ensure logic handles its absence
        PGHOST="localhost_test_db",
    )
