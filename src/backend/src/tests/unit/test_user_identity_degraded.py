"""get_user_details_from_sdk keeps the user signed in when Databricks can't read them.

When the user's own token can't read them (e.g. the Apps consent prompt was not
accepted for the app's scopes), or there is no token and the service principal
can't read them either, the proxy-asserted identity is used with the email as
the only group, and ``identity_issue`` says why.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from databricks.sdk.errors import NotFound, PermissionDenied
from fastapi import HTTPException

from src.common import authorization
from src.common.authorization import get_user_details_from_sdk
from src.models.users import (
    IDENTITY_ISSUE_LOOKUP_FAILED,
    IDENTITY_ISSUE_SCOPE_MISSING,
    IDENTITY_ISSUE_USER_TOKEN_MISSING,
    UserInfo,
)

EMAIL = "alice@example.com"


def _settings():
    return SimpleNamespace(ENV="PROD", MOCK_USER_DETAILS=False, TEST_USER_TOKEN=None)


def _request(headers):
    return SimpleNamespace(headers=headers)


def _resolve(request, manager):
    return asyncio.run(get_user_details_from_sdk(request, _settings(), manager))


@pytest.fixture
def obo_request():
    return _request({
        "x-forwarded-access-token": "tok",
        "X-Forwarded-Email": EMAIL,
        "X-Forwarded-User": "alice",
        "X-Real-Ip": "10.0.0.1",
    })


@pytest.fixture(autouse=True)
def _no_real_obo_client():
    with patch.object(authorization, "get_obo_workspace_client", return_value=Mock()):
        yield


def test_scope_refusal_degrades_with_scope_missing(obo_request):
    manager = Mock()
    sdk_error = PermissionDenied("Provided OAuth token does not have required scopes: iam.current-user:read")
    manager.get_current_user.side_effect = RuntimeError(f"Databricks SDK error: {sdk_error}")
    manager.get_current_user.side_effect.__cause__ = sdk_error

    user = _resolve(obo_request, manager)

    assert user.email == EMAIL
    assert user.username == "alice"
    assert user.ip == "10.0.0.1"
    assert user.groups == [EMAIL]
    assert user.identity_issue == IDENTITY_ISSUE_SCOPE_MISSING


def test_other_obo_failure_degrades_with_lookup_failed(obo_request):
    manager = Mock()
    manager.get_current_user.side_effect = RuntimeError("Unexpected error: timeout")

    user = _resolve(obo_request, manager)

    assert user.groups == [EMAIL]
    assert user.identity_issue == IDENTITY_ISSUE_LOOKUP_FAILED


def test_obo_failure_without_email_header_still_errors():
    manager = Mock()
    manager.get_current_user.side_effect = RuntimeError("boom")

    with pytest.raises(HTTPException) as exc:
        _resolve(_request({"x-forwarded-access-token": "tok"}), manager)
    assert exc.value.status_code == 500


def test_obo_success_is_unchanged(obo_request):
    manager = Mock()
    resolved = UserInfo(email=EMAIL, username="alice", user="Alice", ip=None, groups=["admins"])
    manager.get_current_user.return_value = resolved

    assert _resolve(obo_request, manager) is resolved


@pytest.mark.parametrize("error", [RuntimeError("SP lacks rights"), NotFound("not found")])
def test_no_token_and_sp_lookup_failure_degrades(error):
    manager = Mock()
    manager.get_user_details_by_email.side_effect = error

    user = _resolve(_request({"X-Forwarded-Email": EMAIL}), manager)

    assert user.email == EMAIL
    assert user.groups == [EMAIL]
    assert user.identity_issue == IDENTITY_ISSUE_USER_TOKEN_MISSING


def test_configuration_error_is_not_masked(obo_request):
    manager = Mock()
    manager.get_current_user.side_effect = ValueError("no host")

    with pytest.raises(HTTPException) as exc:
        _resolve(obo_request, manager)
    assert exc.value.status_code == 500
