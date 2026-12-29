"""SEARCH_EMBEDDING_MODEL_VERSION (#1097): the embedding queue is keyed on the
endpoint name plus this optional version, so bumping it re-embeds every document."""
from types import SimpleNamespace

import pytest

from src.common.config import Settings
from src.common.search_embeddings import DatabricksEmbedder, create_embedder, text_hash
from src.controller.search_embedding_worker import EmbeddingWorker


def _settings(**extra):
    return SimpleNamespace(
        SEARCH_EMBEDDING_ENDPOINT="databricks-gte-large-en", SEARCH_EMBEDDING_DIM=1024, **extra,
    )


def test_the_setting_is_optional_and_off_by_default():
    assert Settings(_env_file=None).SEARCH_EMBEDDING_MODEL_VERSION is None


def test_without_a_version_the_key_is_the_endpoint_name():
    """Rows embedded before the setting existed carry the endpoint name: they stay current."""
    assert create_embedder(_settings()).model_key == "databricks-gte-large-en"
    assert create_embedder(_settings(SEARCH_EMBEDDING_MODEL_VERSION=None)).model_key == (
        "databricks-gte-large-en")


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_version_counts_as_unset(blank):
    embedder = create_embedder(_settings(SEARCH_EMBEDDING_MODEL_VERSION=blank))
    assert embedder.model_version is None
    assert embedder.model_key == "databricks-gte-large-en"


def test_a_version_is_part_of_the_key_and_a_bump_changes_it():
    v2 = create_embedder(_settings(SEARCH_EMBEDDING_MODEL_VERSION=" 2 "))
    v3 = create_embedder(_settings(SEARCH_EMBEDDING_MODEL_VERSION="3"))
    assert v2.model_key == "databricks-gte-large-en@2"
    assert v3.model_key == "databricks-gte-large-en@3"
    # The endpoint called is still the endpoint name alone.
    assert v2.endpoint == v3.endpoint == "databricks-gte-large-en"
    # The text hash covers the key, so a bump can't mark a row current unchanged.
    assert text_hash("Customer Churn", v2.model_key) != text_hash("Customer Churn", v3.model_key)


def test_the_worker_keys_the_queue_on_the_model_key():
    embedder = DatabricksEmbedder(SimpleNamespace(), "ep", 8, model_version="7")
    worker = EmbeddingWorker(lambda: None, SimpleNamespace(), embedder)
    assert worker.model == "ep@7"


def test_an_embedder_without_a_model_key_falls_back_to_its_endpoint():
    worker = EmbeddingWorker(lambda: None, SimpleNamespace(),
                             SimpleNamespace(endpoint="ep", dim=8))
    assert worker.model == "ep"
