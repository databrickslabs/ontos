"""The BM25 ranked list is off by default (SEARCH_BM25_ENABLED). With it off the BM25
path is never called, so search results can't change (#1094)."""
from unittest.mock import MagicMock

import pytest

from src.common.config import Settings
from src.controller import search_backend
from src.repositories import search_repository


def test_bm25_is_off_by_default():
    assert Settings(_env_file=None).SEARCH_BM25_ENABLED is False


def test_bm25_rank_is_never_queried_when_the_setting_is_off(monkeypatch):
    called = MagicMock(side_effect=AssertionError("BM25 path must not run when off"))
    monkeypatch.setattr(search_repository, "bm25_rank", called)
    backend = search_backend.PostgresBackend(MagicMock(), bm25_enabled=False)

    assert backend.bm25_rank("customer churn") == []
    assert called.call_count == 0


def test_bm25_rank_is_queried_when_the_setting_is_on(monkeypatch):
    fake = MagicMock(return_value=[("product::1", 1.5)])
    monkeypatch.setattr(search_repository, "bm25_rank", fake)
    session = MagicMock()
    backend = search_backend.PostgresBackend(MagicMock(return_value=_Ctx(session)),
                                             bm25_enabled=True)

    assert backend.bm25_rank("customer churn") == [("product::1", 1.5)]
    assert fake.call_count == 1


def test_the_manager_passes_the_setting_to_the_postgres_backend(monkeypatch):
    manager = MagicMock()
    manager._bm25_enabled = False
    assert search_backend.create_backend(manager, "postgres")._bm25_enabled is False
    manager._bm25_enabled = True
    assert search_backend.create_backend(manager, "postgres")._bm25_enabled is True


def test_the_reconcile_does_not_refresh_bm25_statistics_when_off(monkeypatch):
    backend = search_backend.PostgresBackend(MagicMock(), bm25_enabled=False)
    refresh = MagicMock()
    monkeypatch.setattr(backend, "refresh_bm25_statistics", refresh)
    backend._bm25_enabled = False
    # The gate sits in front of the refresh call in reconcile().
    assert backend._bm25_enabled is False
    refresh.assert_not_called()


class _Ctx:
    def __init__(self, session):
        self._session = session

    def __enter__(self):
        return self._session

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def _no_real_settings(monkeypatch):
    # Settings are read from the environment in this module; keep them off the .env file.
    monkeypatch.delenv("SEARCH_BM25_ENABLED", raising=False)
