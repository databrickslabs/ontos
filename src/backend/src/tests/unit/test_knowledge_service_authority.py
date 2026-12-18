"""Live-server attestation contracts, with transport doubles and no credentials."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from src.common import knowledge_service_authority as authority

HOST = "https://workspace.cloud.databricks.com"
ACCOUNT = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def case(monkeypatch):
    policy = SimpleNamespace(
        workspace_host=HOST,
        workspace_id="123",
        account_id=ACCOUNT,
        writer_principal_id="456",
        writer_client_id="publisher-client",
    )
    client = Mock()
    client.config.host = HOST
    client.config.workspace_id = "999"
    client.config.account_id = "wrong-config-account"
    client.api_client.do.return_value = {
        "id": "456",
        "applicationId": "publisher-client",
        "active": True,
        "X-Databricks-Org-Id": "123",
    }
    metadata = {"account_id": ACCOUNT, "workspace_id": "123"}
    loader = Mock(return_value=metadata)
    monkeypatch.setattr(authority, "_host_metadata", loader)
    return SimpleNamespace(client=client, policy=policy, metadata=metadata, loader=loader)


def test_fresh_server_mapping_and_authenticated_me_override_no_identity_config(case):
    result = authority.attest_service_writer(case.client, case.policy)
    assert result["account_id"] == ACCOUNT
    assert result["workspace_id"] == "123"
    assert result["principal_id"] == "456"
    case.client.get_workspace_id.assert_not_called()
    case.client.api_client.do.assert_called_once_with(
        "GET",
        "/api/2.0/preview/scim/v2/Me",
        response_headers=["X-Databricks-Org-Id"],
    )
    authority.attest_service_writer(case.client, case.policy)
    assert case.loader.call_count == case.client.api_client.do.call_count == 2


@pytest.mark.parametrize(
    "failure", ["host", "account", "workspace", "principal", "header", "inactive", "client"]
)
def test_mismatched_server_authority_fails_closed(case, failure):
    if failure == "host":
        case.client.config.host = "https://other.cloud.databricks.com"
    elif failure in ("account", "workspace"):
        case.metadata[failure + "_id"] = "wrong"
    else:
        field = {
            "principal": "id",
            "header": "X-Databricks-Org-Id",
            "inactive": "active",
            "client": "applicationId",
        }[failure]
        case.client.api_client.do.return_value[field] = False if failure == "inactive" else "wrong"
    with pytest.raises(authority.PublisherAuthorityError):
        authority.attest_service_writer(case.client, case.policy)
    case.client.users.get.assert_not_called()
    case.client.users.list.assert_not_called()


@pytest.mark.parametrize(
    "host",
    [
        "http://workspace.cloud.databricks.com",
        "https://accounts.cloud.databricks.com/path",
        "https://localhost",
        "https://workspace.cloud.databricks.com@evil.example",
        HOST + "?o=999",
        HOST + "#fragment",
        HOST + ":8443",
    ],
)
def test_host_policy_refuses_routing_or_untrusted_origins(host):
    with pytest.raises(ValueError):
        authority.canonical_workspace_host(host)


@pytest.mark.parametrize("status", [200, 302, 403])
def test_metadata_transport_is_unauthenticated_tls_without_redirect_or_retry(monkeypatch, status):
    calls = []

    def send(session, request, **kwargs):
        calls.append((request, kwargs))
        assert session.trust_env is False
        assert session.get_adapter(request.url).max_retries.total == 0
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps({"account_id": ACCOUNT, "workspace_id": "123"}).encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    if status == 200:
        assert authority._host_metadata(HOST)["account_id"] == ACCOUNT
    else:
        with pytest.raises(authority.PublisherAuthorityError):
            authority._host_metadata(HOST)
    assert len(calls) == 1
    request, kwargs = calls[0]
    assert request.url == HOST + "/.well-known/databricks-config"
    assert "Authorization" not in request.headers and "Cookie" not in request.headers
    assert kwargs["verify"] is True
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] == (5, 15)
