"""Fixtures for the route-level integration tests.

The root ``client`` fixture only overrides a few dependencies, so every route
that reads a manager from ``app.state`` (audit, data products, data contracts,
...) answered 503. Here ``client`` gives the app the managers its own
``initialize_managers`` builds, on the test database and a mocked workspace
client, and puts ``app.state`` back afterwards.

The managers are built once per session (#1174), not for every test: building
them parses the bundled taxonomies and seeds roles, the default team, tag
namespace and asset types, about a second per test. The session builds them on
an integration database of its own, where that seed data is committed; the
tests that use ``client`` run on it, the others keep the empty database of the
root fixtures. Before each test that uses ``client``:

- every object the managers are made of is put back as startup left it
  (attribute values, and copies of the dicts, lists and sets they hold), so a
  test that changes a manager's state doesn't change it for the next test;
- what a test can configure takes the place of what the session built with:
  the test's ``test_settings``, ``mock_workspace_client`` and a database session
  on the test's connection;
- each RDF graph is a fresh copy of the one startup loaded.

Everything the app writes during the test goes through sessions bound to the
test's connection, so it is rolled back with the test's transaction and never
reaches other tests. A session's ``rollback()`` ends that transaction, though,
and what is committed after it is written for real: after such a test the
integration database and its managers are built again.
"""
import enum
import sys
import types
from typing import Any, Callable, Dict, List, Tuple

import pytest
from databricks.sdk.errors import NotFound
from fastapi.testclient import TestClient
from pydantic import BaseModel
from rdflib import ConjunctiveGraph, Graph
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from src.app import app
from src.common import app_state as app_state_module
from src.common import database
from src.common import workspace_client as workspace_client_module
from src.common.authorization import get_user_details_from_sdk
from src.common.database import Base, get_db
from src.tests.fixture_support import (
    build_test_settings,
    make_sqlite_test_engine,
    new_mock_workspace_client,
)

_WS_GETTERS = ('get_workspace_client', 'get_obo_workspace_client')

# --- Quarantine (#1051) ------------------------------------------------------
# Tests that fail on `development` for a known reason are skipped, so the rest of
# the suite can run in CI. Fix and remove entries one at a time, as with the
# unit tests' collect_ignore list.
QUARANTINE: dict = {}


def _quarantine_reason(nodeid: str):
    """The reason for a quarantined test, matched on the module, class or test."""
    local_id = nodeid.split('tests/integration/', 1)[-1]
    parts = local_id.split('::')
    for end in range(len(parts), 0, -1):
        reason = QUARANTINE.get('::'.join(parts[:end]))
        if reason:
            return reason
    return None


def pytest_collection_modifyitems(config, items):
    for item in items:
        reason = _quarantine_reason(item.nodeid)
        if reason:
            item.add_marker(pytest.mark.skip(reason=f'Quarantined (#1051): {reason}'))


def _route_workspace_getters(monkeypatch, mock_client) -> None:
    """Make every workspace client lookup in ``src`` return ``mock_client``.

    No volume holds overrides (e.g. test personas): reads fall back to the
    bundled files instead of parsing a MagicMock.
    """
    mock_client.files.download.side_effect = NotFound('not found in tests')
    originals = {name: getattr(workspace_client_module, name) for name in _WS_GETTERS}

    def _mock_client(*args, **kwargs):
        return mock_client

    for module in list(sys.modules.values()):
        if not getattr(module, '__name__', '').startswith('src.'):
            continue
        for name, original in originals.items():
            if getattr(module, name, None) is original:
                monkeypatch.setattr(module, name, _mock_client)


@pytest.fixture(autouse=True)
def no_workspace_network(monkeypatch, mock_workspace_client):
    """Route every workspace client lookup to the mock.

    Without it, routes that build a client (groups, test personas, ...) try to
    reach the fake DATABRICKS_HOST and hang until the SDK gives up.
    """
    _route_workspace_getters(monkeypatch, mock_workspace_client)
    yield mock_workspace_client


@pytest.fixture(autouse=True)
def entitlements_file_copy(monkeypatch, tmp_path):
    """Keep the entitlements routes from rewriting the repo's entitlements.yaml.

    Their module-level manager saves every change to the file it loaded.
    """
    import shutil

    from src.routes import entitlements_routes

    manager = entitlements_routes.entitlements_manager
    if manager._yaml_path:
        copy = tmp_path / 'entitlements.yaml'
        shutil.copy(manager._yaml_path, copy)
        monkeypatch.setattr(manager, '_yaml_path', str(copy))
    yield


# --- Managers once per session -------------------------------------------------


def _copy_graph(graph: Graph) -> Graph:
    """A copy of an RDF graph: its triples, named graphs and prefixes."""
    if isinstance(graph, ConjunctiveGraph):
        copy = type(graph)(identifier=graph.default_context.identifier)
        for context in graph.contexts():
            target = copy.get_context(context.identifier)
            copy.store.add_graph(target)
            copy.addN((s, p, o, target) for s, p, o in context)
    else:
        copy = type(graph)(identifier=graph.identifier)
        copy += graph
    for prefix, namespace in graph.namespaces():
        copy.bind(prefix, namespace, override=True, replace=True)
    return copy


class _PristineGraph:
    """A graph as startup left it; every test gets a copy."""

    def __init__(self, graph: Graph):
        self.graph = _copy_graph(graph)


_CONTAINERS = (dict, list, set, frozenset, tuple)


def _is_app_object(value: Any) -> bool:
    """An object of the app (``src``) whose attributes a test may change.

    Data (Pydantic models, ORM rows, enum members) and code (classes,
    functions) are kept as they are.
    """
    if isinstance(value, (type, types.ModuleType, types.FunctionType, types.MethodType,
                          BaseModel, enum.Enum)):
        return False
    if not type(value).__module__.startswith('src.'):
        return False
    if not hasattr(value, '__dict__') or '_sa_instance_state' in vars(value):
        return False
    return True


def _rebuild_container(value, convert: Callable[[Any], Any]):
    """A new container of the same type, with ``convert`` applied to its items."""
    if isinstance(value, dict):
        copy = value.copy()  # keeps the type and, for a defaultdict, its factory
        for key in copy:
            copy[key] = convert(value[key])
        return copy
    if type(value) in (list, set, frozenset, tuple):
        return type(value)(convert(item) for item in value)
    return value  # a named tuple or another subclass: kept as it is


class _AppStateSnapshot:
    """The objects ``initialize_managers`` built, to put back before each test.

    ``placeholders`` are objects the session built with in place of what a test
    configures (settings, workspace client, database session); ``restore``
    puts the test's objects in their place.
    """

    def __init__(self, roots: Dict[str, Any], placeholders: Dict[str, Any]):
        self._placeholders = placeholders
        self._placeholder_names = {id(value): name for name, value in placeholders.items()}
        self._objects: List[Tuple[Any, Dict[str, Any]]] = []
        self._seen: set = set()
        self._graphs: Dict[int, _PristineGraph] = {}
        self._roots = {name: self._capture(value) for name, value in roots.items()}

    def _capture(self, value: Any) -> Any:
        if id(value) in self._placeholder_names:
            return value
        if isinstance(value, Graph):
            if id(value) not in self._graphs:
                self._graphs[id(value)] = _PristineGraph(value)
            return self._graphs[id(value)]
        if isinstance(value, _CONTAINERS):
            return _rebuild_container(value, self._capture)
        if _is_app_object(value) and id(value) not in self._seen:
            self._seen.add(id(value))
            saved = {key: self._capture(item) for key, item in vars(value).items()}
            self._objects.append((value, saved))
        return value

    def restore(self, **replacements: Any) -> Dict[str, Any]:
        """Put every captured object back, and return the roots.

        ``replacements`` maps a placeholder's name to the test's object.
        """
        substitutes = {
            id(self._placeholders[name]): value for name, value in replacements.items()
        }
        graphs: Dict[int, Graph] = {}

        def convert(value: Any) -> Any:
            if id(value) in substitutes:
                return substitutes[id(value)]
            if isinstance(value, _PristineGraph):
                if id(value) not in graphs:
                    graphs[id(value)] = _copy_graph(value.graph)
                return graphs[id(value)]
            if isinstance(value, _CONTAINERS):
                return _rebuild_container(value, convert)
            return value

        for obj, saved in self._objects:
            attributes = vars(obj)
            attributes.clear()
            attributes.update({key: convert(item) for key, item in saved.items()})
        return {name: convert(value) for name, value in self._roots.items()}


def _copy_containers(value: Any) -> Any:
    """``value`` with the containers in it copied, at every level."""
    if isinstance(value, _CONTAINERS):
        return _rebuild_container(value, _copy_containers)
    return value


def _connector_registry():
    from src.connectors.registry import get_registry

    return get_registry()


def _process_state() -> Dict[str, Any]:
    """The app-wide state ``initialize_managers`` sets, as copies."""
    return {
        'app_state': dict(app.state._state),
        'managers_registry': dict(app_state_module._managers_registry),
        'connector_registry': _copy_containers(vars(_connector_registry())),
    }


def _put_back_process_state(state: Dict[str, Any]) -> None:
    app.state._state.clear()
    app.state._state.update(state['app_state'])
    app_state_module._managers_registry.clear()
    app_state_module._managers_registry.update(state['managers_registry'])
    registry = vars(_connector_registry())
    registry.clear()
    registry.update(_copy_containers(state['connector_registry']))


def _no_background_threads(monkeypatch) -> None:
    from src.controller.jobs_manager import JobsManager
    from src.controller.workflow_scheduler import WorkflowScheduler

    monkeypatch.setattr(JobsManager, 'start_background_polling', lambda self, **kwargs: None)
    # No scheduler thread on the shared test connection (tests run it with run_once).
    monkeypatch.setattr(WorkflowScheduler, 'start', lambda self: None)


def _build_managers(engine, audit_log_dir: str) -> _AppStateSnapshot:
    """Run the app's ``initialize_managers`` once, committing what it seeds."""
    from src.utils import startup_tasks

    settings = build_test_settings(audit_log_dir)
    mock_client = new_mock_workspace_client()
    session_factory = sessionmaker(bind=engine, autoflush=False)
    before = _process_state()
    previous_factory = database._SessionLocal
    monkeypatch = pytest.MonkeyPatch()
    try:
        database.set_session_factory(session_factory)
        monkeypatch.setattr(startup_tasks, 'get_settings', lambda: settings)
        _no_background_threads(monkeypatch)
        _route_workspace_getters(monkeypatch, mock_client)
        app.state.health = {'db_ok': True, 'ws_ok': True, 'seed_ok': True, 'warnings': []}
        startup_tasks.initialize_managers(app)
        health = app.state.health
        if not health.get('seed_ok') or health.get('warnings'):
            raise RuntimeError(f'initialize_managers failed in the test setup: {health}')
        manager_session = app.state.manager_db_session
        manager_session.commit()
        manager_session.close()
        roots = {
            'app_state': dict(app.state._state),
            'managers_registry': dict(app_state_module._managers_registry),
            'connector_registry': _connector_registry(),
        }
        return _AppStateSnapshot(roots, placeholders={
            'settings': settings,
            'workspace_client': mock_client,
            'db_session': manager_session,
            'session_factory': session_factory,
        })
    finally:
        monkeypatch.undo()
        _put_back_process_state(before)
        database.set_session_factory(previous_factory)


class _IntegrationDatabase:
    """The integration database and the managers built on it."""

    def __init__(self, audit_log_dir: str):
        self._audit_log_dir = audit_log_dir
        self.engine = None
        self.managers: _AppStateSnapshot = None
        self.build()

    def build(self) -> None:
        """A new database, seeded by a new run of ``initialize_managers``."""
        self.dispose()
        self.engine = make_sqlite_test_engine()
        Base.metadata.create_all(bind=self.engine)
        self.managers = _build_managers(self.engine, self._audit_log_dir)

    def dispose(self) -> None:
        if self.engine is not None:
            self.engine.dispose()


@pytest.fixture(scope='session')
def integration_database(temp_audit_log_dir):
    """The integration tests' database, with what startup seeds committed."""
    database = _IntegrationDatabase(temp_audit_log_dir)
    yield database
    database.dispose()


@pytest.fixture(autouse=True)
def db_session(request, db_session):
    """The test's database session.

    A test that uses ``client`` gets a session in a transaction on the
    integration database, rolled back after the test: the managers are built
    on it. Sessions the app opens through the session factory join the test's
    connection, so what they write is rolled back too. Other tests keep the
    root fixture's session on the empty unit-test database.
    """
    if 'client' not in request.fixturenames:
        yield db_session
        return
    integration_database = request.getfixturevalue('integration_database')
    connection = integration_database.engine.connect()
    transaction = connection.begin()
    # A session's rollback() ends the test's transaction too, and a commit after
    # it is written for real: counted here, so the next test gets a new database
    # rather than this test's rows
    commits = []
    event.listen(connection, 'commit', lambda conn: commits.append(conn))
    test_sessions = sessionmaker(bind=connection, autoflush=False)
    db = test_sessions()
    previous_factory = database._SessionLocal
    database.set_session_factory(test_sessions)

    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield db
    finally:
        app.dependency_overrides.pop(get_db, None)
        database.set_session_factory(previous_factory)
        db.close()
        transaction.rollback()
        connection.close()
        if commits:
            integration_database.build()


def _build_search_index():
    """Set up the SearchManager as the app's startup does after the managers."""
    from src.common.app_state import set_app_state_manager
    from src.common.search_interfaces import SearchableAsset
    from src.controller.search_manager import SearchManager

    searchable = [
        manager for manager in app.state._state.values()
        if isinstance(manager, SearchableAsset) and hasattr(manager, 'get_search_index_items')
    ]
    app.state.search_manager = SearchManager(searchable_managers=searchable)
    set_app_state_manager('search_manager', app.state.search_manager)
    app.state.search_manager.build_index()
    for manager in searchable:
        manager.set_search_manager(app.state.search_manager)


@pytest.fixture
def client(integration_database, db_session, test_settings, mock_workspace_client,
           mock_test_user, monkeypatch):
    """A TestClient whose app has its managers, on the test database."""
    from src.utils import startup_tasks

    # A test that runs initialize_managers itself gets the same setup.
    monkeypatch.setattr(startup_tasks, 'get_settings', lambda: test_settings)
    _no_background_threads(monkeypatch)

    saved = _process_state()
    manager_session = database.get_session_factory()()
    roots = integration_database.managers.restore(
        settings=test_settings,
        workspace_client=mock_workspace_client,
        db_session=manager_session,
        session_factory=database.get_session_factory(),
    )
    app.state._state.update(roots['app_state'])
    app_state_module._managers_registry.update(roots['managers_registry'])
    app.state.health = {'db_ok': True, 'ws_ok': True, 'seed_ok': True, 'warnings': []}
    _build_search_index()

    async def override_get_user_details():
        return mock_test_user

    app.dependency_overrides[get_user_details_from_sdk] = override_get_user_details
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_user_details_from_sdk, None)
        _put_back_process_state(saved)
        manager_session.close()
