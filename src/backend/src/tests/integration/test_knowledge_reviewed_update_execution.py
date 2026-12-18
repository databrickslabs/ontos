"""HTTP confirmation through real job source/policy validation and durable update."""

from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy.orm import Session

from src.common import knowledge_execution as execution
from src.tests.integration.test_knowledge_reviewed_updates import (
    BASE,
    changed_config,
    confirm,
    revise,
    settings,
)
from src.tests.integration.test_knowledge_reviewed_updates import published as published
from src.tests.integration.test_knowledge_workflow_acceptance import context as context


def test_confirmed_owned_update_executes_through_bound_actor_and_shared_plan(
    published,
    mock_workspace_client,
    monkeypatch,
):
    ctx = published
    settings(ctx, True)
    saved = revise(ctx, changed_config(ctx))
    confirmed = confirm(ctx, saved, True)
    assert confirmed.status_code == 200, confirmed.text
    queued = ctx.client.post(
        f"{BASE}/{saved['id']}/queue",
        json={"plan_hash": saved["plan"]["plan_hash"]},
    )
    assert queued.status_code == 200, queued.text
    remote = Mock()

    def update(name, patch, mask, baseline, *, allow_nonatomic, checkpoint):
        assert allow_nonatomic is True
        assert patch == saved["plan"]["remote_update"]["patch"]
        checkpoint(
            {
                "operation": "update_page_intent",
                "name": name,
                "patch": patch,
                "update_mask": mask,
                "baseline": baseline,
            }
        )
        page = {**saved["plan"]["page"], "name": name}
        checkpoint({"operation": "update_page_ack", "name": name, "page": page})
        checkpoint({"operation": "update_page_observed", "name": name, "page": page})
        return page

    remote.update_page.side_effect = update
    monkeypatch.setattr(execution, "KnowledgeRemote", lambda client: remote)
    mock_workspace_client.current_user.me.return_value = SimpleNamespace(id="job-principal")
    mock_workspace_client.users.list.reset_mock()
    with Session(bind=ctx.db.get_bind(), join_transaction_mode="create_savepoint") as job_db:
        result = execution.execute_queued(job_db, saved["id"], mock_workspace_client)
    assert result["status"] == "succeeded", result
    assert result["checkpoint"]["update"]["outcome"] == "observed"
    remote.update_page.assert_called_once()
    remote.create_page.assert_not_called()
    mock_workspace_client.users.list.assert_not_called()
