# Set test environment variables BEFORE any app imports
# This prevents the app from running startup tasks (database init, etc.) during import
import logging
import os
import tempfile as _tempfile

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

# Provide non-secret defaults for required Settings fields so the suite
# is runnable without a local .env. Real environments (CI or developer
# .env) still take precedence via setdefault.
os.environ.setdefault('DATABRICKS_HOST', 'https://test-databricks.local')
os.environ.setdefault('DATABRICKS_WAREHOUSE_ID', 'test-warehouse')
os.environ.setdefault('APP_AUDIT_LOG_DIR', _tempfile.gettempdir())

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session, sessionmaker
from unittest.mock import MagicMock
import tempfile
import shutil

# Now safe to import app - startup tasks will be skipped
from src.app import app
from src.common.database import Base, get_db, set_session_factory # Import setter
from src.common.dependencies import get_settings_manager
from src.common.config import Settings # Import the main Settings model
from src.controller.settings_manager import SettingsManager
from src.controller.authorization_manager import AuthorizationManager
from src.controller.data_domains_manager import DataDomainManager  # Add this
from src.repositories.data_domain_repository import DataDomainRepository  # Add this
from src.common.authorization import get_user_details_from_sdk
from src.common.manager_dependencies import get_data_domain_manager  # Add this
from src.models.users import UserInfo
from src.db_models.audit_log import AuditLogDb
from src.common.manager_dependencies import get_auth_manager
from src.db_models.data_products import DataProductDb
from src.models.data_products import DataProduct
# Import all DB models so SQLAlchemy knows about them when creating tables
from src.db_models.data_domains import DataDomain  # Add this
from src.db_models.settings import AppRoleDb  # Already created by settings fixture but good to be explicit
from src.tests.fixture_support import build_test_settings, make_sqlite_test_engine, new_mock_workspace_client
import uuid
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql import sqltypes


@compiles(sqltypes.UUID, "sqlite")
def _uuid_as_char32_on_sqlite(type_, compiler, **kw):
    """Store UUID columns as text on SQLite.

    The models use the Postgres UUID type, which SQLite renders as ``UUID``.
    That name gives the column NUMERIC affinity, so a uuid4 whose hex is all
    digits, or digits with one ``e``, is stored as a number and fails to read
    back (``'float' object has no attribute 'replace'``). ``CHAR(32)``, what
    SQLAlchemy uses for its generic ``Uuid`` on SQLite, has TEXT affinity.
    """
    return "CHAR(32)"


# In-memory SQLite database for testing
# IMPORTANT: Use a single shared connection to persist schema across test functions
test_engine = make_sqlite_test_engine()


TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture
def seeded_product_types(db_session):
    """The built-in data product types, which startup and the b11 migration seed.

    A plain product create or update only accepts an existing, active type
    (only imports add new ones), so tests that send ``productType`` need them.
    """
    from src.repositories.data_product_types_repository import data_product_types_repo

    data_product_types_repo.seed_defaults(db_session)
    db_session.flush()


@pytest.fixture(scope="session")
def temp_audit_log_dir():
    # Create a temporary directory for audit logs
    d = tempfile.mkdtemp()
    yield d
    # Clean up the directory after tests
    shutil.rmtree(d)


@pytest.fixture(scope="session", autouse=True)
def setup_test_database(temp_audit_log_dir): # Add temp_audit_log_dir dependency if needed for settings
    """
    Fixture to create all tables in the in-memory SQLite database once per test session.
    Initializes the global session factory for use by get_db().
    """
    # Initialize the global session factory so get_db() doesn't raise an error
    # This allows the original get_db() to work, but we'll override it per-test for transaction isolation
    set_session_factory(TestingSessionLocal)
    
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine) # Clean up after tests


@pytest.fixture(scope="session", autouse=True)
def _hermetic_git_config(tmp_path_factory):
    """Every git call in the suite, the tests' own and the app's (GitPython,
    subprocess), ignores the developer's global and system git config.

    A global ``core.hooksPath`` (the Databricks git hooks, say) otherwise runs on
    the throwaway repos: on the app's clone of an empty remote, which commits, and
    on the bare remotes, which only the global config reaches (a push's
    ``receive-pack`` doesn't see the ``-c`` of the client). ``GIT_CONFIG_GLOBAL``
    points the git CLI at a config of the suite's (also in place of
    ``$XDG_CONFIG_HOME/git/config``) and ``GIT_CONFIG_NOSYSTEM`` drops the
    system one. That config only holds a fixed identity, so commits work without
    a local one, and points the default ignore and attributes files away from
    ``$XDG_CONFIG_HOME``.

    GitPython reads its config files itself, ignoring both variables:
    ``~/.gitconfig``, ``$XDG_CONFIG_HOME/git/config`` and ``/etc/gitconfig``, and
    it runs the commit hooks of ``index.commit`` from that config. Its two
    lookups of those paths are pointed at the same files. ``HOME`` stays as it is:
    subprocesses such as ``hatch run alembic`` need the developer's.
    """
    import git as gitpython
    import git.config as gitpython_config

    config = tmp_path_factory.mktemp("git-global") / "gitconfig"
    config.write_text(
        "[user]\n\tname = Ontos Tests\n\temail = ontos-tests@example.com\n"
        f"[core]\n\texcludesFile = {os.devnull}\n\tattributesFile = {os.devnull}\n"
    )
    outside = {"global": str(config), "user": os.devnull, "system": os.devnull}
    get_config_path = gitpython_config.get_config_path
    repo_config_path = gitpython.Repo._get_config_path

    def suite_config_path(config_level):
        return outside.get(config_level) or get_config_path(config_level)

    def suite_repo_config_path(self, config_level, git_dir=None):
        return outside.get(config_level) or repo_config_path(self, config_level, git_dir)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gitpython_config, "get_config_path", suite_config_path)
        mp.setattr(gitpython.Repo, "_get_config_path", suite_repo_config_path)
        mp.setenv("GIT_CONFIG_GLOBAL", str(config))
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        # GIT_CONFIG_COUNT/KEY_n/VALUE_n would add config on top of every repo's;
        # GIT_DIR and the like (set when the suite runs from a git hook) would
        # point the tests' git calls at the developer's repository
        for name in [k for k in os.environ if k.startswith("GIT_CONFIG_")
                     and k not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")]:
            mp.delenv(name)
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                     "GIT_COMMON_DIR", "GIT_CONFIG_PARAMETERS"):
            mp.delenv(name, raising=False)
        yield config


def _is_pytests_handler(handler) -> bool:
    """pytest's own capture handlers, which it adds and removes around each phase."""
    return type(handler).__module__.startswith("_pytest")


@pytest.fixture(autouse=True)
def _restore_logging():
    """A test that reconfigures logging doesn't leave it changed for the next one.

    Running the Alembic migrations, for one, calls ``fileConfig(alembic.ini)``: the
    root logger at WARNING with a console handler of its own, ``sqlalchemy.engine``
    and ``alembic`` at levels of their own, and every logger that existed before
    disabled (``disable_existing_loggers``). A test after it sees the root at
    WARNING (``setup_logging``'s ``basicConfig`` does nothing once the root has a
    handler; ``TestLogging::test_setup_logging_default`` failed so), and no
    records from a disabled logger. ``setup_logging`` itself
    gives the uvicorn loggers handlers of their own and stops their propagation.

    Every logger that existed before the test gets its level, handlers,
    ``propagate`` and ``disabled`` back, and one created during it is enabled
    again; pytest's capture handlers are left to pytest.
    """
    manager = logging.Logger.manager
    loggers = [logging.getLogger()] + [lg for lg in list(manager.loggerDict.values())
                                       if isinstance(lg, logging.Logger)]
    before = [(lg, lg.level, lg.propagate, lg.disabled,
               [h for h in lg.handlers if not _is_pytests_handler(h)]) for lg in loggers]
    manager_disable = manager.disable
    yield
    removed = []
    for lg, level, propagate, disabled, handlers in before:
        if lg.level != level:
            lg.setLevel(level)
        lg.propagate, lg.disabled = propagate, disabled
        for handler in list(lg.handlers):
            if handler not in handlers and not _is_pytests_handler(handler):
                lg.removeHandler(handler)
                removed.append(handler)
        for handler in handlers:
            if handler not in lg.handlers:
                lg.addHandler(handler)
    # A logger created during the test starts enabled; a fileConfig disabled it
    known = {id(lg) for lg, *_ in before}
    for lg in list(manager.loggerDict.values()):
        if isinstance(lg, logging.Logger) and id(lg) not in known and lg.disabled:
            lg.disabled = False
    attached = {id(h) for lg, *_ in before for h in lg.handlers}
    for handler in {id(h): h for h in removed}.values():
        if id(handler) not in attached:
            handler.close()  # a FileHandler's file
    if manager.disable != manager_disable:
        logging.disable(manager_disable)


@pytest.fixture(autouse=True)
def _agreement_delivery_inline():
    """Agreement delivery after a grant decision runs inline in tests (no background thread)."""
    from src.controller import access_agreements

    access_agreements.set_inline_delivery(True)
    yield
    access_agreements.set_inline_delivery(False)


@pytest.fixture(autouse=True)
def _own_search_lock_keys(monkeypatch):
    """The search index, rebuild and reconcile advisory locks are keyed on
    (key, hashtext(schema)). The PG suites use a throwaway schema per test, but a test
    that holds a lock from a plain connection, or two tests on the same schema (public),
    would still stall or skip another xdist worker's test. So each test also gets its
    own first keys, read by the app code at call time. They are 32-bit (the two-key
    lock form) and never the production keys 866001-866003. ``search_lock_keys`` hands
    them to a test that loads its own copy of a job module (the reindex job)."""
    import uuid

    from src.repositories import search_engine, search_repository

    base = 0x4000_0000 + (uuid.uuid4().int % 0x0FFF_FFFF) * 4  # base + 2 < 2**31
    monkeypatch.setattr(search_engine, "SEARCH_INDEX_LOCK_KEY", base)
    monkeypatch.setattr(search_repository, "RECONCILE_LOCK_KEY", base + 1)
    monkeypatch.setattr(search_repository, "SEARCH_REBUILD_LOCK_KEY", base + 2)
    return {"index": base, "reconcile": base + 1, "rebuild": base + 2}


@pytest.fixture()
def search_lock_keys(_own_search_lock_keys):
    return _own_search_lock_keys


@pytest.fixture(autouse=True)
def _fresh_lifecycle_cache():
    """The lifecycle service caches the stage groups per process: a group another
    test stored (and rolled back) must not leak into the next test."""
    from src.controller.lifecycle_service import lifecycle_service

    lifecycle_service.invalidate()
    yield
    lifecycle_service.invalidate()


def _no_workspace_for_group_membership():
    raise RuntimeError('no workspace for group membership in tests')


@pytest.fixture(autouse=True)
def _no_group_directory():
    """Group membership (``GroupDirectory``, #1789) reads no workspace in tests.

    Its cache is per process, and its default client would wait for the fake
    DATABRICKS_HOST to time out. A test that needs members installs its own
    directory with ``set_group_directory``.
    """
    from src.common.group_membership import GroupDirectory, set_group_directory

    set_group_directory(GroupDirectory(client_factory=_no_workspace_for_group_membership))
    yield
    set_group_directory(None)


@pytest.fixture(scope="function", autouse=True)
def db_session(setup_test_database): # Depends on the session-scoped setup
    """
    Provides a database session for each test function, with transaction rollback.
    This fixture is autouse=True so it runs for ALL tests, ensuring get_db() is overridden.
    """
    connection = test_engine.connect()
    transaction = connection.begin()
    db = TestingSessionLocal(bind=connection)

    # Override get_db to return our test session
    # Must be a generator function (context manager) to match the original get_db signature
    def override_get_db():
        try:
            yield db
        finally:
            pass  # We manage the session lifecycle in the fixture itself

    # Set the override BEFORE any test code runs
    app.dependency_overrides[get_db] = override_get_db

    # The app's manager singletons (ManagerSession, #1152) use this test's session,
    # as get_db does above: the one connection (StaticPool) holds the test's
    # transaction, which ending a manager session must not roll back
    from src.common.database import override_manager_session_factory
    db.info["kept_open"] = True
    override_manager_session_factory(lambda: db)

    # A session's rollback() ends the test's transaction too, and what is committed
    # after it is written for real: the row stayed for the next test (a ChangeLogDb
    # row of test_asset_delete_cleanup's, seen by test_change_log_repository's
    # counts). Real commits are counted, and after such a test the tables are
    # emptied, as the integration conftest builds its database again.
    commits = []

    def count_commit(conn):
        commits.append(conn)

    event.listen(test_engine, "commit", count_commit)

    yield db

    # Cleanup
    event.remove(test_engine, "commit", count_commit)
    try:
        override_manager_session_factory(None)
        db.close()
        transaction.rollback()
        connection.close()
        if commits:
            _empty_unit_test_tables()
        _remove_rows_that_escaped_the_rollback()
    finally:
        # Remove the override after the test
        app.dependency_overrides.pop(get_db, None)


def _remove_rows_that_escaped_the_rollback():
    """Leave the database as empty as the test found it.

    Every test starts on empty tables, and the rollback above is meant to keep
    it so. Some rows get past it: code under test that rolls back on an error
    path also rolls back this fixture's outer transaction (the session joins it
    in SQLAlchemy's default ``conservative_savepoint`` mode), so whatever it
    writes afterwards, an audit or change log row, is committed; and a session
    of its own (``get_db_session``) shares the one in-memory connection and
    commits it. Such rows then broke whole-table assertions of whichever test
    ran next on the same xdist worker. Checking each table costs a few
    milliseconds per test.
    """
    from sqlalchemy import delete, select

    with test_engine.connect() as conn:
        leftovers = [
            table for table in reversed(Base.metadata.sorted_tables)
            if conn.execute(select(1).select_from(table).limit(1)).first() is not None
        ]
        for table in leftovers:
            conn.execute(delete(table))
        conn.commit()


def _empty_unit_test_tables() -> None:
    """Delete every row of the unit-test database: it is empty between tests."""
    with test_engine.begin() as conn:
        existing = set(inspect(conn).get_table_names())
        for table in reversed(Base.metadata.sorted_tables):
            if table.name in existing:
                conn.execute(table.delete())


@pytest.fixture(scope="function")
def mock_workspace_client():
    return new_mock_workspace_client()


@pytest.fixture(scope="function")
def mock_test_user():
    """Provides a test user for authentication in tests."""
    return UserInfo(
        username="test_user",
        email="test@example.com",
        user="test_user",
        ip="127.0.0.1",
        groups=["test_admins"]
    )


@pytest.fixture(scope="function")
def verify_audit_log(db_session: Session):
    """Helper fixture to verify audit log entries."""
    def _verify(
        feature: str,
        action: str,
        success: bool = True,
        username: str = "test_user",
        check_details: dict = None
    ):
        audit = db_session.query(AuditLogDb).filter_by(
            feature=feature,
            action=action,
            username=username
        ).order_by(AuditLogDb.timestamp.desc()).first()

        assert audit is not None, f"No audit log found for feature='{feature}', action='{action}', username='{username}'"
        assert audit.success == success, f"Expected success={success}, got {audit.success}"

        if check_details:
            import json
            details = json.loads(audit.details) if audit.details else {}
            for key, expected_value in check_details.items():
                assert key in details, f"Expected key '{key}' not found in audit details"
                assert details[key] == expected_value, f"Expected details['{key}']={expected_value}, got {details[key]}"

        return audit

    return _verify


@pytest.fixture(scope="function")
def test_settings(temp_audit_log_dir: str) -> Settings:
    return build_test_settings(temp_audit_log_dir)


@pytest.fixture(scope="function")
def client(db_session: Session, test_settings: Settings, mock_workspace_client: MagicMock, mock_test_user: UserInfo):
    """
    Provides a TestClient instance.
    Overrides get_settings_manager to use test_settings and a mock_workspace_client.
    Overrides get_user_details_from_sdk to use mock_test_user for authentication.
    Overrides get_auth_manager to use a test AuthorizationManager.
    Ensures default roles are created by SettingsManager.
    """

    # This is the actual SettingsManager instance that will be used by the app during tests
    # when get_settings_manager is called.
    settings_manager_instance = SettingsManager(
        db=db_session,
        settings=test_settings,
        workspace_client=mock_workspace_client
    )

    # Call ensure_default_roles_exist to populate necessary roles for tests
    # This needs to happen after the SettingsManager is configured with test_settings
    # as it might use settings like APP_ADMIN_DEFAULT_GROUPS
    try:
        settings_manager_instance.ensure_default_roles_exist()
        db_session.commit() # Commit role creation if successful
    except Exception as e:
        db_session.rollback() # Rollback on error
        print(f"Error ensuring default roles in test setup: {e}")
        # Depending on test needs, you might want to raise this exception
        # or log it and proceed if roles are not critical for all tests.
        # For now, we'll print and proceed.
        # raise # Uncomment to make test setup fail if role creation fails

    # Create AuthorizationManager instance for tests
    authorization_manager_instance = AuthorizationManager(
        settings_manager=settings_manager_instance
    )
    
    # Create DataDomainManager instance for tests
    data_domain_repository = DataDomainRepository()
    data_domain_manager_instance = DataDomainManager(
        repository=data_domain_repository
    )

    def override_get_settings_manager():
        return settings_manager_instance

    def override_get_auth_manager():
        return authorization_manager_instance
    
    def override_get_data_domain_manager():
        return data_domain_manager_instance

    async def override_get_user_details():
        return mock_test_user

    original_get_settings_manager = app.dependency_overrides.get(get_settings_manager)
    original_get_auth_manager = app.dependency_overrides.get(get_auth_manager)
    original_get_data_domain_manager = app.dependency_overrides.get(get_data_domain_manager)
    original_get_user_details = app.dependency_overrides.get(get_user_details_from_sdk)

    app.dependency_overrides[get_settings_manager] = override_get_settings_manager
    app.dependency_overrides[get_auth_manager] = override_get_auth_manager
    app.dependency_overrides[get_data_domain_manager] = override_get_data_domain_manager
    app.dependency_overrides[get_user_details_from_sdk] = override_get_user_details

    with TestClient(app) as c:
        yield c

    if original_get_settings_manager:
        app.dependency_overrides[get_settings_manager] = original_get_settings_manager
    else:
        app.dependency_overrides.pop(get_settings_manager, None)

    if original_get_auth_manager:
        app.dependency_overrides[get_auth_manager] = original_get_auth_manager
    else:
        app.dependency_overrides.pop(get_auth_manager, None)
    
    if original_get_data_domain_manager:
        app.dependency_overrides[get_data_domain_manager] = original_get_data_domain_manager
    else:
        app.dependency_overrides.pop(get_data_domain_manager, None)

    if original_get_user_details:
        app.dependency_overrides[get_user_details_from_sdk] = original_get_user_details
    else:
        app.dependency_overrides.pop(get_user_details_from_sdk, None)


# ============================================================================
# Data Product Fixtures
# ============================================================================

@pytest.fixture
def sample_data_product(db_session: Session):
    """Create and return a sample data product in the database."""
    product_data = DataProductDb(
        id=str(uuid.uuid4()),
        name="Sample Test Product",
        version="1.0.0",
        status="draft",
        product_type="sourceAligned",
        owner="test@example.com",
        description='{"purpose": "Test product for fixtures"}',
    )
    db_session.add(product_data)
    db_session.commit()
    db_session.refresh(product_data)
    return product_data


@pytest.fixture
def sample_data_product_dict():
    """Return a dictionary representing a data product for API calls."""
    return {
        "id": str(uuid.uuid4()),
        "name": "API Test Product",
        "description": {"purpose": "Test product for API testing"},
        "version": "1.0.0",
        "productType": "sourceAligned",
        "status": "draft",
        "owner": "test@example.com",
        "tags": ["test", "fixture"],
    }


@pytest.fixture
def multiple_data_products(db_session: Session):
    """Create multiple data products for list/pagination testing."""
    products = []
    for i in range(5):
        product = DataProductDb(
            id=str(uuid.uuid4()),
            name=f"Test Product {i}",
            version="1.0.0",
            status="draft" if i < 2 else "active",
            product_type="sourceAligned",
            owner=f"owner{i}@example.com",
            description=f'{{"purpose": "Test product {i}"}}',
        )
        db_session.add(product)
        products.append(product)

    db_session.commit()
    for product in products:
        db_session.refresh(product)

    return products 