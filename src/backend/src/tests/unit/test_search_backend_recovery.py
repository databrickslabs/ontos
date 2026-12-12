"""Postgres search backend recovery: bounded startup retry, memory fallback, background
re-probe with backoff, the switch back through #1093's reconcile, and failure handling
after a switch.

Timing is injected (``wait`` and the backoff parameters), and probes are scripted, so
nothing here sleeps and no database is needed.
"""
import threading
from unittest.mock import MagicMock

from sqlalchemy.exc import OperationalError

from src.common.search_interfaces import SearchIndexItem
from src.controller import search_backend
from src.controller.search_manager import SearchManager
from src.models.search_config import SearchConfig


class FakePg(search_backend.PostgresBackend):
    """A Postgres backend whose reconcile records the items instead of writing a table."""

    def __init__(self):
        self.engine = None
        self.unusable_reason = None
        self._prepared = True
        self._on_failure = None
        self.rebuilt = []
        self.reconcile_threads = []
        self.fail_reconcile = False

    def count(self):
        return 0

    def reconcile(self, sources, *, is_indexable, batch_size=500):
        self.reconcile_threads.append(threading.get_ident())
        if self.fail_reconcile:
            raise RuntimeError("reconcile failed")
        for _name, fetch in sources:
            self.rebuilt.extend(fetch())
        return {"status": "done"}

    def status(self):
        return {"backend_active": "postgres", "engine_requested": "auto", "engine_active": "pg",
                "trgm": False, "lakebase_installed": [], "reason": None}


class FakeManager:
    def __init__(self, items=(), error=None):
        self._items = list(items)
        self._error = error
        self.calls_on = []

    def get_search_index_items(self):
        self.calls_on.append(threading.get_ident())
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
    settings.SEARCH_BACKFILL_WAIT_SECONDS = 0
    settings.SEARCH_BACKFILL_BATCH_SIZE = 500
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


def test_reprobe_queues_the_switch_and_the_next_request_runs_the_reconcile(monkeypatch):
    items = [_item(1), _item(2)]
    fake_pg = FakePg()
    clock = Clock()
    source = FakeManager(items)
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), RuntimeError("still down"), fake_pg]),
        clock, managers=[source], startup_retry_delays=(),
    )
    assert isinstance(manager.backend, search_backend.InMemoryBackend)

    assert manager._reprobe_until_recovered(clock) is True
    assert clock.waits == [30.0, 60.0]       # startup probe, then two backed-off re-probes
    assert isinstance(manager.backend, search_backend.InMemoryBackend)   # not yet switched
    assert manager.search_status()["pending_switch"] is True

    manager._complete_pending_transition()   # the next request thread
    manager.wait_for_reconcile(timeout=5)

    assert manager.backend is fake_pg
    assert sorted(i.id for i in fake_pg.rebuilt) == ["product::1", "product::2"]
    status = manager.search_status()
    assert status["backend_active"] == "postgres"
    assert status["reason"] is None
    assert status["pending_switch"] is False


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


def test_a_failed_reconcile_is_reported_and_search_stays_on_the_table(monkeypatch):
    fake_pg = FakePg()
    fake_pg.fail_reconcile = True
    clock = Clock()
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), fake_pg]), clock,
        startup_retry_delays=(),
    )
    assert manager._reprobe_until_recovered(clock) is True
    manager._complete_pending_transition()
    manager.wait_for_reconcile(timeout=5)
    assert manager.backend is fake_pg
    assert manager.last_reconcile["status"] == "failed"


def test_the_switch_back_reads_the_items_on_the_caller_thread_not_the_reconcile_thread(monkeypatch):
    """The no-shared-session rule: item getters run on the request thread that performs
    the switch (#1093's prefetch); the background reconcile never calls them."""
    fake_pg = FakePg()
    clock = Clock()
    source = FakeManager([_item(1)])
    manager = _manager(
        monkeypatch, scripted([RuntimeError("down"), fake_pg]), clock,
        managers=[source], startup_retry_delays=(),
    )
    source.calls_on.clear()
    manager._reprobe_until_recovered(clock)
    caller = threading.get_ident()
    manager._complete_pending_transition()   # this test thread is the caller
    manager.wait_for_reconcile(timeout=5)

    assert source.calls_on == [caller]
    assert fake_pg.reconcile_threads and all(t != caller for t in fake_pg.reconcile_threads)
    assert [i.id for i in fake_pg.rebuilt] == ["product::1"]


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


def test_server_loss_sqlstates_count_as_connectivity(monkeypatch):
    fake_pg = FakePg()
    fake_pg._on_failure = MagicMock()
    shutdown = type("AdminShutdown", (Exception,), {"pgcode": "57P01"})()
    fake_pg._report_failure(OperationalError("SELECT 1", {}, shutdown))
    fake_pg._on_failure.assert_called_once()


def test_a_failure_from_a_backend_we_already_left_is_ignored(monkeypatch):
    fake_pg = FakePg()
    manager = _manager(monkeypatch, scripted([fake_pg]), startup_retry_delays=())
    stale = FakePg()
    manager._postgres_failed(stale, OperationalError("SELECT 1", {}, Exception("reset")))
    assert manager._last_failure is None


def test_memory_fallback_fills_its_index_on_the_next_request(monkeypatch):
    fake_pg = FakePg()
    source = FakeManager([_item(1)])
    manager = _manager(monkeypatch, scripted([fake_pg]), managers=[source],
                       startup_retry_delays=())
    assert manager.backend is fake_pg
    manager._fall_back_to_memory("connection reset")
    assert isinstance(manager.backend, search_backend.InMemoryBackend)
    assert manager.index == []                 # filled by the next request, not here
    manager._complete_pending_transition()
    assert [i.id for i in manager.index] == ["product::1"]


def test_stop_ends_background_recovery_without_waiting(monkeypatch):
    manager = _manager(monkeypatch, scripted([RuntimeError("down")]), startup_retry_delays=())
    manager.stop()
    # A stopped manager's re-probe loop returns at once (stop.wait is already set).
    assert manager._reprobe_until_recovered(manager._stop.wait) is False
    assert isinstance(manager.backend, search_backend.InMemoryBackend)
