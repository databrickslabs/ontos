"""A workflow YAML's ``queue`` setting reaches the Databricks job (#1222 review).

Without queueing, a run past ``max_concurrent_runs`` is SKIPPED, and the
Generation Run behind it fails ("Background job ended with SKIPPED"). The
``metagen_generate`` job asks for queueing, so a 4th concurrent run waits.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from databricks.sdk.service import jobs

from src.controller import jobs_manager as jm
from src.controller.jobs_manager import JobsManager

WORKFLOWS = Path(__file__).resolve().parents[2] / "workflows"
WF = "metagen_generate"


@pytest.fixture()
def mgr(db_session, monkeypatch):
    monkeypatch.setattr(jm.workflow_installation_repo, "get_by_workflow_id", lambda db, workflow_id: None)
    client = MagicMock()
    client.jobs.create.return_value = SimpleNamespace(job_id=42)
    return JobsManager(
        db=db_session, ws_client=client, workflows_root=WORKFLOWS,
        settings=SimpleNamespace(DATABRICKS_CLIENT_ID="sp-app-id", WORKSPACE_DEPLOYMENT_PATH=None,
                                 WORKSPACE_APP_PATH=None),
    )


def test_the_metagen_job_asks_for_queueing():
    wf = yaml.safe_load((WORKFLOWS / WF / f"{WF}.yaml").read_text())
    assert wf["queue"] == {"enabled": True}


def test_install_sets_queueing_from_the_yaml(mgr):
    mgr.install_workflow(WF)
    kwargs = mgr._client.jobs.create.call_args.kwargs
    assert kwargs["queue"] == jobs.QueueSettings(enabled=True)
    assert kwargs["max_concurrent_runs"] == 3


def test_update_sets_queueing_from_the_yaml(mgr):
    mgr.update_workflow(WF, 7)
    settings = mgr._client.jobs.update.call_args.kwargs["new_settings"]
    assert settings.queue == jobs.QueueSettings(enabled=True)


def test_a_workflow_without_a_queue_setting_leaves_it_unset(mgr):
    mgr.install_workflow("search_index_reindex")
    assert "queue" not in mgr._client.jobs.create.call_args.kwargs
