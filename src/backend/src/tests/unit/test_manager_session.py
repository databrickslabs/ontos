"""The manager singletons' session (#1152): one session per request, not one for the
life of the process.

``startup_tasks`` used to hand one session to SettingsManager, ConnectionsManager,
SemanticModelsManager, AuditManager and others. Its connection was checked out once
and never returned, so ``pool_pre_ping`` never tested it again, and after the database
closed it the next query failed. ``ManagerSession`` stands in for that session: each
request gets its own, rolled back and closed when the request ends (the managers commit
their own writes), so the connection goes back to the pool between requests.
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


@pytest.fixture(autouse=True)
def own_factories():
    """These tests check ManagerSession itself: not the conftest's test-session hook."""
    from src.common.database import override_manager_session_factory

    override_manager_session_factory(None)
    yield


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


def test_committed_work_is_kept(engine, factory):
    db = ManagerSession(factory)
    with manager_session_scope():
        db.execute(text("INSERT INTO t (v) VALUES (1)"))
        db.commit()
    assert _rows(engine) == [1]


def test_work_left_uncommitted_is_dropped_and_logged(engine, factory, caplog):
    """A failed request's half-done work isn't committed: the managers commit their own."""
    db = ManagerSession(factory)
    with manager_session_scope():
        db.execute(text("INSERT INTO t (v) VALUES (1)"))  # not flushed ORM work: no warning
    with manager_session_scope():
        session = db.current()
        from sqlalchemy import Column, Integer, MetaData, Table
        table = Table("t", MetaData(), Column("v", Integer))
        session.execute(table.insert().values(v=2))
        session.info["_manager_flushed"] = True  # as after an ORM flush
    assert _rows(engine) == []
    assert "uncommitted changes" in caplog.text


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
            db.execute(text("INSERT INTO t (v) VALUES (3)"))
        # The inner scope ended nothing: the outer session still has its transaction
        assert db.current() is outer and outer.in_transaction()
        db.commit()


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


def test_the_middleware_scopes_each_request(engine, factory):
    db = ManagerSession(factory)
    used = []

    async def app(scope, receive, send):
        db.execute(text("SELECT 1"))  # starts a transaction, checks out a connection
        used.append(db.current())

    middleware = ManagerSessionScopeMiddleware(app)
    for _ in range(2):
        asyncio.run(middleware({"type": "http"}, None, None))
    assert used[0] is not used[1]
    # Each request's session was ended with it: no transaction, connection returned
    assert all(not s.in_transaction() for s in used)
    assert engine.pool.checkedout() == 0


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


def test_attribute_writes_go_to_the_scope_session(factory):
    """SemanticModelsManager swaps ``self._db.commit`` for ``flush`` and back."""
    db = ManagerSession(factory)
    with manager_session_scope():
        session = db.current()
        original = db.commit
        db.commit = db.flush
        assert session.commit == session.flush
        db.commit = original
    assert "commit" not in vars(db)
    with manager_session_scope():
        assert db.commit != db.flush  # the next request's session is untouched


def test_a_task_that_outlives_its_request_does_not_reuse_the_closed_session(factory):
    import contextvars

    db = ManagerSession(factory)
    with manager_session_scope():
        first = db.current()
        leftover = contextvars.copy_context()  # e.g. asyncio.create_task
    with manager_session_scope():
        pass

    def later():
        with manager_session_scope():  # a new scope, not the ended one
            return db.current()

    assert leftover.run(later) is not first


def test_dispose_closes_the_sessions_opened_outside_a_scope(engine, factory):
    db = ManagerSession(factory)
    worker = threading.Thread(target=lambda: db.execute(text("SELECT 1")))
    worker.start()
    worker.join()
    assert engine.pool.checkedout() == 1
    db.dispose()
    assert engine.pool.checkedout() == 0


def test_closing_the_thread_session_keeps_a_session_its_owner_ends(engine):
    """The tests hand the managers their own session (``kept_open``): ending
    startup's thread session must not close it under the test."""
    own = sessionmaker(bind=engine, autoflush=False)()
    own.info["kept_open"] = True
    db = ManagerSession(lambda: own)
    db.execute(text("SELECT 1"))
    db.close_thread_session()
    assert own.in_transaction()
    own.close()


def test_a_cancelled_request_still_ends_its_sessions(engine, factory):
    import anyio

    db = ManagerSession(factory)

    async def app(scope, receive, send):
        db.execute(text("SELECT 1"))
        await anyio.sleep(10)

    async def main():
        with anyio.move_on_after(0.05):  # e.g. the client disconnects
            await ManagerSessionScopeMiddleware(app)({"type": "http"}, None, None)

    anyio.run(main)
    assert engine.pool.checkedout() == 0


def test_no_session_is_opened_in_a_scope_that_is_ending(factory):
    import contextvars
    import time
    from src.common.database import _MANAGER_SCOPE, _end_manager_sessions

    db = ManagerSession(factory)
    with manager_session_scope():
        scope = _MANAGER_SCOPE.get()
        context = contextvars.copy_context()  # a thread of the request
        got = []
        with scope.lock:
            worker = threading.Thread(target=lambda: got.append(context.run(db.current)))
            worker.start()
            time.sleep(0.05)  # the worker passed the closed check, waits for the lock
            scope.closed = True
        worker.join()
        assert scope.sessions == {}  # nothing added that its ending would miss
        _end_manager_sessions(scope, False)
    assert got and got[0] is not None
    db.dispose()


def test_an_instance_without_its_own_attributes_raises_attribute_error(factory):
    bare = ManagerSession.__new__(ManagerSession)  # as copy or unpickling build it
    with pytest.raises(AttributeError):
        bare.execute
    db = ManagerSession(factory)
    del db._unscoped
    assert "_unscoped" not in vars(db)


def test_a_savepoint_rollback_keeps_the_uncommitted_warning(factory, caplog):
    db = ManagerSession(factory)
    with manager_session_scope():
        session = db.current()
        session.execute(text("INSERT INTO t (v) VALUES (1)"))
        session.info["_manager_flushed"] = True  # as after an ORM flush
        session.begin_nested().rollback()
    assert "uncommitted changes" in caplog.text


def test_independent_read_returns_connection_and_restores_outer_scope(engine, factory):
    db = ManagerSession(factory)
    with manager_session_scope():
        outer = db.current()
        with manager_session_scope(independent=True):
            assert db.current() is not outer
            db.execute(text('SELECT 1'))
            assert engine.pool.checkedout() == 1
        assert engine.pool.checkedout() == 0
        assert db.current() is outer


def test_independent_decorated_read_cleans_up_on_error(engine, factory):
    db = ManagerSession(factory)

    @manager_session_scope(independent=True)
    def read(fail):
        db.execute(text('SELECT 1'))
        if fail:
            raise ValueError('read failed')
        return 1

    with manager_session_scope():
        outer = db.current()
        with pytest.raises(ValueError, match='read failed'):
            read(True)
        assert engine.pool.checkedout() == 0
        assert db.current() is outer
        assert read(False) == 1
        assert engine.pool.checkedout() == 0
        assert db.current() is outer
