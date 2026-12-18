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
    assert all(gate.acquire(blocking=False) for _ in range(10))
    assert not gate.acquire(blocking=False)
    for _ in range(10):
        gate.release()
