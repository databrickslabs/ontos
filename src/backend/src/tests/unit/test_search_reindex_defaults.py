"""Defaults for the search index reindex job and the embedding endpoint (#1095):
nothing is installed or enabled until an admin turns it on in Settings > Jobs, and
app.yaml doesn't enable the embedding endpoint."""
from pathlib import Path

import yaml

from src.common.config import Settings

APP_ROOT = Path(__file__).resolve().parents[4]  # the repo's src/ (holds app.yaml)


def test_no_jobs_are_enabled_by_default():
    assert Settings(_env_file=None).enabled_jobs == []


def test_the_reindex_job_is_not_in_the_default_enabled_set():
    assert "search_index_reindex" not in Settings(_env_file=None).enabled_jobs


def test_app_yaml_does_not_enable_the_embedding_endpoint():
    app = yaml.safe_load((APP_ROOT / "app.yaml").read_text(encoding="utf-8"))
    names = {e.get("name") for e in app.get("env", []) if isinstance(e, dict)}
    assert "SEARCH_EMBEDDING_ENDPOINT" not in names
    assert "SEARCH_BM25_ENABLED" not in names   # BM25 stays off until a deployment opts in
