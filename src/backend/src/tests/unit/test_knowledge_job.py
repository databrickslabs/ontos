"""Job entrypoint scope and truthful batch delivery outcomes."""

import json
from unittest.mock import Mock

import pytest

from src.workflows.knowledge_page_sync import knowledge_page_sync as worker


@pytest.mark.parametrize(
    "single,batch",
    [
        ("", ""),
        ("one", '["two"]'),
        ("", "not-json"),
        ("", "{}"),
        ("", "[]"),
        ("", '["same","same"]'),
        ("", "[true]"),
        ("", '[" valid"]'),
        ("", '["invalid\\n"]'),
        ("", "[null]"),
        ("", json.dumps([str(i) for i in range(101)])),
    ],
)
def test_invalid_scope_fails_before_any_execution(single, batch):
    with pytest.raises(ValueError):
        worker.publication_ids(single, batch)


def test_explicit_scope_preserves_order_and_accepts_maximum():
    assert worker.publication_ids("single") == ["single"]
    selected = [str(i) for i in range(100)]
    assert worker.publication_ids(batch=json.dumps(selected)) == selected


@pytest.mark.parametrize("status", sorted(worker.DELIVERY_COMPLETE))
def test_delivery_outcome_preserves_remote_meaning(monkeypatch, status):
    record = {"id": "one", "status": status, "remote_applied": status == "succeeded"}
    execute = Mock(return_value=record)
    monkeypatch.setattr(worker, "execute", execute)
    db, client = Mock(), Mock()
    result = worker.execute_batch(db, ["one"], client)
    assert result == {"status": "completed", "results": [record], "completed": 1, "total": 1}
    execute.assert_called_once_with(db, "one", client)
    db.commit.assert_not_called()
    db.rollback.assert_not_called()


def test_batch_continues_after_item_failure_without_losing_other_outcomes(monkeypatch):
    execute = Mock(
        side_effect=[
            {"id": "first", "status": "succeeded"},
            RuntimeError("transport failure with private detail"),
            {"id": "third", "status": "exported", "remote_applied": False},
        ]
    )
    monkeypatch.setattr(worker, "execute", execute)
    db, client = Mock(), Mock()
    result = worker.execute_batch(db, ["first", "second", "third"], client)
    assert result["status"] == "partial"
    assert result["completed"] == 2
    assert result["total"] == 3
    assert result["results"][1] == {
        "id": "second",
        "status": "failed",
        "error_code": "execution_error",
    }
    assert "private detail" not in json.dumps(result)
    assert [call.args[1] for call in execute.call_args_list] == ["first", "second", "third"]
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


@pytest.mark.parametrize("status", ["partial", "failed", "queued", "running", None])
def test_incomplete_outcomes_fail_delivery(monkeypatch, status):
    monkeypatch.setattr(worker, "execute", Mock(return_value={"status": status}))
    result = worker.execute_batch(Mock(), ["one"], Mock())
    assert result["status"] == "failed"
    assert result["results"][0]["status"] == status


def test_batch_validates_all_ids_before_processing(monkeypatch):
    execute = Mock()
    monkeypatch.setattr(worker, "execute", execute)
    with pytest.raises(ValueError):
        worker.execute_batch(Mock(), ["valid", ""], Mock())
    execute.assert_not_called()


@pytest.mark.parametrize(
    "status", ["succeeded", "exported", "awaiting_ack", "acknowledged", "partial"]
)
def test_main_batch_lifecycle_and_engine_cleanup(monkeypatch, tmp_path, status):
    from databricks import sdk
    from sqlalchemy import orm

    from src.workflows.compliance_checks import compliance_checks as helpers

    monkeypatch.setattr(worker, "_backend_path", Mock(return_value=str(tmp_path)))
    client, engine, db = Mock(), Mock(), Mock()
    monkeypatch.setattr(sdk, "WorkspaceClient", Mock(return_value=client))
    monkeypatch.setattr(helpers, "_initialize_application_config", Mock())
    monkeypatch.setattr(helpers, "create_engine_from_params", Mock(return_value=engine))
    monkeypatch.setattr(helpers, "check_schema_revision", Mock())
    factory = Mock()
    factory.return_value.__enter__ = Mock(return_value=db)
    factory.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(orm, "sessionmaker", Mock(return_value=factory))
    execute = Mock(side_effect=[{"status": status}, {"status": "exported"}])
    monkeypatch.setattr(worker, "execute", execute)
    argv = [
        "--publication_ids",
        '["one","two"]',
        "--lakebase_instance_name",
        "existing",
        "--postgres_host",
        "db.local",
        "--postgres_db",
        "ontos",
        "--knowledge_enabled",
        "true",
        "--knowledge_account_id",
        "untrusted-override",
    ]
    if status == "partial":
        with pytest.raises(RuntimeError, match="did not complete"):
            worker.main(argv)
    else:
        worker.main(argv)
    assert [call.args[1] for call in execute.call_args_list] == ["one", "two"]
    # Only durable IDs/DB/client reach the executor; launch arguments cannot
    # replace its shared administrative destination or approval settings.
    for call in execute.call_args_list:
        assert call.args[0] is db and call.args[2] is client
        assert not call.kwargs
    db.commit.assert_not_called()
    engine.dispose.assert_called_once()
