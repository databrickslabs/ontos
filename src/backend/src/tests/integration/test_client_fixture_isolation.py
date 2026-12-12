"""The ``client`` fixture's managers, built once per session (#1174), start each
test as startup left them, with the test's settings, workspace client and
database session."""
import threading

import pytest

from src.app import app


def test_the_managers_get_the_test_objects(client, test_settings, mock_workspace_client,
                                            db_session):
    settings_manager = app.state.settings_manager

    assert app.state.settings is test_settings
    assert settings_manager._settings is test_settings
    assert app.state.users_manager._ws_client is mock_workspace_client
    assert settings_manager._shared_db.get_bind() is db_session.get_bind()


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
