"""Pending suggestions for the Enrich review carry the backend confidence
bucket, so the bulk-accept guard (#482) uses the same cutoff as scoring.py."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.controller.semantic_models_manager import SemanticModelsManager
from src.repositories.term_mapping_repository import mapping_suggestion_repo


@pytest.fixture
def manager(db_session, tmp_path):
    with patch.object(SemanticModelsManager, "rebuild_graph_from_enabled", lambda self: None):
        yield SemanticModelsManager(db_session, data_dir=tmp_path)


def _row(sid: str, confidence: float, auto_apply: bool = False):
    return SimpleNamespace(
        id=sid, run_id="run-1", source_entity_type="asset", source_entity_id=f"a-{sid}",
        source_label=None, target_concept_iri="http://ex/C", target_concept_label="C",
        confidence=confidence, reason="name match", auto_apply=auto_apply,
    )


def test_pending_suggestions_carry_the_scoring_bucket(manager, db_session, monkeypatch):
    monkeypatch.setattr(
        manager, "get_grouped_concepts", lambda: {"scheme": [SimpleNamespace(iri="http://ex/C")]}
    )
    monkeypatch.setattr(
        mapping_suggestion_repo,
        "list_pending_by_target_concepts",
        lambda db, iris: [
            _row("h", 0.95, auto_apply=True),
            _row("m", 0.75),
            # The engine's own auto-apply decision wins over the default cutoff.
            _row("m2", 0.95, auto_apply=False),
            _row("l", 0.55),
        ],
    )

    items = manager.get_pending_suggestions_for_scheme(db_session, "scheme")

    assert {i.id: i.confidence_bucket for i in items} == {
        "h": "high", "m": "medium", "m2": "medium", "l": "low",
    }


def test_bucket_is_derived_when_not_given():
    from src.models.semantic_models import SchemePendingSuggestion

    base = dict(
        id="s", run_id="r", source_entity_type="asset", source_entity_id="a",
        target_concept_iri="http://ex/C", reason="x",
    )
    assert SchemePendingSuggestion(**base, confidence=0.55).confidence_bucket == "low"
    assert SchemePendingSuggestion(**base, confidence=0.95).confidence_bucket == "high"
    assert SchemePendingSuggestion(**base, confidence=0.55, confidence_bucket="high").confidence_bucket == "high"
