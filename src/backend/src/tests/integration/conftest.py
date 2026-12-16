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
root fixtures.

- After each test that uses ``client``, every object the managers are made of
  is put back as startup left it (attribute values, and copies of the dicts,
  lists and sets they hold), and each RDF graph, Pydantic model, lock and event
  they hold is a new copy, so a test that changes a manager doesn't change it
  for the next test.
- Before it, the test's ``test_settings`` and ``mock_workspace_client`` take
  the place of the objects the session built with. The managers keep their
  ``ManagerSession`` (#1152); ``db_session`` points it at the test's session
  (``override_manager_session_factory``), the one mechanism for the managers'
  database session in tests, as in the unit tests.
- Startup itself doesn't see what a test sets up before ``client``. A test
  whose ``test_settings`` differ from the defaults by then gets managers
  started for it, as before; so does one marked ``fresh_startup`` (for mock
  return values or rows that startup should read).

Everything the app writes during the test goes through sessions bound to the
test's connection, so it is rolled back with the test's transaction and never
reaches other tests. In a request, the managers and both ``get_db`` dependencies
share one session: two sessions on the one connection released each other's
savepoints (#2014). A session's ``rollback()`` ends that transaction, though,
unless it began inside a SAVEPOINT (fixtures take one with
``db_session.connection().begin_nested()``), and what is committed after it is
written for real: after such a test the integration database and its managers
are built again.
"""
import copy
import enum
import sys
import threading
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
from src.common import dependencies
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


@pytest.fixture(autouse=True)
def managers_reset_after_test(request, monkeypatch):
    """After a test that uses ``client``, put the session's managers back as
    startup left them.

    The test's patches are undone first (a second ``undo`` does nothing), so
    none is undone onto the reset state.
    """
    yield
    if 'client' in request.fixturenames:
        monkeypatch.undo()
        database = request.getfixturevalue('integration_database')
        if database.managers is not None:
            database.managers.reset()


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
    if type(graph) is ConjunctiveGraph:
        copy = ConjunctiveGraph(identifier=graph.default_context.identifier)
        for context in graph.contexts():
            target = copy.get_context(context.identifier)
            copy.store.add_graph(target)
            copy.addN((s, p, o, target) for s, p, o in context)
    else:
        copy = Graph(identifier=graph.identifier)
        copy += graph
    for prefix, namespace in graph.namespaces():
        copy.bind(prefix, namespace, override=True, replace=True)
    return copy


_LOCK_TYPES = (type(threading.Lock()), type(threading.RLock()))


class _Fresh:
    """A value each test gets its own copy of: a graph, a Pydantic model, a lock
    or an event, as startup left it."""

    def __init__(self, value: Any):
        if isinstance(value, Graph):
            self._pristine = _copy_graph(value)
        elif isinstance(value, BaseModel):
            self._pristine = value.model_copy()
        else:
            self._pristine = value

    def make(self) -> Any:
        pristine = self._pristine
        if isinstance(pristine, Graph):
            return _copy_graph(pristine)
        if isinstance(pristine, BaseModel):
            return pristine.model_copy()
        if isinstance(pristine, threading.Event):
            event = threading.Event()
            if pristine.is_set():
                event.set()
            return event
        if isinstance(pristine, type(threading.RLock())):
            return threading.RLock()
        return threading.Lock()  # released


def _is_fresh_kind(value: Any) -> bool:
    return isinstance(value, (Graph, BaseModel, threading.Event, _LOCK_TYPES))


class _Container:
    """A dict, list, set or tuple as startup left it, with its items captured."""

    def __init__(self, original: Any):
        self.original = original
        self.is_mapping = isinstance(original, dict)
        self.items: List[Any] = []
        self.holds_placeholder = False

    def make(self, convert: Callable[[Any], Any], register: Callable[[Any], None]) -> Any:
        original = self.original
        if isinstance(original, (dict, list, set)):
            # Same type, a subclass's attributes and a defaultdict's factory included
            made = copy.copy(original)
            made.clear()
            register(made)  # before the items: a container may hold itself
            if self.is_mapping:
                for key, item in self.items:
                    made[key] = convert(item)
            elif isinstance(made, list):
                made.extend(convert(item) for item in self.items)
            else:
                made.update(convert(item) for item in self.items)
            return made
        items = [convert(item) for item in self.items]
        if type(original) in (tuple, frozenset):
            made = type(original)(items)
        elif hasattr(original, '_make'):  # a named tuple
            made = original._make(items)
        else:
            made = original  # another immutable subclass: kept as it is
        register(made)
        return made


_CONTAINERS = (dict, list, set, frozenset, tuple)


def _is_app_object(value: Any) -> bool:
    """An object of the app (``src``) whose attributes a test may change.

    Data (Pydantic models, ORM rows, enum members) and code (classes,
    functions) are not.
    """
    if isinstance(value, (type, types.ModuleType, types.FunctionType, types.MethodType,
                          BaseModel, enum.Enum)):
        return False
    if not type(value).__module__.startswith('src.'):
        return False
    if not hasattr(value, '__dict__') or '_sa_instance_state' in vars(value):
        return False
    return True


class _AppStateSnapshot:
    """The objects ``initialize_managers`` built, as it left them.

    ``reset`` puts every one back that way, with each graph, Pydantic model,
    lock and event a new copy; ``bind`` then gives them the test's objects in
    place of the ``placeholders``, the objects the session built with in place
    of what a test configures (settings, workspace client, database session).
    Only the attributes that hold a placeholder are set by ``bind``, so it
    doesn't undo what the fixtures before ``client`` patched.
    """

    def __init__(self, roots: Dict[str, Any], placeholders: Dict[str, Any],
                 keep: Tuple[Any, ...] = ()):
        self._placeholders = placeholders
        self._placeholder_ids = {id(value) for value in placeholders.values()}
        self._objects: List[Tuple[Any, Dict[str, Any]]] = []
        self._seen = {id(obj) for obj in keep}  # objects kept as they are
        self._captured: Dict[int, Any] = {}
        self._graph_stores: Dict[int, int] = {}
        self._containers: List[_Container] = []
        self._roots = {name: self._capture(value) for name, value in roots.items()}
        self._mark_placeholder_holders()
        self._bound = [
            (obj, key, saved[key]) for obj, saved in self._objects for key in saved
            if self._holds_placeholder(saved[key])
        ]
        self._made: Dict[int, Any] = {}
        self.reset()

    def _capture(self, value: Any) -> Any:
        if id(value) in self._placeholder_ids:
            return value
        if id(value) in self._captured:
            return self._captured[id(value)]
        if isinstance(value, Graph):
            self._check_graph(value)
        if _is_fresh_kind(value):
            captured = self._captured[id(value)] = _Fresh(value)
            return captured
        if isinstance(value, _CONTAINERS):
            container = self._captured[id(value)] = _Container(value)
            self._containers.append(container)
            if isinstance(value, dict):
                container.items = [(key, self._capture(item)) for key, item in value.items()]
            else:
                container.items = [self._capture(item) for item in value]
            return container
        if _is_app_object(value) and id(value) not in self._seen:
            self._seen.add(id(value))
            saved = {key: self._capture(item) for key, item in vars(value).items()}
            self._objects.append((value, saved))
        return value

    def _check_graph(self, graph: Graph) -> None:
        """Only graphs ``_copy_graph`` copies whole; fails on any other."""
        if type(graph) not in (Graph, ConjunctiveGraph):
            raise TypeError(f'Manager state holds a {type(graph).__name__}, which the '
                            f'integration fixture does not copy')
        store = id(graph.store)
        if self._graph_stores.setdefault(store, id(graph)) != id(graph):
            raise TypeError('Manager state holds two graphs on one store (a context view?), '
                            'which the integration fixture does not copy together')

    def _mark_placeholder_holders(self) -> None:
        changed = True
        while changed:
            changed = False
            for container in self._containers:
                if container.holds_placeholder:
                    continue
                values = (item for _, item in container.items) if container.is_mapping \
                    else container.items
                if any(self._holds_placeholder(item) for item in values):
                    container.holds_placeholder = changed = True

    def _holds_placeholder(self, captured: Any) -> bool:
        if isinstance(captured, _Container):
            return captured.holds_placeholder
        return id(captured) in self._placeholder_ids

    def _make(self, captured: Any, substitutes: Dict[int, Any], made: Dict[int, Any],
              binding: bool) -> Any:
        if id(captured) in substitutes:
            return substitutes[id(captured)]
        if binding and not self._holds_placeholder(captured) and id(captured) in self._made:
            return self._made[id(captured)]  # what reset made
        if id(captured) in made:
            return made[id(captured)]
        if isinstance(captured, _Fresh):
            made[id(captured)] = captured.make()
            return made[id(captured)]
        if isinstance(captured, _Container):
            return captured.make(
                lambda item: self._make(item, substitutes, made, binding),
                lambda value: made.__setitem__(id(captured), value),
            )
        return captured

    def reset(self) -> None:
        """Put every captured object back as startup left it, placeholders included."""
        made: Dict[int, Any] = {}
        for obj, saved in self._objects:
            attributes = vars(obj)
            attributes.clear()
            attributes.update({key: self._make(item, {}, made, False)
                               for key, item in saved.items()})
        for value in self._roots.values():
            self._make(value, {}, made, False)
        self._made = made

    def bind(self, **replacements: Any) -> Dict[str, Any]:
        """Give the objects the test's ones in place of the placeholders; the roots.

        ``replacements`` maps a placeholder's name to the test's object.
        """
        substitutes = {
            id(self._placeholders[name]): value for name, value in replacements.items()
        }
        made: Dict[int, Any] = {}
        for obj, key, item in self._bound:
            vars(obj)[key] = self._make(item, substitutes, made, True)
        return {name: self._make(value, substitutes, made, True)
                for name, value in self._roots.items()}


def _copy_containers(value: Any) -> Any:
    """``value`` with the containers in it copied, at every level."""
    if isinstance(value, dict):
        return {key: _copy_containers(item) for key, item in value.items()}
    if type(value) in (list, set, frozenset, tuple):
        return type(value)(_copy_containers(item) for item in value)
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
    # Rows the managers keep from startup stay readable once its session is closed
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    before = _process_state()
    previous_factory = database._SessionLocal
    # The build seeds the integration database through the managers' own
    # sessions, not a test's (a rebuild runs while a test's override is set)
    previous_override = database._MANAGER_FACTORY_OVERRIDE
    database.override_manager_session_factory(None)
    monkeypatch = pytest.MonkeyPatch()
    try:
        database.set_session_factory(session_factory)
        monkeypatch.setattr(startup_tasks, 'get_settings', lambda: settings)
        _no_background_threads(monkeypatch)
        _route_workspace_getters(monkeypatch, mock_client)
        app.state.health = {'db_ok': True, 'ws_ok': True, 'seed_ok': True, 'warnings': []}
        # In a manager session scope, as the app's startup runs: what it seeds is
        # committed here, then the scope ends (rolls back and closes) its session
        with database.manager_session_scope():
            startup_tasks.initialize_managers(app)
            health = app.state.health
            if not health.get('seed_ok') or health.get('warnings'):
                raise RuntimeError(f'initialize_managers failed in the test setup: {health}')
            manager_session = app.state.manager_db_session
            manager_session.commit()
        registry = _connector_registry()
        roots = {
            'app_state': dict(app.state._state),
            'managers_registry': dict(app_state_module._managers_registry),
            'connector_registry': dict(vars(registry)),
        }
        # The managers keep their ManagerSession (#1152) as it is: in a test it
        # opens the test's session (``override_manager_session_factory``, set by
        # ``db_session`` below), so ``bind`` has no session to swap in
        snapshot = _AppStateSnapshot(roots, keep=(registry, manager_session), placeholders={
            'settings': settings,
            'workspace_client': mock_client,
            'session_factory': session_factory,
        })
        snapshot.settings = settings.model_dump()
        return snapshot
    finally:
        monkeypatch.undo()
        _put_back_process_state(before)
        database.set_session_factory(previous_factory)
        database.override_manager_session_factory(previous_override)


class _IntegrationDatabase:
    """The integration database and the managers built on it."""

    def __init__(self, audit_log_dir: str):
        self._audit_log_dir = audit_log_dir
        self.engine = None
        self.managers: _AppStateSnapshot = None
        self.build_error: BaseException = None
        self.build()

    def build(self) -> None:
        """A new database, seeded by a new run of ``initialize_managers``.

        If that fails, the tests that use ``client`` after it fail with the error.
        """
        engine = make_sqlite_test_engine()
        try:
            Base.metadata.create_all(bind=engine)
            managers = _build_managers(engine, self._audit_log_dir)
        except BaseException as e:
            engine.dispose()
            self.build_error = e
            raise
        self.dispose()
        self.engine, self.managers, self.build_error = engine, managers, None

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
    if integration_database.build_error is not None:
        pytest.fail(f'The integration database could not be built: '
                    f'{integration_database.build_error!r}')
    engine = integration_database.engine
    connection = engine.connect()
    transaction = connection.begin()
    # A session's rollback() ends the test's transaction too, and a commit after
    # it is written for real: counted here (on any connection of the engine), so
    # the next test gets a new database rather than this test's rows
    commits = []

    def count_commit(conn):
        commits.append(conn)

    event.listen(engine, 'commit', count_commit)
    test_sessions = sessionmaker(bind=connection, autoflush=False)
    db = test_sessions()
    previous_factory = database._SessionLocal
    database.set_session_factory(test_sessions)
    db.info["kept_open"] = True  # the test's session: no manager scope ends it
    previous_override = database._MANAGER_FACTORY_OVERRIDE

    # One session per request (per manager session scope), shared by the
    # managers' ManagerSession (#1152) and both ``get_db`` dependencies
    # (``database.get_db`` and ``dependencies.get_db``, behind ``DBSessionDep``).
    # Two sessions on the one connection each took a SAVEPOINT of their own when
    # it was in one (a fixture's ``connection().begin_nested()``), and the one that
    # began first released the other's with its own: a manager's commit left the
    # request's ``RELEASE`` failing with "no such savepoint" (#2014). The request's
    # session begins in the request, after the test's fixtures: inside a
    # fixture's SAVEPOINT it takes one of its own, so its rollback (a 404, or a
    # route's ``rollback()``) undoes the request's work only. It joins the test's
    # transaction like any session otherwise (no SAVEPOINT of its own: the
    # sessions the app opens from the factory would nest theirs in it). Outside a
    # scope (test code calling a manager) the managers use the test's session.
    request_sessions = sessionmaker(bind=connection, autoflush=False)
    scope_lock = threading.Lock()

    def scope_session():
        scope = database._MANAGER_SCOPE.get()
        if scope is None or scope.closed:
            return None
        with scope_lock:
            session = getattr(scope, 'test_request_session', None)
            if session is None:
                session = scope.test_request_session = request_sessions()
            return session

    def manager_session():
        session = scope_session()
        return db if session is None else session

    database.override_manager_session_factory(manager_session)

    def end_request_session(session, *, failed: bool) -> None:
        """End the request's session as the real code ends its sessions: commit
        on success, and on an error, or at the scope's end, roll back what it
        hasn't committed. With nothing to roll back its SAVEPOINT is released
        instead: a session the app opened from the factory (the audit log's,
        which commits on its own) nests its SAVEPOINT inside it, and a rollback
        would undo that commit too, which in production stays."""
        if failed and database._has_uncommitted_work(session):
            session.rollback()
        else:
            session.commit()

    def override_get_db():
        session = scope_session()
        if session is None:  # called outside a request
            yield db
            return
        try:
            yield session
        except BaseException:
            end_request_session(session, failed=True)
            raise
        else:
            end_request_session(session, failed=False)

    # The scope's end: what a manager left uncommitted is rolled back, as
    # ``_end_manager_sessions`` does (with the rule above), then it is closed
    original_end_sessions = database._end_manager_sessions

    def end_manager_sessions(scope, failed):
        session = getattr(scope, 'test_request_session', None)
        if session is not None:
            with scope.lock:
                for key in [k for k, v in scope.sessions.items() if v is session]:
                    del scope.sessions[key]
            try:
                end_request_session(session, failed=True)
            finally:
                session.close()
        original_end_sessions(scope, failed)

    database._end_manager_sessions = end_manager_sessions

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[dependencies.get_db] = override_get_db
    try:
        yield db
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(dependencies.get_db, None)
        database._end_manager_sessions = original_end_sessions
        database.override_manager_session_factory(previous_override)
        database.set_session_factory(previous_factory)
        db.close()
        transaction.rollback()
        connection.close()
        event.remove(engine, 'commit', count_commit)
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


def pytest_configure(config):
    config.addinivalue_line(
        'markers',
        'fresh_startup: the client fixture runs initialize_managers for this test, so startup '
        'sees what the test set up before it (mock workspace client return values, rows)',
    )


@pytest.fixture
def client(request, integration_database, db_session, test_settings, mock_workspace_client,
           mock_test_user, monkeypatch):
    """A TestClient whose app has its managers, on the test database.

    The managers are the session's (see the module docstring). A test whose
    ``test_settings`` differ from the defaults before ``client`` starts, or
    that is marked ``fresh_startup``, gets managers built for it by
    ``initialize_managers``, as startup would build them for its setup.
    """
    from src.utils import startup_tasks

    if getattr(db_session.get_bind(), 'engine', None) is not integration_database.engine:
        raise RuntimeError('Request `client` as an argument of the test or of a fixture: '
                           'its database session must be set up for it')
    managers = integration_database.managers
    fresh_startup = (request.node.get_closest_marker('fresh_startup') is not None
                     or test_settings.model_dump() != managers.settings)

    # A test that runs initialize_managers itself gets the same setup.
    monkeypatch.setattr(startup_tasks, 'get_settings', lambda: test_settings)
    _no_background_threads(monkeypatch)

    saved = _process_state()
    manager_session = None
    try:
        app.state.health = {'db_ok': True, 'ws_ok': True, 'seed_ok': True, 'warnings': []}
        if fresh_startup:
            startup_tasks.initialize_managers(app)
            manager_session = app.state.manager_db_session
        else:
            roots = managers.bind(
                settings=test_settings,
                workspace_client=mock_workspace_client,
                session_factory=database.get_session_factory(),
            )
            app.state._state.update(roots['app_state'])
            app_state_module._managers_registry.update(roots['managers_registry'])
            registry = vars(_connector_registry())
            registry.clear()
            registry.update(roots['connector_registry'])
        _build_search_index()

        async def override_get_user_details():
            return mock_test_user

        app.dependency_overrides[get_user_details_from_sdk] = override_get_user_details
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_user_details_from_sdk, None)
        _put_back_process_state(saved)  # managers_reset_after_test resets the managers
        if manager_session is not None:
            # The fresh managers' sessions opened outside a scope (the test's
            # own session is kept open)
            manager_session.dispose()
