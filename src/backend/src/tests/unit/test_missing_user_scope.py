"""A missing user API scope is a coded 403, not a 500 (#1850).

The Databricks SDK answers a request whose on-behalf-of token lacks a scope with
"Provided OAuth token does not have required scopes: <scope>". Routes wrap that
into an HTTP 500 with the exception text. The handler answers it as a 403 with
a code, so the UI can tell the user an admin must add the scope.
"""
import pytest
from databricks.sdk.errors import PermissionDenied
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from src.common.api_errors import MISSING_USER_SCOPE_CODE, coded_http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException

SCOPE_TEXT = "Provided OAuth token does not have required scopes: unity-catalog"


def _app(error: Exception) -> TestClient:
    """A route that fails the way the catalog routes do: SDK error, then HTTP 500 with its text."""
    app = FastAPI()
    app.add_exception_handler(StarletteHTTPException, coded_http_exception_handler)

    @app.get("/functions")
    def list_functions():
        try:
            raise error
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to fetch functions for schema c.s: {e!s}")

    return TestClient(app, raise_server_exceptions=False)


def test_missing_scope_is_a_coded_403_naming_the_scope():
    response = _app(PermissionDenied(SCOPE_TEXT)).get("/functions")

    assert response.status_code == 403
    body = response.json()["detail"]
    assert body["code"] == MISSING_USER_SCOPE_CODE
    assert body["params"]["scopes"] == ["unity-catalog"]
    assert "unity-catalog" in body["message"]
    assert "admin" in body["message"]
    assert "accept the scopes again" in body["message"]


def test_the_sdk_text_does_not_reach_the_user():
    response = _app(PermissionDenied(SCOPE_TEXT)).get("/functions")

    assert "does not have required scopes" not in response.text
    assert "Failed to fetch" not in response.text


def test_several_scopes_are_all_listed():
    error = PermissionDenied("Provided OAuth token does not have required scopes: sql, unity-catalog")

    body = _app(error).get("/functions").json()["detail"]

    assert body["params"]["scopes"] == ["sql", "unity-catalog"]


def test_other_sdk_errors_stay_server_errors():
    response = _app(PermissionDenied("User does not have USE SCHEMA on schema c.s")).get("/functions")

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"


def test_a_plain_exception_with_the_scope_text_is_not_coded():
    response = _app(RuntimeError(SCOPE_TEXT)).get("/functions")

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"


@pytest.mark.parametrize("text", [SCOPE_TEXT, "does not have required scopes"])
def test_the_scope_text_is_recognised_without_a_list(text):
    response = _app(PermissionDenied(text)).get("/functions")

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == MISSING_USER_SCOPE_CODE
