"""Postgres search backend recovery: bounded startup retry, memory fallback, background
re-probe with backoff, reconcile on switch-back, and failure handling after a switch.

Timing is injected (``wait`` and the backoff parameters), and probes are scripted, so
nothing here sleeps and no database is needed.
"""
from unittest.mock import MagicMock

from sqlalchemy.exc import OperationalError

from src.common.search_interfaces import SearchIndexItem
from src.controller import search_backend
from src.controller.search_manager import SearchManager
from src.models.search_config import SearchConfig


class FakePg(search_backend.PostgresBackend):
    """A Postgres backend that records the reconcile instead of touching a database."""

    def __init__(self):
        self.engine = None
        self.unusable_reason = None
        self._on_failure = None
        self.rebuilt = None
        self.fail_rebuild = False

    def rebuild(self, items):
        if self.fail_rebuild:
            raise RuntimeError("rebuild failed")
        self.rebuilt = list(items)

    def status(self):
        return {"backend_active": "postgres", "engine_requested": "auto", "engine_active": "pg",
                "trgm": False, "lakebase_installed": [], "reason": None}


class FakeManager:
    def __init__(self, items=(), error=None):
        self._items = list(items)
        self._error = error

    def get_search_index_items(self):
        if self._error is not None:
            raise self._error
        return list(self._items)


def _item(i):
    return SearchIndexItem(
        id=f"product::{i}", type="data-product", feature_id="data-products",
        title=f"Product {i}", description="", link=f"/data-products/{i}",
    )


def _loader():
    loader = MagicMock()
    loader.load.return_value = SearchConfig()
    return loader


def _settings(monkeypatch, backend="postgres"):
    settings = MagicMock()
    settings.SEARCH_BACKEND = backend
    settings.SEARCH_ENGINE = "auto"
    settings.SEARCH_TRGM_THRESHOLD = 0.45
    monkeypatch.setattr("src.common.config.get_settings", lambda: settings)


def scripted(outcomes):
    """A probe that returns or raises the next scripted outcome; ``calls`` counts them."""
    outcomes = list(outcomes)
    calls = []

    def probe():
        calls.append(1)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    probe.calls = calls
    return probe


class Clock:
    """Fake ``wait``: records each requested delay; returns True (stop) after ``stop_after``."""

    def __init__(self, stop_after=None):
        self.waits = []
        self.stop_after = stop_after

    def __call__(self, seconds):
        self.waits.append(seconds)
        return self.stop_after is not None and len(self.waits) >= self.stop_after


def _manager(monkeypatch, probe, clock=None, managers=(), **kwargs):
    _settings(monkeypatch)
    return SearchManager(
        searchable_managers=list(managers), config_loader=_loader(),
        probe=probe, wait=clock or Clock(), supervise=False, **kwargs,
    )


def test_a_failed_first_probe_is_retried_then_succeeds(monkeypatch):
    clock = Clock()
    manager = _manager(
        monkeypatch, scripted([RuntimeError("blip"), FakePg()]), clock,
        startup_retry_delays=(1.0, 3.0),
    )
    assert isinstance(manager.backend, FakePg)
    assert clock.waits == [1.0]
    assert manager.search_status()["backend_active"] == "postgres"
    assert manager.search_status()["reason"] is None


def test_every_startup_attempt_failing_falls_back_to_memory_with_reason(monkeypatch):
    clock = Clock()
    probe = scripted([RuntimeError("down")] * 3)
    manager = _manager(monkeypatch, probe, clock, startup_retry_delays=(1.0, 3.0))
    assert len(probe.calls) == 3          # first attempt + two retries
    assert clock.waits == [1.0, 3.0]
    assert isinstance(manager.backend, search_backend.InMemoryBackend)
    status = manager.search_status()
    assert status["backend_requested"] == "postgres"
    assert status["backend_active"] == "memory"
    assert "using the in-memory backend" in status["reason"]
    assert status["probe_last_outcome"].startswith("failed:")


def test_reprobe_switches_back_and_reconciles_the_table(monkeypatch):
    items = [_item(1), _item(2)]
    fake_pg = FakePg()
    clock = Clock()
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), RuntimeError("still down"), fake_pg]),
        clock, managers=[FakeManager(items)], startup_retry_delays=(),
    )
    assert isinstance(manager.backend, search_backend.InMemoryBackend)

    switched = manager._reprobe_until_recovered(clock)

    assert switched is True
    assert clock.waits == [30.0, 60.0]   # startup probe, then two backed-off re-probes
    assert manager.backend is fake_pg
    assert [i.id for i in fake_pg.rebuilt] == ["product::1", "product::2"]  # full reconcile
    status = manager.search_status()
    assert status["backend_active"] == "postgres"
    assert status["reason"] is None
    assert status["probe_last_outcome"] == "ok"


def test_backoff_doubles_up_to_the_cap_and_stays_on_memory_while_failing(monkeypatch):
    clock = Clock(stop_after=4)
    probe = scripted([RuntimeError("down")] * 10)
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down")]), clock,
        startup_retry_delays=(), reprobe_base_seconds=30.0, reprobe_max_seconds=100.0,
    )
    manager._probe = probe            # the startup probe already ran; every re-probe fails

    switched = manager._reprobe_until_recovered(clock)

    assert switched is False
    assert clock.waits == [30.0, 60.0, 100.0, 100.0]
    assert len(probe.calls) == 3      # one re-probe per wait that did not stop
    assert isinstance(manager.backend, search_backend.InMemoryBackend)


def test_a_failed_reconcile_does_not_switch_back(monkeypatch):
    bad_pg = FakePg()
    bad_pg.fail_rebuild = True
    clock = Clock(stop_after=2)
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), bad_pg, bad_pg]), clock,
        startup_retry_delays=(),
    )
    assert manager._reprobe_until_recovered(clock) is False
    assert isinstance(manager.backend, search_backend.InMemoryBackend)
    assert manager.search_status()["probe_last_outcome"].startswith("failed: resync failed")


def test_a_source_losing_the_database_aborts_the_switch_so_the_table_is_not_wiped(monkeypatch):
    fake_pg = FakePg()
    clock = Clock(stop_after=2)
    down = OperationalError("SELECT 1", {}, Exception("server closed the connection"))
    managers = [FakeManager([_item(1)]), FakeManager(error=down)]
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), fake_pg]), clock,
        managers=managers, startup_retry_delays=(),
    )
    assert manager._reprobe_until_recovered(clock) is False
    assert fake_pg.rebuilt is None    # no destructive rebuild from a partial list
    assert isinstance(manager.backend, search_backend.InMemoryBackend)


def test_a_buggy_source_does_not_pin_the_replica_to_memory(monkeypatch):
    fake_pg = FakePg()
    clock = Clock()
    managers = [FakeManager([_item(1)]), FakeManager(error=RuntimeError("bug in one manager"))]
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), fake_pg]), clock,
        managers=managers, startup_retry_delays=(),
    )
    assert manager._reprobe_until_recovered(clock) is True
    assert [i.id for i in fake_pg.rebuilt] == ["product::1"]   # the healthy source is reconciled


def test_server_loss_sqlstates_count_as_connectivity(monkeypatch):
    fake_pg = FakePg()
    fake_pg._on_failure = MagicMock()
    shutdown = type("AdminShutdown", (Exception,), {"pgcode": "57P01"})()
    fake_pg._report_failure(OperationalError("SELECT 1", {}, shutdown))
    fake_pg._on_failure.assert_called_once()


def test_connectivity_failure_after_switch_goes_through_retry_then_fallback(monkeypatch):
    fake_pg = FakePg()
    clock = Clock(stop_after=1)
    manager = _manager(monkeypatch, scripted([fake_pg]), clock, startup_retry_delays=())
    assert manager.backend is fake_pg
    fake_pg._on_failure = manager._postgres_failed   # what create_backend wires in production

    fake_pg._report_failure(OperationalError("SELECT 1", {}, Exception("connection reset")))
    assert manager._last_failure and "OperationalError" in manager._last_failure

    manager._probe = scripted([RuntimeError("still down")])   # the retry fails
    manager._recover_from_postgres_failure()

    assert isinstance(manager.backend, search_backend.InMemoryBackend)
    assert "using the in-memory backend" in manager.search_status()["reason"]


def test_a_query_timeout_is_not_treated_as_connectivity(monkeypatch):
    fake_pg = FakePg()
    fake_pg._on_failure = MagicMock()
    timeout = type("QueryCanceled", (Exception,), {"pgcode": "57014"})()
    fake_pg._report_failure(OperationalError("SELECT 1", {}, timeout))
    fake_pg._on_failure.assert_not_called()


def test_a_non_connectivity_error_does_not_trigger_fallback(monkeypatch):
    fake_pg = FakePg()
    fake_pg._on_failure = MagicMock()
    fake_pg._report_failure(ValueError("bad query"))
    fake_pg._on_failure.assert_not_called()


def test_a_failure_from_a_backend_we_already_left_is_ignored(monkeypatch):
    fake_pg = FakePg()
    manager = _manager(monkeypatch, scripted([fake_pg]), startup_retry_delays=())
    stale = FakePg()
    manager._postgres_failed(stale, OperationalError("SELECT 1", {}, Exception("reset")))
    assert manager._last_failure is None


def test_nested_helpers_also_read_through_the_reconcile_session(monkeypatch):
    """A helper the manager reaches through an attribute holds the request session too;
    the reconcile must rebind it, not only the manager's own ``_db``."""
    from contextlib import contextmanager

    request_session = object()
    opened = []

    @contextmanager
    def fake_session():
        session = object()
        opened.append(session)
        yield session

    monkeypatch.setattr("src.common.database.get_db_session", fake_session)

    seen = []

    class Helper:
        def __init__(self):
            self._db = request_session

        def read(self):
            seen.append(self._db)
            return []

    class NestedManager:
        def __init__(self):
            self._db = request_session
            self.helper = Helper()

        def get_search_index_items(self):
            self.helper.read()
            seen.append(self._db)
            return [_item(1)]

    source = NestedManager()
    clock = Clock()
    fake_pg = FakePg()
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), fake_pg]), clock,
        managers=[source], startup_retry_delays=(),
    )
    seen.clear()
    assert manager._reprobe_until_recovered(clock) is True

    assert len(opened) == 1
    assert seen and all(s is opened[0] for s in seen)   # manager and helper: own session
    assert source.helper._db is request_session         # the shared helper is unchanged
    assert source._db is request_session


def test_memory_fallback_installs_even_when_the_reconcile_session_fails(monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def broken_session():
        raise RuntimeError("cannot open a session while the database is down")
        yield  # pragma: no cover

    monkeypatch.setattr("src.common.database.get_db_session", broken_session)
    fake_pg = FakePg()
    manager = _manager(monkeypatch, scripted([fake_pg]), startup_retry_delays=(),
                       managers=[FakeManager([_item(1)])])
    assert manager.backend is fake_pg
    manager._fall_back_to_memory("connection reset")
    assert isinstance(manager.backend, search_backend.InMemoryBackend)


def test_background_reconcile_reads_through_its_own_session_not_the_request_session(monkeypatch):
    """The re-sync runs on its own session; the manager's shared request session is
    never used from the background thread, and it is not modified."""
    from contextlib import contextmanager

    request_session = object()
    opened = []

    @contextmanager
    def fake_session():
        session = object()
        opened.append(session)
        yield session

    monkeypatch.setattr("src.common.database.get_db_session", fake_session)

    seen = []

    class SessionAwareManager:
        def __init__(self):
            self._db = request_session

        def get_search_index_items(self):
            seen.append(self._db)
            return [_item(1)]

    source = SessionAwareManager()
    clock = Clock()
    fake_pg = FakePg()
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), fake_pg]), clock,
        managers=[source], startup_retry_delays=(),
    )
    seen.clear()  # startup (main thread) reads go through the request session; only the reconcile matters
    assert manager._reprobe_until_recovered(clock) is True

    assert len(opened) == 1
    assert seen == [opened[0]]                     # the reconcile used its own session
    assert all(s is not request_session for s in seen)
    assert source._db is request_session           # the shared object is unchanged
    assert [i.id for i in fake_pg.rebuilt] == ["product::1"]


def test_stop_ends_background_recovery_without_waiting(monkeypatch):
    manager = _manager(monkeypatch, scripted([RuntimeError("down")]), startup_retry_delays=())
    manager.stop()
    # A stopped manager's re-probe loop returns at once (stop.wait is already set).
    assert manager._reprobe_until_recovered(manager._stop.wait) is False
    assert isinstance(manager.backend, search_backend.InMemoryBackend)
