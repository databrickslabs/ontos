"""The ``client`` fixture's managers, built once per session (#1174), start each
test as startup left them, with the test's settings, workspace client and
database session."""
import threading

import pytest
from sqlalchemy import func, select

from src.app import app
from src.common import database
from src.common.database import ManagerSession, manager_session_scope
from src.db_models.settings import AppRoleDb


def test_the_managers_get_the_test_objects(client, test_settings, mock_workspace_client,
                                            db_session):
    settings_manager = app.state.settings_manager

    assert app.state.settings is test_settings
    assert settings_manager._settings is test_settings
    assert app.state.users_manager._ws_client is mock_workspace_client
    assert settings_manager._shared_db.get_bind() is db_session.get_bind()
    # One mechanism (#1152): the managers keep their ManagerSession, which opens
    # the test's session, outside a request and in one
    manager_session = app.state.manager_db_session
    assert isinstance(manager_session, ManagerSession)
    assert manager_session.current() is db_session
    # In a scope (a request), the scope's session on the test's connection, the
    # one ``get_db`` gives the request too (#2014)
    with manager_session_scope():
        in_scope = manager_session.current()
        assert in_scope is not db_session
        assert in_scope.get_bind() is db_session.get_bind()
        assert manager_session.current() is in_scope
    resp = client.get('/api/settings/roles')
    assert resp.status_code == 200, resp.text
    assert resp.json()


def test_a_rebuild_seeds_the_integration_database(integration_database, db_session):
    # A rebuild runs at a test's teardown, while the root fixture points the
    # managers' sessions at the unit-test database: startup must seed the new
    # integration database all the same, and leave the unit-test one alone
    roles_before = db_session.query(AppRoleDb).count()

    integration_database.build()

    with integration_database.engine.connect() as connection:
        seeded = connection.execute(select(func.count()).select_from(AppRoleDb)).scalar()
    assert seeded > 0
    assert db_session.query(AppRoleDb).count() == roles_before


def test_reset_puts_back_what_a_test_changed(client, integration_database):
    manager = app.state.semantic_models_manager
    graph = manager._graph
    triples = len(graph)
    manager._cache['probe'] = 'changed'
    manager._graph_last_refreshed = None
    graph.remove((None, None, None))
    lock = app.state.directory_manager._lock
    lock.acquire()

    integration_database.managers.reset()

    assert 'probe' not in manager._cache
    assert manager._graph_last_refreshed is not None
    assert manager._graph is not graph and len(manager._graph) == triples > 0
    fresh_lock = app.state.directory_manager._lock
    assert fresh_lock is not lock and fresh_lock.acquire(blocking=False)
    fresh_lock.release()
    lock.release()


def test_reset_keeps_what_two_managers_share(client, integration_database):
    integration_database.managers.reset()

    assert app.state.assets_manager._ontology is app.state.ontology_schema_manager
    assert app.state.data_products_manager._tags_manager is app.state.tags_manager


@pytest.mark.fresh_startup
def test_a_marked_test_gets_managers_of_its_own(client, integration_database):
    roots = integration_database.managers.bind()
    assert app.state.tags_manager is not roots['app_state']['tags_manager']
    assert isinstance(app.state.directory_manager._lock, type(threading.Lock()))


# --- One session for the request and the managers (#2014) -------------------

_ROUTE = '/api/__test__/manager-commits-first'


@pytest.fixture
def manager_first_route():
    """A route whose manager session begins and commits before the request's own
    session (``DBSessionDep``) is done, as the new-version route of #2014 does.
    With ``?fail=1`` it answers 404 after writing through the request session;
    with ``?rollback=1`` it rolls its session back itself."""
    from fastapi import HTTPException

    from src.common.dependencies import DBSessionDep
    from src.db_models.teams import TeamDb

    def _manager_commits_first(db: DBSessionDep, fail: int = 0, rollback: int = 0):
        if rollback:  # a route's own rollback (as on its 404 paths)
            db.add(TeamDb(id='team-rolled-back', name='team-rolled-back',
                          created_by='t', updated_by='t'))
            db.flush()
            db.rollback()
            return {'ok': True}
        manager_db = app.state.manager_db_session
        manager_db.add(TeamDb(id='team-by-manager', name='team-by-manager',
                              created_by='t', updated_by='t'))
        manager_db.flush()  # the manager's session begins first
        db.add(TeamDb(id='team-by-request', name='team-by-request',
                      created_by='t', updated_by='t'))
        db.flush()  # then the request's
        manager_db.commit()  # and the manager commits first
        db.add(TeamDb(id='team-after-commit', name='team-after-commit',
                      created_by='t', updated_by='t'))
        if fail:
            raise HTTPException(status_code=404, detail='nope')
        return {'ok': True}

    app.add_api_route(_ROUTE, _manager_commits_first, methods=['POST'])
    route = app.router.routes[-1]
    yield
    app.router.routes.remove(route)


def _team_ids(db_session):
    from src.db_models.teams import TeamDb

    db_session.expire_all()
    return {t.id for t in db_session.query(TeamDb).filter(TeamDb.id.like('team-%')).all()}


@pytest.mark.parametrize('in_savepoint', [True, False])
def test_a_manager_commit_inside_a_savepoint_keeps_the_request_session(
        client, db_session, manager_first_route, in_savepoint):
    """Inside a fixture's connection SAVEPOINT, two sessions on the test's
    connection each took a SAVEPOINT of their own, and the manager's commit
    released the request's: its end answered "no such savepoint" (#2014). The
    request and the managers now use the one session of the test."""
    from src.db_models.teams import TeamDb

    if in_savepoint:
        db_session.connection().begin_nested()  # as the tests' ``team`` fixtures do
    db_session.add(TeamDb(id='team-of-test', name='team-of-test',
                          created_by='t', updated_by='t'))
    db_session.commit()

    resp = client.post(_ROUTE)
    assert resp.status_code == 200, resp.text
    assert _team_ids(db_session) == {
        'team-of-test', 'team-by-manager', 'team-by-request', 'team-after-commit'}


def test_the_request_and_the_managers_share_one_session(client):
    """``DBSessionDep``, ``database.get_db`` and the managers get the same
    session in a request."""
    from fastapi import Depends

    from src.common import dependencies

    seen = {}

    def _probe(db=Depends(dependencies.get_db), other=Depends(database.get_db)):
        seen['request'] = db
        seen['database'] = other
        seen['manager'] = app.state.manager_db_session.current()
        return {}

    app.add_api_route('/api/__test__/probe', _probe, methods=['GET'])
    route = app.router.routes[-1]
    try:
        assert client.get('/api/__test__/probe').status_code == 200
    finally:
        app.router.routes.remove(route)
    assert seen['request'] is seen['manager'] is seen['database']


def test_a_failed_request_undoes_only_its_uncommitted_work(
        client, db_session, manager_first_route):
    """A 404 rolls the request's session back, as the real dependency does: what
    the manager committed and the test's rows stay."""
    from src.db_models.teams import TeamDb

    db_session.add(TeamDb(id='team-of-test', name='team-of-test',
                          created_by='t', updated_by='t'))
    db_session.flush()  # flushed, not committed: still the test's

    resp = client.post(_ROUTE, params={'fail': 1})
    assert resp.status_code == 404, resp.text
    assert _team_ids(db_session) == {'team-of-test', 'team-by-manager', 'team-by-request'}


def test_a_routes_own_rollback_keeps_the_tests_rows(client, db_session, manager_first_route):
    """Inside a fixture's SAVEPOINT the request's session (managers included)
    takes one of its own, so a route's ``rollback()`` undoes the request's work,
    not the test's rows."""
    from src.db_models.teams import TeamDb

    db_session.connection().begin_nested()  # as the tests' ``team`` fixtures do
    db_session.add(TeamDb(id='team-of-test', name='team-of-test',
                          created_by='t', updated_by='t'))
    db_session.flush()

    resp = client.post(_ROUTE, params={'rollback': 1})
    assert resp.status_code == 200, resp.text
    assert _team_ids(db_session) == {'team-of-test'}
