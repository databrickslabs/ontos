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
    with manager_session_scope():
        assert manager_session.current() is db_session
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
    With ``?fail=1`` it answers 404 after writing through the request session."""
    from fastapi import HTTPException

    from src.common.dependencies import DBSessionDep
    from src.db_models.teams import TeamDb

    def _manager_commits_first(db: DBSessionDep, fail: int = 0):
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


def test_both_get_db_dependencies_give_the_tests_session(client, db_session):
    """``DBSessionDep`` (``dependencies.get_db``) and ``database.get_db`` alike."""
    from src.common import dependencies
    from src.common.database import get_db

    for dependency in (get_db, dependencies.get_db):
        sessions = app.dependency_overrides[dependency]()
        assert next(sessions) is db_session
        sessions.close()  # GeneratorExit: the request's SAVEPOINT is ended too
        assert db_session.get_nested_transaction() is None


def test_a_failed_request_undoes_only_its_uncommitted_work(
        client, db_session, manager_first_route):
    """A 404 rolls the request's SAVEPOINT back, as the real dependency rolls its
    session back: what the manager committed and the test's rows stay."""
    from src.db_models.teams import TeamDb

    db_session.add(TeamDb(id='team-of-test', name='team-of-test',
                          created_by='t', updated_by='t'))
    db_session.flush()  # flushed, not committed: still the test's

    resp = client.post(_ROUTE, params={'fail': 1})
    assert resp.status_code == 404, resp.text
    # What it added after the commit is dropped, not left for the test's next flush
    assert not db_session.new
    db_session.flush()
    assert _team_ids(db_session) == {'team-of-test', 'team-by-manager', 'team-by-request'}


def test_a_failed_flush_undoes_only_the_request(client, db_session):
    """A flush error ends the request's SAVEPOINT without a commit: the error
    rolls back that SAVEPOINT only, the test's flushed rows stay."""
    from src.db_models.teams import TeamDb

    db_session.add(TeamDb(id='team-of-test', name='team-of-test',
                          created_by='t', updated_by='t'))
    db_session.flush()
    sessions = app.dependency_overrides[database.get_db]()
    db = next(sessions)
    db.add(TeamDb(id='team-of-test', name='duplicate-id', created_by='t', updated_by='t'))
    with pytest.raises(Exception) as failed:
        db.flush()
    with pytest.raises(type(failed.value)):
        sessions.throw(failed.value)
    assert _team_ids(db_session) == {'team-of-test'}
