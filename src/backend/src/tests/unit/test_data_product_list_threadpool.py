"""Exercise the real list route and auth resolver on one ASGI event loop (#2104).

Only identity lookup and manager data sources use test doubles. Real SQL calls,
request DB dependencies and ManagerSessionScopeMiddleware own their lifecycles.
"""

import asyncio
import threading
from collections import Counter
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from src.common import authorization, database, dependencies
from src.common.database import ManagerSession, ManagerSessionScopeMiddleware
from src.common.features import FeatureAccessLevel
from src.controller.authorization_manager import AuthorizationManager
from src.controller.data_products_manager import DataProductsManager
from src.controller.projects_manager import projects_manager
from src.controller.teams_manager import teams_manager
from src.models.data_products import DataProduct
from src.models.settings import AppRole
from src.models.users import UserInfo
from src.routes.data_product_routes import router

FEATURE = "data-products"
RO = FeatureAccessLevel.READ_ONLY
ADMIN = FeatureAccessLevel.ADMIN


@pytest.fixture
def world(tmp_path, monkeypatch):
    database.override_manager_session_factory(None)
    engine = create_engine(f"sqlite:///{tmp_path / 'list.db'}")
    opened = []
    calls = []
    list_calls = []
    failures = {}
    gate = SimpleNamespace(stage=None, entered=threading.Event(), release=threading.Event())

    class TrackedSession(Session):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.ends = Counter()
            opened.append(self)

        def commit(self):
            self.ends["commit"] += 1
            return super().commit()

        def rollback(self):
            self.ends["rollback"] += 1
            return super().rollback()

        def close(self):
            self.ends["close"] += 1
            return super().close()

    factory = sessionmaker(bind=engine, class_=TrackedSession)
    manager_db = ManagerSession(factory)
    monkeypatch.setattr(database, "_SessionLocal", factory)
    monkeypatch.setattr(dependencies, "get_session_factory", lambda: factory)
    monkeypatch.setattr(
        authorization,
        "get_settings",
        lambda: SimpleNamespace(APP_ADMIN_DEFAULT_GROUPS='["admins"]'),
    )

    @event.listens_for(engine, "before_cursor_execute")
    def block_query(conn, cursor, statement, parameters, context, executemany):
        if statement == f"SELECT 1 /* {gate.stage} */":
            gate.entered.set()
            assert gate.release.wait(5), "test did not release the database call"

    def touch(stage, db):
        session = db.current() if isinstance(db, ManagerSession) else db
        calls.append((stage, session, database._MANAGER_SCOPE.get(), threading.get_ident()))
        session.execute(text(f"SELECT 1 /* {stage} */"))
        if stage in failures:
            raise failures[stage]

    user = UserInfo(
        email="reader@example.com", username="reader", user="Reader", ip=None, groups=["readers"]
    )
    roles = [
        AppRole(
            id=uuid4(),
            name="Reader",
            assigned_groups=["readers"],
            feature_permissions={FEATURE: RO},
        )
    ]
    state = SimpleNamespace(override=None, team_role=None)

    def team_rows(db, identifier, groups):
        touch("team_roles", db)
        return (
            [
                SimpleNamespace(
                    members=[
                        SimpleNamespace(
                            member_type="user",
                            member_identifier=user.email,
                            app_role_override=state.team_role,
                        )
                    ]
                )
            ]
            if state.team_role
            else []
        )

    def applied_role(email):
        touch("applied_role", manager_db)
        return state.override

    def role_permissions(role_id):
        touch("override_permissions", manager_db)
        return next(role.feature_permissions for role in roles if str(role.id) == role_id)

    def all_roles():
        touch("roles", manager_db)
        return roles

    settings = SimpleNamespace(
        get_applied_role_override_for_user=applied_role,
        get_feature_permissions_for_role_id=role_permissions,
        list_app_roles=all_roles,
    )

    def user_teams(db, identifier, groups):
        touch("ownership_teams", db)
        return [SimpleNamespace(id="team-1")]

    def user_projects(db, identifier, groups, is_admin):
        touch("ownership_projects", db)
        assert is_admin is False
        return SimpleNamespace(projects=[SimpleNamespace(id="project-1")])

    monkeypatch.setattr(teams_manager, "get_team_rows_for_user", team_rows)
    monkeypatch.setattr(teams_manager, "get_teams_for_user", user_teams)
    monkeypatch.setattr(projects_manager, "get_user_projects", user_projects)

    products = [
        DataProduct(
            id=str(uuid4()),
            name="Matching",
            version="1.0.0",
            status="active",
            domain_ids=["domain-1"],
        ),
        DataProduct(
            id=str(uuid4()), name="Other", version="1.0.0", status="active", domain_ids=["domain-2"]
        ),
    ]
    manager = DataProductsManager(db=manager_db)

    def list_products(**kwargs):
        touch("products", manager_db)
        list_calls.append(kwargs)
        return products

    monkeypatch.setattr(manager, "list_products", list_products)
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(ManagerSessionScopeMiddleware)
    app.state.authorization_manager = AuthorizationManager(settings)
    app.state.settings_manager = settings
    app.state.teams_manager = teams_manager
    app.state.data_products_manager = manager

    async def identity():
        return user

    app.dependency_overrides[authorization.get_user_details_from_sdk] = identity

    @app.get("/unrelated")
    async def unrelated():
        return {"ok": True}

    yield SimpleNamespace(
        app=app,
        engine=engine,
        opened=opened,
        calls=calls,
        list_calls=list_calls,
        failures=failures,
        gate=gate,
        user=user,
        roles=roles,
        state=state,
        products=products,
        manager_db=manager_db,
    )
    gate.release.set()
    manager_db.dispose()
    engine.dispose()


async def get(world, path="/api/data-products"):
    async with AsyncClient(
        transport=ASGITransport(app=world.app), base_url="http://test"
    ) as client:
        return await client.get(path)


def assert_closed(world):
    assert world.opened
    assert all(session.ends["close"] >= 1 for session in world.opened)
    assert all(not session.in_transaction() for session in world.opened)
    assert world.engine.pool.checkedout() == 0
    assert world.manager_db._unscoped == []


@pytest.mark.asyncio
async def test_list_preserves_filters_identity_cache_and_request_sessions(world):
    response = await get(
        world,
        "/api/data-products?project_id=chosen&domain_id=domain-1"
        "&domain_ids=missing,%20domain-3&include_history=true",
    )
    assert response.status_code == 200
    assert response.json() == [world.products[0].model_dump(mode="json")]
    assert world.list_calls == [
        {
            "project_id": "chosen",
            "is_admin": False,
            "caller_email": world.user.email,
            "caller_team_ids": ["team-1"],
            "caller_project_ids": ["project-1"],
            "include_history": True,
            "caller_username": "reader",
        }
    ]
    stages = Counter(c[0] for c in world.calls)
    assert stages["roles"] == stages["applied_role"] == stages["team_roles"] == 1
    first_scope = world.calls[0][2]
    assert first_scope is not None and first_scope.closed
    read_scope = next(c[2] for c in world.calls if c[0] == "products")
    assert read_scope is not first_scope and read_scope.closed
    assert all(c[2] is first_scope for c in world.calls if c[0] in {"roles", "applied_role", "team_roles"})
    assert all(c[2] is read_scope for c in world.calls if c[0] in {"ownership_teams", "ownership_projects", "products"})
    manager_sessions = {c[1] for c in world.calls if c[0] in {"roles", "applied_role", "products"}}
    assert len(manager_sessions) == 2
    assert all(session.ends == Counter(rollback=1, close=1) for session in manager_sessions)
    request_db = next(c[1] for c in world.calls if c[0] == "ownership_teams")
    assert request_db.ends == Counter(commit=1, close=2)
    assert_closed(world)

    first_sessions = set(world.opened)
    world.calls.clear()
    response = await get(world)
    assert response.status_code == 200
    assert response.json() == [p.model_dump(mode="json") for p in world.products]
    assert world.calls[0][2] is not first_scope
    assert not first_sessions.intersection(c[1] for c in world.calls)
    assert Counter(c[0] for c in world.calls)["roles"] == 1  # cache is request-local
    assert_closed(world)


@pytest.mark.asyncio
async def test_concurrent_lists_keep_distinct_sessions_and_permission_caches(world):
    responses = await asyncio.gather(get(world), get(world))
    assert all(response.status_code == 200 for response in responses)
    scopes = {call[2] for call in world.calls}
    assert len(scopes) == 4
    assert all(scope.closed for scope in scopes)
    sessions_by_scope = [{call[1] for call in world.calls if call[2] is scope} for scope in scopes]
    for i, sessions in enumerate(sessions_by_scope):
        assert all(sessions.isdisjoint(other) for other in sessions_by_scope[i + 1:])
    assert Counter(call[0] for call in world.calls)["roles"] == 2
    assert_closed(world)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["workspace", "role", "email", "username", "team", "applied", "downgraded"])
async def test_admin_bypass_and_role_precedence(world, kind):
    admin_role = AppRole(id=uuid4(), name="Feature Admin", feature_permissions={FEATURE: ADMIN})
    world.roles.append(admin_role)
    if kind == "workspace":
        world.user.groups.append("admins")
    elif kind in {"role", "downgraded"}:
        admin_role.assigned_groups = ["readers"]
    elif kind in {"email", "username"}:
        world.user.groups = []
        admin_role.assigned_users = [
            world.user.email if kind == "email" else world.user.username
        ]
    elif kind == "team":
        world.state.team_role = admin_role.name
    if kind in {"applied", "downgraded"}:
        world.state.override = str(world.roles[0 if kind == "downgraded" else 1].id)

    response = await get(world)
    assert response.status_code == 200
    is_admin = kind != "downgraded"
    assert world.list_calls[0]["is_admin"] is is_admin
    assert world.list_calls[0]["caller_team_ids"] == ([] if is_admin else ["team-1"])
    assert world.list_calls[0]["caller_project_ids"] == ([] if is_admin else ["project-1"])
    assert_closed(world)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure, status, detail",
    [
        (
            "denied",
            403,
            "Insufficient permissions for feature 'data-products'. Required level: Read-only.",
        ),
        ("roles", 500, "permission_check_failed"),
        ("roles_http", 503, "authorization unavailable"),
        ("no_identity", 403, "User has no assigned groups or email, cannot determine permissions."),
        ("no_auth_manager", 503, "Authorization service not configured."),
        ("products", 500, "Error retrieving data products: database unavailable"),
        ("product_http", 500, "Error retrieving data products: 409: conflict"),
    ],
)
async def test_error_contract_and_session_cleanup(world, failure, status, detail):
    if failure == "denied":
        world.roles.clear()
    elif failure == "no_identity":
        world.user.email = None
        world.user.groups = []
    elif failure == "no_auth_manager":
        world.app.state.authorization_manager = None
    elif failure == "roles_http":
        world.failures["roles"] = HTTPException(status_code=503, detail="authorization unavailable")
    elif failure == "product_http":
        world.failures["products"] = HTTPException(status_code=409, detail="conflict")
    else:
        world.failures[failure] = RuntimeError("database unavailable")
    response = await get(world)
    assert response.status_code == status
    if failure == "roles":
        payload = response.json()["detail"]
        assert payload["code"] == detail
        assert payload["params"]["feature"] == FEATURE
        assert payload["params"]["errorId"]
        assert "database unavailable" not in response.text
    else:
        assert response.json() == {"detail": detail}
    if failure in {"denied", "roles", "roles_http", "no_identity", "no_auth_manager"}:
        assert not world.list_calls
        assert "products" not in [c[0] for c in world.calls]
    assert_closed(world)


@pytest.mark.asyncio
async def test_ownership_failure_keeps_existing_fail_closed_scope(world):
    world.failures["ownership_projects"] = RuntimeError("database unavailable")
    response = await get(world)
    assert response.status_code == 200
    assert world.list_calls[0]["is_admin"] is False
    assert world.list_calls[0]["caller_team_ids"] == ["team-1"]
    assert world.list_calls[0]["caller_project_ids"] == []
    assert_closed(world)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage",
    [
        "team_roles",
        "applied_role",
        "roles",
        "ownership_teams",
        "ownership_projects",
        "products",
    ],
)
async def test_unrelated_request_finishes_while_database_call_waits(world, stage):
    world.gate.stage = stage
    # A separate thread releases even the broken base's blocked event loop.
    # Success depends on response ordering while the gate stays shut, not p95.
    watchdog = threading.Timer(3, world.gate.release.set)
    watchdog.start()
    task = asyncio.create_task(get(world))
    try:
        while not world.gate.entered.is_set():
            assert not task.done(), "list request ended before reaching the database gate"
            await asyncio.sleep(0.001)
        response = await get(world, "/unrelated")
        assert response.status_code == 200 and response.json() == {"ok": True}
        assert not world.gate.release.is_set(), "event loop waited for the blocked DB call"
        assert not task.done()
        assert all(call[3] != threading.get_ident() for call in world.calls)
    finally:
        world.gate.release.set()
        watchdog.cancel()
        watchdog.join()
        response = await task
    assert response.status_code == 200
    assert_closed(world)


@pytest.mark.asyncio
async def test_waiting_lists_leave_worker_capacity_and_cancel_without_auth(world, monkeypatch):
    import anyio
    import src.routes.data_product_routes as routes

    gate = threading.BoundedSemaphore(1)
    gate.acquire()
    monkeypatch.setattr(routes, "_PRODUCT_LIST_SLOTS", gate)
    limiter = anyio.to_thread.current_default_thread_limiter()
    previous = limiter.total_tokens
    limiter.total_tokens = 2
    released = threading.Event()
    lock = threading.Lock()

    def release():
        with lock:
            if not released.is_set():
                released.set()
                gate.release()

    @world.app.get("/needs-worker")
    def needs_worker():
        return {"ok": True}

    watchdog = threading.Timer(3, release)
    watchdog.start()
    tasks = [asyncio.create_task(get(world)) for _ in range(6)]
    try:
        await asyncio.sleep(.05)
        response = await get(world, "/needs-worker")
        assert response.status_code == 200
        assert not released.is_set(), "queued list requests consumed every worker"
        assert not world.calls, "admission must precede auth and DB dependencies"
        for task in tasks:
            task.cancel()
        cancelled = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(isinstance(result, asyncio.CancelledError) for result in cancelled)
        assert not world.list_calls
        assert not world.opened
        assert world.engine.pool.checkedout() == 0
    finally:
        release()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        limiter.total_tokens = previous
        watchdog.cancel()
        watchdog.join()
    assert (await get(world)).status_code == 200
    assert_closed(world)
    assert gate.acquire(blocking=False)
    gate.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["roles", "ownership_teams", "products"])
async def test_cancelled_admitted_worker_keeps_slot_until_session_cleanup(world, monkeypatch, stage):
    import src.routes.data_product_routes as routes

    gate = threading.BoundedSemaphore(1)
    monkeypatch.setattr(routes, "_PRODUCT_LIST_SLOTS", gate)
    world.gate.stage = stage
    task = asyncio.create_task(get(world))
    watchdog = threading.Timer(3, world.gate.release.set)
    watchdog.start()
    try:
        while not world.gate.entered.is_set():
            assert not task.done()
            await asyncio.sleep(.001)
        request_db = world.opened[0]
        closes_before = request_db.ends["close"]
        task.cancel()
        await asyncio.sleep(.02)
        assert request_db.ends["close"] == closes_before
        available = gate.acquire(blocking=False)
        if available:
            gate.release()
        assert not available, "cancellation released an active worker's slot"
        assert world.engine.pool.checkedout() == 1
        assert not world.gate.release.is_set()
    finally:
        world.gate.release.set()
        cancelled = (await asyncio.gather(task, return_exceptions=True))[0]
        watchdog.cancel()
        watchdog.join()
    assert isinstance(cancelled, asyncio.CancelledError)
    assert_closed(world)
    assert gate.acquire(blocking=False)
    gate.release()


def test_sync_permissions_reuse_outer_session_and_uncommitted_writes(world, monkeypatch):
    from fastapi import Request
    from src.common.database import manager_session_scope

    with manager_session_scope():
        session = world.manager_db.current()
        session.execute(text("CREATE TABLE review_permission_marker (value INTEGER)"))
        session.execute(text("INSERT INTO review_permission_marker VALUES (42)"))
        original = world.app.state.settings_manager.list_app_roles

        def roles():
            assert world.manager_db.current() is session
            assert session.execute(text("SELECT value FROM review_permission_marker")).scalar() == 42
            return original()

        monkeypatch.setattr(world.app.state.settings_manager, "list_app_roles", roles)
        request = Request({"type": "http", "app": world.app})
        result = authorization.effective_permissions_for_request(
            request, world.user.email, world.user.groups, user_username=world.user.username,
        )
        assert result[FEATURE] == RO
    assert_closed(world)


@pytest.mark.asyncio
async def test_worker_json_uses_pydantic_utc_and_nonfinite_encoding(world):
    from datetime import datetime, timezone
    from src.models.data_products import CustomProperty
    world.products[0].created_at = datetime(2026, 12, 18, tzinfo=timezone.utc)
    world.products[0].customProperties = [CustomProperty(property="nonfinite", value=float("nan"))]
    response = await get(world)
    assert response.status_code == 200
    body = response.json()[0]
    assert body["created_at"] == "2026-12-18T00:00:00Z"
    assert body["customProperties"][0]["value"] is None
    assert b'NaN' not in response.content
    assert_closed(world)


def test_admission_capacity_is_shared_by_two_asgi_event_loops(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import src.routes.data_product_routes as routes

    real_gate = threading.BoundedSemaphore(1)
    attempted_twice, entered, release = threading.Event(), threading.Event(), threading.Event()
    lock = threading.Lock()
    state = {"attempts": 0, "active": 0, "peak": 0}

    class Gate:
        def acquire(self, **kwargs):
            with lock:
                state["attempts"] += 1
                if state["attempts"] >= 2:
                    attempted_twice.set()
            return real_gate.acquire(**kwargs)
        def release(self):
            real_gate.release()

    def products(**kwargs):
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        entered.set()
        try:
            assert release.wait(5)
            return world.products
        finally:
            with lock:
                state["active"] -= 1

    monkeypatch.setattr(routes, "_PRODUCT_LIST_SLOTS", Gate())
    monkeypatch.setattr(world.app.state.data_products_manager, "list_products", products)
    with ThreadPoolExecutor(2) as workers:
        futures = [workers.submit(asyncio.run, get(world)) for _ in range(2)]
        try:
            assert entered.wait(3)
            assert attempted_twice.wait(3)
            assert state["peak"] == 1
        finally:
            release.set()
        assert all(future.result(timeout=5).status_code == 200 for future in futures)
    assert state["active"] == 0 and state["peak"] == 1
    assert_closed(world)


def test_sync_permissions_see_uncommitted_role_edit(world, monkeypatch):
    import json
    from fastapi import Request
    from src.common.database import manager_session_scope
    from src.db_models.settings import AppRoleDb

    AppRoleDb.__table__.create(world.engine)
    with world.engine.begin() as connection:
        connection.execute(AppRoleDb.__table__.insert().values(
            id=str(world.roles[0].id), name="Reader", assigned_groups='["readers"]',
            feature_permissions=json.dumps({FEATURE: RO.value}),
        ))
    def roles():
        return [AppRole(
            id=row.id, name=row.name, assigned_groups=json.loads(row.assigned_groups),
            feature_permissions=json.loads(row.feature_permissions),
        ) for row in world.manager_db.current().query(AppRoleDb).all()]
    monkeypatch.setattr(world.app.state.settings_manager, "list_app_roles", roles)
    with manager_session_scope():
        session = world.manager_db.current()
        session.execute(text("UPDATE app_roles SET feature_permissions=:permissions"),
                        {"permissions": json.dumps({FEATURE: ADMIN.value})})
        result = authorization.effective_permissions_for_request(
            Request({"type": "http", "app": world.app}), world.user.email,
            world.user.groups, user_username=world.user.username,
        )
        assert result[FEATURE] == ADMIN
    with world.engine.connect() as connection:
        assert json.loads(connection.execute(text("SELECT feature_permissions FROM app_roles")).scalar())[FEATURE] == RO.value
    assert_closed(world)


@pytest.mark.asyncio
async def test_materialization_slot_returns_before_slow_response_delivery(world, monkeypatch):
    import src.routes.data_product_routes as routes
    gate = threading.BoundedSemaphore(1)
    monkeypatch.setattr(routes, "_PRODUCT_LIST_SLOTS", gate)
    body_ready, release_body = asyncio.Event(), asyncio.Event()

    class SlowBody:
        def __init__(self, app):
            self.app = app
        async def __call__(self, scope, receive, send):
            async def deliver(message):
                if message["type"] == "http.response.body" and message.get("body"):
                    body_ready.set()
                    await release_body.wait()
                await send(message)
            await self.app(scope, receive, deliver)

    world.app.add_middleware(SlowBody)
    task = asyncio.create_task(get(world))
    try:
        await asyncio.wait_for(body_ready.wait(), timeout=3)
        available = gate.acquire(blocking=False)
        if available:
            gate.release()
        assert available, "slow clients must not retain a completed materialization's slot"
        assert world.engine.pool.checkedout() == 0
    finally:
        release_body.set()
        response = await task
    assert response.status_code == 200
    assert_closed(world)
