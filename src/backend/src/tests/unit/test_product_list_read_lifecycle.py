"""Exercise the actual route and dependency with a single-connection pool."""
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from src.common import authorization, dependencies
from src.models.users import UserInfo
from src.routes.data_product_routes import router, get_data_products_manager


@pytest.mark.parametrize('fail', [False, True])
def test_membership_connection_return_and_dependency_teardown(tmp_path, monkeypatch, fail):
    events = []

    class TracedSession(Session):
        def commit(self):
            events.append('commit')
            return super().commit()
        def rollback(self):
            events.append('rollback')
            return super().rollback()
        def close(self):
            events.append('close')
            return super().close()

    engine = create_engine(f'sqlite:///{tmp_path / "reads.db"}', pool_size=1, max_overflow=0, pool_timeout=.1)
    factory = sessionmaker(bind=engine, class_=TracedSession)
    monkeypatch.setattr(dependencies, 'get_session_factory', lambda: factory)
    monkeypatch.setattr(authorization, 'is_user_feature_admin_sync', lambda **kw: False)
    from src.controller.teams_manager import teams_manager
    from src.controller.projects_manager import projects_manager

    def teams(db, *args):
        db.execute(text('SELECT 1'))
        assert engine.pool.checkedout() == 1
        return [SimpleNamespace(id='team')]

    monkeypatch.setattr(teams_manager, 'get_teams_for_user', teams)
    monkeypatch.setattr(projects_manager, 'get_user_projects', lambda *a, **kw: SimpleNamespace(projects=[]))

    def products(**kwargs):
        assert kwargs['caller_team_ids'] == ['team']
        assert engine.pool.checkedout() == 0
        with factory() as db:
            db.execute(text('SELECT 1'))
        if fail:
            raise RuntimeError('controlled read failure')
        return []

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_data_products_manager] = lambda: SimpleNamespace(list_products=products)
    app.dependency_overrides[authorization.get_user_details_from_sdk] = lambda: UserInfo(
        email='reader@example.com', username='reader', user='Reader', ip=None, groups=['readers'])
    for route in router.routes:
        for dep in getattr(getattr(route, 'dependant', None), 'dependencies', []):
            if isinstance(dep.call, authorization.PermissionChecker):
                app.dependency_overrides[dep.call] = lambda: True
    try:
        with TestClient(app) as client:
            response = client.get('/api/data-products')
        assert response.status_code == (500 if fail else 200)
        if not fail:
            assert response.json() == []
        assert ('rollback' if fail else 'commit') in events
        assert events[-1] == 'close'
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_concurrent_first_reads_share_one_admission_gate(monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from src.common import config
    import src.routes.data_product_routes as routes
    calls = []
    barrier = threading.Barrier(16)

    def settings():
        calls.append(True)
        time.sleep(.02)  # force concurrent first misses without the init lock
        return SimpleNamespace(DB_POOL_SIZE=5, DB_MAX_OVERFLOW=10)

    monkeypatch.setattr(routes, '_PRODUCT_LIST_SLOTS', None)
    monkeypatch.setattr(config, 'get_settings', settings)

    def first_call(_):
        barrier.wait()
        return routes._product_list_slots()

    with ThreadPoolExecutor(16) as pool:
        gates = list(pool.map(first_call, range(16)))
    assert len({id(gate) for gate in gates}) == 1
    assert len(calls) == 1
    gate = gates[0]
    acquired = 0
    try:
        for _ in range(10):
            assert gate.acquire(blocking=False)
            acquired += 1
        assert not gate.acquire(blocking=False)
    finally:
        for _ in range(acquired):
            gate.release()


@pytest.mark.parametrize("pool,overflow,expected", [
    (5, 10, 10), (5, 0, 3), (5, 1, 4), (1, 0, 1), (2, 0, 1),
    (5, -1, 10), (1, -1, 2), (0, 10, 2),
])
def test_admission_capacity_reserves_finite_pool_headroom(monkeypatch, pool, overflow, expected):
    from src.common import config
    import src.routes.data_product_routes as routes
    monkeypatch.setattr(routes, "_PRODUCT_LIST_SLOTS", None)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(DB_POOL_SIZE=pool, DB_MAX_OVERFLOW=overflow))
    gate = routes._product_list_slots()
    acquired = 0
    try:
        for _ in range(expected):
            assert gate.acquire(blocking=False)
            acquired += 1
        assert not gate.acquire(blocking=False)
    finally:
        for _ in range(acquired):
            gate.release()


@pytest.mark.asyncio
async def test_disconnected_waiter_does_not_enter_the_handler_or_consume_a_slot(monkeypatch):
    import threading
    from fastapi import HTTPException, Request
    import src.routes.data_product_routes as routes

    gate = threading.BoundedSemaphore(1)
    monkeypatch.setattr(routes, "_PRODUCT_LIST_SLOTS", gate)
    async def disconnected():
        return {"type": "http.disconnect"}
    request = Request({"type": "http"}, receive=disconnected)
    admission = routes._product_list_read_slot(request)
    with pytest.raises(HTTPException) as error:
        await anext(admission)
    assert error.value.status_code == 499
    assert gate.acquire(blocking=False)
    gate.release()
