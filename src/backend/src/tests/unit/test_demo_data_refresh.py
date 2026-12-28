"""What a demo load/clear refreshes after it commits (#2212).

The route tests (``tests/integration/test_demo_data_concept_cache.py``) show the
concepts are served after a load and gone after a clear. These pin down what they
can't see: the graph is rebuilt before the search index (which takes its glossary
terms from the graph), a failed refresh never fails the demo operation, and each
failed refresh comes back as a warning for the response.
"""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.routes.settings_routes import _refresh_after_demo_change


def _request(**state):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**state)))


def _codes(warnings):
    return [w["code"] for w in warnings]


def test_graph_is_rebuilt_before_the_search_index():
    calls = []
    semantic_models_manager = MagicMock()
    semantic_models_manager.rebuild_graph_from_enabled.side_effect = lambda: calls.append("graph")
    search_manager = MagicMock()
    search_manager.build_index.side_effect = lambda: calls.append("search")

    warnings = _refresh_after_demo_change(
        _request(semantic_models_manager=semantic_models_manager, search_manager=search_manager)
    )

    assert calls == ["graph", "search"]
    assert warnings == []


def test_failed_graph_rebuild_is_a_warning_and_search_still_rebuilt(caplog):
    semantic_models_manager = MagicMock()
    semantic_models_manager.rebuild_graph_from_enabled.side_effect = RuntimeError("boom")
    search_manager = MagicMock()

    with caplog.at_level(logging.WARNING):
        warnings = _refresh_after_demo_change(
            _request(semantic_models_manager=semantic_models_manager, search_manager=search_manager)
        )

    assert _codes(warnings) == ["demo_graph_refresh_failed"]
    assert "Rebuild Graph" in warnings[0]["message"]  # says how to recover
    search_manager.build_index.assert_called_once_with()
    assert any("Knowledge graph rebuild" in r.getMessage() for r in caplog.records)


def test_failed_search_rebuild_is_a_warning():
    semantic_models_manager = MagicMock()
    search_manager = MagicMock()
    search_manager.build_index.side_effect = RuntimeError("boom")

    warnings = _refresh_after_demo_change(
        _request(semantic_models_manager=semantic_models_manager, search_manager=search_manager)
    )

    assert _codes(warnings) == ["demo_search_refresh_failed"]
    semantic_models_manager.rebuild_graph_from_enabled.assert_called_once_with()


def test_both_failed_refreshes_are_warnings_in_order():
    semantic_models_manager = MagicMock()
    semantic_models_manager.rebuild_graph_from_enabled.side_effect = RuntimeError("boom")
    search_manager = MagicMock()
    search_manager.build_index.side_effect = RuntimeError("boom")

    warnings = _refresh_after_demo_change(
        _request(semantic_models_manager=semantic_models_manager, search_manager=search_manager)
    )

    assert _codes(warnings) == ["demo_graph_refresh_failed", "demo_search_refresh_failed"]


def test_missing_managers_are_skipped_without_warnings():
    search_manager = MagicMock()

    # No semantic models manager, then neither manager
    assert _refresh_after_demo_change(_request(search_manager=search_manager)) == []
    assert _refresh_after_demo_change(_request()) == []

    search_manager.build_index.assert_called_once_with()
