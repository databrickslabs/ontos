"""Domain sync answers with a code and params, never the text of the raised error (#2180).

Its handlers also run off the event loop: the manager makes blocking SDK and DB calls.
"""
import inspect
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from src.common.uc_domains_client import DomainPermissionError, UcDomainError
from src.controller.domain_sync_manager import DomainSyncError
from src.models.domain_sync import ExportRequest, ImportRequest
from src.routes import domain_sync_routes
from src.routes.domain_sync_routes import _handle

HANDLERS = ("import_preview", "import_execute", "export_preview", "export_execute")


@pytest.mark.parametrize("name", HANDLERS)
def test_a_sync_handler_runs_in_the_threadpool_not_on_the_event_loop(name):
    # An ``async def`` handler would run the manager's blocking SDK calls on the loop
    assert not inspect.iscoroutinefunction(getattr(domain_sync_routes, name))


def test_a_plain_handler_returns_the_manager_result_and_still_maps_errors():
    manager = MagicMock()
    manager.preview_import.return_value = "preview"
    assert domain_sync_routes.import_preview(ImportRequest(), db=None, manager=manager) == "preview"

    manager.preview_export.side_effect = DomainSyncError("anchor_not_found", 400)
    with pytest.raises(HTTPException) as raised:
        domain_sync_routes.export_preview(ExportRequest(), db=None, manager=manager)
    assert raised.value.detail["code"] == "anchor_not_found"


def _raised(exc: Exception) -> HTTPException:
    with pytest.raises(HTTPException) as raised:
        _handle(exc)
    return raised.value


def test_a_permission_refusal_is_a_coded_403():
    error = _raised(DomainPermissionError("raw SDK text"))

    assert error.status_code == 403
    assert error.detail["code"] == "domain_permission_denied"
    assert "raw SDK text" not in error.detail["message"]


def test_a_refused_request_keeps_its_code_params_and_status():
    error = _raised(DomainSyncError("anchor_not_found", 400))

    assert error.status_code == 400
    assert error.detail["code"] == "anchor_not_found"
    assert error.detail["params"] == {}


def test_a_uc_refusal_is_a_coded_502():
    error = _raised(UcDomainError("tag_policy_limit_reached", tag_key="Finance/Tax"))

    assert error.status_code == 502
    assert error.detail["code"] == "tag_policy_limit_reached"
    assert error.detail["params"] == {"tag_key": "Finance/Tax"}


def test_an_unexpected_error_is_a_generic_coded_500():
    error = _raised(RuntimeError("secret internal detail"))

    assert error.status_code == 500
    assert error.detail["code"] == "domain_sync_failed"
    assert "secret" not in str(error.detail)


def test_a_value_error_is_a_coded_400_without_its_text():
    error = _raised(ValueError("badly formed hexadecimal UUID string 'secret'"))

    assert error.status_code == 400
    assert error.detail["code"] == "domain_sync_invalid_request"
    assert "secret" not in str(error.detail)
