"""Hybrid ranking is off by default (#1097): an unset mode is the keyword ranking, with
or without semantic search, and a ranked list that is off contributes nothing to
fusion."""
from src.controller import search_backend
from src.models.search_config import SearchConfig, SearchMode
from src.repositories import search_repository


def test_the_default_mode_is_lexical():
    assert SearchConfig().hybrid.mode == SearchMode.LEXICAL


def test_an_unset_mode_stays_lexical_even_with_semantic_search_on():
    backend = search_backend.PostgresBackend(lambda: None)
    backend._query_vectors = object()  # semantic search is on
    assert backend.semantic_enabled is True
    assert backend.resolve_mode(SearchConfig(), None) == "lexical"


def test_auto_without_semantic_search_is_lexical():
    backend = search_backend.PostgresBackend(lambda: None)
    assert backend.resolve_mode(SearchConfig(), "auto") == "lexical"


def test_semantic_without_semantic_search_falls_back_to_lexical():
    backend = search_backend.PostgresBackend(lambda: None)
    assert backend.resolve_mode(SearchConfig(), "semantic") == "lexical"


def test_a_list_that_is_off_contributes_nothing_to_fusion():
    lexical = {"a": 1, "b": 2}
    alone = search_repository._rrf([(0.7, lexical)], k=20)
    with_off_lists = search_repository._rrf([(0.7, lexical), (0.0, {"c": 1}), (1.0, {})], k=20)
    assert {k: round(v, 9) for k, v in with_off_lists.items() if k in lexical} == \
        {k: round(v, 9) for k, v in alone.items()}
    assert "c" not in with_off_lists or with_off_lists["c"] == 0.0
