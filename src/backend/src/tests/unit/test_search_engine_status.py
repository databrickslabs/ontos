"""SEARCH_ENGINE / SEARCH_BACKEND misconfiguration falls back and is reported.

No database needed: the Postgres probe is replaced with a fake.
"""
import asyncio
from unittest.mock import MagicMock

import pytest

from src.common import app_state
from src.controller import search_backend
from src.controller.search_manager import SearchManager
from src.repositories import search_engine
from src.repositories.search_engine import choose_engine

LAKEBASE = {"lakebase_text", "lakebase_vector"}


def test_lakebase_without_extensions_falls_back_to_pg_with_reason():
    eng = choose_engine("lakebase", {"pg_trgm"})
    assert eng.name == "pg"
    assert eng.requested == "lakebase"
    assert "lakebase_text" in eng.reason and "lakebase_vector" in eng.reason
    assert "using the pg engine" in eng.reason


def test_invalid_engine_value_falls_back_to_pg_with_reason():
    eng = choose_engine("elastic", set())
    assert eng.name == "pg"
    assert eng.requested == "elastic"
    assert "not one of" in eng.reason


def test_valid_choice_has_no_reason():
    assert choose_engine("auto", LAKEBASE).reason is None
    assert choose_engine("pg", set()).reason is None


def test_backend_status_reports_requested_active_and_reason(monkeypatch):
    def fake_prepare(session_factory, requested, **kwargs):
        return choose_engine(requested, {"pg_trgm"}, bm25_enabled=kwargs.get("bm25_enabled", True))

    monkeypatch.setattr(search_engine, "prepare_engine", fake_prepare)
    backend = search_backend.PostgresBackend(lambda: None, engine_name="lakebase")
    backend.prepare()
    status = backend.status()
    assert status["backend_active"] == "postgres"
    assert status["engine_requested"] == "lakebase"
    assert status["engine_active"] == "pg"
    assert status["trgm"] is True
    assert "lakebase" in status["reason"]


def _settings(backend: str, engine: str):
    settings = MagicMock()
    settings.SEARCH_BACKEND = backend
    settings.SEARCH_ENGINE = engine
    settings.SEARCH_TRGM_THRESHOLD = 0.45
    return settings


def _loader():
    loader = MagicMock()
    loader.load.return_value = None
    return loader


def _no_sleep(**overrides):
    """SearchManager kwargs with no background thread and no real waits."""
    kwargs = dict(
        searchable_managers=[], config_loader=_loader(),
        wait=lambda seconds: False, startup_retry_delays=(), supervise=False,
    )
    kwargs.update(overrides)
    return kwargs


def test_unusable_postgres_falls_back_to_memory_and_says_so(monkeypatch):
    monkeypatch.setattr("src.common.config.get_settings", lambda: _settings("postgres", "auto"))

    def broken_prepare(self):
        self.engine = None
        self.unusable_reason = "Postgres search backend not usable (OperationalError)"

    monkeypatch.setattr(search_backend.PostgresBackend, "prepare", broken_prepare)
    manager = SearchManager(**_no_sleep())
    assert isinstance(manager.backend, search_backend.InMemoryBackend)
    status = manager.search_status()
    assert status["backend_requested"] == "postgres"
    assert status["backend_active"] == "memory"
    assert "using the in-memory backend" in status["reason"]


def test_bad_engine_on_postgres_keeps_postgres_and_reports_the_reason(monkeypatch):
    monkeypatch.setattr("src.common.config.get_settings", lambda: _settings("postgres", "lakebase"))
    monkeypatch.setattr(
        search_engine, "prepare_engine",
        lambda session_factory, requested, **kwargs: choose_engine(
            requested, {"pg_trgm"}, bm25_enabled=kwargs.get("bm25_enabled", True),
        ),
    )
    monkeypatch.setattr(SearchManager, "build_index", lambda self: None)
    manager = SearchManager(**_no_sleep())
    assert isinstance(manager.backend, search_backend.PostgresBackend)
    status = manager.search_status()
    assert status["backend_active"] == "postgres"
    assert status["engine_requested"] == "lakebase"
    assert status["engine_active"] == "pg"
    assert "lakebase" in status["reason"]


def test_health_reports_search_status(monkeypatch):
    from src import app as app_module

    fake = MagicMock()
    fake.search_status.return_value = {"backend_active": "postgres", "engine_active": "pg"}
    monkeypatch.setattr(app_module.app.state, "health", {"db_ok": True}, raising=False)
    monkeypatch.setattr(app_module.app.state, "search_manager", fake, raising=False)
    health = asyncio.run(app_module.health_check())
    assert health["search"] == {"backend_active": "postgres", "engine_active": "pg"}


def test_settings_response_carries_search_status(monkeypatch):
    from src.routes import settings_routes

    fake = MagicMock()
    fake.search_status.return_value = {"engine_requested": "lakebase", "engine_active": "pg"}
    monkeypatch.setattr(
        settings_routes, "get_app_state_manager",
        lambda name: fake if name == "search_manager" else None,
    )
    response = asyncio.run(settings_routes.get_search_config(True))
    assert response.search_status == {"engine_requested": "lakebase", "engine_active": "pg"}
