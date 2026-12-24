"""What a demo load/clear refreshes after it commits (#2212).

The route tests (``tests/integration/test_demo_data_concept_cache.py``) show the
concepts are served after a load and gone after a clear. These pin down what they
can't see: the graph is rebuilt before the search index (which takes its glossary
terms from the graph), and a failed refresh never fails the demo operation.
"""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.routes.settings_routes import _refresh_after_demo_change


def _request(**state):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**state)))


def test_graph_is_rebuilt_before_the_search_index():
    calls = []
    semantic_models_manager = MagicMock()
    semantic_models_manager.rebuild_graph_from_enabled.side_effect = lambda: calls.append("graph")
    search_manager = MagicMock()
    search_manager.build_index.side_effect = lambda: calls.append("search")

    _refresh_after_demo_change(
        _request(semantic_models_manager=semantic_models_manager, search_manager=search_manager)
    )

    assert calls == ["graph", "search"]


def test_failed_graph_rebuild_is_logged_and_search_still_rebuilt(caplog):
    semantic_models_manager = MagicMock()
    semantic_models_manager.rebuild_graph_from_enabled.side_effect = RuntimeError("boom")
    search_manager = MagicMock()

    with caplog.at_level(logging.WARNING):
        _refresh_after_demo_change(
            _request(semantic_models_manager=semantic_models_manager, search_manager=search_manager)
        )

    search_manager.build_index.assert_called_once_with()
    assert any("Knowledge graph rebuild" in r.getMessage() for r in caplog.records)


def test_failed_search_rebuild_does_not_raise():
    semantic_models_manager = MagicMock()
    search_manager = MagicMock()
    search_manager.build_index.side_effect = RuntimeError("boom")

    _refresh_after_demo_change(
        _request(semantic_models_manager=semantic_models_manager, search_manager=search_manager)
    )

    semantic_models_manager.rebuild_graph_from_enabled.assert_called_once_with()


def test_missing_managers_are_skipped():
    search_manager = MagicMock()

    # No semantic models manager, then neither manager
    _refresh_after_demo_change(_request(search_manager=search_manager))
    _refresh_after_demo_change(_request())

    search_manager.build_index.assert_called_once_with()
