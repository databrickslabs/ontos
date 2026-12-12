"""The manager singletons' session (#1152): one session per request, not one for the
life of the process.

``startup_tasks`` used to hand one session to SettingsManager, ConnectionsManager,
SemanticModelsManager, AuditManager and others. Its connection was checked out once
and never returned, so ``pool_pre_ping`` never tested it again, and after the database
closed it the next query failed. ``ManagerSession`` stands in for that session: each
request gets its own, ended (committed, or rolled back on an error) and closed when the
request ends, so the connection goes back to the pool between requests.
"""
import asyncio
import threading
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.common.database import (
    ManagerSession, ManagerSessionScopeMiddleware, manager_session_scope,
)


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'managers.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE t (v INTEGER)"))
    return engine


@pytest.fixture
def factory(engine):
    opened = []
    make = sessionmaker(bind=engine, autoflush=False)

    def open_session():
        session = make()
        opened.append(session)
        return session

    open_session.opened = opened
    return open_session


def _rows(engine):
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(text("SELECT v FROM t ORDER BY v"))]


def test_one_session_per_scope_shared_by_the_calls_in_it(factory):
    db = ManagerSession(factory)
    with manager_session_scope():
        first = db.current()
        db.execute(text("SELECT 1"))
        assert db.current() is first
    with manager_session_scope():
        assert db.current() is not first
    assert len(factory.opened) == 2


def test_the_scope_returns_the_connection_to_the_pool(engine, factory):
    db = ManagerSession(factory)
    with manager_session_scope():
        db.execute(text("SELECT 1"))  # a read leaves a transaction open
        assert engine.pool.checkedout() == 1
    assert engine.pool.checkedout() == 0
    assert not factory.opened[0].in_transaction()


def test_work_left_uncommitted_is_committed_when_the_scope_ends(engine, factory):
    db = ManagerSession(factory)
    with manager_session_scope():
        db.execute(text("INSERT INTO t (v) VALUES (1)"))
    assert _rows(engine) == [1]


def test_an_error_rolls_the_scope_back(engine, factory):
    db = ManagerSession(factory)
    with pytest.raises(RuntimeError):
        with manager_session_scope():
            db.execute(text("INSERT INTO t (v) VALUES (2)"))
            raise RuntimeError("boom")
    assert _rows(engine) == []


def test_nested_scopes_share_the_outer_session(factory):
    db = ManagerSession(factory)
    with manager_session_scope():
        outer = db.current()
        with manager_session_scope():
            assert db.current() is outer
        assert not db.current().get_bind() is None  # still open after the inner scope


def test_two_manager_sessions_get_their_own_sessions(factory):
    a, b = ManagerSession(factory), ManagerSession(factory)
    with manager_session_scope():
        assert a.current() is not b.current()


def test_the_threads_of_a_request_share_its_session(factory):
    """A sync route runs in the threadpool with the request's context."""
    import contextvars

    db = ManagerSession(factory)
    seen = []
    with manager_session_scope():
        context = contextvars.copy_context()
        workers = [threading.Thread(target=context.copy().run, args=(lambda: seen.append(db.current()),))
                   for _ in range(4)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        seen.append(db.current())
    assert len({id(s) for s in seen}) == 1
    assert len(factory.opened) == 1


def test_outside_a_scope_each_thread_has_its_own_until_closed(factory):
    db = ManagerSession(factory)
    main = db.current()
    assert db.current() is main
    other = []
    worker = threading.Thread(target=lambda: other.append(db.current()))
    worker.start()
    worker.join()
    assert other[0] is not main

    db.close_thread_session()
    assert db.current() is not main


def test_the_middleware_scopes_each_request(factory):
    db = ManagerSession(factory)
    used = []

    async def app(scope, receive, send):
        used.append(db.current())

    middleware = ManagerSessionScopeMiddleware(app)
    for _ in range(2):
        asyncio.run(middleware({"type": "http"}, None, None))
    assert used[0] is not used[1]
    # Each request's session was closed with it
    assert all(not s.in_transaction() for s in used)


def test_the_middleware_leaves_lifespan_alone(factory):
    inner = MagicMock()

    async def app(scope, receive, send):
        inner(scope["type"])

    asyncio.run(ManagerSessionScopeMiddleware(app)({"type": "lifespan"}, None, None))
    inner.assert_called_once_with("lifespan")


def test_a_manager_reads_through_it(engine, factory):
    """The managers keep calling ``self._db.<method>`` and get the scope's session."""
    from src.controller.connections_manager import ConnectionsManager

    db = ManagerSession(factory)
    manager = ConnectionsManager(db=db, workspace_client=None)
    with manager_session_scope():
        assert manager._db.current() is db.current()
        assert manager._db.execute(text("SELECT 1")).scalar() == 1
    assert engine.pool.checkedout() == 0
